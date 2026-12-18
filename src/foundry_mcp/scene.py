"""Typed read-only summaries and state fingerprints for Foundry 14 Scenes."""

import hashlib
import json
from copy import deepcopy
from typing import Any, ClassVar, Literal, Self

from pydantic import Field, model_validator

from foundry_mcp.actor import StrictModel

CanvasKind = Literal[
    "Token",
    "Drawing",
    "AmbientLight",
    "Note",
    "AmbientSound",
    "Region",
    "Tile",
    "Wall",
]
SceneAssetPath = str
Color = str


class SceneGridSummary(StrictModel):
    """Grid configuration needed to validate later canvas coordinates."""

    type: int = Field(ge=0, le=5)
    size: int = Field(ge=50, le=500)
    distance: float = Field(gt=0, allow_inf_nan=False)
    units: str = Field(max_length=20)
    style: str = Field(max_length=100)
    thickness: int = Field(ge=1, le=20)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    alpha: float = Field(ge=0, le=1, allow_inf_nan=False)


class SceneLevelSummary(StrictModel):
    """Identity, elevation and artwork for one Scene level."""

    id: str
    name: str
    elevation_bottom: float = Field(allow_inf_nan=False)
    elevation_top: float = Field(allow_inf_nan=False)
    background: str | None
    foreground: str | None


class CanvasCollectionSummary(StrictModel):
    """Count and exact identities for one embedded canvas-document kind."""

    document_type: CanvasKind
    count: int = Field(ge=0)
    uuids: list[str]


class SceneCanvasSummary(StrictModel):
    """All Scene-owned canvas document collections."""

    tokens: CanvasCollectionSummary
    drawings: CanvasCollectionSummary
    lights: CanvasCollectionSummary
    notes: CanvasCollectionSummary
    sounds: CanvasCollectionSummary
    regions: CanvasCollectionSummary
    tiles: CanvasCollectionSummary
    walls: CanvasCollectionSummary


class SceneSummary(StrictModel):
    """Safe planning view of one exact Foundry Scene."""

    scene_uuid: str
    id: str
    name: str
    active: bool
    navigation: bool
    nav_name: str
    folder_uuid: str | None
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    padding: float = Field(ge=0, allow_inf_nan=False)
    shift_x: int
    shift_y: int
    token_vision: bool
    initial_level_id: str | None
    grid: SceneGridSummary
    levels: list[SceneLevelSummary] = Field(min_length=1)
    canvas: SceneCanvasSummary
    state_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"Scene {field} must be an object")
    return value


def _array(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"Scene {field} must be an array")
    return value


def _string(value: Any, field: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise TypeError(f"Scene {field} must be a string")
    if not allow_empty and not value:
        raise ValueError(f"Scene {field} cannot be empty")
    return value


def _number(value: Any, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"Scene {field} must be a number")
    return value


def _integer(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"Scene {field} must be an integer")
    return value


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"Scene {field} must be a boolean")
    return value


def scene_authoring_state(data: dict[str, Any]) -> dict[str, Any]:
    """Return stable Scene state while omitting generated/transient fields."""

    state = json.loads(json.dumps(data))
    state.pop("thumb", None)
    fog = state.get("fog")
    if isinstance(fog, dict):
        fog.pop("reset", None)
    return state


def scene_fingerprint(data: dict[str, Any]) -> str:
    """Hash the complete stable, sanitized Scene authoring state."""

    canonical = json.dumps(
        scene_authoring_state(data), sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


def _level_summary(value: Any) -> SceneLevelSummary:
    level = _object(value, "level")
    elevation = _object(level.get("elevation"), "level elevation")
    background = _object(level.get("background"), "level background")
    foreground = _object(level.get("foreground"), "level foreground")
    background_src = background.get("src")
    foreground_src = foreground.get("src")
    if background_src is not None:
        background_src = _string(background_src, "level background source")
    if foreground_src is not None:
        foreground_src = _string(foreground_src, "level foreground source")
    return SceneLevelSummary(
        id=_string(level.get("_id"), "level ID", allow_empty=False),
        name=_string(level.get("name"), "level name", allow_empty=False),
        elevation_bottom=_number(elevation.get("bottom"), "level bottom elevation"),
        elevation_top=_number(elevation.get("top"), "level top elevation"),
        background=background_src,
        foreground=foreground_src,
    )


def _collection(
    scene_uuid: str,
    values: Any,
    field: str,
    document_type: CanvasKind,
) -> CanvasCollectionSummary:
    entries = _array(values, field)
    uuids: list[str] = []
    for entry in entries:
        item = _object(entry, f"{field} entry")
        document_id = _string(
            item.get("_id"), f"{field} document ID", allow_empty=False
        )
        uuids.append(f"{scene_uuid}.{document_type}.{document_id}")
    return CanvasCollectionSummary(
        document_type=document_type,
        count=len(entries),
        uuids=uuids,
    )


def summarize_scene(scene_uuid: str, data: dict[str, Any]) -> SceneSummary:
    """Validate a Foundry 14 Scene source and build its concise summary."""

    scene_id = _string(data.get("_id"), "ID", allow_empty=False)
    if scene_uuid != f"Scene.{scene_id}":
        raise ValueError("Scene UUID does not match the returned Scene ID")

    levels = [_level_summary(level) for level in _array(data.get("levels"), "levels")]
    if not levels:
        raise ValueError("Scene must contain at least one level")
    initial_level = data.get("initialLevel")
    if initial_level is not None:
        initial_level = _string(initial_level, "initial level ID", allow_empty=False)
    if initial_level is not None and initial_level not in {
        level.id for level in levels
    }:
        raise ValueError("Scene initial level does not exist in its levels")

    grid = _object(data.get("grid"), "grid")
    folder = data.get("folder")
    if folder is not None:
        folder = _string(folder, "folder ID", allow_empty=False)

    return SceneSummary(
        scene_uuid=scene_uuid,
        id=scene_id,
        name=_string(data.get("name"), "name", allow_empty=False),
        active=_boolean(data.get("active"), "active"),
        navigation=_boolean(data.get("navigation"), "navigation"),
        nav_name=_string(data.get("navName"), "navigation name"),
        folder_uuid=f"Folder.{folder}" if folder is not None else None,
        width=_integer(data.get("width"), "width"),
        height=_integer(data.get("height"), "height"),
        padding=_number(data.get("padding"), "padding"),
        shift_x=_integer(data.get("shiftX"), "horizontal shift"),
        shift_y=_integer(data.get("shiftY"), "vertical shift"),
        token_vision=_boolean(data.get("tokenVision"), "token vision"),
        initial_level_id=initial_level,
        grid=SceneGridSummary(
            type=_integer(grid.get("type"), "grid type"),
            size=_integer(grid.get("size"), "grid size"),
            distance=_number(grid.get("distance"), "grid distance"),
            units=_string(grid.get("units"), "grid units"),
            style=_string(grid.get("style"), "grid style", allow_empty=False),
            thickness=_integer(grid.get("thickness"), "grid thickness"),
            color=_string(grid.get("color"), "grid color", allow_empty=False),
            alpha=_number(grid.get("alpha"), "grid alpha"),
        ),
        levels=levels,
        canvas=SceneCanvasSummary(
            tokens=_collection(scene_uuid, data.get("tokens"), "tokens", "Token"),
            drawings=_collection(
                scene_uuid, data.get("drawings"), "drawings", "Drawing"
            ),
            lights=_collection(
                scene_uuid, data.get("lights"), "lights", "AmbientLight"
            ),
            notes=_collection(scene_uuid, data.get("notes"), "notes", "Note"),
            sounds=_collection(
                scene_uuid, data.get("sounds"), "sounds", "AmbientSound"
            ),
            regions=_collection(scene_uuid, data.get("regions"), "regions", "Region"),
            tiles=_collection(scene_uuid, data.get("tiles"), "tiles", "Tile"),
            walls=_collection(scene_uuid, data.get("walls"), "walls", "Wall"),
        ),
        state_sha256=scene_fingerprint(data),
    )


class SceneGridInput(StrictModel):
    """Verified Foundry 14 grid settings for Scene creation."""

    type: int = Field(default=1, ge=0, le=5)
    size: int = Field(default=100, ge=50, le=500)
    distance: float = Field(default=5, gt=0, le=10000, allow_inf_nan=False)
    units: str = Field(default="ft", max_length=20)
    style: Literal["solidLines"] = "solidLines"
    thickness: int = Field(default=1, ge=1, le=20)
    color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")
    alpha: float = Field(default=0.2, ge=0, le=1, allow_inf_nan=False)


class SceneGridPatch(StrictModel):
    """Partial grid update; omitted fields remain unchanged."""

    type: int | None = Field(default=None, ge=0, le=5)
    size: int | None = Field(default=None, ge=50, le=500)
    distance: float | None = Field(default=None, gt=0, le=10000, allow_inf_nan=False)
    units: str | None = Field(default=None, max_length=20)
    style: Literal["solidLines"] | None = None
    thickness: int | None = Field(default=None, ge=1, le=20)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    alpha: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Grid patch changes nothing")
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Grid patch values cannot be null; omit to preserve")
        return self


class SceneEnvironmentInput(StrictModel):
    """Verified high-level Scene environment controls."""

    darkness_level: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    darkness_lock: bool = False
    global_light_enabled: bool = False
    cycle: bool = True


class SceneEnvironmentPatch(StrictModel):
    """Partial environment update; omitted fields remain unchanged."""

    darkness_level: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    darkness_lock: bool | None = None
    global_light_enabled: bool | None = None
    cycle: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Environment patch changes nothing")
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Environment values cannot be null; omit to preserve")
        return self


def _validate_asset_path(path: str | None) -> None:
    if path is None:
        return
    if not path.startswith("assets/") or not path.lower().endswith(
        (".webp", ".png", ".jpg", ".jpeg", ".webm", ".mp4")
    ):
        raise ValueError("Scene artwork must use an image or video beneath assets/")


class SceneLevelInput(StrictModel):
    """Single verified level used for initial Scene creation."""

    name: str = Field(default="Level", min_length=1, max_length=100)
    elevation_bottom: float = Field(default=0, allow_inf_nan=False)
    elevation_top: float = Field(default=20, allow_inf_nan=False)
    background: SceneAssetPath | None = None
    foreground: SceneAssetPath | None = None
    background_color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")

    @model_validator(mode="after")
    def validate_level(self) -> Self:
        if self.elevation_bottom >= self.elevation_top:
            raise ValueError("Level bottom elevation must be below its top")
        _validate_asset_path(self.background)
        _validate_asset_path(self.foreground)
        return self


class SceneLevelPatch(StrictModel):
    """Partial update for one exact existing Scene level."""

    level_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    elevation_bottom: float | None = Field(default=None, allow_inf_nan=False)
    elevation_top: float | None = Field(default=None, allow_inf_nan=False)
    background: SceneAssetPath | None = None
    foreground: SceneAssetPath | None = None
    background_color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    nullable_fields: ClassVar[frozenset[str]] = frozenset({"background", "foreground"})

    @model_validator(mode="after")
    def validate_level(self) -> Self:
        changes = self.model_fields_set - {"level_id"}
        if not changes:
            raise ValueError("Level patch changes nothing")
        if any(
            getattr(self, field) is None and field not in self.nullable_fields
            for field in changes
        ):
            raise ValueError("Only level artwork may be cleared with null")
        if (
            self.elevation_bottom is not None
            and self.elevation_top is not None
            and self.elevation_bottom >= self.elevation_top
        ):
            raise ValueError("Level bottom elevation must be below its top")
        if "background" in self.model_fields_set:
            _validate_asset_path(self.background)
        if "foreground" in self.model_fields_set:
            _validate_asset_path(self.foreground)
        return self


class SceneCreateRequest(StrictModel):
    """Friendly validated request for a future Scene creation write."""

    name: str = Field(min_length=1, max_length=100)
    width: int = Field(default=3840, ge=100, le=32768)
    height: int = Field(default=2160, ge=100, le=32768)
    padding: float = Field(default=0, ge=0, le=0.5, allow_inf_nan=False)
    shift_x: int = Field(default=0, ge=-32768, le=32768)
    shift_y: int = Field(default=0, ge=-32768, le=32768)
    navigation: bool = True
    nav_name: str = Field(default="", max_length=100)
    token_vision: bool = True
    grid: SceneGridInput = Field(default_factory=SceneGridInput)
    environment: SceneEnvironmentInput = Field(default_factory=SceneEnvironmentInput)
    level: SceneLevelInput = Field(default_factory=SceneLevelInput)
    folder_uuid: str | None = Field(default=None, pattern=r"^Folder\.[A-Za-z0-9_-]+$")


class SceneUpdatePatch(StrictModel):
    """Modeled partial Scene and exact-level update."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    width: int | None = Field(default=None, ge=100, le=32768)
    height: int | None = Field(default=None, ge=100, le=32768)
    padding: float | None = Field(default=None, ge=0, le=0.5, allow_inf_nan=False)
    shift_x: int | None = Field(default=None, ge=-32768, le=32768)
    shift_y: int | None = Field(default=None, ge=-32768, le=32768)
    navigation: bool | None = None
    nav_name: str | None = Field(default=None, max_length=100)
    token_vision: bool | None = None
    grid: SceneGridPatch | None = None
    environment: SceneEnvironmentPatch | None = None
    level: SceneLevelPatch | None = None
    folder_uuid: str | None = Field(default=None, pattern=r"^Folder\.[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Scene patch changes nothing")
        if any(
            getattr(self, field) is None and field != "folder_uuid"
            for field in self.model_fields_set
        ):
            raise ValueError("Only the Scene folder may be cleared with null")
        if ("width" in self.model_fields_set) != ("height" in self.model_fields_set):
            raise ValueError("Scene width and height must be changed together")
        return self


class SceneUpdateRequest(StrictModel):
    """Exact Scene selection and modeled configuration patch."""

    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    patch: SceneUpdatePatch


class SceneConfigurationPlan(StrictModel):
    """Read-only normalized plan for a future create or update operation."""

    operation: Literal["create", "update"]
    scene_uuid: str | None
    expected_sha256: str
    normalized: dict[str, Any]
    asset_paths: list[str]


class SceneMutationResult(StrictModel):
    """Verified result of one Scene create or update operation."""

    scene_uuid: str
    status: Literal["created", "updated", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    summary: SceneSummary


class SceneCloneRequest(StrictModel):
    """Clone one exact Scene into a unique inactive Scene."""

    source_scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=100)
    include_canvas_documents: bool = True
    navigation: bool = False
    preserve_folder: bool = True
    folder_uuid: str | None = Field(default=None, pattern=r"^Folder\.[A-Za-z0-9_-]+$")


class SceneClonePlan(StrictModel):
    """Checksum-bound preview for one Scene clone."""

    source_scene_uuid: str
    source_scene_name: str
    target_name: str
    include_canvas_documents: bool
    navigation: bool
    target_folder_uuid: str | None
    canvas_counts: dict[str, int]
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SceneCloneResult(StrictModel):
    """Verified outcome of cloning one exact Scene."""

    source_scene_uuid: str
    scene_uuid: str
    status: Literal["created", "partial"]
    verified: bool
    mismatches: list[str]
    summary: SceneSummary


class SceneLifecyclePlan(StrictModel):
    """Checksum-bound preview for one exact Scene lifecycle operation."""

    operation: Literal["activate", "deactivate", "delete"]
    scene_uuid: str
    scene_name: str
    current_active_scene_uuid: str | None
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SceneLifecycleResult(StrictModel):
    """Verified outcome of one exact Scene lifecycle operation."""

    scene_uuid: str
    status: Literal["activated", "deactivated", "deleted", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    summary: SceneSummary | None = None


class TokenPlacementRequest(StrictModel):
    """Place one token from an exact world Actor on an exact Scene."""

    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    actor_uuid: str = Field(pattern=r"^Actor\.[A-Za-z0-9_-]+$")
    x: float = Field(ge=0, le=32768, allow_inf_nan=False)
    y: float = Field(ge=0, le=32768, allow_inf_nan=False)
    width: float = Field(default=1, gt=0, le=20, allow_inf_nan=False)
    height: float = Field(default=1, gt=0, le=20, allow_inf_nan=False)
    elevation: float = Field(default=0, allow_inf_nan=False)
    rotation: float = Field(default=0, ge=0, lt=360, allow_inf_nan=False)
    hidden: bool = False
    locked: bool = False
    linked: bool | None = None


class TokenPlacementPlan(StrictModel):
    """Checksum-bound plan for one Actor-backed token placement."""

    scene_uuid: str
    actor_uuid: str
    actor_name: str
    normalized: dict[str, Any]
    duplicate_token_uuid: str | None = None
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PlacedTokenSummary(StrictModel):
    """Verified identity and geometry for one placed token."""

    token_uuid: str
    id: str
    name: str
    actor_uuid: str
    linked: bool
    x: float
    y: float
    width: float
    height: float
    elevation: float
    rotation: float
    hidden: bool
    locked: bool
    level_id: str | None


class TokenPlacementResult(StrictModel):
    """Verified outcome for one token placement."""

    scene_uuid: str
    token_uuid: str
    status: Literal["created", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    token: PlacedTokenSummary


class TokenUpdatePatch(StrictModel):
    """Modeled mutable fields for one placed token."""

    x: float | None = Field(default=None, ge=0, le=32768, allow_inf_nan=False)
    y: float | None = Field(default=None, ge=0, le=32768, allow_inf_nan=False)
    width: float | None = Field(default=None, gt=0, le=20, allow_inf_nan=False)
    height: float | None = Field(default=None, gt=0, le=20, allow_inf_nan=False)
    elevation: float | None = Field(default=None, allow_inf_nan=False)
    rotation: float | None = Field(default=None, ge=0, lt=360, allow_inf_nan=False)
    hidden: bool | None = None
    locked: bool | None = None
    linked: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Token patch changes nothing")
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Token fields cannot be cleared with null")
        return self


class TokenUpdateRequest(StrictModel):
    """Select one exact placed token and describe its bounded update."""

    scene_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+$")
    token_uuid: str = Field(pattern=r"^Scene\.[A-Za-z0-9_-]+\.Token\.[A-Za-z0-9_-]+$")
    patch: TokenUpdatePatch


class TokenMutationPlan(StrictModel):
    """Checksum-bound update or deletion plan for one exact placed token."""

    operation: Literal["update", "delete"]
    scene_uuid: str
    token_uuid: str
    current: PlacedTokenSummary
    normalized: dict[str, Any]
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class TokenUpdateResult(StrictModel):
    """Verified outcome of one exact placed-token update."""

    scene_uuid: str
    token_uuid: str
    status: Literal["updated", "unchanged", "partial"]
    verified: bool
    mismatches: list[str]
    token: PlacedTokenSummary


class TokenDeletionResult(StrictModel):
    """Verified outcome of deleting one exact placed token."""

    scene_uuid: str
    token_uuid: str
    status: Literal["deleted", "partial"]
    verified: bool
    mismatches: list[str]


def _request_assets(data: dict[str, Any]) -> list[str]:
    level = data.get("level")
    if not isinstance(level, dict):
        return []
    return [
        value
        for field in ("background", "foreground")
        if isinstance((value := level.get(field)), str)
    ]


def _plan_hash(data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def plan_scene_lifecycle(
    operation: Literal["activate", "deactivate", "delete"],
    summary: SceneSummary,
    active_scene_id: str | None,
) -> SceneLifecyclePlan:
    """Bind one lifecycle action to the Scene and current active Scene."""

    active_uuid = f"Scene.{active_scene_id}" if active_scene_id else None
    if operation == "delete" and (summary.active or active_uuid == summary.scene_uuid):
        raise ValueError("The active Scene cannot be deleted")
    expected = _plan_hash(
        {
            "operation": operation,
            "scene_uuid": summary.scene_uuid,
            "scene_state_sha256": summary.state_sha256,
            "current_active_scene_uuid": active_uuid,
        }
    )
    return SceneLifecyclePlan(
        operation=operation,
        scene_uuid=summary.scene_uuid,
        scene_name=summary.name,
        current_active_scene_uuid=active_uuid,
        expected_sha256=expected,
    )


def summarize_placed_token(
    scene_uuid: str, value: dict[str, Any]
) -> PlacedTokenSummary:
    """Validate the stored identity and geometry of one Scene token."""

    token_id = _string(value.get("_id"), "token ID", allow_empty=False)
    actor_id = _string(value.get("actorId"), "token actor ID", allow_empty=False)
    return PlacedTokenSummary(
        token_uuid=f"{scene_uuid}.Token.{token_id}",
        id=token_id,
        name=_string(value.get("name"), "token name", allow_empty=False),
        actor_uuid=f"Actor.{actor_id}",
        linked=_boolean(value.get("actorLink"), "token actor link"),
        x=_number(value.get("x"), "token x"),
        y=_number(value.get("y"), "token y"),
        width=_number(value.get("width"), "token width"),
        height=_number(value.get("height"), "token height"),
        elevation=_number(value.get("elevation", 0), "token elevation"),
        rotation=_number(value.get("rotation", 0), "token rotation"),
        hidden=_boolean(value.get("hidden", False), "token hidden"),
        locked=_boolean(value.get("locked", False), "token locked"),
        level_id=(
            _string(value["level"], "token level", allow_empty=False)
            if value.get("level") is not None
            else None
        ),
    )


def _selected_token(
    scene_uuid: str, token_uuid: str, scene_data: dict[str, Any]
) -> dict[str, Any]:
    prefix = f"{scene_uuid}.Token."
    if not token_uuid.startswith(prefix):
        raise ValueError("Token UUID does not belong to the selected Scene")
    token_id = token_uuid.removeprefix(prefix)
    for raw in _array(scene_data.get("tokens"), "tokens"):
        token = _object(raw, "token")
        if token.get("_id") == token_id:
            return token
    raise ValueError("Selected token does not exist on the Scene")


def plan_token_update(
    request: TokenUpdateRequest,
    scene: SceneSummary,
    scene_data: dict[str, Any],
) -> TokenMutationPlan:
    """Build a bounded partial update for one exact placed token."""

    if request.scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    current_data = _selected_token(request.scene_uuid, request.token_uuid, scene_data)
    current = summarize_placed_token(request.scene_uuid, current_data)
    patch = request.patch.model_dump(exclude_unset=True)
    if "linked" in patch:
        patch["actorLink"] = patch.pop("linked")

    target_x = patch.get("x", current.x)
    target_y = patch.get("y", current.y)
    target_width = patch.get("width", current.width)
    target_height = patch.get("height", current.height)
    if target_x + target_width * scene.grid.size > scene.width:
        raise ValueError("Token width extends beyond the Scene")
    if target_y + target_height * scene.grid.size > scene.height:
        raise ValueError("Token height extends beyond the Scene")

    normalized = {
        field: value
        for field, value in patch.items()
        if current_data.get(field) != value
    }
    expected = _plan_hash(
        {
            "operation": "update_token",
            "scene_state_sha256": scene.state_sha256,
            "token_uuid": request.token_uuid,
            "current_token": current_data,
            "normalized": normalized,
        }
    )
    return TokenMutationPlan(
        operation="update",
        scene_uuid=request.scene_uuid,
        token_uuid=request.token_uuid,
        current=current,
        normalized=normalized,
        expected_sha256=expected,
    )


def plan_token_deletion(
    scene_uuid: str,
    token_uuid: str,
    scene: SceneSummary,
    scene_data: dict[str, Any],
) -> TokenMutationPlan:
    """Bind deletion to one exact current placed token and Scene state."""

    if scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    current_data = _selected_token(scene_uuid, token_uuid, scene_data)
    current = summarize_placed_token(scene_uuid, current_data)
    expected = _plan_hash(
        {
            "operation": "delete_token",
            "scene_state_sha256": scene.state_sha256,
            "token_uuid": token_uuid,
            "current_token": current_data,
        }
    )
    return TokenMutationPlan(
        operation="delete",
        scene_uuid=scene_uuid,
        token_uuid=token_uuid,
        current=current,
        normalized={},
        expected_sha256=expected,
    )


def verify_token_changes(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Compare only the modeled fields requested by a token update."""

    return [field for field, value in expected.items() if actual.get(field) != value]


def plan_token_placement(
    request: TokenPlacementRequest,
    scene: SceneSummary,
    scene_data: dict[str, Any],
    actor_data: dict[str, Any],
) -> TokenPlacementPlan:
    """Build one bounded token source from an Actor's current prototype token."""

    actor_id = _string(actor_data.get("_id"), "Actor ID", allow_empty=False)
    actor_name = _string(actor_data.get("name"), "Actor name", allow_empty=False)
    if request.actor_uuid != f"Actor.{actor_id}":
        raise ValueError("Actor UUID does not match the returned Actor ID")
    if request.scene_uuid != scene.scene_uuid:
        raise ValueError("Scene UUID does not match the selected Scene")
    if request.x + request.width * scene.grid.size > scene.width:
        raise ValueError("Token width extends beyond the Scene")
    if request.y + request.height * scene.grid.size > scene.height:
        raise ValueError("Token height extends beyond the Scene")

    source = deepcopy(
        _object(actor_data.get("prototypeToken"), "Actor prototype token")
    )
    source.pop("_id", None)
    source.pop("id", None)
    source.update(
        {
            "name": actor_name,
            "actorId": actor_id,
            "x": request.x,
            "y": request.y,
            "width": request.width,
            "height": request.height,
            "elevation": request.elevation,
            "rotation": request.rotation,
            "hidden": request.hidden,
            "locked": request.locked,
            "level": scene.initial_level_id or scene.levels[0].id,
        }
    )
    if request.linked is not None:
        source["actorLink"] = request.linked
    source.setdefault("actorLink", False)

    duplicate = None
    compared = (
        "actorId",
        "actorLink",
        "x",
        "y",
        "width",
        "height",
        "elevation",
        "rotation",
        "level",
    )
    for raw in _array(scene_data.get("tokens"), "tokens"):
        token = _object(raw, "token")
        if all(token.get(field) == source.get(field) for field in compared):
            token_id = _string(token.get("_id"), "token ID", allow_empty=False)
            duplicate = f"{scene.scene_uuid}.Token.{token_id}"
            break

    expected = _plan_hash(
        {
            "operation": "place_token",
            "scene_state_sha256": scene.state_sha256,
            "actor_uuid": request.actor_uuid,
            "prototype_token": actor_data.get("prototypeToken"),
            "normalized": source,
            "duplicate_token_uuid": duplicate,
        }
    )
    return TokenPlacementPlan(
        scene_uuid=scene.scene_uuid,
        actor_uuid=request.actor_uuid,
        actor_name=actor_name,
        normalized=source,
        duplicate_token_uuid=duplicate,
        expected_sha256=expected,
    )


def verify_token_placement(
    expected: dict[str, Any], actual: dict[str, Any]
) -> list[str]:
    """Compare the Actor identity and authored placement fields after creation."""

    mismatches: list[str] = []
    for field in (
        "name",
        "actorId",
        "actorLink",
        "x",
        "y",
        "width",
        "height",
        "elevation",
        "rotation",
        "hidden",
        "locked",
        "level",
    ):
        if actual.get(field) != expected.get(field):
            mismatches.append(field)
    return mismatches


def plan_scene_create(request: SceneCreateRequest) -> SceneConfigurationPlan:
    """Normalize a valid create request without performing a write."""

    normalized = request.model_dump()
    return SceneConfigurationPlan(
        operation="create",
        scene_uuid=None,
        expected_sha256=_plan_hash(normalized),
        normalized=normalized,
        asset_paths=_request_assets(normalized),
    )


def plan_scene_update(
    request: SceneUpdateRequest, current: dict[str, Any]
) -> SceneConfigurationPlan:
    """Validate one update against the current observed Scene state."""

    summary = summarize_scene(request.scene_uuid, current)
    patch = request.patch.model_dump(exclude_unset=True)
    level = patch.get("level")
    if isinstance(level, dict):
        selected = next(
            (item for item in summary.levels if item.id == level["level_id"]), None
        )
        if selected is None:
            raise ValueError("Selected Scene level does not exist")
        bottom = level.get("elevation_bottom", selected.elevation_bottom)
        top = level.get("elevation_top", selected.elevation_top)
        if bottom >= top:
            raise ValueError("Level bottom elevation must be below its top")
    return SceneConfigurationPlan(
        operation="update",
        scene_uuid=request.scene_uuid,
        expected_sha256=summary.state_sha256,
        normalized=patch,
        asset_paths=_request_assets(patch),
    )


def scene_create_source(request: SceneCreateRequest) -> dict[str, Any]:
    """Translate friendly creation input to the verified Foundry 14 shape."""

    level = request.level
    source: dict[str, Any] = {
        "name": request.name,
        "navigation": request.navigation,
        "navName": request.nav_name,
        "width": request.width,
        "height": request.height,
        "padding": request.padding,
        "shiftX": request.shift_x,
        "shiftY": request.shift_y,
        "grid": request.grid.model_dump(),
        "tokenVision": request.token_vision,
        "environment": {
            "darknessLevel": request.environment.darkness_level,
            "darknessLock": request.environment.darkness_lock,
            "globalLight": {"enabled": request.environment.global_light_enabled},
            "cycle": request.environment.cycle,
        },
        "levels": [
            {
                "name": level.name,
                "elevation": {
                    "bottom": level.elevation_bottom,
                    "top": level.elevation_top,
                },
                "background": {
                    "src": level.background,
                    "color": level.background_color,
                },
                "foreground": {"src": level.foreground},
            }
        ],
    }
    if request.folder_uuid is not None:
        source["folder"] = request.folder_uuid.removeprefix("Folder.")
    return source


SCENE_EMBEDDED_COLLECTIONS = (
    "tokens",
    "walls",
    "lights",
    "sounds",
    "tiles",
    "drawings",
    "notes",
    "regions",
    "templates",
)


def plan_scene_clone(
    request: SceneCloneRequest, current: dict[str, Any]
) -> SceneClonePlan:
    """Bind one clone request to the exact current source Scene."""

    summary = summarize_scene(request.source_scene_uuid, current)
    target_folder = (
        request.folder_uuid
        if request.folder_uuid is not None
        else summary.folder_uuid
        if request.preserve_folder
        else None
    )
    counts = {
        collection: len(items)
        for collection in SCENE_EMBEDDED_COLLECTIONS
        if isinstance((items := current.get(collection)), list) and items
    }
    expected = _plan_hash(
        {
            "operation": "clone_scene",
            "source_scene_sha256": summary.state_sha256,
            "target_name": request.name,
            "include_canvas_documents": request.include_canvas_documents,
            "navigation": request.navigation,
            "target_folder_uuid": target_folder,
        }
    )
    return SceneClonePlan(
        source_scene_uuid=request.source_scene_uuid,
        source_scene_name=summary.name,
        target_name=request.name,
        include_canvas_documents=request.include_canvas_documents,
        navigation=request.navigation,
        target_folder_uuid=target_folder,
        canvas_counts=counts if request.include_canvas_documents else {},
        expected_sha256=expected,
    )


def scene_clone_source(
    request: SceneCloneRequest, current: dict[str, Any]
) -> dict[str, Any]:
    """Copy trusted Scene data while forcing a new inactive root document."""

    source = deepcopy(current)
    for field in ("_id", "id", "uuid", "active", "thumb", "fog", "fogReset"):
        source.pop(field, None)
    source["name"] = request.name
    source["navigation"] = request.navigation
    if request.folder_uuid is not None:
        source["folder"] = request.folder_uuid.removeprefix("Folder.")
    elif not request.preserve_folder:
        source["folder"] = None
    if not request.include_canvas_documents:
        for collection in SCENE_EMBEDDED_COLLECTIONS:
            source[collection] = []
    return source


def _embedded_ids(data: dict[str, Any], collection: str) -> set[str]:
    values = data.get(collection, [])
    if not isinstance(values, list):
        return set()
    return {
        value["_id"]
        for value in values
        if isinstance(value, dict) and isinstance(value.get("_id"), str)
    }


def verify_scene_clone(
    request: SceneCloneRequest,
    before: dict[str, Any],
    after: dict[str, Any],
) -> list[str]:
    """Verify clone identity, root settings, and embedded collection counts."""

    expected = scene_clone_source(request, before)
    mismatches: list[str] = []
    root = {
        key: value
        for key, value in expected.items()
        if key not in {*SCENE_EMBEDDED_COLLECTIONS, "levels", "initialLevel"}
    }
    _compare(root, after, "", mismatches)
    if after.get("active") is not False:
        mismatches.append("active")
    expected_levels = expected.get("levels")
    actual_levels = after.get("levels")
    if (
        not isinstance(expected_levels, list)
        or not isinstance(actual_levels, list)
        or len(expected_levels) != len(actual_levels)
    ):
        mismatches.append("levels")
    for collection in SCENE_EMBEDDED_COLLECTIONS:
        before_ids = _embedded_ids(before, collection)
        after_ids = _embedded_ids(after, collection)
        expected_count = len(before_ids) if request.include_canvas_documents else 0
        if len(after_ids) != expected_count:
            mismatches.append(collection)
    return mismatches


def scene_update_source(
    patch: SceneUpdatePatch, current: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Translate a modeled partial update without accepting arbitrary paths."""

    data = patch.model_dump(exclude_unset=True)
    level = data.pop("level", None)
    if level is not None:
        if current is None:
            raise ValueError("Current Scene data is required for a level update")
        levels = deepcopy(_array(current.get("levels"), "levels"))
        selected = next(
            (item for item in levels if item.get("_id") == level["level_id"]), None
        )
        if not isinstance(selected, dict):
            raise ValueError("Selected Scene level does not exist")
        level.pop("level_id")
        if "name" in level:
            selected["name"] = level.pop("name")
        elevation = selected.get("elevation")
        if not isinstance(elevation, dict):
            raise TypeError("Stored Scene level elevation is invalid")
        if "elevation_bottom" in level:
            elevation["bottom"] = level.pop("elevation_bottom")
        if "elevation_top" in level:
            elevation["top"] = level.pop("elevation_top")
        background = selected.get("background")
        foreground = selected.get("foreground")
        if not isinstance(background, dict) or not isinstance(foreground, dict):
            raise TypeError("Stored Scene level artwork is invalid")
        if "background" in level:
            background["src"] = level.pop("background")
        if "background_color" in level:
            background["color"] = level.pop("background_color")
        if "foreground" in level:
            foreground["src"] = level.pop("foreground")
        data["levels"] = levels
    changes: dict[str, Any] = {}
    aliases = {
        "shift_x": "shiftX",
        "shift_y": "shiftY",
        "nav_name": "navName",
        "token_vision": "tokenVision",
    }
    for key, value in data.items():
        if key == "folder_uuid":
            changes["folder"] = (
                value.removeprefix("Folder.") if isinstance(value, str) else None
            )
        elif key == "environment":
            environment: dict[str, Any] = {}
            environment_aliases = {
                "darkness_level": "darknessLevel",
                "darkness_lock": "darknessLock",
                "global_light_enabled": "globalLight",
                "cycle": "cycle",
            }
            for env_key, env_value in value.items():
                target = environment_aliases[env_key]
                if target == "globalLight":
                    environment[target] = {"enabled": env_value}
                else:
                    environment[target] = env_value
            changes["environment"] = environment
        else:
            changes[aliases.get(key, key)] = value
    return changes


def _compare(expected: Any, actual: Any, path: str, mismatches: list[str]) -> None:
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            mismatches.append(path)
            return
        for key, value in expected.items():
            _compare(
                value, actual.get(key), f"{path}.{key}" if path else key, mismatches
            )
        return
    if expected != actual:
        mismatches.append(path)


def verify_scene_changes(
    expected: dict[str, Any], after: dict[str, Any], *, created: bool = False
) -> list[str]:
    """Compare all authored fields with a Scene read-back."""

    mismatches: list[str] = []
    if created:
        root = dict(expected)
        levels = root.pop("levels", [])
        _compare(root, after, "", mismatches)
        actual_levels = after.get("levels")
        if not isinstance(actual_levels, list) or len(actual_levels) != len(levels):
            mismatches.append("levels")
        else:
            for index, level in enumerate(levels):
                _compare(level, actual_levels[index], f"levels.{index}", mismatches)
    else:
        _compare(expected, after, "", mismatches)
    return mismatches
