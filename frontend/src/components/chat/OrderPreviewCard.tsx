"use client";

import {
  AlertTriangle,
  Clock,
  ExternalLink,
  Loader2,
  ReceiptText,
  ShieldAlert,
} from "lucide-react";

import { formatDateTime, formatEta, formatEtaBasis, formatINR } from "@/lib/format";
import { formatRemainingTime, isConfirmationExpired } from "@/lib/orderApproval";
import type { OrderPreviewItemResponse } from "@/lib/types";

export interface OrderPreviewSummaryData {
  restaurant_id: string | null;
  items: OrderPreviewItemResponse[];
  subtotal: number;
  total: number;
  delivery_address: string;
  delivery_city: string;
  eta_minutes: number | null;
  eta_basis: string | null;
  default_budget: number | null;
  exceeds_default_budget: boolean;
  requires_extra_confirmation: boolean;
  expires_at: string | null;
  warnings: string[];
  validation_errors: string[];
}

interface OrderPreviewCardProps {
  mode: "chat" | "checkout";
  preview: OrderPreviewSummaryData;
  restaurantName?: string | null;
  nowMs?: number;
  isSuperseded?: boolean;
  isPlacing?: boolean;
  canPlace?: boolean;
  approvalUrl?: string | null;
  errorMessage?: string | null;
  warningMessage?: string | null;
  onPlaceOrder?: () => void;
  onRefreshPreview?: () => void;
  onDismiss?: () => void;
}

export function OrderPreviewCard({
  mode,
  preview,
  restaurantName = null,
  nowMs,
  isSuperseded = false,
  isPlacing = false,
  canPlace = false,
  approvalUrl = null,
  errorMessage = null,
  warningMessage = null,
  onPlaceOrder,
  onRefreshPreview,
  onDismiss,
}: OrderPreviewCardProps) {
  const effectiveNow = nowMs ?? Date.now();
  const expired = preview.expires_at ? isConfirmationExpired(preview.expires_at, effectiveNow) : false;
  const remaining = preview.expires_at ? formatRemainingTime(preview.expires_at, effectiveNow) : null;
  const hasValidationErrors = preview.validation_errors.length > 0;
  const placeDisabled =
    !canPlace || isSuperseded || expired || isPlacing || hasValidationErrors;

  const heading =
    mode === "chat"
      ? "Chat Preview (Display Only)"
      : isSuperseded
        ? "Checkout Preview (Outdated)"
        : "Checkout Preview";

  return (
    <div
      className={`mt-3 rounded-xl border p-3.5 text-stone-900 ${
        isSuperseded || expired
          ? "border-stone-300 bg-stone-50"
          : "border-orange-200 bg-orange-50/70"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p
          className={`flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide ${
            isSuperseded || expired ? "text-stone-600" : "text-orange-800"
          }`}
        >
          <ReceiptText className="h-3.5 w-3.5" aria-hidden="true" />
          {heading}
        </p>
        <span className="text-sm font-bold text-stone-900">{formatINR(preview.total)}</span>
      </div>

      {restaurantName || preview.restaurant_id ? (
        <p className="mt-1.5 text-xs font-medium text-stone-800">
          {restaurantName ?? `Restaurant ${preview.restaurant_id}`}
        </p>
      ) : null}

      {preview.items.length > 0 ? (
        <ul className="mt-2 space-y-1.5 border-t border-stone-200/80 pt-2 text-xs text-stone-700">
          {preview.items.map((item) => (
            <li key={item.dish_id} className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="truncate font-medium text-stone-900">
                  {item.quantity}× {item.name}
                </p>
                <p className="text-[11px] text-stone-500">
                  {formatINR(item.unit_price)} each
                </p>
              </div>
              <span className="shrink-0 font-medium text-stone-900">
                {formatINR(item.line_total)}
              </span>
            </li>
          ))}
        </ul>
      ) : null}

      <div className="mt-2.5 space-y-1 border-t border-stone-200/80 pt-2 text-[11px] text-stone-600">
        <div className="flex justify-between">
          <span>Subtotal</span>
          <span className="font-medium text-stone-800">{formatINR(preview.subtotal)}</span>
        </div>
        <div className="flex justify-between text-xs font-bold text-stone-900">
          <span>Total (₹0 delivery fee)</span>
          <span>{formatINR(preview.total)}</span>
        </div>
      </div>

      <div className="mt-2.5 grid gap-1 border-t border-stone-200/80 pt-2 text-[11px] text-stone-600">
        <p>
          <span className="font-medium text-stone-700">Delivery:</span>{" "}
          {preview.delivery_address || preview.delivery_city || "Not set"}
          {preview.delivery_address && preview.delivery_city
            ? `, ${preview.delivery_city}`
            : ""}
        </p>
        <p>
          <span className="font-medium text-stone-700">ETA:</span>{" "}
          {formatEta(preview.eta_minutes, preview.eta_basis)} ({formatEtaBasis(preview.eta_basis)})
        </p>
        {preview.expires_at ? (
          <p className="flex items-center gap-1">
            <Clock className="h-3 w-3 shrink-0 text-stone-500" aria-hidden="true" />
            <span className="font-medium text-stone-700">Expires:</span>{" "}
            <span>{formatDateTime(preview.expires_at)}</span>
            {remaining ? (
              <span
                className={`ml-1 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                  expired
                    ? "bg-red-100 text-red-800"
                    : "bg-white text-stone-700"
                }`}
              >
                {expired ? "Expired" : `${remaining} left`}
              </span>
            ) : null}
          </p>
        ) : null}
      </div>

      {isSuperseded ? (
        <p className="mt-2.5 flex items-start gap-1.5 rounded-lg border border-stone-300 bg-white px-2.5 py-2 text-[11px] text-stone-700">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-stone-500" aria-hidden="true" />
          <span>
            This preview is outdated because your cart changed or a newer preview was created.
            Generate a fresh checkout preview before placing an order.
          </span>
        </p>
      ) : null}

      {preview.requires_extra_confirmation && !isSuperseded ? (
        <div className="mt-2.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-950">
          <p className="flex items-start gap-1.5 font-medium">
            <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
            <span>
              High-value order (&gt; ₹2,000): separate interactive browser approval is required
              before placement. Approval alone does not place the order.
            </span>
          </p>
          {mode === "checkout" && approvalUrl && !expired && !hasValidationErrors ? (
            <a
              href={approvalUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="mt-2 inline-flex w-full items-center justify-center gap-1.5 rounded-lg border border-amber-400 bg-white px-3 py-1.5 text-xs font-semibold text-amber-950 transition-colors hover:bg-amber-100"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              Open Browser Approval Page
            </a>
          ) : null}
        </div>
      ) : null}

      {preview.warnings.length > 0 ? (
        <ul className="mt-2 space-y-1 text-[11px] text-amber-900">
          {preview.warnings.map((warning, idx) => (
            <li key={`${idx}-${warning.slice(0, 12)}`}>Warning: {warning}</li>
          ))}
        </ul>
      ) : null}

      {preview.validation_errors.length > 0 ? (
        <ul className="mt-2 space-y-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 text-[11px] font-medium text-red-800">
          {preview.validation_errors.map((errMsg, idx) => (
            <li key={`${idx}-${errMsg.slice(0, 12)}`}>Blocked: {errMsg}</li>
          ))}
        </ul>
      ) : null}

      {warningMessage ? (
        <p
          role="alert"
          className="mt-2 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-950"
        >
          {warningMessage}
        </p>
      ) : null}

      {errorMessage ? (
        <p
          role="alert"
          className="mt-2 rounded-lg border border-red-200 bg-red-50 px-2.5 py-2 text-[11px] font-medium text-red-800"
        >
          {errorMessage}
        </p>
      ) : null}

      {mode === "chat" ? (
        <p className="mt-2.5 text-[11px] text-stone-600">
          Chat previews are display-only and separate from checkout. To place this order, click{" "}
          <strong className="font-semibold text-stone-800">Checkout &amp; Review Order</strong> in
          the Live Cart panel.
        </p>
      ) : (
        <div className="mt-3 space-y-2">
          {onPlaceOrder && !isSuperseded && !expired && !hasValidationErrors ? (
            <button
              type="button"
              onClick={onPlaceOrder}
              disabled={placeDisabled}
              className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-orange-600 px-3.5 py-2.5 text-xs font-semibold text-white shadow-xs transition-colors hover:bg-orange-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isPlacing ? (
                <>
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  Placing Order...
                </>
              ) : (
                "Place Order"
              )}
            </button>
          ) : null}

          <div className="flex items-center gap-2">
            {onRefreshPreview ? (
              <button
                type="button"
                onClick={onRefreshPreview}
                disabled={isPlacing}
                className="flex-1 rounded-lg border border-stone-300 bg-white px-2.5 py-1.5 text-[11px] font-semibold text-stone-700 transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Refresh Checkout Preview
              </button>
            ) : null}
            {onDismiss ? (
              <button
                type="button"
                onClick={onDismiss}
                disabled={isPlacing}
                className="rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-stone-600 transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-50"
              >
                Close
              </button>
            ) : null}
          </div>
        </div>
      )}
    </div>
  );
}
