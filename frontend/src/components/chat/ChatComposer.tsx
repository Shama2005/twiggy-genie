"use client";

import type { FormEvent, KeyboardEvent } from "react";
import { Loader2, Send, Square } from "lucide-react";

import type { StreamStatus } from "@/lib/types";

interface ChatComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  streamStatus: StreamStatus;
  disabled?: boolean;
}

export function ChatComposer({
  value,
  onChange,
  onSend,
  onStop,
  streamStatus,
  disabled = false,
}: ChatComposerProps) {
  const isStreaming = streamStatus === "streaming" || streamStatus === "cancelling";
  const canSend = !disabled && !isStreaming && value.trim().length > 0;

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (canSend) {
        onSend();
      }
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (canSend) {
      onSend();
    }
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="border-t border-stone-200 bg-white p-3 sm:p-4"
    >
      <div className="flex items-end gap-2.5">
        <label htmlFor="genie-chat-input" className="sr-only">
          Message Twiggy Genie
        </label>
        <textarea
          id="genie-chat-input"
          rows={2}
          maxLength={4000}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={handleKeyDown}
          disabled={disabled || isStreaming}
          placeholder={
            isStreaming
              ? "Genie is working on your request..."
              : "Ask for veg restaurants, menus, add dishes, or preview your order..."
          }
          className="flex-1 resize-none rounded-xl border border-stone-300 bg-stone-50/60 px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors placeholder:text-stone-400 focus:border-orange-500 focus:bg-white focus:ring-2 focus:ring-orange-100 disabled:cursor-not-allowed disabled:opacity-70"
        />

        {isStreaming ? (
          <button
            type="button"
            onClick={onStop}
            disabled={streamStatus === "cancelling"}
            className="inline-flex h-11 shrink-0 items-center justify-center gap-1.5 rounded-xl border border-red-200 bg-red-50 px-4 text-sm font-semibold text-red-700 transition-colors hover:bg-red-100 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {streamStatus === "cancelling" ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              <Square className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
            )}
            <span>{streamStatus === "cancelling" ? "Stopping..." : "Stop"}</span>
          </button>
        ) : (
          <button
            type="submit"
            disabled={!canSend}
            className="inline-flex h-11 shrink-0 items-center justify-center gap-1.5 rounded-xl bg-orange-600 px-4 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Send className="h-4 w-4" aria-hidden="true" />
            <span>Send</span>
          </button>
        )}
      </div>

      <p className="mt-2 text-[11px] text-stone-500">
        Press <kbd className="rounded border border-stone-200 bg-stone-100 px-1 py-0.5 font-mono text-[10px]">Enter</kbd> to send,{" "}
        <kbd className="rounded border border-stone-200 bg-stone-100 px-1 py-0.5 font-mono text-[10px]">Shift+Enter</kbd> for a new line.
      </p>
    </form>
  );
}
