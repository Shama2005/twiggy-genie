/**
 * Pure, framework-free helpers for Phase 5.3D order history, lifecycle tracking,
 * safe cancellation, restaurant-name deduplication, and stale-request protection.
 *
 * Designed so Node's built-in test runner (`node --test`) can import this module directly.
 * Never calls or exposes the simulator-only POST /api/orders/{order_id}/advance endpoint.
 */

import type {
  OrderEventActor,
  OrderResponse,
  OrderStatus,
  OrderStatusEventResponse,
} from "./types";

export const MAX_CANCEL_REASON_LENGTH = 300;

export const ORDER_LIFECYCLE_STEPS: ReadonlyArray<Exclude<OrderStatus, "CANCELLED">> = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
];

export const CANCELLABLE_STATUSES: ReadonlySet<OrderStatus> = new Set([
  "PLACED",
  "ACCEPTED",
]);

export type OrderStatusTone = "sky" | "indigo" | "amber" | "orange" | "emerald" | "red";

export interface OrderStatusMeta {
  status: OrderStatus;
  label: string;
  shortLabel: string;
  description: string;
  tone: OrderStatusTone;
}

const ORDER_STATUS_META: Record<OrderStatus, OrderStatusMeta> = {
  PLACED: {
    status: "PLACED",
    label: "Placed",
    shortLabel: "Placed",
    description: "Your order has been received and is awaiting restaurant confirmation.",
    tone: "sky",
  },
  ACCEPTED: {
    status: "ACCEPTED",
    label: "Accepted",
    shortLabel: "Accepted",
    description: "The restaurant accepted your order.",
    tone: "indigo",
  },
  PREPARING: {
    status: "PREPARING",
    label: "Preparing",
    shortLabel: "Preparing",
    description: "Your food is being freshly prepared.",
    tone: "amber",
  },
  OUT_FOR_DELIVERY: {
    status: "OUT_FOR_DELIVERY",
    label: "Out for Delivery",
    shortLabel: "On the way",
    description: "Your order is on the way to your delivery address.",
    tone: "orange",
  },
  DELIVERED: {
    status: "DELIVERED",
    label: "Delivered",
    shortLabel: "Delivered",
    description: "Your order has been delivered.",
    tone: "emerald",
  },
  CANCELLED: {
    status: "CANCELLED",
    label: "Cancelled",
    shortLabel: "Cancelled",
    description: "This order was cancelled and will not be fulfilled.",
    tone: "red",
  },
};

export function getOrderStatusMeta(status: OrderStatus): OrderStatusMeta {
  return ORDER_STATUS_META[status];
}

export function isOrderCancellable(status: OrderStatus | string | null | undefined): boolean {
  if (typeof status !== "string") {
    return false;
  }
  return CANCELLABLE_STATUSES.has(status as OrderStatus);
}

export function formatOrderActorLabel(
  actor: OrderEventActor | string | null | undefined,
): string {
  switch (actor) {
    case "user":
      return "You";
    case "simulator":
      return "Order simulator";
    case "system":
      return "System";
    default:
      return actor ? String(actor) : "System";
  }
}

export function formatOrderShortId(orderId: string): string {
  const trimmed = orderId.trim();
  if (trimmed.length <= 10) {
    return trimmed;
  }
  return trimmed.slice(0, 8).toUpperCase();
}

export function formatOrderItemCount(items: ReadonlyArray<{ quantity: number }>): string {
  const totalQty = items.reduce((sum, item) => sum + (Number.isFinite(item.quantity) ? item.quantity : 0), 0);
  return totalQty === 1 ? "1 item" : `${totalQty} items`;
}

export type LifecycleStepState = "completed" | "current" | "upcoming" | "cancelled_at" | "skipped";

export interface LifecycleStepView {
  status: Exclude<OrderStatus, "CANCELLED">;
  label: string;
  state: LifecycleStepState;
}

export interface LifecycleView {
  isCancelled: boolean;
  isDelivered: boolean;
  cancelledFromStatus: Exclude<OrderStatus, "CANCELLED"> | null;
  steps: LifecycleStepView[];
}

/**
 * Compute linear lifecycle stepper state from the authoritative current `status`
 * and `statusEvents`. For cancelled orders, uses the CANCELLED event's
 * `previous_status` so no fake forward progress is ever displayed.
 */
export function buildLifecycleSteps(
  status: OrderStatus,
  statusEvents: ReadonlyArray<Pick<OrderStatusEventResponse, "previous_status" | "new_status">> = [],
): LifecycleView {
  if (status === "CANCELLED") {
    let cancelledFrom: Exclude<OrderStatus, "CANCELLED"> | null = null;
    for (let i = statusEvents.length - 1; i >= 0; i -= 1) {
      const ev = statusEvents[i];
      if (ev && ev.new_status === "CANCELLED" && ev.previous_status && ev.previous_status !== "CANCELLED") {
        cancelledFrom = ev.previous_status;
        break;
      }
    }

    const cancelledIdx = cancelledFrom ? ORDER_LIFECYCLE_STEPS.indexOf(cancelledFrom) : -1;

    return {
      isCancelled: true,
      isDelivered: false,
      cancelledFromStatus: cancelledFrom,
      steps: ORDER_LIFECYCLE_STEPS.map((stepStatus, idx) => {
        let state: LifecycleStepState = "skipped";
        if (cancelledIdx >= 0) {
          if (idx < cancelledIdx) {
            state = "completed";
          } else if (idx === cancelledIdx) {
            state = "cancelled_at";
          }
        }
        return {
          status: stepStatus,
          label: ORDER_STATUS_META[stepStatus].label,
          state,
        };
      }),
    };
  }

  const currentIdx = ORDER_LIFECYCLE_STEPS.indexOf(status);
  const isDelivered = status === "DELIVERED";

  return {
    isCancelled: false,
    isDelivered,
    cancelledFromStatus: null,
    steps: ORDER_LIFECYCLE_STEPS.map((stepStatus, idx) => {
      let state: LifecycleStepState = "upcoming";
      if (idx < currentIdx) {
        state = "completed";
      } else if (idx === currentIdx) {
        state = isDelivered ? "completed" : "current";
      }
      return {
        status: stepStatus,
        label: ORDER_STATUS_META[stepStatus].label,
        state,
      };
    }),
  };
}

export interface CancelReasonValidation {
  valid: boolean;
  value: string | null;
  error: string | null;
  length: number;
}

export function validateCancelReason(reason: string | null | undefined): CancelReasonValidation {
  if (typeof reason !== "string") {
    return { valid: true, value: null, error: null, length: 0 };
  }
  const trimmed = reason.trim();
  if (!trimmed) {
    return { valid: true, value: null, error: null, length: 0 };
  }
  if (trimmed.length > MAX_CANCEL_REASON_LENGTH) {
    return {
      valid: false,
      value: null,
      error: `Cancellation reason must be ${MAX_CANCEL_REASON_LENGTH} characters or fewer.`,
      length: trimmed.length,
    };
  }
  return { valid: true, value: trimmed, error: null, length: trimmed.length };
}

export function isUncertainCancelStatus(status: number | null | undefined): boolean {
  return status === null || status === undefined || status === 0 || status >= 500;
}

export interface ClassifiedCancelError {
  kind: "auth_expired" | "not_found" | "conflict" | "validation" | "uncertain" | "error";
  message: string;
  uncertain: boolean;
  shouldRefresh: boolean;
}

export function classifyCancelError(
  status: number | null | undefined,
  serverMessage?: string | null,
): ClassifiedCancelError {
  const detail = (serverMessage ?? "").trim();

  if (isUncertainCancelStatus(status)) {
    return {
      kind: "uncertain",
      message:
        "Could not confirm whether your cancellation completed because of a network or server error. Check the refreshed order status before trying again.",
      uncertain: true,
      shouldRefresh: true,
    };
  }

  if (status === 401) {
    return {
      kind: "auth_expired",
      message: "Your session has expired. Please sign in again.",
      uncertain: false,
      shouldRefresh: false,
    };
  }

  if (status === 404) {
    return {
      kind: "not_found",
      message: detail || "Order not found or you do not have access to it.",
      uncertain: false,
      shouldRefresh: false,
    };
  }

  if (status === 409) {
    return {
      kind: "conflict",
      message: detail || "This order can no longer be cancelled.",
      uncertain: false,
      shouldRefresh: true,
    };
  }

  if (status === 422) {
    return {
      kind: "validation",
      message: detail || "Cancellation request was invalid. Please review your reason and try again.",
      uncertain: false,
      shouldRefresh: false,
    };
  }

  return {
    kind: "error",
    message: detail || `Unable to cancel order (status ${status}).`,
    uncertain: false,
    shouldRefresh: false,
  };
}

export interface CancelOperationLock {
  /** Unique operation token held while a cancellation request is in flight. */
  current: symbol | null;
}

export interface CancelOrderExecutionResult {
  outcome: "cancelled" | "blocked" | "validation_error" | "error";
  order?: OrderResponse;
  refreshedOrder?: OrderResponse | null;
  error?: ClassifiedCancelError;
  validationError?: string | null;
  refreshFailed?: boolean;
  refreshWarning?: string | null;
}

/**
 * Execute a single deterministic order cancellation with an operation-scoped
 * duplicate-click lock and zero automatic retries. An older operation can never
 * release a newer operation's lock. Runs optional `refreshOrder()` in an isolated
 * try/catch so refresh failures never convert a confirmed cancellation into an error
 * or mask the original cancellation error.
 */
export async function executeCancelOrderOnce(options: {
  lockRef: CancelOperationLock;
  orderId: string;
  currentStatus: OrderStatus | string | null | undefined;
  reason?: string | null;
  cancelFn: (orderId: string, reason: string | null) => Promise<OrderResponse>;
  refreshOrder?: () => Promise<OrderResponse | null | void>;
  extractStatus: (err: unknown) => { status: number | null; message: string | null };
}): Promise<CancelOrderExecutionResult> {
  if (options.lockRef.current !== null || !isOrderCancellable(options.currentStatus)) {
    return { outcome: "blocked" };
  }

  const reasonCheck = validateCancelReason(options.reason);
  if (!reasonCheck.valid) {
    return {
      outcome: "validation_error",
      validationError: reasonCheck.error,
    };
  }

  const opToken = Symbol(`cancel:${options.orderId}`);
  options.lockRef.current = opToken;
  try {
    let cancelledOrder: OrderResponse;
    try {
      cancelledOrder = await options.cancelFn(options.orderId, reasonCheck.value);
    } catch (err: unknown) {
      const { status, message } = options.extractStatus(err);
      const classified = classifyCancelError(status, message);

      let refreshFailed = false;
      let refreshedOrder: OrderResponse | null = null;
      if (classified.shouldRefresh && options.refreshOrder) {
        try {
          const refreshed = await options.refreshOrder();
          refreshedOrder = refreshed ?? null;
        } catch {
          refreshFailed = true;
        }
      }

      return {
        outcome: "error",
        error: classified,
        refreshedOrder,
        refreshFailed,
        refreshWarning: refreshFailed
          ? "Could not refresh the latest order status automatically. Click Refresh status to verify."
          : null,
      };
    }

    let refreshFailed = false;
    let refreshedOrder: OrderResponse | null = null;
    if (options.refreshOrder) {
      try {
        const refreshed = await options.refreshOrder();
        refreshedOrder = refreshed ?? null;
      } catch {
        refreshFailed = true;
      }
    }

    return {
      outcome: "cancelled",
      order: cancelledOrder,
      refreshedOrder,
      refreshFailed,
      refreshWarning: refreshFailed
        ? "Your order was cancelled, but refreshing the full order view failed. The confirmed cancellation details are shown."
        : null,
    };
  } finally {
    // Release the lock strictly if this operation still owns it.
    if (options.lockRef.current === opToken) {
      options.lockRef.current = null;
    }
  }
}

export interface CancelResultUIState {
  order: OrderResponse | null;
  notFound: boolean;
  loadError: string | null;
  showCancelConfirm: boolean;
  cancelReason: string;
  cancelError: string | null;
  cancelWarning: string | null;
  cancelSuccess: string | null;
  updateTimestamp: boolean;
  shouldRefreshProfile: boolean;
}

/**
 * Pure state transition mapping a `CancelOrderExecutionResult` onto the detail page's
 * UI state. On HTTP 404, clears stale order details so cancellation controls and
 * outdated data are never left visible.
 */
export function applyCancelResultToOrderState(
  result: CancelOrderExecutionResult,
  currentState: {
    order: OrderResponse | null;
    loadError: string | null;
    showCancelConfirm: boolean;
    cancelReason: string;
  },
): CancelResultUIState {
  if (result.outcome === "blocked") {
    return {
      order: currentState.order,
      notFound: false,
      loadError: currentState.loadError,
      showCancelConfirm: currentState.showCancelConfirm,
      cancelReason: currentState.cancelReason,
      cancelError: null,
      cancelWarning: null,
      cancelSuccess: null,
      updateTimestamp: false,
      shouldRefreshProfile: false,
    };
  }

  if (result.outcome === "validation_error") {
    return {
      order: currentState.order,
      notFound: false,
      loadError: currentState.loadError,
      showCancelConfirm: true,
      cancelReason: currentState.cancelReason,
      cancelError: result.validationError ?? "Invalid cancellation reason.",
      cancelWarning: null,
      cancelSuccess: null,
      updateTimestamp: false,
      shouldRefreshProfile: false,
    };
  }

  if (result.outcome === "cancelled" && result.order) {
    return {
      order: result.refreshedOrder ?? result.order,
      notFound: false,
      loadError: null,
      showCancelConfirm: false,
      cancelReason: "",
      cancelError: null,
      cancelWarning: result.refreshWarning ?? null,
      cancelSuccess: "Your order has been cancelled.",
      updateTimestamp: true,
      shouldRefreshProfile: false,
    };
  }

  if (result.outcome === "error" && result.error) {
    if (result.error.kind === "auth_expired") {
      return {
        order: currentState.order,
        notFound: false,
        loadError: currentState.loadError,
        showCancelConfirm: currentState.showCancelConfirm,
        cancelReason: currentState.cancelReason,
        cancelError: result.error.message,
        cancelWarning: null,
        cancelSuccess: null,
        updateTimestamp: false,
        shouldRefreshProfile: true,
      };
    }

    if (result.error.kind === "validation") {
      return {
        order: currentState.order,
        notFound: false,
        loadError: currentState.loadError,
        showCancelConfirm: currentState.showCancelConfirm,
        cancelReason: currentState.cancelReason,
        cancelError: result.error.message,
        cancelWarning: null,
        cancelSuccess: null,
        updateTimestamp: false,
        shouldRefreshProfile: false,
      };
    }

    if (result.error.kind === "not_found") {
      return {
        order: null,
        notFound: true,
        loadError: result.error.message,
        showCancelConfirm: false,
        cancelReason: "",
        cancelError: null,
        cancelWarning: null,
        cancelSuccess: null,
        updateTimestamp: false,
        shouldRefreshProfile: false,
      };
    }

    if (result.error.kind === "conflict") {
      return {
        order: result.refreshedOrder ?? currentState.order,
        notFound: false,
        loadError: currentState.loadError,
        showCancelConfirm: false,
        cancelReason: currentState.cancelReason,
        cancelError: result.error.message,
        cancelWarning: result.refreshWarning ?? null,
        cancelSuccess: null,
        updateTimestamp: Boolean(result.refreshedOrder),
        shouldRefreshProfile: false,
      };
    }

    if (result.error.uncertain) {
      const combined = [result.error.message, result.refreshWarning]
        .filter(Boolean)
        .join(" ");
      return {
        order: result.refreshedOrder ?? currentState.order,
        notFound: false,
        loadError: currentState.loadError,
        showCancelConfirm: false,
        cancelReason: currentState.cancelReason,
        cancelError: null,
        cancelWarning: combined,
        cancelSuccess: null,
        updateTimestamp: Boolean(result.refreshedOrder),
        shouldRefreshProfile: false,
      };
    }

    return {
      order: currentState.order,
      notFound: false,
      loadError: currentState.loadError,
      showCancelConfirm: currentState.showCancelConfirm,
      cancelReason: currentState.cancelReason,
      cancelError: result.error.message,
      cancelWarning: null,
      cancelSuccess: null,
      updateTimestamp: false,
      shouldRefreshProfile: false,
    };
  }

  return {
    order: currentState.order,
    notFound: false,
    loadError: currentState.loadError,
    showCancelConfirm: currentState.showCancelConfirm,
    cancelReason: currentState.cancelReason,
    cancelError: "Unable to cancel order.",
    cancelWarning: null,
    cancelSuccess: null,
    updateTimestamp: false,
    shouldRefreshProfile: false,
  };
}

/**
 * Pure stale-request guard ensuring outdated responses or errors from an earlier
 * token/account or superseded request never overwrite current UI state.
 */
export function isRequestCurrent(guard: {
  activeToken: string | null | undefined;
  currentToken: string | null | undefined;
  requestSeq: number;
  currentSeq: number;
  mounted?: boolean;
}): boolean {
  if (guard.mounted === false) {
    return false;
  }
  if (!guard.activeToken || !guard.currentToken) {
    return false;
  }
  return guard.activeToken === guard.currentToken && guard.requestSeq === guard.currentSeq;
}

export function resolveRestaurantDisplayName(
  restaurantId: string,
  cache: ReadonlyMap<string, string> | Readonly<Record<string, string>>,
): string {
  let name: string | undefined;
  if (cache instanceof Map) {
    name = cache.get(restaurantId);
  } else {
    const record = cache as Readonly<Record<string, string>>;
    name = Object.prototype.hasOwnProperty.call(record, restaurantId)
      ? record[restaurantId]
      : undefined;
  }
  if (typeof name === "string" && name.trim().length > 0) {
    return name.trim();
  }
  return `Restaurant ${restaurantId}`;
}

export interface RestaurantNameCacheLoader {
  get: (restaurantId: string) => string | undefined;
  loadMissing: (restaurantIds: ReadonlyArray<string>) => Promise<Record<string, string>>;
  clear: () => void;
  snapshot: () => Record<string, string>;
}

/**
 * Create an in-memory cache that deduplicates concurrent public restaurant-name lookups.
 * Lookup failures gracefully omit the entry so UI falls back to `Restaurant <id>`.
 */
export function createRestaurantNameCacheLoader(
  fetchName: (restaurantId: string) => Promise<string | null>,
): RestaurantNameCacheLoader {
  const resolved = new Map<string, string>();
  const inFlight = new Map<string, Promise<void>>();
  let generation = 0;

  return {
    get(restaurantId: string) {
      return resolved.get(restaurantId);
    },
    async loadMissing(restaurantIds: ReadonlyArray<string>) {
      const myGeneration = generation;
      const uniqueIds = Array.from(
        new Set(restaurantIds.map((id) => id.trim()).filter(Boolean)),
      );
      const pending: Promise<void>[] = [];

      for (const id of uniqueIds) {
        if (resolved.has(id)) {
          continue;
        }
        const existing = inFlight.get(id);
        if (existing) {
          pending.push(existing);
          continue;
        }
        const task = (async () => {
          try {
            const name = await fetchName(id);
            if (myGeneration === generation && typeof name === "string" && name.trim()) {
              resolved.set(id, name.trim());
            }
          } catch {
            // Non-fatal fallback: keep displaying Restaurant <id>.
          } finally {
            if (myGeneration === generation) {
              inFlight.delete(id);
            }
          }
        })();
        inFlight.set(id, task);
        pending.push(task);
      }

      if (pending.length > 0) {
        await Promise.all(pending);
      }

      return Object.fromEntries(resolved.entries());
    },
    clear() {
      generation += 1;
      resolved.clear();
      inFlight.clear();
    },
    snapshot() {
      return Object.fromEntries(resolved.entries());
    },
  };
}
