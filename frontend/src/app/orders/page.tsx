"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  ChevronRight,
  ClipboardList,
  Clock,
  Loader2,
  MessageSquare,
  RefreshCw,
} from "lucide-react";

import { ProtectedRoute } from "@/components/ProtectedRoute";
import { OrderStatusBadge } from "@/components/orders/OrderStatusBadge";
import { useAuth } from "@/context/AuthContext";
import { ApiError, apiRequest } from "@/lib/api";
import { formatDateTime, formatINR } from "@/lib/format";
import {
  createRestaurantNameCacheLoader,
  formatOrderItemCount,
  formatOrderShortId,
  isRequestCurrent,
  resolveRestaurantDisplayName,
} from "@/lib/orders";
import type {
  OrderListResponse,
  OrderResponse,
  RestaurantSummaryResponse,
} from "@/lib/types";

function OrdersHistoryContent() {
  const { token, refreshProfile } = useAuth();

  const [orders, setOrders] = useState<OrderResponse[]>([]);
  const [restaurantNames, setRestaurantNames] = useState<Record<string, string>>({});
  const [isLoading, setIsLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hasLoadedOnce, setHasLoadedOnce] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const tokenRef = useRef<string | null>(token);
  tokenRef.current = token;
  const requestSeqRef = useRef(0);
  const hasLoadedOnceRef = useRef(false);
  const inFlightRef = useRef(false);

  const restaurantLoaderRef = useRef(
    createRestaurantNameCacheLoader(async (restaurantId: string) => {
      const detail = await apiRequest<RestaurantSummaryResponse>(
        `/api/restaurants/${encodeURIComponent(restaurantId)}`,
        { auth: false },
      );
      return detail.name;
    }),
  );

  useEffect(() => {
    mountedRef.current = true;
    const loader = restaurantLoaderRef.current;
    return () => {
      mountedRef.current = false;
      requestSeqRef.current += 1;
      loader.clear();
    };
  }, []);

  const fetchOrders = useCallback(
    async (opts?: { force?: boolean }) => {
      const activeToken = tokenRef.current;
      if (!activeToken) {
        return;
      }
      if (inFlightRef.current && !opts?.force) {
        return;
      }

      const seq = ++requestSeqRef.current;
      inFlightRef.current = true;

      if (!hasLoadedOnceRef.current) {
        setIsLoading(true);
      } else {
        setIsRefreshing(true);
      }
      setError(null);

      try {
        const data = await apiRequest<OrderListResponse>("/api/orders", {
          token: activeToken,
        });

        if (
          !isRequestCurrent({
            activeToken,
            currentToken: tokenRef.current,
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            mounted: mountedRef.current,
          })
        ) {
          return;
        }

        hasLoadedOnceRef.current = true;
        setHasLoadedOnce(true);
        // Preserve backend newest-first ordering verbatim.
        setOrders(data.items);
        setLastUpdatedAt(new Date().toISOString());

        const restaurantIds = data.items.map((o) => o.restaurant_id);
        if (restaurantIds.length > 0) {
          void restaurantLoaderRef.current.loadMissing(restaurantIds).then((snapshot) => {
            if (
              isRequestCurrent({
                activeToken,
                currentToken: tokenRef.current,
                requestSeq: seq,
                currentSeq: requestSeqRef.current,
                mounted: mountedRef.current,
              })
            ) {
              setRestaurantNames(snapshot);
            }
          });
        }
      } catch (err: unknown) {
        if (
          !isRequestCurrent({
            activeToken,
            currentToken: tokenRef.current,
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            mounted: mountedRef.current,
          })
        ) {
          return;
        }

        if (err instanceof ApiError && err.status === 401) {
          setError("Your session has expired. Please sign in again.");
          void refreshProfile().catch(() => undefined);
          return;
        }

        setError(
          err instanceof ApiError
            ? err.message
            : "Unable to load your orders right now. Please try again.",
        );
      } finally {
        if (seq === requestSeqRef.current) {
          inFlightRef.current = false;
        }
        if (
          mountedRef.current &&
          tokenRef.current === activeToken &&
          seq === requestSeqRef.current
        ) {
          setIsLoading(false);
          setIsRefreshing(false);
        }
      }
    },
    [refreshProfile],
  );

  // Reset all state & caches whenever token changes or disappears (logout / account switch).
  useEffect(() => {
    requestSeqRef.current += 1;
    inFlightRef.current = false;
    hasLoadedOnceRef.current = false;
    restaurantLoaderRef.current.clear();

    setOrders([]);
    setRestaurantNames({});
    setHasLoadedOnce(false);
    setError(null);
    setLastUpdatedAt(null);
    setIsRefreshing(false);

    if (!token) {
      setIsLoading(false);
      return;
    }

    void fetchOrders({ force: true });
  }, [token, fetchOrders]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight text-stone-900">
            <ClipboardList className="h-6 w-6 text-orange-600" aria-hidden="true" />
            My Orders
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            {hasLoadedOnce
              ? `${orders.length} ${orders.length === 1 ? "order" : "orders"} · Newest first`
              : "View your past orders, track live progress, or cancel eligible orders."}
          </p>
        </div>

        <div className="flex items-center gap-3">
          {lastUpdatedAt ? (
            <span className="hidden text-xs text-stone-500 sm:inline">
              Updated {formatDateTime(lastUpdatedAt)}
            </span>
          ) : null}
          <button
            type="button"
            onClick={() => void fetchOrders()}
            disabled={isLoading || isRefreshing}
            className="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3.5 py-2 text-xs font-semibold text-stone-800 shadow-xs transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            <span>{isRefreshing ? "Refreshing..." : "Refresh"}</span>
          </button>
        </div>
      </div>

      {error ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          <p>{error}</p>
          <button
            type="button"
            onClick={() => void fetchOrders({ force: true })}
            disabled={isRefreshing}
            className="rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-semibold text-red-800 transition-colors hover:bg-red-100 disabled:opacity-60"
          >
            Retry
          </button>
        </div>
      ) : null}

      {isLoading && !hasLoadedOnce ? (
        <div className="flex min-h-[40vh] flex-col items-center justify-center gap-2 rounded-2xl border border-stone-200 bg-white text-stone-500">
          <Loader2 className="h-6 w-6 animate-spin text-orange-600" aria-hidden="true" />
          <p className="text-sm font-medium">Loading your orders...</p>
        </div>
      ) : !isLoading && !error && orders.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-stone-300 bg-white px-6 py-16 text-center">
          <ClipboardList className="h-10 w-10 text-stone-300" aria-hidden="true" />
          <h2 className="mt-3 text-base font-semibold text-stone-900">No orders yet</h2>
          <p className="mt-1 max-w-sm text-sm text-stone-600">
            Start a conversation with Genie to discover safe dishes and place your first order.
          </p>
          <Link
            href="/chat"
            className="mt-5 inline-flex items-center gap-2 rounded-xl bg-orange-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700"
          >
            <MessageSquare className="h-4 w-4" aria-hidden="true" />
            Open Genie Chat
          </Link>
        </div>
      ) : (
        <ul className="space-y-3" aria-label="Order history">
          {orders.map((order) => {
            const restaurantLabel = resolveRestaurantDisplayName(
              order.restaurant_id,
              restaurantNames,
            );
            return (
              <li key={order.id}>
                <Link
                  href={`/orders/${encodeURIComponent(order.id)}`}
                  className="group flex flex-col gap-3 rounded-2xl border border-stone-200 bg-white p-5 shadow-xs transition-colors hover:border-orange-300 hover:bg-orange-50/30 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <h2 className="truncate text-base font-semibold text-stone-900 group-hover:text-orange-700">
                        {restaurantLabel}
                      </h2>
                      <OrderStatusBadge status={order.status} />
                    </div>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-stone-600">
                      <span className="font-mono text-[11px] text-stone-500">
                        #{formatOrderShortId(order.id)}
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3.5 w-3.5 text-stone-400" aria-hidden="true" />
                        <time dateTime={order.created_at}>
                          {formatDateTime(order.created_at)}
                        </time>
                      </span>
                      <span>{formatOrderItemCount(order.items)}</span>
                    </div>
                  </div>

                  <div className="flex items-center justify-between gap-4 border-t border-stone-100 pt-3 sm:border-t-0 sm:pt-0">
                    <div className="text-left sm:text-right">
                      <p className="text-base font-bold text-stone-900">
                        {formatINR(order.total)}
                      </p>
                      <p className="text-[11px] text-stone-500">View details &amp; track</p>
                    </div>
                    <ChevronRight
                      className="h-5 w-5 shrink-0 text-stone-400 transition-transform group-hover:translate-x-0.5 group-hover:text-orange-600"
                      aria-hidden="true"
                    />
                  </div>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export default function OrdersPage() {
  return (
    <ProtectedRoute>
      <OrdersHistoryContent />
    </ProtectedRoute>
  );
}
