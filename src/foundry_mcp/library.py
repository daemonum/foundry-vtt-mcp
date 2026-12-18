"""Typed compendium transfers, ownership, and allowlisted world-field updates."""

import json
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, StringConstraints, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.campaign import fingerprint
from foundry_mcp.canvas import verify_canvas_fields
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.gameplay import ReadModel, response, verify_world
from foundry_mcp.gameplay_service import WRITE_LOCK
from foundry_mcp.relay import RelayClient, RelayError

PROTOCOL = "foundry-mcp-library-1"
Kind = Literal["Actor", "Item", "JournalEntry", "RollTable"]
Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]
PackId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")]
WorldUUID = Annotated[
    str,
    StringConstraints(
        pattern=r"^(Actor|Item|Scene|JournalEntry|RollTable|Playlist)\.[A-Za-z0-9]{16}$"
    ),
]
TransferUUID = Annotated[
    str,
    StringConstraints(
        pattern=r"^(Actor|Item|JournalEntry|RollTable)\.[A-Za-z0-9]{16}$"
    ),
]
CompendiumUUID = Annotated[
    str,
    StringConstraints(
        pattern=r"^Compendium\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.(Actor|Item|JournalEntry|RollTable)\.[A-Za-z0-9]{16}$"
    ),
]
UserId = Annotated[str, StringConstraints(pattern=r"^(default|[A-Za-z0-9]{16})$")]


class PackInfo(ReadModel):
    id: PackId
    label: str = Field(max_length=500)
    document_type: Kind
    package_type: Literal["world", "system", "module"]
    locked: bool
    managed: bool
    ownership: dict[
        Literal["PLAYER", "TRUSTED", "ASSISTANT", "GAMEMASTER"],
        Literal["NONE", "LIMITED", "OBSERVER", "OWNER"],
    ]


class Import(StrictModel):
    action: Literal["import"]
    source_uuid: CompendiumUUID
    name: Name
    folder_uuid: (
        Annotated[str, StringConstraints(pattern=r"^Folder\.[A-Za-z0-9]{16}$")] | None
    ) = None


class Export(StrictModel):
    action: Literal["export"]
    source_uuid: TransferUUID
    pack_id: PackId


class PackCreate(StrictModel):
    action: Literal["pack_create"]
    name: Annotated[str, StringConstraints(pattern=r"^mcp-[a-z0-9-]{1,50}$")]
    label: Name
    document_type: Kind


class PackDelete(StrictModel):
    action: Literal["pack_delete"]
    pack_id: PackId


class ExportDelete(StrictModel):
    action: Literal["export_delete"]
    uuid: CompendiumUUID


class Ownership(StrictModel):
    action: Literal["ownership"]
    uuid: WorldUUID
    levels: dict[UserId, Annotated[int, Field(strict=True, ge=0, le=3)]] = Field(
        min_length=1, max_length=100
    )


# Deliberately finite policy. Add paths only with installed-schema evidence.
PATCH_FIELDS: dict[str, dict[str, tuple[type, float, float]]] = {
    "Actor": {
        **{
            f"system.currency.{coin}": (int, 0, 1_000_000)
            for coin in ("cp", "sp", "ep", "gp", "pp")
        }
    },
    "Item": {"system.quantity": (int, 0, 100_000), "system.equipped": (bool, 0, 1)},
    "Scene": {"grid.distance": (float, 0.01, 10000)},
    "JournalEntry": {"sort": (int, 0, 2_000_000_000)},
    "RollTable": {"replacement": (bool, 0, 1), "displayRoll": (bool, 0, 1)},
    "Playlist": {"fade": (int, 1, 60000)},
}


class Patch(StrictModel):
    action: Literal["patch"]
    uuid: WorldUUID
    changes: dict[str, Any] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def allowed(self) -> "Patch":
        policy = PATCH_FIELDS[self.uuid.split(".")[0]]
        for path, value in self.changes.items():
            if path not in policy:
                raise ValueError("Unsupported patch path")
            kind, low, high = policy[path]
            valid = type(value) is kind or (kind is float and type(value) is int)
            if not valid or not low <= value <= high:
                raise ValueError("Invalid patch value")
        return self


Operation = Annotated[
    Import | Export | PackCreate | PackDelete | ExportDelete | Ownership | Patch,
    Field(discriminator="action"),
]


class LibraryRequest(StrictModel):
    operation: Operation


class LibraryPreview(StrictModel):
    sha256: str
    world_id: str
    operation: dict[str, Any]
    before: dict[str, Any]
    changes: dict[str, Any]
    affected: list[str]
    warnings: list[str]
    native_sha256: str | None = None


class LibraryResult(StrictModel):
    status: Literal["verified", "unchanged", "partial"]
    verified: bool
    uuid: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    diagnostics: list[str] = Field(default_factory=list)


async def native(
    relay: RelayClient,
    client: str,
    request: dict[str, Any],
    expected: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"request": request}
    path = "read"
    if expected is not None:
        payload["expectedSha256"] = expected
        path = "write"
    reply = response(
        await relay._post_json("/library/" + path, payload, {"clientId": client}),
        "mcp-library-" + path + "-result",
    )
    value = reply.get("data")
    if not isinstance(value, dict) or len(json.dumps(value).encode()) > 1_100_000:
        raise RelayError("Invalid or oversized library response")
    return value


async def document(relay: RelayClient, client: str, uuid: str) -> dict[str, Any]:
    reply = response(
        await relay._get_json("/get", {"clientId": client, "uuid": uuid}),
        "entity-result",
    )
    value = reply.get("data")
    if (
        reply.get("uuid") != uuid
        or not isinstance(value, dict)
        or value.get("_id") != uuid.split(".")[-1]
        or len(json.dumps(value).encode()) > 1_048_576
    ):
        raise RelayError("Library document identity or size mismatch")
    return value


async def users(
    client: str, relay: RelayClient, settings: Settings
) -> list[dict[str, Any]]:
    await verify_world(relay, settings, client)
    value = response(
        await relay._get_json("/users", {"clientId": client}), "get-users-result"
    ).get("data")
    if not isinstance(value, list) or len(value) > 100:
        raise RelayError("Invalid user list")
    out = []
    for u in value:
        uid = u.get("id")
        if (
            not isinstance(uid, str)
            or len(uid) != 16
            or not uid.isascii()
            or not uid.isalnum()
            or type(u.get("role")) is not int
        ):
            raise RelayError("Invalid user identity")
        out.append({k: u.get(k) for k in ("id", "name", "role", "active")})
    if len({u["id"] for u in out}) != len(out):
        raise RelayError("Duplicate user identity")
    return out


async def packs(
    client: str, relay: RelayClient, settings: Settings
) -> list[dict[str, Any]]:
    await verify_world(relay, settings, client)
    data = await native(relay, client, {"action": "packs"})
    if (
        data.get("protocol") != PROTOCOL
        or data.get("world_id") != settings.foundry_local_asset_world_id
        or not isinstance(data.get("packs"), list)
        or len(data["packs"]) > 500
    ):
        raise RelayError("Matching library bridge required")
    result = [PackInfo.model_validate(p).model_dump() for p in data["packs"]]
    if len({p["id"] for p in result}) != len(result):
        raise RelayError("Duplicate pack identity")
    return result


async def preview(
    request: LibraryRequest, client: str, relay: RelayClient, settings: Settings
) -> LibraryPreview:
    await verify_world(relay, settings, client)
    world = settings.foundry_local_asset_world_id
    assert world
    op = request.operation
    operation = op.model_dump(mode="json")
    before: dict[str, Any]
    changes: dict[str, Any]
    native_sha = None
    if isinstance(op, (Ownership, Patch)):
        source = await document(relay, client, op.uuid)
        before = {"source": source}
        if isinstance(op, Ownership):
            roster = await users(client, relay, settings)
            if set(op.levels) - {"default"} - {u["id"] for u in roster}:
                raise ValueError("Exact existing users required")
            before["users"] = roster
            changes = {"ownership": op.levels}
        else:
            changes = {}
            for path, value in op.changes.items():
                nested = changes
                parts = path.split(".")
                for part in parts[:-1]:
                    nested = nested.setdefault(part, {})
                nested[parts[-1]] = value
            for path in op.changes:
                current: Any = source
                for part in path.split("."):
                    if not isinstance(current, dict) or part not in current:
                        raise ValueError("Patch path absent from installed document")
                    current = current[part]
        affected = [op.uuid]
        warnings = ["Update only listed paths; native update hooks may run."]
        if isinstance(op, Ownership):
            warnings.append(
                "Ownership levels: 0 none, 1 limited, 2 observer, 3 owner. Default changes affect users without overrides; GMs retain native GM authority."
            )
    else:
        data = await native(relay, client, operation)
        plan = data.get("plan", {})
        native_sha = data.get("sha256")
        if (
            plan.get("protocol") != PROTOCOL
            or plan.get("world_id") != world
            or plan.get("operation") != operation
            or not isinstance(native_sha, str)
            or len(native_sha) != 64
        ):
            raise RelayError("Library preview identity mismatch")
        before = plan
        changes = plan.get("changes") or {}
        affected = [
            v
            for v in [
                getattr(op, "source_uuid", None),
                getattr(op, "uuid", None),
                getattr(op, "pack_id", None),
            ]
            if v
        ]
        warnings = [
            "Exports follow the destination pack role visibility shown in the preview; new MCP packs exclude player and trusted roles. Copy only the exact source; no dependency, artwork, or linked-document import. Native hooks may run. Name/source collisions are rejected; no automatic retry after an uncertain write."
        ]
        if isinstance(op, (PackDelete, ExportDelete)):
            warnings = [
                "Delete only the exact reviewed MCP-owned target. Pack deletion requires an empty pack."
            ]
    values = {
        "world_id": world,
        "operation": operation,
        "before": before,
        "changes": changes,
        "affected": affected,
        "warnings": warnings,
        "native_sha256": native_sha,
    }
    return LibraryPreview(sha256=fingerprint({"client": client, **values}), **values)


def content(value: Any) -> Any:
    """Compare native copy content while allowing generated IDs and provenance stats."""
    if isinstance(value, dict):
        return {k: content(v) for k, v in value.items() if k not in ("_id", "_stats")}
    if isinstance(value, list):
        return [content(v) for v in value]
    return value


async def apply(
    request: LibraryRequest,
    expected_sha256: str,
    client: str,
    relay: RelayClient,
    settings: Settings,
) -> LibraryResult:
    async with WRITE_LOCK:
        p = await preview(request, client, relay, settings)
        if p.sha256 != expected_sha256:
            raise ValueError("Library preview stale; preview again before writing")
        op = request.operation
        target = getattr(op, "uuid", None)
        result: dict[str, Any] = {}
        try:
            if isinstance(op, (Ownership, Patch)):
                if not verify_canvas_fields(p.changes, p.before["source"]):
                    return LibraryResult(
                        status="unchanged",
                        verified=True,
                        uuid=target,
                        data=p.before["source"],
                    )
                response(
                    await relay._put_json(
                        "/update",
                        {"data": p.changes},
                        {"clientId": client, "uuid": op.uuid},
                    ),
                    "update-result",
                )
                result = await document(relay, client, op.uuid)
                if verify_canvas_fields(p.changes, result):
                    raise RelayError("Library update readback mismatch")
            else:
                data = await native(relay, client, p.operation, p.native_sha256)
                if (
                    data.get("protocol") != PROTOCOL
                    or data.get("world_id") != p.world_id
                ):
                    raise RelayError("Library write world mismatch")
                target = data.get("uuid")
                result = data.get("result", {})
                if isinstance(op, (Import, Export)):
                    kind = (
                        op.source_uuid.split(".")[-2]
                        if isinstance(op, Import)
                        else op.source_uuid.split(".")[0]
                    )
                    prefix = (
                        kind + "."
                        if isinstance(op, Import)
                        else "Compendium." + op.pack_id + "." + kind + "."
                    )
                    if (
                        not isinstance(target, str)
                        or not target.startswith(prefix)
                        or len(target[len(prefix) :]) != 16
                    ):
                        raise RelayError("Imported identity mismatch")
                    stored = await native(
                        relay, client, {"action": "document", "uuid": target}
                    )
                    result = stored.get("source", {})
                    if (
                        stored.get("protocol") != PROTOCOL
                        or stored.get("world_id") != p.world_id
                        or stored.get("uuid") != target
                        or not isinstance(result, dict)
                        or result.get("_id") != target.split(".")[-1]
                    ):
                        raise RelayError("Stored transfer identity mismatch")
                    if verify_canvas_fields(content(p.changes), content(result)):
                        raise RelayError("Imported content readback mismatch")
                elif isinstance(op, PackCreate):
                    listed = await packs(client, relay, settings)
                    matches = [
                        pack for pack in listed if pack.get("id") == "world." + op.name
                    ]
                    if (
                        len(matches) != 1
                        or matches[0].get("managed") is not True
                        or matches[0].get("document_type") != op.document_type
                    ):
                        raise RelayError("Managed pack readback mismatch")
                elif isinstance(op, PackDelete):
                    if any(
                        pack.get("id") == op.pack_id
                        for pack in await packs(client, relay, settings)
                    ):
                        raise RelayError("Deleted pack remains")
                elif result.get("deleted") is not True or target != op.uuid:
                    raise RelayError("Export deletion unverified")
            return LibraryResult(
                status="verified", verified=True, uuid=target, data=result
            )
        except (RelayError, ValueError, TypeError, KeyError):
            return LibraryResult(
                status="partial",
                verified=False,
                uuid=target,
                data=result,
                diagnostics=[
                    "Outcome uncertain; inspect exact targets before retrying. No automatic repeat."
                ],
            )


def register_library_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_foundry_compendiums(client_id: str) -> list[dict[str, Any]]:
        """List supported compendium packs, lock state and MCP ownership. Search/read entries using existing exact UUID tools. Does not unlock or alter packs."""
        settings = get_settings()
        try:
            return await packs(client_id, RelayClient(settings), settings)
        except (ValueError, RelayError):
            raise ToolError(
                "Compendium discovery failed; check world and library bridge"
            ) from None

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def list_foundry_users(client_id: str) -> list[dict[str, Any]]:
        """List at most 100 user IDs, names, roles and active states. No credentials or user administration."""
        settings = get_settings()
        try:
            return await users(client_id, RelayClient(settings), settings)
        except (ValueError, RelayError):
            raise ToolError("User discovery failed") from None

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_library(
        request: LibraryRequest, client_id: str
    ) -> LibraryPreview:
        """Preview exact compendium import/export, MCP-pack creation/empty deletion, ownership or allowlisted field updates. No writes. Returns state checksum and native transformed content."""
        settings = get_settings()
        try:
            return await preview(request, client_id, RelayClient(settings), settings)
        except (ValueError, RelayError):
            raise ToolError(
                "Library preview rejected; inspect exact sources, collisions, users and supported fields"
            ) from None

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=True, idempotentHint=False))
    async def apply_foundry_library(
        request: LibraryRequest, expected_sha256: str, client_id: str
    ) -> LibraryResult:
        """Apply the exact approved preview. Copies never overwrite existing content. Export only into MCP-created packs. Ownership and patch paths are bounded. Partial results must be inspected, never automatically retried."""
        settings = get_settings()
        try:
            return await apply(
                request, expected_sha256, client_id, RelayClient(settings), settings
            )
        except (ValueError, RelayError):
            raise ToolError(
                "Library apply rejected before write; obtain a fresh valid preview"
            ) from None
