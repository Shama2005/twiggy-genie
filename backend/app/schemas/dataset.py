"""Strict Pydantic v2 schemas validating the raw Twiggy Genie v1 dataset."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

OPEN_HOURS_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$")
RESTAURANT_ID_PATTERN = re.compile(r"^R\d{3,}$")
DISH_ID_PATTERN = re.compile(r"^D\d{4,}$")

VegType = Literal["veg", "egg", "nonveg"]
KnownAllergen = Literal[
    "dairy",
    "gluten",
    "soy",
    "peanut",
    "tree_nut",
    "egg",
    "shellfish",
]


class RawRestaurantRecord(BaseModel):
    """Schema matching restaurants.json records verbatim."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(..., min_length=2, max_length=16)
    name: str = Field(..., min_length=1, max_length=200)
    city: str = Field(..., min_length=1, max_length=64)
    cuisine: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1)
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)
    rating: float = Field(..., ge=0.0, le=5.0)
    open_hours: str = Field(..., min_length=11, max_length=32)
    is_open: bool
    price_band: int = Field(..., ge=1, le=4)

    @field_validator("id")
    @classmethod
    def validate_id_format(cls, value: str) -> str:
        if not RESTAURANT_ID_PATTERN.match(value):
            raise ValueError(f"Invalid restaurant id format: {value!r} (expected e.g. 'R001')")
        return value

    @field_validator("open_hours")
    @classmethod
    def validate_open_hours_format(cls, value: str) -> str:
        if not OPEN_HOURS_PATTERN.match(value):
            raise ValueError(f"Invalid open_hours format: {value!r} (expected HH:MM-HH:MM)")
        return value


class RawDishRecord(BaseModel):
    """Schema matching dishes.json records verbatim."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(..., min_length=2, max_length=16)
    restaurant_id: str = Field(..., min_length=2, max_length=16)
    name: str = Field(..., min_length=1, max_length=200)
    veg_type: VegType
    jain_friendly: bool
    # Actual v1 dataset has 430 mild dishes with spice_level=0 (README states 1-5).
    spice_level: int = Field(..., ge=0, le=5)
    allergens: list[KnownAllergen] | None = None
    price: int = Field(..., gt=0)
    prep_minutes: int = Field(..., gt=0)
    rating: float = Field(..., ge=0.0, le=5.0)

    @field_validator("id")
    @classmethod
    def validate_dish_id(cls, value: str) -> str:
        if not DISH_ID_PATTERN.match(value):
            raise ValueError(f"Invalid dish id format: {value!r} (expected e.g. 'D0001')")
        return value

    @field_validator("restaurant_id")
    @classmethod
    def validate_restaurant_id(cls, value: str) -> str:
        if not RESTAURANT_ID_PATTERN.match(value):
            raise ValueError(f"Invalid restaurant_id format: {value!r} (expected e.g. 'R001')")
        return value

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, list):
            return [str(item).strip().lower() for item in value]
        return value

    @model_validator(mode="after")
    def validate_dietary_consistency(self) -> "RawDishRecord":
        if self.jain_friendly and self.veg_type != "veg":
            raise ValueError(
                f"Dish {self.id} marked jain_friendly=True but veg_type={self.veg_type!r}"
            )
        if self.allergens is not None and self.veg_type == "egg" and "egg" not in self.allergens:
            raise ValueError(
                f"Dish {self.id} has veg_type='egg' but omits 'egg' from allergens"
            )
        return self
