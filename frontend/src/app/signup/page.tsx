"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Loader2, UserPlus } from "lucide-react";

import { useAuth } from "@/context/AuthContext";
import { ApiError } from "@/lib/api";
import {
  ALLERGEN_OPTIONS,
  DIET_OPTIONS,
  type DietPreference,
  type KnownAllergen,
} from "@/lib/types";

export default function SignupPage() {
  const { signup, isAuthenticated, isInitializing, clearAuthError } = useAuth();
  const router = useRouter();

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("");
  const [address, setAddress] = useState("");
  const [diet, setDiet] = useState<DietPreference>("veg");
  const [allergens, setAllergens] = useState<KnownAllergen[]>([]);
  const [defaultBudget, setDefaultBudget] = useState("500");

  const [error, setError] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    if (!isInitializing && isAuthenticated) {
      router.replace("/profile");
    }
  }, [isAuthenticated, isInitializing, router]);

  function toggleAllergen(allergen: KnownAllergen) {
    setAllergens((prev) =>
      prev.includes(allergen) ? prev.filter((item) => item !== allergen) : [...prev, allergen],
    );
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    clearAuthError();

    const trimmedName = name.trim();
    const trimmedEmail = email.trim();
    const parsedBudget = Number(defaultBudget);

    if (!trimmedName) {
      setError("Please enter your name.");
      return;
    }
    if (!trimmedEmail) {
      setError("Please enter your email address.");
      return;
    }
    if (password.length < 8) {
      setError("Password must be at least 8 characters long.");
      return;
    }
    if (!Number.isFinite(parsedBudget) || parsedBudget <= 0 || parsedBudget > 1_000_000) {
      setError("Default budget must be a number between ₹1 and ₹10,00,000.");
      return;
    }

    setIsSubmitting(true);
    try {
      await signup({
        name: trimmedName,
        email: trimmedEmail,
        password,
        city: city.trim(),
        address: address.trim(),
        diet,
        allergens,
        default_budget: parsedBudget,
      });
      router.replace("/profile");
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Unable to create your account right now. Please try again.");
      }
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div className="mx-auto max-w-2xl py-4">
      <div className="rounded-2xl border border-stone-200 bg-white p-6 shadow-sm sm:p-8">
        <div className="mb-6">
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">
            Create your Twiggy Genie account
          </h1>
          <p className="mt-1 text-sm text-stone-600">
            Set your dietary preference and allergen exclusions once — Twiggy enforces them on every
            search, cart update, and order.
          </p>
        </div>

        {error ? (
          <div
            role="alert"
            className="mb-5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {error}
          </div>
        ) : null}

        <form onSubmit={handleSubmit} className="space-y-6" noValidate>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="signup-name" className="block text-sm font-medium text-stone-800">
                Full name
              </label>
              <input
                id="signup-name"
                type="text"
                autoComplete="name"
                required
                maxLength={120}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Aarav Sharma"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>

            <div>
              <label htmlFor="signup-email" className="block text-sm font-medium text-stone-800">
                Email address
              </label>
              <input
                id="signup-email"
                type="email"
                autoComplete="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="you@example.com"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="signup-password" className="block text-sm font-medium text-stone-800">
                Password
              </label>
              <input
                id="signup-password"
                type="password"
                autoComplete="new-password"
                required
                minLength={8}
                maxLength={128}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 8 characters"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>

            <div>
              <label htmlFor="signup-budget" className="block text-sm font-medium text-stone-800">
                Default budget (INR)
              </label>
              <input
                id="signup-budget"
                type="number"
                min={1}
                max={1000000}
                step="1"
                required
                value={defaultBudget}
                onChange={(e) => setDefaultBudget(e.target.value)}
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="signup-city" className="block text-sm font-medium text-stone-800">
                City <span className="font-normal text-stone-400">(optional)</span>
              </label>
              <input
                id="signup-city"
                type="text"
                maxLength={64}
                value={city}
                onChange={(e) => setCity(e.target.value)}
                placeholder="Bengaluru"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>

            <div>
              <label htmlFor="signup-address" className="block text-sm font-medium text-stone-800">
                Delivery address <span className="font-normal text-stone-400">(optional)</span>
              </label>
              <input
                id="signup-address"
                type="text"
                maxLength={500}
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="12th Main, Indiranagar"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>
          </div>

          <fieldset>
            <legend className="text-sm font-medium text-stone-800">Dietary preference</legend>
            <div className="mt-2 grid gap-2.5 sm:grid-cols-2">
              {DIET_OPTIONS.map((option) => {
                const selected = diet === option.value;
                return (
                  <label
                    key={option.value}
                    className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors ${
                      selected
                        ? "border-emerald-500 bg-emerald-50/70"
                        : "border-stone-200 bg-white hover:bg-stone-50"
                    }`}
                  >
                    <input
                      type="radio"
                      name="diet"
                      value={option.value}
                      checked={selected}
                      onChange={() => setDiet(option.value)}
                      className="mt-1 accent-emerald-600"
                    />
                    <span>
                      <span className="block text-sm font-semibold text-stone-900">
                        {option.label}
                      </span>
                      <span className="block text-xs text-stone-600">{option.description}</span>
                    </span>
                  </label>
                );
              })}
            </div>
          </fieldset>

          <fieldset>
            <legend className="text-sm font-medium text-stone-800">
              Allergens to avoid <span className="font-normal text-stone-400">(optional)</span>
            </legend>
            <div className="mt-2 flex flex-wrap gap-2">
              {ALLERGEN_OPTIONS.map((option) => {
                const checked = allergens.includes(option.value);
                return (
                  <label
                    key={option.value}
                    className={`inline-flex cursor-pointer items-center gap-2 rounded-full border px-3.5 py-1.5 text-sm font-medium transition-colors ${
                      checked
                        ? "border-orange-500 bg-orange-50 text-orange-800"
                        : "border-stone-200 bg-white text-stone-700 hover:bg-stone-50"
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleAllergen(option.value)}
                      className="accent-orange-600"
                    />
                    {option.label}
                  </label>
                );
              })}
            </div>
          </fieldset>

          <button
            type="submit"
            disabled={isSubmitting}
            className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-orange-600 px-4 py-3 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {isSubmitting ? (
              <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              <UserPlus className="h-4 w-4" aria-hidden="true" />
            )}
            <span>{isSubmitting ? "Creating account..." : "Create Account"}</span>
          </button>
        </form>

        <p className="mt-6 text-center text-sm text-stone-600">
          Already have an account?{" "}
          <Link href="/login" className="font-semibold text-orange-700 hover:underline">
            Sign in
          </Link>
        </p>
      </div>
    </div>
  );
}
