"""Typed, validated D&D5e Item activities for NPC authoring."""

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from foundry_mcp.actor import Ability, DamageTrait, StrictModel


class ActivationType(StrEnum):
    """Allowlisted D&D5e activation types observed on Item activities."""

    ACTION = "action"
    BONUS = "bonus"
    REACTION = "reaction"
    LEGENDARY = "legendary"
    LAIR = "lair"
    SPECIAL = "special"
    PASSIVE = "passive"


class RangeUnits(StrEnum):
    """Range units accepted by the installed D&D5e system."""

    SELF = "self"
    TOUCH = "touch"
    FEET = "ft"
    METERS = "m"
    MILES = "mi"
    KILOMETERS = "km"
    ANY = "any"
    SPEC = "spec"


class TargetType(StrEnum):
    """Constrained activity target categories."""

    CREATURE = "creature"
    ALLY = "ally"
    ENEMY = "enemy"
    OBJECT = "object"
    SPACE = "space"
    SELF = "self"
    CREATURE_OR_OBJECT = "creatureOrObject"


class AreaShape(StrEnum):
    """Standard D&D area shapes."""

    CONE = "cone"
    CUBE = "cube"
    CYLINDER = "cylinder"
    LINE = "line"
    RADIUS = "radius"
    SPHERE = "sphere"
    SQUARE = "square"
    WALL = "wall"


class HealingType(StrEnum):
    """Allowlisted healing destinations."""

    HEALING = "healing"
    TEMPORARY = "temphp"


class SaveOutcome(StrEnum):
    """How damage behaves after a successful save."""

    NONE = "none"
    HALF = "half"
    NEGATES = "negates"


class AttackKind(StrEnum):
    """Attack classification independent of Foundry storage layout."""

    MELEE_WEAPON = "melee_weapon"
    RANGED_WEAPON = "ranged_weapon"
    MELEE_SPELL = "melee_spell"
    RANGED_SPELL = "ranged_spell"


class Activation(StrictModel):
    """Action economy cost and optional trigger text."""

    type: ActivationType = ActivationType.ACTION
    cost: int = Field(default=1, ge=0, le=20)
    condition: str = Field(default="", max_length=500)


class ActivityRange(StrictModel):
    """A normal/long range or special range description."""

    normal: int | None = Field(default=None, ge=0, le=100_000)
    long: int | None = Field(default=None, ge=0, le=100_000)
    units: RangeUnits = RangeUnits.FEET
    special: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_range(self) -> "ActivityRange":
        """Long range requires and cannot be shorter than normal range."""
        if self.long is not None and self.normal is None:
            raise ValueError("long range requires a normal range")
        if (
            self.long is not None
            and self.normal is not None
            and self.long < self.normal
        ):
            raise ValueError("long range cannot be shorter than normal range")
        if self.units is RangeUnits.SPEC and not self.special:
            raise ValueError("special range units require a description")
        return self


class ActivityTarget(StrictModel):
    """A bounded target and optional area."""

    count: int = Field(default=1, ge=1, le=1_000)
    type: TargetType = TargetType.CREATURE
    area_shape: AreaShape | None = None
    area_size: int | None = Field(default=None, ge=1, le=100_000)

    @model_validator(mode="after")
    def validate_area(self) -> "ActivityTarget":
        """Area shape and size must be supplied together."""
        if (self.area_shape is None) != (self.area_size is None):
            raise ValueError("area shape and area size must be supplied together")
        return self


class ActivityUses(StrictModel):
    """Limited uses and a conservative recovery schedule."""

    maximum: int = Field(ge=1, le=10_000)
    spent: int = Field(default=0, ge=0, le=10_000)
    recover_on: Literal["short_rest", "long_rest", "day", "dawn", "dusk"]

    @model_validator(mode="after")
    def validate_spent(self) -> "ActivityUses":
        """Spent uses cannot exceed the configured maximum."""
        if self.spent > self.maximum:
            raise ValueError("spent uses exceed the maximum")
        return self


class Recharge(StrictModel):
    """D6 recharge threshold, such as recharge 5–6."""

    minimum: int = Field(ge=2, le=6)


class FormulaPart(StrictModel):
    """A safe dice/integer formula paired with a damage or healing type."""

    formula: str = Field(min_length=1, max_length=100)
    damage_type: DamageTrait | None = None
    healing_type: HealingType | None = None

    @field_validator("formula")
    @classmethod
    def validate_formula(cls, value: str) -> str:
        """Allow dice, integers, arithmetic, parentheses, and @mod only."""
        compact = value.replace(" ", "")
        if not re.fullmatch(r"[0-9dD+\-*/()@.a-zA-Z]+", compact):
            raise ValueError("formula contains unsupported characters")
        identifiers = re.findall(r"[A-Za-z@.]+", compact)
        if any(identifier.lower() not in {"d", "@mod"} for identifier in identifiers):
            raise ValueError("formula contains an unsupported identifier")
        return value

    @model_validator(mode="after")
    def validate_type(self) -> "FormulaPart":
        """Exactly one damage or healing classification is required."""
        if (self.damage_type is None) == (self.healing_type is None):
            raise ValueError("exactly one damage type or healing type is required")
        return self


class ActivityDuration(StrictModel):
    value: int = Field(ge=1, le=1_000_000)
    units: Literal["round", "turn", "minute", "hour", "day"]
    concentration: bool = False


class ResourceCost(StrictModel):
    resource: Literal[
        "legendary_actions", "legendary_resistances", "primary", "secondary", "tertiary"
    ]
    amount: int = Field(default=1, ge=1, le=100)


class ActivityBase(StrictModel):
    """Fields shared by every supported activity."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=100)
    activation: Activation = Field(default_factory=Activation)
    target: ActivityTarget | None = None
    range: ActivityRange | None = None
    uses: ActivityUses | None = None
    recharge: Recharge | None = None
    duration: ActivityDuration | None = None
    resource_cost: ResourceCost | None = None

    @model_validator(mode="after")
    def validate_limited_use_mode(self) -> "ActivityBase":
        """An activity uses either recovery-based uses or recharge, not both."""
        if self.uses is not None and self.recharge is not None:
            raise ValueError("activity uses and recharge are mutually exclusive")
        return self


class AttackActivity(ActivityBase):
    """Weapon or spell attack with one or more damage parts."""

    type: Literal["attack"] = "attack"
    attack_kind: AttackKind
    ability: Ability | Literal["spellcasting", "none"]
    proficient: bool = True
    attack_bonus: int = Field(default=0, ge=-30, le=30)
    critical_threshold: int = Field(default=20, ge=1, le=20)
    damage: list[FormulaPart] = Field(min_length=1, max_length=10)


class SaveActivity(ActivityBase):
    """Saving-throw activity with damage and an explicit DC strategy."""

    type: Literal["save"] = "save"
    save_ability: Ability
    dc: int | Literal["spellcasting"] = "spellcasting"
    on_success: SaveOutcome = SaveOutcome.HALF
    damage: list[FormulaPart] = Field(default_factory=list, max_length=10)

    @field_validator("dc")
    @classmethod
    def validate_dc(cls, value: int | str) -> int | str:
        """Bound explicit saving-throw DCs."""
        if isinstance(value, int) and not 1 <= value <= 40:
            raise ValueError("saving throw DC must be between 1 and 40")
        return value


class DamageActivity(ActivityBase):
    """Automatic-hit damage activity."""

    type: Literal["damage"] = "damage"
    damage: list[FormulaPart] = Field(min_length=1, max_length=10)


class HealingActivity(ActivityBase):
    """Healing or temporary-HP activity."""

    type: Literal["healing"] = "healing"
    healing: list[FormulaPart] = Field(min_length=1, max_length=1)


class UtilityActivity(ActivityBase):
    """Descriptive or roll-bearing non-damage activity."""

    type: Literal["utility"] = "utility"
    roll_formula: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("roll_formula")
    @classmethod
    def validate_roll_formula(cls, value: str | None) -> str | None:
        """Apply the same conservative formula grammar to utility rolls."""
        if value is None:
            return None
        FormulaPart(formula=value, healing_type=HealingType.HEALING)
        return value


Activity = Annotated[
    AttackActivity | SaveActivity | DamageActivity | HealingActivity | UtilityActivity,
    Field(discriminator="type"),
]

activity_adapter: TypeAdapter[Activity] = TypeAdapter(Activity)
