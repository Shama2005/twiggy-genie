"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Info, PlusCircle } from "lucide-react";

import { ProtectedRoute } from "@/components/ProtectedRoute";
import { ChatComposer } from "@/components/chat/ChatComposer";
import { ChatMessageList } from "@/components/chat/ChatMessageList";
import { LiveCartPanel } from "@/components/chat/LiveCartPanel";
import { ToolTracePanel } from "@/components/chat/ToolTracePanel";
import { useAuth } from "@/context/AuthContext";
import { useCart } from "@/context/CartContext";
import { API_BASE_URL } from "@/lib/api";
import { ChatStreamHttpError, streamAgentChat } from "@/lib/sse";
import {
  applyToolCallCompleted,
  applyToolCallStarted,
  applyToolError,
  isMutatingTool,
  redactSensitiveString,
  resolveStreamInterrupt,
  toActiveOrderPreview,
} from "@/lib/toolTrace";
import type {
  AgentSSEEvent,
  CancellationConfirmationEventData,
  ChatMessage,
  StreamStatus,
  ToolTraceEntry,
} from "@/lib/types";

function makeMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `msg_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function ChatWorkspace() {
  const {
    token,
    trackConversationId,
    untrackConversationId,
    refreshProfile,
  } = useAuth();
  const { refreshCartPreview, cartMutationSeq } = useCart();

  const [conversationId, setConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [supersededPreviewIds, setSupersededPreviewIds] = useState<Set<string>>(() => new Set());
  const [consumedCancellationIds, setConsumedCancellationIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [toolTrace, setToolTrace] = useState<ToolTraceEntry[]>([]);
  const [streamWarnings, setStreamWarnings] = useState<string[]>([]);
  const [input, setInput] = useState("");
  const [streamStatus, setStreamStatus] = useState<StreamStatus>("idle");
  const [chatError, setChatError] = useState<string | null>(null);

  const isSubmittingRef = useRef(false);
  const abortControllerRef = useRef<AbortController | null>(null);
  const activeTurnIndexRef = useRef(0);
  const turnTouchedMutationRef = useRef(false);
  const toolTraceRef = useRef<ToolTraceEntry[]>([]);
  const lastCartMutationSeqRef = useRef(cartMutationSeq);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // Mark any existing chat previews outdated whenever the user mutates the cart via REST.
  useEffect(() => {
    if (cartMutationSeq === lastCartMutationSeqRef.current) {
      return;
    }
    lastCartMutationSeqRef.current = cartMutationSeq;
    setSupersededPreviewIds((prev) => {
      const next = new Set(prev);
      for (const msg of messages) {
        if (msg.order_preview) {
          next.add(msg.id);
        }
      }
      return next;
    });
  }, [cartMutationSeq, messages]);

  const updateToolTrace = useCallback(
    (updater: (prev: ToolTraceEntry[]) => ToolTraceEntry[]) => {
      const next = updater(toolTraceRef.current);
      toolTraceRef.current = next;
      setToolTrace(next);
    },
    [],
  );

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages.length, streamStatus]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const handleStop = useCallback(() => {
    const controller = abortControllerRef.current;
    if (!controller) {
      return;
    }
    setStreamStatus("cancelling");
    controller.abort();
  }, []);

  const handleNewConversation = useCallback(() => {
    if (isSubmittingRef.current) {
      return;
    }
    setConversationId(null);
    setMessages([]);
    setSupersededPreviewIds(new Set());
    setConsumedCancellationIds(new Set());
    toolTraceRef.current = [];
    setToolTrace([]);
    setStreamWarnings([]);
    setChatError(null);
    setInput("");
    activeTurnIndexRef.current = 0;
  }, []);

  const sendMessage = useCallback(
    async (
      rawText?: string,
      options?: { explicitCancellationRef?: string | null },
    ) => {
      const text = (rawText ?? input).trim();
      if (!text || isSubmittingRef.current) {
        return;
      }
      if (!token) {
        setChatError("Your session has expired. Please sign in again.");
        void refreshProfile().catch(() => undefined);
        return;
      }

      isSubmittingRef.current = true;
      turnTouchedMutationRef.current = false;
      setStreamStatus("streaming");
      setChatError(null);
      if (rawText === undefined) {
        setInput("");
      }

      const nowIso = new Date().toISOString();
      const userMsgId = makeMessageId();
      const assistantMsgId = makeMessageId();
      const requestConversationId = conversationId;
      let currentTurnIndex = activeTurnIndexRef.current + 1;
      let sawFinalResponse = false;
      let sawErrorEvent = false;
      let authExpiredDuringTurn = false;

      const userMessage: ChatMessage = {
        id: userMsgId,
        role: "user",
        content: text,
        turn_index: currentTurnIndex,
        created_at: nowIso,
      };
      const assistantPlaceholder: ChatMessage = {
        id: assistantMsgId,
        role: "assistant",
        content: "",
        turn_index: currentTurnIndex,
        created_at: nowIso,
        is_streaming: true,
      };

      setMessages((prev) => [...prev, userMessage, assistantPlaceholder]);

      const controller = new AbortController();
      abortControllerRef.current = controller;

      const patchAssistant = (updater: (msg: ChatMessage) => ChatMessage) => {
        setMessages((prev) =>
          prev.map((msg) => (msg.id === assistantMsgId ? updater(msg) : msg)),
        );
      };

      const handleEvent = (sseEvent: AgentSSEEvent) => {
        switch (sseEvent.event) {
          case "conversation_init": {
            const { conversation_id, turn_index } = sseEvent.data;
            currentTurnIndex = turn_index;
            activeTurnIndexRef.current = turn_index;
            setConversationId(conversation_id);
            trackConversationId(conversation_id);
            patchAssistant((msg) => ({ ...msg, turn_index }));
            break;
          }
          case "assistant_delta": {
            const safeDelta = redactSensitiveString(sseEvent.data.content);
            patchAssistant((msg) => ({
              ...msg,
              content: msg.content + safeDelta,
            }));
            break;
          }
          case "tool_call_started": {
            if (isMutatingTool(sseEvent.data.tool_name)) {
              turnTouchedMutationRef.current = true;
            }
            updateToolTrace((prev) =>
              applyToolCallStarted(prev, sseEvent.data, currentTurnIndex),
            );
            break;
          }
          case "tool_call_completed": {
            if (isMutatingTool(sseEvent.data.tool_name)) {
              turnTouchedMutationRef.current = true;
            }
            updateToolTrace((prev) =>
              applyToolCallCompleted(prev, sseEvent.data, currentTurnIndex),
            );
            break;
          }
          case "tool_error": {
            if (isMutatingTool(sseEvent.data.tool_name)) {
              turnTouchedMutationRef.current = true;
            }
            updateToolTrace((prev) =>
              applyToolError(prev, sseEvent.data, currentTurnIndex),
            );
            break;
          }
          case "order_preview": {
            turnTouchedMutationRef.current = true;
            const origin = typeof window !== "undefined" ? window.location.origin : null;
            const safePreview = toActiveOrderPreview(sseEvent.data, origin);
            patchAssistant((msg) => ({
              ...msg,
              order_preview: safePreview,
            }));
            break;
          }
          case "cancellation_confirmation": {
            patchAssistant((msg) => ({
              ...msg,
              cancellation_confirmation: {
                ...sseEvent.data,
                reason:
                  typeof sseEvent.data.reason === "string"
                    ? redactSensitiveString(sseEvent.data.reason)
                    : sseEvent.data.reason ?? null,
              },
            }));
            break;
          }
          case "final_response": {
            sawFinalResponse = true;
            activeTurnIndexRef.current = sseEvent.data.turn_index;
            setConversationId(sseEvent.data.conversation_id);
            trackConversationId(sseEvent.data.conversation_id);
            const safeFinal = redactSensitiveString(sseEvent.data.content);
            patchAssistant((msg) => ({
              ...msg,
              content: safeFinal,
              turn_index: sseEvent.data.turn_index,
              is_streaming: false,
            }));
            break;
          }
          case "error": {
            sawErrorEvent = true;
            const safeMsg = redactSensitiveString(sseEvent.data.message);
            if (sseEvent.data.code === "mcp_auth_error") {
              authExpiredDuringTurn = true;
              setChatError("Your session has expired. Please sign in again.");
            } else if (sseEvent.data.code === "llm_timeout") {
              patchAssistant((msg) => ({
                ...msg,
                is_streaming: false,
                error_message:
                  "The local AI model timed out before finishing. Check your Live Cart if any action had already started.",
              }));
            } else if (sseEvent.data.code === "llm_error") {
              patchAssistant((msg) => ({
                ...msg,
                is_streaming: false,
                error_message:
                  safeMsg || "The local AI model (Ollama) is currently unavailable.",
              }));
            } else {
              patchAssistant((msg) => ({
                ...msg,
                is_streaming: false,
                error_message: safeMsg,
              }));
            }
            break;
          }
          case "done": {
            patchAssistant((msg) => ({
              ...msg,
              is_streaming: false,
              is_incomplete:
                msg.is_incomplete ||
                (sseEvent.data.status === "error" && !sawFinalResponse && !sawErrorEvent),
            }));
            break;
          }
        }
      };

      try {
        const result = await streamAgentChat({
          apiBaseUrl: API_BASE_URL,
          token,
          payload: {
            message: text,
            conversation_id: requestConversationId,
            ...(options?.explicitCancellationRef
              ? {
                  explicit_cancellation: {
                    confirmation_ref: options.explicitCancellationRef,
                  },
                }
              : {}),
          },
          signal: controller.signal,
          onEvent: handleEvent,
          onMalformedEvent(malformed) {
            setStreamWarnings((prev) => [...prev.slice(-9), malformed.message]);
          },
        });

        if (!result.receivedDone) {
          const resolution = resolveStreamInterrupt(toolTraceRef.current, "disconnected");
          if (resolution.shouldRefreshCart) {
            turnTouchedMutationRef.current = true;
          }
          updateToolTrace(() => resolution.entries);
          patchAssistant((msg) => ({
            ...msg,
            is_streaming: false,
            is_incomplete: true,
          }));
        }
      } catch (err: unknown) {
        if (err instanceof DOMException && err.name === "AbortError") {
          const resolution = resolveStreamInterrupt(toolTraceRef.current, "cancelled");
          if (resolution.shouldRefreshCart) {
            turnTouchedMutationRef.current = true;
          }
          updateToolTrace(() => resolution.entries);
          patchAssistant((msg) => ({
            ...msg,
            is_streaming: false,
            is_incomplete: true,
          }));
        } else if (err instanceof ChatStreamHttpError) {
          if (err.status === 401) {
            authExpiredDuringTurn = true;
            setChatError("Your session has expired. Please sign in again.");
            patchAssistant((msg) => ({
              ...msg,
              is_streaming: false,
              error_message: "Your session has expired. Please sign in again.",
            }));
          } else if (err.status === 404 && requestConversationId) {
            untrackConversationId(requestConversationId);
            setConversationId(null);
            activeTurnIndexRef.current = 0;
            setChatError(
              "This conversation expired or was deleted on the server. Start a new conversation to continue.",
            );
            patchAssistant((msg) => ({
              ...msg,
              is_streaming: false,
              error_message:
                "Conversation expired or not found. Click New Conversation and resend if needed.",
            }));
          } else {
            const msgText = redactSensitiveString(err.message);
            setChatError(msgText);
            patchAssistant((msg) => ({
              ...msg,
              is_streaming: false,
              error_message: msgText,
            }));
            if (err.status === 0 && rawText === undefined) {
              setInput(text);
            }
          }
        } else {
          const resolution = resolveStreamInterrupt(toolTraceRef.current, "disconnected");
          if (resolution.shouldRefreshCart) {
            turnTouchedMutationRef.current = true;
          }
          updateToolTrace(() => resolution.entries);
          patchAssistant((msg) => ({
            ...msg,
            is_streaming: false,
            is_incomplete: true,
            error_message:
              "Connection lost before the response finished. Earlier actions may have succeeded.",
          }));
        }
      } finally {
        abortControllerRef.current = null;
        isSubmittingRef.current = false;
        setStreamStatus("idle");

        if (authExpiredDuringTurn) {
          void refreshProfile().catch(() => undefined);
        } else if (sawFinalResponse || turnTouchedMutationRef.current) {
          void refreshCartPreview();
        }
      }
    },
    [
      conversationId,
      input,
      refreshCartPreview,
      refreshProfile,
      token,
      trackConversationId,
      untrackConversationId,
      updateToolTrace,
    ],
  );

  const handleConfirmCancellation = useCallback(
    (messageId: string, confirmation: CancellationConfirmationEventData) => {
      if (isSubmittingRef.current) {
        return;
      }
      setConsumedCancellationIds((prev) => {
        const next = new Set(prev);
        next.add(messageId);
        return next;
      });
      void sendMessage(`Confirm cancelling order ${confirmation.order_id}.`, {
        explicitCancellationRef: confirmation.confirmation_ref,
      });
    },
    [sendMessage],
  );

  const latestPreviewMessageId = (() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i]?.order_preview) {
        return messages[i]!.id;
      }
    }
    return null;
  })();

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">Genie Chat</h1>
          <p className="mt-0.5 flex items-center gap-1.5 text-xs text-stone-600">
            <Info className="h-3.5 w-3.5 shrink-0 text-sky-600" aria-hidden="true" />
            Conversation transcripts are kept in this tab only and cannot be restored after a page
            refresh.
          </p>
        </div>

        <div className="flex items-center gap-2">
          {conversationId ? (
            <span
              className="hidden rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 font-mono text-[11px] text-stone-500 sm:inline-block"
              title={conversationId}
            >
              ID: {conversationId.slice(0, 8)}…
            </span>
          ) : null}
          <button
            type="button"
            onClick={handleNewConversation}
            disabled={streamStatus !== "idle" || (messages.length === 0 && !conversationId)}
            className="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3.5 py-2 text-xs font-semibold text-stone-800 shadow-xs transition-colors hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <PlusCircle className="h-4 w-4 text-orange-600" aria-hidden="true" />
            New Conversation
          </button>
        </div>
      </div>

      {chatError ? (
        <div
          role="alert"
          className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
        >
          {chatError}
        </div>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="flex flex-col gap-4">
          <div className="flex min-h-[460px] max-h-[65vh] flex-col overflow-hidden rounded-2xl border border-stone-200 bg-[#fcfbf9] shadow-xs">
            <ChatMessageList
              messages={messages}
              isStreaming={streamStatus !== "idle"}
              latestPreviewMessageId={latestPreviewMessageId}
              supersededPreviewIds={supersededPreviewIds}
              consumedCancellationIds={consumedCancellationIds}
              onConfirmCancellation={handleConfirmCancellation}
              onSuggestionClick={(prompt) => {
                if (streamStatus === "idle") {
                  void sendMessage(prompt);
                }
              }}
            />
            <div ref={messagesEndRef} />
            <ChatComposer
              value={input}
              onChange={setInput}
              onSend={() => void sendMessage()}
              onStop={handleStop}
              streamStatus={streamStatus}
            />
          </div>

          <ToolTracePanel entries={toolTrace} streamWarnings={streamWarnings} />
        </div>

        <div className="lg:sticky lg:top-20 lg:self-start">
          <LiveCartPanel />
        </div>
      </div>
    </div>
  );
}

export default function ChatPage() {
  return (
    <ProtectedRoute>
      <ChatWorkspace />
    </ProtectedRoute>
  );
}
