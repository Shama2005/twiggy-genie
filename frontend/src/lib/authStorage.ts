/**
 * SSR-safe sessionStorage helpers for the current browser tab.
 *
 * Security boundary:
 * - Stores ONLY the short-lived Bearer access JWT and non-secret conversation ID metadata.
 * - Never uses localStorage for credentials.
 * - Never reads or writes cookies (`twiggy_web_session` is HttpOnly and backend-managed).
 * - Never stores raw confirmation IDs (`cnf_...`) or high-value approval challenges (`#challenge=...`).
 *
 * Note: The backend currently exposes GET /api/agent/conversations/{id} (metadata only)
 * and DELETE /api/agent/conversations/{id}, with NO conversation-list or message-history endpoint.
 */

const ACCESS_TOKEN_KEY = "twiggy_genie.access_token";
const CONVERSATION_IDS_KEY = "twiggy_genie.conversation_ids";
const MAX_TRACKED_CONVERSATIONS = 25;

const FORBIDDEN_SECRET_PATTERN = /(?:cnf_|hvc_|#challenge=)/i;

function getSessionStorage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function getAccessToken(): string | null {
  const storage = getSessionStorage();
  if (!storage) {
    return null;
  }
  const value = storage.getItem(ACCESS_TOKEN_KEY);
  return value && value.trim().length > 0 ? value : null;
}

export function setAccessToken(token: string): void {
  const storage = getSessionStorage();
  if (!storage) {
    return;
  }
  const trimmed = token.trim();
  if (!trimmed || FORBIDDEN_SECRET_PATTERN.test(trimmed)) {
    return;
  }
  storage.setItem(ACCESS_TOKEN_KEY, trimmed);
}

export function clearAccessToken(): void {
  const storage = getSessionStorage();
  if (!storage) {
    return;
  }
  storage.removeItem(ACCESS_TOKEN_KEY);
}

function isSafeConversationId(value: unknown): value is string {
  if (typeof value !== "string") {
    return false;
  }
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 128) {
    return false;
  }
  if (FORBIDDEN_SECRET_PATTERN.test(trimmed)) {
    return false;
  }
  return /^[A-Za-z0-9_-]+$/.test(trimmed);
}

export function getKnownConversationIds(): string[] {
  const storage = getSessionStorage();
  if (!storage) {
    return [];
  }
  const raw = storage.getItem(CONVERSATION_IDS_KEY);
  if (!raw) {
    return [];
  }
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) {
      return [];
    }
    return parsed.filter(isSafeConversationId).slice(0, MAX_TRACKED_CONVERSATIONS);
  } catch {
    return [];
  }
}

export function addKnownConversationId(conversationId: string): string[] {
  const storage = getSessionStorage();
  const trimmed = conversationId.trim();
  if (!isSafeConversationId(trimmed)) {
    return getKnownConversationIds();
  }
  const existing = getKnownConversationIds().filter((id) => id !== trimmed);
  const next = [trimmed, ...existing].slice(0, MAX_TRACKED_CONVERSATIONS);
  if (storage) {
    storage.setItem(CONVERSATION_IDS_KEY, JSON.stringify(next));
  }
  return next;
}

export function removeKnownConversationId(conversationId: string): string[] {
  const storage = getSessionStorage();
  const trimmed = conversationId.trim();
  const next = getKnownConversationIds().filter((id) => id !== trimmed);
  if (storage) {
    storage.setItem(CONVERSATION_IDS_KEY, JSON.stringify(next));
  }
  return next;
}

export function clearKnownConversationIds(): void {
  const storage = getSessionStorage();
  if (!storage) {
    return;
  }
  storage.removeItem(CONVERSATION_IDS_KEY);
}

export function clearAuthSessionStorage(): void {
  clearAccessToken();
  clearKnownConversationIds();
}
