"""Bounded campaign-content inputs and translations for installed Foundry 14.368."""

import hashlib
import html
import json
import re
from html.parser import HTMLParser
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from foundry_mcp.actor import StrictModel
from foundry_mcp.local_assets import parts

Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Sort = Annotated[int, Field(ge=0, le=2_000_000_000)]
Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
FolderKind = Literal["Actor", "Item", "Scene", "JournalEntry", "RollTable", "Playlist"]
Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{16}$")]
UUID = Annotated[
    str,
    StringConstraints(
        pattern=r"^(JournalEntry|RollTable|Playlist|Folder|Scene)\.[A-Za-z0-9]{16}(\.(JournalEntryPage|TableResult|PlaylistSound)\.[A-Za-z0-9]{16})?$"
    ),
]
COLLECTIONS = {
    "JournalEntry": ("pages", "JournalEntryPage"),
    "RollTable": ("results", "TableResult"),
    "Playlist": ("sounds", "PlaylistSound"),
}
ROOT_FIELDS = {
    "JournalEntry": {
        "_id",
        "name",
        "pages",
        "categories",
        "folder",
        "sort",
        "ownership",
    },
    "JournalEntryPage": {
        "_id",
        "name",
        "type",
        "title",
        "image",
        "text",
        "video",
        "src",
        "category",
        "sort",
        "ownership",
    },
    "RollTable": {
        "_id",
        "name",
        "img",
        "description",
        "results",
        "formula",
        "replacement",
        "displayRoll",
        "folder",
        "sort",
        "ownership",
    },
    "TableResult": {
        "_id",
        "name",
        "type",
        "img",
        "description",
        "documentUuid",
        "weight",
        "range",
        "drawn",
    },
    "Playlist": {
        "_id",
        "name",
        "description",
        "sounds",
        "channel",
        "mode",
        "playing",
        "fade",
        "folder",
        "sorting",
        "seed",
        "sort",
        "ownership",
    },
    "PlaylistSound": {
        "_id",
        "name",
        "description",
        "path",
        "channel",
        "playing",
        "pausedTime",
        "repeat",
        "volume",
        "fade",
        "sort",
    },
    "Folder": {"_id", "name", "type", "folder", "sorting", "sort", "color"},
    "Scene": {"_id", "name", "playlist", "playlistSound"},
}


def fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def validate_uuid(uuid: str) -> tuple[str, str | None]:
    pieces = uuid.split(".")
    root = pieces[0]
    if not re.fullmatch(
        r"(JournalEntry|RollTable|Playlist|Folder|Scene)\.[A-Za-z0-9]{16}(\.(JournalEntryPage|TableResult|PlaylistSound)\.[A-Za-z0-9]{16})?",
        uuid,
    ):
        raise ValueError("Select one exact world campaign document UUID")
    if len(pieces) == 4 and COLLECTIONS.get(root, (None, None))[1] != pieces[2]:
        raise ValueError("Embedded UUID does not belong to its parent type")
    return root, pieces[2] if len(pieces) == 4 else None


class SafeHTML(HTMLParser):
    """Only inert formatting; links and media are generated from typed inputs."""

    tags: ClassVar[set[str]] = {
        "p",
        "br",
        "strong",
        "em",
        "b",
        "i",
        "u",
        "s",
        "ul",
        "ol",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "hr",
        "table",
        "thead",
        "tbody",
        "tr",
        "td",
        "th",
        "code",
        "pre",
    }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.tags or attrs:
            raise ValueError(
                "HTML permits inert formatting tags without attributes; use typed links"
            )

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.tags:
            raise ValueError("Unsupported HTML tag")

    def handle_decl(self, decl: str) -> None:
        raise ValueError("HTML declarations are not supported")


def safe_html(value: str) -> str:
    if re.search(r"@|\[\[|&(?:#|commat)", value):
        raise ValueError(
            "Inline rolls and enrichers are not accepted; use typed document links"
        )
    parser = SafeHTML(convert_charrefs=True)
    parser.feed(value)
    if parser.rawdata:
        raise ValueError("Incomplete HTML markup is not supported")
    return value


class DocumentLink(StrictModel):
    uuid: str = Field(
        min_length=1,
        max_length=500,
        pattern=r"^(?:(?:Actor|Item|Scene|RollTable|JournalEntry)\.[A-Za-z0-9]{16}|Compendium\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.(?:Actor|Item|Scene|RollTable|JournalEntry)\.[A-Za-z0-9]{16})$",
    )
    label: Name

    @field_validator("label")
    @classmethod
    def safe_label(cls, value: str) -> str:
        if any(c in value for c in "{}[]@<>&"):
            raise ValueError("Link labels must be plain text")
        return value


class AssetLink(StrictModel):
    path: str = Field(max_length=512)
    label: Name

    @field_validator("path")
    @classmethod
    def safe_path(cls, value: str) -> str:
        if not value.startswith("assets/"):
            raise ValueError("Select a file from the approved assets export")
        parts(value.removeprefix("assets/"))
        if any(c in value for c in "<>\"'{}[]@&"):
            raise ValueError("Asset path contains markup")
        return value


class Journal(StrictModel):
    kind: Literal["journal"] = "journal"
    name: Name
    folder_uuid: UUID | None = None
    sort: Sort = 0


class Page(StrictModel):
    kind: Literal["page"] = "page"
    name: Name
    page_type: Literal["text", "image", "pdf", "video"] = "text"
    content: str = Field(default="", max_length=100_000)
    asset: AssetLink | None = None
    links: list[DocumentLink] = Field(default_factory=list, max_length=50)
    asset_links: list[AssetLink] = Field(default_factory=list, max_length=50)
    caption: str = Field(default="", max_length=2000)
    sort: Sort = 0
    title_show: bool = True
    title_level: int = Field(default=1, ge=1, le=6)
    video_loop: bool = False
    video_volume: Unit = 0.5

    @model_validator(mode="after")
    def validate_page(self) -> Self:
        safe_html(self.content)
        if self.page_type == "text":
            if self.asset:
                raise ValueError("Text pages use asset_links, not a media source")
        else:
            if not self.asset or self.content or self.links or self.asset_links:
                raise ValueError(
                    "Media pages require one asset and no text content or links"
                )
            extensions = {
                "image": (".webp", ".png", ".jpg", ".jpeg"),
                "pdf": (".pdf",),
                "video": (".webm", ".mp4", ".m4v"),
            }
            if not self.asset.path.lower().endswith(extensions[self.page_type]):
                raise ValueError("Asset extension does not match page type")
        return self


class Table(StrictModel):
    kind: Literal["table"] = "table"
    name: Name
    description: str = Field(default="", max_length=20_000)
    replacement: bool = True
    display_roll: bool = True
    folder_uuid: UUID | None = None
    sort: Sort = 0

    _safe_description = field_validator("description")(safe_html)


class TableResult(StrictModel):
    kind: Literal["result"] = "result"
    name: Name
    description: str = Field(default="", max_length=20_000)
    link: DocumentLink | None = None
    weight: int = Field(default=1, ge=1, le=10_000)
    range: tuple[int, int] = (1, 1)

    _safe_description = field_validator("description")(safe_html)

    @field_validator("range")
    @classmethod
    def valid_range(cls, value: tuple[int, int]) -> tuple[int, int]:
        if not 1 <= value[0] <= value[1] <= 1_000_000:
            raise ValueError("Ranges must ascend within 1..1000000")
        return value


class Playlist(StrictModel):
    kind: Literal["playlist"] = "playlist"
    name: Name
    description: str = Field(default="", max_length=20_000)
    mode: Literal["sequential", "shuffle", "simultaneous", "soundboard"] = "sequential"
    channel: Literal["music", "environment", "interface"] = "music"
    fade_ms: int = Field(default=1, ge=1, le=60_000)
    sorting: Literal["a", "m"] = "m"
    folder_uuid: UUID | None = None
    sort: Sort = 0


class Track(StrictModel):
    kind: Literal["track"] = "track"
    name: Name
    asset: AssetLink
    description: str = Field(default="", max_length=20_000)
    volume: Unit = 0.5
    repeat: bool = False
    fade_ms: int = Field(default=0, ge=0, le=60_000)
    sort: Sort = 0

    @field_validator("asset")
    @classmethod
    def audio(cls, value: AssetLink) -> AssetLink:
        if not value.path.lower().endswith(
            (".wav", ".ogg", ".mp3", ".flac", ".m4a", ".webm")
        ):
            raise ValueError("Track must select a supported audio file")
        return value


class Folder(StrictModel):
    kind: Literal["folder"] = "folder"
    name: Name
    document_type: FolderKind
    folder_uuid: UUID | None = None
    sorting: Literal["a", "m"] = "m"
    sort: Sort = 0
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


Content = Annotated[
    Journal | Page | Table | TableResult | Playlist | Track | Folder,
    Field(discriminator="kind"),
]
KINDS = {
    "journal": "JournalEntry",
    "page": "JournalEntryPage",
    "table": "RollTable",
    "result": "TableResult",
    "playlist": "Playlist",
    "track": "PlaylistSound",
    "folder": "Folder",
}


class Create(StrictModel):
    action: Literal["create"] = "create"
    document: Content
    parent_uuid: UUID | None = None


class Update(StrictModel):
    """Replace the modeled settings of one exact document; preserves other fields."""

    action: Literal["update"] = "update"
    uuid: UUID
    document: Content


class Delete(StrictModel):
    action: Literal["delete"] = "delete"
    uuid: UUID


class Archive(StrictModel):
    action: Literal["archive"] = "archive"
    uuid: UUID
    archived: bool


class PermissionEntry(StrictModel):
    user_id: Id
    level: Literal[0, 1, 2, 3]


class Permissions(StrictModel):
    action: Literal["permissions"] = "permissions"
    uuid: UUID
    default: Literal[-1, 0, 1, 2, 3] | None = None
    users: list[PermissionEntry] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if self.default is None and not self.users:
            raise ValueError("Select at least one permission change")
        if len({u.user_id for u in self.users}) != len(self.users):
            raise ValueError("Duplicate user IDs")
        return self


class Reorder(StrictModel):
    action: Literal["reorder"] = "reorder"
    uuid: UUID
    ordered_uuids: list[UUID] = Field(min_length=1, max_length=100)


class TableOperation(StrictModel):
    action: Literal["normalize", "draw", "reset"]
    uuid: UUID


class Playback(StrictModel):
    action: Literal["play", "stop"]
    uuid: UUID


class SceneAudio(StrictModel):
    action: Literal["scene_audio"] = "scene_audio"
    uuid: UUID
    playlist_uuid: UUID | None = None
    track_uuid: UUID | None = None


Operation = Annotated[
    Create
    | Update
    | Delete
    | Archive
    | Permissions
    | Reorder
    | TableOperation
    | Playback
    | SceneAudio,
    Field(discriminator="action"),
]


class CampaignRequest(StrictModel):
    operation: Operation


class CampaignPreview(StrictModel):
    action: str
    target_uuid: str | None
    parent_uuid: str | None = None
    document_type: str
    before: dict[str, Any]
    changes: dict[str, Any]
    dependencies: dict[str, str]
    affected_uuids: list[str]
    expected_sha256: str
    warnings: list[str] = Field(default_factory=list)


class CampaignResult(StrictModel):
    status: Literal["created", "updated", "deleted", "unchanged", "partial", "drawn"]
    uuid: str | None
    verified: bool
    mismatches: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)
    roll: int | None = None
    result_uuids: list[str] = Field(default_factory=list)


def source(
    document: Journal | Page | Table | TableResult | Playlist | Track | Folder,
) -> dict[str, Any]:
    data: dict[str, Any] = {"name": document.name}
    if hasattr(document, "sort"):
        data["sort"] = document.sort
    if isinstance(document, (Journal, Table, Playlist, Folder)):
        folder = document.folder_uuid
        if folder and not re.fullmatch(r"Folder\.[A-Za-z0-9]{16}", folder):
            raise ValueError("Select an exact Folder UUID")
        data["folder"] = folder.split(".")[1] if folder else None
    if isinstance(document, Page):
        data.update(
            type=document.page_type,
            title={"show": document.title_show, "level": document.title_level},
        )
        if document.page_type == "text":
            links = "".join(
                f"<p>@UUID[{link.uuid}]{{{link.label}}}</p>" for link in document.links
            )
            assets = "".join(
                f'<p><a href="{html.escape(link.path, quote=True)}">{html.escape(link.label)}</a></p>'
                for link in document.asset_links
            )
            data["text"] = {"content": document.content + links + assets, "format": 1}
        else:
            assert document.asset
            data["src"] = document.asset.path
            if document.page_type == "image":
                data["image"] = {"caption": document.caption}
            if document.page_type == "video":
                data["video"] = {
                    "controls": True,
                    "autoplay": False,
                    "loop": document.video_loop,
                    "volume": document.video_volume,
                }
    elif isinstance(document, Table):
        data.update(
            description=document.description,
            replacement=document.replacement,
            displayRoll=document.display_roll,
        )
    elif isinstance(document, TableResult):
        data.update(
            type="document" if document.link else "text",
            description=document.description,
            weight=document.weight,
            range=list(document.range),
            documentUuid=document.link.uuid if document.link else None,
        )
    elif isinstance(document, Playlist):
        data.update(
            description=document.description,
            mode={"soundboard": -1, "sequential": 0, "shuffle": 1, "simultaneous": 2}[
                document.mode
            ],
            channel=document.channel,
            fade=document.fade_ms,
            sorting=document.sorting,
        )
    elif isinstance(document, Track):
        data.update(
            path=document.asset.path,
            description=document.description,
            volume=document.volume,
            repeat=document.repeat,
            fade=document.fade_ms,
        )
    elif isinstance(document, Folder):
        data.update(
            type=document.document_type, sorting=document.sorting, color=document.color
        )
    return data
