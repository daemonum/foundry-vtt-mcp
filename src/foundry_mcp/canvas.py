"""Typed creation plans for primary Foundry 14 canvas documents."""

import hashlib
import json
import math
import re
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.scene import SceneSummary
from foundry_mcp.visuals import (
    DRAWING_FILLS,
    OCCLUSION_MODES,
    TEXT_ANCHORS,
    DrawingCreateInput,
    DrawingUpdatePatch,
    NoteCreateInput,
    NoteUpdatePatch,
    TileCreateInput,
    TileUpdatePatch,
    normalize_visual,
)

SenseMode = Literal["none", "limited", "normal", "proximity", "distance"]
MovementMode = Literal["none", "normal"]
WallDirection = Literal["both", "left", "right"]
DoorType = Literal["none", "door", "secret"]
DoorState = Literal["closed", "open", "locked"]
CanvasCollection = Literal[
    "walls", "lights", "sounds", "tiles", "drawings", "notes", "regions"
]
CanvasDocumentName = Literal[
    "Wall", "AmbientLight", "AmbientSound", "Tile", "Drawing", "Note", "Region"
]

SENSE_VALUES = {"none": 0, "limited": 10, "normal": 20, "proximity": 30, "distance": 40}
MOVEMENT_VALUES = {"none": 0, "normal": 20}
DIRECTION_VALUES = {"both": 0, "left": 1, "right": 2}
DOOR_TYPE_VALUES = {"none": 0, "door": 1, "secret": 2}
DOOR_STATE_VALUES = {"closed": 0, "open": 1, "locked": 2}


class DarknessRange(StrictModel):
    """Inclusive darkness range in which a light or sound is active."""

    minimum: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    maximum: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.minimum > self.maximum:
            raise ValueError("Darkness minimum cannot exceed maximum")
        return self


class WallCreateInput(StrictModel):
    """Friendly bounded input for one Foundry Wall or door."""

    kind: Literal["wall"] = "wall"
    start_x: int = Field(ge=0, le=32768)
    start_y: int = Field(ge=0, le=32768)
    end_x: int = Field(ge=0, le=32768)
    end_y: int = Field(ge=0, le=32768)
    movement: MovementMode = "normal"
    light: SenseMode = "normal"
    sight: SenseMode = "normal"
    sound: SenseMode = "normal"
    direction: WallDirection = "both"
    door_type: DoorType = "none"
    door_state: DoorState = "closed"
    level_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_wall(self) -> Self:
        if (self.start_x, self.start_y) == (self.end_x, self.end_y):
            raise ValueError("Wall endpoints must be different")
        if self.door_type == "none" and "door_state" in self.model_fields_set:
            raise ValueError("Door state requires a door or secret door")
        return self


class AmbientLightCreateInput(StrictModel):
    """Fixture-proven Foundry 14 ambient-light fields."""

    kind: Literal["light"] = "light"
    name: str = Field(default="", max_length=100)
    x: int = Field(ge=0, le=32768)
    y: int = Field(ge=0, le=32768)
    elevation: float = Field(default=0, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    bright: float = Field(default=0, ge=0, le=10000, allow_inf_nan=False)
    dim: float = Field(default=0, ge=0, le=10000, allow_inf_nan=False)
    angle: float = Field(default=360, ge=0, le=360, allow_inf_nan=False)
    color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    alpha: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    attenuation: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    luminosity: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    saturation: float = Field(default=0, ge=-1, le=1, allow_inf_nan=False)
    contrast: float = Field(default=0, ge=-1, le=1, allow_inf_nan=False)
    shadows: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    negative: bool = False
    walls: bool = True
    vision: bool = False
    hidden: bool = False
    locked: bool = False
    darkness: DarknessRange = Field(default_factory=DarknessRange)
    animation_type: str | None = Field(default=None, min_length=1, max_length=50)
    animation_speed: int = Field(default=5, ge=0, le=10)
    animation_intensity: int = Field(default=5, ge=1, le=10)
    animation_reverse: bool = False
    level_ids: list[str] = Field(default_factory=list, max_length=20)


class AmbientSoundCreateInput(StrictModel):
    """Installed-schema Foundry 14 ambient-sound fields."""

    kind: Literal["sound"] = "sound"
    name: str = Field(default="", max_length=100)
    x: int = Field(ge=0, le=32768)
    y: int = Field(ge=0, le=32768)
    elevation: float = Field(default=0, allow_inf_nan=False)
    radius: float = Field(ge=0, le=10000, allow_inf_nan=False)
    path: str = Field(min_length=1, max_length=500)
    repeat: bool = False
    volume: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    walls: bool = True
    easing: bool = True
    hidden: bool = False
    locked: bool = False
    darkness: DarknessRange = Field(default_factory=DarknessRange)
    level_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def approved_audio_path(self) -> Self:
        if not self.path.startswith("assets/") or ".." in self.path.split("/"):
            raise ValueError("Ambient sound path must be an approved assets/ path")
        if not re.search(
            r"\.(aac|flac|m4a|mp3|ogg|opus|wav|webm)$", self.path, re.IGNORECASE
        ):
            raise ValueError("Ambient sound path must use a supported audio extension")
        return self


class RegionElevation(StrictModel):
    """Optional lower and upper elevation bounds for a Region."""

    bottom: float | None = Field(default=None, allow_inf_nan=False)
    top: float | None = Field(default=None, allow_inf_nan=False)
    top_inclusive: bool = False

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.bottom is not None and self.top is not None and self.bottom > self.top:
            raise ValueError("Region bottom elevation cannot exceed top elevation")
        return self


class RegionCircleShapeInput(StrictModel):
    """Circle Region geometry in Scene pixels."""

    shape: Literal["circle"] = "circle"
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    radius: float = Field(gt=0, le=32768, allow_inf_nan=False)
    grid_based: bool = False
    hole: bool = False


class RegionConeShapeInput(StrictModel):
    """Cone Region geometry in Scene pixels."""

    shape: Literal["cone"] = "cone"
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    radius: float = Field(gt=0, le=32768, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    angle: float = Field(default=90, gt=0, le=360, allow_inf_nan=False)
    grid_based: bool = False
    hole: bool = False


class RegionRectangleShapeInput(StrictModel):
    """Rectangle Region geometry in Scene pixels."""

    shape: Literal["rectangle"] = "rectangle"
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    width: float = Field(gt=0, le=32768, allow_inf_nan=False)
    height: float = Field(gt=0, le=32768, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    anchor_x: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    anchor_y: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    grid_based: bool = False
    hole: bool = False


class RegionRayShapeInput(StrictModel):
    """Measured ray represented by Foundry 14 rectangle geometry."""

    shape: Literal["ray"] = "ray"
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    length: float = Field(gt=0, le=32768, allow_inf_nan=False)
    width: float = Field(gt=0, le=32768, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    grid_based: bool = False
    hole: bool = False


class RegionPolygonShapeInput(StrictModel):
    """Polygon Region geometry with points relative to one Scene origin."""

    shape: Literal["polygon"] = "polygon"
    origin_x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    origin_y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    points: list[float] = Field(min_length=6, max_length=400)
    hole: bool = False

    @model_validator(mode="after")
    def complete_points(self) -> Self:
        if len(self.points) % 2:
            raise ValueError("Region polygon points require complete x/y pairs")
        if any(not isinstance(value, (int, float)) for value in self.points):
            raise ValueError("Region polygon points must be numbers")
        return self


RegionShapeInput = Annotated[
    RegionCircleShapeInput
    | RegionConeShapeInput
    | RegionRectangleShapeInput
    | RegionRayShapeInput
    | RegionPolygonShapeInput,
    Field(discriminator="shape"),
]


class RegionCreateInput(StrictModel):
    """Live-proven Foundry 14 Region and measured geometry."""

    kind: Literal["region"] = "region"
    name: str = Field(min_length=1, max_length=100)
    color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    elevation: RegionElevation = Field(default_factory=RegionElevation)
    visibility: int = Field(default=0, ge=0, le=2)
    hidden: bool = False
    locked: bool = False
    display_measurements: bool = False
    level_ids: list[str] = Field(default_factory=list, max_length=20)
    shapes: list[RegionShapeInput] = Field(min_length=1, max_length=20)


CanvasCreateInput = Annotated[
    WallCreateInput
    | AmbientLightCreateInput
    | AmbientSoundCreateInput
    | TileCreateInput
    | DrawingCreateInput
    | NoteCreateInput
    | RegionCreateInput,
    Field(discriminator="kind"),
]


class CanvasCreateRequest(StrictModel):
    """Create one typed primary canvas document on one exact Scene."""

    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    document: CanvasCreateInput


class CanvasCreatePlan(StrictModel):
    """Checksum-bound normalized creation plan."""

    scene_uuid: str
    collection: CanvasCollection
    document_name: CanvasDocumentName
    normalized: dict[str, Any]
    duplicate_document_uuid: str | None = None
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CanvasCreateResult(StrictModel):
    """Verified result of creating or reusing one canvas document."""

    scene_uuid: str
    document_uuid: str
    status: Literal["created", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    stored: dict[str, Any]


class WallUpdatePatch(StrictModel):
    """Bounded partial update for one Wall or door."""

    kind: Literal["wall"] = "wall"
    start_x: int | None = Field(default=None, ge=0, le=32768)
    start_y: int | None = Field(default=None, ge=0, le=32768)
    end_x: int | None = Field(default=None, ge=0, le=32768)
    end_y: int | None = Field(default=None, ge=0, le=32768)
    movement: MovementMode | None = None
    light: SenseMode | None = None
    sight: SenseMode | None = None
    sound: SenseMode | None = None
    direction: WallDirection | None = None
    door_type: DoorType | None = None
    door_state: DoorState | None = None
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def no_explicit_nulls(self) -> Self:
        if any(
            getattr(self, field) is None for field in self.model_fields_set - {"kind"}
        ):
            raise ValueError("Wall update fields cannot be null")
        return self


class AmbientLightUpdatePatch(StrictModel):
    """Bounded partial update for one AmbientLight."""

    kind: Literal["light"] = "light"
    name: str | None = Field(default=None, max_length=100)
    x: int | None = Field(default=None, ge=0, le=32768)
    y: int | None = Field(default=None, ge=0, le=32768)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    rotation: float | None = Field(default=None, ge=0, lt=360, allow_inf_nan=False)
    bright: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    dim: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    angle: float | None = Field(default=None, ge=0, le=360, allow_inf_nan=False)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    attenuation: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    luminosity: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    saturation: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    contrast: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    shadows: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    negative: bool | None = None
    walls: bool | None = None
    vision: bool | None = None
    hidden: bool | None = None
    locked: bool | None = None
    darkness_minimum: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False
    )
    darkness_maximum: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False
    )
    animation_type: str | None = Field(default=None, min_length=1, max_length=50)
    animation_speed: int | None = Field(default=None, ge=0, le=10)
    animation_intensity: int | None = Field(default=None, ge=1, le=10)
    animation_reverse: bool | None = None
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def no_explicit_nulls(self) -> Self:
        if any(
            getattr(self, field) is None
            for field in self.model_fields_set - {"kind", "animation_type"}
        ):
            raise ValueError("AmbientLight update fields cannot be null")
        return self


class AmbientSoundUpdatePatch(StrictModel):
    """Bounded partial update for one AmbientSound."""

    kind: Literal["sound"] = "sound"
    name: str | None = Field(default=None, max_length=100)
    x: int | None = Field(default=None, ge=0, le=32768)
    y: int | None = Field(default=None, ge=0, le=32768)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    radius: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    path: str | None = Field(default=None, min_length=1, max_length=500)
    repeat: bool | None = None
    volume: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    walls: bool | None = None
    easing: bool | None = None
    hidden: bool | None = None
    locked: bool | None = None
    darkness_minimum: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False
    )
    darkness_maximum: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False
    )
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def approved_audio_path(self) -> Self:
        if any(
            getattr(self, field) is None for field in self.model_fields_set - {"kind"}
        ):
            raise ValueError("AmbientSound update fields cannot be null")
        if self.path is None:
            return self
        AmbientSoundCreateInput(
            x=0,
            y=0,
            radius=0,
            path=self.path,
        )
        return self


class RegionUpdatePatch(StrictModel):
    """Bounded partial update for one exact Region."""

    kind: Literal["region"] = "region"
    name: str | None = Field(default=None, min_length=1, max_length=100)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    elevation: RegionElevation | None = None
    visibility: int | None = Field(default=None, ge=0, le=2)
    hidden: bool | None = None
    locked: bool | None = None
    display_measurements: bool | None = None
    level_ids: list[str] | None = Field(default=None, max_length=20)
    shapes: list[RegionShapeInput] | None = Field(
        default=None, min_length=1, max_length=20
    )

    @model_validator(mode="after")
    def no_explicit_nulls(self) -> Self:
        if any(
            getattr(self, field) is None for field in self.model_fields_set - {"kind"}
        ):
            raise ValueError("Region update fields cannot be null")
        return self


CanvasUpdatePatch = Annotated[
    WallUpdatePatch
    | AmbientLightUpdatePatch
    | AmbientSoundUpdatePatch
    | TileUpdatePatch
    | DrawingUpdatePatch
    | NoteUpdatePatch
    | RegionUpdatePatch,
    Field(discriminator="kind"),
]


class CanvasUpdateRequest(StrictModel):
    """Select one exact canvas document and describe a typed partial update."""

    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    document_uuid: str = Field(
        pattern=(
            r"^Scene\.[A-Za-z0-9_-]+\."
            r"(Wall|AmbientLight|AmbientSound|Tile|Drawing|Note|Region)\.[A-Za-z0-9_-]+$"
        )
    )
    patch: CanvasUpdatePatch


class CanvasMutationPlan(StrictModel):
    """Checksum-bound update or deletion plan for one canvas document."""

    operation: Literal["update", "delete"]
    scene_uuid: str
    document_uuid: str
    collection: CanvasCollection
    current: dict[str, Any]
    normalized: dict[str, Any]
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class CanvasUpdateResult(StrictModel):
    """Verified outcome of one exact canvas-document update."""

    scene_uuid: str
    document_uuid: str
    status: Literal["updated", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    stored: dict[str, Any]


class CanvasDeletionResult(StrictModel):
    """Verified outcome of deleting one exact canvas document."""

    scene_uuid: str
    document_uuid: str
    status: Literal["deleted", "partial"]
    verified: bool
    mismatches: list[str]


def _levels(level_ids: list[str], scene: SceneSummary) -> list[str]:
    if len(level_ids) != len(set(level_ids)):
        raise ValueError("Scene level IDs must be unique")
    known = {level.id for level in scene.levels}
    if unknown := set(level_ids) - known:
        raise ValueError(f"Unknown Scene level: {min(unknown)}")
    return level_ids


def _region_shapes(
    shapes: list[RegionShapeInput], scene: SceneSummary
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for shape in shapes:
        stored: dict[str, Any]
        if isinstance(shape, (RegionCircleShapeInput, RegionConeShapeInput)):
            if (
                shape.x - shape.radius < 0
                or shape.y - shape.radius < 0
                or shape.x + shape.radius > scene.width
                or shape.y + shape.radius > scene.height
            ):
                raise ValueError("Region circle or cone extends beyond the Scene")
            stored = {
                "type": shape.shape,
                "hole": shape.hole,
                "x": shape.x,
                "y": shape.y,
                "radius": shape.radius,
                "gridBased": shape.grid_based,
            }
            if isinstance(shape, RegionConeShapeInput):
                stored.update({"rotation": shape.rotation, "angle": shape.angle})
        elif isinstance(shape, RegionRectangleShapeInput):
            if (
                shape.x + shape.width > scene.width
                or shape.y + shape.height > scene.height
            ):
                raise ValueError("Region rectangle extends beyond the Scene")
            stored = {
                "type": "rectangle",
                "hole": shape.hole,
                "x": shape.x,
                "y": shape.y,
                "width": shape.width,
                "height": shape.height,
                "rotation": shape.rotation,
                "anchorX": shape.anchor_x,
                "anchorY": shape.anchor_y,
                "gridBased": shape.grid_based,
            }
        elif isinstance(shape, RegionRayShapeInput):
            if (
                shape.x + shape.length > scene.width
                or shape.y + shape.width > scene.height
            ):
                raise ValueError("Region ray extends beyond the Scene")
            stored = {
                "type": "rectangle",
                "hole": shape.hole,
                "x": shape.x,
                "y": shape.y,
                "width": shape.length,
                "height": shape.width,
                "rotation": shape.rotation,
                "anchorX": 0,
                "anchorY": 0.5,
                "gridBased": shape.grid_based,
            }
        else:
            if any(not math.isfinite(value) for value in shape.points):
                raise ValueError("Region polygon points must be finite")
            absolute = [
                (
                    shape.origin_x + shape.points[index],
                    shape.origin_y + shape.points[index + 1],
                )
                for index in range(0, len(shape.points), 2)
            ]
            if any(
                x < 0 or y < 0 or x > scene.width or y > scene.height
                for x, y in absolute
            ):
                raise ValueError("Region polygon extends beyond the Scene")
            stored = {
                "type": "polygon",
                "hole": shape.hole,
                "origin": {"x": shape.origin_x, "y": shape.origin_y},
                "points": shape.points,
            }
        normalized.append(stored)
    return normalized


def _region_source(document: RegionCreateInput, scene: SceneSummary) -> dict[str, Any]:
    return {
        "name": document.name,
        "color": document.color,
        "elevation": {
            "bottom": document.elevation.bottom,
            "top": document.elevation.top,
            "topInclusive": document.elevation.top_inclusive,
        },
        "visibility": document.visibility,
        "hidden": document.hidden,
        "locked": document.locked,
        "displayMeasurements": document.display_measurements,
        "highlightMode": "shapes",
        "levels": _levels(document.level_ids, scene),
        "shapes": _region_shapes(document.shapes, scene),
        "behaviors": [],
        "restriction": {"enabled": False, "priority": 0, "type": "move"},
    }


def _normalize(
    document: CanvasCreateInput, scene: SceneSummary
) -> tuple[str, str, dict[str, Any]]:
    levels = _levels(document.level_ids, scene)
    if isinstance(document, RegionCreateInput):
        return "regions", "Region", _region_source(document, scene)
    if isinstance(document, WallCreateInput):
        if any(
            x > scene.width or y > scene.height
            for x, y in (
                (document.start_x, document.start_y),
                (document.end_x, document.end_y),
            )
        ):
            raise ValueError("Wall endpoint is outside the Scene")
        return (
            "walls",
            "Wall",
            {
                "c": [
                    document.start_x,
                    document.start_y,
                    document.end_x,
                    document.end_y,
                ],
                "levels": levels,
                "light": SENSE_VALUES[document.light],
                "move": MOVEMENT_VALUES[document.movement],
                "sight": SENSE_VALUES[document.sight],
                "sound": SENSE_VALUES[document.sound],
                "dir": DIRECTION_VALUES[document.direction],
                "door": DOOR_TYPE_VALUES[document.door_type],
                "ds": DOOR_STATE_VALUES[document.door_state],
            },
        )
    if isinstance(document, (TileCreateInput, DrawingCreateInput, NoteCreateInput)):
        return normalize_visual(document, scene)
    if document.x > scene.width or document.y > scene.height:
        raise ValueError("Canvas document origin is outside the Scene")
    darkness = {
        "min": document.darkness.minimum,
        "max": document.darkness.maximum,
    }
    if isinstance(document, AmbientLightCreateInput):
        return (
            "lights",
            "AmbientLight",
            {
                "name": document.name,
                "x": document.x,
                "y": document.y,
                "elevation": document.elevation,
                "levels": levels,
                "rotation": document.rotation,
                "walls": document.walls,
                "vision": document.vision,
                "config": {
                    "negative": document.negative,
                    "priority": 0,
                    "alpha": document.alpha,
                    "angle": document.angle,
                    "bright": document.bright,
                    "color": document.color,
                    "coloration": 1,
                    "dim": document.dim,
                    "attenuation": document.attenuation,
                    "luminosity": document.luminosity,
                    "saturation": document.saturation,
                    "contrast": document.contrast,
                    "shadows": document.shadows,
                    "animation": {
                        "type": document.animation_type,
                        "speed": document.animation_speed,
                        "intensity": document.animation_intensity,
                        "reverse": document.animation_reverse,
                    },
                    "darkness": darkness,
                },
                "hidden": document.hidden,
                "locked": document.locked,
            },
        )
    if isinstance(document, AmbientSoundCreateInput):
        return (
            "sounds",
            "AmbientSound",
            {
                "name": document.name,
                "x": document.x,
                "y": document.y,
                "elevation": document.elevation,
                "levels": levels,
                "radius": document.radius,
                "path": document.path,
                "repeat": document.repeat,
                "volume": document.volume,
                "walls": document.walls,
                "easing": document.easing,
                "hidden": document.hidden,
                "locked": document.locked,
                "darkness": darkness,
            },
        )
    raise TypeError("Unsupported canvas document input")


def canvas_asset_paths(plan: CanvasCreatePlan) -> list[str]:
    """Return approved NFS paths referenced by one canvas creation plan."""

    if plan.collection == "sounds":
        return [plan.normalized["path"]]
    if plan.collection in {"tiles", "notes"}:
        path = plan.normalized["texture"]["src"]
        return [path] if path.startswith("assets/") else []
    if plan.collection == "drawings":
        path = plan.normalized.get("texture")
        return [path] if isinstance(path, str) else []
    return []


def plan_canvas_create(
    request: CanvasCreateRequest, scene: SceneSummary, scene_data: dict[str, Any]
) -> CanvasCreatePlan:
    """Normalize and bind one canvas creation to the current Scene state."""

    if request.scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    collection, document_name, normalized = _normalize(request.document, scene)
    duplicate = next(
        (
            f"{scene.scene_uuid}.{document_name}.{item['_id']}"
            for item in scene_data.get(collection, [])
            if isinstance(item, dict)
            and isinstance(item.get("_id"), str)
            and not verify_canvas_fields(normalized, item)
        ),
        None,
    )
    payload = {
        "operation": "create_canvas_document",
        "scene_state_sha256": scene.state_sha256,
        "collection": collection,
        "normalized": normalized,
        "duplicate_document_uuid": duplicate,
    }
    checksum = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return CanvasCreatePlan(
        scene_uuid=scene.scene_uuid,
        collection=collection,
        document_name=document_name,
        normalized=normalized,
        duplicate_document_uuid=duplicate,
        expected_sha256=checksum,
    )


def _canvas_identity(
    scene_uuid: str, document_uuid: str
) -> tuple[CanvasCollection, str, str]:
    parts = document_uuid.split(".")
    if len(parts) != 4 or ".".join(parts[:2]) != scene_uuid:
        raise ValueError("Canvas document UUID does not belong to the selected Scene")
    definitions: dict[
        str,
        tuple[CanvasCollection, str],
    ] = {
        "Wall": ("walls", "wall"),
        "AmbientLight": ("lights", "light"),
        "AmbientSound": ("sounds", "sound"),
        "Tile": ("tiles", "tile"),
        "Drawing": ("drawings", "drawing"),
        "Note": ("notes", "note"),
        "Region": ("regions", "region"),
    }
    try:
        collection, kind = definitions[parts[2]]
    except KeyError as error:
        raise ValueError("Unsupported canvas document UUID") from error
    return collection, kind, parts[3]


def _selected_canvas_document(
    scene_uuid: str, document_uuid: str, scene_data: dict[str, Any]
) -> tuple[CanvasCollection, str, str, dict[str, Any]]:
    collection, kind, document_id = _canvas_identity(scene_uuid, document_uuid)
    for item in scene_data.get(collection, []):
        if isinstance(item, dict) and item.get("_id") == document_id:
            return collection, kind, document_id, item
    raise ValueError("Selected canvas document does not exist on the Scene")


def _changed_fields(
    proposed: dict[str, Any], current: dict[str, Any]
) -> dict[str, Any]:
    changed: dict[str, Any] = {}
    for field, value in proposed.items():
        existing = current.get(field)
        if isinstance(value, dict) and isinstance(existing, dict):
            nested = _changed_fields(value, existing)
            if nested:
                changed[field] = nested
        elif existing != value:
            changed[field] = value
    return changed


def _wall_update(
    patch: WallUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    coordinates = current.get("c")
    if not isinstance(coordinates, list) or len(coordinates) != 4:
        raise TypeError("Stored Wall coordinates are invalid")
    coordinate_fields = ("start_x", "start_y", "end_x", "end_y")
    if any(field in values for field in coordinate_fields):
        target = [
            values.pop(field, coordinates[index])
            for index, field in enumerate(coordinate_fields)
        ]
        if target[:2] == target[2:]:
            raise ValueError("Wall endpoints must be different")
        if any(
            x > scene.width or y > scene.height
            for x, y in ((target[0], target[1]), (target[2], target[3]))
        ):
            raise ValueError("Wall endpoint is outside the Scene")
        values["c"] = target
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    aliases = {
        "movement": ("move", MOVEMENT_VALUES),
        "light": ("light", SENSE_VALUES),
        "sight": ("sight", SENSE_VALUES),
        "sound": ("sound", SENSE_VALUES),
        "direction": ("dir", DIRECTION_VALUES),
        "door_type": ("door", DOOR_TYPE_VALUES),
        "door_state": ("ds", DOOR_STATE_VALUES),
    }
    for friendly, (stored, mapping) in aliases.items():
        if friendly in values:
            values[stored] = mapping[values.pop(friendly)]
    target_door = values.get("door", current.get("door", 0))
    if target_door == 0:
        if "ds" in values and values["ds"] != 0:
            raise ValueError("Door state requires a door or secret door")
        if "door" in values:
            values["ds"] = 0
    return _changed_fields(values, current)


def _darkness_update(values: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    minimum = values.pop("darkness_minimum", None)
    maximum = values.pop("darkness_maximum", None)
    if minimum is None and maximum is None:
        return {}
    current_darkness = current.get("darkness", {})
    if not isinstance(current_darkness, dict):
        raise TypeError("Stored darkness range is invalid")
    target = {
        "min": current_darkness.get("min", 0) if minimum is None else minimum,
        "max": current_darkness.get("max", 1) if maximum is None else maximum,
    }
    if target["min"] > target["max"]:
        raise ValueError("Darkness minimum cannot exceed maximum")
    return target


def _light_update(
    patch: AmbientLightUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    target_x = values.get("x", current.get("x"))
    target_y = values.get("y", current.get("y"))
    if target_x is None or target_y is None:
        raise TypeError("Stored AmbientLight origin is invalid")
    if target_x > scene.width or target_y > scene.height:
        raise ValueError("Canvas document origin is outside the Scene")
    current_config = current.get("config")
    if not isinstance(current_config, dict):
        raise TypeError("Stored AmbientLight configuration is invalid")
    config_fields = {
        "negative",
        "alpha",
        "angle",
        "bright",
        "color",
        "dim",
        "attenuation",
        "luminosity",
        "saturation",
        "contrast",
        "shadows",
    }
    config = {
        field: values.pop(field) for field in tuple(values) if field in config_fields
    }
    darkness = _darkness_update(values, current_config)
    if darkness:
        config["darkness"] = darkness
    animation_fields = {
        "animation_type": "type",
        "animation_speed": "speed",
        "animation_intensity": "intensity",
        "animation_reverse": "reverse",
    }
    animation = {
        stored: values.pop(friendly)
        for friendly, stored in animation_fields.items()
        if friendly in values
    }
    if animation:
        config["animation"] = animation
    if config:
        values["config"] = config
    return _changed_fields(values, current)


def _sound_update(
    patch: AmbientSoundUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    target_x = values.get("x", current.get("x"))
    target_y = values.get("y", current.get("y"))
    if target_x is None or target_y is None:
        raise TypeError("Stored AmbientSound origin is invalid")
    if target_x > scene.width or target_y > scene.height:
        raise ValueError("Canvas document origin is outside the Scene")
    darkness = _darkness_update(values, current)
    if darkness:
        values["darkness"] = darkness
    return _changed_fields(values, current)


def _tile_update(
    patch: TileUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    target = {
        field: values.get(field, current.get(field))
        for field in ("x", "y", "width", "height")
    }
    if not all(isinstance(value, (int, float)) for value in target.values()):
        raise TypeError("Stored Tile geometry is invalid")
    x, y, width, height = (target[field] for field in ("x", "y", "width", "height"))
    assert isinstance(x, (int, float))
    assert isinstance(y, (int, float))
    assert isinstance(width, (int, float))
    assert isinstance(height, (int, float))
    if x + width > scene.width or y + height > scene.height:
        raise ValueError("Tile extends beyond the Scene")
    texture_aliases = {
        "path": "src",
        "scale_x": "scaleX",
        "scale_y": "scaleY",
        "tint": "tint",
        "anchor_x": "anchorX",
        "anchor_y": "anchorY",
        "fit": "fit",
        "alpha_threshold": "alphaThreshold",
    }
    texture = {
        stored: values.pop(friendly)
        for friendly, stored in texture_aliases.items()
        if friendly in values
    }
    if texture:
        values["texture"] = texture
    restrictions = {}
    for friendly, stored in (
        ("restrict_light", "light"),
        ("restrict_weather", "weather"),
    ):
        if friendly in values:
            restrictions[stored] = values.pop(friendly)
    if restrictions:
        values["restrictions"] = restrictions
    occlusion = {}
    if "occlusion_modes" in values:
        occlusion["modes"] = [
            OCCLUSION_MODES[mode] for mode in values.pop("occlusion_modes")
        ]
    if "occlusion_alpha" in values:
        occlusion["alpha"] = values.pop("occlusion_alpha")
    if occlusion:
        values["occlusion"] = occlusion
    video_aliases = {
        "video_loop": "loop",
        "video_autoplay": "autoplay",
        "video_volume": "volume",
    }
    video = {
        stored: values.pop(friendly)
        for friendly, stored in video_aliases.items()
        if friendly in values
    }
    if video:
        values["video"] = video
    return _changed_fields(values, current)


def _drawing_update(
    patch: DrawingUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    current_shape = current.get("shape")
    if not isinstance(current_shape, dict):
        raise TypeError("Stored Drawing shape is invalid")
    current_shape_type = current_shape.get("type")
    if current_shape_type not in {"r", "e", "p"}:
        raise ValueError("Stored Drawing shape is unsupported")
    shape_type = (
        {"rectangle": "r", "ellipse": "e", "polygon": "p"}[values.pop("shape")]
        if "shape" in values
        else current_shape_type
    )
    geometry_changed = (
        any(field in values for field in ("width", "height", "points"))
        or shape_type != current_shape_type
    )
    points = values.pop("points", current_shape.get("points"))
    width = values.pop("width", current_shape.get("width"))
    height = values.pop("height", current_shape.get("height"))
    if shape_type == "p":
        if "width" in patch.model_fields_set or "height" in patch.model_fields_set:
            raise ValueError(
                "Polygon Drawing geometry cannot be resized by width or height"
            )
        if not isinstance(points, list) or len(points) < 4 or len(points) % 2:
            raise ValueError("Polygon points require complete x/y pairs")
        width, height = max(points[::2]), max(points[1::2])
    if not isinstance(width, (int, float)) or not isinstance(height, (int, float)):
        raise TypeError("Stored Drawing dimensions are invalid")
    if shape_type != "p" and "points" in patch.model_fields_set:
        raise ValueError("Points require a polygon Drawing")
    if geometry_changed:
        values["shape"] = {"type": shape_type, "width": width, "height": height}
        if shape_type == "p":
            values["shape"]["points"] = points
    target_x = values.get("x", current.get("x"))
    target_y = values.get("y", current.get("y"))
    if not isinstance(target_x, (int, float)) or not isinstance(target_y, (int, float)):
        raise TypeError("Stored Drawing origin is invalid")
    if target_x + width > scene.width or target_y + height > scene.height:
        raise ValueError("Drawing extends beyond the Scene")
    aliases = {
        "fill": ("fillType", DRAWING_FILLS),
        "fill_color": ("fillColor", None),
        "fill_alpha": ("fillAlpha", None),
        "stroke_width": ("strokeWidth", None),
        "stroke_color": ("strokeColor", None),
        "stroke_alpha": ("strokeAlpha", None),
        "bezier_factor": ("bezierFactor", None),
        "font_family": ("fontFamily", None),
        "font_size": ("fontSize", None),
        "text_color": ("textColor", None),
        "text_alpha": ("textAlpha", None),
    }
    for friendly, (stored, mapping) in aliases.items():
        if friendly in values:
            value = values.pop(friendly)
            values[stored] = mapping[value] if mapping else value
    target_stroke = values.get("strokeWidth", current.get("strokeWidth", 0))
    if shape_type != "p" and (width <= target_stroke or height <= target_stroke):
        raise ValueError("Drawing dimensions must exceed its stroke width")
    target_fill = values.get("fillType", current.get("fillType", 0))
    target_texture = values.get("texture", current.get("texture"))
    if target_fill == 2 and not target_texture:
        raise ValueError("Pattern drawings require an approved texture")
    visible = (
        bool(values.get("text", current.get("text", "")))
        and values.get("textAlpha", current.get("textAlpha", 1)) > 0
        or values.get("fillType", current.get("fillType", 0)) != 0
        and values.get("fillAlpha", current.get("fillAlpha", 0)) > 0
        or target_stroke > 0
        and values.get("strokeAlpha", current.get("strokeAlpha", 0)) > 0
    )
    if not visible:
        raise ValueError("Drawing must contain visible text, fill, or stroke")
    return _changed_fields(values, current)


def _note_update(
    patch: NoteUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    target_x = values.get("x", current.get("x"))
    target_y = values.get("y", current.get("y"))
    if not isinstance(target_x, (int, float)) or not isinstance(target_y, (int, float)):
        raise TypeError("Stored Note origin is invalid")
    if target_x > scene.width or target_y > scene.height:
        raise ValueError("Canvas document origin is outside the Scene")
    if "journal_uuid" in values:
        parts = values.pop("journal_uuid").split(".")
        values["entryId"] = parts[1]
        values["pageId"] = parts[3] if len(parts) == 4 else None
    if "icon" in values:
        values["texture"] = {"src": values.pop("icon")}
    aliases = {
        "icon_size": "iconSize",
        "font_family": "fontFamily",
        "font_size": "fontSize",
        "text_color": "textColor",
        "global_note": "global",
    }
    for friendly, stored in aliases.items():
        if friendly in values:
            values[stored] = values.pop(friendly)
    if "text_anchor" in values:
        values["textAnchor"] = TEXT_ANCHORS[values.pop("text_anchor")]
    return _changed_fields(values, current)


def _region_update(
    patch: RegionUpdatePatch, scene: SceneSummary, current: dict[str, Any]
) -> dict[str, Any]:
    values = patch.model_dump(exclude_unset=True)
    values.pop("kind", None)
    if "level_ids" in values:
        values["levels"] = _levels(values.pop("level_ids"), scene)
    if "display_measurements" in values:
        values["displayMeasurements"] = values.pop("display_measurements")
    elevation = values.get("elevation")
    if isinstance(elevation, dict) and "top_inclusive" in elevation:
        elevation["topInclusive"] = elevation.pop("top_inclusive")
    shapes = values.get("shapes")
    if isinstance(shapes, list):
        assert patch.shapes is not None
        values["shapes"] = _region_shapes(patch.shapes, scene)
    return _changed_fields(values, current)


def plan_canvas_update(
    request: CanvasUpdateRequest, scene: SceneSummary, scene_data: dict[str, Any]
) -> CanvasMutationPlan:
    """Build a typed partial update for one exact canvas document."""

    if request.scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    collection, kind, _, current = _selected_canvas_document(
        request.scene_uuid, request.document_uuid, scene_data
    )
    if request.patch.kind != kind:
        raise ValueError("Update kind does not match the selected canvas document")
    if isinstance(request.patch, WallUpdatePatch):
        normalized = _wall_update(request.patch, scene, current)
    elif isinstance(request.patch, AmbientLightUpdatePatch):
        normalized = _light_update(request.patch, scene, current)
    elif isinstance(request.patch, AmbientSoundUpdatePatch):
        normalized = _sound_update(request.patch, scene, current)
    elif isinstance(request.patch, TileUpdatePatch):
        normalized = _tile_update(request.patch, scene, current)
    elif isinstance(request.patch, DrawingUpdatePatch):
        normalized = _drawing_update(request.patch, scene, current)
    elif isinstance(request.patch, RegionUpdatePatch):
        normalized = _region_update(request.patch, scene, current)
    else:
        normalized = _note_update(request.patch, scene, current)
    payload = {
        "operation": "update_canvas_document",
        "scene_state_sha256": scene.state_sha256,
        "document_uuid": request.document_uuid,
        "current": current,
        "normalized": normalized,
    }
    return CanvasMutationPlan(
        operation="update",
        scene_uuid=request.scene_uuid,
        document_uuid=request.document_uuid,
        collection=collection,
        current=current,
        normalized=normalized,
        expected_sha256=hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    )


def plan_canvas_deletion(
    scene_uuid: str,
    document_uuid: str,
    scene: SceneSummary,
    scene_data: dict[str, Any],
) -> CanvasMutationPlan:
    """Bind deletion to one exact current canvas document and Scene state."""

    if scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    collection, _, _, current = _selected_canvas_document(
        scene_uuid, document_uuid, scene_data
    )
    payload = {
        "operation": "delete_canvas_document",
        "scene_state_sha256": scene.state_sha256,
        "document_uuid": document_uuid,
        "current": current,
    }
    return CanvasMutationPlan(
        operation="delete",
        scene_uuid=scene_uuid,
        document_uuid=document_uuid,
        collection=collection,
        current=current,
        normalized={},
        expected_sha256=hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    )


def verify_canvas_fields(expected: Any, actual: Any, prefix: str = "") -> list[str]:
    """Compare every requested nested field while ignoring Foundry defaults."""

    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [prefix or "document"]
        mismatches: list[str] = []
        for key, value in expected.items():
            path = f"{prefix}.{key}" if prefix else key
            mismatches.extend(verify_canvas_fields(value, actual.get(key), path))
        return mismatches
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return [prefix or "document"]
        mismatches = []
        for index, value in enumerate(expected):
            path = f"{prefix}.{index}" if prefix else str(index)
            mismatches.extend(verify_canvas_fields(value, actual[index], path))
        return mismatches
    return [] if actual == expected else [prefix or "document"]
