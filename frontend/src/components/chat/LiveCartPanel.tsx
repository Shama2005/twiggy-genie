"use client";

/**
 * LiveCartPanel with deterministic Direct REST checkout:
 * - POST /api/orders/preview creates a confirmation whose raw `confirmation_id` and
 *   validated `approval_url` stay strictly in React memory (never persisted to storage).
 * - POST /api/orders/place runs only after an explicit user click, with duplicate-click
 *   locking and zero automatic retries.
 * - Completely separate from Genie chat previews (never reuses server-held confirmations).
 */

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Loader2,
  Minus,
  Plus,
  ReceiptText,
  RefreshCw,
  ShieldAlert,
  ShoppingBag,
  Trash2,
} from "lucide-react";

import { OrderPreviewCard } from "@/components/chat/OrderPreviewCard";
import { useAuth } from "@/context/AuthContext";
import { useCart } from "@/context/CartContext";
import { ApiError, apiRequest } from "@/lib/api";
import { formatEta, formatEtaBasis, formatINR } from "@/lib/format";
import {
  evaluateCheckoutPreviewResult,
  executePlaceOrderOnce,
  isCheckoutPreviewSuperseded,
} from "@/lib/orderApproval";
import type { OrderPreviewResponse, OrderResponse } from "@/lib/types";

const MAX_ITEM_QTY = 50;

interface CheckoutState {
  preview: OrderPreviewResponse;
  /** Raw confirmation_id held strictly in memory until consumed, superseded, or cleared. */
  confirmationId: string | null;
  /** Same-origin validated approval URL held strictly in memory for high-value orders. */
  approvalUrl: string | null;
  /** Mutation sequence captured immediately before requesting this checkout preview. */
  previewMutationSeq: number;
  isSuperseded: boolean;
  errorMessage: string | null;
  warningMessage: string | null;
}

export function LiveCartPanel() {
  const { token, refreshProfile } = useAuth();
  const {
    cartPreview,
    restaurantSummary,
    isLoading,
    isRefreshing,
    isMutating,
    mutatingDishIds,
    error,
    mutationError,
    mutationWarning,
    isStale,
    cartMutationSeq,
    refreshCartPreview,
    refreshCartPreviewWithStatus,
    updateItemQuantity,
    removeItem,
    clearCart,
    clearMutationFeedback,
  } = useCart();

  const [checkout, setCheckout] = useState<CheckoutState | null>(null);
  const [isPreviewingCheckout, setIsPreviewingCheckout] = useState(false);
  const [isPlacingOrder, setIsPlacingOrder] = useState(false);
  const [checkoutBannerError, setCheckoutBannerError] = useState<string | null>(null);
  const [placedOrder, setPlacedOrder] = useState<OrderResponse | null>(null);
  const [placedOrderRefreshWarning, setPlacedOrderRefreshWarning] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const previewingRef = useRef(false);
  const placingLockRef = useRef(false);
  const lastMutationSeqRef = useRef(cartMutationSeq);
  const cartMutationSeqRef = useRef(cartMutationSeq);
  cartMutationSeqRef.current = cartMutationSeq;
  const cartPreviewRef = useRef(cartPreview);
  cartPreviewRef.current = cartPreview;
  const tokenRef = useRef(token);
  tokenRef.current = token;

  const items = cartPreview?.items ?? [];
  const isEmpty = items.length === 0;
  const isClearing = mutatingDishIds.has("__clear__");

  // Tick expiry countdown only while an active non-superseded checkout preview exists.
  useEffect(() => {
    if (!checkout || checkout.isSuperseded || !checkout.preview.expires_at) {
      return;
    }
    setNowMs(Date.now());
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [checkout]);

  // Clear checkout secrets if user signs out.
  useEffect(() => {
    if (!token) {
      setCheckout(null);
      setPlacedOrder(null);
      setPlacedOrderRefreshWarning(null);
      setCheckoutBannerError(null);
    }
  }, [token]);

  // Mark active checkout preview superseded on any cart mutation or version/total/restaurant change.
  useEffect(() => {
    const prevLastSeq = lastMutationSeqRef.current;
    lastMutationSeqRef.current = cartMutationSeq;

    if (!checkout || checkout.isSuperseded) {
      return;
    }

    const superseded = isCheckoutPreviewSuperseded({
      capturedMutationSeq: checkout.previewMutationSeq,
      lastMutationSeq: prevLastSeq,
      currentMutationSeq: cartMutationSeq,
      preview: checkout.preview,
      cartPreview,
    });

    if (superseded) {
      setCheckout((prev) =>
        prev
          ? {
              ...prev,
              confirmationId: null,
              approvalUrl: null,
              isSuperseded: true,
              warningMessage:
                prev.warningMessage ??
                "Your cart changed after this checkout preview was created. Refresh the checkout preview before placing an order.",
            }
          : null,
      );
    }
  }, [cartMutationSeq, cartPreview, checkout]);

  const startCheckoutPreview = useCallback(async () => {
    if (previewingRef.current || placingLockRef.current) {
      return;
    }
    const activeToken = tokenRef.current;
    if (!activeToken) {
      setCheckoutBannerError("Your session has expired. Please sign in again.");
      void refreshProfile().catch(() => undefined);
      return;
    }

    const capturedMutationSeq = cartMutationSeqRef.current;
    const cartSnapshotBefore = cartPreviewRef.current;

    previewingRef.current = true;
    setIsPreviewingCheckout(true);
    setCheckoutBannerError(null);
    setPlacedOrder(null);
    setPlacedOrderRefreshWarning(null);
    clearMutationFeedback();

    // Immediately drop any previous preview confirmation before requesting a new one.
    setCheckout(null);

    try {
      const preview = await apiRequest<OrderPreviewResponse>("/api/orders/preview", {
        method: "POST",
        token: activeToken,
      });

      if (tokenRef.current !== activeToken) {
        return;
      }

      const expectedOrigin = typeof window !== "undefined" ? window.location.origin : null;
      const evaluated = evaluateCheckoutPreviewResult({
        preview,
        expectedOrigin,
        capturedMutationSeq,
        currentMutationSeq: cartMutationSeqRef.current,
      });

      const latestCart = cartPreviewRef.current;
      const cartChangedInFlight =
        latestCart !== cartSnapshotBefore &&
        (!latestCart ||
          latestCart.cart_id !== preview.cart_id ||
          latestCart.cart_version !== preview.cart_version ||
          latestCart.restaurant_id !== preview.restaurant_id ||
          latestCart.total !== preview.total);

      setNowMs(Date.now());
      if (cartChangedInFlight && !evaluated.isSuperseded) {
        setCheckout({
          preview,
          confirmationId: null,
          approvalUrl: null,
          previewMutationSeq: capturedMutationSeq,
          isSuperseded: true,
          errorMessage: null,
          warningMessage:
            "Your cart changed while this checkout preview was loading. Refresh the checkout preview before placing an order.",
        });
        return;
      }

      setCheckout({
        preview,
        confirmationId: evaluated.confirmationId,
        approvalUrl: evaluated.approvalUrl,
        previewMutationSeq: capturedMutationSeq,
        isSuperseded: evaluated.isSuperseded,
        errorMessage: evaluated.errorMessage,
        warningMessage: evaluated.warningMessage,
      });
    } catch (err: unknown) {
      if (tokenRef.current !== activeToken) {
        return;
      }
      if (err instanceof ApiError && err.status === 401) {
        setCheckoutBannerError("Your session has expired. Please sign in again.");
        void refreshProfile().catch(() => undefined);
      } else if (err instanceof ApiError) {
        setCheckoutBannerError(err.message);
      } else {
        setCheckoutBannerError("Unable to create checkout preview right now.");
      }
      await refreshCartPreview();
    } finally {
      previewingRef.current = false;
      setIsPreviewingCheckout(false);
    }
  }, [clearMutationFeedback, refreshCartPreview, refreshProfile]);

  const handlePlaceOrder = useCallback(async () => {
    if (!checkout || !token) {
      return;
    }

    setIsPlacingOrder(true);
    setCheckoutBannerError(null);
    setPlacedOrderRefreshWarning(null);
    setCheckout((prev) =>
      prev ? { ...prev, errorMessage: null, warningMessage: null } : null,
    );

    try {
      const result = await executePlaceOrderOnce({
        lockRef: placingLockRef,
        confirmationId: checkout.confirmationId,
        expiresAt: checkout.preview.expires_at,
        hasValidationErrors: checkout.preview.validation_errors.length > 0,
        isSuperseded: checkout.isSuperseded,
        hasPlacedOrder: Boolean(placedOrder),
        requiresExtraConfirmation: checkout.preview.requires_extra_confirmation,
        approvalUrl: checkout.approvalUrl,
        placeFn: (confirmationId) =>
          apiRequest<OrderResponse>("/api/orders/place", {
            method: "POST",
            body: { confirmation_id: confirmationId },
            token,
          }),
        refreshCart: async () => {
          const refreshRes = await refreshCartPreviewWithStatus();
          if (!refreshRes.skipped && !refreshRes.ok) {
            throw new Error(refreshRes.errorMessage ?? "Cart refresh failed.");
          }
        },
        extractStatus: (err) => {
          if (err instanceof ApiError) {
            return { status: err.status, message: err.message };
          }
          return { status: null, message: null };
        },
      });

      if (result.outcome === "placed" && result.order) {
        setPlacedOrder(result.order);
        setPlacedOrderRefreshWarning(result.refreshWarning ?? null);
        setCheckout(null);
        return;
      }

      if (result.outcome === "error" && result.error) {
        if (result.error.kind === "auth_expired") {
          void refreshProfile().catch(() => undefined);
        }
        const combinedWarning = result.error.uncertain
          ? [result.error.message, result.refreshWarning].filter(Boolean).join(" ")
          : (result.refreshWarning ?? null);
        setCheckout((prev) => {
          if (!prev) {
            return null;
          }
          return {
            ...prev,
            confirmationId: result.error!.clearConfirmation ? null : prev.confirmationId,
            approvalUrl: result.error!.clearConfirmation ? null : prev.approvalUrl,
            errorMessage: result.error!.uncertain ? null : result.error!.message,
            warningMessage: combinedWarning,
          };
        });
      }
    } finally {
      setIsPlacingOrder(false);
    }
  }, [checkout, placedOrder, refreshCartPreviewWithStatus, refreshProfile, token]);

  return (
    <aside
      aria-label="Live Cart"
      className="flex flex-col rounded-2xl border border-stone-200 bg-white shadow-xs"
    >
      <div className="flex items-center justify-between border-b border-stone-100 px-4 py-3.5">
        <div className="flex items-center gap-2">
          <ShoppingBag className="h-4 w-4 text-orange-600" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-stone-900">Live Cart</h2>
          {!isEmpty ? (
            <span className="rounded-full bg-orange-50 px-2 py-0.5 text-xs font-semibold text-orange-700">
              {items.reduce((sum, item) => sum + item.quantity, 0)}
            </span>
          ) : null}
        </div>

        <button
          type="button"
          onClick={() => {
            clearMutationFeedback();
            void refreshCartPreview();
          }}
          disabled={isLoading || isRefreshing}
          className="inline-flex items-center gap-1 rounded-lg border border-stone-200 px-2.5 py-1 text-xs font-medium text-stone-600 transition-colors hover:bg-stone-50 hover:text-stone-900 disabled:cursor-not-allowed disabled:opacity-60"
          title="Refresh cart preview"
        >
          <RefreshCw
            className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          <span>Refresh</span>
        </button>
      </div>

      <div className="flex-1 space-y-3 p-4">
        {placedOrder ? (
          <div
            role="status"
            className="rounded-xl border border-emerald-200 bg-emerald-50 p-3.5 text-xs text-emerald-950"
          >
            <div className="flex items-center gap-2 font-semibold text-emerald-900">
              <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" aria-hidden="true" />
              <span>Order placed ({placedOrder.status})</span>
            </div>
            <p className="mt-1.5 font-mono text-[11px] text-emerald-800">
              Order ID: {placedOrder.id}
            </p>
            <p className="mt-1 text-emerald-900">
              Total: <strong>{formatINR(placedOrder.total)}</strong> · ETA:{" "}
              {formatEta(placedOrder.eta_minutes, placedOrder.eta_basis)}
            </p>
            <p className="mt-1 text-[11px] text-emerald-800">
              Delivery: {placedOrder.delivery_address_snapshot}
              {placedOrder.delivery_city_snapshot
                ? `, ${placedOrder.delivery_city_snapshot}`
                : ""}
            </p>
            {placedOrderRefreshWarning ? (
              <div
                role="alert"
                className="mt-2.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-950"
              >
                <p>{placedOrderRefreshWarning}</p>
                <button
                  type="button"
                  onClick={() => {
                    void refreshCartPreviewWithStatus().then((res) => {
                      if (res.ok && !res.skipped) {
                        setPlacedOrderRefreshWarning(null);
                      }
                    });
                  }}
                  className="mt-1 font-semibold underline hover:no-underline"
                >
                  Refresh cart now
                </button>
              </div>
            ) : null}
            <div className="mt-2.5 flex flex-wrap items-center gap-3">
              <Link
                href={`/orders/${encodeURIComponent(placedOrder.id)}`}
                className="inline-flex items-center rounded-lg bg-emerald-700 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors hover:bg-emerald-800"
              >
                Track Order
              </Link>
              <button
                type="button"
                onClick={() => {
                  setPlacedOrder(null);
                  setPlacedOrderRefreshWarning(null);
                }}
                className="text-[11px] font-semibold text-emerald-900 underline hover:no-underline"
              >
                Dismiss
              </button>
            </div>
          </div>
        ) : null}

        {error ? (
          <div
            role="alert"
            className="rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800"
          >
            <p className="font-medium">{error}</p>
            {isStale ? (
              <p className="mt-1 text-red-700">
                Showing last known cart data — it may be out of date.
              </p>
            ) : null}
            <button
              type="button"
              onClick={() => void refreshCartPreview()}
              className="mt-2 font-semibold underline hover:no-underline"
            >
              Retry refresh
            </button>
          </div>
        ) : null}

        {mutationWarning ? (
          <div
            role="alert"
            className="rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-950"
          >
            {mutationWarning}
          </div>
        ) : null}

        {mutationError ? (
          <div
            role="alert"
            className="rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800"
          >
            {mutationError}
          </div>
        ) : null}

        {checkoutBannerError ? (
          <div
            role="alert"
            className="rounded-xl border border-red-200 bg-red-50 px-3 py-2.5 text-xs text-red-800"
          >
            {checkoutBannerError}
          </div>
        ) : null}

        {isLoading && !cartPreview ? (
          <div className="flex items-center justify-center gap-2 py-10 text-xs text-stone-500">
            <Loader2 className="h-4 w-4 animate-spin text-orange-600" aria-hidden="true" />
            Loading cart...
          </div>
        ) : isEmpty ? (
          <div className="py-10 text-center">
            <ShoppingBag className="mx-auto h-8 w-8 text-stone-300" aria-hidden="true" />
            <p className="mt-2 text-sm font-medium text-stone-700">Your cart is empty</p>
            <p className="mt-1 text-xs text-stone-500">
              Ask Genie to search restaurants and add safe dishes to your cart.
            </p>
          </div>
        ) : (
          <>
            <div className="rounded-xl border border-stone-200 bg-stone-50/70 p-3">
              <p className="text-xs font-semibold text-stone-900">
                {restaurantSummary?.name ?? `Restaurant ${cartPreview?.restaurant_id ?? ""}`}
              </p>
              {restaurantSummary ? (
                <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-stone-600">
                  <span>{restaurantSummary.cuisine}</span>
                  <span>·</span>
                  <span
                    className={
                      restaurantSummary.is_available_now
                        ? "font-medium text-emerald-700"
                        : "font-medium text-red-700"
                    }
                  >
                    {restaurantSummary.is_available_now
                      ? "Open now"
                      : restaurantSummary.availability_reason || "Currently closed"}
                  </span>
                </div>
              ) : null}
              {restaurantSummary?.description_flagged ? (
                <p className="mt-2 flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0 text-amber-600" aria-hidden="true" />
                  <span>
                    Restaurant description flagged as suspicious untrusted text. Displayed safely.
                  </span>
                </p>
              ) : null}
            </div>

            <ul className="space-y-2.5">
              {items.map((item) => {
                const itemBusy =
                  mutatingDishIds.has(item.dish_id) ||
                  isClearing ||
                  isPlacingOrder ||
                  isPreviewingCheckout;
                return (
                  <li
                    key={item.dish_id}
                    className="rounded-xl border border-stone-200 p-3 text-xs"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-stone-900">{item.name}</p>
                        <p className="mt-0.5 text-stone-500">
                          {formatINR(item.unit_price)} each
                        </p>
                      </div>
                      <p className="shrink-0 text-sm font-semibold text-stone-900">
                        {formatINR(item.line_total)}
                      </p>
                    </div>

                    <div className="mt-2.5 flex items-center justify-between gap-2">
                      <div className="inline-flex items-center rounded-lg border border-stone-200 bg-stone-50">
                        <button
                          type="button"
                          onClick={() => {
                            if (item.quantity <= 1) {
                              void removeItem(item.dish_id);
                            } else {
                              void updateItemQuantity(item.dish_id, item.quantity - 1);
                            }
                          }}
                          disabled={itemBusy}
                          aria-label={`Decrease quantity of ${item.name}`}
                          className="p-1.5 text-stone-600 transition-colors hover:text-stone-900 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <Minus className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                        <span className="min-w-[2rem] text-center text-xs font-semibold text-stone-900">
                          {item.quantity}
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            void updateItemQuantity(item.dish_id, item.quantity + 1)
                          }
                          disabled={itemBusy || item.quantity >= MAX_ITEM_QTY}
                          aria-label={`Increase quantity of ${item.name}`}
                          className="p-1.5 text-stone-600 transition-colors hover:text-stone-900 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                        </button>
                      </div>

                      <button
                        type="button"
                        onClick={() => void removeItem(item.dish_id)}
                        disabled={itemBusy}
                        className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs font-medium text-red-700 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        Remove
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>

            {cartPreview ? (
              <div className="space-y-2 border-t border-stone-100 pt-3 text-xs">
                <div className="flex justify-between text-stone-600">
                  <span>Subtotal</span>
                  <span>{formatINR(cartPreview.subtotal)}</span>
                </div>
                <div className="flex justify-between text-sm font-bold text-stone-900">
                  <span>Total (₹0 delivery fee)</span>
                  <span>{formatINR(cartPreview.total)}</span>
                </div>

                <div className="flex items-start gap-1.5 rounded-lg bg-stone-50 px-2.5 py-2 text-[11px] text-stone-600">
                  <Clock className="mt-0.5 h-3.5 w-3.5 shrink-0 text-stone-500" aria-hidden="true" />
                  <span>
                    <strong className="font-medium text-stone-800">
                      {formatEta(cartPreview.eta_minutes, cartPreview.eta_basis)}
                    </strong>{" "}
                    — {formatEtaBasis(cartPreview.eta_basis)}
                  </span>
                </div>

                {cartPreview.default_budget !== null ? (
                  <p
                    className={`rounded-lg px-2.5 py-1.5 text-[11px] font-medium ${
                      cartPreview.exceeds_default_budget
                        ? "border border-amber-200 bg-amber-50 text-amber-900"
                        : "bg-emerald-50 text-emerald-800"
                    }`}
                  >
                    {cartPreview.exceeds_default_budget
                      ? `Exceeds your default budget of ${formatINR(cartPreview.default_budget)}.`
                      : `Within your default budget of ${formatINR(cartPreview.default_budget)}.`}
                  </p>
                ) : null}

                {cartPreview.requires_extra_confirmation ? (
                  <p className="flex items-start gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-950">
                    <ShieldAlert
                      className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700"
                      aria-hidden="true"
                    />
                    <span>
                      High-value order (&gt; ₹2,000): separate interactive browser approval will
                      be required before placement.
                    </span>
                  </p>
                ) : null}

                {cartPreview.warnings.length > 0 ? (
                  <ul className="space-y-1 rounded-lg border border-amber-200 bg-amber-50/70 px-2.5 py-2 text-[11px] text-amber-900">
                    {cartPreview.warnings.map((warning, idx) => (
                      <li key={`${idx}-${warning.slice(0, 12)}`}>{warning}</li>
                    ))}
                  </ul>
                ) : null}

                {cartPreview.validation_errors.length > 0 ? (
                  <ul className="space-y-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 text-[11px] font-medium text-red-800">
                    {cartPreview.validation_errors.map((validationErr, idx) => (
                      <li key={`${idx}-${validationErr.slice(0, 12)}`}>{validationErr}</li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}

            <div className="space-y-2 border-t border-stone-100 pt-3">
              <button
                type="button"
                onClick={() => void startCheckoutPreview()}
                disabled={isMutating || isPreviewingCheckout || isPlacingOrder || isStale}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-stone-900 px-3 py-2.5 text-xs font-semibold text-white transition-colors hover:bg-stone-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isPreviewingCheckout ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    Preparing Checkout Preview...
                  </>
                ) : (
                  <>
                    <ReceiptText className="h-3.5 w-3.5" aria-hidden="true" />
                    Checkout &amp; Review Order
                  </>
                )}
              </button>

              <button
                type="button"
                onClick={() => void clearCart()}
                disabled={isMutating || isPreviewingCheckout || isPlacingOrder}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl border border-stone-200 px-3 py-2 text-xs font-semibold text-stone-700 transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isClearing ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{isClearing ? "Clearing..." : "Clear Cart"}</span>
              </button>
              <p className="text-center text-[10px] text-stone-400">
                Direct REST checkout places your order without invoking the AI model.
              </p>
            </div>
          </>
        )}

        {checkout ? (
          <OrderPreviewCard
            mode="checkout"
            preview={checkout.preview}
            restaurantName={
              restaurantSummary && restaurantSummary.id === checkout.preview.restaurant_id
                ? restaurantSummary.name
                : null
            }
            nowMs={nowMs}
            isSuperseded={checkout.isSuperseded}
            isPlacing={isPlacingOrder}
            canPlace={
              Boolean(checkout.confirmationId) &&
              (!checkout.preview.requires_extra_confirmation || Boolean(checkout.approvalUrl))
            }
            approvalUrl={checkout.approvalUrl}
            errorMessage={checkout.errorMessage}
            warningMessage={checkout.warningMessage}
            onPlaceOrder={() => void handlePlaceOrder()}
            onRefreshPreview={() => void startCheckoutPreview()}
            onDismiss={() => setCheckout(null)}
          />
        ) : null}
      </div>
    </aside>
  );
}
