"""Complete, cross-validated NPC authoring requests."""

from pydantic import Field, field_validator, model_validator

from foundry_mcp.actor import ArmorClassMode, CompleteNpcInput, StrictModel
from foundry_mcp.effects import ActiveEffectCollection, EffectScope, EffectTarget
from foundry_mcp.items import EmbeddedItemCollection, EquipmentItem
from foundry_mcp.spells import SpellRequest


class CompleteNpcAuthoringRequest(StrictModel):
    """One fully validated NPC build before its first Foundry write."""

    idempotency_key: str = Field(
        min_length=8,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]+$",
    )
    actor: CompleteNpcInput
    inventory: EmbeddedItemCollection = Field(default_factory=EmbeddedItemCollection)
    spells: dict[str, SpellRequest] = Field(default_factory=dict, max_length=100)
    effects: ActiveEffectCollection = Field(default_factory=ActiveEffectCollection)

    @field_validator("spells")
    @classmethod
    def validate_spell_keys(
        cls, values: dict[str, SpellRequest]
    ) -> dict[str, SpellRequest]:
        """Spell keys follow the same request-local identifier convention."""
        for key in values:
            if (
                not key
                or len(key) > 40
                or not key[0].isalpha()
                or not all(
                    character.islower() or character.isdigit() or character == "_"
                    for character in key
                )
            ):
                raise ValueError(
                    "spell keys must use lowercase letters, numbers, and underscores"
                )
        return values

    @model_validator(mode="after")
    def validate_cross_references(self) -> "CompleteNpcAuthoringRequest":
        """Resolve every logical reference before a relay write is possible."""
        inventory_keys = set(self.inventory.items)
        spell_keys = set(self.spells)
        duplicate_keys = inventory_keys & spell_keys
        if duplicate_keys:
            duplicates = ", ".join(sorted(duplicate_keys))
            raise ValueError(f"item and spell keys overlap: {duplicates}")

        if self.actor.armor_class.mode is ArmorClassMode.EQUIPPED:
            equipped_armor = [
                item
                for item in self.inventory.items.values()
                if isinstance(item, EquipmentItem)
                and item.equipped
                and item.armor_class is not None
            ]
            if not equipped_armor:
                raise ValueError(
                    "equipped Armor Class requires an equipped armor Item "
                    "with armor_class"
                )

        has_actor_ac_bonus = any(
            effect.scope is EffectScope.ACTOR
            and any(
                change.target is EffectTarget.ARMOR_CLASS for change in effect.changes
            )
            for effect in self.effects.effects
        )
        if has_actor_ac_bonus and self.actor.armor_class.mode is ArmorClassMode.FLAT:
            raise ValueError(
                "flat Armor Class bypasses Actor AC bonus effects; use natural, "
                "equipped, or custom mode"
            )

        owned_item_keys = inventory_keys | spell_keys
        for effect in self.effects.effects:
            if effect.scope is not EffectScope.ITEM:
                continue
            if effect.item_key not in owned_item_keys:
                raise ValueError(
                    f"effect references an unknown item key: {effect.item_key}"
                )
        return self


class CompleteNpcAuthoringPlan(StrictModel):
    """Read-only preview returned before approval and execution."""

    idempotency_key: str
    actor_name: str
    folder_uuid: str | None
    inventory_items: list[str]
    spells: list[str]
    actor_effects: list[str]
    item_effects: dict[str, list[str]]
    total_documents: int = Field(ge=1)


def build_authoring_plan(
    request: CompleteNpcAuthoringRequest,
) -> CompleteNpcAuthoringPlan:
    """Produce a deterministic, non-mutating preview of the requested build."""
    actor_effects: list[str] = []
    item_effects: dict[str, list[str]] = {}
    for effect in request.effects.effects:
        if effect.scope is EffectScope.ACTOR:
            actor_effects.append(effect.name)
        else:
            assert effect.item_key is not None
            item_effects.setdefault(effect.item_key, []).append(effect.name)

    inventory_items = [item.name for item in request.inventory.items.values()]
    spell_names = [
        spell.name if hasattr(spell, "name") else spell.source_uuid
        for spell in request.spells.values()
    ]
    effect_count = len(request.effects.effects)

    return CompleteNpcAuthoringPlan(
        idempotency_key=request.idempotency_key,
        actor_name=request.actor.name,
        folder_uuid=request.actor.folder_uuid,
        inventory_items=inventory_items,
        spells=spell_names,
        actor_effects=actor_effects,
        item_effects=item_effects,
        total_documents=1 + len(inventory_items) + len(spell_names) + effect_count,
    )
