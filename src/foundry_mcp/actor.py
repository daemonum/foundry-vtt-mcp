"""Friendly, validated models for complete D&D 5e NPC Actor authoring."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from foundry_mcp.npc import AbilityScores, CreatureType, NpcSize, TokenDisposition


class StrictModel(BaseModel):
    """Base model that rejects undocumented caller-controlled fields."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Ability(StrEnum):
    """D&D ability identifiers used by the installed game system."""

    STRENGTH = "str"
    DEXTERITY = "dex"
    CONSTITUTION = "con"
    INTELLIGENCE = "int"
    WISDOM = "wis"
    CHARISMA = "cha"


class ProficiencyLevel(StrEnum):
    """Friendly proficiency levels translated by a later Foundry adapter."""

    NONE = "none"
    HALF = "half"
    PROFICIENT = "proficient"
    EXPERTISE = "expertise"


class Skill(StrEnum):
    """All D&D5e skills supported by the installed system."""

    ACROBATICS = "acr"
    ANIMAL_HANDLING = "ani"
    ARCANA = "arc"
    ATHLETICS = "ath"
    DECEPTION = "dec"
    HISTORY = "his"
    INSIGHT = "ins"
    INTIMIDATION = "itm"
    INVESTIGATION = "inv"
    MEDICINE = "med"
    NATURE = "nat"
    PERCEPTION = "prc"
    PERFORMANCE = "prf"
    PERSUASION = "per"
    RELIGION = "rel"
    SLEIGHT_OF_HAND = "slt"
    STEALTH = "ste"
    SURVIVAL = "sur"


class ArmorClassMode(StrEnum):
    """Allowlisted ways D&D5e may calculate an NPC's Armor Class."""

    NATURAL = "natural"
    FLAT = "flat"
    EQUIPPED = "equipped"
    CUSTOM = "custom"


class MovementUnits(StrEnum):
    """Distance units accepted by Actor movement and senses."""

    FEET = "ft"
    METERS = "m"
    MILES = "mi"
    KILOMETERS = "km"


class DamageTrait(StrEnum):
    """Standard D&D damage types used for defenses."""

    ACID = "acid"
    BLUDGEONING = "bludgeoning"
    COLD = "cold"
    FIRE = "fire"
    FORCE = "force"
    LIGHTNING = "lightning"
    NECROTIC = "necrotic"
    PIERCING = "piercing"
    POISON = "poison"
    PSYCHIC = "psychic"
    RADIANT = "radiant"
    SLASHING = "slashing"
    THUNDER = "thunder"


class ConditionTrait(StrEnum):
    """Standard D&D conditions that may be immunities."""

    BLINDED = "blinded"
    CHARMED = "charmed"
    DEAFENED = "deafened"
    EXHAUSTION = "exhaustion"
    FRIGHTENED = "frightened"
    GRAPPLED = "grappled"
    INCAPACITATED = "incapacitated"
    INVISIBLE = "invisible"
    PARALYZED = "paralyzed"
    PETRIFIED = "petrified"
    POISONED = "poisoned"
    PRONE = "prone"
    RESTRAINED = "restrained"
    STUNNED = "stunned"
    UNCONSCIOUS = "unconscious"


class ArmorClass(StrictModel):
    """Armor Class value and its intended calculation mode."""

    value: int = Field(ge=0, le=50)
    mode: ArmorClassMode = ArmorClassMode.NATURAL
    formula: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_formula(self) -> "ArmorClass":
        """Custom AC requires a formula; ordinary modes reject one."""
        if self.mode is ArmorClassMode.CUSTOM and self.formula is None:
            raise ValueError("custom Armor Class requires a formula")
        if self.mode is not ArmorClassMode.CUSTOM and self.formula is not None:
            raise ValueError("Armor Class formula is allowed only in custom mode")
        return self


class HitPoints(StrictModel):
    """NPC hit points and optional observed hit-point formula."""

    maximum: int = Field(ge=1, le=100_000)
    current: int | None = Field(default=None, ge=0, le=100_000)
    temporary: int = Field(default=0, ge=0, le=100_000)
    temporary_maximum: int = Field(default=0, ge=0, le=100_000)
    formula: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_totals(self) -> "HitPoints":
        """Default current HP to maximum and reject impossible current HP."""
        if self.current is None:
            self.current = self.maximum
        if self.current > self.maximum + self.temporary_maximum:
            raise ValueError("current hit points exceed the effective maximum")
        return self


class Movement(StrictModel):
    """Every movement mode represented on the observed Actor schema."""

    walk: int = Field(default=30, ge=0, le=10_000)
    fly: int = Field(default=0, ge=0, le=10_000)
    swim: int = Field(default=0, ge=0, le=10_000)
    climb: int = Field(default=0, ge=0, le=10_000)
    burrow: int = Field(default=0, ge=0, le=10_000)
    hover: bool = False
    units: MovementUnits = MovementUnits.FEET

    @model_validator(mode="after")
    def validate_hover(self) -> "Movement":
        """Hover has no meaning without a flying speed."""
        if self.hover and self.fly == 0:
            raise ValueError("hover requires a flying speed")
        return self


class Senses(StrictModel):
    """Standard senses plus bounded descriptive special senses."""

    darkvision: int = Field(default=0, ge=0, le=10_000)
    blindsight: int = Field(default=0, ge=0, le=10_000)
    tremorsense: int = Field(default=0, ge=0, le=10_000)
    truesight: int = Field(default=0, ge=0, le=10_000)
    special: str = Field(default="", max_length=500)
    units: MovementUnits = MovementUnits.FEET


class SkillProficiency(StrictModel):
    """One skill's proficiency and optional observed additive bonus."""

    level: ProficiencyLevel = ProficiencyLevel.NONE
    bonus: int = Field(default=0, ge=-20, le=20)
    passive_bonus: int = Field(default=0, ge=-20, le=20)


class SpellSlots(StrictModel):
    """Persisted available slots and an optional native maximum override."""

    available: int = Field(ge=0, le=100)
    maximum: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def validate_available(self) -> "SpellSlots":
        if self.maximum is not None and self.available > self.maximum:
            raise ValueError("Available spell slots exceed the maximum")
        return self


class SaveProficiency(StrictModel):
    """One saving throw's proficiency and optional observed additive bonus."""

    proficient: bool = False
    bonus: int = Field(default=0, ge=-20, le=20)


class Defenses(StrictModel):
    """Damage and condition defenses without arbitrary system paths."""

    vulnerabilities: set[DamageTrait] = Field(default_factory=set)
    resistances: set[DamageTrait] = Field(default_factory=set)
    immunities: set[DamageTrait] = Field(default_factory=set)
    condition_immunities: set[ConditionTrait] = Field(default_factory=set)
    custom_vulnerabilities: str = Field(default="", max_length=500)
    custom_resistances: str = Field(default="", max_length=500)
    custom_immunities: str = Field(default="", max_length=500)
    custom_condition_immunities: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def reject_conflicting_damage_traits(self) -> "Defenses":
        """A damage type cannot have contradictory defenses."""
        groups = [self.vulnerabilities, self.resistances, self.immunities]
        if any(
            groups[index] & groups[other]
            for index in range(3)
            for other in range(index + 1, 3)
        ):
            raise ValueError("a damage type cannot appear in multiple defense groups")
        return self


class ActorResources(StrictModel):
    """Observed legendary, resistance, and lair resource fields."""

    legendary_actions: int = Field(default=0, ge=0, le=20)
    legendary_actions_spent: int = Field(default=0, ge=0, le=20)
    legendary_resistances: int = Field(default=0, ge=0, le=20)
    legendary_resistances_spent: int = Field(default=0, ge=0, le=20)
    has_lair_actions: bool = False
    lair_initiative: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def validate_resources(self) -> "ActorResources":
        """Spent resources cannot exceed maxima and lair initiative is bounded."""
        if self.legendary_actions_spent > self.legendary_actions:
            raise ValueError("spent legendary actions exceed the maximum")
        if self.legendary_resistances_spent > self.legendary_resistances:
            raise ValueError("spent legendary resistances exceed the maximum")
        if not self.has_lair_actions and self.lair_initiative is not None:
            raise ValueError("lair initiative requires lair actions")
        return self


class Currency(StrictModel):
    """Non-negative D&D coin quantities."""

    platinum: int = Field(default=0, ge=0, le=10_000_000)
    gold: int = Field(default=0, ge=0, le=10_000_000)
    electrum: int = Field(default=0, ge=0, le=10_000_000)
    silver: int = Field(default=0, ge=0, le=10_000_000)
    copper: int = Field(default=0, ge=0, le=10_000_000)


class ActorSource(StrictModel):
    """Human-readable source citation for custom game content."""

    title: str = Field(min_length=1, max_length=200)
    rules: str = Field(default="2024", min_length=1, max_length=40)
    page: int | None = Field(default=None, ge=1, le=10_000)
    reference: str = Field(default="", max_length=500)


class ActorToken(StrictModel):
    """The basic non-artwork token behavior supported before v0.4.0."""

    disposition: TokenDisposition = TokenDisposition.HOSTILE
    linked: bool = False
    display_name: bool = False
    display_bars: bool = False
    vision_enabled: bool = False


class CompleteNpcInput(StrictModel):
    """Normalized complete-NPC request before Item and Effect composition."""

    name: str = Field(min_length=1, max_length=100)
    creature_type: CreatureType = CreatureType.HUMANOID
    creature_subtype: str = Field(default="", max_length=100)
    size: NpcSize = NpcSize.MEDIUM
    alignment: str = Field(default="Unaligned", min_length=1, max_length=80)
    biography: str = Field(default="", max_length=20_000)
    source: ActorSource | None = None
    challenge_rating: float = Field(default=0, ge=0, le=30)
    experience_override: int | None = Field(default=None, ge=0, le=1_000_000)
    folder_uuid: str | None = Field(default=None, pattern=r"^Folder\.[A-Za-z0-9]+$")
    abilities: AbilityScores = Field(default_factory=AbilityScores)
    armor_class: ArmorClass
    hit_points: HitPoints
    movement: Movement = Field(default_factory=Movement)
    saving_throws: dict[Ability, SaveProficiency] = Field(default_factory=dict)
    skills: dict[Skill, SkillProficiency] = Field(default_factory=dict)
    defenses: Defenses = Field(default_factory=Defenses)
    senses: Senses = Field(default_factory=Senses)
    languages: list[str] = Field(default_factory=list, max_length=20)
    custom_languages: str = Field(default="", max_length=500)
    spellcasting_ability: Ability | None = None
    spell_slots: dict[
        Literal[
            "spell1",
            "spell2",
            "spell3",
            "spell4",
            "spell5",
            "spell6",
            "spell7",
            "spell8",
            "spell9",
            "pact",
        ],
        SpellSlots,
    ] = Field(default_factory=dict)
    resources: ActorResources = Field(default_factory=ActorResources)
    currency: Currency = Field(default_factory=Currency)
    token: ActorToken = Field(default_factory=ActorToken)

    @field_validator("challenge_rating")
    @classmethod
    def validate_challenge_rating(cls, value: float) -> float:
        """Accept only ordinary D&D challenge ratings."""
        if value in {0.0, 0.125, 0.25, 0.5} or (value >= 1 and value.is_integer()):
            return value
        raise ValueError("challenge rating must be 0, 1/8, 1/4, 1/2, or 1 through 30")

    @field_validator("languages")
    @classmethod
    def normalize_languages(cls, values: list[str]) -> list[str]:
        """Normalize language identifiers and reject unsafe or duplicate values."""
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
