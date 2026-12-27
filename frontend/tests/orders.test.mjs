import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  CANCELLABLE_STATUSES,
  MAX_CANCEL_REASON_LENGTH,
  ORDER_LIFECYCLE_STEPS,
  applyCancelResultToOrderState,
  buildLifecycleSteps,
  classifyCancelError,
  createRestaurantNameCacheLoader,
  executeCancelOrderOnce,
  formatOrderActorLabel,
  formatOrderItemCount,
  formatOrderShortId,
  getOrderStatusMeta,
  isOrderCancellable,
  isRequestCurrent,
  resolveRestaurantDisplayName,
  validateCancelReason,
} from "../src/lib/orders.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_SRC = path.resolve(__dirname, "../src");

test("getOrderStatusMeta and constants cover all six order statuses", () => {
  assert.deepEqual(ORDER_LIFECYCLE_STEPS, [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
  ]);
  assert.deepEqual([...CANCELLABLE_STATUSES].sort(), ["ACCEPTED", "PLACED"]);

  const statuses = [
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
    "CANCELLED",
  ];
  for (const status of statuses) {
    const meta = getOrderStatusMeta(status);
    assert.equal(meta.status, status);
    assert.ok(meta.label.length > 0);
    assert.ok(meta.description.length > 0);
  }
});

test("buildLifecycleSteps computes active, delivered, and cancelled-from-PLACED/ACCEPTED accurately", () => {
  // PLACED
  const placed = buildLifecycleSteps("PLACED");
  assert.equal(placed.isCancelled, false);
  assert.equal(placed.isDelivered, false);
  assert.deepEqual(
    placed.steps.map((s) => s.state),
    ["current", "upcoming", "upcoming", "upcoming", "upcoming"],
  );

  // ACCEPTED
  assert.deepEqual(
    buildLifecycleSteps("ACCEPTED").steps.map((s) => s.state),
    ["completed", "current", "upcoming", "upcoming", "upcoming"],
  );

  // PREPARING
  assert.deepEqual(
    buildLifecycleSteps("PREPARING").steps.map((s) => s.state),
    ["completed", "completed", "current", "upcoming", "upcoming"],
  );

  // OUT_FOR_DELIVERY
  assert.deepEqual(
    buildLifecycleSteps("OUT_FOR_DELIVERY").steps.map((s) => s.state),
    ["completed", "completed", "completed", "current", "upcoming"],
  );

  // DELIVERED
  const delivered = buildLifecycleSteps("DELIVERED");
  assert.equal(delivered.isCancelled, false);
  assert.equal(delivered.isDelivered, true);
  assert.deepEqual(
    delivered.steps.map((s) => s.state),
    ["completed", "completed", "completed", "completed", "completed"],
  );

  // CANCELLED from PLACED -> no fake forward progress.
  const cancelledFromPlaced = buildLifecycleSteps("CANCELLED", [
    { previous_status: null, new_status: "PLACED" },
    { previous_status: "PLACED", new_status: "CANCELLED" },
  ]);
  assert.equal(cancelledFromPlaced.isCancelled, true);
  assert.equal(cancelledFromPlaced.cancelledFromStatus, "PLACED");
  assert.deepEqual(
    cancelledFromPlaced.steps.map((s) => s.state),
    ["cancelled_at", "skipped", "skipped", "skipped", "skipped"],
  );

  // CANCELLED from ACCEPTED -> PLACED completed, ACCEPTED cancelled_at, rest skipped.
  const cancelledFromAccepted = buildLifecycleSteps("CANCELLED", [
    { previous_status: null, new_status: "PLACED" },
    { previous_status: "PLACED", new_status: "ACCEPTED" },
    { previous_status: "ACCEPTED", new_status: "CANCELLED" },
  ]);
  assert.equal(cancelledFromAccepted.isCancelled, true);
  assert.equal(cancelledFromAccepted.cancelledFromStatus, "ACCEPTED");
  assert.deepEqual(
    cancelledFromAccepted.steps.map((s) => s.state),
    ["completed", "cancelled_at", "skipped", "skipped", "skipped"],
  );

  // CANCELLED with missing event history -> all skipped (never fake progress).
  const cancelledNoEvents = buildLifecycleSteps("CANCELLED", []);
  assert.equal(cancelledNoEvents.cancelledFromStatus, null);
  assert.deepEqual(
    cancelledNoEvents.steps.map((s) => s.state),
    ["skipped", "skipped", "skipped", "skipped", "skipped"],
  );
});

test("isOrderCancellable allows only PLACED and ACCEPTED", () => {
  assert.equal(isOrderCancellable("PLACED"), true);
  assert.equal(isOrderCancellable("ACCEPTED"), true);
  assert.equal(isOrderCancellable("PREPARING"), false);
  assert.equal(isOrderCancellable("OUT_FOR_DELIVERY"), false);
  assert.equal(isOrderCancellable("DELIVERED"), false);
  assert.equal(isOrderCancellable("CANCELLED"), false);
  assert.equal(isOrderCancellable(null), false);
  assert.equal(isOrderCancellable("UNKNOWN"), false);
});

test("validateCancelReason, actor labels, and order formatting helpers behave properly", () => {
  assert.deepEqual(validateCancelReason(null), {
    valid: true,
    value: null,
    error: null,
    length: 0,
  });
  assert.deepEqual(validateCancelReason("   "), {
    valid: true,
    value: null,
    error: null,
    length: 0,
  });
  assert.deepEqual(validateCancelReason("  Ordered wrong dish  "), {
    valid: true,
    value: "Ordered wrong dish",
    error: null,
    length: 18,
  });

  const exactLimit = "a".repeat(MAX_CANCEL_REASON_LENGTH);
  assert.equal(validateCancelReason(exactLimit).valid, true);

  const tooLong = "a".repeat(MAX_CANCEL_REASON_LENGTH + 1);
  const invalidRes = validateCancelReason(tooLong);
  assert.equal(invalidRes.valid, false);
  assert.match(invalidRes.error, /300 characters/);

  assert.equal(formatOrderActorLabel("user"), "You");
  assert.equal(formatOrderActorLabel("simulator"), "Order simulator");
  assert.equal(formatOrderActorLabel("system"), "System");
  assert.equal(formatOrderItemCount([{ quantity: 1 }]), "1 item");
  assert.equal(formatOrderItemCount([{ quantity: 2 }, { quantity: 1 }]), "3 items");
  assert.equal(formatOrderShortId("12345678-abcd-ef01-2345-6789abcdef01"), "12345678");
});

test("classifyCancelError classifies 401, 404, 409, 422, 0, and 5xx accurately", () => {
  const c401 = classifyCancelError(401, "Unauthorized");
  assert.equal(c401.kind, "auth_expired");
  assert.equal(c401.uncertain, false);
  assert.equal(c401.shouldRefresh, false);

  const c404 = classifyCancelError(404, "Order not found.");
  assert.equal(c404.kind, "not_found");
  assert.equal(c404.uncertain, false);
  assert.equal(c404.shouldRefresh, false);

  const c409 = classifyCancelError(409, "Order cannot be cancelled in status 'PREPARING'.");
  assert.equal(c409.kind, "conflict");
  assert.equal(c409.message, "Order cannot be cancelled in status 'PREPARING'.");
  assert.equal(c409.uncertain, false);
  assert.equal(c409.shouldRefresh, true);

  const c422 = classifyCancelError(422, "reason too long");
  assert.equal(c422.kind, "validation");
  assert.equal(c422.uncertain, false);
  assert.equal(c422.shouldRefresh, false);

  const c0 = classifyCancelError(0, "Network error");
  assert.equal(c0.kind, "uncertain");
  assert.equal(c0.uncertain, true);
  assert.equal(c0.shouldRefresh, true);

  const c500 = classifyCancelError(500, "Internal error");
  assert.equal(c500.kind, "uncertain");
  assert.equal(c500.uncertain, true);
  assert.equal(c500.shouldRefresh, true);

  const c503 = classifyCancelError(503, "Unavailable");
  assert.equal(c503.kind, "uncertain");
  assert.equal(c503.uncertain, true);
  assert.equal(c503.shouldRefresh, true);
});

test("executeCancelOrderOnce handles success + refresh failure, error + refresh failure, duplicates, and zero retries", async () => {
  // 1. Success + refresh failure MUST remain cancelled with separate warning.
  let cancelCalls = 0;
  let refreshCalls = 0;
  const okRefreshFail = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-1",
    currentStatus: "PLACED",
    reason: "  changed mind  ",
    cancelFn: async (id, reason) => {
      cancelCalls += 1;
      assert.equal(id, "ord-1");
      assert.equal(reason, "changed mind");
      return { id: "ord-1", status: "CANCELLED" };
    },
    refreshOrder: async () => {
      refreshCalls += 1;
      throw new Error("Refresh 500");
    },
    extractStatus: () => ({ status: 0, message: "should not be called" }),
  });
  assert.equal(okRefreshFail.outcome, "cancelled");
  assert.equal(okRefreshFail.order.status, "CANCELLED");
  assert.equal(okRefreshFail.error, undefined);
  assert.equal(okRefreshFail.refreshFailed, true);
  assert.match(okRefreshFail.refreshWarning, /was cancelled/i);
  assert.equal(cancelCalls, 1);
  assert.equal(refreshCalls, 1);

  // 2. 409 conflict + refresh failure MUST preserve original 409 message.
  cancelCalls = 0;
  refreshCalls = 0;
  const conflictRefreshFail = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-2",
    currentStatus: "ACCEPTED",
    cancelFn: async () => {
      cancelCalls += 1;
      throw { status: 409, message: "Order cannot be cancelled in status 'PREPARING'." };
    },
    refreshOrder: async () => {
      refreshCalls += 1;
      throw new Error("Refresh network timeout");
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
  });
  assert.equal(conflictRefreshFail.outcome, "error");
  assert.equal(conflictRefreshFail.error.kind, "conflict");
  assert.equal(
    conflictRefreshFail.error.message,
    "Order cannot be cancelled in status 'PREPARING'.",
  );
  assert.equal(conflictRefreshFail.refreshFailed, true);
  assert.match(conflictRefreshFail.refreshWarning, /Could not refresh/i);
  assert.equal(cancelCalls, 1);
  assert.equal(refreshCalls, 1);

  // 3. Uncertain outcome (502) executes cancelFn exactly once (zero auto-retry).
  cancelCalls = 0;
  refreshCalls = 0;
  const uncertainRes = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-3",
    currentStatus: "PLACED",
    cancelFn: async () => {
      cancelCalls += 1;
      throw { status: 502, message: "Bad gateway" };
    },
    refreshOrder: async () => {
      refreshCalls += 1;
      return { id: "ord-3", status: "PLACED" };
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
  });
  assert.equal(uncertainRes.outcome, "error");
  assert.equal(uncertainRes.error.uncertain, true);
  assert.equal(uncertainRes.refreshedOrder.status, "PLACED");
  assert.equal(cancelCalls, 1);
  assert.equal(refreshCalls, 1);

  // 4. Duplicate click blocked while first cancel is in flight.
  const lockRef = { current: null };
  let resolveCancel;
  cancelCalls = 0;
  const first = executeCancelOrderOnce({
    lockRef,
    orderId: "ord-4",
    currentStatus: "PLACED",
    cancelFn: () => {
      cancelCalls += 1;
      return new Promise((resolve) => {
        resolveCancel = resolve;
      });
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  const second = await executeCancelOrderOnce({
    lockRef,
    orderId: "ord-4",
    currentStatus: "PLACED",
    cancelFn: async () => {
      cancelCalls += 1;
      return { id: "ord-4", status: "CANCELLED" };
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  assert.equal(second.outcome, "blocked");
  resolveCancel({ id: "ord-4", status: "CANCELLED" });
  const firstRes = await first;
  assert.equal(firstRes.outcome, "cancelled");
  assert.equal(cancelCalls, 1);
  assert.equal(lockRef.current, null);

  // 5. Ineligible status blocked before network call.
  cancelCalls = 0;
  const ineligible = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-5",
    currentStatus: "PREPARING",
    cancelFn: async () => {
      cancelCalls += 1;
      return { id: "ord-5", status: "CANCELLED" };
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  assert.equal(ineligible.outcome, "blocked");
  assert.equal(cancelCalls, 0);

  // 6. Over-long reason returns validation_error without calling cancelFn.
  const badReason = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-6",
    currentStatus: "PLACED",
    reason: "x".repeat(301),
    cancelFn: async () => {
      cancelCalls += 1;
      return { id: "ord-6", status: "CANCELLED" };
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  assert.equal(badReason.outcome, "validation_error");
  assert.equal(cancelCalls, 0);
});

test("applyCancelResultToOrderState clears stale order details on HTTP 404", async () => {
  const existingOrder = { id: "ord-stale", status: "PLACED" };
  const cancelRes = await executeCancelOrderOnce({
    lockRef: { current: null },
    orderId: "ord-stale",
    currentStatus: "PLACED",
    reason: "changed mind",
    cancelFn: async () => {
      throw { status: 404, message: "Order not found." };
    },
    extractStatus: (err) => ({ status: err.status, message: err.message }),
  });

  const nextState = applyCancelResultToOrderState(cancelRes, {
    order: existingOrder,
    loadError: null,
    showCancelConfirm: true,
    cancelReason: "changed mind",
  });

  assert.equal(nextState.order, null);
  assert.equal(nextState.notFound, true);
  assert.equal(nextState.loadError, "Order not found.");
  assert.equal(nextState.showCancelConfirm, false);
  assert.equal(nextState.cancelReason, "");
  assert.equal(nextState.cancelSuccess, null);
  assert.equal(nextState.cancelWarning, null);
  assert.equal(nextState.cancelError, null);
  assert.equal(nextState.updateTimestamp, false);
  assert.equal(nextState.shouldRefreshProfile, false);
});

test("executeCancelOrderOnce operation-scoped lock prevents Order A completion from unlocking Order B", async () => {
  // Even if an external reset clears the shared lockRef between A and B,
  // Order A's finally block must NEVER clear Order B's active operation token.
  const sharedLockRef = { current: null };
  let resolveOrderA;
  let resolveOrderB;
  let callsA = 0;
  let callsB = 0;

  // 1. Start cancellation of Order A.
  const cancelA = executeCancelOrderOnce({
    lockRef: sharedLockRef,
    orderId: "ord-A",
    currentStatus: "PLACED",
    cancelFn: () => {
      callsA += 1;
      return new Promise((resolve) => {
        resolveOrderA = resolve;
      });
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  const tokenA = sharedLockRef.current;
  assert.equal(typeof tokenA, "symbol");

  // 2. Simulate navigation / account-switch clearing shared lockRef.current.
  sharedLockRef.current = null;

  // 3. Start cancellation of Order B independently.
  const cancelB = executeCancelOrderOnce({
    lockRef: sharedLockRef,
    orderId: "ord-B",
    currentStatus: "ACCEPTED",
    cancelFn: () => {
      callsB += 1;
      return new Promise((resolve) => {
        resolveOrderB = resolve;
      });
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  const tokenB = sharedLockRef.current;
  assert.equal(typeof tokenB, "symbol");
  assert.notEqual(tokenB, tokenA);

  // 4. Older Order A completes while Order B is still pending.
  resolveOrderA({ id: "ord-A", status: "CANCELLED" });
  const resultA = await cancelA;
  assert.equal(resultA.outcome, "cancelled");
  // Lock MUST STILL be held by Order B's operation token!
  assert.equal(sharedLockRef.current, tokenB);

  // 5. Duplicate click for Order B must still be blocked.
  const dupB = await executeCancelOrderOnce({
    lockRef: sharedLockRef,
    orderId: "ord-B",
    currentStatus: "ACCEPTED",
    cancelFn: async () => {
      callsB += 1;
      return { id: "ord-B", status: "CANCELLED" };
    },
    extractStatus: () => ({ status: null, message: null }),
  });
  assert.equal(dupB.outcome, "blocked");
  assert.equal(callsA, 1);
  assert.equal(callsB, 1);

  // 6. Completing Order B releases Order B's lock cleanly.
  resolveOrderB({ id: "ord-B", status: "CANCELLED" });
  const resultB = await cancelB;
  assert.equal(resultB.outcome, "cancelled");
  assert.equal(sharedLockRef.current, null);
});

test("isRequestCurrent rejects stale requests after token change, logout, newer request, or unmount", () => {
  assert.equal(
    isRequestCurrent({
      activeToken: "tok-a",
      currentToken: "tok-a",
      requestSeq: 2,
      currentSeq: 2,
      mounted: true,
    }),
    true,
  );
  // Token switched (account switch).
  assert.equal(
    isRequestCurrent({
      activeToken: "tok-a",
      currentToken: "tok-b",
      requestSeq: 2,
      currentSeq: 2,
      mounted: true,
    }),
    false,
  );
  // Logged out.
  assert.equal(
    isRequestCurrent({
      activeToken: "tok-a",
      currentToken: null,
      requestSeq: 2,
      currentSeq: 2,
      mounted: true,
    }),
    false,
  );
  // Superseded by newer request.
  assert.equal(
    isRequestCurrent({
      activeToken: "tok-a",
      currentToken: "tok-a",
      requestSeq: 2,
      currentSeq: 3,
      mounted: true,
    }),
    false,
  );
  // Unmounted component.
  assert.equal(
    isRequestCurrent({
      activeToken: "tok-a",
      currentToken: "tok-a",
      requestSeq: 2,
      currentSeq: 2,
      mounted: false,
    }),
    false,
  );
});

test("createRestaurantNameCacheLoader deduplicates lookups, caches results, falls back on failure, and clears cleanly", async () => {
  const calls = [];
  const loader = createRestaurantNameCacheLoader(async (id) => {
    calls.push(id);
    if (id === "R_FAIL") {
      throw new Error("404");
    }
    return `Name for ${id}`;
  });

  // Duplicate IDs across orders + concurrent calls trigger only one fetch per ID.
  const [snap1, snap2] = await Promise.all([
    loader.loadMissing(["R001", "R001", "R_FAIL"]),
    loader.loadMissing(["R001", "R002"]),
  ]);
  assert.deepEqual(calls.sort(), ["R001", "R002", "R_FAIL"]);
  assert.equal(resolveRestaurantDisplayName("R001", snap1), "Name for R001");
  assert.equal(resolveRestaurantDisplayName("R002", snap2), "Name for R002");
  assert.equal(resolveRestaurantDisplayName("R_FAIL", snap1), "Restaurant R_FAIL");

  // Second call for cached R001 does not refetch.
  await loader.loadMissing(["R001"]);
  assert.equal(calls.filter((id) => id === "R001").length, 1);

  // Clear wipes cached names (e.g. on logout / account switch).
  loader.clear();
  assert.deepEqual(loader.snapshot(), {});
});

test("frontend source never calls or exposes the simulator /advance endpoint", () => {
  function walk(dir) {
    const entries = fs.readdirSync(dir, { withFileTypes: true });
    const files = [];
    for (const entry of entries) {
      const fullPath = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        files.push(...walk(fullPath));
      } else if (/\.(ts|tsx|js|jsx|mjs)$/.test(entry.name)) {
        files.push(fullPath);
      }
    }
    return files;
  }

  for (const filePath of walk(FRONTEND_SRC)) {
    const content = fs.readFileSync(filePath, "utf8");
    assert.doesNotMatch(
      content,
      /['"`][^'"`\r\n]*\/api\/orders\/[^'"`\r\n]*\/advance|\/advance['"`]/,
      `Forbidden simulator /advance endpoint call found in ${filePath}`,
    );
  }
});
