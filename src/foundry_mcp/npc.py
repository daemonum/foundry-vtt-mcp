"""Validated inputs and payload translation for D&D 5e NPC creation."""

from enum import StrEnum
from html import escape
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class NpcSize(StrEnum):
    """D&D 5e creature sizes understood by the installed game system."""

    TINY = "tiny"
    SMALL = "sm"
    MEDIUM = "med"
    LARGE = "lg"
    HUGE = "huge"
    GARGANTUAN = "grg"


class CreatureType(StrEnum):
    """Standard D&D 5e creature types."""

    ABERRATION = "aberration"
    BEAST = "beast"
    CELESTIAL = "celestial"
    CONSTRUCT = "construct"
    DRAGON = "dragon"
    ELEMENTAL = "elemental"
    FEY = "fey"
    FIEND = "fiend"
    GIANT = "giant"
    HUMANOID = "humanoid"
    MONSTROSITY = "monstrosity"
    OOZE = "ooze"
    PLANT = "plant"
    UNDEAD = "undead"


class TokenDisposition(StrEnum):
    """Friendly names for Foundry token disposition numbers."""

    HOSTILE = "hostile"
    NEUTRAL = "neutral"
    FRIENDLY = "friendly"


class AbilityScores(BaseModel):
    """The six D&D ability scores with conservative system limits."""

    model_config = ConfigDict(extra="forbid")

    strength: int = Field(default=10, ge=1, le=30)
    dexterity: int = Field(default=10, ge=1, le=30)
    constitution: int = Field(default=10, ge=1, le=30)
    intelligence: int = Field(default=10, ge=1, le=30)
    wisdom: int = Field(default=10, ge=1, le=30)
    charisma: int = Field(default=10, ge=1, le=30)


class CreateNpcInput(BaseModel):
    """Narrow caller-controlled fields for creating one basic NPC Actor."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    armor_class: int = Field(ge=0, le=50)
    hit_points: int = Field(ge=1, le=10_000)
    speed: int = Field(default=30, ge=0, le=500)
    abilities: AbilityScores = Field(default_factory=AbilityScores)
    challenge_rating: float = Field(default=0, ge=0, le=30)
    creature_type: CreatureType = CreatureType.HUMANOID
    size: NpcSize = NpcSize.MEDIUM
    alignment: str = Field(default="Unaligned", min_length=1, max_length=80)
    biography: str = Field(default="", max_length=5_000)
    languages: list[str] = Field(default_factory=list, max_length=20)
    disposition: TokenDisposition = TokenDisposition.HOSTILE

    @field_validator("challenge_rating")
    @classmethod
    def validate_challenge_rating(cls, value: float) -> float:
        """Accept only challenge ratings used by ordinary D&D 5e creatures."""
        valid_fractional_ratings = {0.0, 0.125, 0.25, 0.5}
        if value in valid_fractional_ratings or (value >= 1 and value.is_integer()):
            return value
        raise ValueError("challenge rating must be 0, 1/8, 1/4, 1/2, or 1 through 30")

    @field_validator("languages")
    @classmethod
    def validate_languages(cls, values: list[str]) -> list[str]:
        """Normalize safe language identifiers and reject duplicates."""
        normalized: list[str] = []
        for value in values:
            language = value.strip().lower()
            if not language or len(language) > 40:
                raise ValueError("each language must contain 1 to 40 characters")
            if not language.replace("-", "").isalnum():
                raise ValueError(
                    "languages may contain only letters, numbers, and hyphens"
                )
            if language in normalized:
                raise ValueError("languages must not contain duplicates")
            normalized.append(language)
        return normalized


ABILITY_KEYS = {
    "strength": "str",
    "dexterity": "dex",
    "constitution": "con",
    "intelligence": "int",
    "wisdom": "wis",
    "charisma": "cha",
}

DISPOSITION_VALUES = {
    TokenDisposition.HOSTILE: -1,
    TokenDisposition.NEUTRAL: 0,
    TokenDisposition.FRIENDLY: 1,
}


def build_npc_actor_data(npc: CreateNpcInput) -> dict[str, Any]:
    """Translate validated friendly input into a basic D&D 5e Actor payload."""
    abilities = {
        foundry_key: {"value": getattr(npc.abilities, friendly_key)}
        for friendly_key, foundry_key in ABILITY_KEYS.items()
    }

    biography = f"<p>{escape(npc.biography)}</p>" if npc.biography else ""

    return {
        "name": npc.name,
        "type": "npc",
        "system": {
            "abilities": abilities,
            "attributes": {
                "ac": {"flat": npc.armor_class, "calc": "flat"},
                "hp": {"value": npc.hit_points, "max": npc.hit_points},
                "movement": {
                    "walk": str(npc.speed),
                    "units": "ft",
                    "hover": False,
                },
            },
            "details": {
                "alignment": npc.alignment,
                "type": {"value": npc.creature_type.value},
                "cr": npc.challenge_rating,
                "biography": {"value": biography, "public": ""},
            },
            "traits": {
                "size": npc.size.value,
                "languages": {"value": npc.languages, "custom": ""},
            },
        },
        "prototypeToken": {
            "name": npc.name,
            "actorLink": False,
            "width": 1,
            "height": 1,
            "disposition": DISPOSITION_VALUES[npc.disposition],
            "bar1": {"attribute": "attributes.hp"},
            "sight": {"enabled": False, "range": 0},
        },
        "items": [],
    }
