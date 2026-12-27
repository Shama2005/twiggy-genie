"use client";

import { AlertTriangle, Loader2, ReceiptText, ShieldAlert, Sparkles, User } from "lucide-react";

import { formatDateTime, formatEta, formatEtaBasis, formatINR } from "@/lib/format";
import type { ActiveOrderPreview, ChatMessage } from "@/lib/types";

interface ChatMessageListProps {
  messages: ChatMessage[];
  isStreaming: boolean;
  onSuggestionClick?: (prompt: string) => void;
}

const SUGGESTED_PROMPTS = [
  "Find vegetarian restaurants in Bengaluru under ₹400",
  "Show me what is currently in my cart",
  "Find Jain-friendly dinner options near me",
];

function OrderPreviewCard({ preview }: { preview: ActiveOrderPreview }) {
  return (
    <div className="mt-3 rounded-xl border border-orange-200 bg-orange-50/70 p-3.5 text-stone-900">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-orange-800">
          <ReceiptText className="h-3.5 w-3.5" aria-hidden="true" />
          Order Preview (Display Only)
        </p>
        <span className="text-sm font-bold text-stone-900">{formatINR(preview.total)}</span>
      </div>

      {preview.items.length > 0 ? (
        <ul className="mt-2.5 space-y-1 border-t border-orange-200/70 pt-2 text-xs text-stone-700">
          {preview.items.map((item) => (
            <li key={item.dish_id} className="flex justify-between gap-2">
              <span className="truncate">
                {item.quantity}× {item.name}
              </span>
              <span className="shrink-0 font-medium">{formatINR(item.line_total)}</span>
            </li>
          ))}
        </ul>
      ) : null}

      <div className="mt-2.5 grid gap-1 border-t border-orange-200/70 pt-2 text-[11px] text-stone-600 sm:grid-cols-2">
        <p>
          <span className="font-medium text-stone-700">Delivery:</span>{" "}
          {preview.delivery_address || preview.delivery_city || "Not set"}
        </p>
        <p>
          <span className="font-medium text-stone-700">ETA:</span>{" "}
          {formatEta(preview.eta_minutes, preview.eta_basis)} ({formatEtaBasis(preview.eta_basis)})
        </p>
        {preview.expires_at ? (
          <p className="sm:col-span-2">
            <span className="font-medium text-stone-700">Preview expires:</span>{" "}
            {formatDateTime(preview.expires_at)}
          </p>
        ) : null}
      </div>

      {preview.requires_extra_confirmation ? (
        <p className="mt-2.5 flex items-start gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-2 text-xs text-amber-950">
          <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-700" aria-hidden="true" />
          <span>
            Orders above ₹2,000 require separate interactive browser approval before placement
            (coming in Phase 5.3C).
          </span>
        </p>
      ) : (
        <p className="mt-2.5 text-[11px] text-orange-900/80">
          Interactive order confirmation and placement UI will be enabled in Phase 5.3C.
        </p>
      )}

      {preview.warnings.length > 0 ? (
        <ul className="mt-2 space-y-1 text-[11px] text-amber-900">
          {preview.warnings.map((warning, idx) => (
            <li key={`${idx}-${warning.slice(0, 12)}`}>Warning: {warning}</li>
          ))}
        </ul>
      ) : null}

      {preview.validation_errors.length > 0 ? (
        <ul className="mt-2 space-y-1 text-[11px] font-medium text-red-800">
          {preview.validation_errors.map((errMsg, idx) => (
            <li key={`${idx}-${errMsg.slice(0, 12)}`}>Blocked: {errMsg}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function ChatMessageList({
  messages,
  isStreaming,
  onSuggestionClick,
}: ChatMessageListProps) {
  if (messages.length === 0) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
        <span className="flex h-12 w-12 items-center justify-center rounded-2xl bg-orange-100 text-orange-600">
          <Sparkles className="h-6 w-6" aria-hidden="true" />
        </span>
        <h2 className="mt-4 text-lg font-semibold text-stone-900">
          Ask Twiggy Genie what you feel like eating
        </h2>
        <p className="mt-1.5 max-w-md text-sm text-stone-600">
          Genie searches real restaurants, checks menus against your saved diet and allergens, and
          updates your Live Cart using Twiggy&apos;s 8 MCP tools.
        </p>

        {onSuggestionClick ? (
          <div className="mt-6 flex flex-wrap justify-center gap-2">
            {SUGGESTED_PROMPTS.map((prompt) => (
              <button
                key={prompt}
                type="button"
                onClick={() => onSuggestionClick(prompt)}
                className="rounded-full border border-stone-200 bg-white px-3.5 py-2 text-xs font-medium text-stone-700 shadow-xs transition-colors hover:border-orange-300 hover:bg-orange-50 hover:text-orange-800"
              >
                {prompt}
              </button>
            ))}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div className="flex-1 space-y-4 overflow-y-auto p-4 sm:p-5" role="log" aria-live="polite">
      {messages.map((msg) => {
        const isUser = msg.role === "user";
        return (
          <div
            key={msg.id}
            className={`flex items-start gap-2.5 ${isUser ? "flex-row-reverse" : "flex-row"}`}
          >
            <span
              className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl ${
                isUser
                  ? "bg-stone-800 text-white"
                  : "bg-orange-100 text-orange-700"
              }`}
            >
              {isUser ? (
                <User className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Sparkles className="h-4 w-4" aria-hidden="true" />
              )}
            </span>

            <div
              className={`max-w-[85%] rounded-2xl px-4 py-3 text-sm leading-relaxed sm:max-w-[78%] ${
                isUser
                  ? "bg-stone-900 text-white"
                  : "border border-stone-200 bg-white text-stone-900 shadow-xs"
              }`}
            >
              {msg.content ? (
                <p className="whitespace-pre-wrap break-words">{msg.content}</p>
              ) : msg.is_streaming ? (
                <span className="inline-flex items-center gap-2 text-stone-500">
                  <Loader2 className="h-4 w-4 animate-spin text-orange-600" aria-hidden="true" />
                  <span>Thinking and checking Twiggy tools...</span>
                </span>
              ) : msg.error_message ? null : (
                <p className="italic text-stone-400">No text response returned.</p>
              )}

              {msg.is_streaming && msg.content ? (
                <span className="mt-2 inline-flex items-center gap-1.5 text-[11px] text-stone-500">
                  <Loader2 className="h-3 w-3 animate-spin text-orange-600" aria-hidden="true" />
                  Streaming...
                </span>
              ) : null}

              {msg.is_incomplete ? (
                <p className="mt-2 flex items-start gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-900">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" aria-hidden="true" />
                  <span>
                    Response ended before completion. Earlier tool actions may have succeeded —
                    check your Live Cart before repeating a request.
                  </span>
                </p>
              ) : null}

              {msg.error_message ? (
                <p className="mt-2 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-800">
                  {msg.error_message}
                </p>
              ) : null}

              {msg.order_preview ? <OrderPreviewCard preview={msg.order_preview} /> : null}
            </div>
          </div>
        );
      })}

      {isStreaming ? (
        <span className="sr-only">Assistant response is streaming.</span>
      ) : null}
    </div>
  );
}
