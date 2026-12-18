"""Checksum-reviewed PCM WAV upload using the existing confined asset filesystem."""

import asyncio
import base64
import binascii
import hashlib
import io
import os
import wave

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from foundry_mcp.actor import StrictModel
from foundry_mcp.config import get_settings
from foundry_mcp.local_assets import LocalAssetInfo, LocalAssets, parts
from foundry_mcp.relay import RelayClient

MAX_WAV_BYTES = 10 * 1024 * 1024


class WavInput(StrictModel):
    filename: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}\.wav$")
    content_base64: str = Field(min_length=1, max_length=13_981_016)


class WavPreview(StrictModel):
    filename: str
    sha256: str
    size_bytes: int
    channels: int
    sample_rate: int
    sample_width: int
    frames: int
    duration_seconds: float


def prepare_wav(request: WavInput) -> tuple[WavPreview, bytes]:
    try:
        content = base64.b64decode(request.content_base64, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("Audio must be valid base64 PCM WAV") from error
    if not 44 <= len(content) <= MAX_WAV_BYTES:
        raise ValueError("WAV must be within 44 bytes..10 MiB")
    try:
        with wave.open(io.BytesIO(content), "rb") as wav:
            channels, width, rate, frames, compression, _ = wav.getparams()
            if (
                channels not in (1, 2)
                or width not in (1, 2, 3, 4)
                or not 8000 <= rate <= 96000
                or compression != "NONE"
                or frames < 1
            ):
                raise ValueError(
                    "Supported audio is mono/stereo uncompressed PCM at 8..96 kHz"
                )
            decoded = wav.readframes(frames)
            if len(decoded) != frames * channels * width:
                raise ValueError("Truncated WAV audio")
    except (wave.Error, EOFError) as error:
        raise ValueError("Unsupported or invalid WAV audio") from error
    return WavPreview(
        filename=request.filename,
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        channels=channels,
        sample_width=width,
        sample_rate=rate,
        frames=frames,
        duration_seconds=frames / rate,
    ), content


def upload_wav(
    store: LocalAssets, request: WavInput, expected_sha256: str
) -> LocalAssetInfo:
    preview, content = prepare_wav(request)
    if preview.sha256 != expected_sha256:
        raise ValueError("Audio checksum differs from the approved preview")
    components = parts("/".join(p for p in [store.category_root, "audio"] if p))
    with store.directory(components, create=True) as parent:
        out = os.open(
            request.filename,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o664,
            dir_fd=parent,
        )
        with os.fdopen(out, "wb") as stream:
            os.fchmod(stream.fileno(), 0o664)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        info = store._inspect(
            parent, request.filename, "/".join([*components, request.filename])
        )
    if info.sha256 != expected_sha256:
        raise ValueError(
            "Upload outcome uncertain; inspect stored audio before retrying"
        )
    return info


def register_audio_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def preview_foundry_audio(request: WavInput) -> WavPreview:
        """Validate PCM WAV bytes and return a checksum before an explicitly approved upload."""
        return prepare_wav(request)[0]

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=False, idempotentHint=False
        )
    )
    async def upload_foundry_audio(
        request: WavInput, expected_sha256: str, client_id: str
    ) -> LocalAssetInfo:
        """Upload exact user-approved WAV bytes into the configured audio directory, without overwrite."""
        settings = get_settings()
        if not settings.foundry_asset_upload_enabled:
            raise ValueError("Asset upload is disabled")
        world = await RelayClient(settings).get_world_info(client_id)
        if (
            not settings.foundry_local_asset_world_id
            or world.world.id != settings.foundry_local_asset_world_id
        ):
            raise ValueError("Audio upload requires the exact configured world")
        store = LocalAssets(
            settings.foundry_local_asset_mount,
            category_root=settings.foundry_asset_category_root,
        )
        return await asyncio.to_thread(upload_wav, store, request, expected_sha256)
