"use client";

import { Check, Circle, History, X } from "lucide-react";

import { formatDateTime } from "@/lib/format";
import {
  buildLifecycleSteps,
  formatOrderActorLabel,
  getOrderStatusMeta,
} from "@/lib/orders";
import type { OrderStatus, OrderStatusEventResponse } from "@/lib/types";

interface OrderTimelineProps {
  status: OrderStatus;
  statusEvents: ReadonlyArray<OrderStatusEventResponse>;
}

export function OrderTimeline({ status, statusEvents }: OrderTimelineProps) {
  const lifecycle = buildLifecycleSteps(status, statusEvents);

  return (
    <div className="space-y-5">
      {/* Lifecycle Progress Stepper */}
      <section
        aria-label="Order lifecycle progress"
        className="rounded-2xl border border-stone-200 bg-white p-5 shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-stone-900">Order Progress</h2>
          {lifecycle.isCancelled ? (
            <span className="text-xs font-semibold text-red-700">
              {lifecycle.cancelledFromStatus
                ? `Cancelled after ${getOrderStatusMeta(lifecycle.cancelledFromStatus).label}`
                : "Cancelled"}
            </span>
          ) : lifecycle.isDelivered ? (
            <span className="text-xs font-semibold text-emerald-700">Completed</span>
          ) : null}
        </div>

        <ol className="mt-4 grid gap-3 sm:grid-cols-5">
          {lifecycle.steps.map((step, index) => {
            const isCompleted = step.state === "completed";
            const isCurrent = step.state === "current";
            const isCancelledAt = step.state === "cancelled_at";
            const isSkipped = step.state === "skipped";

            return (
              <li
                key={step.status}
                className={`flex items-center gap-2.5 rounded-xl border px-3 py-2.5 sm:flex-col sm:items-start sm:gap-1.5 ${
                  isCompleted
                    ? "border-emerald-200 bg-emerald-50/70"
                    : isCurrent
                      ? "border-orange-300 bg-orange-50/80"
                      : isCancelledAt
                        ? "border-red-300 bg-red-50/80"
                        : isSkipped
                          ? "border-stone-200/70 bg-stone-50/50 opacity-55"
                          : "border-stone-200 bg-stone-50/60"
                }`}
              >
                <div className="flex items-center gap-2">
                  <span
                    className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                      isCompleted
                        ? "bg-emerald-600 text-white"
                        : isCurrent
                          ? "bg-orange-600 text-white ring-4 ring-orange-100"
                          : isCancelledAt
                            ? "bg-red-600 text-white"
                            : "bg-stone-200 text-stone-500"
                    }`}
                  >
                    {isCompleted ? (
                      <Check className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : isCancelledAt ? (
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                    ) : isCurrent ? (
                      <Circle className="h-2.5 w-2.5 fill-current" aria-hidden="true" />
                    ) : (
                      <span>{index + 1}</span>
                    )}
                  </span>
                  <span
                    className={`text-xs font-semibold sm:hidden ${
                      isCompleted
                        ? "text-emerald-900"
                        : isCurrent
                          ? "text-orange-900"
                          : isCancelledAt
                            ? "text-red-900"
                            : "text-stone-500"
                    }`}
                  >
                    {step.label}
                  </span>
                </div>

                <div className="min-w-0 sm:w-full">
                  <p
                    className={`hidden text-xs font-semibold sm:block ${
                      isCompleted
                        ? "text-emerald-900"
                        : isCurrent
                          ? "text-orange-900"
                          : isCancelledAt
                            ? "text-red-900"
                            : "text-stone-500"
                    }`}
                  >
                    {step.label}
                  </p>
                  <p className="text-[11px] text-stone-500">
                    {isCurrent
                      ? "Current"
                      : isCancelledAt
                        ? "Stopped here"
                        : isCompleted
                          ? "Done"
                          : isSkipped
                            ? "Not reached"
                            : "Pending"}
                  </p>
                </div>
              </li>
            );
          })}
        </ol>
      </section>

      {/* Historical Status Event Log (explicitly separated from current status) */}
      <section
        aria-label="Status event history"
        className="rounded-2xl border border-stone-200 bg-white p-5 shadow-xs"
      >
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-stone-500" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-stone-900">Status History</h2>
          <span className="text-xs text-stone-400">({statusEvents.length})</span>
        </div>
        <p className="mt-1 text-xs text-stone-500">
          Historical events recorded for this order. The banner above reflects the current order
          status.
        </p>

        {statusEvents.length === 0 ? (
          <p className="mt-4 text-xs text-stone-500">No status events recorded yet.</p>
        ) : (
          <ol className="mt-4 space-y-3 border-l-2 border-stone-200 pl-4">
            {statusEvents.map((ev) => {
              const newMeta = getOrderStatusMeta(ev.new_status);
              const prevLabel = ev.previous_status
                ? getOrderStatusMeta(ev.previous_status).label
                : null;
              return (
                <li key={ev.id} className="relative">
                  <span
                    className={`absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-white ${
                      ev.new_status === "CANCELLED"
                        ? "bg-red-500"
                        : ev.new_status === "DELIVERED"
                          ? "bg-emerald-500"
                          : "bg-orange-500"
                    }`}
                    aria-hidden="true"
                  />
                  <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
                    <p className="text-xs font-semibold text-stone-900">
                      {prevLabel ? `${prevLabel} → ${newMeta.label}` : newMeta.label}
                    </p>
                    <time className="text-[11px] text-stone-500" dateTime={ev.created_at}>
                      {formatDateTime(ev.created_at)}
                    </time>
                  </div>
                  <p className="mt-0.5 text-[11px] text-stone-500">
                    Actor: {formatOrderActorLabel(ev.actor)}
                    {ev.note ? ` · ${ev.note}` : ""}
                  </p>
                </li>
              );
            })}
          </ol>
        )}
      </section>
    </div>
  );
}
