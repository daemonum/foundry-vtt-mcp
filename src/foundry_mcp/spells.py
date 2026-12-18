"""Typed spell inputs and safe copy requests for complete NPC authoring."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator

from foundry_mcp.activities import ActivityUses, FormulaPart, HealingType
from foundry_mcp.actor import StrictModel
from foundry_mcp.items import EmbeddedItemBase


class SpellSchool(StrEnum):
    """The eight standard D&D spell schools using D&D5e identifiers."""

    ABJURATION = "abj"
    CONJURATION = "con"
    DIVINATION = "div"
    ENCHANTMENT = "enc"
    EVOCATION = "evo"
    ILLUSION = "ill"
    NECROMANCY = "nec"
    TRANSMUTATION = "trs"


class PreparationMode(StrEnum):
    """Spell availability modes supported for NPC spellcasting."""

    PREPARED = "prepared"
    ALWAYS = "always"
    INNATE = "innate"
    AT_WILL = "atwill"
    PACT = "pact"


class CastingTimeUnit(StrEnum):
    """Casting-time units independent of activity activation storage."""

    ACTION = "action"
    BONUS_ACTION = "bonus"
    REACTION = "reaction"
    MINUTE = "minute"
    HOUR = "hour"
    SPECIAL = "special"


class DurationUnit(StrEnum):
    """Allowlisted spell duration units."""

    INSTANTANEOUS = "inst"
    ROUND = "round"
    TURN = "turn"
    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"
    PERMANENT = "perm"
    SPECIAL = "spec"


class ScalingMode(StrEnum):
    """Supported cantrip and slot-level scaling modes."""

    NONE = "none"
    CANTRIP = "cantrip"
    SPELL_LEVEL = "spell_level"


class SpellComponents(StrictModel):
    """Verbal, somatic, and material requirements."""

    verbal: bool = False
    somatic: bool = False
    material: bool = False
    material_text: str = Field(default="", max_length=1_000)
    material_cost_gp: float = Field(default=0, ge=0, le=1_000_000_000)
    material_consumed: bool = False

    @model_validator(mode="after")
    def validate_material(self) -> "SpellComponents":
        """Material details require the material component flag."""
        has_details = bool(
            self.material_text or self.material_cost_gp or self.material_consumed
        )
        if has_details and not self.material:
            raise ValueError("material details require the material component")
        return self


class CastingTime(StrictModel):
    """Spell casting time and bounded reaction/special condition."""

    value: int = Field(default=1, ge=1, le=10_000)
    unit: CastingTimeUnit = CastingTimeUnit.ACTION
    condition: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_condition(self) -> "CastingTime":
        """Reaction and special casting times require explanatory text."""
        requires_condition = self.unit in {
            CastingTimeUnit.REACTION,
            CastingTimeUnit.SPECIAL,
        }
        if requires_condition and not self.condition:
            raise ValueError("reaction and special casting times require a condition")
        return self


class SpellDuration(StrictModel):
    """Spell duration and concentration state."""

    value: int | None = Field(default=None, ge=1, le=100_000)
    unit: DurationUnit = DurationUnit.INSTANTANEOUS
    concentration: bool = False
    special: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def validate_duration(self) -> "SpellDuration":
        """Timed and special durations require their corresponding value."""
        timeless = {
            DurationUnit.INSTANTANEOUS,
            DurationUnit.PERMANENT,
            DurationUnit.SPECIAL,
        }
        if self.unit in timeless and self.value is not None:
            raise ValueError("this duration unit does not accept a numeric value")
        if self.unit not in timeless and self.value is None:
            raise ValueError("timed spell duration requires a value")
        if self.unit is DurationUnit.SPECIAL and not self.special:
            raise ValueError("special spell duration requires a description")
        if self.concentration and self.unit is DurationUnit.INSTANTANEOUS:
            raise ValueError("an instantaneous spell cannot require concentration")
        return self


class SpellScaling(StrictModel):
    """Friendly spell scaling metadata used by the later translator."""

    mode: ScalingMode = ScalingMode.NONE
    formula: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_scaling(self) -> "SpellScaling":
        """Scaling modes and formula must be supplied together."""
        if self.mode is ScalingMode.NONE and self.formula is not None:
            raise ValueError("a scaling formula requires a scaling mode")
        if self.mode is not ScalingMode.NONE and self.formula is None:
            raise ValueError("the selected scaling mode requires a formula")
        if self.formula is not None:
            FormulaPart(formula=self.formula, healing_type=HealingType.HEALING)
        return self


class CustomSpellItem(EmbeddedItemBase):
    """A fully modeled custom spell to create as an Actor-owned Item."""

    operation: Literal["custom"] = "custom"
    item_type: Literal["spell"] = "spell"
    level: int = Field(ge=0, le=9)
    school: SpellSchool
    preparation_mode: PreparationMode = PreparationMode.PREPARED
    prepared: bool = True
    ritual: bool = False
    components: SpellComponents = Field(default_factory=SpellComponents)
    casting_time: CastingTime = Field(default_factory=CastingTime)
    duration: SpellDuration = Field(default_factory=SpellDuration)
    scaling: SpellScaling = Field(default_factory=SpellScaling)

    @model_validator(mode="after")
    def validate_preparation(self) -> "CustomSpellItem":
        """At-will, always, and innate spells are available without preparation."""
        if (
            self.preparation_mode
            in {
                PreparationMode.ALWAYS,
                PreparationMode.INNATE,
                PreparationMode.AT_WILL,
            }
            and not self.prepared
        ):
            raise ValueError("this spell availability mode must be enabled")
        if self.level == 0 and self.preparation_mode is PreparationMode.PACT:
            raise ValueError("a cantrip cannot use pact preparation mode")
        return self


class CopySpellRequest(StrictModel):
    """Copy one exact spell document into the Actor without editing its source."""

    operation: Literal["copy"] = "copy"
    source_uuid: str = Field(
        pattern=(
            r"^(?:Item\.[A-Za-z0-9]+|"
            r"Compendium\.[A-Za-z0-9_.-]+\.Item\.[A-Za-z0-9]+)$"
        )
    )
    preparation_mode: PreparationMode | None = None
    prepared: bool | None = None
    uses: ActivityUses | None = None


SpellRequest = Annotated[
    CustomSpellItem | CopySpellRequest,
    Field(discriminator="operation"),
]

spell_request_adapter: TypeAdapter[SpellRequest] = TypeAdapter(SpellRequest)
