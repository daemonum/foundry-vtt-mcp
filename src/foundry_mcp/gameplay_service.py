"""State-bound gameplay writes; no arbitrary routes or native method selection."""

import asyncio
import html
import json
import re
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from foundry_mcp.campaign import fingerprint
from foundry_mcp.campaign_service import compare_patch
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.gameplay import response, verify_world
from foundry_mcp.gameplay_actions import (
    ChatDelete,
    ChatPost,
    CombatAction,
    CombatAdd,
    CombatantChange,
    CombatCreate,
    CombatRound,
    GameplayPreview,
    GameplayRequest,
    GameplayResult,
    Roll,
)
from foundry_mcp.relay import RelayClient, RelayError

# ponytail: single-replica serialization; durable multi-process operations are deferred.
WRITE_LOCK = asyncio.Lock()
PROTOCOL = "foundry-mcp-gameplay-1"


async def read(relay: RelayClient, uuid: str, client: str) -> dict[str, Any]:
    if not re.fullmatch(
        r"(?:Actor|Scene|Combat|ChatMessage)\.[A-Za-z0-9]{16}(?:\.(?:Token|Actor|Item|Combatant)\.[A-Za-z0-9]{16}){0,3}",
        uuid,
    ):
        raise ValueError("Exact gameplay document UUID required")
    p = response(
        await relay._get_json("/get", {"clientId": client, "uuid": uuid}),
        "entity-result",
    )
    d = p.get("data")
    if (
        p.get("uuid") != uuid
        or not isinstance(d, dict)
        or d.get("_id") != uuid.split(".")[-1]
    ):
        raise RelayError("Gameplay document identity mismatch")
    return {k: v for k, v in d.items() if k != "_stats"}


async def bridge(relay: RelayClient, client: str, world: str) -> dict[str, Any]:
    p = response(
        await relay._get_json("/gameplay/status", {"clientId": client}),
        "mcp-gameplay-status-result",
    )
    d = p.get("data", {})
    if (
        d.get("protocol") != PROTOCOL
        or d.get("world_id") != world
        or not isinstance(d.get("combats"), list)
    ):
        raise ValueError("The paired GM browser must load the matching gameplay bridge")
    if len(d["combats"]) > 100:
        raise ValueError("Too many encounters")
    return d


async def preview(
    request: GameplayRequest, client: str, relay: RelayClient, settings: Settings
) -> GameplayPreview:
    await verify_world(relay, settings, client)
    world = settings.foundry_local_asset_world_id
    assert world
    native = await bridge(relay, client, world)
    op = request.operation
    before: dict[str, Any] = {}
    changes: dict[str, Any] = {}
    deps: dict[str, Any] = {"protocol": PROTOCOL}
    affected: list[str] = []
    warnings: list[str] = []
    publication = op.publication if isinstance(op, (ChatPost, Roll)) else None
    if publication:
        users = response(
            await relay._get_json("/users", {"clientId": client}), "get-users-result"
        ).get("data")
        if not isinstance(users, list) or any(
            not any(u.get("id") == uid for u in users) for uid in publication.recipients
        ):
            raise ValueError("All whisper recipients must be existing exact users")
        deps["users"] = fingerprint(
            [{k: u.get(k) for k in ("id", "name", "role")} for u in users]
        )
        warnings.append(
            "Publish to "
            + (
                "all world users"
                if publication.visibility == "public"
                else "the exact whisper recipients"
            )
        )
    if isinstance(op, ChatPost):
        links = []
        for link in op.links:
            entity = await relay.get_entity(link.uuid, client)
            if entity.uuid != link.uuid:
                raise ValueError("Linked document identity mismatch")
            deps[link.uuid] = fingerprint(entity.model_dump())
            links.append(f"@UUID[{link.uuid}]{{{link.label}}}")
        changes = {
            "content": html.escape(op.text)
            + ("<br>" + " ".join(links) if links else ""),
            "whisper": op.publication.recipients,
            "style": 0,
        }
    elif isinstance(op, ChatDelete):
        before = await read(relay, op.uuid, client)
        affected = [op.uuid]
        warnings.append("Delete this exact chat message permanently")
    elif isinstance(op, Roll):
        changes = op.model_dump(exclude={"action", "publication"}, exclude_none=True)
        if op.actor_uuid:
            before = await read(relay, op.actor_uuid, client)
            affected = [op.actor_uuid]
        if op.activity_id:
            assert op.item_uuid
            item = next(
                (
                    v
                    for v in before.get("items", [])
                    if v.get("_id") == op.item_uuid.split(".")[-1]
                ),
                None,
            )
            activity = (
                item.get("system", {}).get("activities", {}).get(op.activity_id)
                if item
                else None
            )
            expected = {
                "attack": {"attack"},
                "damage": {"attack", "damage", "save"},
                "healing": {"heal"},
            }[op.kind]
            if not activity or activity.get("type") not in expected:
                raise ValueError("Selected activity is absent or has the wrong type")
            assert item
            if native.get("target_uuids"):
                raise ValueError("Clear current targets before isolated activity rolls")
            deps["targets"] = []
            affected += [op.item_uuid]
            if op.kind == "attack":
                affected += [
                    f"{op.actor_uuid}.Item.{i['_id']}"
                    for i in before.get("items", [])
                    if i.get("_id") != item["_id"]
                ]
                warnings.append(
                    "Native attack may consume ammunition/thrown quantity, delete depleted auto-destroy items, and store roll preferences; exact Actor inventory is part of this preview"
                )
        warnings.append(
            "Native dice evaluation is random; an uncertain result must never be automatically rerolled. Installed game hooks may run"
        )
    else:
        listing = native["combats"]
        deps["combats"] = fingerprint(listing)
        if isinstance(op, CombatCreate):
            if any(
                e["source"].get("name", "").casefold() == op.name.casefold()
                for e in listing
            ):
                raise ValueError("An exact encounter name exists; select its UUID")
            scene = await read(relay, op.scene_uuid, client)
            deps[op.scene_uuid] = fingerprint(scene)
            changes = {
                "name": op.name,
                "scene": op.scene_uuid.split(".")[1],
                "active": False,
                "round": 0,
                "turn": None,
                "combatants": [],
            }
        else:
            uuid = ".".join(op.uuid.split(".")[:2])
            selected = next((e for e in listing if e.get("uuid") == uuid), None)
            if not selected:
                raise ValueError("Exact encounter is absent")
            before = selected["source"]
            if (
                before.get("_id") != uuid.split(".")[1]
                or len(before.get("combatants", [])) > 100
            ):
                raise ValueError("Encounter identity or size invalid")
            affected = [uuid]
            # Read all participating Actors, including unlinked synthetic Actors.
            for c in before.get("combatants", []):
                actor_id = c.get("actorId")
                scene_id, token_id = c.get("sceneId"), c.get("tokenId")
                if scene_id and token_id:
                    token_uuid = f"Scene.{scene_id}.Token.{token_id}"
                    token = await read(relay, token_uuid, client)
                    actor_id = actor_id or token.get("actorId")
                    actor_uuid = (
                        f"Actor.{actor_id}"
                        if token.get("actorLink")
                        else f"{token_uuid}.Actor.{actor_id}"
                    )
                    if actor_id:
                        actor = await read(relay, actor_uuid, client)
                        deps[actor_uuid] = fingerprint(actor)
                        affected.append(actor_uuid)
            if isinstance(op, CombatAdd):
                token = await read(relay, op.token_uuid, client)
                if op.token_uuid.split(".")[1] != before.get("scene") or not token.get(
                    "actorId"
                ):
                    raise ValueError("Select an Actor token in the encounter's Scene")
                if any(
                    c.get("tokenId") == token["_id"]
                    and c.get("sceneId") == before["scene"]
                    for c in before.get("combatants", [])
                ):
                    raise ValueError("Token already participates in this encounter")
                if len(before.get("combatants", [])) >= 100:
                    raise ValueError("Combatant limit reached")
                deps[op.token_uuid] = fingerprint(token)
                changes = {
                    "combatants": [
                        {
                            "tokenId": token["_id"],
                            "sceneId": before["scene"],
                            "actorId": token["actorId"],
                        }
                    ]
                }
            elif isinstance(op, CombatantChange):
                c = next(
                    (
                        v
                        for v in before.get("combatants", [])
                        if v["_id"] == op.uuid.split(".")[-1]
                    ),
                    None,
                )
                if not c:
                    raise ValueError("Exact combatant is absent")
                affected.append(op.uuid)
                if op.action == "initiative_set":
                    changes = {"initiative": op.initiative}
                if op.action == "defeated":
                    changes = {"defeated": op.defeated}
                if op.action == "initiative_roll":
                    warnings.append(
                        "Evaluate native initiative and set this combatant; no automatic chat publication or group initiative roll"
                    )
                if op.action == "combatant_remove":
                    warnings.append(
                        "Remove this exact combatant; native exit hooks can expire Actor effects"
                    )
            elif isinstance(op, CombatRound):
                if op.turn is not None and (
                    op.turn >= len(selected["turn_uuids"]) or op.round == 0
                ):
                    raise ValueError(
                        "Turn must identify an existing initiative position in a started round"
                    )
                changes = {"round": op.round, "turn": op.turn}
                warnings.append(
                    "Set round/turn directly; unlike native advance/rewind this does not advance world time"
                )
            elif isinstance(op, CombatAction):
                if op.action == "combat_select":
                    changes = {"active": True}
                    affected += [
                        e["uuid"]
                        for e in listing
                        if e["source"].get("active") and e["uuid"] != uuid
                    ]
                elif op.action == "combat_start":
                    if before.get("round") != 0 or not before.get("combatants"):
                        raise ValueError(
                            "Start requires an unstarted encounter with combatants"
                        )
                    changes = {"round": 1, "turn": 0}
                elif op.action == "combat_end":
                    affected += [
                        f"{uuid}.Combatant.{c['_id']}"
                        for c in before.get("combatants", [])
                    ]
                    if before.get("groups"):
                        affected += [
                            f"{uuid}.CombatantGroup.{g['_id']}"
                            for g in before["groups"]
                        ]
                    warnings.append(
                        "Ending permanently deletes the encounter and its embedded combatants/groups"
                    )
                elif not before.get("combatants"):
                    raise ValueError("Native turn control requires combatants")
            warnings.append(
                "Native combat lifecycle may change world time, recover resources and expire Actor effects; participating Actors are included in the preview"
            )
    fields = {
        "request": request,
        "client_id": client,
        "world_id": world,
        "before": before,
        "dependencies": deps,
        "changes": changes,
        "affected_uuids": sorted(set(affected)),
        "warnings": warnings,
    }
    digest = fingerprint({**fields, "request": request.model_dump(mode="json")})
    return GameplayPreview(**fields, sha256=digest)


async def update(
    relay: RelayClient, uuid: str, changes: dict[str, Any], client: str
) -> None:
    response(
        await relay._put_json(
            "/update", {"data": changes}, {"uuid": uuid, "clientId": client}
        ),
        "update-result",
    )


async def create(
    relay: RelayClient, kind: str, changes: dict[str, Any], client: str
) -> str:
    p = response(
        await relay._post_json(
            "/create",
            {"entityType": kind, "data": changes, "keepId": False},
            {"clientId": client},
        ),
        "create-result",
    )
    uuid = p.get("uuid", "")
    if not re.fullmatch(re.escape(kind) + r"\.[A-Za-z0-9]{16}", uuid):
        raise RelayError("Created document identity unknown; discover before retry")
    return uuid


async def apply(
    request: GameplayRequest,
    expected: str,
    client: str,
    relay: RelayClient,
    settings: Settings,
) -> GameplayResult:
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Exact preview SHA-256 required")
    async with WRITE_LOCK:
        p = await preview(request, client, relay, settings)
        if p.sha256 != expected:
            raise ValueError("Gameplay preview is stale; read and preview again")
        op = request.operation
        target = getattr(op, "uuid", None)
        result: dict[str, Any] = {}
        message_uuid = None
        try:
            if isinstance(op, ChatPost):
                target = await create(relay, "ChatMessage", p.changes, client)
                result = await read(relay, target, client)
                if compare_patch(p.changes, result):
                    raise RelayError("Chat read-back mismatch")
                message_uuid = target
            elif isinstance(op, ChatDelete):
                response(
                    await relay._delete_json(
                        "/chat/" + op.uuid.split(".")[1], {"clientId": client}
                    ),
                    "chat-delete-result",
                )
                state = await bridge(relay, client, p.world_id)
                if (
                    not isinstance(state.get("message_ids"), list)
                    or op.uuid.split(".")[1] in state["message_ids"]
                ):
                    raise RelayError("Chat deletion absence not verified")
                result = {"deleted_uuid": op.uuid}
            elif isinstance(op, Roll):
                r = response(
                    await relay._post_json(
                        "/gameplay/roll", {"request": p.changes}, {"clientId": client}
                    ),
                    "mcp-gameplay-roll-result",
                )["data"]
                if r.get("protocol") != PROTOCOL or not r.get("rolls"):
                    raise RelayError("Native roll result invalid")
                result = r
                if op.actor_uuid:
                    after = await read(relay, op.actor_uuid, client)
                    result["actor_before"] = p.before
                    result["actor_after"] = after
                    target = op.actor_uuid
                if op.publication:
                    changes: dict[str, Any] = {
                        "content": "",
                        "style": 0,
                        "whisper": op.publication.recipients,
                        "rolls": [
                            json.dumps(r["json"])
                            if isinstance(r["json"], dict)
                            else r["json"]
                            for r in result["rolls"]
                        ],
                    }
                    message_uuid = await create(relay, "ChatMessage", changes, client)
                    msg = await read(relay, message_uuid, client)
                    if msg.get("whisper") != changes["whisper"] or len(
                        msg.get("rolls", [])
                    ) != len(changes["rolls"]):
                        raise RelayError("Roll message read-back mismatch")
                    result["message"] = msg
            elif isinstance(op, CombatCreate):
                target = await create(relay, "Combat", p.changes, client)
                result = await read(relay, target, client)
                if compare_patch(p.changes, result):
                    raise RelayError("Encounter read-back mismatch")
            else:
                assert target
                root = ".".join(target.split(".")[:2])
                if op.action in ("combat_end", "combatant_remove"):
                    response(
                        await relay._delete_json(
                            "/delete", {"clientId": client, "uuid": target}
                        ),
                        "delete-result",
                    )
                    state = await bridge(relay, client, p.world_id)
                    encounter = next(
                        (e for e in state["combats"] if e["uuid"] == root), None
                    )
                    if op.action == "combat_end":
                        if encounter:
                            raise RelayError("Encounter remains after end")
                        result = {"deleted_uuid": root}
                    else:
                        if not encounter or any(
                            c["_id"] == target.split(".")[-1]
                            for c in encounter["source"]["combatants"]
                        ):
                            raise RelayError("Combatant deletion not verified")
                        result = encounter
                elif op.action in (
                    "next_turn",
                    "previous_turn",
                    "next_round",
                    "previous_round",
                ):
                    path = {
                        "next_turn": "next-turn",
                        "previous_turn": "last-turn",
                        "next_round": "next-round",
                        "previous_round": "last-round",
                    }[op.action]
                    reply = response(
                        await relay._post_json(
                            "/gameplay/" + path,
                            {"encounterId": root.split(".")[1]},
                            {"clientId": client},
                        ),
                        path + "-result",
                    )
                    if reply.get("encounterId") != root.split(".")[1]:
                        raise RelayError("Turn response encounter mismatch")
                    result = await read(relay, root, client)
                    if result.get("round") != reply.get("currentRound") or result.get(
                        "turn"
                    ) != reply.get("currentTurn"):
                        raise RelayError("Turn read-back mismatch")
                elif op.action in ("combat_start", "initiative_roll"):
                    change = {
                        "action": "start"
                        if op.action == "combat_start"
                        else "initiative",
                        "combat_uuid": root,
                    }
                    if op.action == "initiative_roll":
                        change["combatant_id"] = target.split(".")[-1]
                    reply = response(
                        await relay._post_json(
                            "/gameplay/combat",
                            {"request": change},
                            {"clientId": client},
                        ),
                        "mcp-gameplay-combat-result",
                    )["data"]
                    result = await read(relay, root, client)
                    if fingerprint(result) != fingerprint(
                        {k: v for k, v in reply["source"].items() if k != "_stats"}
                    ):
                        raise RelayError("Native combat read-back mismatch")
                else:
                    before = await read(relay, target, client)
                    if not isinstance(op, CombatAdd) and not compare_patch(
                        p.changes, before
                    ):
                        return GameplayResult(
                            status="unchanged", verified=True, uuid=target, data=before
                        )
                    await update(relay, target, p.changes, client)
                    result = await read(relay, root, client)
                    if isinstance(op, CombatAdd):
                        matching = [
                            c
                            for c in result["combatants"]
                            if c.get("tokenId") == op.token_uuid.split(".")[-1]
                            and c.get("sceneId") == op.token_uuid.split(".")[1]
                        ]
                        if len(matching) != 1:
                            raise RelayError("Token add read-back mismatch")
                        target = root + ".Combatant." + matching[0]["_id"]
                    else:
                        selected = (
                            await read(relay, target, client)
                            if isinstance(op, CombatantChange)
                            else result
                        )
                        if compare_patch(p.changes, selected):
                            raise RelayError("Gameplay update read-back mismatch")
                # Return native order and post-operation encounter state.
                result["encounters_after"] = (await bridge(relay, client, p.world_id))[
                    "combats"
                ]
            return GameplayResult(
                status="verified",
                verified=True,
                uuid=target,
                data=result,
                message_uuid=message_uuid,
            )
        except (RelayError, ValueError, TypeError, KeyError):
            return GameplayResult(
                status="partial",
                verified=False,
                uuid=target,
                data=result,
                message_uuid=message_uuid,
                diagnostics=[
                    "Outcome uncertain; inspect exact targets before retrying. Never automatically repeat a roll or write"
                ],
            )


def register_gameplay_write_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def preview_foundry_gameplay(
        request: GameplayRequest, client_id: str
    ) -> GameplayPreview:
        """Preview one gameplay operation, exact targets and native side effects without rolling or writing."""
        settings = get_settings()
        try:
            return await preview(request, client_id, RelayClient(settings), settings)
        except (ValueError, RelayError):
            raise ToolError(
                "Gameplay preview unavailable: verify bridge, world, exact targets and input"
            ) from None

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False
        )
    )
    async def apply_foundry_gameplay(
        request: GameplayRequest, expected_sha256: str, client_id: str
    ) -> GameplayResult:
        """Apply an approved exact gameplay preview and verify state. Chat publication and destructive/native resource effects require explicit user authorization. Never retry an uncertain result automatically."""
        settings = get_settings()
        try:
            return await apply(
                request, expected_sha256, client_id, RelayClient(settings), settings
            )
        except (ValueError, RelayError):
            raise ToolError(
                "Gameplay apply rejected: obtain a fresh valid preview for the exact world and targets"
            ) from None
