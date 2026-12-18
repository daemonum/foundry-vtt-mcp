"""Constrained portrait and prototype-token patches for Foundry 14.368.

Fields follow the installed PrototypeToken, TextureData and LightData schemas.
Omitted fields remain unchanged. Explicit null is allowed only for nullable fields.
"""

import hashlib
import json
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.local_assets import parts

Number = Annotated[float, Field(allow_inf_nan=False)]
Unit = Annotated[Number, Field(ge=0, le=1)]
SignedUnit = Annotated[Number, Field(ge=-1, le=1)]
Positive = Annotated[Number, Field(gt=0)]
Distance = Annotated[Number, Field(ge=0)]
Angle = Annotated[Number, Field(ge=0, le=360)]
Color = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,99}$")]
DisplayMode = Literal[0, 10, 20, 30, 40, 50]


class Patch(StrictModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    nullable_fields: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def reject_nulls(self) -> Self:
        for key in self.model_fields_set:
            if getattr(self, key) is None and key not in self.nullable_fields:
                raise ValueError(f"{key} cannot be null; omit it to preserve its value")
        if not self.model_fields_set:
            raise ValueError("An empty patch changes nothing")
        return self


class TexturePatch(Patch):
    src: str | None = None
    anchorX: Number | None = None
    anchorY: Number | None = None
    fit: Literal["fill", "contain", "cover", "width", "height"] | None = None
    scaleX: Number | None = None
    scaleY: Number | None = None
    tint: Color | None = None
    alphaThreshold: Unit | None = None


class BarPatch(Patch):
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"attribute"})
    attribute: (
        Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.]{0,199}$")] | None
    ) = None


class SightPatch(Patch):
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"range", "color"})
    enabled: bool | None = None
    range: Distance | None = None
    angle: Angle | None = None
    visionMode: Identifier | None = None
    color: Color | None = None
    attenuation: Unit | None = None
    brightness: SignedUnit | None = None
    saturation: SignedUnit | None = None
    contrast: SignedUnit | None = None


class DetectionMode(StrictModel):
    enabled: bool
    range: Distance


class AnimationPatch(Patch):
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"type"})
    type: Identifier | None = None
    speed: Annotated[int, Field(ge=0, le=10)] | None = None
    intensity: Annotated[int, Field(ge=1, le=10)] | None = None
    reverse: bool | None = None


class DarknessPatch(Patch):
    min: Unit | None = None
    max: Unit | None = None


class LightPatch(Patch):
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"color"})
    negative: bool | None = None
    priority: Annotated[int, Field(ge=0)] | None = None
    alpha: Unit | None = None
    angle: Angle | None = None
    bright: Distance | None = None
    dim: Distance | None = None
    color: Color | None = None
    coloration: int | None = None
    attenuation: Unit | None = None
    luminosity: Unit | None = None
    saturation: SignedUnit | None = None
    contrast: SignedUnit | None = None
    shadows: Unit | None = None
    animation: AnimationPatch | None = None
    darkness: DarknessPatch | None = None


class RingColorsPatch(Patch):
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"ring", "background"})
    ring: Color | None = None
    background: Color | None = None


class RingSubjectPatch(Patch):
    scale: Annotated[Number, Field(ge=0.5)] | None = None
    texture: str | None = None


class RingPatch(Patch):
    enabled: bool | None = None
    colors: RingColorsPatch | None = None
    effects: Annotated[int, Field(ge=0, le=8388607)] | None = None
    subject: RingSubjectPatch | None = None


class PrototypeTokenPatch(Patch):
    name: Annotated[str, Field(max_length=200)] | None = None
    displayName: DisplayMode | None = None
    actorLink: bool | None = None
    width: Positive | None = None
    height: Positive | None = None
    depth: Distance | None = None
    texture: TexturePatch | None = None
    lockRotation: bool | None = None
    rotation: Annotated[Number, Field(ge=0, lt=360)] | None = None
    alpha: Unit | None = None
    disposition: Literal[-2, -1, 0, 1] | None = None
    displayBars: DisplayMode | None = None
    bar1: BarPatch | None = None
    bar2: BarPatch | None = None
    light: LightPatch | None = None
    sight: SightPatch | None = None
    detectionModes: dict[Identifier, DetectionMode] | None = Field(
        default=None, min_length=1, max_length=32
    )
    ring: RingPatch | None = None
    randomImg: bool | None = None
    appendNumber: bool | None = None
    prependAdjective: bool | None = None


class ArtworkRequest(Patch):
    actor_uuid: Annotated[str, Field(pattern=r"^Actor\.[A-Za-z0-9_-]+$")]
    portrait: str | None = None
    prototype_token: PrototypeTokenPatch | None = None

    def changes(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.portrait is not None:
            data["img"] = self.portrait
        if self.prototype_token is not None:
            token = self.prototype_token.model_dump(exclude_unset=True)
            if token:
                data["prototypeToken"] = token
        if not leaves(data):
            raise ValueError(
                "Specify a portrait or at least one prototype-token setting"
            )
        return data


class ArtworkPlan(StrictModel):
    actor_uuid: str
    expected_sha256: str
    changes: dict[str, Any]
    asset_paths: list[str]


class ArtworkResult(StrictModel):
    actor_uuid: str
    status: Literal["updated", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    changes: dict[str, Any]


def leaves(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in data.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value:
            result.update(leaves(value, path))
        else:
            result[path] = value
    return result


def state(data: dict[str, Any]) -> dict[str, Any]:
    return {"img": data.get("img"), "prototypeToken": data.get("prototypeToken", {})}


def fingerprint(data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(state(data), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict):
            result[key] = merge(result.get(key, {}), value)
        else:
            result[key] = value
    return result


def plan_artwork(request: ArtworkRequest, current: dict[str, Any]) -> ArtworkPlan:
    changes = request.changes()
    combined = merge(state(current), changes)
    token = combined["prototypeToken"]
    darkness = token.get("light", {}).get("darkness", {})
    if darkness.get("min", 0) > darkness.get("max", 1):
        raise ValueError("Light darkness minimum cannot exceed maximum")
    paths = []
    for key, value in leaves(changes).items():
        if key not in {
            "img",
            "prototypeToken.texture.src",
            "prototypeToken.ring.subject.texture",
        }:
            continue
        if value == "" and key == "prototypeToken.ring.subject.texture":
            continue
        if not isinstance(value, str) or not value.startswith("assets/"):
            raise ValueError("Artwork must use an existing path beneath assets/")
        relative = value.removeprefix("assets/")
        components = parts(relative)
        wildcard = (
            key == "prototypeToken.texture.src" and token.get("randomImg") is True
        )
        if "*" in relative and (not wildcard or "*" in "/".join(components[:-1])):
            raise ValueError(
                "Wildcards require randomImg and may occur only in the filename"
            )
        if any(c in relative for c in "[]?") or not relative.lower().endswith(
            (".webp", ".png", ".jpg", ".jpeg")
        ):
            raise ValueError("Artwork must be a PNG, JPEG or WebP path")
        paths.append(value)
    # Foundry may copy a new portrait onto a token still using its default icon.
    # Include the observed texture explicitly to preserve independent editing.
    if "img" in changes and "src" not in changes.get("prototypeToken", {}).get(
        "texture", {}
    ):
        previous = current.get("prototypeToken", {}).get("texture", {}).get("src")
        if isinstance(previous, str):
            changes.setdefault("prototypeToken", {}).setdefault("texture", {})[
                "src"
            ] = previous
    return ArtworkPlan(
        actor_uuid=request.actor_uuid,
        expected_sha256=fingerprint(current),
        changes=changes,
        asset_paths=paths,
    )


def verify_artwork(
    before: dict[str, Any], after: dict[str, Any], changes: dict[str, Any]
) -> list[str]:
    expected = leaves(merge(state(before), changes))
    actual = leaves(state(after))
    return [
        path
        for path, value in expected.items()
        if path not in actual or actual[path] != value
    ]
