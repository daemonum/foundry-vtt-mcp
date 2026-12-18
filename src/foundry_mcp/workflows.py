"""Bounded, checkpointed complete-NPC workflows over existing authoring operations."""

import asyncio
from typing import Any

import httpx
import psycopg
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.artwork import ArtworkRequest, PrototypeTokenPatch, merge, plan_artwork
from foundry_mcp.authoring import CompleteNpcAuthoringRequest
from foundry_mcp.campaign import fingerprint
from foundry_mcp.canvas import verify_canvas_fields
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.gameplay import response, verify_world
from foundry_mcp.operations import create_complete_npc
from foundry_mcp.relay import RelayClient
from foundry_mcp.scene import (
    TokenPlacementRequest,
    plan_token_placement,
    summarize_scene,
)
from foundry_mcp.spells import CopySpellRequest
from foundry_mcp.translation import assemble_actor_create_source
from foundry_mcp.workflow_store import WorkflowStore


class Placement(StrictModel):
    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9]{16}$")
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    hidden: bool = False
    linked: bool = False


class NpcWorkflowItem(StrictModel):
    npc: CompleteNpcAuthoringRequest
    portrait: str | None = None
    prototype_token: PrototypeTokenPatch | None = None
    placements: list[Placement] = Field(default_factory=list, max_length=20)

    def artwork(self, actor_uuid: str) -> ArtworkRequest:
        """Omit absent patches; explicit nulls are forbidden by artwork policy."""
        return ArtworkRequest.model_validate(
            {
                "actor_uuid": actor_uuid,
                **{
                    key: value
                    for key, value in {
                        "portrait": self.portrait,
                        "prototype_token": self.prototype_token,
                    }.items()
                    if value is not None
                },
            }
        )


class WorkflowRequest(StrictModel):
    idempotency_key: str = Field(
        min_length=8, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]+$"
    )
    items: list[NpcWorkflowItem] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def unique(self) -> "WorkflowRequest":
        if len({i.npc.actor.name.casefold() for i in self.items}) != len(self.items):
            raise ValueError("Batch Actor names must be unique")
        if sum(1 + len(i.placements) for i in self.items) > 100:
            raise ValueError("Workflow exceeds 100 creation steps")
        if len(self.model_dump_json().encode()) > 1_048_576:
            raise ValueError("Workflow exceeds 1 MiB")
        return self


def store(settings: Settings) -> WorkflowStore:
    if not settings.foundry_workflow_database_url:
        raise ValueError("Durable workflows require a configured PostgreSQL connection")
    return WorkflowStore(settings.foundry_workflow_database_url.get_secret_value())


def scope(settings: Settings, client: str) -> str:
    if not settings.foundry_local_asset_world_id:
        raise ValueError("Exact configured world required")
    return settings.foundry_local_asset_world_id + ":" + client


async def read(relay: RelayClient, client: str, uuid: str) -> dict[str, Any]:
    value = response(
        await relay._get_json("/get", {"clientId": client, "uuid": uuid}),
        "entity-result",
    )
    data = value.get("data")
    if value.get("uuid") != uuid or not isinstance(data, dict):
        raise ValueError("Workflow target readback failed")
    return data


def embedded_uuids(uuid: str, data: dict[str, Any]) -> list[str]:
    children = []
    for field, kind in (("items", "Item"), ("effects", "ActiveEffect")):
        for child in data.get(field, []):
            if isinstance(child, dict) and child.get("_id"):
                child_uuid = uuid + "." + kind + "." + child["_id"]
                children.append(child_uuid)
                children.extend(embedded_uuids(child_uuid, child))
    return children


def digest(data: Any) -> str:
    # Ignore volatile provenance timestamps only; compare user-visible state.
    def clean(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: clean(x) for k, x in v.items() if k != "_stats"}
        if isinstance(v, list):
            return [clean(x) for x in v]
        return v

    return fingerprint(clean(data))


async def preview(
    request: WorkflowRequest, client: str, relay: RelayClient, settings: Settings
) -> dict[str, Any]:
    await verify_world(relay, settings, client)
    dependencies: dict[str, str] = {}
    plans = []
    asset_hashes: dict[str, str] = {}
    for item in request.items:
        npc = item.npc
        if await relay.find_exact_world_npc(npc.actor.name, client):
            raise ValueError("Workflow requires new unique Actor names")
        if npc.actor.folder_uuid:
            await relay.ensure_actor_folder(npc.actor.folder_uuid, client)
            dependencies[npc.actor.folder_uuid] = digest(
                await read(relay, client, npc.actor.folder_uuid)
            )
        spells = {}
        for key, spell in npc.spells.items():
            if isinstance(spell, CopySpellRequest):
                data = await read(relay, client, spell.source_uuid)
                if data.get("type") != "spell":
                    raise ValueError("Compendium dependency must be a spell")
                dependencies[spell.source_uuid] = digest(data)
                spells[key] = data
        source = assemble_actor_create_source(npc, spells)
        if item.portrait is not None or item.prototype_token is not None:
            from foundry_mcp.server import _check_artwork_paths, _local_assets

            art = plan_artwork(
                item.artwork("Actor." + "p" * 16),
                source,
            )
            assets = await _local_assets(settings, client)
            await asyncio.to_thread(_check_artwork_paths, assets, art.asset_paths)
            for path in art.asset_paths:
                if "*" in path:
                    raise ValueError(
                        "Workflow artwork requires exact files, not random patterns"
                    )
                info = await asyncio.to_thread(
                    assets.inspect, path.removeprefix("assets/")
                )
                asset_hashes[path] = info.sha256
            source = merge(source, art.changes)
        source["_id"] = "p" * 16
        for placement in item.placements:
            scene = await read(relay, client, placement.scene_uuid)
            dependencies[placement.scene_uuid] = digest(scene)
            token = TokenPlacementRequest(
                actor_uuid="Actor." + "p" * 16, **placement.model_dump()
            )
            plan_token_placement(
                token, summarize_scene(placement.scene_uuid, scene), scene, source
            )
        plans.append(
            {
                "name": npc.actor.name,
                "source_sha256": digest(source),
                "placements": [p.model_dump() for p in item.placements],
            }
        )
    value = {
        "world_id": settings.foundry_local_asset_world_id,
        "client_id": client,
        "request_sha256": fingerprint(request.model_dump(mode="json")),
        "dependencies": dependencies,
        "asset_sha256": asset_hashes,
        "items": plans,
    }
    return {
        **value,
        "sha256": fingerprint(value),
        "warnings": [
            "Creates only new Actors and requested tokens. No automatic replay after uncertain writes. Rollback requires an exact separately approved preview. Artwork must already exist in approved storage."
        ],
    }


async def execute(
    request: WorkflowRequest, expected_sha256: str, client: str, settings: Settings
) -> dict[str, Any]:
    ledger = store(settings)
    world_scope = scope(settings, client)
    relay = RelayClient(settings)
    await verify_world(relay, settings, client)
    with ledger.exclusive():
        # begin binds an existing key before any remote mutation; new plans must validate first.
        req_hash = fingerprint(request.model_dump(mode="json"))
        operation = ledger.begin(
            world_scope, request.idempotency_key, req_hash, expected_sha256
        )
        if operation["plan_sha256"] != expected_sha256:
            raise ValueError("Use the operation's original approved plan checksum")
        if operation["status"] in ("complete", "rolled_back"):
            return operation
        if any(s["status"] in ("started", "uncertain") for s in operation["steps"]):
            raise ValueError(
                "Uncertain step requires inspection or approved rollback; never replay"
            )
        if not operation["steps"]:
            plan = await preview(request, client, relay, settings)
            if plan["sha256"] != expected_sha256:
                raise ValueError("Workflow preview changed before execution")
            ledger.save_plan(operation["operation_id"], plan)
        plan = ledger.plan(operation["operation_id"])
        for previous in operation["steps"]:
            for target in previous.get("targets", []):
                if (
                    digest(await read(relay, client, target["uuid"]))
                    != target["sha256"]
                ):
                    raise ValueError(
                        "Completed workflow content changed; inspect before resuming"
                    )
        index = 0
        for item in request.items:
            actor_uuid = None
            for placement in [None, *item.placements]:
                if index < len(operation["steps"]):
                    entry = operation["steps"][index]
                    if placement is None:
                        actor_uuid = entry["targets"][0]["uuid"]
                    index += 1
                    continue
                if plan.get("asset_sha256"):
                    from foundry_mcp.server import _local_assets

                    assets = await _local_assets(settings, client)
                    for path, expected in plan["asset_sha256"].items():
                        info = await asyncio.to_thread(
                            assets.inspect, path.removeprefix("assets/")
                        )
                        if info.sha256 != expected:
                            operation["status"] = "blocked"
                            ledger.save(operation, "asset_changed", index)
                            return operation
                # Preflight failure is safely resumable: no side effect has started.
                for dependency, expected in plan["dependencies"].items():
                    if digest(await read(relay, client, dependency)) != expected:
                        operation["status"] = "blocked"
                        ledger.save(operation, "dependency_changed", index)
                        return operation
                entry = {
                    "index": index,
                    "status": "started",
                    "targets": [],
                    "before_sha256": None,
                }
                operation["steps"].append(entry)
                operation["status"] = "running"
                ledger.save(operation, "started", index)
                try:
                    if placement is None:

                        class TrackedRelay(RelayClient):
                            workflow_item: NpcWorkflowItem
                            workflow_entry: dict[str, Any]
                            workflow_index: int

                            async def create_actor_source(
                                self, data: dict[str, Any], client_id: str | None = None
                            ) -> Any:
                                data.setdefault("flags", {}).setdefault(
                                    "foundry-rest-api", {}
                                )["mcpWorkflow"] = operation["operation_id"]
                                if (
                                    self.workflow_item.portrait is not None
                                    or self.workflow_item.prototype_token is not None
                                ):
                                    data.update(
                                        merge(
                                            data,
                                            self.workflow_item.artwork(
                                                "Actor." + "p" * 16
                                            ).changes(),
                                        )
                                    )
                                result = await super().create_actor_source(
                                    data, client_id
                                )
                                self.workflow_entry["targets"].append(
                                    {"uuid": result.uuid, "sha256": None}
                                )
                                ledger.save(
                                    operation, "created_identity", self.workflow_index
                                )
                                return result

                        tracked = TrackedRelay(settings)
                        tracked.workflow_item = item
                        tracked.workflow_entry = entry
                        tracked.workflow_index = index
                        result = await create_complete_npc(tracked, item.npc, client)
                        actor_uuid = result.target.uuid
                        if result.status != "created" or not result.verification.passed:
                            raise ValueError("NPC workflow did not verify")
                        if (
                            item.portrait is not None
                            or item.prototype_token is not None
                        ):
                            expected_art = item.artwork(actor_uuid).changes()
                            if verify_canvas_fields(
                                expected_art, await read(relay, client, actor_uuid)
                            ):
                                raise ValueError("Workflow artwork readback mismatch")
                    else:
                        from foundry_mcp.server import (
                            place_foundry_token,
                            preview_foundry_token_placement,
                        )

                        assert actor_uuid
                        token_request = TokenPlacementRequest(
                            actor_uuid=actor_uuid, **placement.model_dump()
                        )
                        plan_token = await preview_foundry_token_placement(
                            token_request, client
                        )
                        if plan_token.duplicate_token_uuid:
                            raise ValueError(
                                "Placement now collides with existing token"
                            )
                        token_result = await place_foundry_token(
                            token_request, plan_token.expected_sha256, client
                        )
                        entry["targets"].append(
                            {"uuid": token_result.token_uuid, "sha256": None}
                        )
                        ledger.save(operation, "created_identity", index)
                        if (
                            not token_result.verified
                            or token_result.status != "created"
                        ):
                            raise ValueError("Token did not verify")
                    for target in entry["targets"]:
                        current = await read(relay, client, target["uuid"])
                        if placement is None and (
                            current.get("flags", {})
                            .get("foundry-rest-api", {})
                            .get("mcpWorkflow")
                            != operation["operation_id"]
                        ):
                            raise ValueError("Workflow ownership marker did not verify")
                        target["sha256"] = digest(current)
                        target["embedded_uuids"] = embedded_uuids(
                            target["uuid"], current
                        )
                    if placement is not None:
                        plan["dependencies"][placement.scene_uuid] = digest(
                            await read(relay, client, placement.scene_uuid)
                        )
                        ledger.save_plan(operation["operation_id"], plan)
                    entry["status"] = "complete"
                    ledger.save(operation, "verified", index)
                except (Exception, asyncio.CancelledError):  # noqa: BLE001 - persist uncertainty even for unexpected failures
                    entry["status"] = "uncertain"
                    operation["status"] = "partial"
                    ledger.save(operation, "uncertain", index)
                    return operation
                index += 1
        operation["status"] = "complete"
        ledger.save(operation, "complete")
        return operation


async def rollback_preview(
    operation_id: str, client: str, settings: Settings
) -> dict[str, Any]:
    ledger = store(settings)
    op = ledger.get(operation_id, scope(settings, client))
    if op["status"] in ("planned", "rolled_back", "rollback_uncertain"):
        raise ValueError("Operation cannot be rolled back in this state")
    relay = RelayClient(settings)
    await verify_world(relay, settings, client)
    targets = []
    unresolved = []
    for step in reversed(op["steps"]):
        if step["status"] in ("started", "uncertain") and not step["targets"]:
            unresolved.append(step["index"])
        for target in reversed(step["targets"]):
            if target.get("removed"):
                continue
            data = await read(relay, client, target["uuid"])
            if (
                target["uuid"].startswith("Actor.")
                and data.get("flags", {}).get("foundry-rest-api", {}).get("mcpWorkflow")
                != operation_id
            ):
                raise ValueError("Created Actor ownership marker changed")
            targets.append(
                {
                    "uuid": target["uuid"],
                    "sha256": digest(data),
                    "embedded_uuids": embedded_uuids(target["uuid"], data),
                }
            )
    value = {
        "operation_id": operation_id,
        "scope": scope(settings, client),
        "targets": targets,
        "unresolved_steps": unresolved,
        "status": op["status"],
    }
    return {
        **value,
        "sha256": fingerprint(value),
        "warning": "Explicit approval required for these exact created targets, including embedded content. Unresolved steps may have unknown orphan content and cannot be declared cleaned.",
    }


async def rollback(
    operation_id: str, expected_sha256: str, client: str, settings: Settings
) -> dict[str, Any]:
    ledger = store(settings)
    with ledger.exclusive():
        plan = await rollback_preview(operation_id, client, settings)
        if plan["sha256"] != expected_sha256:
            raise ValueError("Rollback preview stale")
        op = ledger.get(operation_id, scope(settings, client))
        relay = RelayClient(settings)
        for target in plan["targets"]:
            if digest(await read(relay, client, target["uuid"])) != target["sha256"]:
                raise ValueError("Rollback target changed")
            op["status"] = "rollback_uncertain"
            ledger.save(op, "rollback_started")
            answer = response(
                await relay._delete_json(
                    "/delete", {"clientId": client, "uuid": target["uuid"]}
                ),
                "delete-result",
            )
            if (
                answer.get("success") is not True
                or answer.get("uuid") != target["uuid"]
            ):
                raise ValueError("Deletion unverified; inspect before retry")
            async with httpx.AsyncClient(
                base_url=str(settings.foundry_relay_url),
                headers={
                    "x-api-key": settings.foundry_relay_api_key.get_secret_value()
                },
                timeout=settings.foundry_relay_timeout_seconds,
            ) as http:
                answer_http = await http.get(
                    "/get", params={"clientId": client, "uuid": target["uuid"]}
                )
                absent = answer_http.json()
            if not (
                answer_http.status_code == 400
                and absent.get("type") == "entity-result"
                and absent.get("uuid") == target["uuid"]
                and absent.get("error") == "Entity not found"
                and absent.get("data") is None
            ):
                raise ValueError("Deleted target absence unverified")
            for step in op["steps"]:
                for owned in step["targets"]:
                    if owned["uuid"] == target["uuid"]:
                        owned["removed"] = True
            op["status"] = "partial"
            ledger.save(op, "rollback_verified")
        op["status"] = "partial" if plan["unresolved_steps"] else "rolled_back"
        ledger.save(op, op["status"])
        return op


def register_workflow_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_workflow(
        request: WorkflowRequest, client_id: str
    ) -> dict[str, Any]:
        """Dry-run a bounded batch of complete NPCs with existing artwork and Scene placements; resolve dependencies before writes."""
        settings = get_settings()
        try:
            return await preview(request, client_id, RelayClient(settings), settings)
        except (ValueError, RuntimeError, OSError, psycopg.Error):
            raise ToolError(
                "Workflow preview rejected; check world, dependencies, names and approved paths"
            ) from None

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
    async def apply_foundry_workflow(
        request: WorkflowRequest, expected_sha256: str, client_id: str
    ) -> dict[str, Any]:
        """Execute/resume the original approved plan with a persistent idempotency key. Uncertain writes block replay."""
        try:
            return await execute(request, expected_sha256, client_id, get_settings())
        except (ValueError, RuntimeError, OSError, psycopg.Error):
            raise ToolError(
                "Workflow refused; inspect its status before retrying"
            ) from None

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_foundry_workflow(operation_id: str, client_id: str) -> dict[str, Any]:
        """Read persistent operation status, owned UUIDs, snapshot hashes and per-step results; no campaign body or credentials."""
        settings = get_settings()
        try:
            return store(settings).get(operation_id, scope(settings, client_id))
        except (ValueError, RuntimeError, OSError, psycopg.Error):
            raise ToolError("Workflow status unavailable") from None

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_workflow_rollback(
        operation_id: str, client_id: str
    ) -> dict[str, Any]:
        """Preview deletion only of exact UUIDs recorded as created by this workflow. Obtain explicit approval of this inventory."""
        try:
            return await rollback_preview(operation_id, client_id, get_settings())
        except (ValueError, RuntimeError, OSError, psycopg.Error):
            raise ToolError("Rollback preview unavailable; inspect operation") from None

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, idempotentHint=False))
    async def rollback_foundry_workflow(
        operation_id: str, expected_sha256: str, client_id: str
    ) -> dict[str, Any]:
        """Delete only the explicitly approved rollback preview targets. Never retry an uncertain deletion automatically."""
        try:
            return await rollback(
                operation_id, expected_sha256, client_id, get_settings()
            )
        except (ValueError, RuntimeError, OSError, psycopg.Error, httpx.HTTPError):
            raise ToolError(
                "Rollback incomplete; inspect operation before any further action"
            ) from None
