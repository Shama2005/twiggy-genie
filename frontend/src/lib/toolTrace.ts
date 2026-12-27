/**
 * Pure tool-trace mapping, safe summaries, and defense-in-depth secret redaction.
 *
 * Framework-free so Node's built-in test runner (`node --test`) can test it directly.
 * All returned strings are plain untrusted text intended for ordinary React rendering only.
 */

import type {
  ActiveOrderPreview,
  OrderPreviewEventData,
  ToolCallCompletedEventData,
  ToolCallStartedEventData,
  ToolErrorEventData,
  ToolErrorOutcome,
  ToolTraceEntry,
  ToolTraceStatus,
} from "./types";

const APPROVAL_PATH_RE = /^\/approve-order\/[A-Za-z0-9_-]+$/;
const CHALLENGE_HASH_RE = /^#challenge=[A-Za-z0-9_-]{8,}$/;

const AUTHORITY_AT_RE = /^[A-Za-z][A-Za-z0-9+.-]*:\/\/[^/?#]*@/;

export function validateSameOriginApprovalUrl(
  url: unknown,
  expectedOrigin: string | null | undefined,
): string | null {
  if (typeof url !== "string" || !expectedOrigin) {
    return null;
  }
  const trimmedUrl = url.trim();
  const trimmedOrigin = expectedOrigin.trim().replace(/\/+$/, "");
  if (!trimmedUrl || !trimmedOrigin) {
    return null;
  }
  if (AUTHORITY_AT_RE.test(trimmedUrl) || AUTHORITY_AT_RE.test(trimmedOrigin)) {
    return null;
  }
  let expected: URL;
  let parsed: URL;
  try {
    expected = new URL(trimmedOrigin);
    parsed = new URL(trimmedUrl);
  } catch {
    return null;
  }
  if (expected.protocol !== "http:" && expected.protocol !== "https:") {
    return null;
  }
  if (expected.username || expected.password || parsed.username || parsed.password) {
    return null;
  }
  if (
    parsed.protocol !== expected.protocol ||
    parsed.host.toLowerCase() !== expected.host.toLowerCase()
  ) {
    return null;
  }
  if (parsed.origin !== expected.origin) {
    return null;
  }
  if (parsed.search.length > 0 || trimmedUrl.includes("?")) {
    return null;
  }
  if (!APPROVAL_PATH_RE.test(parsed.pathname)) {
    return null;
  }
  if (!CHALLENGE_HASH_RE.test(parsed.hash)) {
    return null;
  }
  return `${parsed.origin}${parsed.pathname}${parsed.hash}`;
}

const MUTATING_TOOLS: ReadonlySet<string> = new Set([
  "add_to_cart",
  "preview_order",
  "place_order",
  "cancel_order",
]);

const KNOWN_ORDER_STATUSES: ReadonlySet<string> = new Set([
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
  "CANCELLED",
]);

function normalizeOrderStatus(raw: unknown): string | null {
  if (typeof raw !== "string") {
    return null;
  }
  const normalized = raw.trim().toUpperCase();
  return KNOWN_ORDER_STATUSES.has(normalized) ? normalized : null;
}

const SENSITIVE_KEYS: ReadonlySet<string> = new Set([
  "confirmation_id",
  "challenge",
  "authorization",
  "access_token",
  "token",
  "password",
  "approval_url",
]);

const CONFIRMATION_ID_RE = /\bcnf_[A-Za-z0-9_-]{8,}/g;
const CANCELLATION_REF_RE = /\bcxl_[A-Za-z0-9_-]{8,}/g;
const CHALLENGE_RE = /\bhvc_[A-Za-z0-9_-]{8,}/g;
const CHALLENGE_FRAGMENT_RE = /(#challenge=)[A-Za-z0-9_-]+/g;
const BEARER_RE = /(bearer\s+)[A-Za-z0-9._-]+/gi;
const JWT_RE = /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g;

export function isMutatingTool(toolName: string): boolean {
  return MUTATING_TOOLS.has(toolName);
}

/**
 * Scrub confirmation IDs, high-value approval challenges, Bearer tokens, and JWT-like strings.
 */
export function redactSensitiveString(input: string): string {
  return input
    .replace(CONFIRMATION_ID_RE, "[REDACTED_CONFIRMATION_TOKEN]")
    .replace(CANCELLATION_REF_RE, "[REDACTED_CANCELLATION_TOKEN]")
    .replace(CHALLENGE_RE, "[REDACTED_CHALLENGE]")
    .replace(CHALLENGE_FRAGMENT_RE, "$1[REDACTED_CHALLENGE]")
    .replace(BEARER_RE, "$1[REDACTED_TOKEN]")
    .replace(JWT_RE, "[REDACTED_JWT]");
}

/**
 * Recursively redact sensitive keys and secret-like strings from tool args or results.
 */
export function redactForDisplay(value: unknown): unknown {
  if (typeof value === "string") {
    return redactSensitiveString(value);
  }
  if (value === null || value === undefined || typeof value === "number" || typeof value === "boolean") {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => redactForDisplay(item));
  }
  if (typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      const lower = k.toLowerCase();
      if (lower === "confirmation_id" && typeof v === "string" && v.length > 0) {
        out[k] = "[HELD_BY_SERVER]";
      } else if (SENSITIVE_KEYS.has(lower)) {
        out[k] = "[REDACTED]";
      } else {
        out[k] = redactForDisplay(v);
      }
    }
    return out;
  }
  return String(value);
}

/**
 * Convert a redacted order_preview SSE payload into a memory-only ActiveOrderPreview.
 * Always drops `confirmation_id`. Preserves `approval_url` strictly in memory only when
 * `expectedOrigin` is supplied and the URL passes exact same-origin validation.
 */
export function toActiveOrderPreview(
  data: OrderPreviewEventData,
  expectedOrigin?: string | null,
): ActiveOrderPreview {
  const safeApprovalUrl = expectedOrigin
    ? validateSameOriginApprovalUrl(data.approval_url, expectedOrigin)
    : null;

  const preview: ActiveOrderPreview = {
    cart_id: data.cart_id,
    cart_version: data.cart_version,
    restaurant_id: data.restaurant_id,
    items: data.items.map((item) => ({
      dish_id: item.dish_id,
      name: redactSensitiveString(item.name),
      quantity: item.quantity,
      unit_price: item.unit_price,
      line_total: item.line_total,
    })),
    subtotal: data.subtotal,
    total: data.total,
    delivery_address: redactSensitiveString(data.delivery_address),
    delivery_city: redactSensitiveString(data.delivery_city),
    eta_minutes: data.eta_minutes,
    eta_basis: data.eta_basis,
    default_budget: data.default_budget ?? null,
    exceeds_default_budget: Boolean(data.exceeds_default_budget),
    requires_extra_confirmation: Boolean(data.requires_extra_confirmation),
    confirmation_ref: data.confirmation_ref ?? null,
    expires_at: data.expires_at ?? null,
    warnings: (data.warnings ?? []).map(redactSensitiveString),
    validation_errors: (data.validation_errors ?? []).map(redactSensitiveString),
  };

  if (safeApprovalUrl) {
    preview.approval_url = safeApprovalUrl;
  }

  return preview;
}

/**
 * Produce a concise, plain-text-safe summary for a completed tool call.
 */
export function summarizeToolResult(toolName: string, safeResult: unknown): string {
  if (safeResult === null || safeResult === undefined) {
    return "Completed.";
  }
  if (typeof safeResult === "string") {
    const trimmed = safeResult.trim();
    return trimmed.length > 140 ? `${trimmed.slice(0, 140)}…` : trimmed || "Completed.";
  }
  if (typeof safeResult !== "object" || Array.isArray(safeResult)) {
    return "Completed.";
  }

  const obj = safeResult as Record<string, unknown>;

  switch (toolName) {
    case "search_restaurants": {
      const total = typeof obj.total === "number" ? obj.total : null;
      const items = Array.isArray(obj.items) ? obj.items : [];
      const count = total ?? items.length;
      if (count === 0) {
        return "No matching restaurants found.";
      }
      const names = items
        .slice(0, 3)
        .map((item) =>
          item && typeof item === "object" && typeof (item as Record<string, unknown>).name === "string"
            ? String((item as Record<string, unknown>).name)
            : null,
        )
        .filter((name): name is string => Boolean(name));
      return names.length > 0
        ? `Found ${count} restaurant${count === 1 ? "" : "s"} (${names.join(", ")}).`
        : `Found ${count} restaurant${count === 1 ? "" : "s"}.`;
    }
    case "get_menu": {
      const items = Array.isArray(obj.items) ? obj.items : [];
      const total = typeof obj.total === "number" ? obj.total : items.length;
      const rest = obj.restaurant as Record<string, unknown> | undefined;
      const restName = typeof rest?.name === "string" ? rest.name : null;
      return restName
        ? `Loaded ${total} dish${total === 1 ? "" : "es"} from ${restName}.`
        : `Loaded ${total} menu dish${total === 1 ? "" : "es"}.`;
    }
    case "add_to_cart": {
      const items = Array.isArray(obj.items) ? obj.items : [];
      const qtyTotal = items.reduce((sum, item) => {
        const q =
          item && typeof item === "object" && typeof (item as Record<string, unknown>).quantity === "number"
            ? Number((item as Record<string, unknown>).quantity)
            : 0;
        return sum + q;
      }, 0);
      return `Cart updated (${qtyTotal} item${qtyTotal === 1 ? "" : "s"} total).`;
    }
    case "view_cart": {
      const items = Array.isArray(obj.items) ? obj.items : [];
      const total = typeof obj.total === "number" ? obj.total : 0;
      const warnings = Array.isArray(obj.warnings) ? obj.warnings.length : 0;
      if (items.length === 0) {
        return "Cart is currently empty.";
      }
      const warnSuffix = warnings > 0 ? ` (${warnings} warning${warnings === 1 ? "" : "s"})` : "";
      return `${items.length} line item${items.length === 1 ? "" : "s"}, total ₹${total}${warnSuffix}.`;
    }
    case "preview_order": {
      const validationErrors = Array.isArray(obj.validation_errors) ? obj.validation_errors : [];
      if (validationErrors.length > 0) {
        return `Preview blocked (${validationErrors.length} validation error${validationErrors.length === 1 ? "" : "s"}).`;
      }
      const total = typeof obj.total === "number" ? obj.total : 0;
      const needsExtra = Boolean(obj.requires_extra_confirmation);
      return needsExtra
        ? `Preview ready: ₹${total} (requires browser approval above ₹2,000).`
        : `Preview ready: ₹${total}.`;
    }
    case "place_order": {
      const status = normalizeOrderStatus(obj.status);
      const total =
        typeof obj.total === "number" && Number.isFinite(obj.total) ? ` (₹${obj.total})` : "";
      if (!status) {
        return "Order response received (status unavailable).";
      }
      return `Order status: ${status}${total}.`;
    }
    case "track_order": {
      const status = normalizeOrderStatus(obj.status);
      if (!status) {
        return "Order status unavailable.";
      }
      return `Order status: ${status}.`;
    }
    case "cancel_order": {
      const status = normalizeOrderStatus(obj.status);
      if (!status) {
        return "Order update received (status unavailable).";
      }
      return `Order updated: ${status}.`;
    }
    default:
      return "Completed.";
  }
}

/**
 * Map an explicit backend `tool_error.outcome` directly to a UI ToolTraceStatus.
 * Never infers outcomes by parsing error message text.
 */
export function mapToolErrorOutcomeToStatus(
  outcome: ToolErrorOutcome | undefined,
  hadStarted: boolean,
): ToolTraceStatus {
  if (outcome === "rejected_before_execution" || outcome === "not_started") {
    return "rejected_before_execution";
  }
  if (outcome === "executed_error") {
    return "executed_error";
  }
  if (outcome === "outcome_unknown") {
    return "outcome_unknown";
  }
  // Safe fallback only when backend omits `outcome` (never parse message text).
  return hadStarted ? "outcome_unknown" : "rejected_before_execution";
}

function makeEntryKey(turnIndex: number, toolCallId: string | undefined, fallbackSeq: number): string {
  return toolCallId && toolCallId.trim().length > 0
    ? `t${turnIndex}:${toolCallId}`
    : `t${turnIndex}:no-id:${fallbackSeq}`;
}

export function applyToolCallStarted(
  entries: ToolTraceEntry[],
  data: ToolCallStartedEventData,
  turnIndex: number,
  nowIso: string = new Date().toISOString(),
): ToolTraceEntry[] {
  const key = makeEntryKey(turnIndex, data.tool_call_id, entries.length);
  const redactedArgs = redactForDisplay(data.arguments);
  const safeArgs =
    redactedArgs && typeof redactedArgs === "object" && !Array.isArray(redactedArgs)
      ? (redactedArgs as Record<string, unknown>)
      : {};

  const existingIdx = entries.findIndex((entry) => entry.key === key);
  const nextEntry: ToolTraceEntry = {
    key,
    tool_call_id: data.tool_call_id,
    tool_name: data.tool_name,
    turn_index: turnIndex,
    status: "running",
    outcome: null,
    arguments: safeArgs,
    result: null,
    summary: null,
    error_message: null,
    started_at: existingIdx >= 0 ? entries[existingIdx]!.started_at : nowIso,
    updated_at: nowIso,
  };

  if (existingIdx >= 0) {
    const copy = entries.slice();
    copy[existingIdx] = nextEntry;
    return copy;
  }
  return [...entries, nextEntry];
}

export function applyToolCallCompleted(
  entries: ToolTraceEntry[],
  data: ToolCallCompletedEventData,
  turnIndex: number,
  nowIso: string = new Date().toISOString(),
): ToolTraceEntry[] {
  const key = makeEntryKey(turnIndex, data.tool_call_id, entries.length);
  const safeResult = redactForDisplay(data.result);
  const summary = summarizeToolResult(data.tool_name, safeResult);
  const existingIdx = entries.findIndex((entry) => entry.key === key);

  if (existingIdx >= 0) {
    const copy = entries.slice();
    const prev = copy[existingIdx]!;
    copy[existingIdx] = {
      ...prev,
      status: "completed",
      outcome: null,
      result: safeResult,
      summary,
      error_message: null,
      updated_at: nowIso,
    };
    return copy;
  }

  return [
    ...entries,
    {
      key,
      tool_call_id: data.tool_call_id,
      tool_name: data.tool_name,
      turn_index: turnIndex,
      status: "completed",
      outcome: null,
      arguments: {},
      result: safeResult,
      summary,
      error_message: null,
      started_at: nowIso,
      updated_at: nowIso,
    },
  ];
}

export function applyToolError(
  entries: ToolTraceEntry[],
  data: ToolErrorEventData,
  turnIndex: number,
  nowIso: string = new Date().toISOString(),
): ToolTraceEntry[] {
  const hasCallId = typeof data.tool_call_id === "string" && data.tool_call_id.trim().length > 0;
  const key = makeEntryKey(turnIndex, hasCallId ? data.tool_call_id : undefined, entries.length);
  const existingIdx = hasCallId ? entries.findIndex((entry) => entry.key === key) : -1;
  const hadStarted = existingIdx >= 0;
  const status = mapToolErrorOutcomeToStatus(data.outcome, hadStarted);
  const safeMessage = redactSensitiveString(data.message);

  if (existingIdx >= 0) {
    const copy = entries.slice();
    const prev = copy[existingIdx]!;
    copy[existingIdx] = {
      ...prev,
      status,
      outcome: data.outcome ?? null,
      error_message: safeMessage,
      updated_at: nowIso,
    };
    return copy;
  }

  return [
    ...entries,
    {
      key,
      tool_call_id: hasCallId ? data.tool_call_id! : null,
      tool_name: data.tool_name,
      turn_index: turnIndex,
      status,
      outcome: data.outcome ?? null,
      arguments: {},
      result: null,
      summary: null,
      error_message: safeMessage,
      started_at: nowIso,
      updated_at: nowIso,
    },
  ];
}

/**
 * Return true when any currently running tool entry can mutate cart or order state.
 */
export function hasRunningMutatingTool(entries: ToolTraceEntry[]): boolean {
  return entries.some(
    (entry) => entry.status === "running" && isMutatingTool(entry.tool_name),
  );
}

/**
 * Mark in-flight running tool entries as `outcome_unknown` after cancellation or unexpected
 * stream disconnect. Because `tool_call_started` was already observed, the frontend cannot
 * know whether either a read-only or mutating tool finished on the server before interruption.
 * Completed and already-failed entries are preserved unchanged.
 */
export function markRunningToolsOnInterrupt(
  entries: ToolTraceEntry[],
  reason: "cancelled" | "disconnected",
  nowIso: string = new Date().toISOString(),
): ToolTraceEntry[] {
  const mutatingNote =
    reason === "cancelled"
      ? "The request may have completed on the server. Check your cart and order status before retrying."
      : "The request may have completed on the server before the connection was lost. Check your cart and order status before retrying.";
  const readOnlyNote =
    reason === "cancelled"
      ? "Stopped by user before completion. Whether this tool finished on the server is unknown."
      : "Stream ended unexpectedly before completion. Whether this tool finished on the server is unknown.";

  return entries.map((entry) => {
    if (entry.status !== "running") {
      return entry;
    }
    return {
      ...entry,
      status: "outcome_unknown",
      outcome: "outcome_unknown",
      error_message: isMutatingTool(entry.tool_name) ? mutatingNote : readOnlyNote,
      updated_at: nowIso,
    };
  });
}

export interface StreamInterruptResolution {
  entries: ToolTraceEntry[];
  shouldRefreshCart: boolean;
}

/**
 * Resolve stream interruption by always marking unfinished running tools as `outcome_unknown`
 * while reporting separately whether any unfinished running tool was mutating and warrants a
 * cart refresh. Checks `hasRunningMutatingTool()` before transitioning entries out of `running`.
 */
export function resolveStreamInterrupt(
  entries: ToolTraceEntry[],
  reason: "cancelled" | "disconnected",
  nowIso: string = new Date().toISOString(),
): StreamInterruptResolution {
  const shouldRefreshCart = hasRunningMutatingTool(entries);
  const nextEntries = markRunningToolsOnInterrupt(entries, reason, nowIso);
  return { entries: nextEntries, shouldRefreshCart };
}

export function formatToolStatusLabel(status: ToolTraceStatus): string {
  switch (status) {
    case "running":
      return "Running";
    case "completed":
      return "Completed";
    case "rejected_before_execution":
      return "Rejected (did not run)";
    case "executed_error":
      return "Execution error";
    case "outcome_unknown":
      return "Outcome unknown";
  }
}
