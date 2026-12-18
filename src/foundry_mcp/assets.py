"""Constrained asset listing and in-memory image preparation."""

import base64
import binascii
import hashlib
import io
import re
import unicodedata
import warnings
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, model_validator

AssetSource = Literal["data"]


class AssetCategory(StrEnum):
    """Logical asset categories exposed to MCP callers."""

    MAPS = "maps"
    SCENES = "scenes"
    PLAYERS = "players"
    NPCS = "npcs"
    MONSTERS = "monsters"
    ITEMS = "items"
    AUDIO = "audio"
    TILES = "tiles"
    HANDOUTS = "handouts"


def _safe_relative_path(value: str) -> bool:
    """Check raw components before any path library can normalize them away."""
    return (
        bool(value)
        and "\\" not in value
        and not any(char in value for char in "%?#")
        and not any(ord(char) < 32 or ord(char) == 127 for char in value)
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


class ImageFormat(StrEnum):
    """Raster formats accepted by the initial asset workflow."""

    PNG = "png"
    JPEG = "jpeg"
    WEBP = "webp"


ImageMimeType = Literal["image/png", "image/jpeg", "image/webp"]

IMAGE_MIME_TYPES: dict[ImageFormat, ImageMimeType] = {
    ImageFormat.PNG: "image/png",
    ImageFormat.JPEG: "image/jpeg",
    ImageFormat.WEBP: "image/webp",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BASE64_CHARACTERS = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 33_554_432


class ValidateAssetImageInput(BaseModel):
    """Untrusted image input accepted by the validation-only MCP tool."""

    content_base64: str = Field(min_length=4, max_length=MAX_IMAGE_BASE64_CHARACTERS)
    filename: str | None = Field(default=None, max_length=255)
    declared_mime_type: Literal["image/png", "image/jpeg", "image/webp"]


class AssetImageValidation(BaseModel):
    """Safe metadata derived from a fully decoded, normalized WebP image."""

    filename: str
    source_format: ImageFormat
    source_mime_type: Literal["image/png", "image/jpeg", "image/webp"]
    source_size_bytes: int
    format: Literal["webp"] = "webp"
    mime_type: Literal["image/webp"] = "image/webp"
    width: int
    height: int
    has_transparency: bool
    transparent_pixel_count: int = Field(ge=0)
    size_bytes: int
    sha256: str


def _safe_image_filename(filename: str | None, digest: str) -> str:
    if filename is None:
        return f"image-{digest[:12]}.webp"
    if filename.strip() in {"", ".", ".."} or "/" in filename or "\\" in filename:
        raise ValueError("The image filename must not contain a path.")
    stem = filename.rsplit(".", maxsplit=1)[0]
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode()
    safe_stem = re.sub(r"[^a-zA-Z0-9]+", "-", ascii_stem).strip("-").lower()
    if not safe_stem:
        safe_stem = f"image-{digest[:12]}"
    return f"{safe_stem[:100].rstrip('-')}.webp"


@dataclass(frozen=True)
class PreparedAssetImage:
    """Validated public metadata and private bytes for a future upload call."""

    validation: AssetImageValidation
    content: bytes


def prepare_asset_image(request: ValidateAssetImageInput) -> PreparedAssetImage:
    """Fully decode and normalize one image without storing or transmitting it."""
    try:
        source_content = base64.b64decode(request.content_base64, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("The image content is not valid base64.") from error
    if len(source_content) > MAX_IMAGE_BYTES:
        raise ValueError("The decoded image exceeds the 10 MiB limit.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(
                io.BytesIO(source_content), formats=("PNG", "JPEG", "WEBP")
            ) as source_image:
                source_name = source_image.format
                try:
                    source_format = ImageFormat(str(source_name).lower())
                except ValueError as error:
                    raise ValueError(
                        "The content is not a supported PNG, JPEG, or WebP image."
                    ) from error
                if getattr(source_image, "n_frames", 1) != 1:
                    raise ValueError("Animated images are not supported initially.")
                width, height = source_image.size
                if width < 1 or height < 1:
                    raise ValueError("The image dimensions must be positive.")
                if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
                    raise ValueError(
                        "The image width and height must not exceed 8192 pixels."
                    )
                if width * height > MAX_IMAGE_PIXELS:
                    raise ValueError("The image exceeds the 33,554,432-pixel limit.")
                source_mime_type = IMAGE_MIME_TYPES[source_format]
                if request.declared_mime_type != source_mime_type:
                    raise ValueError(
                        "The declared MIME type does not match the image bytes."
                    )
                source_image.load()
                with ImageOps.exif_transpose(source_image) as normalized:
                    has_transparency = (
                        "A" in normalized.getbands()
                        or "transparency" in normalized.info
                    )
                    with normalized.convert(
                        "RGBA" if has_transparency else "RGB"
                    ) as converted:
                        width, height = converted.size
                        transparent_pixel_count = 0
                        if "A" in converted.getbands():
                            alpha_histogram = converted.getchannel("A").histogram()
                            transparent_pixel_count = sum(alpha_histogram[:255])
                        # Keep only pixels; never forward source metadata to WebP.
                        converted.info.clear()
                        output = io.BytesIO()
                        converted.save(
                            output,
                            format="WEBP",
                            lossless=True,
                            method=6,
                            exact=True,
                        )
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise ValueError("The image exceeds safe decoded pixel limits.") from error
    except (UnidentifiedImageError, OSError, SyntaxError) as error:
        raise ValueError(
            "The content is not a valid PNG, JPEG, or WebP image."
        ) from error

    webp_content = output.getvalue()
    if len(webp_content) > MAX_IMAGE_BYTES:
        raise ValueError("The converted WebP exceeds the 10 MiB limit.")
    digest = hashlib.sha256(webp_content).hexdigest()
    filename = _safe_image_filename(request.filename, digest)
    validation = AssetImageValidation(
        filename=filename,
        source_format=source_format,
        source_mime_type=source_mime_type,
        source_size_bytes=len(source_content),
        width=width,
        height=height,
        has_transparency=transparent_pixel_count > 0,
        transparent_pixel_count=transparent_pixel_count,
        size_bytes=len(webp_content),
        sha256=digest,
    )
    return PreparedAssetImage(validation=validation, content=webp_content)


def validate_asset_image(request: ValidateAssetImageInput) -> AssetImageValidation:
    """Return public validation metadata and discard the converted bytes."""
    return prepare_asset_image(request).validation


class PrepareAssetUploadInput(BaseModel):
    """Local preparation contract, not proof of a user's upload authorization."""

    model_config = ConfigDict(extra="forbid")

    image: ValidateAssetImageInput
    category: AssetCategory | None = None
    folder: str = Field(min_length=1, max_length=100)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def require_named_category_folder(self) -> "PrepareAssetUploadInput":
        if self.category is None:
            raise ValueError("Asset category is unknown; ask the user before uploading")
        if not _safe_relative_path(self.folder) or "/" in self.folder:
            raise ValueError("Asset uploads require one name folder beneath a category")
        return self


class AssetEntry(BaseModel):
    """One immediate child returned by the mounted asset filesystem."""

    name: str = Field(min_length=1, max_length=255)
    path: str = Field(min_length=1, max_length=1024)
    type: Literal["directory", "file"]


class AssetListing(BaseModel):
    """Safe asset metadata returned through the MCP boundary."""

    category: AssetCategory | None = None
    source: AssetSource = "data"
    path: str
    entries: list[AssetEntry]


class AssetUploadResult(BaseModel):
    """Upload reported by the relay and subsequently present in its listing."""

    category: AssetCategory | None = None
    source: AssetSource = "data"
    file_present: Literal[True] = True
    path: str
    image: AssetImageValidation
    stored_bytes_verified: bool = False


class AssetFolderResult(BaseModel):
    """Confirmed folder below the configured asset root."""

    source: AssetSource = "data"
    path: str
    directory_present: Literal[True] = True
