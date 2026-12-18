"""MCP server exposing safe Foundry VTT tools."""

import asyncio
import errno
import fnmatch
import secrets
from typing import Any, Literal

import psycopg
import uvicorn
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from foundry_mcp import __version__
from foundry_mcp.artwork import (
    ArtworkPlan,
    ArtworkRequest,
    ArtworkResult,
    PrototypeTokenPatch,
    TexturePatch,
    plan_artwork,
    verify_artwork,
)
from foundry_mcp.assets import (
    MAX_IMAGE_BASE64_CHARACTERS,
    AssetCategory,
    AssetFolderResult,
    AssetImageValidation,
    AssetListing,
    AssetUploadResult,
    PrepareAssetUploadInput,
    ValidateAssetImageInput,
    validate_asset_image,
)
from foundry_mcp.audio import register_audio_tools
from foundry_mcp.authoring import (
    CompleteNpcAuthoringPlan,
    CompleteNpcAuthoringRequest,
    build_authoring_plan,
)
from foundry_mcp.campaign_service import register_campaign_tools
from foundry_mcp.canvas import (
    CanvasCreatePlan,
    CanvasCreateRequest,
    CanvasCreateResult,
    CanvasDeletionResult,
    CanvasMutationPlan,
    CanvasUpdateRequest,
    CanvasUpdateResult,
    canvas_asset_paths,
    plan_canvas_create,
    plan_canvas_deletion,
    plan_canvas_update,
    verify_canvas_fields,
)
from foundry_mcp.catalog import npc_catalog
from foundry_mcp.config import Settings, get_settings
from foundry_mcp.fastpath import (
    NpcArtworkFastPathPlan,
    NpcArtworkFastPathRequest,
    NpcArtworkFastPathResult,
    plan_npc_artwork_fast_path,
    prepared_fast_path_token,
    upload_or_reuse,
)
from foundry_mcp.gameplay import register_gameplay_tools
from foundry_mcp.gameplay_service import register_gameplay_write_tools
from foundry_mcp.library import register_library_tools
from foundry_mcp.lifecycle import register_lifecycle_tools
from foundry_mcp.local_assets import (
    LocalAssetContent,
    LocalAssetDeletion,
    LocalAssetInfo,
    LocalAssets,
)
from foundry_mcp.npc import CreateNpcInput
from foundry_mcp.operations import (
    CompleteNpcOperationResult,
)
from foundry_mcp.operations import (
    create_complete_npc as execute_complete_npc,
)
from foundry_mcp.relay import (
    CanvasDocumentType,
    ConnectedSession,
    DocumentType,
    EntityResult,
    FolderDocumentType,
    NpcCreationResult,
    RelayClient,
    RelayError,
    SearchResult,
    WorldFolder,
    WorldInfo,
)
from foundry_mcp.scene import (
    SceneClonePlan,
    SceneCloneRequest,
    SceneCloneResult,
    SceneConfigurationPlan,
    SceneCreateRequest,
    SceneLifecyclePlan,
    SceneLifecycleResult,
    SceneMutationResult,
    SceneSummary,
    SceneUpdateRequest,
    TokenDeletionResult,
    TokenMutationPlan,
    TokenPlacementPlan,
    TokenPlacementRequest,
    TokenPlacementResult,
    TokenUpdateRequest,
    TokenUpdateResult,
    plan_scene_clone,
    plan_scene_create,
    plan_scene_lifecycle,
    plan_scene_update,
    plan_token_deletion,
    plan_token_placement,
    plan_token_update,
    scene_clone_source,
    scene_create_source,
    scene_update_source,
    summarize_placed_token,
    summarize_scene,
    verify_scene_changes,
    verify_scene_clone,
    verify_token_changes,
    verify_token_placement,
)
from foundry_mcp.service_status import RequestBudget
from foundry_mcp.service_status import health as service_health
from foundry_mcp.visuals import NoteCreateInput, NoteUpdatePatch
from foundry_mcp.workflows import register_workflow_tools

mcp = MCPServer(
    "Foundry VTT",
    version=__version__,
    instructions=(
        "Tools for interacting with the user's Foundry VTT world through "
        "their private ThreeHats relay."
    ),
)


class BearerAuthMiddleware:
    """Require one configured bearer token for the MCP HTTP endpoint."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.authorization = f"Bearer {token}"

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        if scope["type"] != "http" or scope["path"] in ("/healthz", "/readyz"):
            await self.app(scope, receive, send)
            return

        authorization = Headers(scope=scope).get("authorization", "")
        if not secrets.compare_digest(authorization, self.authorization):
            response = JSONResponse(
                {"error": "Unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


@mcp.custom_route("/healthz", methods=["GET"])
async def health_check(request: Request) -> Response:
    """Report process health without exposing Foundry or secret information."""

    return JSONResponse({"status": "ok"})


@mcp.custom_route("/readyz", methods=["GET"])
async def readiness_check(request: Request) -> Response:
    """Check local durable-state readiness; GM/relay health is separately authenticated."""
    from foundry_mcp.workflows import store

    settings = get_settings()
    try:
        ledger = store(settings)
        with ledger.connect() as db:
            db.execute("UPDATE metadata SET version=version WHERE singleton")
        return JSONResponse({"status": "ready"})
    except (ValueError, OSError, psycopg.Error):
        return JSONResponse({"status": "unavailable"}, status_code=503)


def create_http_app(settings: Settings) -> ASGIApp:
    """Create the authenticated Streamable HTTP application."""

    token = settings.require_http_bearer_token().get_secret_value()
    transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=settings.foundry_mcp_allowed_hosts,
        allowed_origins=settings.foundry_mcp_allowed_origins,
    )
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        max_request_body_size=2 * MAX_IMAGE_BASE64_CHARACTERS + 131072,
        transport_security=transport_security,
        host=settings.foundry_mcp_host,
    )
    return BearerAuthMiddleware(
        RequestBudget(app, settings.foundry_mcp_requests_per_minute), token
    )


@mcp.tool()
async def list_connected_foundry_sessions() -> list[ConnectedSession]:
    """List Foundry browser sessions known to the private relay."""

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.list_connected_sessions()
    except RelayError as error:
        raise RuntimeError(str(error)) from error


def _asset_error(error: Exception) -> str:
    # Never return host filesystem paths through OS exception messages.
    if isinstance(error, OSError) and error.errno == errno.ESTALE:
        return "NFS returned a stale file handle; refresh the mount before retrying."
    return (
        "Filesystem operation refused or unavailable."
        if isinstance(error, OSError)
        else str(error)
    )


async def _local_assets(settings: Settings, client_id: str | None) -> LocalAssets:
    if not settings.foundry_local_asset_world_id:
        raise ValueError("FOUNDRY_LOCAL_ASSET_WORLD_ID must be configured.")
    world = await RelayClient(settings).get_world_info(client_id=client_id)
    if world.world.id != settings.foundry_local_asset_world_id:
        raise ValueError("Selected world does not own the configured assets export.")
    return LocalAssets(
        settings.foundry_local_asset_mount,
        category_root=settings.foundry_asset_category_root,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def inspect_foundry_asset(
    path: str, client_id: str | None = None
) -> LocalAssetInfo:
    """Inspect one root-relative file (e.g. npcs/goblin/token.webp) before deletion.

    Returns size and SHA-256, never file contents. Maximum size is 100 MiB.
    """
    try:
        store = await _local_assets(get_settings(), client_id)
        return await asyncio.to_thread(store.inspect, path)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def retrieve_foundry_asset(
    path: str, client_id: str | None = None
) -> LocalAssetContent:
    """Retrieve exact asset bytes as base64 with size and checksum; maximum 10 MiB.

    path is relative to assets/. Does not normalize or change the stored file.
    """
    try:
        store = await _local_assets(get_settings(), client_id)
        return await asyncio.to_thread(store.retrieve, path)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def replace_foundry_asset(
    path: str,
    expected_current_sha256: str,
    request: PrepareAssetUploadInput,
    client_id: str,
) -> AssetUploadResult:
    """Replace ONE explicitly approved WebP path with an explicitly reviewed image.

    Requires both the inspected old checksum and reviewed new image checksum.
    Existing references keep this path and will display the replacement. Both
    upload and deletion must be enabled. Stop concurrent NAS edits; no automatic
    retries. No category/folder in request: path selects the exact target.
    """
    settings = get_settings()
    if (
        not settings.foundry_asset_upload_enabled
        or not settings.foundry_asset_delete_enabled
    ):
        raise RuntimeError("Asset replacement requires upload and deletion enabled.")
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(
            store.replace, path, expected_current_sha256, request
        )
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(
            "Replacement failed; inspect before retrying. " + _asset_error(error)
        ) from error


def _check_artwork_paths(store: LocalAssets, paths: list[str]) -> None:
    for path in paths:
        relative = path.removeprefix("assets/")
        if "*" in relative:
            folder, _, pattern = relative.rpartition("/")
            matches = [
                entry
                for entry in store.listing(None, folder or None).entries
                if entry.type == "file" and fnmatch.fnmatchcase(entry.name, pattern)
            ]
            if not matches:
                raise ValueError("Random artwork pattern has no matching assets")
            for match in matches:
                store.inspect(match.path.removeprefix("assets/"))
        else:
            store.inspect(relative)


async def _artwork_context(
    request: ArtworkRequest, client_id: str
) -> tuple[RelayClient, dict, ArtworkPlan]:
    settings = get_settings()
    relay = RelayClient(settings)
    world = await relay.get_world_info(client_id)
    if (
        not settings.foundry_local_asset_world_id
        or world.world.id != settings.foundry_local_asset_world_id
    ):
        raise ValueError("Selected world does not own the configured assets export.")
    if world.foundry_version != "14.368":
        raise ValueError("Prototype authoring is verified for Foundry 14.368 only")
    entity = await relay.get_entity(request.actor_uuid, client_id)
    if entity.document_type != "Actor" or entity.uuid != request.actor_uuid:
        raise ValueError("Expected the selected world Actor")
    current = entity.data.model_dump(by_alias=True)
    plan = plan_artwork(request, current)
    store = LocalAssets(settings.foundry_local_asset_mount)
    await asyncio.to_thread(_check_artwork_paths, store, plan.asset_paths)
    return relay, current, plan


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_actor_artwork(
    request: ArtworkRequest, client_id: str
) -> ArtworkPlan:
    """Read one Actor and validate portrait/prototype changes without writing.

    Paths must already exist beneath assets/. Returns the current artwork-state
    checksum for the separate update. Omitted settings are preserved. Detection
    modes patch named entries; disable a mode with enabled=false. Prototype v14
    excludes elevation, position, grid shape/snapping and placed-token locked.
    """
    try:
        _, _, plan = await _artwork_context(request, client_id)
        return plan
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def update_foundry_actor_artwork(
    request: ArtworkRequest, expected_sha256: str, client_id: str
) -> ArtworkResult:
    """Apply an explicitly requested portrait/prototype change after preview.

    Requires preview's artwork-state checksum. Does not upload an image or change
    existing Scene tokens. Reads the Actor back and checks all requested fields
    and existing untouched artwork settings. Stop concurrent Actor edits. No
    automatic retries when the outcome is partial or uncertain.
    """
    try:
        relay, before, plan = await _artwork_context(request, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Actor artwork changed since preview; preview again")
        if not verify_artwork(before, before, plan.changes):
            return ArtworkResult(
                actor_uuid=request.actor_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                changes=plan.changes,
            )
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error
    try:
        await relay.update_actor_artwork(
            request,
            client_id,
            preserve_texture=before.get("prototypeToken", {})
            .get("texture", {})
            .get("src"),
        )
        after = await relay.get_entity(request.actor_uuid, client_id)
        mismatches = verify_artwork(
            before, after.data.model_dump(by_alias=True), plan.changes
        )
    except RelayError:
        return ArtworkResult(
            actor_uuid=request.actor_uuid,
            status="partial",
            verified=False,
            mismatches=[
                "Write or read-back outcome uncertain; inspect the Actor before retrying"
            ],
            changes=plan.changes,
        )
    return ArtworkResult(
        actor_uuid=request.actor_uuid,
        status="partial" if mismatches else "updated",
        verified=not mismatches,
        mismatches=mismatches,
        changes=plan.changes,
    )


async def _npc_artwork_fast_path_context(
    request: NpcArtworkFastPathRequest, client_id: str
) -> tuple[Settings, RelayClient, LocalAssets, dict, NpcArtworkFastPathPlan]:
    settings = get_settings()
    relay = RelayClient(settings)
    world = await relay.get_world_info(client_id)
    if (
        not settings.foundry_local_asset_world_id
        or world.world.id != settings.foundry_local_asset_world_id
    ):
        raise ValueError("Selected world does not own the configured assets export.")
    if world.foundry_version != "14.368":
        raise ValueError("Prototype authoring is verified for Foundry 14.368 only")
    entity = await relay.get_entity(request.actor_uuid, client_id)
    if entity.document_type != "Actor" or entity.uuid != request.actor_uuid:
        raise ValueError("Expected the selected world Actor")
    current = entity.data.model_dump(by_alias=True)
    store = LocalAssets(
        settings.foundry_local_asset_mount,
        category_root=settings.foundry_asset_category_root,
    )
    plan = await asyncio.to_thread(
        plan_npc_artwork_fast_path,
        request,
        current,
        settings.foundry_asset_category_root,
    )
    return settings, relay, store, current, plan


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_npc_artwork_fast_path(
    request: NpcArtworkFastPathRequest, client_id: str
) -> NpcArtworkFastPathPlan:
    """Preview an existing NPC's portrait and transparent token as one bundle.

    This validates and normalizes both exact images, confirms the selected Actor,
    and returns one checksum binding both files, destinations, and Actor artwork
    state. It writes nothing. Show both rendered images to the user before asking
    them to authorize the separate finalization call.
    """
    try:
        _, _, _, _, plan = await _npc_artwork_fast_path_context(request, client_id)
        return plan
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=True,
        openWorldHint=True,
    )
)
async def finalize_foundry_npc_artwork_fast_path(
    request: NpcArtworkFastPathRequest,
    expected_sha256: str,
    client_id: str,
) -> NpcArtworkFastPathResult:
    """Upload and attach one explicitly approved portrait/token bundle.

    Call only after the user reviews both exact rendered images and explicitly
    approves this finalization. The preview checksum binds both normalized files,
    their destinations, and the Actor's prior artwork state. Exact existing files
    are reused on an explicitly requested retry; different bytes are never replaced.
    """
    settings = get_settings()
    if not settings.foundry_asset_upload_enabled:
        raise RuntimeError("Asset upload is disabled by server configuration.")
    try:
        _, relay, store, before, plan = await _npc_artwork_fast_path_context(
            request, client_id
        )
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("NPC artwork bundle changed since preview; preview again")
        portrait, token = await asyncio.to_thread(
            lambda: (
                upload_or_reuse(
                    store,
                    request.portrait,
                    plan.portrait,
                    AssetCategory.NPCS,
                    request.folder,
                ),
                upload_or_reuse(
                    store,
                    prepared_fast_path_token(request),
                    plan.token,
                    AssetCategory.NPCS,
                    request.folder,
                ),
            )
        )
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(
            "Fast-path upload failed; one exact file may already exist. "
            + _asset_error(error)
        ) from error

    artwork_request = ArtworkRequest(
        actor_uuid=request.actor_uuid,
        portrait=plan.portrait_path,
        prototype_token=PrototypeTokenPatch(
            texture=TexturePatch(src=plan.token_path, fit="contain")
        ),
    )
    if not verify_artwork(before, before, plan.artwork.changes):
        artwork = ArtworkResult(
            actor_uuid=request.actor_uuid,
            status="unchanged",
            verified=True,
            mismatches=[],
            changes=plan.artwork.changes,
        )
        return NpcArtworkFastPathResult(
            actor_uuid=request.actor_uuid,
            status="unchanged",
            portrait=portrait,
            token=token,
            artwork=artwork,
        )
    try:
        await relay.update_actor_artwork(
            artwork_request,
            client_id,
            preserve_texture=before.get("prototypeToken", {})
            .get("texture", {})
            .get("src"),
        )
        after = await relay.get_entity(request.actor_uuid, client_id)
        mismatches = verify_artwork(
            before, after.data.model_dump(by_alias=True), plan.artwork.changes
        )
    except RelayError:
        mismatches = [
            "Artwork write or read-back outcome uncertain; inspect before retrying"
        ]
    artwork = ArtworkResult(
        actor_uuid=request.actor_uuid,
        status="partial" if mismatches else "updated",
        verified=not mismatches,
        mismatches=mismatches,
        changes=plan.artwork.changes,
    )
    return NpcArtworkFastPathResult(
        actor_uuid=request.actor_uuid,
        status="partial" if mismatches else "updated",
        portrait=portrait,
        token=token,
        artwork=artwork,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def delete_foundry_asset(
    path: str, expected_sha256: str, client_id: str
) -> LocalAssetDeletion:
    """Permanently delete ONE explicitly user-selected asset after inspection.

    Requires its inspected SHA-256 and explicit user authorization for the exact
    path. Paths are relative to assets/, not absolute or URLs. No recursive
    deletion, automatic cleanup, reference repair, or automatic retries. Deleting
    a referenced image breaks its Foundry links. Concurrent NAS edits must stop.
    """
    settings = get_settings()
    if not settings.foundry_asset_delete_enabled:
        raise RuntimeError("Asset deletion is disabled by server configuration.")
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(store.delete, path, expected_sha256)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(
            "Deletion failed; inspect before retrying. " + _asset_error(error)
        ) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def delete_foundry_asset_folder(
    folder: str, client_id: str
) -> LocalAssetDeletion:
    """Delete ONE explicitly requested empty asset folder; never delete its contents.

    The root itself cannot be removed. Do not retry uncertain outcomes automatically.
    """
    settings = get_settings()
    if not settings.foundry_asset_delete_enabled:
        raise RuntimeError("Asset deletion is disabled by server configuration.")
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(store.delete_folder, folder)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool()
async def list_foundry_assets(
    category: AssetCategory | None = None,
    client_id: str | None = None,
    folder: str | None = None,
) -> AssetListing:
    """List the configured asset root or one relative folder without reading contents.

    The category is translated to a server-controlled path beneath the
    server-configured storage source and world asset root. An optional safe relative folder may navigate
    within that category. Callers cannot supply a storage source or raw
    filesystem path, and every listing remains non-recursive.

    Args:
        category: Optional maps/scenes/players/npcs/monsters/handouts/audio/tiles shortcut; omit to start at the world asset root.
        client_id: Optional relay client ID for installations with multiple worlds.
        folder: Relative folder beneath the root (or beneath the category if supplied).
    """
    settings = get_settings()
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(store.listing, category, folder)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError("Asset listing failed: " + _asset_error(error)) from error


@mcp.tool()
def preview_foundry_asset_image(
    request: ValidateAssetImageInput,
) -> AssetImageValidation:
    """Validate image bytes and preview safe metadata without uploading them.

    This tool performs no relay call and writes no file. It accepts strict
    base64 content for PNG, JPEG, or WebP images, derives the actual format and
    dimensions from a full decode, applies EXIF orientation, and converts to
    lossless WebP in memory. Returns metadata and SHA-256 of the converted
    bytes, not an image display or upload approval. Upload requires the separate,
    disabled-by-default upload tool after explicit image review. Artwork
    assignment is a separate operation.

    Args:
        request: Untrusted image content, proposed filename, and MIME type.
    """
    try:
        return validate_asset_image(request)
    except ValueError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=True,
    )
)
async def upload_foundry_asset(
    request: PrepareAssetUploadInput,
    client_id: str,
) -> AssetUploadResult:
    """Upload an explicitly reviewed image to an approved category destination.

    Disabled by default through server configuration. Call only after the user
    has viewed the exact image and explicitly requested upload to this destination.
    The expected SHA-256 binds converted image bytes to the reviewed preview.
    Writes only to the mounted assets export, refuses overwrites, and verifies
    stored bytes. Missing folders must be created explicitly. Never retry an
    uncertain write automatically. Does not assign artwork.

    Args:
        request: Image, expected preview checksum, category, and optional folder.
        client_id: Explicit paired Foundry client selected for this upload.
    """
    settings = get_settings()
    if not settings.foundry_asset_upload_enabled:
        raise RuntimeError("Asset upload is disabled by server configuration.")
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(store.upload, request)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(
            "Upload failed; inspect destination before retrying. " + _asset_error(error)
        ) from error


@mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=True,
    )
)
async def create_foundry_asset_folder(folder: str, client_id: str) -> AssetFolderResult:
    """Create a requested asset folder, including missing parents.

    folder must contain exactly category/name, e.g. maps/dungeons. Never accepts
    an absolute path, a different world, or a storage source. Explicitly request
    folder creation; upload does not create missing folders automatically.
    An uncertain result may leave some directories created; never auto-retry.
    """
    settings = get_settings()
    if not settings.foundry_asset_upload_enabled:
        raise RuntimeError("Asset upload is disabled by server configuration.")
    try:
        store = await _local_assets(settings, client_id)
        return await asyncio.to_thread(store.create_folder, folder)
    except (RelayError, ValueError, OSError) as error:
        raise RuntimeError(
            "Folder creation failed; parents may exist. " + _asset_error(error)
        ) from error


@mcp.tool()
async def get_foundry_world_info(client_id: str | None = None) -> WorldInfo:
    """Get read-only metadata for a connected Foundry world.

    Args:
        client_id: Optional relay client ID. Omit it when the API key is bound
            to one world or only one Foundry client is connected.
    """

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.get_world_info(client_id=client_id)
    except RelayError as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
async def search_foundry_entities(
    query: str | None = None,
    document_type: DocumentType | None = None,
    subtype: str | None = None,
    exclude_compendiums: bool = False,
    limit: int = 25,
    client_id: str | None = None,
) -> list[SearchResult]:
    """Search Foundry documents without retrieving their complete contents.

    Args:
        query: Optional text contained in the document's searchable fields.
        document_type: Optional Foundry document category, such as Actor or Item.
        subtype: Optional system subtype, such as npc, weapon, or spell.
        exclude_compendiums: Exclude packaged compendium content when true.
        limit: Maximum results to return. Must be between 1 and 100.
        client_id: Optional relay client ID for installations with multiple worlds.
    """

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.search_entities(
            query=query,
            document_type=document_type,
            subtype=subtype,
            exclude_compendiums=exclude_compendiums,
            limit=limit,
            client_id=client_id,
        )
    except (RelayError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
async def get_foundry_entity(
    uuid: str,
    client_id: str | None = None,
) -> EntityResult:
    """Get one read-only Foundry document using a UUID returned by search.

    Args:
        uuid: Foundry document UUID, such as Actor.abc123 or a compendium UUID.
        client_id: Optional relay client ID for installations with multiple worlds.
    """

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.get_entity(uuid=uuid, client_id=client_id)
    except (RelayError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_foundry_scene_summary(
    scene_uuid: str,
    client_id: str,
) -> SceneSummary:
    """Summarize one exact world Scene for safe canvas planning.

    Returns dimensions, grid, levels, asset references, canvas-document counts,
    exact embedded-document UUIDs, and a stable checksum of the complete Scene
    authoring state. It writes nothing. The checksum excludes Foundry's generated
    thumbnail and fog-reset timestamp.
    """

    settings = get_settings()
    relay = RelayClient(settings)
    try:
        world = await relay.get_world_info(client_id)
        if world.foundry_version != "14.368":
            raise ValueError("Scene summaries are verified for Foundry 14.368 only")
        if (
            settings.foundry_local_asset_world_id
            and world.world.id != settings.foundry_local_asset_world_id
        ):
            raise ValueError("Selected world does not match the configured world")
        entity = await relay.get_entity(scene_uuid, client_id)
        if entity.document_type != "Scene" or entity.uuid != scene_uuid:
            raise ValueError("Expected the selected world Scene")
        return summarize_scene(
            entity.uuid,
            entity.data.model_dump(by_alias=True),
        )
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


def _validate_scene_world(settings: Settings, world: WorldInfo) -> None:
    if world.foundry_version != "14.368":
        raise ValueError("Scene authoring is verified for Foundry 14.368 only")
    if (
        settings.foundry_local_asset_world_id
        and world.world.id != settings.foundry_local_asset_world_id
    ):
        raise ValueError("Selected world does not match the configured world")


async def _check_scene_plan_dependencies(
    settings: Settings,
    relay: RelayClient,
    plan: SceneConfigurationPlan,
    folder_uuid: str | None,
    client_id: str,
) -> None:
    checks = []
    if folder_uuid is not None:
        checks.append(
            relay.list_world_folders(
                document_types=[FolderDocumentType.SCENE], client_id=client_id
            )
        )
    folders = (await asyncio.gather(*checks))[0] if checks else None
    if folders is not None and not any(
        folder.uuid == folder_uuid for folder in folders
    ):
        raise ValueError("The requested Scene folder does not exist in this world")
    if plan.asset_paths:
        store = LocalAssets(settings.foundry_local_asset_mount)
        await asyncio.gather(
            *(
                asyncio.to_thread(store.inspect, path.removeprefix("assets/"))
                for path in plan.asset_paths
            )
        )


async def _scene_create_context(
    request: SceneCreateRequest,
    client_id: str,
) -> tuple[RelayClient, SceneConfigurationPlan]:
    settings = get_settings()
    relay = RelayClient(settings)
    plan = plan_scene_create(request)
    world, matches = await asyncio.gather(
        relay.get_world_info(client_id),
        relay.search_entities(
            query=request.name,
            document_type=DocumentType.SCENE,
            exclude_compendiums=True,
            limit=100,
            client_id=client_id,
        ),
    )
    _validate_scene_world(settings, world)
    if any(match.name.casefold() == request.name.casefold() for match in matches):
        raise ValueError("A world Scene with this exact name already exists")
    await _check_scene_plan_dependencies(
        settings, relay, plan, request.folder_uuid, client_id
    )
    return relay, plan


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_scene_create(
    request: SceneCreateRequest,
    client_id: str,
) -> SceneConfigurationPlan:
    """Validate and preview one new Scene without writing anything.

    Checks the exact world, an exact case-insensitive Scene-name collision, an
    optional Scene folder and referenced assets. The returned checksum binds the
    normalized request for a future create call. Activation is not included.
    """

    try:
        _, plan = await _scene_create_context(request, client_id)
        return plan
    except (RelayError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


async def _scene_update_context(
    request: SceneUpdateRequest,
    client_id: str,
) -> tuple[RelayClient, SceneConfigurationPlan, dict]:
    settings = get_settings()
    relay = RelayClient(settings)
    world, entity = await asyncio.gather(
        relay.get_world_info(client_id),
        relay.get_entity(request.scene_uuid, client_id),
    )
    _validate_scene_world(settings, world)
    if entity.document_type != "Scene" or entity.uuid != request.scene_uuid:
        raise ValueError("Expected the selected world Scene")
    before = entity.data.model_dump(by_alias=True)
    plan = plan_scene_update(request, before)
    folder_uuid = (
        request.patch.folder_uuid
        if "folder_uuid" in request.patch.model_fields_set
        else None
    )
    await _check_scene_plan_dependencies(settings, relay, plan, folder_uuid, client_id)
    return relay, plan, before


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_scene_update(
    request: SceneUpdateRequest,
    client_id: str,
) -> SceneConfigurationPlan:
    """Preview a modeled update to one exact Scene without writing anything.

    Reads the world and Scene concurrently, validates the selected level, folder
    and assets, and returns the current Scene-state checksum. No update endpoint
    is called.
    """

    try:
        _, plan, _ = await _scene_update_context(request, client_id)
        return plan
    except (RelayError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def create_foundry_scene(
    request: SceneCreateRequest,
    expected_sha256: str,
    client_id: str,
) -> SceneMutationResult:
    """Create and verify one Scene after its exact preview is approved.

    Repeats all read-only dependency checks immediately before writing. The
    checksum must match the normalized preview. Foundry generates all document
    IDs. This does not activate the Scene or create additional canvas documents.
    """

    try:
        relay, plan = await _scene_create_context(request, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Scene create request differs from its preview")
        source = scene_create_source(request)
        created = await relay.create_scene_source(source, client_id)
        after = await relay.get_entity(created.uuid, client_id)
        actual = after.data.model_dump(by_alias=True)
        mismatches = verify_scene_changes(source, actual, created=True)
        summary = summarize_scene(after.uuid, actual)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Scene creation or read-back was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return SceneMutationResult(
        scene_uuid=created.uuid,
        status="partial" if mismatches else "created",
        verified=not mismatches,
        mismatches=mismatches,
        summary=summary,
    )


async def _scene_clone_context(
    request: SceneCloneRequest,
    client_id: str,
) -> tuple[RelayClient, SceneClonePlan, dict[str, Any]]:
    settings = get_settings()
    relay = RelayClient(settings)
    world, entity, matches = await asyncio.gather(
        relay.get_world_info(client_id),
        relay.get_entity(request.source_scene_uuid, client_id),
        relay.search_entities(
            query=request.name,
            document_type=DocumentType.SCENE,
            exclude_compendiums=True,
            limit=100,
            client_id=client_id,
        ),
    )
    _validate_scene_world(settings, world)
    if entity.document_type != "Scene" or entity.uuid != request.source_scene_uuid:
        raise ValueError("Expected the selected source Scene")
    if any(match.name.casefold() == request.name.casefold() for match in matches):
        raise ValueError("A world Scene with this exact clone name already exists")
    before = entity.data.model_dump(by_alias=True)
    plan = plan_scene_clone(request, before)
    if plan.target_folder_uuid is not None:
        folders = await relay.list_world_folders(
            document_types=[FolderDocumentType.SCENE], client_id=client_id
        )
        if not any(folder.uuid == plan.target_folder_uuid for folder in folders):
            raise ValueError("The requested Scene folder does not exist in this world")
    return relay, plan, before


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_scene_clone(
    request: SceneCloneRequest,
    client_id: str,
) -> SceneClonePlan:
    """Preview cloning one exact Scene to a unique inactive Scene."""

    try:
        _, plan, _ = await _scene_clone_context(request, client_id)
        return plan
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def clone_foundry_scene(
    request: SceneCloneRequest,
    expected_sha256: str,
    client_id: str,
) -> SceneCloneResult:
    """Clone and verify one exact Scene after a checksum-bound preview."""

    try:
        relay, plan, before = await _scene_clone_context(request, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Source Scene changed since clone preview")
        source = scene_clone_source(request, before)
        created = await relay.create_scene_source(source, client_id)
        entity = await relay.get_entity(created.uuid, client_id)
        if entity.document_type != "Scene" or entity.uuid != created.uuid:
            raise ValueError("Expected the newly cloned Scene")
        after = entity.data.model_dump(by_alias=True)
        mismatches = verify_scene_clone(request, before, after)
        summary = summarize_scene(created.uuid, after)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Scene clone or read-back was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return SceneCloneResult(
        source_scene_uuid=request.source_scene_uuid,
        scene_uuid=created.uuid,
        status="partial" if mismatches else "created",
        verified=not mismatches,
        mismatches=mismatches,
        summary=summary,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def update_foundry_scene(
    request: SceneUpdateRequest,
    expected_sha256: str,
    client_id: str,
) -> SceneMutationResult:
    """Apply and verify one exact Scene configuration update after preview.

    The current-state checksum must still match. Modeled root Scene fields and
    one exact existing level may be updated through the live-proven Scene route.
    """

    try:
        relay, plan, before_data = await _scene_update_context(request, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Scene changed since preview; preview it again")
        source = scene_update_source(request.patch, before_data)
        if not verify_scene_changes(source, before_data):
            return SceneMutationResult(
                scene_uuid=request.scene_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                summary=summarize_scene(request.scene_uuid, before_data),
            )
        await relay.update_scene_source(request.scene_uuid, source, client_id)
        after = await relay.get_entity(request.scene_uuid, client_id)
        actual = after.data.model_dump(by_alias=True)
        mismatches = verify_scene_changes(source, actual)
        summary = summarize_scene(request.scene_uuid, actual)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Scene update or read-back was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return SceneMutationResult(
        scene_uuid=request.scene_uuid,
        status="partial" if mismatches else "updated",
        verified=not mismatches,
        mismatches=mismatches,
        summary=summary,
    )


async def _scene_lifecycle_context(
    scene_uuid: str,
    operation: Literal["activate", "deactivate", "delete"],
    client_id: str,
) -> tuple[RelayClient, SceneLifecyclePlan, SceneSummary]:
    settings = get_settings()
    relay = RelayClient(settings)
    world, entity = await asyncio.gather(
        relay.get_world_info(client_id),
        relay.get_entity(scene_uuid, client_id),
    )
    _validate_scene_world(settings, world)
    if entity.document_type != "Scene" or entity.uuid != scene_uuid:
        raise ValueError("Expected the selected world Scene")
    summary = summarize_scene(scene_uuid, entity.data.model_dump(by_alias=True))
    plan = plan_scene_lifecycle(
        operation,
        summary,
        world.active_scene.id if world.active_scene else None,
    )
    return relay, plan, summary


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_scene_activation(
    scene_uuid: str,
    active: bool,
    client_id: str,
) -> SceneLifecyclePlan:
    """Preview activating or deactivating one exact Scene without writing."""

    try:
        _, plan, _ = await _scene_lifecycle_context(
            scene_uuid, "activate" if active else "deactivate", client_id
        )
        return plan
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def set_foundry_scene_active(
    scene_uuid: str,
    active: bool,
    expected_sha256: str,
    client_id: str,
) -> SceneLifecycleResult:
    """Activate or deactivate one exact Scene after checksum-bound preview."""

    operation: Literal["activate", "deactivate"] = (
        "activate" if active else "deactivate"
    )
    try:
        relay, plan, before = await _scene_lifecycle_context(
            scene_uuid, operation, client_id
        )
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Scene activation plan is stale; preview it again")
        if before.active == active:
            return SceneLifecycleResult(
                scene_uuid=scene_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                summary=before,
            )
        if active:
            await relay.activate_scene(scene_uuid, client_id)
        else:
            await relay.update_scene_source(scene_uuid, {"active": False}, client_id)
        world, entity = await asyncio.gather(
            relay.get_world_info(client_id), relay.get_entity(scene_uuid, client_id)
        )
        after = summarize_scene(scene_uuid, entity.data.model_dump(by_alias=True))
        active_id = world.active_scene.id if world.active_scene else None
        mismatches = []
        if after.active != active:
            mismatches.append("active")
        if active and active_id != after.id:
            mismatches.append("world.active_scene")
        if not active and active_id == after.id:
            mismatches.append("world.active_scene")
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Scene activation outcome was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return SceneLifecycleResult(
        scene_uuid=scene_uuid,
        status="partial" if mismatches else "activated" if active else "deactivated",
        verified=not mismatches,
        mismatches=mismatches,
        summary=after,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_scene_delete(
    scene_uuid: str,
    client_id: str,
) -> SceneLifecyclePlan:
    """Preview deletion of one exact inactive Scene without writing."""

    try:
        _, plan, _ = await _scene_lifecycle_context(scene_uuid, "delete", client_id)
        return plan
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def delete_foundry_scene(
    scene_uuid: str,
    expected_sha256: str,
    client_id: str,
) -> SceneLifecycleResult:
    """Delete one exact inactive Scene after checksum-bound preview."""

    try:
        relay, plan, _ = await _scene_lifecycle_context(scene_uuid, "delete", client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Scene deletion plan is stale; preview it again")
        await relay.delete_scene(scene_uuid, client_id)
        matches = await relay.search_entities(
            query=plan.scene_name,
            document_type=DocumentType.SCENE,
            exclude_compendiums=True,
            limit=100,
            client_id=client_id,
        )
        mismatches = (
            ["scene"] if any(item.uuid == scene_uuid for item in matches) else []
        )
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(
            "Scene deletion outcome was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return SceneLifecycleResult(
        scene_uuid=scene_uuid,
        status="partial" if mismatches else "deleted",
        verified=not mismatches,
        mismatches=mismatches,
    )


async def _token_placement_context(
    request: TokenPlacementRequest, client_id: str
) -> tuple[RelayClient, TokenPlacementPlan]:
    settings = get_settings()
    relay = RelayClient(settings)
    world = await relay.get_world_info(client_id)
    scene_entity = await relay.get_entity(request.scene_uuid, client_id)
    actor_entity = await relay.get_entity(request.actor_uuid, client_id)
    _validate_scene_world(settings, world)
    if scene_entity.document_type != "Scene":
        raise ValueError("Expected the selected world Scene")
    if actor_entity.document_type != "Actor":
        raise ValueError("Expected the selected world Actor")
    scene_data = scene_entity.data.model_dump(by_alias=True)
    actor_data = actor_entity.data.model_dump(by_alias=True)
    scene = summarize_scene(request.scene_uuid, scene_data)
    return relay, plan_token_placement(request, scene, scene_data, actor_data)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_token_placement(
    request: TokenPlacementRequest, client_id: str
) -> TokenPlacementPlan:
    """Preview one Actor-backed token placement without writing."""

    try:
        _, plan = await _token_placement_context(request, client_id)
        return plan
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def place_foundry_token(
    request: TokenPlacementRequest,
    expected_sha256: str,
    client_id: str,
) -> TokenPlacementResult:
    """Place one token after a checksum-bound preview and verify it by ID."""

    try:
        relay, plan = await _token_placement_context(request, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Token placement plan is stale; preview it again")
        if plan.duplicate_token_uuid:
            token_id = plan.duplicate_token_uuid.rsplit(".", maxsplit=1)[-1]
            stored = await relay.get_canvas_documents(
                request.scene_uuid,
                CanvasDocumentType.TOKENS,
                client_id,
                token_id,
            )
            token = summarize_placed_token(request.scene_uuid, stored[0])
            return TokenPlacementResult(
                scene_uuid=request.scene_uuid,
                token_uuid=token.token_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                token=token,
            )

        created = await relay.create_canvas_document(
            request.scene_uuid,
            CanvasDocumentType.TOKENS,
            plan.normalized,
            client_id,
        )
        if len(created) != 1:
            raise RelayError("The Foundry relay returned the wrong token count.")
        token_id = created[0]["_id"]
        stored = await relay.get_canvas_documents(
            request.scene_uuid,
            CanvasDocumentType.TOKENS,
            client_id,
            token_id,
        )
        if len(stored) != 1:
            raise RelayError("The created Foundry token could not be read back.")
        mismatches = verify_token_placement(plan.normalized, stored[0])
        token = summarize_placed_token(request.scene_uuid, stored[0])
    except (RelayError, TypeError, ValueError, IndexError) as error:
        raise RuntimeError(
            "Token placement outcome was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return TokenPlacementResult(
        scene_uuid=request.scene_uuid,
        token_uuid=token.token_uuid,
        status="partial" if mismatches else "created",
        verified=not mismatches,
        mismatches=mismatches,
        token=token,
    )


async def _canvas_scene_context(
    scene_uuid: str, client_id: str
) -> tuple[RelayClient, SceneSummary, dict[str, Any]]:
    settings = get_settings()
    relay = RelayClient(settings)
    world = await relay.get_world_info(client_id)
    scene_entity = await relay.get_entity(scene_uuid, client_id)
    _validate_scene_world(settings, world)
    if scene_entity.document_type != "Scene":
        raise ValueError("Expected the selected world Scene")
    scene_data = scene_entity.data.model_dump(by_alias=True)
    return relay, summarize_scene(scene_uuid, scene_data), scene_data


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_token_update(
    request: TokenUpdateRequest, client_id: str
) -> TokenMutationPlan:
    """Preview a bounded update to one exact placed token without writing."""

    try:
        _, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        return plan_token_update(request, scene, scene_data)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def update_foundry_token(
    request: TokenUpdateRequest,
    expected_sha256: str,
    client_id: str,
) -> TokenUpdateResult:
    """Update one exact placed token after a checksum-bound preview."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        plan = plan_token_update(request, scene, scene_data)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Token update plan is stale; preview it again")
        if not plan.normalized:
            return TokenUpdateResult(
                scene_uuid=request.scene_uuid,
                token_uuid=request.token_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                token=plan.current,
            )

        token_id = request.token_uuid.rsplit(".", maxsplit=1)[-1]
        updated = await relay.update_canvas_document(
            request.scene_uuid,
            CanvasDocumentType.TOKENS,
            token_id,
            plan.normalized,
            client_id,
        )
        if len(updated) != 1:
            raise RelayError("The Foundry relay returned the wrong token count.")
        stored = await relay.get_canvas_documents(
            request.scene_uuid,
            CanvasDocumentType.TOKENS,
            client_id,
            token_id,
        )
        if len(stored) != 1:
            raise RelayError("The updated Foundry token could not be read back.")
        mismatches = verify_token_changes(plan.normalized, stored[0])
        token = summarize_placed_token(request.scene_uuid, stored[0])
    except (RelayError, TypeError, ValueError, IndexError) as error:
        raise RuntimeError(
            "Token update outcome was uncertain; inspect before retrying. " + str(error)
        ) from error
    return TokenUpdateResult(
        scene_uuid=request.scene_uuid,
        token_uuid=token.token_uuid,
        status="partial" if mismatches else "updated",
        verified=not mismatches,
        mismatches=mismatches,
        token=token,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_token_deletion(
    scene_uuid: str, token_uuid: str, client_id: str
) -> TokenMutationPlan:
    """Preview deletion of one exact placed token without writing."""

    try:
        _, scene, scene_data = await _canvas_scene_context(scene_uuid, client_id)
        return plan_token_deletion(scene_uuid, token_uuid, scene, scene_data)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def delete_foundry_token(
    scene_uuid: str,
    token_uuid: str,
    expected_sha256: str,
    client_id: str,
) -> TokenDeletionResult:
    """Delete one exact placed token after a checksum-bound preview."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(scene_uuid, client_id)
        plan = plan_token_deletion(scene_uuid, token_uuid, scene, scene_data)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Token deletion plan is stale; preview it again")
        token_id = token_uuid.rsplit(".", maxsplit=1)[-1]
        await relay.delete_canvas_document(
            scene_uuid,
            CanvasDocumentType.TOKENS,
            token_id,
            client_id,
        )
        stored = await relay.get_canvas_documents(
            scene_uuid,
            CanvasDocumentType.TOKENS,
            client_id,
        )
        mismatches = (
            ["token"] if any(item.get("_id") == token_id for item in stored) else []
        )
    except (RelayError, TypeError, ValueError, IndexError) as error:
        raise RuntimeError(
            "Token deletion outcome was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return TokenDeletionResult(
        scene_uuid=scene_uuid,
        token_uuid=token_uuid,
        status="partial" if mismatches else "deleted",
        verified=not mismatches,
        mismatches=mismatches,
    )


async def _check_canvas_create_dependencies(
    relay: RelayClient,
    request: CanvasCreateRequest,
    plan: CanvasCreatePlan,
    client_id: str,
) -> None:
    paths = canvas_asset_paths(plan)
    checks: list[Any] = []
    if paths:
        store = LocalAssets(get_settings().foundry_local_asset_mount)
        checks.extend(
            asyncio.to_thread(store.inspect, path.removeprefix("assets/"))
            for path in paths
        )
    if isinstance(request.document, NoteCreateInput):
        checks.append(relay.get_entity(request.document.journal_uuid, client_id))
    results = await asyncio.gather(*checks)
    if isinstance(request.document, NoteCreateInput):
        journal = results[-1]
        if not isinstance(journal, EntityResult) or (
            journal.uuid != request.document.journal_uuid
            or journal.document_type not in {"JournalEntry", "JournalEntryPage"}
        ):
            raise ValueError("Map Note must link to the selected Journal document")


async def _check_canvas_update_dependencies(
    relay: RelayClient,
    request: CanvasUpdateRequest,
    plan: CanvasMutationPlan,
    client_id: str,
) -> None:
    path = plan.normalized.get("path")
    texture = plan.normalized.get("texture")
    if isinstance(texture, dict) and isinstance(texture.get("src"), str):
        path = texture["src"]
    if isinstance(path, str) and path.startswith("assets/"):
        store = LocalAssets(get_settings().foundry_local_asset_mount)
        await asyncio.to_thread(store.inspect, path.removeprefix("assets/"))
    if (
        isinstance(request.patch, NoteUpdatePatch)
        and "journal_uuid" in request.patch.model_fields_set
    ):
        assert request.patch.journal_uuid is not None
        journal = await relay.get_entity(request.patch.journal_uuid, client_id)
        if journal.uuid != request.patch.journal_uuid or journal.document_type not in {
            "JournalEntry",
            "JournalEntryPage",
        }:
            raise ValueError("Map Note must link to the selected Journal document")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_canvas_document_create(
    request: CanvasCreateRequest, client_id: str
) -> CanvasCreatePlan:
    """Preview one typed Wall, light, sound, visual, Note, or Region creation."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        plan = plan_canvas_create(request, scene, scene_data)
        await _check_canvas_create_dependencies(relay, request, plan, client_id)
        return plan
    except (RelayError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def create_foundry_canvas_document(
    request: CanvasCreateRequest,
    expected_sha256: str,
    client_id: str,
) -> CanvasCreateResult:
    """Create one typed canvas document after a checksum-bound preview."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        plan = plan_canvas_create(request, scene, scene_data)
        await _check_canvas_create_dependencies(relay, request, plan, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Canvas creation plan is stale; preview it again")
        document_type = CanvasDocumentType(plan.collection)
        if plan.duplicate_document_uuid:
            document_id = plan.duplicate_document_uuid.rsplit(".", maxsplit=1)[-1]
            stored = await relay.get_canvas_documents(
                request.scene_uuid, document_type, client_id, document_id
            )
            mismatches = verify_canvas_fields(plan.normalized, stored[0])
            return CanvasCreateResult(
                scene_uuid=request.scene_uuid,
                document_uuid=plan.duplicate_document_uuid,
                status="partial" if mismatches else "unchanged",
                verified=not mismatches,
                mismatches=mismatches,
                stored=stored[0],
            )

        created = await relay.create_canvas_document(
            request.scene_uuid,
            document_type,
            plan.normalized,
            client_id,
        )
        if len(created) != 1:
            raise RelayError("The Foundry relay returned the wrong document count.")
        document_id = created[0]["_id"]
        stored = await relay.get_canvas_documents(
            request.scene_uuid, document_type, client_id, document_id
        )
        if len(stored) != 1:
            raise RelayError("The created canvas document could not be read back.")
        mismatches = verify_canvas_fields(plan.normalized, stored[0])
        document_uuid = f"{request.scene_uuid}.{plan.document_name}.{document_id}"
    except (
        RelayError,
        TypeError,
        ValueError,
        IndexError,
        KeyError,
        OSError,
    ) as error:
        raise RuntimeError(
            "Canvas creation outcome was uncertain; inspect before retrying. "
            + _asset_error(error)
        ) from error
    return CanvasCreateResult(
        scene_uuid=request.scene_uuid,
        document_uuid=document_uuid,
        status="partial" if mismatches else "created",
        verified=not mismatches,
        mismatches=mismatches,
        stored=stored[0],
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_canvas_document_update(
    request: CanvasUpdateRequest, client_id: str
) -> CanvasMutationPlan:
    """Preview a typed update to one exact supported canvas document."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        plan = plan_canvas_update(request, scene, scene_data)
        await _check_canvas_update_dependencies(relay, request, plan, client_id)
        return plan
    except (RelayError, TypeError, ValueError, OSError) as error:
        raise RuntimeError(_asset_error(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
async def update_foundry_canvas_document(
    request: CanvasUpdateRequest,
    expected_sha256: str,
    client_id: str,
) -> CanvasUpdateResult:
    """Update one exact supported canvas document after a bound preview."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(
            request.scene_uuid, client_id
        )
        plan = plan_canvas_update(request, scene, scene_data)
        await _check_canvas_update_dependencies(relay, request, plan, client_id)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Canvas update plan is stale; preview it again")
        if not plan.normalized:
            return CanvasUpdateResult(
                scene_uuid=request.scene_uuid,
                document_uuid=request.document_uuid,
                status="unchanged",
                verified=True,
                mismatches=[],
                stored=plan.current,
            )
        document_id = request.document_uuid.rsplit(".", maxsplit=1)[-1]
        document_type = CanvasDocumentType(plan.collection)
        updated = await relay.update_canvas_document(
            request.scene_uuid,
            document_type,
            document_id,
            plan.normalized,
            client_id,
        )
        if len(updated) != 1:
            raise RelayError("The Foundry relay returned the wrong document count.")
        stored = await relay.get_canvas_documents(
            request.scene_uuid, document_type, client_id, document_id
        )
        if len(stored) != 1:
            raise RelayError("The updated canvas document could not be read back.")
        mismatches = verify_canvas_fields(plan.normalized, stored[0])
    except (
        RelayError,
        TypeError,
        ValueError,
        IndexError,
        KeyError,
        OSError,
    ) as error:
        raise RuntimeError(
            "Canvas update outcome was uncertain; inspect before retrying. "
            + _asset_error(error)
        ) from error
    return CanvasUpdateResult(
        scene_uuid=request.scene_uuid,
        document_uuid=request.document_uuid,
        status="partial" if mismatches else "updated",
        verified=not mismatches,
        mismatches=mismatches,
        stored=stored[0],
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def preview_foundry_canvas_document_deletion(
    scene_uuid: str, document_uuid: str, client_id: str
) -> CanvasMutationPlan:
    """Preview deletion of one exact supported canvas document."""

    try:
        _, scene, scene_data = await _canvas_scene_context(scene_uuid, client_id)
        return plan_canvas_deletion(scene_uuid, document_uuid, scene, scene_data)
    except (RelayError, TypeError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
async def delete_foundry_canvas_document(
    scene_uuid: str,
    document_uuid: str,
    expected_sha256: str,
    client_id: str,
) -> CanvasDeletionResult:
    """Delete one exact supported canvas document after a bound preview."""

    try:
        relay, scene, scene_data = await _canvas_scene_context(scene_uuid, client_id)
        plan = plan_canvas_deletion(scene_uuid, document_uuid, scene, scene_data)
        if plan.expected_sha256 != expected_sha256:
            raise ValueError("Canvas deletion plan is stale; preview it again")
        document_id = document_uuid.rsplit(".", maxsplit=1)[-1]
        document_type = CanvasDocumentType(plan.collection)
        await relay.delete_canvas_document(
            scene_uuid, document_type, document_id, client_id
        )
        stored = await relay.get_canvas_documents(scene_uuid, document_type, client_id)
        mismatches = (
            ["document"]
            if any(item.get("_id") == document_id for item in stored)
            else []
        )
    except (RelayError, TypeError, ValueError, IndexError, KeyError) as error:
        raise RuntimeError(
            "Canvas deletion outcome was uncertain; inspect before retrying. "
            + str(error)
        ) from error
    return CanvasDeletionResult(
        scene_uuid=scene_uuid,
        document_uuid=document_uuid,
        status="partial" if mismatches else "deleted",
        verified=not mismatches,
        mismatches=mismatches,
    )


@mcp.tool()
async def list_foundry_folders(
    document_types: list[FolderDocumentType] | None = None,
    recursive_depth: int = 5,
    client_id: str | None = None,
) -> list[WorldFolder]:
    """List Actor, Item, or Scene world folders without compendium contents.

    Args:
        document_types: Actor, Item, and/or Scene. Omit for Actor and Item.
        recursive_depth: Folder nesting depth from 1 through 5.
        client_id: Optional relay client ID for installations with multiple worlds.
    """

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.list_world_folders(
            document_types=document_types,
            recursive_depth=recursive_depth,
            client_id=client_id,
        )
    except (RelayError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool()
async def create_foundry_npc(
    npc: CreateNpcInput,
    client_id: str | None = None,
) -> NpcCreationResult:
    """Create one basic D&D 5e NPC Actor in the connected Foundry world.

    Before writing, this checks world NPC Actors for an exact case-insensitive
    name match. A match returns ``created=false`` and the existing Actor UUID.
    Otherwise, it creates an Actor. It does not create embedded Items, upload
    artwork, place a token on a Scene, or replace an existing ID.

    Args:
        npc: Validated basic NPC statistics and conservative token defaults.
        client_id: Optional relay client ID. Omit it when the API key is bound
            to one world or only one Foundry client is connected.
    """

    settings = get_settings()
    relay = RelayClient(settings)

    try:
        return await relay.create_npc(npc=npc, client_id=client_id)
    except (RelayError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_foundry_npc_fast_path_catalog() -> dict[str, dict[str, str]]:
    """Return verified item-icon paths and common spell UUIDs for quick NPC builds.

    This local, read-only catalog avoids repeated Foundry searches. Use an item
    icon key directly in a complete NPC request; the server writes the matching
    image on the embedded Item during the original Actor creation.
    """

    return npc_catalog()


@mcp.tool()
async def preview_complete_foundry_npc(
    request: CompleteNpcAuthoringRequest,
) -> CompleteNpcAuthoringPlan:
    """Preview a complete NPC build without contacting Foundry.

    This validates the Actor, inventory, activities, spells, effects, folder
    identifier, logical cross-references, and idempotency key as one request.
    It performs no relay call and no write.

    Args:
        request: Complete typed NPC authoring request to validate and summarize.
    """

    return build_authoring_plan(request)


@mcp.tool()
async def create_complete_foundry_npc(
    request: CompleteNpcAuthoringRequest,
    client_id: str | None = None,
) -> CompleteNpcOperationResult:
    """Create and verify one complete D&D5e NPC through the private relay.

    The complete request is validated before its first write. The operation
    checks exact-name collisions and the target folder, reads exact spell-copy
    dependencies, creates one Actor with embedded Items/effects, then performs
    read-back verification. It does not upload artwork or place Scene tokens.

    Args:
        request: Complete validated NPC, Item, spell, and effect definition.
        client_id: Optional relay client ID for installations with multiple worlds.
    """

    settings = get_settings()
    relay = RelayClient(settings)
    try:
        return await execute_complete_npc(
            gateway=relay,
            request=request,
            client_id=client_id,
        )
    except (RelayError, ValueError) as error:
        raise RuntimeError(str(error)) from error


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_foundry_service_status(client_id: str) -> dict[str, Any]:
    """Report version, dependency readiness and aggregate operation/request counters; no secrets or campaign data."""
    return await service_health(get_settings(), client_id)


register_campaign_tools(mcp)
register_audio_tools(mcp)
register_gameplay_tools(mcp)
register_gameplay_write_tools(mcp)
register_library_tools(mcp)
register_workflow_tools(mcp)
register_lifecycle_tools(mcp)


def main() -> None:
    """Start the configured local or Kubernetes MCP transport."""

    settings = get_settings()
    if settings.foundry_mcp_transport == "stdio":
        mcp.run(transport="stdio")
        return

    uvicorn.run(
        create_http_app(settings),
        host=settings.foundry_mcp_host,
        port=settings.foundry_mcp_port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
