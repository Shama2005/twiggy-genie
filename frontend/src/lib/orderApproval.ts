/**
 * Pure, framework-free helpers for order approval URL validation, challenge fragment
 * parsing, confirmation expiry tracking, and deterministic REST checkout gating.
 *
 * Designed so Node's built-in test runner (`node --test`) can import this module directly.
 * Never persists any confirmation ID, challenge, or approval URL to web storage.
 */

import type {
  OrderHighValueApprovalResponse,
  OrderPreviewResponse,
  OrderResponse,
} from "./types";

const APPROVAL_PATH_RE = /^\/approve-order\/[A-Za-z0-9_-]+$/;
const CHALLENGE_HASH_RE = /^#?challenge=([A-Za-z0-9_-]{8,})$/;

/**
 * Validate that `url` matches the exact expected frontend origin, the
 * `/approve-order/<ref>` route shape, has no query string, and carries a
 * single valid `#challenge=<token>` fragment. Returns normalized URL or null.
 */
export function validateApprovalUrl(
  url: unknown,
  expectedOrigin: string | null | undefined,
): string | null {
  if (typeof url !== "string" || !expectedOrigin || typeof expectedOrigin !== "string") {
    return null;
  }

  const trimmedUrl = url.trim();
  const trimmedOrigin = expectedOrigin.trim().replace(/\/+$/, "");
  if (!trimmedUrl || !trimmedOrigin) {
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
  if (parsed.username || parsed.password) {
    return null;
  }
  if (parsed.protocol !== expected.protocol || parsed.host.toLowerCase() !== expected.host.toLowerCase()) {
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

/**
 * Extract the high-value challenge token strictly from a `#challenge=<token>` hash.
 * Rejects empty, query-bearing, multi-parameter, or malformed hashes.
 */
export function parseApprovalChallengeHash(hash: string | null | undefined): string | null {
  if (typeof hash !== "string") {
    return null;
  }
  const trimmed = hash.trim();
  if (!trimmed || trimmed.includes("?") || trimmed.includes("&")) {
    return null;
  }
  const match = CHALLENGE_HASH_RE.exec(trimmed);
  return match ? match[1]! : null;
}

/**
 * Return true if `expiresAt` is missing, invalid, or at/before `nowMs`.
 */
export function isConfirmationExpired(
  expiresAt: string | null | undefined,
  nowMs: number = Date.now(),
): boolean {
  if (typeof expiresAt !== "string" || !expiresAt.trim()) {
    return true;
  }
  const targetMs = Date.parse(expiresAt);
  if (!Number.isFinite(targetMs)) {
    return true;
  }
  return targetMs <= nowMs;
}

/**
 * Format remaining confirmation validity time as `m:ss` (or `"Expired"`).
 */
export function formatRemainingTime(
  expiresAt: string | null | undefined,
  nowMs: number = Date.now(),
): string {
  if (typeof expiresAt !== "string" || !expiresAt.trim()) {
    return "Expired";
  }
  const targetMs = Date.parse(expiresAt);
  if (!Number.isFinite(targetMs)) {
    return "Expired";
  }
  const remainingSec = Math.floor((targetMs - nowMs) / 1000);
  if (remainingSec <= 0) {
    return "Expired";
  }
  const mins = Math.floor(remainingSec / 60);
  const secs = remainingSec % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function isUncertainHttpStatus(status: number | null | undefined): boolean {
  return status === null || status === undefined || status === 0 || status >= 500;
}

export interface ClassifiedCheckoutError {
  kind: "auth_expired" | "not_found" | "approval_required" | "conflict" | "validation" | "uncertain";
  message: string;
  /** True when the current confirmation cannot be reused and must be refreshed via preview. */
  clearConfirmation: boolean;
  /** True when the server may already have created the order despite the error. */
  uncertain: boolean;
}

/**
 * Classify HTTP errors from POST /api/orders/place into user-safe UI actions.
 * Never advises blindly retrying uncertain network/5xx outcomes.
 */
export function classifyCheckoutError(
  status: number | null | undefined,
  serverMessage?: string | null,
): ClassifiedCheckoutError {
  const detail = (serverMessage ?? "").trim();

  if (isUncertainHttpStatus(status)) {
    return {
      kind: "uncertain",
      message:
        "Could not confirm whether your order was placed because of a network or server error. Your cart has been refreshed — check your cart before trying again.",
      clearConfirmation: true,
      uncertain: true,
    };
  }

  if (status === 401) {
    return {
      kind: "auth_expired",
      message: "Your session has expired. Please sign in again.",
      clearConfirmation: true,
      uncertain: false,
    };
  }

  if (status === 404) {
    return {
      kind: "not_found",
      message: detail || "Order confirmation was not found. Please start checkout again.",
      clearConfirmation: true,
      uncertain: false,
    };
  }

  if (status === 409) {
    const lower = detail.toLowerCase();
    // Preserve valid high-value confirmation so user can complete browser approval and place.
    if (lower.includes("browser approval") || lower.includes("orders above")) {
      return {
        kind: "approval_required",
        message:
          detail || "Explicit browser approval is required before placing this high-value order.",
        clearConfirmation: false,
        uncertain: false,
      };
    }
    return {
      kind: "conflict",
      message: detail || "This order preview is no longer valid. Please review your cart again.",
      clearConfirmation: true,
      uncertain: false,
    };
  }

  if (status === 422) {
    return {
      kind: "validation",
      message: detail || "Order request was invalid. Please start checkout again.",
      clearConfirmation: true,
      uncertain: false,
    };
  }

  return {
    kind: "conflict",
    message: detail || `Order placement failed with status ${status}.`,
    clearConfirmation: true,
    uncertain: false,
  };
}

export interface CheckoutExecutionState {
  isPlacing: boolean;
  hasPlacedOrder: boolean;
  isSuperseded: boolean;
  hasValidationErrors: boolean;
  confirmationId: string | null;
  expiresAt: string | null;
  requiresExtraConfirmation?: boolean;
  approvalUrl?: string | null;
}

export function canPlaceCheckoutOrder(
  state: CheckoutExecutionState,
  nowMs: number = Date.now(),
): boolean {
  if (state.isPlacing || state.hasPlacedOrder || state.isSuperseded) {
    return false;
  }
  if (state.hasValidationErrors || !state.confirmationId) {
    return false;
  }
  if (state.requiresExtraConfirmation && !state.approvalUrl) {
    return false;
  }
  if (isConfirmationExpired(state.expiresAt, nowMs)) {
    return false;
  }
  return true;
}

export interface CheckoutPreviewEvaluation {
  confirmationId: string | null;
  approvalUrl: string | null;
  isSuperseded: boolean;
  errorMessage: string | null;
  warningMessage: string | null;
}

/**
 * Evaluate a completed POST /api/orders/preview response against the mutation sequence
 * captured before the request started and validate high-value approval URL requirements.
 */
export function evaluateCheckoutPreviewResult(options: {
  preview: Pick<
    OrderPreviewResponse,
    "requires_extra_confirmation" | "confirmation_id" | "approval_url" | "validation_errors"
  >;
  expectedOrigin: string | null | undefined;
  capturedMutationSeq: number;
  currentMutationSeq: number;
}): CheckoutPreviewEvaluation {
  const { preview, expectedOrigin, capturedMutationSeq, currentMutationSeq } = options;

  if (currentMutationSeq !== capturedMutationSeq) {
    return {
      confirmationId: null,
      approvalUrl: null,
      isSuperseded: true,
      errorMessage: null,
      warningMessage:
        "Your cart changed while this checkout preview was loading. Refresh the checkout preview before placing an order.",
    };
  }

  const safeApprovalUrl = preview.requires_extra_confirmation
    ? validateApprovalUrl(preview.approval_url, expectedOrigin)
    : null;

  if (
    preview.requires_extra_confirmation &&
    preview.validation_errors.length === 0 &&
    !safeApprovalUrl
  ) {
    return {
      confirmationId: null,
      approvalUrl: null,
      isSuperseded: false,
      errorMessage:
        "High-value order approval link is missing or invalid. Check FRONTEND_ORIGIN configuration and generate a fresh checkout preview after it is fixed.",
      warningMessage: null,
    };
  }

  return {
    confirmationId:
      preview.validation_errors.length === 0 && preview.confirmation_id
        ? preview.confirmation_id
        : null,
    approvalUrl: safeApprovalUrl,
    isSuperseded: false,
    errorMessage: null,
    warningMessage: null,
  };
}

export interface CartSnapshotComparable {
  cart_id: string | null;
  cart_version: number | null;
  restaurant_id: string | null;
  total: number;
}

export function isCheckoutPreviewSuperseded(options: {
  capturedMutationSeq: number;
  lastMutationSeq: number;
  currentMutationSeq: number;
  preview: CartSnapshotComparable;
  cartPreview: CartSnapshotComparable | null;
}): boolean {
  const mutationOccurred =
    options.currentMutationSeq !== options.lastMutationSeq ||
    options.currentMutationSeq !== options.capturedMutationSeq;

  if (mutationOccurred) {
    return true;
  }
  if (!options.cartPreview) {
    return true;
  }
  return (
    options.cartPreview.cart_id !== options.preview.cart_id ||
    options.cartPreview.cart_version !== options.preview.cart_version ||
    options.cartPreview.restaurant_id !== options.preview.restaurant_id ||
    options.cartPreview.total !== options.preview.total
  );
}

export interface PlaceOrderExecutionResult {
  outcome: "placed" | "blocked" | "error";
  order?: OrderResponse;
  error?: ClassifiedCheckoutError;
  refreshFailed?: boolean;
  refreshWarning?: string | null;
}

/**
 * Execute a single deterministic order placement attempt with duplicate-click locking.
 * Never automatically retries placement. Runs `refreshCart()` in an isolated try/catch
 * so a refresh failure never turns a successful placement into an error or masks the
 * original placement error.
 */
export async function executePlaceOrderOnce(options: {
  lockRef: { current: boolean };
  confirmationId: string | null;
  expiresAt: string | null;
  hasValidationErrors: boolean;
  isSuperseded: boolean;
  hasPlacedOrder: boolean;
  requiresExtraConfirmation?: boolean;
  approvalUrl?: string | null;
  placeFn: (confirmationId: string) => Promise<OrderResponse>;
  refreshCart: () => Promise<unknown>;
  extractStatus: (err: unknown) => { status: number | null; message: string | null };
  nowMs?: number;
}): Promise<PlaceOrderExecutionResult> {
  if (
    options.lockRef.current ||
    !canPlaceCheckoutOrder(
      {
        isPlacing: false,
        hasPlacedOrder: options.hasPlacedOrder,
        isSuperseded: options.isSuperseded,
        hasValidationErrors: options.hasValidationErrors,
        confirmationId: options.confirmationId,
        expiresAt: options.expiresAt,
        requiresExtraConfirmation: options.requiresExtraConfirmation,
        approvalUrl: options.approvalUrl,
      },
      options.nowMs,
    )
  ) {
    return { outcome: "blocked" };
  }

  options.lockRef.current = true;
  try {
    let order: OrderResponse;
    try {
      order = await options.placeFn(options.confirmationId!);
    } catch (err: unknown) {
      const { status, message } = options.extractStatus(err);
      const classified = classifyCheckoutError(status, message);
      let refreshFailed = false;
      try {
        await options.refreshCart();
      } catch {
        refreshFailed = true;
      }
      return {
        outcome: "error",
        error: classified,
        refreshFailed,
        refreshWarning: refreshFailed
          ? "Could not refresh your cart preview after this order attempt. Please click Refresh before trying again."
          : null,
      };
    }

    let refreshFailed = false;
    try {
      await options.refreshCart();
    } catch {
      refreshFailed = true;
    }

    return {
      outcome: "placed",
      order,
      refreshFailed,
      refreshWarning: refreshFailed
        ? "Your order was placed successfully, but the Live Cart could not be refreshed automatically. Please click Refresh to update your cart view."
        : null,
    };
  } finally {
    options.lockRef.current = false;
  }
}

export function buildUrlWithoutHash(pathname: string, search: string): string {
  const safePathname = pathname || "/";
  const safeSearch = search ?? "";
  return `${safePathname}${safeSearch}`;
}

/**
 * Strip the URL fragment (e.g. `#challenge=...`) while preserving browser/Next.js
 * history state, pathname, and any existing search parameters.
 */
export function stripHashPreservingHistory(win: {
  location: { pathname: string; search: string; hash: string };
  history: {
    state: unknown;
    replaceState: (data: unknown, unused: string, url?: string | URL | null) => void;
  };
}): boolean {
  if (!win.location.hash) {
    return false;
  }
  win.history.replaceState(
    win.history.state,
    "",
    buildUrlWithoutHash(win.location.pathname, win.location.search),
  );
  return true;
}

export interface ApproveOrderExecutionResult {
  outcome: "approved" | "blocked" | "needs_sign_in" | "uncertain" | "error";
  result?: OrderHighValueApprovalResponse;
  errorMessage?: string | null;
  warningMessage?: string | null;
  blockApproval: boolean;
  clearChallenge: boolean;
}

/**
 * Execute a single browser-cookie high-value order approval attempt with duplicate-click
 * locking and zero automatic retries. Keeps the challenge in memory on 401/403 so inline
 * sign-in can recover seamlessly.
 */
export async function executeApproveOrderOnce(options: {
  lockRef: { current: boolean };
  challengeRef: { current: string | null };
  confirmationRef: string;
  expiresAt: string | null;
  hasApprovalResult: boolean;
  approvalBlocked: boolean;
  approveFn: (
    confirmationRef: string,
    challenge: string,
  ) => Promise<OrderHighValueApprovalResponse>;
  extractStatus: (err: unknown) => { status: number | null; message: string | null };
  nowMs?: number;
}): Promise<ApproveOrderExecutionResult> {
  if (options.lockRef.current || options.hasApprovalResult || options.approvalBlocked) {
    return {
      outcome: "blocked",
      blockApproval: options.approvalBlocked,
      clearChallenge: false,
    };
  }

  const challenge = options.challengeRef.current;
  if (!challenge) {
    return {
      outcome: "error",
      errorMessage:
        "The approval challenge is missing. Reopen the original approval link from your checkout tab.",
      blockApproval: false,
      clearChallenge: false,
    };
  }

  if (isConfirmationExpired(options.expiresAt, options.nowMs)) {
    return {
      outcome: "error",
      errorMessage: "This confirmation has expired. Please create a new checkout preview.",
      blockApproval: true,
      clearChallenge: false,
    };
  }

  options.lockRef.current = true;
  try {
    const result = await options.approveFn(options.confirmationRef, challenge);
    // Drop challenge from memory immediately after successful approval.
    options.challengeRef.current = null;
    return {
      outcome: "approved",
      result,
      blockApproval: true,
      clearChallenge: true,
    };
  } catch (err: unknown) {
    const { status, message } = options.extractStatus(err);
    const detail = (message ?? "").trim();

    if (status === 401 || status === 403) {
      // Keep challengeRef.current intact in memory so user can sign in inline and retry.
      return {
        outcome: "needs_sign_in",
        errorMessage:
          status === 401
            ? "Browser session cookie missing. Please sign in below to continue."
            : detail || "Browser session rejected. Please sign in again below.",
        blockApproval: false,
        clearChallenge: false,
      };
    }

    if (status === 404) {
      return {
        outcome: "error",
        errorMessage: "Order confirmation not found or invalid approval link.",
        blockApproval: true,
        clearChallenge: false,
      };
    }

    if (status === 409) {
      return {
        outcome: "error",
        errorMessage: detail || "This confirmation cannot be approved.",
        blockApproval: true,
        clearChallenge: false,
      };
    }

    if (isUncertainHttpStatus(status)) {
      // Never auto-retry uncertain network/5xx outcomes.
      return {
        outcome: "uncertain",
        warningMessage:
          "Could not confirm whether approval was recorded due to a network or server error. Return to your checkout tab to check before reopening the approval link.",
        blockApproval: true,
        clearChallenge: false,
      };
    }

    return {
      outcome: "error",
      errorMessage: detail || "Unable to record approval.",
      blockApproval: true,
      clearChallenge: false,
    };
  } finally {
    options.lockRef.current = false;
  }
}
