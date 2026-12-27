/**
 * Chunk-safe Server-Sent Events (SSE) parser and streaming fetch client for POST /api/agent/chat.
 *
 * Framework-free so automated Node tests (`node --test`) can import parser logic directly.
 * Never retries or automatically reconnects POST requests.
 */

import type { AgentChatRequest, AgentEventType, AgentSSEEvent } from "./types";

const KNOWN_AGENT_EVENTS: ReadonlySet<string> = new Set<AgentEventType>([
  "conversation_init",
  "assistant_delta",
  "tool_call_started",
  "tool_call_completed",
  "tool_error",
  "order_preview",
  "cancellation_confirmation",
  "final_response",
  "error",
  "done",
]);

export interface MalformedSSEEvent {
  reason: "invalid_json" | "unknown_event" | "invalid_payload";
  event_name: string;
  message: string;
}

export interface RawSSEFrame {
  event: string;
  data: string;
}

export interface SSEParserHandlers {
  onFrame: (frame: RawSSEFrame) => void;
}

export interface SSEParser {
  push: (chunk: string) => void;
  finish: () => void;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Incremental SSE frame parser supporting:
 * - Arbitrary chunk boundaries (including split CRLF `\r\n` sequences).
 * - LF (`\n`), CRLF (`\r\n`), and CR (`\r`) line endings.
 * - Multiple events per chunk.
 * - Multiline `data:` fields joined with `\n`.
 * - Comment/keepalive lines starting with `:`.
 * - Safe final flush at EOF.
 */
export function createSSEParser(handlers: SSEParserHandlers): SSEParser {
  let lineBuffer = "";
  let pendingCR = false;
  let currentEvent = "message";
  let dataLines: string[] = [];

  function dispatchEvent() {
    if (dataLines.length === 0) {
      currentEvent = "message";
      return;
    }
    const frame: RawSSEFrame = {
      event: currentEvent || "message",
      data: dataLines.join("\n"),
    };
    currentEvent = "message";
    dataLines = [];
    handlers.onFrame(frame);
  }

  function processLine(line: string) {
    if (line === "") {
      dispatchEvent();
      return;
    }
    if (line.startsWith(":")) {
      // SSE comment / keepalive frame.
      return;
    }
    const colonIdx = line.indexOf(":");
    const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
    let value = colonIdx === -1 ? "" : line.slice(colonIdx + 1);
    if (value.startsWith(" ")) {
      value = value.slice(1);
    }

    if (field === "event") {
      currentEvent = value.trim() || "message";
    } else if (field === "data") {
      dataLines.push(value);
    }
    // `id:` and `retry:` are intentionally ignored (we never auto-reconnect POST chat).
  }

  return {
    push(chunk: string) {
      if (!chunk) {
        return;
      }
      for (let i = 0; i < chunk.length; i += 1) {
        const ch = chunk[i];
        if (pendingCR) {
          pendingCR = false;
          if (ch === "\n") {
            continue;
          }
        }
        if (ch === "\r") {
          processLine(lineBuffer);
          lineBuffer = "";
          pendingCR = true;
        } else if (ch === "\n") {
          processLine(lineBuffer);
          lineBuffer = "";
        } else {
          lineBuffer += ch;
        }
      }
    },
    finish() {
      if (pendingCR) {
        pendingCR = false;
      }
      if (lineBuffer.length > 0) {
        processLine(lineBuffer);
        lineBuffer = "";
      }
      if (dataLines.length > 0) {
        dispatchEvent();
      }
    },
  };
}

/**
 * Validate and narrow a raw SSE frame into a typed AgentSSEEvent.
 * Returns a safe MalformedSSEEvent instead of throwing or exposing raw payloads/secrets.
 */
export function parseAgentSSEFrame(
  frame: RawSSEFrame,
): { ok: true; event: AgentSSEEvent } | { ok: false; error: MalformedSSEEvent } {
  const eventName = frame.event.trim();
  if (!KNOWN_AGENT_EVENTS.has(eventName)) {
    return {
      ok: false,
      error: {
        reason: "unknown_event",
        event_name: eventName || "unknown",
        message: "Received an unrecognized event from the assistant stream.",
      },
    };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(frame.data);
  } catch {
    return {
      ok: false,
      error: {
        reason: "invalid_json",
        event_name: eventName,
        message: "Received a malformed JSON event from the assistant stream.",
      },
    };
  }

  if (!isPlainObject(parsed)) {
    return {
      ok: false,
      error: {
        reason: "invalid_payload",
        event_name: eventName,
        message: "Received an invalid event payload from the assistant stream.",
      },
    };
  }

  switch (eventName as AgentEventType) {
    case "conversation_init":
      if (typeof parsed.conversation_id !== "string" || typeof parsed.turn_index !== "number") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Conversation initialization event was incomplete.",
          },
        };
      }
      break;
    case "assistant_delta":
      if (typeof parsed.content !== "string") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Assistant text delta event was invalid.",
          },
        };
      }
      break;
    case "tool_call_started":
      if (typeof parsed.tool_call_id !== "string" || typeof parsed.tool_name !== "string") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Tool start event was incomplete.",
          },
        };
      }
      break;
    case "tool_call_completed":
      if (typeof parsed.tool_call_id !== "string" || typeof parsed.tool_name !== "string") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Tool completion event was incomplete.",
          },
        };
      }
      break;
    case "tool_error":
      if (typeof parsed.tool_name !== "string" || typeof parsed.message !== "string") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Tool error event was incomplete.",
          },
        };
      }
      break;
    case "order_preview":
      if (!Array.isArray(parsed.items) || typeof parsed.total !== "number") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Order preview event was incomplete.",
          },
        };
      }
      break;
    case "cancellation_confirmation":
      if (
        typeof parsed.confirmation_ref !== "string" ||
        typeof parsed.order_id !== "string" ||
        typeof parsed.order_status !== "string" ||
        typeof parsed.order_total !== "number" ||
        typeof parsed.expires_at !== "string"
      ) {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Cancellation confirmation event was incomplete.",
          },
        };
      }
      break;
    case "final_response":
      if (
        typeof parsed.conversation_id !== "string" ||
        typeof parsed.turn_index !== "number" ||
        typeof parsed.content !== "string"
      ) {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Final response event was incomplete.",
          },
        };
      }
      break;
    case "error":
      if (typeof parsed.message !== "string") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Error event was incomplete.",
          },
        };
      }
      break;
    case "done":
      if (parsed.status !== "ok" && parsed.status !== "error") {
        return {
          ok: false,
          error: {
            reason: "invalid_payload",
            event_name: eventName,
            message: "Stream completion event was invalid.",
          },
        };
      }
      break;
  }

  return {
    ok: true,
    event: { event: eventName, data: parsed } as unknown as AgentSSEEvent,
  };
}

export class ChatStreamHttpError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ChatStreamHttpError";
    this.status = status;
  }
}

export interface StreamAgentChatOptions {
  apiBaseUrl: string;
  token: string;
  payload: AgentChatRequest;
  signal: AbortSignal;
  onEvent: (event: AgentSSEEvent) => void;
  onMalformedEvent?: (error: MalformedSSEEvent) => void;
}

export interface StreamAgentChatResult {
  receivedDone: boolean;
  doneStatus: "ok" | "error" | null;
}

function extractHttpErrorMessage(body: unknown, status: number): string {
  if (typeof body === "object" && body !== null && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail.trim();
    }
  }
  return `Chat request failed with status ${status}.`;
}

/**
 * Open a single POST /api/agent/chat SSE stream with Bearer authentication.
 * Uses ReadableStream + TextDecoder({ stream: true }). Never retries or reconnects.
 */
export async function streamAgentChat(
  options: StreamAgentChatOptions,
): Promise<StreamAgentChatResult> {
  const baseUrl = options.apiBaseUrl.trim().replace(/\/+$/, "");
  const url = `${baseUrl}/api/agent/chat`;

  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: {
        Accept: "text/event-stream",
        "Content-Type": "application/json",
        Authorization: `Bearer ${options.token}`,
      },
      body: JSON.stringify(options.payload),
      credentials: "same-origin",
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ChatStreamHttpError(
      0,
      `Unable to reach the Twiggy Genie backend at ${baseUrl}. Please ensure the API server is running.`,
    );
  }

  if (!response.ok) {
    let errorBody: unknown = null;
    try {
      const contentType = response.headers.get("content-type") ?? "";
      errorBody = contentType.includes("application/json")
        ? await response.json()
        : await response.text();
    } catch {
      errorBody = null;
    }
    throw new ChatStreamHttpError(
      response.status,
      extractHttpErrorMessage(errorBody, response.status),
    );
  }

  if (!response.body) {
    throw new ChatStreamHttpError(0, "The server did not return a readable event stream.");
  }

  let receivedDone = false;
  let doneStatus: "ok" | "error" | null = null;

  const parser = createSSEParser({
    onFrame(frame) {
      const parsed = parseAgentSSEFrame(frame);
      if (!parsed.ok) {
        options.onMalformedEvent?.(parsed.error);
        return;
      }
      if (parsed.event.event === "done") {
        receivedDone = true;
        doneStatus = parsed.event.data.status;
      }
      options.onEvent(parsed.event);
    },
  });

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) {
        break;
      }
      const text = decoder.decode(value, { stream: true });
      parser.push(text);
    }
    const tail = decoder.decode();
    if (tail) {
      parser.push(tail);
    }
    parser.finish();
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // Safe no-op if reader was already released.
    }
  }

  return { receivedDone, doneStatus };
}
