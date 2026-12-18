"""Typed Foundry 14 tile, drawing, and map-note creation inputs."""

import re
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.scene import SceneSummary

DrawingShape = Literal["rectangle", "ellipse", "polygon"]
DrawingFill = Literal["none", "solid", "pattern"]
TextAnchor = Literal["center", "bottom", "top", "left", "right"]
OcclusionMode = Literal["fade", "surface", "radial", "vision"]

DRAWING_SHAPES = {"rectangle": "r", "ellipse": "e", "polygon": "p"}
DRAWING_FILLS = {"none": 0, "solid": 1, "pattern": 2}
TEXT_ANCHORS = {"center": 0, "bottom": 1, "top": 2, "left": 3, "right": 4}
OCCLUSION_MODES = {"fade": 1, "surface": 2, "radial": 4, "vision": 8}


def _asset_path(path: str, extensions: str) -> str:
    if not path.startswith("assets/") or ".." in path.split("/"):
        raise ValueError("Visual asset path must be an approved assets/ path")
    if not re.search(rf"\.({extensions})$", path, re.IGNORECASE):
        raise ValueError("Visual asset path uses an unsupported extension")
    return path


class TileCreateInput(StrictModel):
    """Installed-schema Foundry 14 Tile input."""

    kind: Literal["tile"] = "tile"
    name: str = Field(default="", max_length=100)
    path: str = Field(min_length=1, max_length=500)
    x: int = Field(ge=0, le=32768)
    y: int = Field(ge=0, le=32768)
    width: int = Field(gt=0, le=32768)
    height: int = Field(gt=0, le=32768)
    elevation: float = Field(default=0, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    alpha: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    scale_x: float = Field(default=1, ge=-10, le=10, allow_inf_nan=False)
    scale_y: float = Field(default=1, ge=-10, le=10, allow_inf_nan=False)
    tint: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    anchor_x: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    anchor_y: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    fit: Literal["fill", "contain", "cover", "width", "height"] = "fill"
    alpha_threshold: float = Field(default=0.75, ge=0, le=1, allow_inf_nan=False)
    hidden: bool = False
    locked: bool = False
    restrict_light: bool = False
    restrict_weather: bool = False
    occlusion_modes: list[OcclusionMode] = Field(default_factory=list, max_length=4)
    occlusion_alpha: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    video_loop: bool = True
    video_autoplay: bool = True
    video_volume: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    level_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_asset(self) -> Self:
        _asset_path(
            self.path,
            "apng|avif|gif|jpeg|jpg|m4v|mov|mp4|mpeg|ogv|png|svg|webm|webp",
        )
        if self.scale_x == 0 or self.scale_y == 0:
            raise ValueError("Tile texture scale cannot be zero")
        if len(self.occlusion_modes) != len(set(self.occlusion_modes)):
            raise ValueError("Tile occlusion modes must be unique")
        return self


class DrawingCreateInput(StrictModel):
    """Installed-schema rectangle, ellipse, polygon, or text Drawing input."""

    kind: Literal["drawing"] = "drawing"
    name: str = Field(default="", max_length=100)
    shape: DrawingShape
    x: int = Field(ge=0, le=32768)
    y: int = Field(ge=0, le=32768)
    width: int | None = Field(default=None, gt=0, le=32768)
    height: int | None = Field(default=None, gt=0, le=32768)
    points: list[int] | None = Field(default=None, min_length=4, max_length=400)
    elevation: float = Field(default=0, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    bezier_factor: float = Field(default=0, ge=0, le=0.5, allow_inf_nan=False)
    fill: DrawingFill = "none"
    fill_color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    fill_alpha: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)
    stroke_width: int = Field(default=8, ge=0, le=256)
    stroke_color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    stroke_alpha: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    texture: str | None = Field(default=None, min_length=1, max_length=500)
    text: str = Field(default="", max_length=2000)
    font_family: str = Field(default="", max_length=100)
    font_size: int = Field(default=48, ge=8, le=256)
    text_color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    text_alpha: float = Field(default=1, ge=0, le=1, allow_inf_nan=False)
    hidden: bool = False
    locked: bool = False
    interface: bool = False
    level_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_shape(self) -> Self:
        if self.shape == "polygon":
            if self.points is None or len(self.points) % 2:
                raise ValueError("Polygon points require complete x/y pairs")
            if min(self.points) < 0:
                raise ValueError("Polygon points must be relative positive coordinates")
            if max(self.points[::2]) == 0 and max(self.points[1::2]) == 0:
                raise ValueError("Polygon drawing must have a visible size")
        elif self.width is None or self.height is None:
            raise ValueError("Rectangle and ellipse drawings require width and height")
        elif self.width <= self.stroke_width or self.height <= self.stroke_width:
            raise ValueError("Drawing dimensions must exceed its stroke width")
        if self.fill == "pattern" and self.texture is None:
            raise ValueError("Pattern drawings require an approved texture")
        if self.texture is not None:
            _asset_path(self.texture, "apng|avif|gif|jpeg|jpg|png|svg|webp")
        if not (
            self.text
            and self.text_alpha > 0
            or self.fill != "none"
            and self.fill_alpha > 0
            or self.stroke_width > 0
            and self.stroke_alpha > 0
        ):
            raise ValueError("Drawing must contain visible text, fill, or stroke")
        return self


class NoteCreateInput(StrictModel):
    """Installed-schema map Note linked to one exact Journal document."""

    kind: Literal["note"] = "note"
    journal_uuid: str = Field(
        pattern=(
            r"^JournalEntry\.[A-Za-z0-9_-]+"
            r"(?:\.JournalEntryPage\.[A-Za-z0-9_-]+)?$"
        )
    )
    x: int = Field(ge=0, le=32768)
    y: int = Field(ge=0, le=32768)
    elevation: float = Field(default=0, allow_inf_nan=False)
    locked: bool = False
    icon: str = Field(default="icons/svg/book.svg", min_length=1, max_length=500)
    icon_size: int = Field(default=40, ge=32, le=512)
    text: str = Field(default="", max_length=500)
    font_family: str = Field(default="", max_length=100)
    font_size: int = Field(default=32, ge=8, le=128)
    text_anchor: TextAnchor = "bottom"
    text_color: str = Field(default="#ffffff", pattern=r"^#[0-9a-fA-F]{6}$")
    global_note: bool = False
    level_ids: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_icon(self) -> Self:
        if self.icon.startswith("assets/"):
            _asset_path(self.icon, "apng|avif|gif|jpeg|jpg|png|svg|webp")
        elif not self.icon.startswith("icons/") or ".." in self.icon.split("/"):
            raise ValueError("Note icon must use assets/ or Foundry's icons/ library")
        return self


VisualCreateInput = TileCreateInput | DrawingCreateInput | NoteCreateInput


class TileUpdatePatch(StrictModel):
    """Bounded partial update for one Tile."""

    kind: Literal["tile"] = "tile"
    name: str | None = Field(default=None, max_length=100)
    path: str | None = Field(default=None, min_length=1, max_length=500)
    x: int | None = Field(default=None, ge=0, le=32768)
    y: int | None = Field(default=None, ge=0, le=32768)
    width: int | None = Field(default=None, gt=0, le=32768)
    height: int | None = Field(default=None, gt=0, le=32768)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    rotation: float | None = Field(default=None, ge=0, lt=360, allow_inf_nan=False)
    alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    scale_x: float | None = Field(default=None, ge=-10, le=10, allow_inf_nan=False)
    scale_y: float | None = Field(default=None, ge=-10, le=10, allow_inf_nan=False)
    tint: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    anchor_x: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    anchor_y: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    fit: Literal["fill", "contain", "cover", "width", "height"] | None = None
    alpha_threshold: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    hidden: bool | None = None
    locked: bool | None = None
    restrict_light: bool | None = None
    restrict_weather: bool | None = None
    occlusion_modes: list[OcclusionMode] | None = Field(default=None, max_length=4)
    occlusion_alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    video_loop: bool | None = None
    video_autoplay: bool | None = None
    video_volume: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def valid_patch(self) -> Self:
        if any(
            getattr(self, field) is None for field in self.model_fields_set - {"kind"}
        ):
            raise ValueError("Tile update fields cannot be null")
        if self.path is not None:
            _asset_path(
                self.path,
                "apng|avif|gif|jpeg|jpg|m4v|mov|mp4|mpeg|ogv|png|svg|webm|webp",
            )
        if self.scale_x == 0 or self.scale_y == 0:
            raise ValueError("Tile texture scale cannot be zero")
        if self.occlusion_modes is not None and len(self.occlusion_modes) != len(
            set(self.occlusion_modes)
        ):
            raise ValueError("Tile occlusion modes must be unique")
        return self


class DrawingUpdatePatch(StrictModel):
    """Bounded partial update for one Drawing."""

    kind: Literal["drawing"] = "drawing"
    name: str | None = Field(default=None, max_length=100)
    shape: DrawingShape | None = None
    x: int | None = Field(default=None, ge=0, le=32768)
    y: int | None = Field(default=None, ge=0, le=32768)
    width: int | None = Field(default=None, gt=0, le=32768)
    height: int | None = Field(default=None, gt=0, le=32768)
    points: list[int] | None = Field(default=None, min_length=4, max_length=400)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    rotation: float | None = Field(default=None, ge=0, lt=360, allow_inf_nan=False)
    bezier_factor: float | None = Field(default=None, ge=0, le=0.5, allow_inf_nan=False)
    fill: DrawingFill | None = None
    fill_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    fill_alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    stroke_width: int | None = Field(default=None, ge=0, le=256)
    stroke_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    stroke_alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    texture: str | None = Field(default=None, min_length=1, max_length=500)
    text: str | None = Field(default=None, max_length=2000)
    font_family: str | None = Field(default=None, max_length=100)
    font_size: int | None = Field(default=None, ge=8, le=256)
    text_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    text_alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    hidden: bool | None = None
    locked: bool | None = None
    interface: bool | None = None
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def valid_patch(self) -> Self:
        if any(
            getattr(self, field) is None
            for field in self.model_fields_set - {"kind", "texture"}
        ):
            raise ValueError("Drawing update fields cannot be null")
        if self.points is not None:
            if len(self.points) % 2:
                raise ValueError("Polygon points require complete x/y pairs")
            if min(self.points) < 0:
                raise ValueError("Polygon points must be relative positive coordinates")
        if self.texture is not None:
            _asset_path(self.texture, "apng|avif|gif|jpeg|jpg|png|svg|webp")
        return self


class NoteUpdatePatch(StrictModel):
    """Bounded partial update for one Journal-linked map Note."""

    kind: Literal["note"] = "note"
    journal_uuid: str | None = Field(
        default=None,
        pattern=(
            r"^JournalEntry\.[A-Za-z0-9_-]+"
            r"(?:\.JournalEntryPage\.[A-Za-z0-9_-]+)?$"
        ),
    )
    x: int | None = Field(default=None, ge=0, le=32768)
    y: int | None = Field(default=None, ge=0, le=32768)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    locked: bool | None = None
    icon: str | None = Field(default=None, min_length=1, max_length=500)
    icon_size: int | None = Field(default=None, ge=32, le=512)
    text: str | None = Field(default=None, max_length=500)
    font_family: str | None = Field(default=None, max_length=100)
    font_size: int | None = Field(default=None, ge=8, le=128)
    text_anchor: TextAnchor | None = None
    text_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    global_note: bool | None = None
    level_ids: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def valid_patch(self) -> Self:
        if any(
            getattr(self, field) is None for field in self.model_fields_set - {"kind"}
        ):
            raise ValueError("Note update fields cannot be null")
        if self.icon is not None:
            if self.icon.startswith("assets/"):
                _asset_path(self.icon, "apng|avif|gif|jpeg|jpg|png|svg|webp")
            elif not self.icon.startswith("icons/") or ".." in self.icon.split("/"):
                raise ValueError(
                    "Note icon must use assets/ or Foundry's icons/ library"
                )
        return self


VisualUpdatePatch = TileUpdatePatch | DrawingUpdatePatch | NoteUpdatePatch


def _levels(level_ids: list[str], scene: SceneSummary) -> list[str]:
    if len(level_ids) != len(set(level_ids)):
        raise ValueError("Scene level IDs must be unique")
    known = {level.id for level in scene.levels}
    if unknown := set(level_ids) - known:
        raise ValueError(f"Unknown Scene level: {min(unknown)}")
    return level_ids


def normalize_visual(
    document: VisualCreateInput, scene: SceneSummary
) -> tuple[str, str, dict[str, Any]]:
    """Translate friendly visual input to an installed Foundry 14 source."""

    levels = _levels(document.level_ids, scene)
    if isinstance(document, TileCreateInput):
        if (
            document.x + document.width > scene.width
            or document.y + document.height > scene.height
        ):
            raise ValueError("Tile extends beyond the Scene")
        return (
            "tiles",
            "Tile",
            {
                "name": document.name,
                "texture": {
                    "src": document.path,
                    "scaleX": document.scale_x,
                    "scaleY": document.scale_y,
                    "tint": document.tint,
                    "anchorX": document.anchor_x,
                    "anchorY": document.anchor_y,
                    "fit": document.fit,
                    "alphaThreshold": document.alpha_threshold,
                },
                "x": document.x,
                "y": document.y,
                "width": document.width,
                "height": document.height,
                "elevation": document.elevation,
                "levels": levels,
                "rotation": document.rotation,
                "alpha": document.alpha,
                "hidden": document.hidden,
                "locked": document.locked,
                "restrictions": {
                    "light": document.restrict_light,
                    "weather": document.restrict_weather,
                },
                "occlusion": {
                    "modes": [
                        OCCLUSION_MODES[mode] for mode in document.occlusion_modes
                    ],
                    "alpha": document.occlusion_alpha,
                },
                "video": {
                    "loop": document.video_loop,
                    "autoplay": document.video_autoplay,
                    "volume": document.video_volume,
                },
            },
        )
    if isinstance(document, DrawingCreateInput):
        if document.shape == "polygon":
            assert document.points is not None
            width = max(document.points[::2])
            height = max(document.points[1::2])
            shape = {
                "type": "p",
                "width": width,
                "height": height,
                "points": document.points,
            }
        else:
            assert document.width is not None and document.height is not None
            width, height = document.width, document.height
            shape = {
                "type": DRAWING_SHAPES[document.shape],
                "width": width,
                "height": height,
            }
        if document.x + width > scene.width or document.y + height > scene.height:
            raise ValueError("Drawing extends beyond the Scene")
        return (
            "drawings",
            "Drawing",
            {
                "name": document.name,
                "shape": shape,
                "x": document.x,
                "y": document.y,
                "elevation": document.elevation,
                "levels": levels,
                "rotation": document.rotation,
                "bezierFactor": document.bezier_factor,
                "fillType": DRAWING_FILLS[document.fill],
                "fillColor": document.fill_color,
                "fillAlpha": document.fill_alpha,
                "strokeWidth": document.stroke_width,
                "strokeColor": document.stroke_color,
                "strokeAlpha": document.stroke_alpha,
                "texture": document.texture,
                "text": document.text,
                "fontFamily": document.font_family,
                "fontSize": document.font_size,
                "textColor": document.text_color,
                "textAlpha": document.text_alpha,
                "hidden": document.hidden,
                "locked": document.locked,
                "interface": document.interface,
            },
        )
    if document.x > scene.width or document.y > scene.height:
        raise ValueError("Canvas document origin is outside the Scene")
    parts = document.journal_uuid.split(".")
    normalized: dict[str, Any] = {
        "entryId": parts[1],
        "x": document.x,
        "y": document.y,
        "elevation": document.elevation,
        "levels": levels,
        "locked": document.locked,
        "texture": {
            "src": document.icon,
            "anchorX": 0.5,
            "anchorY": 0.5,
            "fit": "contain",
            "scaleX": 1,
            "scaleY": 1,
            "tint": "#ffffff",
            "alphaThreshold": 0,
        },
        "iconSize": document.icon_size,
        "text": document.text,
        "fontFamily": document.font_family,
        "fontSize": document.font_size,
        "textAnchor": TEXT_ANCHORS[document.text_anchor],
        "textColor": document.text_color,
        "global": document.global_note,
    }
    if len(parts) == 4:
        normalized["pageId"] = parts[3]
    return "notes", "Note", normalized
