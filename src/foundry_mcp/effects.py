"""Allowlisted Active Effect models for safe D&D5e NPC authoring."""

from enum import StrEnum

from pydantic import Field, model_validator

from foundry_mcp.actor import (
    Ability,
    ConditionTrait,
    DamageTrait,
    Skill,
    StrictModel,
)


class EffectScope(StrEnum):
    """Where an effect is created."""

    ACTOR = "actor"
    ITEM = "item"


class EffectOperation(StrEnum):
    """Friendly operations translated to D&D5e effect change modes."""

    ADD = "add"
    MULTIPLY = "multiply"
    OVERRIDE = "override"
    UPGRADE = "upgrade"
    DOWNGRADE = "downgrade"
    GRANT = "grant"
    REMOVE = "remove"


class EffectTarget(StrEnum):
    """Logical effect targets; none are raw Foundry document paths."""

    ARMOR_CLASS = "armor_class"
    WALK_SPEED = "walk_speed"
    FLY_SPEED = "fly_speed"
    SWIM_SPEED = "swim_speed"
    CLIMB_SPEED = "climb_speed"
    BURROW_SPEED = "burrow_speed"
    ABILITY_SCORE = "ability_score"
    ABILITY_CHECK = "ability_check"
    SAVING_THROW = "saving_throw"
    SKILL_CHECK = "skill_check"
    ATTACK_ROLL = "attack_roll"
    DAMAGE_RESISTANCE = "damage_resistance"
    DAMAGE_IMMUNITY = "damage_immunity"
    DAMAGE_VULNERABILITY = "damage_vulnerability"
    CONDITION_IMMUNITY = "condition_immunity"
    ADVANTAGE_ABILITY_CHECK = "advantage_ability_check"
    ADVANTAGE_SAVING_THROW = "advantage_saving_throw"
    ADVANTAGE_SKILL_CHECK = "advantage_skill_check"
    ADVANTAGE_ATTACK_ROLL = "advantage_attack_roll"
    DISADVANTAGE_ABILITY_CHECK = "disadvantage_ability_check"
    DISADVANTAGE_SAVING_THROW = "disadvantage_saving_throw"
    DISADVANTAGE_SKILL_CHECK = "disadvantage_skill_check"
    DISADVANTAGE_ATTACK_ROLL = "disadvantage_attack_roll"


class EffectDurationUnit(StrEnum):
    """Duration units supported by the observed Active Effect schema."""

    ROUND = "round"
    TURN = "turn"
    SECOND = "second"
    MINUTE = "minute"
    HOUR = "hour"
    DAY = "day"


class EffectExpiry(StrEnum):
    """Turn boundary at which a temporary effect expires."""

    TURN_START = "turnStart"
    TURN_END = "turnEnd"
    ROUND_START = "roundStart"
    ROUND_END = "roundEnd"


class EffectDuration(StrictModel):
    """Optional finite duration for an Active Effect."""

    value: int = Field(gt=0, le=1_000_000)
    unit: EffectDurationUnit
    expiry: EffectExpiry | None = None


EffectValue = int | float | bool | Ability | Skill | DamageTrait | ConditionTrait


class EffectChange(StrictModel):
    """One logical, allowlisted change with target-specific validation."""

    target: EffectTarget
    operation: EffectOperation
    value: EffectValue
    selector: Ability | Skill | None = None
    priority: int | None = Field(default=None, ge=0, le=100)

    @model_validator(mode="after")
    def validate_change(self) -> "EffectChange":
        """Match selector, operation, and value to the logical target."""
        ability_targets = {
            EffectTarget.ABILITY_SCORE,
            EffectTarget.ABILITY_CHECK,
            EffectTarget.SAVING_THROW,
            EffectTarget.ADVANTAGE_ABILITY_CHECK,
            EffectTarget.ADVANTAGE_SAVING_THROW,
            EffectTarget.DISADVANTAGE_ABILITY_CHECK,
            EffectTarget.DISADVANTAGE_SAVING_THROW,
        }
        skill_targets = {
            EffectTarget.SKILL_CHECK,
            EffectTarget.ADVANTAGE_SKILL_CHECK,
            EffectTarget.DISADVANTAGE_SKILL_CHECK,
        }
        boolean_targets = {
            EffectTarget.ADVANTAGE_ABILITY_CHECK,
            EffectTarget.ADVANTAGE_SAVING_THROW,
            EffectTarget.ADVANTAGE_SKILL_CHECK,
            EffectTarget.ADVANTAGE_ATTACK_ROLL,
            EffectTarget.DISADVANTAGE_ABILITY_CHECK,
            EffectTarget.DISADVANTAGE_SAVING_THROW,
            EffectTarget.DISADVANTAGE_SKILL_CHECK,
            EffectTarget.DISADVANTAGE_ATTACK_ROLL,
        }
        damage_targets = {
            EffectTarget.DAMAGE_RESISTANCE,
            EffectTarget.DAMAGE_IMMUNITY,
            EffectTarget.DAMAGE_VULNERABILITY,
        }
        numeric_targets = {
            EffectTarget.ARMOR_CLASS,
            EffectTarget.WALK_SPEED,
            EffectTarget.FLY_SPEED,
            EffectTarget.SWIM_SPEED,
            EffectTarget.CLIMB_SPEED,
            EffectTarget.BURROW_SPEED,
            EffectTarget.ABILITY_SCORE,
            EffectTarget.ABILITY_CHECK,
            EffectTarget.SAVING_THROW,
            EffectTarget.SKILL_CHECK,
            EffectTarget.ATTACK_ROLL,
        }

        if self.target in ability_targets and not isinstance(self.selector, Ability):
            raise ValueError("this effect target requires an ability selector")
        if self.target in skill_targets and not isinstance(self.selector, Skill):
            raise ValueError("this effect target requires a skill selector")
        if (
            self.target not in ability_targets | skill_targets
            and self.selector is not None
        ):
            raise ValueError("this effect target does not accept a selector")

        if self.target in boolean_targets:
            if (
                type(self.value) is not bool
                or self.operation is not EffectOperation.OVERRIDE
            ):
                raise ValueError(
                    "advantage and disadvantage require a boolean override"
                )
        elif self.target in damage_targets:
            if not isinstance(self.value, DamageTrait):
                raise ValueError("damage defense effects require a damage type")
            if self.operation not in {EffectOperation.GRANT, EffectOperation.REMOVE}:
                raise ValueError("damage defense effects require grant or remove")
        elif self.target is EffectTarget.CONDITION_IMMUNITY:
            if not isinstance(self.value, ConditionTrait):
                raise ValueError("condition immunity effects require a condition")
            if self.operation not in {EffectOperation.GRANT, EffectOperation.REMOVE}:
                raise ValueError("condition immunity effects require grant or remove")
        elif self.target in numeric_targets and type(self.value) not in {int, float}:
            raise ValueError("this effect target requires a numeric value")
        return self


class ActiveEffectInput(StrictModel):
    """A safe Actor-owned or Item-owned Active Effect request."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=10_000)
    scope: EffectScope
    item_key: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_]{0,39}$")
    enabled: bool = True
    transfer: bool = False
    duration: EffectDuration | None = None
    statuses: set[ConditionTrait] = Field(default_factory=set, max_length=20)
    changes: list[EffectChange] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def validate_scope(self) -> "ActiveEffectInput":
        """Item effects require an Item key; Actor effects forbid one."""
        if self.scope is EffectScope.ITEM and self.item_key is None:
            raise ValueError("an item effect requires an item key")
        if self.scope is EffectScope.ACTOR and self.item_key is not None:
            raise ValueError("an actor effect cannot identify an item key")
        if self.transfer and self.scope is not EffectScope.ITEM:
            raise ValueError("only an item effect can transfer to its Actor")
        return self


class ActiveEffectCollection(StrictModel):
    """An effect batch whose logical keys are unique."""

    effects: list[ActiveEffectInput] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def reject_duplicate_keys(self) -> "ActiveEffectCollection":
        """Effect keys remain unambiguous throughout an authoring request."""
        keys = [effect.key for effect in self.effects]
        if len(keys) != len(set(keys)):
            raise ValueError("effect keys must be unique")
        return self
