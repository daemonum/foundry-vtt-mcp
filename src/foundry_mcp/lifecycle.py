"""Typed Actor, Item and Effect lifecycle operations with exact preview binding."""

import json
import re
from copy import deepcopy
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, model_validator

from foundry_mcp.actor import CompleteNpcInput, StrictModel
from foundry_mcp.campaign import fingerprint
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.effects import ActiveEffectInput
from foundry_mcp.gameplay import encounters, response, verify_world
from foundry_mcp.gameplay_service import WRITE_LOCK
from foundry_mcp.items import EmbeddedItem
from foundry_mcp.library import document
from foundry_mcp.relay import DocumentType, RelayClient, RelayError
from foundry_mcp.spells import CustomSpellItem
from foundry_mcp.translation import (
    build_actor_source,
    build_effect_source,
    build_item_source,
    build_spell_source,
)
from foundry_mcp.verification import verify_authored_fields
from foundry_mcp.workflows import embedded_uuids

ActorUUID = Annotated[str, Field(pattern=r"^Actor\.[A-Za-z0-9]{16}$")]
ItemUUID = Annotated[
    str, Field(pattern=r"^(Actor\.[A-Za-z0-9]{16}\.)?Item\.[A-Za-z0-9]{16}$")
]
EntityUUID = Annotated[
    str,
    Field(
        pattern=r"^(Actor\.[A-Za-z0-9]{16}(\.Item\.[A-Za-z0-9]{16})?|Item\.[A-Za-z0-9]{16})(\.ActiveEffect\.[A-Za-z0-9]{16})?$"
    ),
]
FolderUUID = Annotated[str, Field(pattern=r"^Folder\.[A-Za-z0-9]{16}$")]
Name = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]


class Rename(StrictModel):
    action: Literal["rename"]
    uuid: EntityUUID
    name: Name


class Move(StrictModel):
    action: Literal["move"]
    uuid: EntityUUID
    folder_uuid: FolderUUID


class DuplicateActor(StrictModel):
    action: Literal["actor_duplicate"]
    uuid: ActorUUID
    name: Name
    folder_uuid: FolderUUID


class ArchiveActor(StrictModel):
    action: Literal["actor_archive"]
    uuid: ActorUUID
    archived: bool


class UpdateNpc(StrictModel):
    action: Literal["npc_update"]
    uuid: ActorUUID
    actor: CompleteNpcInput


class CharacterResource(StrictModel):
    label: str = Field(min_length=1, max_length=100)
    value: int = Field(ge=0, le=10_000)
    maximum: int = Field(ge=0, le=10_000)
    short_rest: bool = False
    long_rest: bool = False

    @model_validator(mode="after")
    def validate_value(self) -> "CharacterResource":
        if self.value > self.maximum:
            raise ValueError("Resource value exceeds its maximum")
        return self


class CreateCharacter(StrictModel):
    action: Literal["character_create", "character_update"]
    uuid: ActorUUID | None = None
    # Common creature statistics use the existing bounded authoring model.
    # NPC-only settings must remain at defaults and are never sent to a character.
    actor: CompleteNpcInput
    experience: int = Field(default=0, ge=0, le=1_000_000)
    inspiration: bool = False
    appearance: str = Field(default="", max_length=2000)
    resources: dict[Literal["primary", "secondary", "tertiary"], CharacterResource] = (
        Field(default_factory=dict)
    )


class WriteItem(StrictModel):
    action: Literal["item_create", "item_update"]
    actor_uuid: ActorUUID
    item_uuid: ItemUUID | None = None
    item: EmbeddedItem | CustomSpellItem
    container_uuid: ItemUUID | None = None


class CreateWorldItem(StrictModel):
    action: Literal["world_item_create"]
    folder_uuid: FolderUUID
    item: EmbeddedItem


class CopyItem(StrictModel):
    action: Literal["item_copy"]
    actor_uuid: ActorUUID
    source_uuid: Annotated[
        str,
        Field(
            pattern=r"^(?:(?:Actor\.[A-Za-z0-9]{16}\.)?Item\.[A-Za-z0-9]{16}|Compendium\.[A-Za-z0-9_.-]+\.Item\.[A-Za-z0-9]{16})$"
        ),
    ]
    name: Name


class WriteEffect(StrictModel):
    action: Literal["effect_create", "effect_update"]
    parent_uuid: EntityUUID
    effect_uuid: EntityUUID | None = None
    effect: ActiveEffectInput


class ToggleEffect(StrictModel):
    action: Literal["effect_toggle"]
    uuid: EntityUUID
    enabled: bool


class Delete(StrictModel):
    action: Literal["delete"]
    uuid: EntityUUID


Operation = Annotated[
    Rename
    | Move
    | DuplicateActor
    | ArchiveActor
    | UpdateNpc
    | CreateCharacter
    | CreateWorldItem
    | WriteItem
    | CopyItem
    | WriteEffect
    | ToggleEffect
    | Delete,
    Field(discriminator="action"),
]


class LifecycleRequest(StrictModel):
    operation: Operation


def kind(uuid: str) -> str:
    return uuid.split(".")[-2]


def copy_source(data: dict[str, Any]) -> dict[str, Any]:
    """Keep internal embedded IDs so activity/effect/container references survive."""

    def clean(value):
        if isinstance(value, list):
            return [clean(v) for v in value]
        if not isinstance(value, dict):
            return value
        out = {
            k: clean(v)
            for k, v in value.items()
            if k not in {"_stats", "ownership", "sort"}
        }
        if isinstance(out.get("flags"), dict):
            out["flags"].pop("foundry-rest-api", None)
            out["flags"].pop("foundry-mcp", None)
        return out

    result = clean(deepcopy(data))
    result.pop("_id", None)
    result.pop("folder", None)
    return result


def actor_update_source(actor: CompleteNpcInput) -> dict[str, Any]:
    """Only explicitly supplied groups are updated; other groups stay untouched."""
    source = build_actor_source(actor)
    source["system"]["attributes"]["ac"].setdefault("override", None)
    source["system"]["attributes"]["ac"].setdefault("formulas", [])
    paths = {
        "name": ["name", "prototypeToken.name"],
        "folder_uuid": ["folder"],
        "creature_type": ["system.details.type.value"],
        "creature_subtype": ["system.details.type.subtype"],
        "size": ["system.traits.size"],
        "alignment": ["system.details.alignment"],
        "biography": ["system.details.biography.value"],
        "source": ["system.source"],
        "challenge_rating": ["system.details.cr"],
        "armor_class": ["system.attributes.ac"],
        "hit_points": ["system.attributes.hp"],
        "movement": ["system.attributes.movement"],
        "senses": ["system.attributes.senses"],
        "skills": ["system.skills"],
        "defenses": [f"system.traits.{p}" for p in ("dv", "dr", "di", "ci")],
        "languages": ["system.traits.languages.value"],
        "custom_languages": ["system.traits.languages.custom"],
        "spellcasting_ability": ["system.attributes.spellcasting"],
        "spell_slots": ["system.spells"],
        "resources": ["system.resources"],
        "currency": ["system.currency"],
        "token": ["prototypeToken"],
    }
    # Saves and ability scores share native objects but have separate authority.
    paths["abilities"] = [
        f"system.abilities.{a}.value" for a in source["system"]["abilities"]
    ]
    paths["saving_throws"] = []
    for ability, save in actor.saving_throws.items():
        source["system"]["abilities"][ability.value]["save"] = {
            "roll": {"bonus": str(save.bonus) if save.bonus else ""}
        }
        paths["saving_throws"].extend(
            [
                f"system.abilities.{ability.value}.proficient",
                f"system.abilities.{ability.value}.save",
            ]
        )
    result: dict[str, Any] = {}
    for field in actor.model_fields_set:
        for path in paths.get(field, []):
            keys = path.split(".")
            value: Any = source
            for key in keys:
                value = value.get(key) if isinstance(value, dict) else None
            if value is None:
                raise ValueError(f"Cannot clear {field} through an Actor group update")
            target = result
            for key in keys[:-1]:
                target = target.setdefault(key, {})
            target[keys[-1]] = value
    return result


async def preview(
    request: LifecycleRequest, client: str, relay: RelayClient, settings: Settings
) -> dict[str, Any]:
    await verify_world(relay, settings, client)
    op = request.operation
    dependencies: dict[str, Any] = {}

    async def read(uuid):
        if uuid not in dependencies:
            dependencies[uuid] = await document(relay, client, uuid)
        return dependencies[uuid]

    async def folder(uuid, document_type):
        value = await read(uuid)
        if value.get("type") != document_type:
            raise ValueError("Destination folder type mismatch")
        return uuid.split(".")[-1]

    async def unique(name, document_type, except_uuid=None):
        matches = await relay.search_entities(
            query=name,
            document_type=DocumentType(document_type),
            exclude_compendiums=True,
            limit=100,
            client_id=client,
        )
        if len(matches) == 100:
            raise ValueError("Collision search truncated")
        dependencies["name_search"] = [m.model_dump(mode="json") for m in matches]
        if any(
            m.name.strip().casefold() == name.strip().casefold()
            and m.uuid != except_uuid
            for m in matches
        ):
            raise ValueError("Exact document name already exists")

    target = getattr(op, "uuid", None)
    before = await read(target) if target else {}
    changes: dict[str, Any] = {}
    parent = None
    create_kind = None
    affected = [target] if target else []
    warnings = []
    if isinstance(op, Rename):
        changes = {"name": op.name}
        if len(op.uuid.split(".")) == 2:
            await unique(op.name, kind(op.uuid), op.uuid)
        else:
            parent = op.uuid.rsplit(".", 2)[0]
            siblings = (await read(parent)).get(
                "items" if kind(op.uuid) == "Item" else "effects", []
            )
            if any(
                s["name"].casefold() == op.name.casefold()
                and s["_id"] != op.uuid.split(".")[-1]
                for s in siblings
            ):
                raise ValueError("Embedded name collision")
    elif isinstance(op, Move):
        if len(op.uuid.split(".")) != 2:
            raise ValueError("Only world Actors and Items have folders")
        changes = {"folder": await folder(op.folder_uuid, kind(op.uuid))}
    elif isinstance(op, DuplicateActor):
        if before.get("type") not in {"npc", "character"}:
            raise ValueError("Supported Actor type required")
        await unique(op.name, "Actor")
        changes = copy_source(before)
        changes.update(name=op.name, folder=await folder(op.folder_uuid, "Actor"))
        changes.setdefault("prototypeToken", {})["name"] = op.name
        changes["ownership"] = {"default": 0}
        create_kind = "Actor"
        target = None
        warnings.append(
            "New Actor identity; embedded IDs stay local to the copy to preserve internal references. Ownership resets to private."
        )
    elif isinstance(op, ArchiveActor):
        changes = {"flags": {"foundry-mcp": {"archived": op.archived}}}
        warnings.append(
            "Archive is a reversible MCP marker, not a native Foundry archive or visibility change."
        )
    elif isinstance(op, UpdateNpc):
        if before.get("type") != "npc":
            raise ValueError("NPC update requires an NPC")
        await unique(op.actor.name, "Actor", op.uuid)
        changes = actor_update_source(op.actor)
        if op.actor.folder_uuid:
            await folder(op.actor.folder_uuid, "Actor")
    elif isinstance(op, CreateCharacter):
        a = op.actor
        if op.action == "character_create" and op.uuid is not None:
            raise ValueError("Character creation cannot select an existing UUID")
        if op.action == "character_update" and (
            op.uuid is None or before.get("type") != "character"
        ):
            raise ValueError("Character update requires an existing character UUID")
        if (
            a.challenge_rating
            or a.experience_override is not None
            or any(a.resources.model_dump().values())
            or a.source is not None
            or a.hit_points.formula
            or a.creature_type.value != "humanoid"
            or a.creature_subtype
        ):
            raise ValueError(
                "Character writes forbid NPC-only CR, XP override, legendary/lair resources, source, hit-dice formula and creature type/subtype overrides; use character experience and native class/species Items"
            )
        if not a.folder_uuid:
            raise ValueError("Character creation requires an explicit Actor folder")
        await unique(a.name, "Actor", op.uuid)
        await folder(a.folder_uuid, "Actor")
        changes = build_actor_source(a)
        if op.action == "character_update":
            changes["system"]["attributes"]["ac"].setdefault("override", None)
            changes["system"]["attributes"]["ac"].setdefault("formulas", [])
        changes["type"] = "character"
        changes["system"]["details"].pop("cr", None)
        changes["system"]["details"].pop("type", None)
        changes["system"]["resources"] = {
            key: {
                "label": value.label,
                "value": value.value,
                "max": value.maximum,
                "sr": value.short_rest,
                "lr": value.long_rest,
            }
            for key, value in op.resources.items()
        }
        changes["system"]["attributes"]["hp"].pop("formula", None)
        changes["system"]["details"].update(
            xp={"value": op.experience}, appearance=op.appearance
        )
        changes["system"]["attributes"]["inspiration"] = op.inspiration
        changes["prototypeToken"]["actorLink"] = True
        if "disposition" not in a.token.model_fields_set:
            changes["prototypeToken"]["disposition"] = 1
        if "vision_enabled" not in a.token.model_fields_set:
            changes["prototypeToken"]["sight"]["enabled"] = True
        if op.action == "character_create":
            if (
                changes["prototypeToken"]["disposition"] != 1
                or not changes["prototypeToken"]["sight"]["enabled"]
                or ("linked" in a.token.model_fields_set and not a.token.linked)
            ):
                raise ValueError(
                    "Native character creation requires friendly, linked, vision-enabled tokens; use the existing token update after creation for alternatives"
                )
            changes["ownership"] = {"default": 0}
            create_kind = "Actor"
        warnings.append(
            "Character statistics are created without running advancement dialogs. Class/species/background Items must be added explicitly from verified native sources."
        )
    elif isinstance(op, CreateWorldItem):
        await unique(op.item.name, "Item")
        changes = build_item_source(op.item)
        changes["folder"] = await folder(op.folder_uuid, "Item")
        create_kind = "Item"
    elif isinstance(op, (WriteItem, CopyItem)):
        parent = op.actor_uuid
        actor = await read(parent)
        if actor.get("type") not in {"npc", "character"}:
            raise ValueError("Supported parent Actor required")
        if isinstance(op, CopyItem):
            source = await read(op.source_uuid)
            if source.get("type") not in {
                "weapon",
                "equipment",
                "consumable",
                "tool",
                "loot",
                "container",
                "spell",
                "feat",
                "class",
                "subclass",
                "race",
                "background",
            }:
                raise ValueError("Unsupported Item source type")
            changes = copy_source(source)
            changes["name"] = op.name
            changes.setdefault("system", {}).pop("container", None)
            warnings.append(
                "Copied Item keeps embedded activity/effect IDs; its old container assignment is cleared."
            )
        else:
            changes = (
                build_spell_source(op.item)
                if isinstance(op.item, CustomSpellItem)
                else build_item_source(op.item)
            )
            if op.item.container_item_key:
                raise ValueError(
                    "Lifecycle Item writes use container_uuid, not batch-local keys"
                )
            if op.container_uuid:
                if (
                    not op.container_uuid.startswith(parent + ".Item.")
                    or (await read(op.container_uuid)).get("type") != "container"
                ):
                    raise ValueError("Container must belong to this Actor")
                if op.container_uuid == op.item_uuid:
                    raise ValueError("Item cannot contain itself")
                # Containers with existing descendants require a separate inspected move.
                if op.item.item_type == "container":
                    raise ValueError("Nested container moves are not supported")
                changes["system"]["container"] = op.container_uuid.split(".")[-1]
            if op.action == "item_update":
                if not op.item_uuid or not op.item_uuid.startswith(parent + ".Item."):
                    raise ValueError("Exact Item belonging to the Actor required")
                target = op.item_uuid
                before = await read(target)
                if before.get("type") != changes["type"]:
                    raise ValueError("Item type conversion is forbidden")
            elif op.item_uuid:
                raise ValueError("Creation cannot select an existing Item UUID")
        if any(
            i["name"].casefold() == changes["name"].casefold()
            and f"{parent}.Item.{i['_id']}" != target
            for i in actor.get("items", [])
        ):
            raise ValueError("Embedded Item name collision")
        if target is None:
            if len(actor.get("items", [])) >= 100:
                raise ValueError("Actor exceeds 100 Items")
            create_kind = "Item"
    elif isinstance(op, WriteEffect):
        parent = op.parent_uuid
        if kind(parent) not in {"Actor", "Item"}:
            raise ValueError("Effect parent must be an Actor or Item")
        source = await read(parent)
        if op.effect.scope.value != ("actor" if kind(parent) == "Actor" else "item"):
            raise ValueError("Effect scope must match its parent")
        changes = build_effect_source(op.effect)
        if op.action == "effect_update":
            if not op.effect_uuid or not op.effect_uuid.startswith(
                parent + ".ActiveEffect."
            ):
                raise ValueError("Exact parent-owned Effect required")
            target = op.effect_uuid
            before = await read(target)
        else:
            if op.effect_uuid:
                raise ValueError("New effects cannot select an existing UUID")
            if len(source.get("effects", [])) >= 100:
                raise ValueError("Effect limit exceeded")
            create_kind = "ActiveEffect"
        if any(
            e["name"].casefold() == changes["name"].casefold()
            and f"{parent}.ActiveEffect.{e['_id']}" != target
            for e in source.get("effects", [])
        ):
            raise ValueError("Effect name collision")
    elif isinstance(op, ToggleEffect):
        if kind(op.uuid) != "ActiveEffect":
            raise ValueError("Toggle requires an exact ActiveEffect")
        changes = {"disabled": not op.enabled}
    elif isinstance(op, Delete):
        affected = [op.uuid, *embedded_uuids(op.uuid, before)]
        if kind(op.uuid) == "Actor":
            roster = await encounters(client, relay, settings)
            dependencies["encounters"] = roster.model_dump(mode="json")
            if any(
                c.actor_uuid == op.uuid for e in roster.encounters for c in e.combatants
            ):
                raise ValueError(
                    "Remove Actor combatants through approved encounter tools first"
                )
            scenes = await relay.search_entities(
                document_type=DocumentType.SCENE,
                exclude_compendiums=True,
                limit=100,
                client_id=client,
            )
            if len(scenes) == 100:
                raise ValueError("Scene scan truncated; Actor deletion refused")
            dependencies["scene_roster"] = [s.uuid for s in scenes]
            for scene in scenes:
                data = await read(scene.uuid)
                if any(
                    t.get("actorId") == op.uuid.split(".")[-1]
                    for t in data.get("tokens", [])
                ):
                    raise ValueError(
                        "Remove Actor tokens through exact approved previews first"
                    )
        if kind(op.uuid) == "Item" and len(op.uuid.split(".")) == 4:
            parent = op.uuid.rsplit(".", 2)[0]
            actor = await read(parent)
            if any(
                i.get("system", {}).get("container") == before["_id"]
                for i in actor.get("items", [])
            ):
                raise ValueError("Empty the container before deletion")
        warnings.append(
            "Permanent deletion requires explicit approval of every affected UUID."
        )
    if target:
        affected = (
            [target, *embedded_uuids(target, before)]
            if isinstance(op, Delete)
            else [target]
        )
    result = {
        "operation": request.model_dump(mode="json"),
        "world_id": settings.foundry_local_asset_world_id,
        "client_id": client,
        "target_uuid": target,
        "parent_uuid": parent,
        "create_kind": create_kind,
        "before": before,
        "changes": changes,
        "dependencies": dependencies,
        "affected_uuids": affected,
        "warnings": warnings,
    }
    if len(json.dumps(result).encode()) > 1_048_576:
        raise ValueError("Lifecycle preview exceeds 1 MiB")
    return {**result, "sha256": fingerprint(result)}


async def apply(
    request: LifecycleRequest,
    expected: str,
    client: str,
    relay: RelayClient,
    settings: Settings,
) -> dict[str, Any]:
    async with WRITE_LOCK:
        p = await preview(request, client, relay, settings)
        if p["sha256"] != expected:
            raise ValueError("Preview changed; no write performed")
        target = p["target_uuid"]
        parent = p["parent_uuid"]
        create_kind = p["create_kind"]
        changes = p["changes"]
        try:
            if create_kind:
                if parent:
                    collection = "items" if create_kind == "Item" else "effects"
                    old = p["dependencies"][parent]
                    old_ids = {i["_id"] for i in old.get(collection, [])}
                    response(
                        await relay._put_json(
                            "/update",
                            {"data": {collection: [changes]}},
                            {"uuid": parent, "clientId": client},
                        ),
                        "update-result",
                    )
                    after = await document(relay, client, parent)
                    added = [
                        i for i in after.get(collection, []) if i["_id"] not in old_ids
                    ]
                    if len(added) != 1:
                        raise RelayError("Creation did not produce one child")
                    target = parent + "." + create_kind + "." + added[0]["_id"]
                    actual = added[0]
                    for prior in old.get(collection, []):
                        current = next(
                            (
                                i
                                for i in after.get(collection, [])
                                if i["_id"] == prior["_id"]
                            ),
                            None,
                        )
                        if verify_authored_fields(prior, current):
                            raise RelayError("Existing sibling changed")
                else:
                    value = response(
                        await relay._post_json(
                            "/create",
                            {
                                "entityType": create_kind,
                                "data": changes,
                                "folder": changes.get("folder"),
                            },
                            {"clientId": client},
                        ),
                        "create-result",
                    )
                    target = value.get("uuid")
                    if not isinstance(target, str) or not re.fullmatch(
                        create_kind + r"\.[A-Za-z0-9]{16}", target
                    ):
                        raise RelayError("Invalid new identity")
                    actual = await document(relay, client, target)
            elif isinstance(request.operation, Delete):
                response(
                    await relay._delete_json(
                        "/delete", {"uuid": target, "clientId": client}
                    ),
                    "delete-result",
                )
                if parent:
                    after = await document(relay, client, parent)
                    collection = "items" if kind(target) == "Item" else "effects"
                    if any(
                        i["_id"] == target.split(".")[-1]
                        for i in after.get(collection, [])
                    ):
                        raise RelayError("Deleted child remains")
                elif len(target.split(".")) > 2:
                    owner = target.rsplit(".", 2)[0]
                    after = await document(relay, client, owner)
                    if any(
                        i["_id"] == target.split(".")[-1]
                        for i in after.get("effects", [])
                    ):
                        raise RelayError("Deleted effect remains")
                else:
                    found = await relay.search_entities(
                        query=p["before"]["name"],
                        document_type=DocumentType(kind(target)),
                        exclude_compendiums=True,
                        limit=100,
                        client_id=client,
                    )
                    if len(found) == 100 or any(i.uuid == target for i in found):
                        raise RelayError("Deletion discovery did not verify")
                return {
                    "status": "deleted",
                    "verified": True,
                    "uuid": target,
                    "affected_uuids": p["affected_uuids"],
                }
            else:
                payload = deepcopy(changes)
                expected_activities = changes.get("system", {}).get("activities")
                previous_activities = (
                    p["before"].get("system", {}).get("activities", {})
                )
                removed_activities = (
                    set(previous_activities) - set(expected_activities)
                    if expected_activities is not None
                    else set()
                )
                for activity_id in removed_activities:
                    if not re.fullmatch(r"[A-Za-z0-9]{16}", activity_id):
                        raise ValueError("Invalid stored activity identity")
                    payload["system"]["activities"]["-=" + activity_id] = None
                if not removed_activities and not verify_authored_fields(
                    changes, p["before"]
                ):
                    return {"status": "unchanged", "verified": True, "uuid": target}
                response(
                    await relay._put_json(
                        "/update",
                        {"data": payload},
                        {"uuid": target, "clientId": client},
                    ),
                    "update-result",
                )
                actual = await document(relay, client, target)
            mismatches = verify_authored_fields(changes, actual)
            expected_activities = changes.get("system", {}).get("activities")
            if expected_activities is not None and set(expected_activities) != set(
                actual.get("system", {}).get("activities", {})
            ):
                mismatches.append("system.activities: identities differ")
            return {
                "status": "partial"
                if mismatches
                else "created"
                if create_kind
                else "updated",
                "verified": not mismatches,
                "uuid": target,
                "mismatches": mismatches,
            }
        except Exception:  # noqa: BLE001 - any failure after a write must report uncertainty
            return {
                "status": "partial",
                "verified": False,
                "uuid": target,
                "parent_uuid": parent,
                "warning": "Write or readback uncertain; inspect exact targets before any retry.",
            }


def register_lifecycle_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_lifecycle(
        request: LifecycleRequest, client_id: str
    ) -> dict[str, Any]:
        """Preview a typed Actor/Item/Effect lifecycle change and every deletion UUID. No writes."""
        settings = get_settings()
        try:
            return await preview(request, client_id, RelayClient(settings), settings)
        except (ValueError, RelayError) as error:
            raise ToolError(str(error)) from None

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, idempotentHint=False))
    async def apply_foundry_lifecycle(
        request: LifecycleRequest, expected_sha256: str, client_id: str
    ) -> dict[str, Any]:
        """Apply an exact approved lifecycle preview and verify. Deletion requires explicit approval of its full UUID inventory. Never replay partial results."""
        settings = get_settings()
        try:
            return await apply(
                request, expected_sha256, client_id, RelayClient(settings), settings
            )
        except (ValueError, RelayError) as error:
            raise ToolError(str(error)) from None
