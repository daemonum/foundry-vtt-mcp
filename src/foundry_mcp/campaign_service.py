"""Read, validate, preview, apply and verify the narrow campaign operation family."""

import asyncio
import json
import logging
import re
import secrets
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from foundry_mcp.campaign import (
    COLLECTIONS,
    KINDS,
    ROOT_FIELDS,
    Archive,
    CampaignPreview,
    CampaignRequest,
    CampaignResult,
    Create,
    Delete,
    Folder,
    Page,
    Permissions,
    Playback,
    Reorder,
    SceneAudio,
    TableOperation,
    TableResult,
    Track,
    Update,
    fingerprint,
    source,
    validate_uuid,
)
from foundry_mcp.canvas import verify_canvas_fields
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.local_assets import LocalAssets
from foundry_mcp.relay import DocumentType, FolderDocumentType, RelayClient, RelayError

logger = logging.getLogger(__name__)
# ponytail: one process-wide lock serializes campaign writes; durable cross-replica
# transactions are deferred until the deployment grows beyond its single replica.
WRITE_LOCK = asyncio.Lock()


def checked(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("error"):
        raise RelayError(
            "Campaign relay operation failed; inspect exact target before retrying"
        )
    if len(json.dumps(payload).encode()) > 1_048_576:
        raise RelayError("Campaign response exceeded 1 MiB")
    return payload


def clean(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    result = {k: v for k, v in data.items() if k in ROOT_FIELDS[kind]}
    if kind in COLLECTIONS:
        collection, child = COLLECTIONS[kind]
        result[collection] = [clean(child, v) for v in data.get(collection, [])]
    if kind in ("JournalEntry", "JournalEntryPage"):
        result["flags"] = {
            "foundry-mcp": {
                "archived": bool(
                    data.get("flags", {}).get("foundry-mcp", {}).get("archived", False)
                )
            }
        }
    return result


async def read(relay: RelayClient, uuid: str, client_id: str) -> dict[str, Any]:
    root, child = validate_uuid(uuid)
    payload = checked(
        await relay._get_json("/get", {"uuid": uuid, "clientId": client_id})
    )
    data = payload.get("data")
    if (
        payload.get("uuid") != uuid
        or not isinstance(data, dict)
        or data.get("_id") != uuid.split(".")[-1]
    ):
        raise RelayError("Campaign read returned a missing or different document")
    return clean(child or root, data)


async def write_update(
    relay: RelayClient, uuid: str, data: dict[str, Any], client_id: str
) -> None:
    checked(
        await relay._put_json(
            "/update", {"data": data}, {"uuid": uuid, "clientId": client_id}
        )
    )


async def context(
    request: CampaignRequest, client_id: str, relay: RelayClient, settings: Settings
) -> CampaignPreview:
    world = await relay.get_world_info(client_id)
    if (
        not settings.foundry_local_asset_world_id
        or world.world.id != settings.foundry_local_asset_world_id
    ):
        raise ValueError("Campaign writes require the exact configured world")
    if (
        world.foundry_version != "14.368"
        or world.system.id != "dnd5e"
        or world.system.version != "6.0.0"
    ):
        raise ValueError(
            "Campaign authoring requires verified Foundry 14.368 / D&D5e 6.0.0"
        )
    operation = request.operation
    target = None if isinstance(operation, Create) else operation.uuid
    root, child = validate_uuid(target) if target else ("", None)
    parent = ".".join(target.split(".")[:2]) if child and target else None
    before = await read(relay, parent or target, client_id) if target else {}
    selected = before
    if child:
        assert target
        child_selected = next(
            (
                d
                for d in before[COLLECTIONS[root][0]]
                if d["_id"] == target.split(".")[-1]
            ),
            None,
        )
        if child_selected is None:
            raise ValueError("Selected embedded UUID is absent from its parent")
        selected = child_selected
    dependencies = {"world": fingerprint(world.model_dump()), "client": client_id}
    changes: dict[str, Any] = {}
    affected = [target] if target else []
    warnings: list[str] = []
    kind = child or root

    if isinstance(operation, (Create, Update)):
        document = operation.document
        kind = KINDS[document.kind]
        changes = source(document)
        if isinstance(operation, Update):
            if kind != (child or root):
                raise ValueError("Input type must match the selected document UUID")
            if isinstance(document, Page) and selected["type"] != document.page_type:
                raise ValueError(
                    "Page type conversion is not supported; create a new page"
                )
            if (
                isinstance(document, Folder)
                and selected["type"] != document.document_type
            ):
                raise ValueError("Folder document type cannot change")
        elif kind in {v[1] for v in COLLECTIONS.values()}:
            if not operation.parent_uuid:
                raise ValueError("Embedded creation requires an exact parent UUID")
            root, child_check = validate_uuid(operation.parent_uuid)
            if child_check or COLLECTIONS.get(root, (None, None))[1] != kind:
                raise ValueError(
                    "The requested child type does not belong to this parent"
                )
            parent = operation.parent_uuid
            before = await read(relay, parent, client_id)
            siblings = before[COLLECTIONS[root][0]]
            if len(siblings) >= 100:
                raise ValueError("Parent exceeds the 100-document authoring limit")
            if any(
                d.get("name", "").casefold() == document.name.casefold()
                for d in siblings
            ):
                raise ValueError("An exact child name already exists; select its UUID")
        else:
            if operation.parent_uuid:
                raise ValueError("Root creation does not take parent_uuid")
        if kind in COLLECTIONS or kind == "Folder":
            folder_type = (
                document.document_type if isinstance(document, Folder) else kind
            )
            folders = await relay.list_world_folders(
                [FolderDocumentType(folder_type)], client_id=client_id
            )
            dependencies["folders"] = fingerprint([f.model_dump() for f in folders])
            folder_id = changes["folder"]
            if folder_id and not any(f.id == folder_id for f in folders):
                raise ValueError(
                    "Folder must exist and match the campaign document type"
                )
            if isinstance(document, Folder):
                ancestors: set[str] = set()
                node = folder_id
                while node:
                    if node in ancestors or (target and node == target.split(".")[1]):
                        raise ValueError("Folder nesting would create a cycle")
                    ancestors.add(node)
                    if len(ancestors) >= 3:
                        raise ValueError("Folder nesting is limited to three levels")
                    node = next(
                        (f.parent_folder for f in folders if f.id == node), None
                    )
                if any(
                    f.name.casefold() == document.name.casefold() and f.uuid != target
                    for f in folders
                ):
                    raise ValueError("An exact campaign folder name already exists")
            else:
                matches = await relay.search_entities(
                    query=document.name,
                    document_type=DocumentType(kind),
                    exclude_compendiums=True,
                    limit=100,
                    client_id=client_id,
                )
                if any(
                    m.name.casefold() == document.name.casefold() and m.uuid != target
                    for m in matches
                ):
                    raise ValueError(
                        "An exact world document name already exists; select its UUID"
                    )
        links = (
            document.links
            if isinstance(document, Page)
            else (
                [document.link]
                if isinstance(document, TableResult) and document.link
                else []
            )
        )
        for link in links:
            linked = await relay.get_entity(link.uuid, client_id)
            if linked.uuid != link.uuid:
                raise ValueError("Linked document identity mismatch")
            dependencies[link.uuid] = fingerprint(linked.model_dump())
        assets = []
        if isinstance(document, Page):
            assets = [
                *document.asset_links,
                *([document.asset] if document.asset else []),
            ]
        elif isinstance(document, Track):
            assets = [document.asset]
        if assets:
            store = LocalAssets(settings.foundry_local_asset_mount)
            for asset in assets:
                info = await asyncio.to_thread(
                    store.inspect, asset.path.removeprefix("assets/")
                )
                dependencies[asset.path] = info.sha256
        if isinstance(document, TableResult):
            siblings = before["results"]
            for row in siblings:
                if target and row["_id"] == target.split(".")[-1]:
                    continue
                if max(row["range"][0], document.range[0]) <= min(
                    row["range"][1], document.range[1]
                ):
                    raise ValueError("Table result ranges must not overlap")
    elif isinstance(operation, Archive):
        if kind not in ("JournalEntry", "JournalEntryPage"):
            raise ValueError("Only Journals and pages have an MCP archive marker")
        changes = {"flags": {"foundry-mcp": {"archived": operation.archived}}}
        warnings.append(
            "MCP archive marker is reversible metadata; it does not change Foundry visibility or ownership"
        )
    elif isinstance(operation, Permissions):
        if kind not in ("JournalEntry", "JournalEntryPage"):
            raise ValueError("Campaign permissions apply only to Journals and pages")
        if operation.default == -1 and not child:
            raise ValueError("Only pages may inherit ownership")
        ownership = {}
        if operation.default is not None:
            ownership["default"] = operation.default
        for user in operation.users:
            payload = checked(
                await relay._get_json(
                    "/get", {"uuid": f"User.{user.user_id}", "clientId": client_id}
                )
            )
            if (
                payload.get("uuid") != f"User.{user.user_id}"
                or (payload.get("data") or {}).get("_id") != user.user_id
            ):
                raise ValueError("Permission user does not exist")
            dependencies[f"User.{user.user_id}"] = user.user_id
            ownership[user.user_id] = user.level
        changes = {"ownership": ownership}
    elif isinstance(operation, Reorder):
        if root not in ("JournalEntry", "Playlist") or child:
            raise ValueError("Reorder selects an exact Journal or Playlist parent")
        collection, child_kind = COLLECTIONS[root]
        expected = {f"{target}.{child_kind}.{d['_id']}" for d in before[collection]}
        if set(operation.ordered_uuids) != expected or len(
            operation.ordered_uuids
        ) != len(expected):
            raise ValueError(
                "Reorder must contain every current child UUID exactly once"
            )
        changes = {
            collection: [
                {"_id": u.split(".")[-1], "sort": (i + 1) * 100_000}
                for i, u in enumerate(operation.ordered_uuids)
            ]
        }
        if root == "Playlist":
            changes["sorting"] = "m"
        affected = list(operation.ordered_uuids)
    elif isinstance(operation, TableOperation):
        if root != "RollTable" or child:
            raise ValueError("Table controls require an exact world RollTable")
        rows = before["results"]
        if not rows or len(rows) > 100:
            raise ValueError("Table controls require 1..100 results")
        if operation.action == "normalize":
            end = 0
            updates = []
            for row in rows:
                weight = row["weight"]
                if not isinstance(weight, int) or not 1 <= weight <= 10_000:
                    raise ValueError("Table has unsupported weights")
                updates.append({"_id": row["_id"], "range": [end + 1, end + weight]})
                end += weight
            changes = {"results": updates, "formula": f"1d{end}"}
        elif operation.action == "reset":
            changes = {"results": [{"_id": row["_id"], "drawn": False} for row in rows]}
        else:
            cursor = 1
            for row in sorted(rows, key=lambda r: r["range"][0]):
                low, high = row["range"]
                if low != cursor or not low <= high <= 1_000_000:
                    raise ValueError(
                        "Normalize the table before drawing: ranges must cover 1..N without gaps"
                    )
                cursor = high + 1
            if before["formula"] != f"1d{cursor - 1}":
                raise ValueError("Draw supports normalized 1dN tables only")
            if not before["replacement"] and all(row["drawn"] for row in rows):
                raise ValueError("Table is exhausted; explicitly reset drawn state")
            changes = {
                "draw": "one weighted available result",
                "formula": before["formula"],
                "replacement": before["replacement"],
            }
            warnings.append(
                "Returns one result without chat output, nested table draws, or code execution"
            )
        affected = [f"{target}.TableResult.{r['_id']}" for r in rows]
    elif isinstance(operation, Playback):
        if root != "Playlist" or child not in (None, "PlaylistSound"):
            raise ValueError("Playback requires an exact Playlist or track UUID")
        if operation.action == "play":
            sounds = [selected] if child else before["sounds"]
            if not sounds:
                raise ValueError("Playlist contains no tracks")
            store = LocalAssets(settings.foundry_local_asset_mount)
            for sound in sounds:
                path = sound["path"]
                if not path.startswith("assets/"):
                    raise ValueError("Playback only supports approved assets")
                dependencies[path] = (
                    await asyncio.to_thread(store.inspect, path.removeprefix("assets/"))
                ).sha256
        changes = {"playing": operation.action == "play"}
    elif isinstance(operation, SceneAudio):
        if root != "Scene" or child:
            raise ValueError("Scene audio requires an exact Scene UUID")
        if operation.playlist_uuid:
            if validate_uuid(operation.playlist_uuid) != ("Playlist", None):
                raise ValueError("Select an exact Playlist")
            playlist = await read(relay, operation.playlist_uuid, client_id)
            dependencies[operation.playlist_uuid] = fingerprint(playlist)
            if operation.track_uuid and operation.track_uuid not in {
                f"{operation.playlist_uuid}.PlaylistSound.{s['_id']}"
                for s in playlist["sounds"]
            }:
                raise ValueError("Scene track must belong to the selected Playlist")
        elif operation.track_uuid:
            raise ValueError("Scene track requires its Playlist")
        changes = {
            "playlist": operation.playlist_uuid.split(".")[1]
            if operation.playlist_uuid
            else None,
            "playlistSound": operation.track_uuid.split(".")[-1]
            if operation.track_uuid
            else None,
        }
    elif isinstance(operation, Delete):
        if root == "Scene":
            raise ValueError("Scene deletion uses the existing Scene-specific tools")
        if kind == "Folder":
            if before["type"] not in {kind.value for kind in FolderDocumentType}:
                raise ValueError("Unsupported folder document type")
            folders = await relay.list_world_folders(
                [FolderDocumentType(before["type"])], client_id=client_id
            )
            folder = next((f for f in folders if f.uuid == target), None)
            if (
                folder is None
                or folder.entities
                or any(f.parent_folder == before["_id"] for f in folders)
            ):
                raise ValueError(
                    "Folder deletion requires an empty folder without child folders"
                )
            dependencies["folders"] = fingerprint([f.model_dump() for f in folders])
        if root == "Playlist" and (
            before.get("playing") or any(s.get("playing") for s in before["sounds"])
        ):
            raise ValueError("Stop playback before deletion")
        if not child and root in COLLECTIONS:
            collection, child_kind = COLLECTIONS[root]
            affected += [
                f"{target}.{child_kind}.{d['_id']}" for d in before[collection]
            ]
            if root == "JournalEntry" and before.get("categories"):
                raise ValueError(
                    "Remove Journal categories explicitly outside this tool before deleting"
                )
        warnings.append(
            "Permanent deletion; exact target and all listed embedded UUIDs require explicit user approval"
        )
    digest = fingerprint(
        {
            "request": request.model_dump(mode="json"),
            "before": before,
            "dependencies": dependencies,
            "changes": changes,
        }
    )
    return CampaignPreview(
        action=operation.action,
        target_uuid=target,
        parent_uuid=parent,
        document_type=kind,
        before=before,
        changes=changes,
        dependencies=dependencies,
        affected_uuids=affected,
        expected_sha256=digest,
        warnings=warnings,
    )


def compare_patch(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    mismatches = []
    for key, value in expected.items():
        if key in {c[0] for c in COLLECTIONS.values()}:
            rows = {r["_id"]: r for r in actual.get(key, [])}
            for row in value:
                mismatches += verify_canvas_fields(
                    row, rows.get(row["_id"]), f"{key}.{row['_id']}"
                )
        else:
            mismatches += verify_canvas_fields(value, actual.get(key), key)
    return mismatches


async def apply(
    request: CampaignRequest,
    expected_sha256: str,
    client_id: str,
    relay: RelayClient,
    settings: Settings,
) -> CampaignResult:
    async with WRITE_LOCK:
        plan = await context(request, client_id, relay, settings)
        if not secrets.compare_digest(plan.expected_sha256, expected_sha256):
            raise ValueError(
                "Preview is stale; no write performed. Request a fresh preview"
            )
        op = request.operation
        target = plan.target_uuid
        changes = plan.changes
        before = plan.before
        status = "updated"
        roll = None
        result_uuids: list[str] = []
        try:
            if isinstance(op, Create):
                status = "created"
                if plan.parent_uuid:
                    root = plan.parent_uuid.split(".")[0]
                    collection, child_kind = COLLECTIONS[root]
                    # Foundry upserts an id-less child without replacing existing siblings.
                    await write_update(
                        relay, plan.parent_uuid, {collection: [changes]}, client_id
                    )
                    after_parent = await read(relay, plan.parent_uuid, client_id)
                    ids = {d["_id"] for d in before[collection]}
                    added = [d for d in after_parent[collection] if d["_id"] not in ids]
                    if len(added) != 1:
                        return CampaignResult(
                            status="partial",
                            uuid=plan.parent_uuid,
                            verified=False,
                            mismatches=["expected exactly one generated child"],
                            data=after_parent,
                        )
                    target = f"{plan.parent_uuid}.{child_kind}.{added[0]['_id']}"
                    after = added[0]
                    mismatches = compare_patch(changes, after)
                    for prior in before[collection]:
                        current = next(
                            (
                                d
                                for d in after_parent[collection]
                                if d["_id"] == prior["_id"]
                            ),
                            None,
                        )
                        mismatches += verify_canvas_fields(
                            prior, current, f"preserved.{prior['_id']}"
                        )
                else:
                    payload = checked(
                        await relay._post_json(
                            "/create",
                            {
                                "entityType": plan.document_type,
                                "data": changes,
                                "folder": changes.get("folder"),
                            },
                            {"clientId": client_id},
                        )
                    )
                    target = payload.get("uuid")
                    if not isinstance(target, str) or validate_uuid(target) != (
                        plan.document_type,
                        None,
                    ):
                        raise RelayError("Create returned no exact generated UUID")
                    after = await read(relay, target, client_id)
                    mismatches = compare_patch(changes, after)
            elif isinstance(op, Delete):
                assert target
                if plan.document_type == "Folder":
                    checked(
                        await relay._delete_json(
                            "/delete-folder",
                            {
                                "folderId": target.split(".")[1],
                                "deleteAll": "false",
                                "clientId": client_id,
                            },
                        )
                    )
                else:
                    checked(
                        await relay._delete_json(
                            "/delete", {"uuid": target, "clientId": client_id}
                        )
                    )
                if plan.parent_uuid:
                    after = await read(relay, plan.parent_uuid, client_id)
                    collection = COLLECTIONS[target.split(".")[0]][0]
                    expected_ids = {r["_id"] for r in before[collection]} - {
                        target.split(".")[-1]
                    }
                    mismatches = (
                        []
                        if {r["_id"] for r in after[collection]} == expected_ids
                        else ["remaining child identities"]
                    )
                else:
                    # The installed relay returns HTTP 400 for missing UUIDs.
                    # As in the Scene tools, confirm absence through a successful
                    # bounded discovery read; never treat a transport error as absence.
                    if plan.document_type == "Folder":
                        remaining = await relay.list_world_folders(
                            [FolderDocumentType(before["type"])], client_id=client_id
                        )
                        mismatches = (
                            ["folder still present"]
                            if any(f.uuid == target for f in remaining)
                            else []
                        )
                    else:
                        matches = await relay.search_entities(
                            query=before["name"],
                            document_type=DocumentType(plan.document_type),
                            exclude_compendiums=True,
                            limit=100,
                            client_id=client_id,
                        )
                        mismatches = (
                            ["deleted UUID still present or absence unconfirmed"]
                            if len(matches) >= 100
                            or any(m.uuid == target for m in matches)
                            else []
                        )
                    after = {}
                status = "deleted"
            elif isinstance(op, TableOperation) and op.action == "draw":
                assert target
                available = [
                    r
                    for r in before["results"]
                    if before["replacement"] or not r["drawn"]
                ]
                sample = secrets.randbelow(
                    sum(r["range"][1] - r["range"][0] + 1 for r in available)
                )
                chosen = available[0]
                for row in available:
                    width = row["range"][1] - row["range"][0] + 1
                    if sample < width:
                        chosen = row
                        break
                    sample -= width
                roll = chosen["range"][0] + sample
                result_uuids = [f"{target}.TableResult.{chosen['_id']}"]
                changes = (
                    {"results": [{"_id": chosen["_id"], "drawn": True}]}
                    if not before["replacement"]
                    else {}
                )
                if changes:
                    await write_update(relay, target, changes, client_id)
                after = await read(relay, target, client_id)
                mismatches = compare_patch(changes, after)
                status = "drawn"
            elif isinstance(op, Playback):
                assert target
                playlist_uuid = plan.parent_uuid or target
                if op.action == "play":
                    body = {"playlistId": playlist_uuid.split(".")[1]}
                    if plan.parent_uuid:
                        body["soundId"] = target.split(".")[-1]
                    checked(
                        await relay._post_json(
                            "/playlist/play", body, {"clientId": client_id}
                        )
                    )
                elif plan.parent_uuid:
                    await write_update(
                        relay, target, {"playing": False, "pausedTime": 0}, client_id
                    )
                else:
                    checked(
                        await relay._post_json(
                            "/playlist/stop",
                            {"playlistId": target.split(".")[1]},
                            {"clientId": client_id},
                        )
                    )
                after = await read(relay, target, client_id)
                mismatches = compare_patch(changes, after)
                if (
                    op.action == "stop"
                    and not plan.parent_uuid
                    and any(s["playing"] for s in after["sounds"])
                ):
                    mismatches.append("tracks still playing")
            else:
                assert target
                current = (
                    await read(relay, target, client_id) if plan.parent_uuid else before
                )
                if not compare_patch(changes, current):
                    return CampaignResult(
                        status="unchanged", uuid=target, verified=True, data=current
                    )
                await write_update(relay, target, changes, client_id)
                after = await read(relay, target, client_id)
                mismatches = compare_patch(changes, after)
        except (RelayError, ValueError, TypeError, KeyError) as error:
            logger.warning("campaign_uncertain action=%s uuid=%s", op.action, target)
            return CampaignResult(
                status="partial",
                uuid=target or plan.parent_uuid,
                verified=False,
                mismatches=[
                    "Write outcome uncertain; read the exact target before any retry"
                ],
                data={"error_type": type(error).__name__},
            )
        logger.info(
            "campaign_result action=%s uuid=%s verified=%s",
            op.action,
            target,
            not mismatches,
        )
        return CampaignResult(
            status="partial" if mismatches else status,
            uuid=target,
            verified=not mismatches,
            mismatches=mismatches,
            data=after,
            roll=roll,
            result_uuids=result_uuids,
        )


def register_campaign_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def get_foundry_campaign_content(uuid: str, client_id: str) -> dict[str, Any]:
        """Read exact campaign content, sort, ownership, archive and playback state."""
        try:
            return await read(RelayClient(get_settings()), uuid, client_id)
        except (ValueError, RelayError) as error:
            raise ToolError(str(error)) from error

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_campaign_change(
        request: CampaignRequest, client_id: str
    ) -> CampaignPreview:
        """Preview a typed campaign change; no writes. Deletions list every affected UUID."""
        settings = get_settings()
        try:
            return await context(request, client_id, RelayClient(settings), settings)
        except (ValueError, RelayError) as error:
            raise ToolError(str(error)) from error
        except OSError as error:
            raise ToolError(
                "Approved asset could not be read; check its existence and mount"
            ) from error

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False
        )
    )
    async def apply_foundry_campaign_change(
        request: CampaignRequest, expected_sha256: str, client_id: str
    ) -> CampaignResult:
        """Apply one checksum-bound campaign change and read back. Explicit user approval is required for all UUIDs listed by deletion previews. Never retry uncertain writes automatically."""
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise ToolError("Provide the SHA-256 from the exact preview")
        settings = get_settings()
        try:
            return await apply(
                request, expected_sha256, client_id, RelayClient(settings), settings
            )
        except (ValueError, RelayError) as error:
            raise ToolError(str(error)) from error
        except OSError as error:
            raise ToolError(
                "Approved asset could not be read; check its existence and mount"
            ) from error
