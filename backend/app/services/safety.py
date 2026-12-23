"""Backend-enforced dietary and allergen safety evaluation (fail-closed)."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import get_args

from app.schemas.dataset import KnownAllergen

_ALLOWED_DIETS = frozenset({"veg", "jain", "eggetarian", "nonveg"})
_KNOWN_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})
CANONICAL_ALLERGENS: frozenset[str] = frozenset(get_args(KnownAllergen))
_SEPARATOR_PATTERN = re.compile(r"[\s_-]+")


@dataclass(frozen=True)
class SafetyEvaluation:
    """Result of checking one dish against a user's diet and allergen profile."""

    is_safe: bool
    diet_compatible: bool
    allergen_safe: bool
    matched_allergens: tuple[str, ...]
    reasons: tuple[str, ...]
    warnings: tuple[str, ...]


def normalize_allergen_name(name: str) -> str:
    """Normalize equivalent allergen spellings (e.g., 'Tree Nut', 'tree-nut') to snake_case."""
    return _SEPARATOR_PATTERN.sub("_", name.strip().lower()).strip("_")


def _partition_allergens(items: Iterable[str] | None) -> tuple[set[str], tuple[str, ...]]:
    """Split normalized allergens into canonical KnownAllergen values and unrecognized ones."""
    if items is None:
        return set(), ()
    canonical: set[str] = set()
    unknown: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            unknown.add(repr(item))
            continue
        norm = normalize_allergen_name(item)
        if not norm:
            continue
        if norm in CANONICAL_ALLERGENS:
            canonical.add(norm)
        else:
            unknown.add(norm)
    return canonical, tuple(sorted(unknown))


def evaluate_diet_compatibility(
    *,
    diet: str,
    veg_type: str,
    jain_friendly: bool,
) -> tuple[bool, str | None]:
    """Check whether a dish satisfies the user's dietary preference.

    Raises ValueError for an unrecognized user `diet`.
    Fails closed (returns False) for an unrecognized dish `veg_type`.
    """
    normalized_diet = diet.strip().lower()
    if normalized_diet not in _ALLOWED_DIETS:
        raise ValueError(f"Unsupported diet preference: {diet!r}")

    normalized_veg = veg_type.strip().lower()
    if normalized_veg not in _KNOWN_VEG_TYPES:
        return False, f"Dish has unrecognized veg_type {veg_type!r}; cannot verify dietary safety."

    if normalized_diet == "veg":
        if normalized_veg != "veg":
            return False, f"Dish is '{normalized_veg}', which violates vegetarian preference."
        return True, None

    if normalized_diet == "jain":
        if normalized_veg != "veg" or not jain_friendly:
            return False, "Dish is not marked Jain-friendly vegetarian."
        return True, None

    if normalized_diet == "eggetarian":
        if normalized_veg not in ("veg", "egg"):
            return False, f"Dish is '{normalized_veg}', which violates eggetarian preference."
        return True, None

    # nonveg permits veg, egg, and nonveg dishes.
    return True, None


def evaluate_allergen_safety(
    *,
    user_allergens: Iterable[str],
    dish_allergens: Iterable[str] | None,
    allergens_known: bool = True,
) -> tuple[bool, tuple[str, ...], str | None, str | None]:
    """Check dish allergens against a user's declared allergens (fail-closed).

    Returns (allergen_safe, matched_allergens, blocking_reason, warning).
    """
    declared, unknown_declared = _partition_allergens(user_allergens)

    if unknown_declared:
        joined = ", ".join(unknown_declared)
        return (
            False,
            (),
            f"Unrecognized declared allergen(s) cannot be safely verified: {joined}.",
            None,
        )

    if not allergens_known or dish_allergens is None:
        if declared:
            return (
                False,
                (),
                "Dish allergen information is missing or uncertain; cannot verify safety for your declared allergens.",
                None,
            )
        return (
            True,
            (),
            None,
            "Dish allergen information is missing or uncertain.",
        )

    present, unknown_present = _partition_allergens(dish_allergens)
    matched = tuple(sorted(declared & present))
    if matched:
        joined = ", ".join(matched)
        return (
            False,
            matched,
            f"Dish contains restricted allergen(s): {joined}.",
            None,
        )

    if unknown_present:
        joined = ", ".join(unknown_present)
        if declared:
            return (
                False,
                (),
                f"Dish lists unrecognized allergen(s) ({joined}); cannot verify safety for your declared allergens.",
                None,
            )
        return (
            True,
            (),
            None,
            f"Dish lists unrecognized allergen(s): {joined}.",
        )

    return True, (), None, None


def evaluate_dish_safety(
    *,
    diet: str,
    user_allergens: Iterable[str],
    veg_type: str,
    jain_friendly: bool,
    dish_allergens: Iterable[str] | None,
    allergens_known: bool = True,
) -> SafetyEvaluation:
    """Run both dietary and allergen safety checks on a single dish."""
    diet_ok, diet_reason = evaluate_diet_compatibility(
        diet=diet,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
    )
    allergen_ok, matched, allergen_reason, warning = evaluate_allergen_safety(
        user_allergens=user_allergens,
        dish_allergens=dish_allergens,
        allergens_known=allergens_known,
    )

    reasons = tuple(r for r in (diet_reason, allergen_reason) if r is not None)
    warnings = (warning,) if warning is not None else ()

    return SafetyEvaluation(
        is_safe=diet_ok and allergen_ok,
        diet_compatible=diet_ok,
        allergen_safe=allergen_ok,
        matched_allergens=matched,
        reasons=reasons,
        warnings=warnings,
    )
