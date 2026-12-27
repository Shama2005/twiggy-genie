/**
 * Pure, framework-free helper separating cart mutation execution from cart preview refresh.
 *
 * Guarantees:
 * - A successful mutation followed by a failed refresh ALWAYS returns `ok: true` with
 *   `refreshFailed: true` and `shouldMarkStale: true`.
 * - A failed mutation preserves its original error/uncertainty classification even when
 *   the follow-up cart refresh also fails.
 * - Never retries a mutation automatically.
 * - Enforces a per-key concurrency lock and tracks whether `cartMutationSeq` should increment.
 */

export interface CartRefreshOutcome {
  ok: boolean;
  errorMessage?: string | null;
}

export interface CartMutationExecutionResult {
  outcome: "blocked" | "succeeded" | "auth_expired" | "error";
  ok: boolean;
  uncertain: boolean;
  message: string | null;
  refreshFailed: boolean;
  refreshWarning: string | null;
  mutationWarning: string | null;
  mutationError: string | null;
  shouldMarkStale: boolean;
  shouldIncrementSeq: boolean;
}

export async function executeCartMutationOnce(options: {
  lockKeys: Set<string>;
  lockKey: string;
  hasToken: boolean;
  action: () => Promise<void>;
  refreshCart: () => Promise<CartRefreshOutcome | void>;
  extractError: (err: unknown) => {
    status: number | null;
    message: string;
    uncertain: boolean;
  };
  allowNotFoundAsSuccess?: boolean;
}): Promise<CartMutationExecutionResult> {
  if (!options.hasToken) {
    return {
      outcome: "blocked",
      ok: false,
      uncertain: false,
      message: "You must be signed in to update your cart.",
      refreshFailed: false,
      refreshWarning: null,
      mutationWarning: null,
      mutationError: null,
      shouldMarkStale: false,
      shouldIncrementSeq: false,
    };
  }

  if (options.lockKeys.has(options.lockKey)) {
    return {
      outcome: "blocked",
      ok: false,
      uncertain: false,
      message: "A cart update for this item is already in progress.",
      refreshFailed: false,
      refreshWarning: null,
      mutationWarning: null,
      mutationError: null,
      shouldMarkStale: false,
      shouldIncrementSeq: false,
    };
  }

  options.lockKeys.add(options.lockKey);

  let mutationSucceeded = false;
  let originalStatus: number | null = null;
  let originalMessage: string | null = null;
  let originalUncertain = false;

  try {
    try {
      await options.action();
      mutationSucceeded = true;
    } catch (err: unknown) {
      const extracted = options.extractError(err);
      if (options.allowNotFoundAsSuccess && extracted.status === 404) {
        mutationSucceeded = true;
      } else {
        originalStatus = extracted.status;
        originalMessage = extracted.message;
        originalUncertain = extracted.uncertain;
      }
    }

    if (!mutationSucceeded && originalStatus === 401) {
      return {
        outcome: "auth_expired",
        ok: false,
        uncertain: false,
        message: "Your session has expired. Please sign in again.",
        refreshFailed: false,
        refreshWarning: null,
        mutationWarning: null,
        mutationError: "Your session has expired. Please sign in again.",
        shouldMarkStale: false,
        shouldIncrementSeq: true,
      };
    }

    // Always run refresh in an isolated try/catch so refresh failures never alter
    // mutation success or mask the original mutation error.
    let refreshFailed = false;
    try {
      const refreshRes = await options.refreshCart();
      if (refreshRes && refreshRes.ok === false) {
        refreshFailed = true;
      }
    } catch {
      refreshFailed = true;
    }

    if (mutationSucceeded) {
      const refreshWarning = refreshFailed
        ? "Your cart was updated, but the displayed cart could not be refreshed automatically. Displayed data may be out of date — click Refresh to sync."
        : null;
      return {
        outcome: "succeeded",
        ok: true,
        uncertain: false,
        message: null,
        refreshFailed,
        refreshWarning,
        mutationWarning: refreshWarning,
        mutationError: null,
        shouldMarkStale: refreshFailed,
        shouldIncrementSeq: true,
      };
    }

    const msg = originalMessage ?? "Could not confirm whether the cart update completed.";
    const refreshWarning = refreshFailed
      ? "The cart preview could not be refreshed automatically after this attempt. Displayed data may be out of date — click Refresh to sync."
      : null;

    if (originalUncertain) {
      return {
        outcome: "error",
        ok: false,
        uncertain: true,
        message: msg,
        refreshFailed,
        refreshWarning,
        mutationWarning: refreshFailed
          ? "This cart change may already have completed on the server, and the cart could not be refreshed automatically. Click Refresh to check your cart before retrying."
          : "This cart change may already have completed on the server. The cart has been refreshed below before you retry.",
        mutationError: null,
        shouldMarkStale: refreshFailed,
        shouldIncrementSeq: true,
      };
    }

    return {
      outcome: "error",
      ok: false,
      uncertain: false,
      message: msg,
      refreshFailed,
      refreshWarning,
      mutationWarning: refreshWarning,
      mutationError: msg,
      shouldMarkStale: refreshFailed,
      shouldIncrementSeq: true,
    };
  } finally {
    options.lockKeys.delete(options.lockKey);
  }
}
