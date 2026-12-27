"use client";

import {
  AlertTriangle,
  Clock,
  Loader2,
  Minus,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShoppingBag,
  Trash2,
} from "lucide-react";

import { useCart } from "@/context/CartContext";
import { formatEta, formatEtaBasis, formatINR } from "@/lib/format";

const MAX_ITEM_QTY = 50;

export function LiveCartPanel() {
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
    refreshCartPreview,
    updateItemQuantity,
    removeItem,
    clearCart,
    clearMutationFeedback,
  } = useCart();

  const items = cartPreview?.items ?? [];
  const isEmpty = items.length === 0;
  const isClearing = mutatingDishIds.has("__clear__");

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
                const itemBusy = mutatingDishIds.has(item.dish_id) || isClearing;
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

            <div className="border-t border-stone-100 pt-3">
              <button
                type="button"
                onClick={() => void clearCart()}
                disabled={isMutating}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl border border-stone-200 px-3 py-2 text-xs font-semibold text-stone-700 transition-colors hover:border-red-200 hover:bg-red-50 hover:text-red-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isClearing ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{isClearing ? "Clearing..." : "Clear Cart"}</span>
              </button>
              <p className="mt-2 text-center text-[10px] text-stone-400">
                To add dishes or preview an order, ask Genie in chat.
              </p>
            </div>
          </>
        )}
      </div>
    </aside>
  );
}
