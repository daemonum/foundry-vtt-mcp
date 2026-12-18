"""Preview and execute an explicitly approved two-image NPC artwork bundle."""

import base64
import hashlib
import io
import json
from collections import deque
from typing import Literal, cast

from PIL import Image
from pydantic import Field, field_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.artwork import (
    ArtworkPlan,
    ArtworkRequest,
    ArtworkResult,
    PrototypeTokenPatch,
    TexturePatch,
    plan_artwork,
)
from foundry_mcp.assets import (
    AssetCategory,
    AssetImageValidation,
    AssetUploadResult,
    PrepareAssetUploadInput,
    ValidateAssetImageInput,
    prepare_asset_image,
)
from foundry_mcp.local_assets import LocalAssets, parts


class NpcArtworkFastPathRequest(StrictModel):
    """Exact portrait/token bytes and destination for one existing Actor."""

    actor_uuid: str = Field(pattern=r"^Actor\.[A-Za-z0-9_-]+$")
    portrait: ValidateAssetImageInput
    token: ValidateAssetImageInput
    token_background: Literal["transparent", "solid-green"] = "transparent"
    folder: str = Field(min_length=1, max_length=512)

    @field_validator("folder")
    @classmethod
    def safe_folder(cls, value: str) -> str:
        parts(value)
        if "/" in value:
            raise ValueError("NPC artwork folder must be one character name")
        return value


def prepared_fast_path_token(
    request: NpcArtworkFastPathRequest,
) -> ValidateAssetImageInput:
    """Return the submitted token or remove an edge-connected green screen."""
    if request.token_background == "transparent":
        return request.token

    prepared = prepare_asset_image(request.token)
    with Image.open(io.BytesIO(prepared.content)) as source:
        image = source.convert("RGBA")
    width, height = image.size
    rgb = image.convert("RGB")
    pixels = rgb.load()
    if pixels is None:
        raise ValueError("Could not read token pixels.")
    background = bytearray(width * height)
    queue: deque[int] = deque()

    def green_screen(index: int) -> bool:
        red, green, blue = cast(
            tuple[int, int, int], pixels[index % width, index // width]
        )
        return green - max(red, blue) >= 50

    def enqueue(index: int) -> None:
        if not background[index] and green_screen(index):
            background[index] = 1
            queue.append(index)

    for x in range(width):
        enqueue(x)
        enqueue((height - 1) * width + x)
    for y in range(height):
        enqueue(y * width)
        enqueue(y * width + width - 1)

    while queue:
        index = queue.popleft()
        x = index % width
        y = index // width
        if x:
            enqueue(index - 1)
        if x + 1 < width:
            enqueue(index + 1)
        if y:
            enqueue(index - width)
        if y + 1 < height:
            enqueue(index + width)

    center = (height // 2) * width + width // 2
    opaque_pixels = len(background) - sum(background)
    if background[center] or opaque_pixels < width * height // 10:
        raise ValueError(
            "Solid-green token cleanup removed the subject; generate a token "
            "with a closed frame and green only outside it."
        )

    image.putalpha(
        Image.frombytes("L", image.size, bytes(0 if bit else 255 for bit in background))
    )
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return ValidateAssetImageInput(
        content_base64=base64.b64encode(output.getvalue()).decode(),
        filename=request.token.filename,
        declared_mime_type="image/png",
    )


class NpcArtworkFastPathPlan(StrictModel):
    """Reviewable plan binding both converted files and current Actor artwork."""

    actor_uuid: str
    portrait: AssetImageValidation
    token: AssetImageValidation
    portrait_path: str
    token_path: str
    artwork: ArtworkPlan
    expected_sha256: str


class NpcArtworkFastPathResult(StrictModel):
    """Verified result from the explicit bundle finalization call."""

    actor_uuid: str
    status: Literal["updated", "unchanged", "partial"]
    portrait: AssetUploadResult
    token: AssetUploadResult
    artwork: ArtworkResult


def _asset_path(
    category_root: str, category: AssetCategory, folder: str, filename: str
) -> str:
    relative = "/".join(
        component
        for component in (category_root, category.value, folder, filename)
        if component
    )
    parts(relative)
    return "assets/" + relative


def plan_npc_artwork_fast_path(
    request: NpcArtworkFastPathRequest,
    current_actor: dict,
    category_root: str,
) -> NpcArtworkFastPathPlan:
    """Validate both images and build an Actor patch without writing anything."""
    portrait = prepare_asset_image(request.portrait).validation.model_copy(
        update={"filename": "portrait.webp"}
    )
    token = prepare_asset_image(
        prepared_fast_path_token(request)
    ).validation.model_copy(update={"filename": "token.webp"})
    if token.width != token.height:
        raise ValueError("Fast-path token artwork must be square.")
    if not token.has_transparency:
        raise ValueError(
            "Fast-path token artwork must contain real transparent pixels; "
            "a checkerboard is not transparency."
        )
    portrait_path = _asset_path(
        category_root, AssetCategory.NPCS, request.folder, portrait.filename
    )
    token_path = _asset_path(
        category_root, AssetCategory.NPCS, request.folder, token.filename
    )
    if portrait_path == token_path:
        raise ValueError(
            "Portrait and token require distinct filenames in the shared NPC folder."
        )
    artwork_request = ArtworkRequest(
        actor_uuid=request.actor_uuid,
        portrait=portrait_path,
        prototype_token=PrototypeTokenPatch(
            texture=TexturePatch(src=token_path, fit="contain")
        ),
    )
    artwork = plan_artwork(artwork_request, current_actor)
    approval = {
        "actor": artwork.expected_sha256,
        "portrait": portrait.sha256,
        "portraitPath": portrait_path,
        "token": token.sha256,
        "tokenPath": token_path,
    }
    expected_sha256 = hashlib.sha256(
        json.dumps(approval, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return NpcArtworkFastPathPlan(
        actor_uuid=request.actor_uuid,
        portrait=portrait,
        token=token,
        portrait_path=portrait_path,
        token_path=token_path,
        artwork=artwork,
        expected_sha256=expected_sha256,
    )


def upload_or_reuse(
    store: LocalAssets,
    image: ValidateAssetImageInput,
    validation: AssetImageValidation,
    category: AssetCategory,
    folder: str,
) -> AssetUploadResult:
    """Upload once, or safely reuse an exact checksum match after explicit retry."""
    category_folder = "/".join(
        component for component in (store.category_path(category), folder) if component
    )
    store.create_folder(category_folder)
    upload = PrepareAssetUploadInput(
        image=image.model_copy(update={"filename": validation.filename}),
        category=category,
        folder=folder,
        expected_sha256=validation.sha256,
    )
    try:
        return store.upload(upload)
    except FileExistsError:
        relative = f"{category_folder}/{validation.filename}"
        existing = store.inspect(relative)
        if existing.sha256 != validation.sha256:
            raise ValueError(
                f"Destination already exists with different bytes: assets/{relative}"
            ) from None
        return AssetUploadResult(
            category=category,
            path=existing.path,
            image=validation,
            stored_bytes_verified=True,
        )
