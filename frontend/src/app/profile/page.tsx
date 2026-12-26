"use client";

import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Info, Loader2, Save } from "lucide-react";

import { ProtectedRoute } from "@/components/ProtectedRoute";
import { useAuth } from "@/context/AuthContext";
import { ApiError } from "@/lib/api";
import { formatDateTime, formatINR } from "@/lib/format";
import {
  ALLERGEN_OPTIONS,
  DIET_OPTIONS,
  type DietPreference,
  type KnownAllergen,
  type ProfileUpdateRequest,
} from "@/lib/types";

function ProfileContent() {
  const { user, updateProfile, conversationIds, clearTrackedConversations } = useAuth();

  const [name, setName] = useState("");
  const [city, setCity] = useState("");
  const [address, setAddress] = useState("");
  const [diet, setDiet] = useState<DietPreference>("veg");
  const [allergens, setAllergens] = useState<KnownAllergen[]>([]);
  const [defaultBudget, setDefaultBudget] = useState("500");
  const [lat, setLat] = useState("");
  const [lng, setLng] = useState("");

  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  useEffect(() => {
    if (!user) {
      return;
    }
    setName(user.profile.name);
    setCity(user.profile.city);
    setAddress(user.profile.address);
    setDiet(user.profile.diet);
    setAllergens(user.profile.allergens);
    setDefaultBudget(String(user.profile.default_budget));
    setLat(user.profile.lat !== null ? String(user.profile.lat) : "");
    setLng(user.profile.lng !== null ? String(user.profile.lng) : "");
  }, [user]);

  if (!user) {
    return null;
  }

  function toggleAllergen(allergen: KnownAllergen) {
    setSuccess(null);
    setAllergens((prev) =>
      prev.includes(allergen) ? prev.filter((item) => item !== allergen) : [...prev, allergen],
    );
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    setSuccess(null);

    const trimmedName = name.trim();
    if (!trimmedName) {
      setError("Name cannot be empty.");
      return;
    }

    const parsedBudget = Number(defaultBudget);
    if (!Number.isFinite(parsedBudget) || parsedBudget <= 0 || parsedBudget > 1_000_000) {
      setError("Default budget must be a number between ₹1 and ₹10,00,000.");
      return;
    }

    const trimmedLat = lat.trim();
    const trimmedLng = lng.trim();
    let payloadLat: number | null = null;
    let payloadLng: number | null = null;

    if ((trimmedLat && !trimmedLng) || (!trimmedLat && trimmedLng)) {
      setError("Provide both latitude and longitude together, or leave both empty.");
      return;
    }

    if (trimmedLat && trimmedLng) {
      const parsedLat = Number(trimmedLat);
      const parsedLng = Number(trimmedLng);
      if (!Number.isFinite(parsedLat) || parsedLat < -90 || parsedLat > 90) {
        setError("Latitude must be a finite number between -90 and 90.");
        return;
      }
      if (!Number.isFinite(parsedLng) || parsedLng < -180 || parsedLng > 180) {
        setError("Longitude must be a finite number between -180 and 180.");
        return;
      }
      payloadLat = parsedLat;
      payloadLng = parsedLng;
    }

    // Build a strict partial payload matching ProfileUpdateRequest (no extra fields).
    const payload: ProfileUpdateRequest = {
      name: trimmedName,
      city: city.trim(),
      address: address.trim(),
      diet,
      allergens,
      default_budget: parsedBudget,
      lat: payloadLat,
      lng: payloadLng,
    };

    setIsSaving(true);
    try {
      const updated = await updateProfile(payload);
      setSuccess(
        `Profile saved. Default budget is ${formatINR(updated.profile.default_budget)}.`,
      );
    } catch (err: unknown) {
      if (err instanceof ApiError) {
        setError(err.message);
      } else {
        setError("Failed to update your profile. Please try again.");
      }
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-stone-900">Your Profile</h1>
          <p className="mt-1 text-sm text-stone-600">
            Manage delivery details, dietary safety rules, and optional GPS coordinates.
          </p>
        </div>
        <p className="text-xs text-stone-500">
          Last updated: {formatDateTime(user.profile.updated_at)}
        </p>
      </div>

      <section className="rounded-2xl border border-stone-200 bg-white p-6 shadow-sm sm:p-8">
        {error ? (
          <div
            role="alert"
            className="mb-5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            {error}
          </div>
        ) : null}

        {success ? (
          <div
            role="status"
            className="mb-5 flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-900"
          >
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" aria-hidden="true" />
            <span>{success}</span>
          </div>
        ) : null}

        <form onSubmit={handleSubmit} className="space-y-6" noValidate>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="profile-name" className="block text-sm font-medium text-stone-800">
                Full name
              </label>
              <input
                id="profile-name"
                type="text"
                maxLength={120}
                required
                value={name}
                onChange={(e) => {
                  setSuccess(null);
                  setName(e.target.value);
                }}
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>

            <div>
              <label htmlFor="profile-budget" className="block text-sm font-medium text-stone-800">
                Default budget (INR)
              </label>
              <input
                id="profile-budget"
                type="number"
                min={1}
                max={1000000}
                step="any"
                required
                value={defaultBudget}
                onChange={(e) => {
                  setSuccess(null);
                  setDefaultBudget(e.target.value);
                }}
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="profile-city" className="block text-sm font-medium text-stone-800">
                City
              </label>
              <input
                id="profile-city"
                type="text"
                maxLength={64}
                value={city}
                onChange={(e) => {
                  setSuccess(null);
                  setCity(e.target.value);
                }}
                placeholder="Bengaluru"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>

            <div>
              <label htmlFor="profile-address" className="block text-sm font-medium text-stone-800">
                Delivery address
              </label>
              <input
                id="profile-address"
                type="text"
                maxLength={500}
                value={address}
                onChange={(e) => {
                  setSuccess(null);
                  setAddress(e.target.value);
                }}
                placeholder="Street, area, landmark"
                className="mt-1.5 w-full rounded-xl border border-stone-300 bg-white px-3.5 py-2.5 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
              />
            </div>
          </div>

          <div className="rounded-xl border border-stone-200 bg-stone-50/70 p-4">
            <p className="text-sm font-medium text-stone-800">
              Delivery coordinates <span className="font-normal text-stone-500">(optional)</span>
            </p>
            <p className="mt-0.5 text-xs text-stone-600">
              Leave both blank to let Twiggy estimate ETA from your city center.
            </p>
            <div className="mt-3 grid gap-4 sm:grid-cols-2">
              <div>
                <label htmlFor="profile-lat" className="block text-xs font-medium text-stone-700">
                  Latitude (-90 to 90)
                </label>
                <input
                  id="profile-lat"
                  type="number"
                  min={-90}
                  max={90}
                  step="any"
                  value={lat}
                  onChange={(e) => {
                    setSuccess(null);
                    setLat(e.target.value);
                  }}
                  placeholder="12.9716"
                  className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
                />
              </div>

              <div>
                <label htmlFor="profile-lng" className="block text-xs font-medium text-stone-700">
                  Longitude (-180 to 180)
                </label>
                <input
                  id="profile-lng"
                  type="number"
                  min={-180}
                  max={180}
                  step="any"
                  value={lng}
                  onChange={(e) => {
                    setSuccess(null);
                    setLng(e.target.value);
                  }}
                  placeholder="77.5946"
                  className="mt-1 w-full rounded-lg border border-stone-300 bg-white px-3 py-2 text-sm text-stone-900 outline-none transition-colors focus:border-orange-500 focus:ring-2 focus:ring-orange-100"
                />
              </div>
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
                      name="profile-diet"
                      value={option.value}
                      checked={selected}
                      onChange={() => {
                        setSuccess(null);
                        setDiet(option.value);
                      }}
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
            <legend className="text-sm font-medium text-stone-800">Allergens to avoid</legend>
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

          <div className="flex justify-end border-t border-stone-100 pt-5">
            <button
              type="submit"
              disabled={isSaving}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-orange-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition-colors hover:bg-orange-700 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isSaving ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Save className="h-4 w-4" aria-hidden="true" />
              )}
              <span>{isSaving ? "Saving changes..." : "Save Profile"}</span>
            </button>
          </div>
        </form>
      </section>

      <section className="grid gap-4 sm:grid-cols-2">
        <div className="rounded-2xl border border-stone-200 bg-white p-5">
          <h2 className="text-sm font-semibold text-stone-900">Account Details</h2>
          <dl className="mt-3 space-y-2 text-xs text-stone-600">
            <div className="flex justify-between gap-2">
              <dt className="font-medium text-stone-500">Email</dt>
              <dd className="truncate font-medium text-stone-800">{user.email}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="font-medium text-stone-500">Account type</dt>
              <dd className="font-medium text-stone-800">
                {user.is_eval_user ? "Evaluation user" : "Standard user"}
              </dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="font-medium text-stone-500">Member since</dt>
              <dd className="font-medium text-stone-800">{formatDateTime(user.created_at)}</dd>
            </div>
            <div className="flex justify-between gap-2">
              <dt className="font-medium text-stone-500">User ID</dt>
              <dd className="truncate font-mono text-[11px] text-stone-700">{user.id}</dd>
            </div>
          </dl>
        </div>

        <div className="rounded-2xl border border-stone-200 bg-white p-5">
          <div className="flex items-start justify-between gap-2">
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-stone-900">
              <Info className="h-4 w-4 text-sky-600" aria-hidden="true" />
              Session Conversation IDs
            </h2>
            {conversationIds.length > 0 ? (
              <button
                type="button"
                onClick={clearTrackedConversations}
                className="text-xs font-medium text-orange-700 hover:underline"
              >
                Clear
              </button>
            ) : null}
          </div>
          <p className="mt-2 text-xs leading-relaxed text-stone-600">
            The backend exposes conversation metadata only (<code className="font-mono">GET</code>{" "}
            and <code className="font-mono">DELETE</code> by ID) with no history or list endpoint.
            This browser tab stores only non-secret conversation IDs ({conversationIds.length}{" "}
            tracked) — never confirmation tokens or approval challenges.
          </p>
        </div>
      </section>
    </div>
  );
}

export default function ProfilePage() {
  return (
    <ProtectedRoute>
      <ProfileContent />
    </ProtectedRoute>
  );
}
