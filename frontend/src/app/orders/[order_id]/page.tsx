"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  Clock,
  Loader2,
  MapPin,
  RefreshCw,
  XCircle,
} from "lucide-react";

import { ProtectedRoute } from "@/components/ProtectedRoute";
import { OrderStatusBadge } from "@/components/orders/OrderStatusBadge";
import { OrderTimeline } from "@/components/orders/OrderTimeline";
import { useAuth } from "@/context/AuthContext";
import { ApiError, apiRequest } from "@/lib/api";
import { formatDateTime, formatEta, formatEtaBasis, formatINR } from "@/lib/format";
import {
  MAX_CANCEL_REASON_LENGTH,
  applyCancelResultToOrderState,
  createRestaurantNameCacheLoader,
  executeCancelOrderOnce,
  getOrderStatusMeta,
  isOrderCancellable,
  isRequestCurrent,
  resolveRestaurantDisplayName,
  type CancelOperationLock,
} from "@/lib/orders";
import type { OrderResponse, RestaurantSummaryResponse } from "@/lib/types";

function OrderDetailContent() {
  const params = useParams<{ order_id: string }>();
  const orderId =
    typeof params?.order_id === "string" ? params.order_id.trim() : "";

  const { token, refreshProfile } = useAuth();

  const [order, setOrder] = useState<OrderResponse | null>(null);
  const [restaurantNames, setRestaurantNames] = useState<Record<string, string>>({});
  const [isLoading, setIsLoading] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);

  const [showCancelConfirm, setShowCancelConfirm] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [isCancelling, setIsCancelling] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [cancelWarning, setCancelWarning] = useState<string | null>(null);
  const [cancelSuccess, setCancelSuccess] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const tokenRef = useRef<string | null>(token);
  tokenRef.current = token;
  const orderIdRef = useRef(orderId);
  orderIdRef.current = orderId;
  const requestSeqRef = useRef(0);
  const cancelScopeIdRef = useRef(0);
  const cancelLockRef = useRef<CancelOperationLock>({ current: null });
  const inFlightRefreshRef = useRef(false);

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

  const loadRestaurantName = useCallback(
    (restaurantId: string, activeToken: string, seq: number) => {
      void restaurantLoaderRef.current.loadMissing([restaurantId]).then((snapshot) => {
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
    },
    [],
  );

  const fetchOrder = useCallback(
    async (opts?: { force?: boolean; throwOnError?: boolean }): Promise<OrderResponse | null> => {
      const activeToken = tokenRef.current;
      const activeOrderId = orderIdRef.current;

      if (!activeOrderId) {
        setIsLoading(false);
        setIsRefreshing(false);
        setNotFound(false);
        setLoadError("Invalid order link: order ID is missing.");
        return null;
      }
      if (!activeToken) {
        return null;
      }
      if (inFlightRefreshRef.current && !opts?.force) {
        return null;
      }

      const seq = ++requestSeqRef.current;
      inFlightRefreshRef.current = true;

      if (!opts?.throwOnError) {
        setLoadError(null);
        setNotFound(false);
      }
      setIsRefreshing(true);

      try {
        const data = await apiRequest<OrderResponse>(
          `/api/orders/${encodeURIComponent(activeOrderId)}`,
          { token: activeToken },
        );

        if (
          !isRequestCurrent({
            activeToken,
            currentToken: tokenRef.current,
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            mounted: mountedRef.current,
          }) ||
          orderIdRef.current !== activeOrderId
        ) {
          return null;
        }

        setOrder(data);
        setLoadError(null);
        setNotFound(false);
        setLastUpdatedAt(new Date().toISOString());
        loadRestaurantName(data.restaurant_id, activeToken, seq);
        return data;
      } catch (err: unknown) {
        if (
          !isRequestCurrent({
            activeToken,
            currentToken: tokenRef.current,
            requestSeq: seq,
            currentSeq: requestSeqRef.current,
            mounted: mountedRef.current,
          }) ||
          orderIdRef.current !== activeOrderId
        ) {
          return null;
        }

        if (opts?.throwOnError) {
          throw err;
        }

        if (err instanceof ApiError && err.status === 401) {
          setLoadError("Your session has expired. Please sign in again.");
          void refreshProfile().catch(() => undefined);
          return null;
        }
        if (err instanceof ApiError && err.status === 404) {
          setOrder(null);
          setNotFound(true);
          setLoadError("Order not found or you do not have access to it.");
          return null;
        }
        setLoadError(
          err instanceof ApiError
            ? err.message
            : "Unable to load order details right now. Please try again.",
        );
        return null;
      } finally {
        if (seq === requestSeqRef.current) {
          inFlightRefreshRef.current = false;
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
    [loadRestaurantName, refreshProfile],
  );

  // Reset all state & caches whenever token or route orderId changes (logout / account switch).
  useEffect(() => {
    requestSeqRef.current += 1;
    cancelScopeIdRef.current += 1;
    inFlightRefreshRef.current = false;
    // Swap in a fresh operation lock so any in-flight cancellation from the previous
    // account/order can never release or block a new cancellation operation.
    cancelLockRef.current = { current: null };
    restaurantLoaderRef.current.clear();

    setOrder(null);
    setRestaurantNames({});
    setLoadError(null);
    setNotFound(false);
    setLastUpdatedAt(null);
    setShowCancelConfirm(false);
    setCancelReason("");
    setCancelError(null);
    setCancelWarning(null);
    setCancelSuccess(null);
    setIsCancelling(false);
    setIsRefreshing(false);

    if (!orderId) {
      setIsLoading(false);
      setLoadError("Invalid order link: order ID is missing.");
      return;
    }

    if (!token) {
      setIsLoading(false);
      return;
    }

    setIsLoading(true);
    void fetchOrder({ force: true });
  }, [token, orderId, fetchOrder]);

  async function handleConfirmCancel() {
    const scopeLock = cancelLockRef.current;
    if (!order || !token || scopeLock.current !== null) {
      return;
    }
    const activeToken = tokenRef.current;
    const activeOrderId = orderIdRef.current;
    const activeScopeId = cancelScopeIdRef.current;
    const currentSnapshot = {
      order,
      loadError,
      showCancelConfirm,
      cancelReason,
    };

    const isStillCurrentScope = () =>
      mountedRef.current &&
      tokenRef.current === activeToken &&
      orderIdRef.current === activeOrderId &&
      cancelScopeIdRef.current === activeScopeId;

    setIsCancelling(true);
    setCancelError(null);
    setCancelWarning(null);
    setCancelSuccess(null);

    try {
      const result = await executeCancelOrderOnce({
        lockRef: scopeLock,
        orderId: order.id,
        currentStatus: order.status,
        reason: cancelReason,
        cancelFn: (id, reason) =>
          apiRequest<OrderResponse>(`/api/orders/${encodeURIComponent(id)}/cancel`, {
            method: "POST",
            body: reason !== null ? { reason } : {},
            token: activeToken,
          }),
        refreshOrder: () => {
          if (!isStillCurrentScope()) {
            return Promise.resolve(null);
          }
          return fetchOrder({ force: true, throwOnError: true });
        },
        extractStatus: (err) => ({
          status: err instanceof ApiError ? err.status : null,
          message: err instanceof ApiError ? err.message : null,
        }),
      });

      if (!isStillCurrentScope() || result.outcome === "blocked") {
        return;
      }

      const next = applyCancelResultToOrderState(result, currentSnapshot);
      setOrder(next.order);
      setNotFound(next.notFound);
      setLoadError(next.loadError);
      setShowCancelConfirm(next.showCancelConfirm);
      setCancelReason(next.cancelReason);
      setCancelError(next.cancelError);
      setCancelWarning(next.cancelWarning);
      setCancelSuccess(next.cancelSuccess);
      if (next.updateTimestamp) {
        setLastUpdatedAt(new Date().toISOString());
      }
      if (next.shouldRefreshProfile) {
        void refreshProfile().catch(() => undefined);
      }
    } finally {
      if (isStillCurrentScope()) {
        setIsCancelling(false);
      }
    }
  }

  const statusMeta = order ? getOrderStatusMeta(order.status) : null;
  const cancellable = order ? isOrderCancellable(order.status) : false;
  const restaurantLabel = order
    ? resolveRestaurantDisplayName(order.restaurant_id, restaurantNames)
    : "";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          href="/orders"
          className="inline-flex items-center gap-1.5 text-sm font-medium text-stone-600 transition-colors hover:text-stone-900"
        >
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          Back to My Orders
        </Link>

        <div className="flex items-center gap-3">
          {lastUpdatedAt ? (
            <span className="text-xs text-stone-500">
              Updated {formatDateTime(lastUpdatedAt)}
            </span>
          ) : null}
          {orderId ? (
            <button
              type="button"
              onClick={() => void fetchOrder()}
              disabled={isLoading || isRefreshing || isCancelling}
              className="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3.5 py-2 text-xs font-semibold text-stone-800 shadow-xs transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-60"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              <span>{isRefreshing ? "Refreshing..." : "Refresh status"}</span>
            </button>
          ) : null}
        </div>
      </div>

      {isLoading && !order ? (
        <div className="flex min-h-[45vh] flex-col items-center justify-center gap-2 rounded-2xl border border-stone-200 bg-white text-stone-500">
          <Loader2 className="h-6 w-6 animate-spin text-orange-600" aria-hidden="true" />
          <p className="text-sm font-medium">Loading order details...</p>
        </div>
      ) : null}

      {loadError && !order ? (
        <div
          role="alert"
          className="rounded-2xl border border-red-200 bg-red-50 p-6 text-center text-red-900"
        >
          <AlertTriangle className="mx-auto h-7 w-7 text-red-600" aria-hidden="true" />
          <h1 className="mt-2 text-base font-semibold">
            {notFound ? "Order not found" : "Could not load order"}
          </h1>
          <p className="mt-1 text-sm text-red-800">{loadError}</p>
          <div className="mt-4 flex flex-wrap items-center justify-center gap-2.5">
            {!notFound && orderId ? (
              <button
                type="button"
                onClick={() => void fetchOrder({ force: true })}
                className="rounded-xl bg-red-700 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-red-800"
              >
                Retry
              </button>
            ) : null}
            <Link
              href="/orders"
              className="rounded-xl border border-red-300 bg-white px-4 py-2 text-xs font-semibold text-red-800 transition-colors hover:bg-red-100"
            >
              Return to My Orders
            </Link>
          </div>
        </div>
      ) : null}

      {order && statusMeta ? (
        <>
          {loadError ? (
            <div
              role="alert"
              className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950"
            >
              {loadError} Showing the last loaded order details.
            </div>
          ) : null}

          {cancelSuccess ? (
            <div
              role="status"
              className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-950"
            >
              <CheckCircle2
                className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600"
                aria-hidden="true"
              />
              <p className="font-medium">{cancelSuccess}</p>
            </div>
          ) : null}

          {cancelWarning ? (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-amber-300 bg-amber-50 px-4 py-3 text-xs text-amber-950"
            >
              <AlertTriangle
                className="mt-0.5 h-4 w-4 shrink-0 text-amber-700"
                aria-hidden="true"
              />
              <p>{cancelWarning}</p>
            </div>
          ) : null}

          {cancelError && !showCancelConfirm ? (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-xs font-medium text-red-800"
            >
              <XCircle
                className="mt-0.5 h-4 w-4 shrink-0 text-red-600"
                aria-hidden="true"
              />
              <p>{cancelError}</p>
            </div>
          ) : null}

          {/* Authoritative Current Order Status Banner */}
          <section
            aria-label="Current order status"
            className={`rounded-2xl border p-6 shadow-xs ${
              order.status === "CANCELLED"
                ? "border-red-200 bg-red-50/70"
                : order.status === "DELIVERED"
                  ? "border-emerald-200 bg-emerald-50/70"
                  : "border-stone-200 bg-white"
            }`}
          >
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2.5">
                  <h1 className="text-xl font-bold tracking-tight text-stone-900">
                    {restaurantLabel}
                  </h1>
                  <OrderStatusBadge status={order.status} />
                </div>
                <p className="text-sm text-stone-700">{statusMeta.description}</p>
                <p className="font-mono text-xs text-stone-500">Order ID: {order.id}</p>
                {order.status === "CANCELLED" ? (
                  <div className="mt-2 rounded-xl border border-red-200 bg-white/80 px-3.5 py-2.5 text-xs text-red-900">
                    {order.cancelled_at ? (
                      <p>
                        <span className="font-semibold">Cancelled at:</span>{" "}
                        {formatDateTime(order.cancelled_at)}
                      </p>
                    ) : null}
                    <p className="mt-0.5">
                      <span className="font-semibold">Reason:</span>{" "}
                      {order.cancellation_reason || "No reason provided"}
                    </p>
                  </div>
                ) : null}
              </div>

              {cancellable && !showCancelConfirm ? (
                <button
                  type="button"
                  onClick={() => {
                    setCancelError(null);
                    setCancelWarning(null);
                    setShowCancelConfirm(true);
                  }}
                  disabled={isCancelling}
                  className="inline-flex shrink-0 items-center justify-center gap-1.5 rounded-xl border border-red-300 bg-white px-4 py-2 text-xs font-semibold text-red-700 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <XCircle className="h-4 w-4" aria-hidden="true" />
                  Cancel Order
                </button>
              ) : null}
            </div>

            {cancellable && showCancelConfirm ? (
              <div className="mt-5 rounded-xl border border-red-200 bg-red-50/70 p-4">
                <p className="text-sm font-semibold text-red-950">
                  Are you sure you want to cancel this order?
                </p>
                <p className="mt-1 text-xs text-red-900">
                  Cancellation is only allowed before preparation starts and cannot be undone.
                </p>
                <div className="mt-3">
                  <label
                    htmlFor="cancel-reason"
                    className="block text-xs font-medium text-red-950"
                  >
                    Reason (optional)
                  </label>
                  <textarea
                    id="cancel-reason"
                    rows={3}
                    maxLength={MAX_CANCEL_REASON_LENGTH}
                    value={cancelReason}
                    onChange={(e) => setCancelReason(e.target.value)}
                    disabled={isCancelling}
                    placeholder="e.g., Ordered by mistake"
                    className="mt-1 w-full rounded-lg border border-red-200 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-red-400 focus:ring-2 focus:ring-red-100 disabled:opacity-60"
                  />
                  <div className="mt-1 flex justify-end text-[11px] text-red-800">
                    {cancelReason.length}/{MAX_CANCEL_REASON_LENGTH}
                  </div>
                </div>
                {cancelError ? (
                  <p
                    role="alert"
                    className="mt-2 rounded-lg border border-red-300 bg-white px-3 py-2 text-xs font-medium text-red-800"
                  >
                    {cancelError}
                  </p>
                ) : null}
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => void handleConfirmCancel()}
                    disabled={isCancelling}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-red-600 px-4 py-2 text-xs font-semibold text-white transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {isCancelling ? (
                      <>
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                        Cancelling...
                      </>
                    ) : (
                      "Confirm Cancellation"
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setShowCancelConfirm(false);
                      setCancelError(null);
                    }}
                    disabled={isCancelling}
                    className="rounded-xl border border-stone-300 bg-white px-4 py-2 text-xs font-semibold text-stone-700 transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    Keep Order
                  </button>
                </div>
              </div>
            ) : null}
          </section>

          {/* Lifecycle Progress Stepper + Separate Historical Status Events */}
          <OrderTimeline status={order.status} statusEvents={order.status_events} />

          {/* Order Items & Delivery Summary */}
          <div className="grid gap-5 lg:grid-cols-3">
            <section className="rounded-2xl border border-stone-200 bg-white p-5 shadow-xs lg:col-span-2">
              <h2 className="text-sm font-semibold text-stone-900">Items Ordered</h2>
              <ul className="mt-3 divide-y divide-stone-100 text-sm">
                {order.items.map((item) => (
                  <li key={item.id} className="flex items-start justify-between gap-3 py-3">
                    <div className="min-w-0">
                      <p className="font-medium text-stone-900">
                        {item.quantity}× {item.dish_name_snapshot}
                      </p>
                      <p className="mt-0.5 text-xs text-stone-500">
                        {formatINR(item.unit_price_snapshot)} each
                      </p>
                    </div>
                    <span className="shrink-0 font-semibold text-stone-900">
                      {formatINR(item.line_total)}
                    </span>
                  </li>
                ))}
              </ul>
              <div className="mt-3 space-y-1.5 border-t border-stone-200 pt-3 text-sm">
                <div className="flex justify-between text-stone-600">
                  <span>Subtotal</span>
                  <span>{formatINR(order.subtotal)}</span>
                </div>
                <div className="flex justify-between font-bold text-stone-900">
                  <span>Total (₹0 delivery fee)</span>
                  <span>{formatINR(order.total)}</span>
                </div>
              </div>
            </section>

            <section className="space-y-4 rounded-2xl border border-stone-200 bg-white p-5 shadow-xs">
              <h2 className="text-sm font-semibold text-stone-900">Delivery &amp; Timing</h2>
              <div className="space-y-3 text-xs text-stone-600">
                <div className="flex items-start gap-2">
                  <MapPin className="mt-0.5 h-4 w-4 shrink-0 text-stone-400" aria-hidden="true" />
                  <div>
                    <p className="font-medium text-stone-800">Delivery address</p>
                    <p className="mt-0.5">
                      {order.delivery_address_snapshot || order.delivery_city_snapshot || "Not specified"}
                      {order.delivery_address_snapshot && order.delivery_city_snapshot
                        ? `, ${order.delivery_city_snapshot}`
                        : ""}
                    </p>
                  </div>
                </div>
                <div className="flex items-start gap-2">
                  <Clock className="mt-0.5 h-4 w-4 shrink-0 text-stone-400" aria-hidden="true" />
                  <div>
                    <p className="font-medium text-stone-800">Estimated delivery time</p>
                    <p className="mt-0.5">
                      {formatEta(order.eta_minutes, order.eta_basis)}
                      {order.eta_basis ? ` · ${formatEtaBasis(order.eta_basis)}` : ""}
                    </p>
                  </div>
                </div>
                <div className="border-t border-stone-100 pt-3 space-y-1 text-[11px] text-stone-500">
                  <p>
                    <span className="font-medium text-stone-700">Placed:</span>{" "}
                    {formatDateTime(order.created_at)}
                  </p>
                  <p>
                    <span className="font-medium text-stone-700">Last change:</span>{" "}
                    {formatDateTime(order.updated_at)}
                  </p>
                </div>
              </div>
            </section>
          </div>
        </>
      ) : null}
    </div>
  );
}

export default function OrderDetailPage() {
  return (
    <ProtectedRoute>
      <OrderDetailContent />
    </ProtectedRoute>
  );
}
