"""Typed embedded Item inputs for complete NPC authoring."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator
from pydantic_core import PydanticCustomError

from foundry_mcp.activities import Activity
from foundry_mcp.actor import StrictModel
from foundry_mcp.catalog import NpcItemIcon


class ItemType(StrEnum):
    """Embedded Item families enabled for v0.3.0."""

    WEAPON = "weapon"
    EQUIPMENT = "equipment"
    CONSUMABLE = "consumable"
    TOOL = "tool"
    LOOT = "loot"
    CONTAINER = "container"
    SPELL = "spell"
    FEATURE = "feat"


class Attunement(StrEnum):
    """Friendly attunement states."""

    NONE = "none"
    REQUIRED = "required"
    ATTUNED = "attuned"


class EquipmentType(StrEnum):
    """Broad equipment types proven by fixtures."""

    LIGHT_ARMOR = "light"
    MEDIUM_ARMOR = "medium"
    HEAVY_ARMOR = "heavy"
    SHIELD = "shield"
    CLOTHING = "clothing"
    TRINKET = "trinket"


class WeaponCategory(StrEnum):
    """D&D weapon proficiency categories."""

    SIMPLE_MELEE = "simpleM"
    SIMPLE_RANGED = "simpleR"
    MARTIAL_MELEE = "martialM"
    MARTIAL_RANGED = "martialR"
    NATURAL = "natural"


AmmunitionType = Literal[
    "arrow",
    "crossbowBolt",
    "energyCell",
    "firearmBullet",
    "slingBullet",
    "blowgunNeedle",
]


class Price(StrictModel):
    """Non-negative item price and denomination."""

    value: float = Field(default=0, ge=0, le=1_000_000_000)
    denomination: Literal["cp", "sp", "ep", "gp", "pp"] = "gp"


class EmbeddedItemBase(StrictModel):
    """Common fields accepted for all actor-owned Items."""

    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=20_000)
    quantity: int = Field(default=1, ge=0, le=1_000_000)
    weight: float = Field(default=0, ge=0, le=1_000_000)
    price: Price = Field(default_factory=Price)
    identified: bool = True
    attunement: Attunement = Attunement.NONE
    container_item_key: str | None = Field(
        default=None, pattern=r"^[a-z][a-z0-9_]{0,39}$"
    )
    source: str = Field(default="", max_length=500)
    icon: NpcItemIcon | None = None
    image: str | None = Field(
        default=None,
        pattern=r"^assets/[a-z][a-z0-9_-]*/[a-z0-9][a-z0-9_-]*/[^/]+\.(?:webp|png|jpg|jpeg)$",
    )
    activities: list[Activity] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def choose_one_image_source(self) -> "EmbeddedItemBase":
        if self.icon is not None and self.image is not None:
            raise ValueError(
                "Use either a catalog icon or an assets/<category>/<name>/ image"
            )
        return self

    @field_validator("activities")
    @classmethod
    def reject_duplicate_activity_keys(cls, values: list[Activity]) -> list[Activity]:
        """Logical activity keys must be unique within an Item request."""
        keys = [activity.key for activity in values]
        if len(keys) != len(set(keys)):
            raise ValueError("activity keys must be unique within an item")
        return values


class WeaponItem(EmbeddedItemBase):
    """Actor-owned weapon or natural weapon."""

    item_type: Literal["weapon"] = "weapon"
    category: WeaponCategory
    base_item: str | None = Field(default=None, max_length=100)
    equipped: bool = True
    properties: set[str] = Field(default_factory=set, max_length=30)
    ammunition_type: AmmunitionType | None = None


class EquipmentItem(EmbeddedItemBase):
    """Armor, shield, clothing, or other wearable equipment."""

    item_type: Literal["equipment"] = "equipment"
    equipment_type: EquipmentType
    equipped: bool = True
    armor_class: int | None = Field(default=None, ge=0, le=50)
    strength_requirement: int | None = Field(default=None, ge=1, le=30)


class ConsumableItem(EmbeddedItemBase):
    """Consumable with bounded uses per quantity."""

    item_type: Literal["consumable"] = "consumable"
    consumable_type: Literal[
        "ammo", "potion", "poison", "food", "scroll", "wand", "rod", "trinket", "other"
    ]
    uses_per_item: int | None = Field(default=None, ge=1, le=10_000)
    ammunition_type: AmmunitionType | None = None

    @model_validator(mode="after")
    def validate_ammunition(self) -> "ConsumableItem":
        if (self.consumable_type == "ammo") != (self.ammunition_type is not None):
            raise ValueError(
                "Ammunition requires its native type; other consumables forbid it"
            )
        return self


class ToolItem(EmbeddedItemBase):
    """Tool with its controlling ability and proficiency state."""

    item_type: Literal["tool"] = "tool"
    ability: Literal["str", "dex", "con", "int", "wis", "cha"]
    proficient: bool = False


class LootItem(EmbeddedItemBase):
    """Non-executable loot."""

    item_type: Literal["loot"] = "loot"


class ContainerItem(EmbeddedItemBase):
    """Inventory container with optional capacity."""

    item_type: Literal["container"] = "container"
    capacity_weight: float | None = Field(default=None, ge=0, le=1_000_000)


class FeatureItem(EmbeddedItemBase):
    """Monster feature such as Multiattack, Parry, or Amphibious."""

    item_type: Literal["feat"] = "feat"
    feature_type: Literal["monster", "background", "species", "class"] = "monster"
    requirements: str = Field(default="", max_length=500)


EmbeddedItem = Annotated[
    WeaponItem
    | EquipmentItem
    | ConsumableItem
    | ToolItem
    | LootItem
    | ContainerItem
    | FeatureItem,
    Field(discriminator="item_type"),
]

embedded_item_adapter: TypeAdapter[EmbeddedItem] = TypeAdapter(EmbeddedItem)


class EmbeddedItemCollection(StrictModel):
    """A validated item batch with request-local container references."""

    items: dict[str, EmbeddedItem] = Field(default_factory=dict, max_length=100)

    @field_validator("items")
    @classmethod
    def validate_item_keys(
        cls, values: dict[str, EmbeddedItem]
    ) -> dict[str, EmbeddedItem]:
        """Require safe logical keys for cross-item references."""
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
                    "item keys must use lowercase letters, numbers, and underscores"
                )
        return values

    @model_validator(mode="after")
    def validate_container_references(self) -> "EmbeddedItemCollection":
        """Container references must resolve locally and cannot target self."""
        for key, item in self.items.items():
            target = item.container_item_key
            if target is None:
                continue
            if target == key:
                raise ValueError("an item cannot contain itself")
            container = self.items.get(target)
            if container is None:
                raise ValueError(f"unknown container item key: {target}")
            if not isinstance(container, ContainerItem):
                raise PydanticCustomError(
                    "invalid_container_reference",
                    "item key does not identify a container: {target}",
                    {"target": target},
                )
        return self
