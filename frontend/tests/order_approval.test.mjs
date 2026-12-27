import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  addKnownConversationId,
  getAccessToken,
  getKnownConversationIds,
  setAccessToken,
} from "../src/lib/authStorage.ts";
import { executeCartMutationOnce } from "../src/lib/cartMutation.ts";
import {
  buildUrlWithoutHash,
  canPlaceCheckoutOrder,
  classifyCheckoutError,
  evaluateCheckoutPreviewResult,
  executeApproveOrderOnce,
  executePlaceOrderOnce,
  formatRemainingTime,
  isCheckoutPreviewSuperseded,
  isConfirmationExpired,
  parseApprovalChallengeHash,
  stripHashPreservingHistory,
  validateApprovalUrl,
} from "../src/lib/orderApproval.ts";
import { toActiveOrderPreview } from "../src/lib/toolTrace.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(__dirname, "..");

const ORIGIN = "http://localhost:3000";
const VALID_CHALLENGE = "hvc_abcdefghijklmnopqrstuvwxyz123456";
const VALID_URL = `${ORIGIN}/approve-order/ref-12345#challenge=${VALID_CHALLENGE}`;

test("validateApprovalUrl accepts only exact same-origin approval URLs without query strings", () => {
  assert.equal(validateApprovalUrl(VALID_URL, ORIGIN), VALID_URL);
  assert.equal(validateApprovalUrl(VALID_URL, `${ORIGIN}/`), VALID_URL);

  // Wrong origin, scheme, or port.
  assert.equal(validateApprovalUrl(VALID_URL, "https://localhost:3000"), null);
  assert.equal(validateApprovalUrl(VALID_URL, "http://localhost:3001"), null);
  assert.equal(validateApprovalUrl(VALID_URL, "http://evil.example"), null);

  // Query string present.
  assert.equal(
    validateApprovalUrl(`${ORIGIN}/approve-order/ref-123?x=1#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );
  assert.equal(
    validateApprovalUrl(`${ORIGIN}/approve-order/ref-123?#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );

  // Wrong path or missing/malformed fragment.
  assert.equal(
    validateApprovalUrl(`${ORIGIN}/orders/ref-123#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );
  assert.equal(validateApprovalUrl(`${ORIGIN}/approve-order/ref-123`, ORIGIN), null);
  assert.equal(validateApprovalUrl(`${ORIGIN}/approve-order/ref-123#challenge=short`, ORIGIN), null);
  assert.equal(
    validateApprovalUrl(
      `${ORIGIN}/approve-order/ref-123#challenge=${VALID_CHALLENGE}&extra=1`,
      ORIGIN,
    ),
    null,
  );
  assert.equal(validateApprovalUrl(null, ORIGIN), null);
});

test("validateApprovalUrl rejects approval URLs containing userinfo credentials", () => {
  assert.equal(validateApprovalUrl(VALID_URL, ORIGIN), VALID_URL);
  assert.equal(
    validateApprovalUrl(`http://user@localhost:3000/approve-order/ref-12345#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );
  assert.equal(
    validateApprovalUrl(`http://:pass@localhost:3000/approve-order/ref-12345#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );
  assert.equal(
    validateApprovalUrl(`http://user:pass@localhost:3000/approve-order/ref-12345#challenge=${VALID_CHALLENGE}`, ORIGIN),
    null,
  );
});

test("parseApprovalChallengeHash parses strict single challenge fragments", () => {
  assert.equal(parseApprovalChallengeHash(`#challenge=${VALID_CHALLENGE}`), VALID_CHALLENGE);
  assert.equal(parseApprovalChallengeHash(`challenge=${VALID_CHALLENGE}`), VALID_CHALLENGE);

  assert.equal(parseApprovalChallengeHash(""), null);
  assert.equal(parseApprovalChallengeHash("#"), null);
  assert.equal(parseApprovalChallengeHash("#other=abcdef1234"), null);
  assert.equal(parseApprovalChallengeHash(`#challenge=${VALID_CHALLENGE}&foo=bar`), null);
  assert.equal(parseApprovalChallengeHash(`#challenge=${VALID_CHALLENGE}?foo=bar`), null);
  assert.equal(parseApprovalChallengeHash("#challenge=tiny"), null);
  assert.equal(parseApprovalChallengeHash(null), null);
});

test("isConfirmationExpired and formatRemainingTime handle boundaries and invalid dates", () => {
  const baseMs = Date.parse("2026-12-27T08:00:00Z");
  const expiresIso = "2026-12-27T08:05:00Z";

  assert.equal(isConfirmationExpired(expiresIso, baseMs), false);
  assert.equal(formatRemainingTime(expiresIso, baseMs), "5:00");

  assert.equal(isConfirmationExpired(expiresIso, baseMs + 125_000), false);
  assert.equal(formatRemainingTime(expiresIso, baseMs + 125_000), "2:55");

  // Exact boundary is expired.
  assert.equal(isConfirmationExpired(expiresIso, baseMs + 300_000), true);
  assert.equal(formatRemainingTime(expiresIso, baseMs + 300_000), "Expired");

  // Past and invalid/null values are expired.
  assert.equal(isConfirmationExpired(expiresIso, baseMs + 301_000), true);
  assert.equal(isConfirmationExpired("not-a-date", baseMs), true);
  assert.equal(isConfirmationExpired("", baseMs), true);
  assert.equal(isConfirmationExpired(null, baseMs), true);
  assert.equal(formatRemainingTime("invalid", baseMs), "Expired");
});

test("toActiveOrderPreview drops confirmation_id and preserves approval_url only when valid and same-origin", () => {
  const basePreview = {
    cart_id: "cart-1",
    cart_version: 3,
    restaurant_id: "R001",
    items: [{ dish_id: "D1", name: "Thali", quantity: 10, unit_price: 250, line_total: 2500 }],
    subtotal: 2500,
    total: 2500,
    delivery_address: "MG Road",
    delivery_city: "Bengaluru",
    eta_minutes: 35,
    eta_basis: "user_coordinates",
    default_budget: 500,
    exceeds_default_budget: true,
    requires_extra_confirmation: true,
    confirmation_id: "cnf_never_exposed_1234567890",
    confirmation_ref: "ref-12345",
    expires_at: "2026-12-27T08:05:00Z",
    approval_url: VALID_URL,
    warnings: [],
    validation_errors: [],
  };

  // Same-origin valid approval_url preserved in memory; confirmation_id ALWAYS dropped.
  const validOut = toActiveOrderPreview(basePreview, ORIGIN);
  assert.equal("confirmation_id" in validOut, false);
  assert.equal(validOut.approval_url, VALID_URL);

  // Cross-origin approval_url rejected.
  const crossOrigin = toActiveOrderPreview(
    {
      ...basePreview,
      approval_url: `https://attacker.example/approve-order/ref-12345#challenge=${VALID_CHALLENGE}`,
    },
    ORIGIN,
  );
  assert.equal("confirmation_id" in crossOrigin, false);
  assert.equal("approval_url" in crossOrigin, false);

  // Query-bearing approval_url rejected.
  const withQuery = toActiveOrderPreview(
    {
      ...basePreview,
      approval_url: `${ORIGIN}/approve-order/ref-12345?next=/evil#challenge=${VALID_CHALLENGE}`,
    },
    ORIGIN,
  );
  assert.equal("approval_url" in withQuery, false);
});

test("authStorage refuses to persist confirmation IDs, challenges, or approval URL fragments", () => {
  const store = new Map();
  const prevWindow = globalThis.window;
  globalThis.window = {
    sessionStorage: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
  };

  try {
    setAccessToken("cnf_secret_token_123456");
    setAccessToken(VALID_CHALLENGE);
    setAccessToken(VALID_URL);
    assert.equal(getAccessToken(), null);

    addKnownConversationId("cnf_bad_conv_id");
    addKnownConversationId(VALID_CHALLENGE);
    addKnownConversationId("conv-safe-123");
    assert.deepEqual(getKnownConversationIds(), ["conv-safe-123"]);
  } finally {
    globalThis.window = prevWindow;
  }
});

test("executePlaceOrderOnce blocks duplicate clicks and enforces checkout gating", async () => {
  const nowMs = Date.parse("2026-12-27T08:00:00Z");
  const expiresAt = "2026-12-27T08:05:00Z";

  assert.equal(
    canPlaceCheckoutOrder(
      {
        isPlacing: false,
        hasPlacedOrder: false,
        isSuperseded: true,
        hasValidationErrors: false,
        confirmationId: "cnf_valid_123",
        expiresAt,
      },
      nowMs,
    ),
    false,
  );

  const lockRef = { current: false };
  let placeCalls = 0;
  let refreshCalls = 0;
  let resolvePlace;

  const first = executePlaceOrderOnce({
    lockRef,
    confirmationId: "cnf_valid_123",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: () => {
      placeCalls += 1;
      return new Promise((resolve) => {
        resolvePlace = resolve;
      });
    },
    refreshCart: async () => {
      refreshCalls += 1;
    },
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });

  // Duplicate click while first request is still in flight.
  const second = await executePlaceOrderOnce({
    lockRef,
    confirmationId: "cnf_valid_123",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      return { id: "ord-dup" };
    },
    refreshCart: async () => {
      refreshCalls += 1;
    },
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });

  assert.equal(second.outcome, "blocked");
  resolvePlace({ id: "ord-1", status: "PLACED" });
  const firstRes = await first;

  assert.equal(firstRes.outcome, "placed");
  assert.equal(firstRes.order.id, "ord-1");
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);
  assert.equal(lockRef.current, false);
});

test("classifyCheckoutError and executePlaceOrderOnce handle 401/404/409/422 and uncertain outcomes safely", async () => {
  // 409 approval required MUST preserve confirmation so user can approve and place.
  const approvalNeeded = classifyCheckoutError(
    409,
    "Orders above ₹2000 require explicit browser approval before placement.",
  );
  assert.equal(approvalNeeded.kind, "approval_required");
  assert.equal(approvalNeeded.clearConfirmation, false);
  assert.equal(approvalNeeded.uncertain, false);

  // Other 409 / 401 / 404 / 422 clear confirmation.
  assert.equal(classifyCheckoutError(409, "Order confirmation has expired.").clearConfirmation, true);
  assert.equal(classifyCheckoutError(401, "Unauthorized").kind, "auth_expired");
  assert.equal(classifyCheckoutError(404, "Order confirmation not found.").kind, "not_found");
  assert.equal(classifyCheckoutError(422, "Invalid body").kind, "validation");

  // Network error (status 0) and 500 are uncertain and NEVER auto-retry.
  const nowMs = Date.parse("2026-12-27T08:00:00Z");
  const lockRef = { current: false };
  let placeCalls = 0;
  let refreshCalls = 0;

  const uncertainRes = await executePlaceOrderOnce({
    lockRef,
    confirmationId: "cnf_valid_123",
    expiresAt: "2026-12-27T08:05:00Z",
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      throw { status: 0, message: "Network failure" };
    },
    refreshCart: async () => {
      refreshCalls += 1;
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });

  assert.equal(uncertainRes.outcome, "error");
  assert.equal(uncertainRes.error.kind, "uncertain");
  assert.equal(uncertainRes.error.uncertain, true);
  assert.equal(uncertainRes.error.clearConfirmation, true);
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);
});

// ---------------------------------------------------------------------------
// Regression suite: Order placement vs cart refresh separation
// ---------------------------------------------------------------------------

test("executePlaceOrderOnce separates placement success from cart refresh success/failure", async () => {
  const nowMs = Date.parse("2026-12-27T08:00:00Z");
  const expiresAt = "2026-12-27T08:05:00Z";

  // 1. Placement succeeds and cart refresh succeeds.
  let placeCalls = 0;
  let refreshCalls = 0;
  const okBoth = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_ok_both",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      return { id: "ord-100", status: "PLACED" };
    },
    refreshCart: async () => {
      refreshCalls += 1;
    },
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });
  assert.equal(okBoth.outcome, "placed");
  assert.equal(okBoth.order.id, "ord-100");
  assert.equal(okBoth.refreshFailed, false);
  assert.equal(okBoth.refreshWarning, null);
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);

  // 2. Placement succeeds but cart refresh fails -> MUST remain placed with warning.
  placeCalls = 0;
  refreshCalls = 0;
  const placedRefreshFail = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_refresh_fail",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      return { id: "ord-101", status: "PLACED" };
    },
    refreshCart: async () => {
      refreshCalls += 1;
      throw new Error("Refresh 500");
    },
    extractStatus: () => ({ status: 0, message: "should not be called" }),
    nowMs,
  });
  assert.equal(placedRefreshFail.outcome, "placed");
  assert.equal(placedRefreshFail.order.id, "ord-101");
  assert.equal(placedRefreshFail.error, undefined);
  assert.equal(placedRefreshFail.refreshFailed, true);
  assert.match(placedRefreshFail.refreshWarning, /placed successfully/i);
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);

  // 3. Placement fails and cart refresh succeeds.
  placeCalls = 0;
  refreshCalls = 0;
  const failRefreshOk = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_place_409",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      throw { status: 409, message: "Cart changed before placement." };
    },
    refreshCart: async () => {
      refreshCalls += 1;
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });
  assert.equal(failRefreshOk.outcome, "error");
  assert.equal(failRefreshOk.error.kind, "conflict");
  assert.equal(failRefreshOk.error.message, "Cart changed before placement.");
  assert.equal(failRefreshOk.refreshFailed, false);
  assert.equal(failRefreshOk.refreshWarning, null);
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);

  // 4. Placement fails and cart refresh also fails -> original error MUST NOT be masked.
  placeCalls = 0;
  refreshCalls = 0;
  const failBoth = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_both_fail",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      throw { status: 409, message: "Restaurant is now closed." };
    },
    refreshCart: async () => {
      refreshCalls += 1;
      throw new Error("Refresh network timeout");
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });
  assert.equal(failBoth.outcome, "error");
  assert.equal(failBoth.error.kind, "conflict");
  assert.equal(failBoth.error.message, "Restaurant is now closed.");
  assert.equal(failBoth.refreshFailed, true);
  assert.match(failBoth.refreshWarning, /Could not refresh/i);
  assert.equal(placeCalls, 1);
  assert.equal(refreshCalls, 1);
});

test("executePlaceOrderOnce never retries POST placement and blocks high-value without approval URL", async () => {
  const nowMs = Date.parse("2026-12-27T08:00:00Z");
  const expiresAt = "2026-12-27T08:05:00Z";

  // High-value without approval URL is blocked before calling placeFn.
  let placeCalls = 0;
  const blockedHighValue = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_hv_missing_url",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    requiresExtraConfirmation: true,
    approvalUrl: null,
    placeFn: async () => {
      placeCalls += 1;
      return { id: "ord-never" };
    },
    refreshCart: async () => undefined,
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });
  assert.equal(blockedHighValue.outcome, "blocked");
  assert.equal(placeCalls, 0);

  // 503 failure runs placeFn exactly once (zero automatic retry).
  const res503 = await executePlaceOrderOnce({
    lockRef: { current: false },
    confirmationId: "cnf_503",
    expiresAt,
    hasValidationErrors: false,
    isSuperseded: false,
    hasPlacedOrder: false,
    placeFn: async () => {
      placeCalls += 1;
      throw { status: 503, message: "Service unavailable" };
    },
    refreshCart: async () => undefined,
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });
  assert.equal(res503.outcome, "error");
  assert.equal(res503.error.kind, "uncertain");
  assert.equal(placeCalls, 1);
});

// ---------------------------------------------------------------------------
// Regression suite: Cart mutation vs cart refresh separation
// ---------------------------------------------------------------------------

test("executeCartMutationOnce separates mutation success/failure from refresh outcome", async () => {
  const extractError = (err) => ({
    status: err?.status ?? null,
    message: err?.message ?? "Unknown error",
    uncertain: err?.status === undefined || err?.status === 0 || err?.status >= 500,
  });

  // 1. Mutation succeeds and refresh succeeds.
  const lockKeys = new Set();
  let seq = 0;
  const r1 = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D1",
    hasToken: true,
    action: async () => undefined,
    refreshCart: async () => ({ ok: true }),
    extractError,
  });
  if (r1.shouldIncrementSeq) seq += 1;
  assert.equal(r1.outcome, "succeeded");
  assert.equal(r1.ok, true);
  assert.equal(r1.refreshFailed, false);
  assert.equal(r1.shouldMarkStale, false);
  assert.equal(r1.mutationError, null);
  assert.equal(r1.mutationWarning, null);
  assert.equal(seq, 1);

  // 2. Mutation succeeds but refresh fails -> MUST remain ok: true, stale + warning, no error.
  const r2 = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D1",
    hasToken: true,
    action: async () => undefined,
    refreshCart: async () => ({ ok: false, errorMessage: "Preview 500" }),
    extractError,
  });
  if (r2.shouldIncrementSeq) seq += 1;
  assert.equal(r2.outcome, "succeeded");
  assert.equal(r2.ok, true);
  assert.equal(r2.uncertain, false);
  assert.equal(r2.refreshFailed, true);
  assert.equal(r2.shouldMarkStale, true);
  assert.equal(r2.mutationError, null);
  assert.match(r2.mutationWarning, /cart was updated/i);
  assert.equal(seq, 2);

  // 2b. Mutation succeeds and refresh throws -> same safe separation.
  const r2b = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D1",
    hasToken: true,
    action: async () => undefined,
    refreshCart: async () => {
      throw new Error("Refresh socket hang up");
    },
    extractError,
  });
  if (r2b.shouldIncrementSeq) seq += 1;
  assert.equal(r2b.ok, true);
  assert.equal(r2b.refreshFailed, true);
  assert.equal(r2b.shouldMarkStale, true);
  assert.equal(r2b.mutationError, null);
  assert.equal(seq, 3);

  // 3. Mutation fails (409) and refresh succeeds.
  const r3 = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D2",
    hasToken: true,
    action: async () => {
      throw { status: 409, message: "Dish unavailable." };
    },
    refreshCart: async () => ({ ok: true }),
    extractError,
  });
  if (r3.shouldIncrementSeq) seq += 1;
  assert.equal(r3.outcome, "error");
  assert.equal(r3.ok, false);
  assert.equal(r3.uncertain, false);
  assert.equal(r3.message, "Dish unavailable.");
  assert.equal(r3.mutationError, "Dish unavailable.");
  assert.equal(r3.refreshFailed, false);
  assert.equal(r3.mutationWarning, null);
  assert.equal(seq, 4);

  // 4. Mutation fails (409) and refresh also fails -> original error NOT masked.
  const r4 = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D2",
    hasToken: true,
    action: async () => {
      throw { status: 409, message: "Allergen conflict blocked." };
    },
    refreshCart: async () => {
      throw new Error("Preview down");
    },
    extractError,
  });
  if (r4.shouldIncrementSeq) seq += 1;
  assert.equal(r4.outcome, "error");
  assert.equal(r4.ok, false);
  assert.equal(r4.uncertain, false);
  assert.equal(r4.message, "Allergen conflict blocked.");
  assert.equal(r4.mutationError, "Allergen conflict blocked.");
  assert.equal(r4.refreshFailed, true);
  assert.equal(r4.shouldMarkStale, true);
  assert.match(r4.mutationWarning, /could not be refreshed/i);
  assert.equal(seq, 5);

  // 4b. Uncertain mutation failure + failed refresh preserves uncertainty warning.
  const r4b = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D2",
    hasToken: true,
    action: async () => {
      throw { status: 0, message: "Network dropped" };
    },
    refreshCart: async () => ({ ok: false }),
    extractError,
  });
  if (r4b.shouldIncrementSeq) seq += 1;
  assert.equal(r4b.ok, false);
  assert.equal(r4b.uncertain, true);
  assert.equal(r4b.refreshFailed, true);
  assert.equal(r4b.shouldMarkStale, true);
  assert.match(r4b.mutationWarning, /may already have completed/i);
  assert.match(r4b.mutationWarning, /could not be refreshed/i);
  assert.equal(seq, 6);
  assert.equal(lockKeys.size, 0);
});

test("executeCartMutationOnce enforces per-key concurrency lock and sequence rules", async () => {
  const lockKeys = new Set();
  let seq = 0;
  let actionCalls = 0;
  let resolveFirst;

  const firstPromise = executeCartMutationOnce({
    lockKeys,
    lockKey: "D1",
    hasToken: true,
    action: () => {
      actionCalls += 1;
      return new Promise((resolve) => {
        resolveFirst = resolve;
      });
    },
    refreshCart: async () => ({ ok: true }),
    extractError: () => ({ status: null, message: "err", uncertain: true }),
  });

  // Concurrent mutation on SAME dish key is blocked without incrementing seq.
  const duplicate = await executeCartMutationOnce({
    lockKeys,
    lockKey: "D1",
    hasToken: true,
    action: async () => {
      actionCalls += 1;
    },
    refreshCart: async () => ({ ok: true }),
    extractError: () => ({ status: null, message: "err", uncertain: true }),
  });
  if (duplicate.shouldIncrementSeq) seq += 1;
  assert.equal(duplicate.outcome, "blocked");
  assert.equal(duplicate.shouldIncrementSeq, false);
  assert.equal(actionCalls, 1);
  assert.equal(seq, 0);

  resolveFirst();
  const firstRes = await firstPromise;
  if (firstRes.shouldIncrementSeq) seq += 1;
  assert.equal(firstRes.ok, true);
  assert.equal(seq, 1);
  assert.equal(lockKeys.size, 0);
});

// ---------------------------------------------------------------------------
// Regression suite: Checkout preview race & high-value approval URL requirement
// ---------------------------------------------------------------------------

test("evaluateCheckoutPreviewResult and isCheckoutPreviewSuperseded prevent stale preview races", () => {
  const normalPreview = {
    cart_id: "cart-1",
    cart_version: 2,
    restaurant_id: "R001",
    total: 450,
    requires_extra_confirmation: false,
    confirmation_id: "cnf_normal_123",
    approval_url: null,
    validation_errors: [],
  };

  // 1. No mutation during preview: confirmation is retained.
  const clean = evaluateCheckoutPreviewResult({
    preview: normalPreview,
    expectedOrigin: ORIGIN,
    capturedMutationSeq: 3,
    currentMutationSeq: 3,
  });
  assert.equal(clean.isSuperseded, false);
  assert.equal(clean.confirmationId, "cnf_normal_123");
  assert.equal(clean.errorMessage, null);

  // 2. Mutation during preview: confirmation and approval_url are discarded immediately.
  const hvPreview = {
    ...normalPreview,
    total: 2500,
    requires_extra_confirmation: true,
    confirmation_id: "cnf_hv_stale",
    approval_url: VALID_URL,
  };
  const duringRace = evaluateCheckoutPreviewResult({
    preview: hvPreview,
    expectedOrigin: ORIGIN,
    capturedMutationSeq: 3,
    currentMutationSeq: 4,
  });
  assert.equal(duringRace.isSuperseded, true);
  assert.equal(duringRace.confirmationId, null);
  assert.equal(duringRace.approvalUrl, null);
  assert.match(duringRace.warningMessage, /refresh the checkout preview/i);

  // 3. Mutation immediately after preview (even if lastMutationSeqRef already saw it).
  const afterRaceSuperseded = isCheckoutPreviewSuperseded({
    capturedMutationSeq: 3,
    lastMutationSeq: 4,
    currentMutationSeq: 4,
    preview: normalPreview,
    cartPreview: normalPreview,
  });
  assert.equal(afterRaceSuperseded, true);

  // 4. Invalid or missing high-value approval URL: confirmationId is dropped and placement disabled.
  const missingUrl = evaluateCheckoutPreviewResult({
    preview: {
      ...normalPreview,
      total: 2500,
      requires_extra_confirmation: true,
      confirmation_id: "cnf_hv_bad",
      approval_url: null,
    },
    expectedOrigin: ORIGIN,
    capturedMutationSeq: 5,
    currentMutationSeq: 5,
  });
  assert.equal(missingUrl.confirmationId, null);
  assert.equal(missingUrl.approvalUrl, null);
  assert.equal(missingUrl.isSuperseded, false);
  assert.match(missingUrl.errorMessage, /FRONTEND_ORIGIN/i);

  const crossOriginUrl = evaluateCheckoutPreviewResult({
    preview: {
      ...normalPreview,
      total: 2500,
      requires_extra_confirmation: true,
      confirmation_id: "cnf_hv_cross",
      approval_url: `https://evil.example/approve-order/ref-1#challenge=${VALID_CHALLENGE}`,
    },
    expectedOrigin: ORIGIN,
    capturedMutationSeq: 5,
    currentMutationSeq: 5,
  });
  assert.equal(crossOriginUrl.confirmationId, null);
  assert.equal(crossOriginUrl.approvalUrl, null);
  assert.match(crossOriginUrl.errorMessage, /missing or invalid/i);

  // Valid high-value approval URL retains confirmationId & approvalUrl.
  const validHv = evaluateCheckoutPreviewResult({
    preview: {
      ...normalPreview,
      total: 2500,
      requires_extra_confirmation: true,
      confirmation_id: "cnf_hv_ok",
      approval_url: VALID_URL,
    },
    expectedOrigin: ORIGIN,
    capturedMutationSeq: 5,
    currentMutationSeq: 5,
  });
  assert.equal(validHv.confirmationId, "cnf_hv_ok");
  assert.equal(validHv.approvalUrl, VALID_URL);
  assert.equal(validHv.errorMessage, null);
});

// ---------------------------------------------------------------------------
// Regression suite: Approval page history, cookie-only transport, sign-in & locking
// ---------------------------------------------------------------------------

test("stripHashPreservingHistory removes fragment while preserving history.state and search params", () => {
  const nextJsHistoryState = { __NA: true, tree: ["approve-order", "ref-12345"] };
  const calls = [];
  const fakeWindow = {
    location: {
      pathname: "/approve-order/ref-12345",
      search: "?utm=test&view=compact",
      hash: `#challenge=${VALID_CHALLENGE}`,
    },
    history: {
      state: nextJsHistoryState,
      replaceState: (data, unused, url) => calls.push({ data, unused, url }),
    },
  };

  // Capture challenge before stripping.
  const captured = parseApprovalChallengeHash(fakeWindow.location.hash);
  assert.equal(captured, VALID_CHALLENGE);

  const stripped = stripHashPreservingHistory(fakeWindow);
  assert.equal(stripped, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].data, nextJsHistoryState);
  assert.equal(calls[0].unused, "");
  assert.equal(calls[0].url, "/approve-order/ref-12345?utm=test&view=compact");
  assert.equal(buildUrlWithoutHash("", "?a=1"), "/?a=1");

  // No hash -> no history call.
  const noHashWindow = {
    location: { pathname: "/approve-order/ref-12345", search: "?a=1", hash: "" },
    history: {
      state: nextJsHistoryState,
      replaceState: () => {
        throw new Error("should not be called");
      },
    },
  };
  assert.equal(stripHashPreservingHistory(noHashWindow), false);
});

test("cookieOnlyRequest never attaches Authorization header and rejects caller-supplied Authorization", async () => {
  const mod = await import("node:module");
  let cookieOnlyRequest;
  if (typeof mod.registerHooks === "function") {
    const authStoragePath = path.join(FRONTEND_ROOT, "src/lib/authStorage.ts");
    const hook = mod.registerHooks({
      resolve(specifier, context, nextResolve) {
        if (specifier === "@/lib/authStorage") {
          return {
            url: new URL(`file:///${authStoragePath.replace(/\\/g, "/")}`).href,
            shortCircuit: true,
          };
        }
        return nextResolve(specifier, context);
      },
    });
    try {
      const apiMod = await import(`../src/lib/api.ts?t=${Date.now()}`);
      cookieOnlyRequest = apiMod.cookieOnlyRequest;
    } finally {
      hook.deregister();
    }
  } else {
    assert.fail("Node module.registerHooks is required to execute api.ts directly.");
  }

  const prevWindow = globalThis.window;
  const prevFetch = globalThis.fetch;
  const seen = [];

  globalThis.window = {
    sessionStorage: {
      getItem: (k) => (k === "twiggy_access_token" ? "jwt_should_never_leak" : null),
      setItem: () => undefined,
      removeItem: () => undefined,
    },
  };
  globalThis.fetch = async (url, init) => {
    seen.push({ url, init });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };

  try {
    await cookieOnlyRequest("/api/orders/confirm-high-value", {
      method: "POST",
      body: { confirmation_ref: "ref-1", challenge: VALID_CHALLENGE },
      headers: { "X-Approval-Action": "confirm" },
    });
    assert.equal(seen.length, 1);
    assert.equal(seen[0].init.credentials, "include");
    assert.equal(seen[0].init.headers.has("Authorization"), false);
    assert.equal(seen[0].init.headers.get("X-Approval-Action"), "confirm");

    await assert.rejects(
      () =>
        cookieOnlyRequest("/api/orders/confirmations/ref-1", {
          headers: { Authorization: "Bearer forbidden" },
        }),
      /forbids Authorization headers/i,
    );
    assert.equal(seen.length, 1);
  } finally {
    globalThis.window = prevWindow;
    globalThis.fetch = prevFetch;
  }
});

test("executeApproveOrderOnce locks duplicates, preserves challenge on 401/403, and never auto-retries uncertain errors", async () => {
  const nowMs = Date.parse("2026-12-27T08:00:00Z");
  const expiresAt = "2026-12-27T08:05:00Z";
  const challengeRef = { current: VALID_CHALLENGE };
  const lockRef = { current: false };

  // 401 keeps challenge in memory for inline sign-in recovery.
  const needsSignIn = await executeApproveOrderOnce({
    lockRef,
    challengeRef,
    confirmationRef: "ref-1",
    expiresAt,
    hasApprovalResult: false,
    approvalBlocked: false,
    approveFn: async () => {
      throw { status: 401, message: "Missing cookie" };
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });
  assert.equal(needsSignIn.outcome, "needs_sign_in");
  assert.equal(needsSignIn.blockApproval, false);
  assert.equal(challengeRef.current, VALID_CHALLENGE);

  // Duplicate approval clicks remain blocked while first request is in flight.
  let approveCalls = 0;
  let resolveApprove;
  const first = executeApproveOrderOnce({
    lockRef,
    challengeRef,
    confirmationRef: "ref-1",
    expiresAt,
    hasApprovalResult: false,
    approvalBlocked: false,
    approveFn: () => {
      approveCalls += 1;
      return new Promise((resolve) => {
        resolveApprove = resolve;
      });
    },
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });
  const second = await executeApproveOrderOnce({
    lockRef,
    challengeRef,
    confirmationRef: "ref-1",
    expiresAt,
    hasApprovalResult: false,
    approvalBlocked: false,
    approveFn: async () => {
      approveCalls += 1;
      return { high_value_approved_at: "2026-12-27T08:01:00Z", expires_at: expiresAt };
    },
    extractStatus: () => ({ status: null, message: null }),
    nowMs,
  });
  assert.equal(second.outcome, "blocked");
  resolveApprove({ high_value_approved_at: "2026-12-27T08:01:00Z", expires_at: expiresAt });
  const firstRes = await first;
  assert.equal(firstRes.outcome, "approved");
  assert.equal(firstRes.clearChallenge, true);
  assert.equal(challengeRef.current, null);
  assert.equal(approveCalls, 1);

  // Uncertain network/5xx outcome blocks retry and runs approveFn exactly once.
  const uncertainChallenge = { current: VALID_CHALLENGE };
  let uncertainCalls = 0;
  const uncertain = await executeApproveOrderOnce({
    lockRef: { current: false },
    challengeRef: uncertainChallenge,
    confirmationRef: "ref-2",
    expiresAt,
    hasApprovalResult: false,
    approvalBlocked: false,
    approveFn: async () => {
      uncertainCalls += 1;
      throw { status: 502, message: "Bad gateway" };
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
    nowMs,
  });
  assert.equal(uncertain.outcome, "uncertain");
  assert.equal(uncertain.blockApproval, true);
  assert.match(uncertain.warningMessage, /Could not confirm whether approval was recorded/i);
  assert.equal(uncertainCalls, 1);
});

test("approve-order page keeps challenge out of login and clears stale approval errors after summary reload", () => {
  const pageSource = fs.readFileSync(
    path.join(FRONTEND_ROOT, "src/app/approve-order/[confirmation_ref]/page.tsx"),
    "utf8",
  );

  // Inline sign-in passes only email and password to login().
  assert.match(
    pageSource,
    /await login\(\{\s*email:\s*trimmedEmail,\s*password:\s*currentPassword\s*\}\);/,
  );

  // Successful loadConfirmationSummary clears stale approvalError and approvalWarning.
  assert.match(
    pageSource,
    /setSummary\(data\);[\s\S]{0,180}setApprovalError\(null\);[\s\S]{0,80}setApprovalWarning\(null\);/,
  );

  // Fragment stripping uses stripHashPreservingHistory(window) rather than replaceState(null, ...).
  assert.match(pageSource, /stripHashPreservingHistory\(window\)/);
  assert.doesNotMatch(pageSource, /history\.replaceState\(\s*null/);
});
