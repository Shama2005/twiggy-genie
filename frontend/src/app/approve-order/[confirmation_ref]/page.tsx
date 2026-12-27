"use client";

/**
 * Interactive browser-only high-value order approval page.
 *
 * Security invariants:
 * - Intentionally NOT wrapped in <ProtectedRoute> so direct links work with the
 *   HttpOnly `twiggy_web_session` cookie alone (even without a tab-local access JWT).
 * - Captures `#challenge=` into a React ref before removing the fragment immediately
 *   via `window.history.replaceState` (Strict-Mode-safe across dev double-effects).
 * - Never persists the challenge to storage, query params, or logs.
 * - Uses `cookieOnlyRequest()` exclusively for confirmation/approval endpoints so no
 *   `Authorization` header is ever attached.
 * - Approval alone NEVER places the order.
 */

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useParams } from "next/navigation";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Loader2,
  Lock,
  ShieldAlert,
} from "lucide-react";

import { useAuth } from "@/context/AuthContext";
import { ApiError, apiRequest, cookieOnlyRequest } from "@/lib/api";
import { formatDateTime, formatEta, formatEtaBasis, formatINR } from "@/lib/format";
import {
  executeApproveOrderOnce,
  formatRemainingTime,
  isConfirmationExpired,
  parseApprovalChallengeHash,
  stripHashPreservingHistory,
} from "@/lib/orderApproval";
import type {
  OrderConfirmationViewResponse,
  OrderHighValueApprovalResponse,
  RestaurantSummaryResponse,
} from "@/lib/types";

export default function ApproveOrderPage() {
  const params = useParams<{ confirmation_ref: string }>();
  const confirmationRef =
    typeof params?.confirmation_ref === "string" ? params.confirmation_ref.trim() : "";

  const { login } = useAuth();

  const challengeRef = useRef<string | null>(null);
  const hashProcessedRef = useRef(false);
  const approvingRef = useRef(false);

  const [hasChallenge, setHasChallenge] = useState(false);
  const [summary, setSummary] = useState<OrderConfirmationViewResponse | null>(null);
  const [restaurantName, setRestaurantName] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [isSigningIn, setIsSigningIn] = useState(false);
  const [signInError, setSignInError] = useState<string | null>(null);

  const [isApproving, setIsApproving] = useState(false);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [approvalWarning, setApprovalWarning] = useState<string | null>(null);
  const [approvalBlocked, setApprovalBlocked] = useState(false);
  const [approvalResult, setApprovalResult] =
    useState<OrderHighValueApprovalResponse | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const loadConfirmationSummary = useCallback(async () => {
    if (!confirmationRef) {
      setIsLoading(false);
      setLoadError("Invalid approval link: confirmation reference is missing.");
      return;
    }

    setIsLoading(true);
    setLoadError(null);
    setNeedsSignIn(false);

    try {
      const data = await cookieOnlyRequest<OrderConfirmationViewResponse>(
        `/api/orders/confirmations/${encodeURIComponent(confirmationRef)}`,
      );
      setSummary(data);
      // Clear stale approval errors/warnings (e.g. from an earlier 401/403 before inline sign-in).
      setApprovalError(null);
      setApprovalWarning(null);
      setNowMs(Date.now());

      if (data.high_value_approved_at) {
        setApprovalBlocked(true);
      }

      // Optional public restaurant name lookup (no Authorization header sent).
      if (data.restaurant_id) {
        apiRequest<RestaurantSummaryResponse>(
          `/api/restaurants/${encodeURIComponent(data.restaurant_id)}`,
          { auth: false },
        )
          .then((rest) => setRestaurantName(rest.name))
          .catch(() => setRestaurantName(null));
      }
    } catch (err: unknown) {
      setSummary(null);
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setNeedsSignIn(true);
        setLoadError(
          err.status === 401
            ? "Please sign in to establish a browser session cookie before reviewing this high-value order."
            : "Your browser session cookie is invalid or expired. Please sign in again to continue.",
        );
      } else if (err instanceof ApiError && err.status === 404) {
        setLoadError("Order confirmation not found or belongs to another account.");
      } else if (err instanceof ApiError && err.status === 409) {
        setLoadError(err.message);
      } else if (err instanceof ApiError) {
        setLoadError(err.message);
      } else {
        setLoadError("Unable to load confirmation summary from the backend.");
      }
    } finally {
      setIsLoading(false);
    }
  }, [confirmationRef]);

  // Capture #challenge= strictly once into React memory and immediately strip it from history.
  useEffect(() => {
    if (!hashProcessedRef.current && typeof window !== "undefined") {
      hashProcessedRef.current = true;
      const parsed = parseApprovalChallengeHash(window.location.hash);
      challengeRef.current = parsed;
      setHasChallenge(Boolean(parsed));

      if (window.location.hash) {
        stripHashPreservingHistory(window);
      }
    }

    void loadConfirmationSummary();
  }, [loadConfirmationSummary]);

  // Tick expiry countdown while awaiting approval.
  useEffect(() => {
    if (!summary || approvalResult || summary.high_value_approved_at) {
      return;
    }
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [approvalResult, summary]);

  async function handleInlineSignIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (isSigningIn) {
      return;
    }
    const trimmedEmail = email.trim();
    const currentPassword = password;
    if (!trimmedEmail || !currentPassword) {
      setSignInError("Enter both your email and password.");
      return;
    }

    setIsSigningIn(true);
    setSignInError(null);
    try {
      // Uses AuthContext.login() (sets HttpOnly cookie via credentials: "include").
      // Never sends challengeRef.current to /api/auth/login.
      await login({ email: trimmedEmail, password: currentPassword });
      setPassword("");
      await loadConfirmationSummary();
    } catch (err: unknown) {
      setPassword("");
      setSignInError(
        err instanceof ApiError ? err.message : "Sign-in failed. Please check your credentials.",
      );
    } finally {
      setIsSigningIn(false);
    }
  }

  async function handleApprove() {
    if (approvingRef.current || approvalResult || approvalBlocked || !summary) {
      return;
    }

    setIsApproving(true);
    setApprovalError(null);
    setApprovalWarning(null);

    try {
      const outcome = await executeApproveOrderOnce({
        lockRef: approvingRef,
        challengeRef,
        confirmationRef,
        expiresAt: summary.expires_at,
        hasApprovalResult: Boolean(approvalResult),
        approvalBlocked,
        approveFn: (ref, challenge) =>
          cookieOnlyRequest<OrderHighValueApprovalResponse>(
            "/api/orders/confirm-high-value",
            {
              method: "POST",
              body: {
                confirmation_ref: ref,
                challenge,
              },
              headers: {
                "X-Approval-Action": "confirm",
              },
            },
          ),
        extractStatus: (err) => ({
          status: err instanceof ApiError ? err.status : null,
          message: err instanceof ApiError ? err.message : null,
        }),
      });

      if (outcome.outcome === "approved" && outcome.result) {
        setHasChallenge(false);
        setApprovalResult(outcome.result);
        setApprovalBlocked(true);
        return;
      }

      if (outcome.outcome === "needs_sign_in") {
        setNeedsSignIn(true);
        setApprovalError(outcome.errorMessage ?? "Please sign in below to continue.");
        return;
      }

      if (outcome.outcome === "uncertain") {
        setApprovalWarning(outcome.warningMessage ?? null);
        setApprovalBlocked(outcome.blockApproval);
        return;
      }

      if (outcome.outcome === "error") {
        setApprovalError(outcome.errorMessage ?? null);
        setApprovalBlocked(outcome.blockApproval);
      }
    } finally {
      setIsApproving(false);
    }
  }

  const expired = summary ? isConfirmationExpired(summary.expires_at, nowMs) : false;
  const remaining = summary ? formatRemainingTime(summary.expires_at, nowMs) : null;
  const alreadyApproved = Boolean(summary?.high_value_approved_at);

  return (
    <div className="mx-auto max-w-xl space-y-5 py-6 sm:py-10">
      <div className="rounded-2xl border border-stone-200 bg-white p-6 shadow-sm sm:p-8">
        <div className="flex items-start gap-3">
          <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-amber-100 text-amber-700">
            <ShieldAlert className="h-5 w-5" aria-hidden="true" />
          </span>
          <div>
            <p className="text-xs font-semibold uppercase tracking-wider text-amber-700">
              High-Value Order Security Gate
            </p>
            <h1 className="mt-0.5 text-xl font-bold tracking-tight text-stone-900">
              Interactive Browser Approval
            </h1>
            <p className="mt-1 text-xs text-stone-600">
              Orders above ₹2,000 require explicit confirmation using your browser session cookie.
              Approval never places an order automatically.
            </p>
          </div>
        </div>

        {!isLoading && !hasChallenge && !approvalResult && !alreadyApproved ? (
          <div
            role="alert"
            className="mt-5 flex items-start gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-3 text-xs text-amber-950"
          >
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
            <div>
              <p className="font-semibold">Approval challenge missing</p>
              <p className="mt-0.5">
                For security, the one-time challenge fragment is removed from the address bar on
                load and never stored. If you refreshed this page, reopen the original approval
                link from your checkout tab.
              </p>
            </div>
          </div>
        ) : null}

        {isLoading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-sm text-stone-500">
            <Loader2 className="h-5 w-5 animate-spin text-orange-600" aria-hidden="true" />
            Loading order summary...
          </div>
        ) : null}

        {loadError && !needsSignIn ? (
          <div
            role="alert"
            className="mt-5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {loadError}
          </div>
        ) : null}

        {needsSignIn ? (
          <div className="mt-5 rounded-xl border border-stone-200 bg-stone-50 p-4">
            <div className="flex items-center gap-2 text-sm font-semibold text-stone-900">
              <Lock className="h-4 w-4 text-orange-600" aria-hidden="true" />
              Sign in to verify your browser session
            </div>
            {loadError ? (
              <p className="mt-1 text-xs text-stone-600">{loadError}</p>
            ) : null}
            <form onSubmit={handleInlineSignIn} className="mt-4 space-y-3">
              <div>
                <label
                  htmlFor="approve-email"
                  className="block text-xs font-medium text-stone-700"
                >
                  Email
                </label>
                <input
                  id="approve-email"
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
                />
              </div>
              <div>
                <label
                  htmlFor="approve-password"
                  className="block text-xs font-medium text-stone-700"
                >
                  Password
                </label>
                <input
                  id="approve-password"
                  type="password"
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
                />
              </div>
              {signInError ? (
                <p
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
                >
                  {signInError}
                </p>
              ) : null}
              <button
                type="submit"
                disabled={isSigningIn}
                className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-stone-900 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-stone-800 disabled:cursor-not-allowed disabled:opacity-60"
              >
                {isSigningIn ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Signing in...
                  </>
                ) : (
                  "Sign In & Load Order Summary"
                )}
              </button>
              <p className="text-[11px] text-stone-500">
                Signing in here sets your HttpOnly browser session cookie. Your approval challenge
                stays strictly in this tab&apos;s memory and is never sent to the login endpoint.
              </p>
            </form>
          </div>
        ) : null}

        {approvalResult ? (
          <div
            role="status"
            className="mt-5 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-950"
          >
            <div className="flex items-start gap-2.5">
              <CheckCircle2
                className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600"
                aria-hidden="true"
              />
              <div>
                <p className="font-bold text-emerald-900">
                  Approval recorded — your order is NOT placed yet.
                </p>
                <p className="mt-1.5 text-xs text-emerald-900">
                  Approved at: {formatDateTime(approvalResult.high_value_approved_at)}
                </p>
                <p className="mt-0.5 text-xs text-emerald-900">
                  Expires at: {formatDateTime(approvalResult.expires_at)}
                </p>
                <p className="mt-2.5 text-xs font-medium text-emerald-900">
                  Return to your checkout tab and click <strong>Place Order</strong> before the
                  confirmation expires. You may close this tab now.
                </p>
              </div>
            </div>
          </div>
        ) : null}

        {summary && !approvalResult ? (
          <div className="mt-5 space-y-4">
            <div className="rounded-xl border border-stone-200 bg-stone-50/80 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm font-semibold text-stone-900">
                  {restaurantName ?? `Restaurant ${summary.restaurant_id}`}
                </p>
                <span className="text-base font-bold text-stone-900">
                  {formatINR(summary.total)}
                </span>
              </div>

              <ul className="mt-3 space-y-2 border-t border-stone-200 pt-3 text-xs">
                {summary.items.map((item) => (
                  <li key={item.dish_id} className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="font-medium text-stone-900">
                        {item.quantity}× {item.name}
                      </p>
                      <p className="text-[11px] text-stone-500">
                        {formatINR(item.unit_price)} each
                      </p>
                    </div>
                    <span className="shrink-0 font-semibold text-stone-900">
                      {formatINR(item.line_total)}
                    </span>
                  </li>
                ))}
              </ul>

              <div className="mt-3 space-y-1 border-t border-stone-200 pt-3 text-xs">
                <div className="flex justify-between text-stone-600">
                  <span>Subtotal</span>
                  <span>{formatINR(summary.subtotal)}</span>
                </div>
                <div className="flex justify-between font-bold text-stone-900">
                  <span>Total (₹0 delivery fee)</span>
                  <span>{formatINR(summary.total)}</span>
                </div>
              </div>

              <div className="mt-3 space-y-1 border-t border-stone-200 pt-3 text-xs text-stone-600">
                <p>
                  <span className="font-medium text-stone-800">Delivery:</span>{" "}
                  {summary.delivery_address}
                  {summary.delivery_city ? `, ${summary.delivery_city}` : ""}
                </p>
                <p>
                  <span className="font-medium text-stone-800">ETA:</span>{" "}
                  {formatEta(summary.eta_minutes, summary.eta_basis)} (
                  {formatEtaBasis(summary.eta_basis)})
                </p>
                <p className="flex items-center gap-1">
                  <Clock className="h-3.5 w-3.5 shrink-0 text-stone-500" aria-hidden="true" />
                  <span className="font-medium text-stone-800">Expires:</span>{" "}
                  <span>{formatDateTime(summary.expires_at)}</span>
                  {remaining ? (
                    <span
                      className={`ml-1 rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                        expired ? "bg-red-100 text-red-800" : "bg-white text-stone-700"
                      }`}
                    >
                      {expired ? "Expired" : `${remaining} left`}
                    </span>
                  ) : null}
                </p>
              </div>
            </div>

            {summary.warnings.length > 0 ? (
              <ul className="space-y-1 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
                {summary.warnings.map((warning, idx) => (
                  <li key={`${idx}-${warning.slice(0, 12)}`}>{warning}</li>
                ))}
              </ul>
            ) : null}

            {alreadyApproved ? (
              <div
                role="status"
                className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-xs text-emerald-950"
              >
                <p className="font-semibold">
                  Approval recorded — your order is NOT placed yet.
                </p>
                <p className="mt-1">
                  This confirmation was already approved at{" "}
                  {formatDateTime(summary.high_value_approved_at)}. Return to your checkout tab and
                  click <strong>Place Order</strong> before expiry.
                </p>
              </div>
            ) : null}

            {approvalWarning ? (
              <p
                role="alert"
                className="rounded-xl border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-950"
              >
                {approvalWarning}
              </p>
            ) : null}

            {approvalError ? (
              <p
                role="alert"
                className="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-800"
              >
                {approvalError}
              </p>
            ) : null}

            {!alreadyApproved && !needsSignIn ? (
              <button
                type="button"
                onClick={() => void handleApprove()}
                disabled={
                  !hasChallenge ||
                  expired ||
                  isApproving ||
                  approvalBlocked ||
                  !summary.requires_extra_confirmation
                }
                className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-amber-600 px-4 py-3 text-sm font-semibold text-white shadow-xs transition-colors hover:bg-amber-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isApproving ? (
                  <>
                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                    Recording Approval...
                  </>
                ) : (
                  <>
                    <ShieldAlert className="h-4 w-4" aria-hidden="true" />
                    Approve High-Value Order ({formatINR(summary.total)})
                  </>
                )}
              </button>
            ) : null}

            <p className="text-center text-[11px] text-stone-500">
              Note: Approval checks live cart, hours, and safety rules on the server. Returning to
              checkout and clicking Place Order re-validates everything once more.
            </p>
          </div>
        ) : null}
      </div>
    </div>
  );
}
