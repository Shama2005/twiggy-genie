"use client";

import { Loader2, Sparkles, User, AlertTriangle } from "lucide-react";

import { OrderPreviewCard } from "@/components/chat/OrderPreviewCard";
import type { ChatMessage } from "@/lib/types";

interface ChatMessageListProps {
  messages: ChatMessage[];
  isStreaming: boolean;
  latestPreviewMessageId?: string | null;
  supersededPreviewIds?: ReadonlySet<string>;
  onSuggestionClick?: (prompt: string) => void;
}

const SUGGESTED_PROMPTS = [
  "Find vegetarian restaurants in Bengaluru under ₹400",
  "Show me what is currently in my cart",
  "Find Jain-friendly dinner options near me",
];

export function ChatMessageList({
  messages,
  isStreaming,
  latestPreviewMessageId = null,
  supersededPreviewIds,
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

              {msg.order_preview ? (
                <OrderPreviewCard
                  mode="chat"
                  preview={msg.order_preview}
                  isSuperseded={
                    Boolean(supersededPreviewIds?.has(msg.id)) ||
                    (latestPreviewMessageId !== null && msg.id !== latestPreviewMessageId)
                  }
                />
              ) : null}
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
