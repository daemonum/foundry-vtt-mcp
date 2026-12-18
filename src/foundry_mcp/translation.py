"""Translate friendly authoring models into observed D&D5e 6.0.0 sources."""

import hashlib
from copy import deepcopy
from html import escape
from typing import Any

from foundry_mcp.activities import (
    AttackActivity,
    DamageActivity,
    FormulaPart,
    HealingActivity,
    SaveActivity,
    UtilityActivity,
)
from foundry_mcp.actor import Ability, CompleteNpcInput, ProficiencyLevel, Skill
from foundry_mcp.authoring import CompleteNpcAuthoringRequest
from foundry_mcp.catalog import NPC_ITEM_ICONS
from foundry_mcp.effects import (
    ActiveEffectInput,
    EffectOperation,
    EffectScope,
)
from foundry_mcp.items import (
    ConsumableItem,
    ContainerItem,
    EmbeddedItem,
    EquipmentItem,
    FeatureItem,
    LootItem,
    ToolItem,
    WeaponItem,
)
from foundry_mcp.npc import DISPOSITION_VALUES
from foundry_mcp.spells import CopySpellRequest, CustomSpellItem

SKILL_PROFICIENCY = {
    ProficiencyLevel.NONE: 0,
    ProficiencyLevel.HALF: 0.5,
    ProficiencyLevel.PROFICIENT: 1,
    ProficiencyLevel.EXPERTISE: 2,
}

SKILL_ABILITIES = {
    Skill.ACROBATICS: Ability.DEXTERITY,
    Skill.ANIMAL_HANDLING: Ability.WISDOM,
    Skill.ARCANA: Ability.INTELLIGENCE,
    Skill.ATHLETICS: Ability.STRENGTH,
    Skill.DECEPTION: Ability.CHARISMA,
    Skill.HISTORY: Ability.INTELLIGENCE,
    Skill.INSIGHT: Ability.WISDOM,
    Skill.INTIMIDATION: Ability.CHARISMA,
    Skill.INVESTIGATION: Ability.INTELLIGENCE,
    Skill.MEDICINE: Ability.WISDOM,
    Skill.NATURE: Ability.INTELLIGENCE,
    Skill.PERCEPTION: Ability.WISDOM,
    Skill.PERFORMANCE: Ability.CHARISMA,
    Skill.PERSUASION: Ability.CHARISMA,
    Skill.RELIGION: Ability.INTELLIGENCE,
    Skill.SLEIGHT_OF_HAND: Ability.DEXTERITY,
    Skill.STEALTH: Ability.DEXTERITY,
    Skill.SURVIVAL: Ability.WISDOM,
}


class TranslationError(ValueError):
    """Raised when a field lacks verified D&D5e translation evidence."""


def _rich_text(value: str) -> str:
    """Turn caller text into inert HTML instead of accepting executable markup."""
    return "".join(
        "<p>" + escape(paragraph).replace("\n", "<br>") + "</p>"
        for paragraph in value.replace("\r\n", "\n").split("\n\n")
        if paragraph
    )


def build_actor_source(actor: CompleteNpcInput) -> dict[str, Any]:
    """Build the observed top-level NPC Actor source without caller IDs."""
    if actor.experience_override is not None:
        raise TranslationError(
            "D&D 6 NPC experience is derived from CR; XP override is unsupported"
        )
    ability_values = actor.abilities.model_dump()
    abilities: dict[str, Any] = {}
    friendly_to_foundry = {
        "strength": "str",
        "dexterity": "dex",
        "constitution": "con",
        "intelligence": "int",
        "wisdom": "wis",
        "charisma": "cha",
    }
    for friendly, foundry in friendly_to_foundry.items():
        save = actor.saving_throws.get(Ability(foundry))
        abilities[foundry] = {
            "value": ability_values[friendly],
            "proficient": 1 if save and save.proficient else 0,
            **(
                {"save": {"roll": {"bonus": str(save.bonus)}}}
                if save and save.bonus
                else {}
            ),
        }

    skills = {
        skill.value: {
            "ability": SKILL_ABILITIES[skill].value,
            "value": SKILL_PROFICIENCY[proficiency.level],
            **(
                {"roll": {"bonus": str(proficiency.bonus)}} if proficiency.bonus else {}
            ),
            "bonuses": {
                "passive": str(proficiency.passive_bonus)
                if proficiency.passive_bonus
                else ""
            },
        }
        for skill, proficiency in actor.skills.items()
    }

    # D&D 6 persists calculation sets and formula objects, not legacy calc/formula.
    ac: dict[str, Any] = {"calcs": ["unarmored", "armored"]}
    if actor.armor_class.mode.value == "custom":
        ac["formulas"] = [
            {
                "formula": actor.armor_class.formula,
                "label": "",
                "armored": None,
                "shielded": None,
            }
        ]
    elif actor.armor_class.mode.value == "natural":
        ac.update({"flat": actor.armor_class.value, "calcs": ["natural"]})
    elif actor.armor_class.mode.value == "flat":
        ac["override"] = actor.armor_class.value

    hp = {
        "value": actor.hit_points.current,
        "max": actor.hit_points.maximum,
        "temp": actor.hit_points.temporary or None,
        "tempmax": actor.hit_points.temporary_maximum or None,
        "formula": actor.hit_points.formula or "",
    }
    movement: dict[str, Any] = {
        "speeds": {
            mode: str(getattr(actor.movement, mode))
            for mode in ("walk", "fly", "swim", "climb", "burrow")
        }
    }
    movement.update(
        {
            "units": actor.movement.units.value,
            "hover": actor.movement.hover,
            "ignoredDifficultTerrain": [],
        }
    )
    senses = {
        "units": actor.senses.units.value,
        "special": actor.senses.special,
        "ranges": {
            name: getattr(actor.senses, name) or None
            for name in ("darkvision", "blindsight", "tremorsense", "truesight")
        },
    }

    system: dict[str, Any] = {
        "abilities": abilities,
        "skills": skills,
        "attributes": {
            "ac": ac,
            "hp": hp,
            "movement": movement,
            "senses": senses,
            "spellcasting": actor.spellcasting_ability.value
            if actor.spellcasting_ability
            else "",
        },
        "details": {
            "alignment": actor.alignment,
            "type": {
                "value": actor.creature_type.value,
                "subtype": actor.creature_subtype,
            },
            "cr": actor.challenge_rating,
            "biography": {"value": _rich_text(actor.biography), "public": ""},
        },
        "resources": {
            "legact": {
                "max": actor.resources.legendary_actions,
                "spent": actor.resources.legendary_actions_spent,
            },
            "legres": {
                "max": actor.resources.legendary_resistances,
                "spent": actor.resources.legendary_resistances_spent,
            },
            "lair": {
                "value": actor.resources.has_lair_actions,
                "initiative": actor.resources.lair_initiative,
                "inside": False,
            },
        },
        "traits": {
            "size": actor.size.value,
            "dv": {
                "value": sorted(actor.defenses.vulnerabilities),
                "bypasses": [],
                "custom": actor.defenses.custom_vulnerabilities,
            },
            "dr": {
                "value": sorted(actor.defenses.resistances),
                "bypasses": [],
                "custom": actor.defenses.custom_resistances,
            },
            "di": {
                "value": sorted(actor.defenses.immunities),
                "bypasses": [],
                "custom": actor.defenses.custom_immunities,
            },
            "ci": {
                "value": sorted(actor.defenses.condition_immunities),
                "custom": actor.defenses.custom_condition_immunities,
            },
            "languages": {
                "value": actor.languages,
                "custom": actor.custom_languages,
                "communication": {},
            },
        },
        "currency": {
            "pp": actor.currency.platinum,
            "gp": actor.currency.gold,
            "ep": actor.currency.electrum,
            "sp": actor.currency.silver,
            "cp": actor.currency.copper,
        },
    }
    if actor.source is not None:
        system["source"] = {
            "book": actor.source.title,
            "rules": actor.source.rules,
            "page": str(actor.source.page) if actor.source.page is not None else "",
            "custom": actor.source.reference,
        }
    if actor.spell_slots:
        system["spells"] = {
            level: {"value": slot.available, "override": slot.maximum}
            for level, slot in actor.spell_slots.items()
        }
    source: dict[str, Any] = {
        "name": actor.name,
        "type": "npc",
        "system": system,
        "prototypeToken": {
            "name": actor.name,
            "actorLink": actor.token.linked,
            "displayName": 50 if actor.token.display_name else 0,
            "displayBars": 50 if actor.token.display_bars else 0,
            "disposition": DISPOSITION_VALUES[actor.token.disposition],
            "bar1": {"attribute": "attributes.hp"},
            "sight": {"enabled": actor.token.vision_enabled, "range": 0},
        },
    }
    if actor.folder_uuid:
        source["folder"] = actor.folder_uuid.removeprefix("Folder.")
    return source


def _formula_source(part: FormulaPart) -> dict[str, Any]:
    """Preserve the validated formula and its single classification."""
    if part.damage_type is not None:
        result_type = part.damage_type.value
    else:
        assert part.healing_type is not None
        result_type = part.healing_type.value
    return {
        "custom": {"enabled": True, "formula": part.formula},
        "types": [result_type],
        "scaling": {"number": 1},
    }


def build_activity_source(
    activity: Any, *, generated_id: str | None = None
) -> dict[str, Any]:
    """Build a D&D5e activity source using only a server-generated ID."""
    source: dict[str, Any] = {
        "type": activity.type,
        "name": activity.name,
        "activation": {
            "type": activity.activation.type.value,
            "value": activity.activation.cost,
            "condition": activity.activation.condition,
            "override": "activation" in activity.model_fields_set,
        },
        "uses": {"spent": 0, "recovery": [], "max": ""},
    }
    if generated_id is not None:
        source["_id"] = generated_id
    if activity.range:
        source["range"] = {
            "value": str(activity.range.normal)
            if activity.range.normal is not None
            else "",
            "units": activity.range.units.value,
            "special": activity.range.special,
            "override": True,
        }
    if activity.target:
        source["target"] = {
            "affects": {
                "count": str(activity.target.count),
                "type": activity.target.type.value,
            },
            "template": {
                "type": activity.target.area_shape.value
                if activity.target.area_shape
                else "",
                "size": str(activity.target.area_size)
                if activity.target.area_size
                else "",
                "units": "ft",
                "contiguous": False,
            },
            "override": True,
            "prompt": True,
        }
    if activity.uses:
        source["uses"] = {
            "spent": activity.uses.spent,
            "max": str(activity.uses.maximum),
            "recovery": [
                {
                    "period": {"short_rest": "sr", "long_rest": "lr"}.get(
                        activity.uses.recover_on, activity.uses.recover_on
                    ),
                    "type": "recoverAll",
                }
            ],
        }
        source["consumption"] = {
            "spellSlot": False,
            "targets": [{"type": "activityUses", "target": "", "value": "1"}],
        }
    if activity.recharge:
        source["uses"] = {
            "max": "1",
            "spent": 0,
            "recovery": [
                {
                    "period": "recharge",
                    "type": "recoverAll",
                    "formula": str(activity.recharge.minimum),
                }
            ],
        }
        source["consumption"] = {
            "spellSlot": False,
            "targets": [{"type": "activityUses", "target": "", "value": "1"}],
        }

    if activity.duration:
        source["duration"] = {
            "value": str(activity.duration.value),
            "units": activity.duration.units,
            "concentration": activity.duration.concentration,
            "override": True,
        }
    if activity.resource_cost:
        cost = activity.resource_cost
        resource = {
            "legendary_actions": "legact",
            "legendary_resistances": "legres",
        }.get(cost.resource, cost.resource)
        consumption = source.setdefault(
            "consumption", {"spellSlot": False, "targets": []}
        )
        consumption["targets"].append(
            {
                "type": "attribute",
                "target": f"resources.{resource}.value",
                "value": str(cost.amount),
            }
        )

    if isinstance(activity, AttackActivity):
        melee = activity.attack_kind.value.startswith("melee")
        spell = activity.attack_kind.value.endswith("spell")
        source["attack"] = {
            "ability": activity.ability.value
            if isinstance(activity.ability, Ability)
            else activity.ability,
            "bonus": str(activity.attack_bonus) if activity.attack_bonus else "",
            "critical": {"threshold": activity.critical_threshold},
            "flat": False,
            "type": {
                "value": "melee" if melee else "ranged",
                "classification": "spell" if spell else "weapon",
            },
        }
        source["damage"] = {
            "critical": {"bonus": ""},
            "includeBase": False,
            "parts": [_formula_source(part) for part in activity.damage],
        }
    elif isinstance(activity, SaveActivity):
        source["save"] = {
            "ability": [activity.save_ability.value],
            "dc": {
                "calculation": "spellcasting" if activity.dc == "spellcasting" else "",
                "formula": "" if activity.dc == "spellcasting" else str(activity.dc),
            },
        }
        source["damage"] = {
            "onSave": activity.on_success.value,
            "parts": [_formula_source(part) for part in activity.damage],
        }
    elif isinstance(activity, DamageActivity):
        source["damage"] = {
            "critical": {"allow": False},
            "parts": [_formula_source(part) for part in activity.damage],
        }
    elif isinstance(activity, HealingActivity):
        source["type"] = "heal"
        source["healing"] = _formula_source(activity.healing[0])
    elif isinstance(activity, UtilityActivity) and activity.roll_formula:
        source["roll"] = {
            "prompt": False,
            "visible": False,
            "formula": activity.roll_formula,
        }
    return source


def _activity_sources(item: Any) -> dict[str, dict[str, Any]]:
    """Build Foundry's ID-keyed activity mapping from friendly logical keys."""
    sources: dict[str, dict[str, Any]] = {}
    for activity in item.activities:
        seed = f"{item.item_type}:{item.name}:{activity.key}".encode()
        generated_id = hashlib.sha256(seed).hexdigest()[:16]
        sources[generated_id] = build_activity_source(
            activity, generated_id=generated_id
        )
    return sources


def _common_item_system(item: Any) -> dict[str, Any]:
    if not isinstance(item, WeaponItem) and any(
        isinstance(a, AttackActivity) and not a.proficient for a in item.activities
    ):
        raise TranslationError("Non-proficient attacks require a weapon Item")
    if not isinstance(item, WeaponItem) and any(
        a.range and a.range.long is not None for a in item.activities
    ):
        raise TranslationError("Long range requires a weapon Item")
    system = {
        "description": {"value": _rich_text(item.description)},
        "quantity": item.quantity,
        "weight": {"value": item.weight, "units": "lb"},
        "price": {"value": item.price.value, "denomination": item.price.denomination},
        "identified": item.identified,
        "activities": _activity_sources(item),
    }
    if isinstance(item, (FeatureItem, CustomSpellItem)):
        if (
            item.quantity != 1
            or item.weight
            or item.price.value
            or not item.identified
            or item.attunement.value != "none"
        ):
            raise TranslationError(
                "Features and spells do not store physical inventory fields"
            )
        for key in ("quantity", "weight", "price", "identified"):
            system.pop(key)
    elif not isinstance(item, LootItem):
        system.update(
            attunement="required" if item.attunement.value != "none" else "",
            attuned=item.attunement.value == "attuned",
        )
    elif item.attunement.value != "none":
        raise TranslationError("Loot cannot be attuned")
    if isinstance(item, (ContainerItem, LootItem)):
        if item.activities:
            raise TranslationError("Containers and loot cannot store activities")
        system.pop("activities")
    if isinstance(item, ContainerItem) and item.quantity != 1:
        raise TranslationError("D&D containers require quantity one")
    if item.source:
        system["source"] = {"custom": item.source}
    return system


def build_item_source(item: EmbeddedItem) -> dict[str, Any]:
    """Build one observed embedded Item source without an ID."""
    system = _common_item_system(item)
    if isinstance(item, WeaponItem):
        proficiency = {
            a.proficient for a in item.activities if isinstance(a, AttackActivity)
        }
        if len(proficiency) > 1:
            raise TranslationError(
                "Weapon activities must share the Item's proficiency setting"
            )
        if proficiency:
            system["proficient"] = int(proficiency.pop())
        system.update(
            {
                "equipped": item.equipped,
                "type": {
                    "value": item.category.value,
                    "baseItem": item.base_item or "",
                },
                "properties": sorted(item.properties),
            }
        )
        if item.ammunition_type:
            system["ammunition"] = {"type": item.ammunition_type}
            system["properties"] = sorted(set(system["properties"]) | {"amm"})
        # Weapon long range belongs to the Item; the activity schema drops it.
        ranges = [
            a.range
            for a in item.activities
            if isinstance(a, AttackActivity)
            and a.attack_kind.value.startswith("ranged")
            and a.range
        ]
        if ranges and any(r != ranges[0] for r in ranges):
            raise TranslationError(
                "Ranged weapon attacks must share their Item long-range settings"
            )
        ranged = next(
            (
                activity
                for activity in item.activities
                if isinstance(activity, AttackActivity)
                and activity.attack_kind.value.startswith("ranged")
                and activity.range
            ),
            None,
        )
        if ranged is not None and ranged.range is not None:
            system["range"] = {
                "value": ranged.range.normal,
                "long": ranged.range.long,
                "units": ranged.range.units.value,
            }
            for activity in system["activities"].values():
                if (
                    activity["type"] == "attack"
                    and activity["attack"]["type"]["value"] == "ranged"
                    and "range" in activity
                ):
                    activity["range"]["override"] = False
    elif isinstance(item, EquipmentItem):
        system.update(
            {
                "equipped": item.equipped,
                "type": {"value": item.equipment_type.value},
                "armor": {"value": item.armor_class},
                "strength": item.strength_requirement,
            }
        )
    elif isinstance(item, ConsumableItem):
        system.update(
            {
                "type": {"value": item.consumable_type, "subtype": ""},
                "uses": {
                    "max": str(item.uses_per_item or ""),
                    "spent": 0,
                    "recovery": [],
                    "autoDestroy": item.uses_per_item is not None,
                },
            }
        )
        if item.ammunition_type:
            system["type"]["subtype"] = item.ammunition_type
    elif isinstance(item, ToolItem):
        system.update(
            {"ability": item.ability, "proficient": 1 if item.proficient else 0}
        )
    elif isinstance(item, LootItem):
        system.update({"type": {"value": "gear", "subtype": ""}, "properties": []})
    elif isinstance(item, ContainerItem):
        system.update(
            {
                "capacity": {"weight": {"value": item.capacity_weight, "units": "lb"}},
                "currency": {"pp": 0, "gp": 0, "ep": 0, "sp": 0, "cp": 0},
            }
        )
    elif isinstance(item, FeatureItem):
        system.update(
            {
                "type": {"value": item.feature_type, "subtype": ""},
                "requirements": item.requirements,
            }
        )
    if isinstance(item, ConsumableItem) and item.uses_per_item:
        for activity in system["activities"].values():
            activity["consumption"] = {
                "spellSlot": False,
                "targets": [{"type": "itemUses", "target": "", "value": "1"}],
            }
    source = {"name": item.name, "type": item.item_type, "system": system}
    if item.image is not None:
        source["img"] = item.image
    elif item.icon is not None:
        source["img"] = NPC_ITEM_ICONS[item.icon]
    return source


def build_spell_source(spell: CustomSpellItem) -> dict[str, Any]:
    """Build one custom spell source; copied spells use a separate operation."""
    system = _common_item_system(spell)
    properties = []
    if spell.ritual:
        properties.append("ritual")
    if spell.duration.concentration:
        properties.append("concentration")
    if spell.components.verbal:
        properties.append("vocal")
    if spell.components.somatic:
        properties.append("somatic")
    if spell.components.material:
        properties.append("material")
    system.update(
        {
            "level": spell.level,
            "school": spell.school.value,
            "properties": properties,
            "method": "spell"
            if spell.preparation_mode.value in {"prepared", "always"}
            else spell.preparation_mode.value,
            "prepared": 2
            if spell.preparation_mode.value == "always"
            else int(spell.prepared),
            "materials": {
                "value": spell.components.material_text,
                "cost": spell.components.material_cost_gp,
                "consumed": spell.components.material_consumed,
            },
            "activation": {
                "type": spell.casting_time.unit.value,
                "value": spell.casting_time.value,
                "condition": spell.casting_time.condition,
            },
            "duration": {
                "value": str(spell.duration.value)
                if spell.duration.value is not None
                else "",
                "units": spell.duration.unit.value,
                "special": spell.duration.special,
            },
        }
    )
    if spell.scaling.mode.value != "none":
        if (spell.scaling.mode.value == "cantrip") != (spell.level == 0):
            raise TranslationError(
                "Cantrip scaling requires level zero; slot scaling requires a leveled spell"
            )
        parts = [
            part
            for activity in system["activities"].values()
            for part in activity.get("damage", {}).get("parts", [])
        ]
        parts += [
            activity["healing"]
            for activity in system["activities"].values()
            if "healing" in activity
        ]
        if not parts:
            raise TranslationError("Spell scaling requires damage or healing")
        for part in parts:
            part["scaling"] = {
                "mode": "whole",
                "number": 0,
                "formula": spell.scaling.formula,
            }
    source = {"name": spell.name, "type": "spell", "system": system}
    if spell.icon is not None:
        source["img"] = NPC_ITEM_ICONS[spell.icon]
    return source


def build_effect_source(effect: ActiveEffectInput) -> dict[str, Any]:
    """Translate only Active Effect targets proven by read-only evidence."""
    changes: list[dict[str, Any]] = []
    for change in effect.changes:
        target = change.target.value
        selector = change.selector.value if change.selector is not None else None
        numeric_paths = {
            "armor_class": "system.attributes.ac.bonus",
            **{
                f"{mode}_speed": f"system.attributes.movement.speeds.{mode}"
                for mode in ("walk", "fly", "swim", "climb", "burrow")
            },
            "ability_score": f"system.abilities.{selector}.value",
            "ability_check": f"system.abilities.{selector}.check.roll.bonus",
            "saving_throw": f"system.abilities.{selector}.save.roll.bonus",
            "skill_check": f"system.skills.{selector}.roll.bonus",
            "attack_roll": "system.rolls.attack.bonus",
        }
        defense_paths = {
            "damage_resistance": "system.traits.dr.value",
            "damage_immunity": "system.traits.di.value",
            "damage_vulnerability": "system.traits.dv.value",
            "condition_immunity": "system.traits.ci.value",
        }
        value = change.value.value if hasattr(change.value, "value") else change.value
        operation = change.operation.value
        if target in numeric_paths:
            if change.operation in {EffectOperation.GRANT, EffectOperation.REMOVE}:
                raise TranslationError("Numeric effects require a numeric operation")
            paths = [numeric_paths[target]]
        elif target in defense_paths:
            paths = [defense_paths[target]]
            operation = "add" if change.operation is EffectOperation.GRANT else "remove"
        elif target.startswith(("advantage_", "disadvantage_")):
            base = target.removeprefix("advantage_").removeprefix("disadvantage_")
            paths = [numeric_paths[base].removesuffix("bonus") + "mode"]
            value = (
                (1 if target.startswith("advantage_") else -1) if change.value else 0
            )
        else:
            raise TranslationError("Unsupported effect target")
        for path in paths:
            changes.append(
                {
                    "key": path,
                    "type": operation,
                    "value": value,
                    "priority": change.priority,
                    "phase": "initial",
                }
            )

    duration: dict[str, Any] = {}
    if effect.duration:
        duration = {
            "value": effect.duration.value,
            "units": effect.duration.unit.value + "s",
            "expiry": effect.duration.expiry.value if effect.duration.expiry else None,
        }
    return {
        "name": effect.name,
        "description": _rich_text(effect.description),
        "type": "base",
        "disabled": not effect.enabled,
        "transfer": effect.transfer,
        "statuses": sorted(effect.statuses),
        "duration": duration,
        "system": {"changes": changes},
    }


def build_complete_sources(request: CompleteNpcAuthoringRequest) -> dict[str, Any]:
    """Build a deterministic ID-free payload bundle without performing writes."""
    inventory = {
        key: build_item_source(item) for key, item in request.inventory.items.items()
    }
    custom_spells: dict[str, Any] = {}
    copied_spells: dict[str, Any] = {}
    for key, spell in request.spells.items():
        if isinstance(spell, CustomSpellItem):
            custom_spells[key] = build_spell_source(spell)
        elif isinstance(spell, CopySpellRequest):
            copied_spells[key] = spell.model_dump(mode="json", exclude={"operation"})
    return {
        "idempotencyKey": request.idempotency_key,
        "actor": build_actor_source(request.actor),
        "inventory": inventory,
        "customSpells": custom_spells,
        "copiedSpells": copied_spells,
        "effects": [build_effect_source(effect) for effect in request.effects.effects],
    }


def assemble_actor_create_source(
    request: CompleteNpcAuthoringRequest,
    copied_spell_sources: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble one complete Actor creation source with embedded documents."""
    copied_spell_sources = copied_spell_sources or {}
    actor = build_actor_source(request.actor)
    item_sources: dict[str, dict[str, Any]] = {
        key: build_item_source(item) for key, item in request.inventory.items.items()
    }
    for key, spell in request.spells.items():
        if isinstance(spell, CustomSpellItem):
            item_sources[key] = build_spell_source(spell)
            continue
        source = copied_spell_sources.get(key)
        if source is None:
            raise TranslationError(f"missing copied spell source: {key}")
        clean_source = {
            field: deepcopy(value)
            for field, value in source.items()
            if field not in {"_id", "folder", "ownership", "flags", "_stats", "sort"}
        }
        system = clean_source.get("system")
        if isinstance(system, dict):
            if spell.preparation_mode is not None:
                mode = spell.preparation_mode.value
                system.pop("preparation", None)
                system["method"] = "spell" if mode in {"prepared", "always"} else mode
                if mode == "always":
                    system["prepared"] = 2
                elif spell.prepared is not None:
                    system["prepared"] = int(spell.prepared)
            elif spell.prepared is not None:
                system["prepared"] = int(spell.prepared)
            if spell.uses is not None:
                uses = spell.uses
                system["uses"] = {
                    "max": str(uses.maximum),
                    "spent": uses.spent,
                    "recovery": [
                        {
                            "period": {"short_rest": "sr", "long_rest": "lr"}.get(
                                uses.recover_on, uses.recover_on
                            ),
                            "type": "recoverAll",
                        }
                    ],
                }
                for activity in system.get("activities", {}).values():
                    consumption = activity.setdefault("consumption", {})
                    consumption["spellSlot"] = False
                    targets = [
                        target
                        for target in consumption.get("targets", [])
                        if target.get("type") not in {"spellSlots", "itemUses"}
                    ]
                    consumption["targets"] = [
                        *targets,
                        {"type": "itemUses", "target": "", "value": "1"},
                    ]
        item_sources[key] = clean_source

    actor_effects: list[dict[str, Any]] = []
    for effect in request.effects.effects:
        translated = build_effect_source(effect)
        if effect.scope is EffectScope.ACTOR:
            actor_effects.append(translated)
            continue
        assert effect.item_key is not None
        item_sources[effect.item_key].setdefault("effects", []).append(translated)

    actor["items"] = list(item_sources.values())
    actor["effects"] = actor_effects
    return actor
