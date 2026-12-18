"""Small, versioned catalog of Foundry assets proven by live NPC authoring."""

from enum import StrEnum


class NpcItemIcon(StrEnum):
    """Stable names for built-in Foundry icon paths used by the NPC fast path."""

    SHORTSWORD = "shortsword"
    DAGGER = "dagger"
    SHORTBOW = "shortbow"
    LEATHER_ARMOR = "leather_armor"
    SATCHEL = "satchel"
    ARROWS = "arrows"
    HEALING_POTION = "healing_potion"
    THIEVES_TOOLS = "thieves_tools"
    ROPE = "rope"
    ONYX = "onyx"
    PEARL = "pearl"
    SIGNET = "signet"
    BOOK = "book"
    MAP_OR_NOTE = "map_or_note"
    BROOCH_OR_PIN = "brooch_or_pin"
    MULTIATTACK = "multiattack"
    PARRY = "parry"
    ESCAPE_OR_MOVEMENT = "escape_or_movement"


NPC_ITEM_ICONS: dict[NpcItemIcon, str] = {
    NpcItemIcon.SHORTSWORD: "icons/weapons/swords/shortsword-guard-brown.webp",
    NpcItemIcon.DAGGER: "icons/weapons/daggers/knife-simple.webp",
    NpcItemIcon.SHORTBOW: "icons/weapons/bows/shortbow-recurve.webp",
    NpcItemIcon.LEATHER_ARMOR: (
        "icons/equipment/chest/breastplate-layered-leather-studded-brown.webp"
    ),
    NpcItemIcon.SATCHEL: "icons/containers/bags/satchel-worn-leather-teal.webp",
    NpcItemIcon.ARROWS: "icons/containers/ammunition/arrows-quiver-brown.webp",
    NpcItemIcon.HEALING_POTION: (
        "icons/consumables/potions/bottle-round-corked-red.webp"
    ),
    NpcItemIcon.THIEVES_TOOLS: "icons/tools/hand/lockpicks-steel-grey.webp",
    NpcItemIcon.ROPE: "icons/sundries/survival/rope-coiled-tan.webp",
    NpcItemIcon.ONYX: "icons/commodities/gems/gem-faceted-round-black.webp",
    NpcItemIcon.PEARL: "icons/commodities/gems/pearl-white-oval.webp",
    NpcItemIcon.SIGNET: "icons/equipment/finger/ring-signet-copper.webp",
    NpcItemIcon.BOOK: "icons/sundries/books/book-simple-brown.webp",
    NpcItemIcon.MAP_OR_NOTE: "icons/tools/navigation/map-chart-tan.webp",
    NpcItemIcon.BROOCH_OR_PIN: "icons/commodities/treasure/brooch-gold-green.webp",
    NpcItemIcon.MULTIATTACK: "icons/weapons/swords/swords-cutlasses-white.webp",
    NpcItemIcon.PARRY: "icons/skills/melee/swords-parry-block-blue.webp",
    NpcItemIcon.ESCAPE_OR_MOVEMENT: (
        "icons/skills/movement/feet-winged-boots-brown.webp"
    ),
}


NPC_SPELLS: dict[str, str] = {
    "command": "Compendium.dnd5e.spells24.Item.phbsplCommand000",
    "fog_cloud": "Compendium.dnd5e.spells24.Item.phbsplFogCloud00",
    "mage_hand": "Compendium.dnd5e.spells24.Item.phbsplMageHand00",
    "minor_illusion": "Compendium.dnd5e.spells24.Item.phbsplMinorIllus",
}


def npc_catalog() -> dict[str, dict[str, str]]:
    """Return JSON-friendly copies so callers cannot mutate server constants."""
    return {
        "item_icons": {key.value: value for key, value in NPC_ITEM_ICONS.items()},
        "spells": dict(NPC_SPELLS),
    }
