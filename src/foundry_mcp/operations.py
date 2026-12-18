"""Safe orchestration and structured results for complete NPC creation."""

import asyncio
from enum import StrEnum
from typing import Any, Protocol

from pydantic import Field

from foundry_mcp.actor import StrictModel
from foundry_mcp.authoring import CompleteNpcAuthoringRequest
from foundry_mcp.spells import CopySpellRequest
from foundry_mcp.translation import assemble_actor_create_source
from foundry_mcp.verification import verify_authored_fields


class OperationStatus(StrEnum):
    """Top-level status values returned by an authoring operation."""

    CREATED = "created"
    UNCHANGED = "unchanged"
    PARTIAL = "partial"
    REJECTED = "rejected"


class OperationTarget(StrictModel):
    """Identity of the world Actor affected by an operation."""

    uuid: str
    id: str
    name: str
    document_type: str = "Actor"


class VerificationResult(StrictModel):
    """Read-back verification summary."""

    passed: bool
    content_compared: bool = True
    expected_item_count: int | None = Field(default=None, ge=0)
    actual_item_count: int = Field(ge=0)
    expected_effect_count: int | None = Field(default=None, ge=0)
    actual_effect_count: int = Field(ge=0)
    mismatches: list[str] = Field(default_factory=list)


class CompleteNpcOperationResult(StrictModel):
    """Structured report for a complete NPC creation attempt."""

    operation_id: str
    idempotency_key: str
    status: OperationStatus
    target: OperationTarget
    created: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    verification: VerificationResult


class ExistingActor(Protocol):
    """Minimum Actor search result needed by orchestration."""

    uuid: str
    id: str
    name: str


class ReadEntity(Protocol):
    """Minimum entity result needed for spell copying and verification."""

    uuid: str
    data: Any


class CompleteNpcGateway(Protocol):
    """Narrow relay operations consumed by the orchestration layer."""

    async def find_exact_world_npc(
        self, name: str, client_id: str | None = None
    ) -> ExistingActor | None: ...

    async def ensure_actor_folder(
        self, folder_uuid: str, client_id: str | None = None
    ) -> None: ...

    async def get_entity(
        self, uuid: str, client_id: str | None = None
    ) -> ReadEntity: ...

    async def create_actor_source(
        self, data: dict[str, Any], client_id: str | None = None
    ) -> ReadEntity: ...

    async def update_actor_folder(
        self,
        actor_uuid: str,
        folder_id: str,
        client_id: str | None = None,
    ) -> None: ...

    async def update_item_container(
        self,
        item_uuid: str,
        container_id: str,
        client_id: str | None = None,
    ) -> None: ...


def _entity_data(entity: ReadEntity) -> dict[str, Any]:
    """Convert a Pydantic entity or mapping into ordinary source data."""
    if hasattr(entity.data, "model_dump"):
        return entity.data.model_dump(by_alias=True)
    if isinstance(entity.data, dict):
        return entity.data
    raise ValueError("The relay returned an unsupported entity data shape.")


def _effect_signatures(effects: Any) -> list[tuple[Any, ...]]:
    """Reduce Active Effects to the authored fields that must survive a write."""
    if not isinstance(effects, list):
        return []
    signatures: list[tuple[Any, ...]] = []
    for effect in effects:
        if not isinstance(effect, dict):
            continue
        system = effect.get("system", {})
        changes = system.get("changes", []) if isinstance(system, dict) else []
        change_signatures = []
        if isinstance(changes, list):
            change_signatures = [
                (
                    change.get("key"),
                    change.get("type"),
                    change.get("value"),
                )
                for change in changes
                if isinstance(change, dict)
            ]
        signatures.append(
            (
                effect.get("name"),
                effect.get("transfer", False),
                tuple(change_signatures),
            )
        )
    return signatures


async def create_complete_npc(
    gateway: CompleteNpcGateway,
    request: CompleteNpcAuthoringRequest,
    client_id: str | None = None,
) -> CompleteNpcOperationResult:
    """Validate dependencies, create once, and verify the complete Actor."""
    existing = await gateway.find_exact_world_npc(request.actor.name, client_id)
    if existing is not None:
        read_back = await gateway.get_entity(existing.uuid, client_id)
        data = _entity_data(read_back)
        items = data.get("items", [])
        effects = data.get("effects", [])
        return CompleteNpcOperationResult(
            operation_id=f"existing:{existing.id}",
            idempotency_key=request.idempotency_key,
            status=OperationStatus.UNCHANGED,
            target=OperationTarget(
                uuid=existing.uuid, id=existing.id, name=existing.name
            ),
            skipped=[existing.uuid],
            warnings=[
                "exact case-insensitive world Actor name already exists",
                "existing Actor content was not compared with the requested NPC",
            ],
            verification=VerificationResult(
                passed=True,
                content_compared=False,
                actual_item_count=len(items),
                actual_effect_count=len(effects),
            ),
        )

    if request.actor.folder_uuid:
        await gateway.ensure_actor_folder(request.actor.folder_uuid, client_id)

    copied_spells = [
        (key, spell)
        for key, spell in request.spells.items()
        if isinstance(spell, CopySpellRequest)
    ]
    source_entities = await asyncio.gather(
        *(
            gateway.get_entity(spell.source_uuid, client_id)
            for _, spell in copied_spells
        )
    )
    copied_sources: dict[str, dict[str, Any]] = {}
    for (key, spell), source_entity in zip(copied_spells, source_entities, strict=True):
        source = _entity_data(source_entity)
        if source.get("type") != "spell":
            raise ValueError(f"copy source is not a spell Item: {spell.source_uuid}")
        copied_sources[key] = source

    actor_source = assemble_actor_create_source(request, copied_sources)
    created = await gateway.create_actor_source(actor_source, client_id)
    updated: list[str] = []
    if request.actor.folder_uuid:
        folder_id = request.actor.folder_uuid.removeprefix("Folder.")
        await gateway.update_actor_folder(created.uuid, folder_id, client_id)
        updated.append(created.uuid)
    read_back = await gateway.get_entity(created.uuid, client_id)
    actual = _entity_data(read_back)
    actual_items = actual.get("items", [])
    mismatches: list[str] = []
    container_links = {
        key: item.container_item_key
        for key, item in request.inventory.items.items()
        if item.container_item_key is not None
    }
    if container_links:
        actual_by_identity: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for item in actual_items:
            if not isinstance(item, dict):
                continue
            identity = (
                str(item.get("name", "")).casefold(),
                str(item.get("type", "")),
            )
            actual_by_identity.setdefault(identity, []).append(item)

        resolved: dict[str, dict[str, Any]] = {}
        for key, requested_item in request.inventory.items.items():
            identity = (requested_item.name.casefold(), requested_item.item_type)
            candidates = actual_by_identity.get(identity, [])
            if len(candidates) != 1:
                raise ValueError(
                    f"cannot uniquely resolve created Item for container linking: {key}"
                )
            resolved[key] = candidates[0]

        for item_key, container_key in container_links.items():
            assert container_key is not None
            item_id = str(resolved[item_key].get("_id", ""))
            container_id = str(resolved[container_key].get("_id", ""))
            item_uuid = f"{created.uuid}.Item.{item_id}"
            await gateway.update_item_container(item_uuid, container_id, client_id)
            updated.append(item_uuid)

        read_back = await gateway.get_entity(created.uuid, client_id)
        actual = _entity_data(read_back)
        final_items = {
            str(item.get("_id")): item
            for item in actual.get("items", [])
            if isinstance(item, dict)
        }
        for item_key, container_key in container_links.items():
            assert container_key is not None
            item_id = str(resolved[item_key].get("_id", ""))
            container_id = str(resolved[container_key].get("_id", ""))
            system = final_items.get(item_id, {}).get("system", {})
            if not isinstance(system, dict) or system.get("container") != container_id:
                mismatches.append(f"container relationship did not verify: {item_key}")

    actual_items = actual.get("items", [])
    actual_effects = actual.get("effects", [])
    expected_items = actor_source.get("items", [])
    expected_effects = actor_source.get("effects", [])
    if len(actual_items) != len(expected_items):
        mismatches.append("embedded Item count did not match after read-back")
    if len(actual_effects) != len(expected_effects):
        mismatches.append("Actor effect count did not match after read-back")
    if _effect_signatures(actual_effects) != _effect_signatures(expected_effects):
        mismatches.append("Actor effects did not match after read-back")
    actual_items_by_identity: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in actual_items:
        if not isinstance(item, dict):
            continue
        identity = (str(item.get("name", "")).casefold(), str(item.get("type", "")))
        actual_items_by_identity.setdefault(identity, []).append(item)
    for expected_item in expected_items:
        if not isinstance(expected_item, dict):
            continue
        identity = (
            str(expected_item.get("name", "")).casefold(),
            str(expected_item.get("type", "")),
        )
        candidates = actual_items_by_identity.get(identity, [])
        if len(candidates) != 1:
            mismatches.append(
                f"embedded Item identity did not match read-back: "
                f"{expected_item.get('name', '')}"
            )
            continue
        expected_item_system = expected_item.get("system", {})
        actual_item_system = candidates[0].get("system", {})
        if "img" in expected_item and expected_item["img"] != candidates[0].get("img"):
            mismatches.append(
                f"embedded Item image did not match read-back: "
                f"{expected_item.get('name', '')}"
            )
        expected_activities = (
            expected_item_system.get("activities", {})
            if isinstance(expected_item_system, dict)
            else {}
        )
        actual_activities = (
            actual_item_system.get("activities", {})
            if isinstance(actual_item_system, dict)
            else {}
        )
        if not isinstance(expected_activities, dict) or not isinstance(
            actual_activities, dict
        ):
            mismatches.append(
                f"embedded Item activities did not match read-back: "
                f"{expected_item.get('name', '')}"
            )
            continue
        expected_activity_types = {
            activity_id: activity.get("type")
            for activity_id, activity in expected_activities.items()
            if isinstance(activity, dict)
        }
        actual_activity_types = {
            activity_id: activity.get("type")
            for activity_id, activity in actual_activities.items()
            if isinstance(activity, dict)
        }
        if actual_activity_types != expected_activity_types:
            mismatches.append(
                f"embedded Item activities did not match read-back: "
                f"{expected_item.get('name', '')}"
            )
        if _effect_signatures(candidates[0].get("effects", [])) != _effect_signatures(
            expected_item.get("effects", [])
        ):
            mismatches.append(
                f"embedded Item effects did not match read-back: "
                f"{expected_item.get('name', '')}"
            )
    # Check all persisted Actor fields, not only counts, skills and Armor Class.
    # The shared subset comparator accepts extra native defaults but never drops
    # requested values from the verification contract.
    actor_expected = {
        key: value
        for key, value in actor_source.items()
        if key not in ("items", "effects", "flags")
    }
    mismatches.extend(
        "Actor field did not match read-back: " + path
        for path in verify_authored_fields(actor_expected, actual)
    )
    if not mismatches:
        for expected_item in expected_items:
            identity = (expected_item["name"].casefold(), expected_item["type"])
            actual_item = actual_items_by_identity[identity][0]
            mismatches.extend(
                f"embedded Item field did not match read-back: {expected_item['name']}: {path}"
                for path in verify_authored_fields(expected_item, actual_item)
            )
        mismatches.extend(
            "Actor effect field did not match read-back: " + path
            for path in verify_authored_fields(expected_effects, actual_effects)
        )

    created_data = _entity_data(created)
    actor_id = str(created_data.get("_id", created.uuid.rsplit(".", 1)[-1]))
    return CompleteNpcOperationResult(
        operation_id=f"create:{actor_id}",
        idempotency_key=request.idempotency_key,
        status=OperationStatus.CREATED if not mismatches else OperationStatus.PARTIAL,
        target=OperationTarget(
            uuid=created.uuid,
            id=actor_id,
            name=str(created_data.get("name", request.actor.name)),
        ),
        created=[created.uuid],
        updated=updated,
        verification=VerificationResult(
            passed=not mismatches,
            expected_item_count=len(expected_items),
            actual_item_count=len(actual_items),
            expected_effect_count=len(expected_effects),
            actual_effect_count=len(actual_effects),
            mismatches=mismatches,
        ),
    )
