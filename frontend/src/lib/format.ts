/**
 * Formatting helpers for INR currency, delivery ETA provenance, timestamps, and labels.
 */

import {
  ALLERGEN_OPTIONS,
  DIET_OPTIONS,
  type DietPreference,
  type ETABasis,
  type KnownAllergen,
} from "@/lib/types";

export function formatINR(amount: number): string {
  if (!Number.isFinite(amount)) {
    return "₹0";
  }
  const hasDecimals = Math.abs(amount % 1) > Number.EPSILON;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: hasDecimals ? 2 : 0,
    maximumFractionDigits: hasDecimals ? 2 : 0,
  }).format(amount);
}

export function formatEtaBasis(basis: ETABasis | string | null | undefined): string {
  switch (basis) {
    case "user_coordinates":
      return "Based on your saved coordinates";
    case "city_centroid_fallback":
      return "Estimated from city center";
    case "prep_only_missing_location":
      return "Prep time only (add city or coordinates)";
    default:
      return "Location not set";
  }
}

export function formatEta(
  etaMinutes: number | null | undefined,
  etaBasis?: ETABasis | string | null,
): string {
  if (etaMinutes === null || etaMinutes === undefined || !Number.isFinite(etaMinutes)) {
    return "ETA unavailable";
  }
  const rounded = Math.max(0, Math.round(etaMinutes));
  const suffix = etaBasis === "city_centroid_fallback" ? " (est.)" : "";
  return `${rounded} min${suffix}`;
}

export function formatDateTime(isoString: string | null | undefined): string {
  if (!isoString) {
    return "—";
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Kolkata",
  }).format(date);
}

export function formatDietLabel(diet: DietPreference): string {
  return DIET_OPTIONS.find((opt) => opt.value === diet)?.label ?? diet;
}

export function formatAllergenLabel(allergen: KnownAllergen): string {
  return ALLERGEN_OPTIONS.find((opt) => opt.value === allergen)?.label ?? allergen;
}
