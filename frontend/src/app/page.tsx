"use client";

import Link from "next/link";
import {
  ArrowRight,
  ClipboardList,
  Lock,
  MessageSquare,
  ShieldCheck,
  Sparkles,
  UserCheck,
  Wallet,
} from "lucide-react";

import { useAuth } from "@/context/AuthContext";
import { formatAllergenLabel, formatDietLabel, formatINR } from "@/lib/format";

export default function HomePage() {
  const { user, isAuthenticated, isInitializing, authError } = useAuth();

  if (isInitializing) {
    return (
      <div className="flex min-h-[55vh] items-center justify-center">
        <p className="text-sm font-medium text-stone-500">Loading Twiggy Genie...</p>
      </div>
    );
  }

  if (isAuthenticated && user) {
    return (
      <div className="space-y-6">
        <section className="rounded-2xl border border-stone-200 bg-white p-6 shadow-sm sm:p-8">
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <p className="text-xs font-semibold uppercase tracking-wider text-orange-600">
                Signed in
              </p>
              <h1 className="mt-1 text-2xl font-bold tracking-tight text-stone-900 sm:text-3xl">
                Welcome back, {user.profile.name}
              </h1>
              <p className="mt-1.5 text-sm text-stone-600">
                Your dietary preferences, allergens, and delivery defaults are saved and ready for
                Genie.
              </p>
            </div>
            <div className="flex flex-wrap gap-2.5">
              <Link
                href="/chat"
                className="inline-flex items-center justify-center gap-2 rounded-xl bg-orange-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700"
              >
                <MessageSquare className="h-4 w-4" aria-hidden="true" />
                Open Genie Chat
              </Link>
              <Link
                href="/orders"
                className="inline-flex items-center justify-center gap-2 rounded-xl border border-stone-300 bg-white px-4 py-2.5 text-sm font-semibold text-stone-800 transition-colors hover:bg-stone-50"
              >
                <ClipboardList className="h-4 w-4" aria-hidden="true" />
                My Orders
              </Link>
              <Link
                href="/profile"
                className="inline-flex items-center justify-center gap-2 rounded-xl border border-stone-300 bg-white px-4 py-2.5 text-sm font-semibold text-stone-800 transition-colors hover:bg-stone-50"
              >
                Manage Profile
                <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
            </div>
          </div>

          <dl className="mt-6 grid gap-4 border-t border-stone-100 pt-6 sm:grid-cols-3">
            <div className="rounded-xl bg-stone-50 p-4">
              <dt className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                <ShieldCheck className="h-4 w-4 text-emerald-600" aria-hidden="true" />
                Diet &amp; Allergens
              </dt>
              <dd className="mt-2 text-base font-semibold text-stone-900">
                {formatDietLabel(user.profile.diet)}
              </dd>
              <dd className="mt-1 text-xs text-stone-600">
                {user.profile.allergens.length > 0
                  ? `Avoiding: ${user.profile.allergens.map(formatAllergenLabel).join(", ")}`
                  : "No allergens declared"}
              </dd>
            </div>

            <div className="rounded-xl bg-stone-50 p-4">
              <dt className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                <Wallet className="h-4 w-4 text-orange-600" aria-hidden="true" />
                Default Budget
              </dt>
              <dd className="mt-2 text-base font-semibold text-stone-900">
                {formatINR(user.profile.default_budget)}
              </dd>
              <dd className="mt-1 text-xs text-stone-600">
                Orders above ₹2,000 require separate human approval.
              </dd>
            </div>

            <div className="rounded-xl bg-stone-50 p-4">
              <dt className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-stone-500">
                <UserCheck className="h-4 w-4 text-sky-600" aria-hidden="true" />
                Delivery City
              </dt>
              <dd className="mt-2 text-base font-semibold text-stone-900">
                {user.profile.city || "Not set yet"}
              </dd>
              <dd className="mt-1 truncate text-xs text-stone-600">
                {user.profile.address || "Add a delivery address in your profile"}
              </dd>
            </div>
          </dl>
        </section>

        <section className="rounded-2xl border border-dashed border-stone-300 bg-white/70 p-6">
          <div className="flex items-start gap-3">
            <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-orange-100 text-orange-700">
              <Sparkles className="h-4 w-4" aria-hidden="true" />
            </span>
            <div>
              <h2 className="text-sm font-semibold text-stone-900">
                Genie Chat, Checkout &amp; Order Tracking Ready
              </h2>
              <p className="mt-1 text-sm text-stone-600">
                Open Genie Chat to discover safe restaurants, update your Live Cart, confirm
                orders with high-value browser approval when required, or visit{" "}
                <Link href="/orders" className="font-semibold text-orange-700 underline hover:no-underline">
                  My Orders
                </Link>{" "}
                to track progress and cancel eligible orders.
              </p>
            </div>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-3xl space-y-8 py-6 sm:py-10">
      {authError ? (
        <div
          role="alert"
          className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900"
        >
          {authError}
        </div>
      ) : null}

      <section className="rounded-3xl border border-stone-200 bg-white p-8 shadow-sm sm:p-12">
        <span className="inline-flex items-center gap-1.5 rounded-full bg-orange-50 px-3 py-1 text-xs font-semibold text-orange-700">
          <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
          Powered by Model Context Protocol (MCP)
        </span>
        <h1 className="mt-5 text-3xl font-bold tracking-tight text-stone-900 sm:text-4xl">
          Safe, personalized food ordering through any AI assistant.
        </h1>
        <p className="mt-4 max-w-2xl text-base leading-relaxed text-stone-600">
          Twiggy Genie enforces your dietary rules, allergen exclusions, delivery hours, and
          high-value human approval directly on the server — so your preferences stay protected
          whether you order from Genie or an external MCP client.
        </p>

        <div className="mt-8 flex flex-col gap-3 sm:flex-row">
          <Link
            href="/signup"
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-orange-600 px-5 py-3 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700"
          >
            Create Account
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
          <Link
            href="/login"
            className="inline-flex items-center justify-center rounded-xl border border-stone-300 bg-white px-5 py-3 text-sm font-semibold text-stone-800 transition-colors hover:bg-stone-50"
          >
            Sign In
          </Link>
        </div>
      </section>

      <section className="grid gap-4 sm:grid-cols-3">
        <div className="rounded-2xl border border-stone-200 bg-white p-5">
          <ShieldCheck className="h-5 w-5 text-emerald-600" aria-hidden="true" />
          <h2 className="mt-3 text-sm font-semibold text-stone-900">Diet &amp; Allergen Safety</h2>
          <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
            Supports Veg, Jain, Eggetarian, and Non-Veg with fail-closed checks for 7 allergens.
          </p>
        </div>
        <div className="rounded-2xl border border-stone-200 bg-white p-5">
          <Lock className="h-5 w-5 text-orange-600" aria-hidden="true" />
          <h2 className="mt-3 text-sm font-semibold text-stone-900">Dual-Credential Security</h2>
          <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
            Bearer JWTs for API calls and a separate HttpOnly browser cookie for human approvals.
          </p>
        </div>
        <div className="rounded-2xl border border-stone-200 bg-white p-5">
          <Wallet className="h-5 w-5 text-sky-600" aria-hidden="true" />
          <h2 className="mt-3 text-sm font-semibold text-stone-900">Budget Guardrails</h2>
          <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
            Track your default budget in INR and require explicit browser confirmation above ₹2,000.
          </p>
        </div>
      </section>
    </div>
  );
}
