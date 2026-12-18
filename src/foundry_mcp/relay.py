"""HTTP client for the ThreeHats Foundry VTT relay."""

import json
import re
from enum import StrEnum
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from foundry_mcp.artwork import ArtworkRequest
from foundry_mcp.config import Settings
from foundry_mcp.npc import CreateNpcInput, build_npc_actor_data


class RelayError(RuntimeError):
    """Raised when communication with the Foundry relay fails."""


class ConnectedSession(BaseModel):
    """Safe subset of information about a Foundry browser session."""

    model_config = ConfigDict(populate_by_name=True)

    client_id: str = Field(alias="clientId")
    world_id: str = Field(alias="worldId")
    world_title: str = Field(alias="worldTitle")
    foundry_version: str = Field(alias="foundryVersion")
    system_id: str = Field(alias="systemId")
    system_title: str = Field(alias="systemTitle")
    system_version: str = Field(alias="systemVersion")
    browser_name: str | None = Field(default=None, alias="tokenName")
    is_online: bool = Field(alias="isOnline")


class ClientsResponse(BaseModel):
    """Response returned by the relay's GET /clients endpoint."""

    clients: list[ConnectedSession]
    total: int


class WorldIdentity(BaseModel):
    """Foundry world identifier and display title."""

    id: str
    title: str


class SystemInfo(BaseModel):
    """Game system installed for the current world."""

    id: str
    title: str
    version: str


class ModuleInfo(BaseModel):
    """Foundry module reported by the world-info endpoint."""

    id: str
    title: str
    version: str
    active: bool


class WorldUser(BaseModel):
    """Non-sensitive summary of a Foundry user."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    role: int
    is_gm: bool = Field(alias="isGM")
    active: bool


class ActiveScene(BaseModel):
    """Currently active Foundry scene."""

    id: str
    name: str


class WorldInfo(BaseModel):
    """Safe, typed subset of Foundry world information."""

    model_config = ConfigDict(populate_by_name=True)

    world: WorldIdentity
    system: SystemInfo
    foundry_version: str = Field(alias="foundryVersion")
    modules: list[ModuleInfo]
    users: list[WorldUser]
    active_scene: ActiveScene | None = Field(default=None, alias="activeScene")


class WorldInfoResponse(BaseModel):
    """Envelope returned by the relay's GET /world-info endpoint."""

    data: WorldInfo


class DocumentType(StrEnum):
    """Foundry document types allowed by the search tool."""

    ACTOR = "Actor"
    ITEM = "Item"
    SCENE = "Scene"
    JOURNAL_ENTRY = "JournalEntry"
    ROLL_TABLE = "RollTable"
    PLAYLIST = "Playlist"
    MACRO = "Macro"
    CARDS = "Cards"


class FolderDocumentType(StrEnum):
    """World-document folder types supported by authored content."""

    ACTOR = "Actor"
    ITEM = "Item"
    SCENE = "Scene"
    JOURNAL_ENTRY = "JournalEntry"
    ROLL_TABLE = "RollTable"
    PLAYLIST = "Playlist"


class CanvasDocumentType(StrEnum):
    """Scene-owned document collections supported by the relay."""

    TOKENS = "tokens"
    WALLS = "walls"
    LIGHTS = "lights"
    SOUNDS = "sounds"
    TILES = "tiles"
    DRAWINGS = "drawings"
    NOTES = "notes"
    REGIONS = "regions"


class SearchResult(BaseModel):
    """Minimal identifying information returned by a Foundry search."""

    model_config = ConfigDict(populate_by_name=True)

    uuid: str
    id: str
    name: str
    img: str | None = None
    document_type: str = Field(alias="documentType")


class SearchResponse(BaseModel):
    """Envelope returned by the relay's GET /search endpoint."""

    results: list[SearchResult]


class FolderEntityReference(BaseModel):
    """Minimal world-document identity returned inside a folder."""

    uuid: str
    id: str
    name: str
    type: str


class WorldFolder(BaseModel):
    """A world folder and its minimal entity references."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    uuid: str
    name: str
    document_type: FolderDocumentType = Field(alias="type")
    parent_folder: str | None = Field(default=None, alias="parentFolder")
    entities: list[FolderEntityReference] = Field(default_factory=list)


class EntityData(BaseModel):
    """Foundry document with validated identity and type-specific extra fields."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    id: str = Field(alias="_id")
    name: str


class EntityResponse(BaseModel):
    """Envelope returned by the relay's GET /get endpoint."""

    uuid: str
    data: EntityData


class EntityResult(BaseModel):
    """Filtered Foundry document returned to an MCP client."""

    model_config = ConfigDict(populate_by_name=True)

    uuid: str
    document_type: str = Field(alias="documentType")
    data: EntityData


class CreateEntityResponse(BaseModel):
    """Envelope returned by the relay's POST /create endpoint."""

    type: str
    uuid: str
    entity: EntityData


class CanvasDocumentsResponse(BaseModel):
    """Envelope returned by the relay's canvas document routes."""

    type: str
    scene_id: str = Field(alias="sceneId")
    document_type: str = Field(alias="documentType")
    data: list[dict[str, Any]]


class CanvasDeletionResponse(BaseModel):
    """Envelope returned after deleting one canvas document."""

    model_config = ConfigDict(populate_by_name=True)

    type: str
    scene_id: str = Field(alias="sceneId")
    document_type: str = Field(alias="documentType")
    success: bool


class NpcCreationResult(BaseModel):
    """Result of creating an NPC or finding an exact existing Actor."""

    created: bool
    uuid: str
    id: str
    name: str
    type: str
    reason: Literal["created", "exact_name_match"]


BLOCKED_DOCUMENT_KEYS = frozenset({"_stats", "ownership", "flags", "sort"})


def sanitize_document(value: Any) -> Any:
    """Recursively remove internal metadata from a Foundry document."""

    if isinstance(value, dict):
        return {
            key: sanitize_document(item)
            for key, item in value.items()
            if key not in BLOCKED_DOCUMENT_KEYS
        }
    if isinstance(value, list):
        return [sanitize_document(item) for item in value]
    return value


class RelayClient:
    """Asynchronous client used to call the Foundry relay."""

    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = str(settings.foundry_relay_url).rstrip("/")
        self._api_key = settings.foundry_relay_api_key.get_secret_value()
        self._timeout = settings.foundry_relay_timeout_seconds
        self._transport = transport

    async def _get_json(
        self,
        path: str,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Perform an authenticated GET and return its decoded JSON body."""

        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.get(path, params=params)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise RelayError(
                "The Foundry relay did not respond before the timeout."
            ) from error
        except httpx.HTTPStatusError as error:
            raise RelayError(
                f"The Foundry relay returned HTTP {error.response.status_code}."
            ) from error
        except httpx.RequestError as error:
            raise RelayError("The Foundry relay could not be reached.") from error

        try:
            return response.json()
        except ValueError as error:
            raise RelayError("The Foundry relay returned invalid JSON.") from error

    async def _post_json(
        self,
        path: str,
        body: dict[str, Any],
        params: dict[str, str] | None = None,
    ) -> Any:
        """Perform an authenticated JSON POST and return its decoded body."""

        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(path, params=params, json=body)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise RelayError(
                "The Foundry relay did not respond before the timeout."
            ) from error
        except httpx.HTTPStatusError as error:
            raise RelayError(
                f"The Foundry relay returned HTTP {error.response.status_code}."
            ) from error
        except httpx.RequestError as error:
            raise RelayError("The Foundry relay could not be reached.") from error

        try:
            return response.json()
        except ValueError as error:
            raise RelayError("The Foundry relay returned invalid JSON.") from error

    async def _put_json(
        self,
        path: str,
        body: dict[str, Any],
        params: dict[str, str] | None = None,
    ) -> Any:
        """Perform an authenticated PUT and return its decoded JSON body."""
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.put(path, params=params, json=body)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise RelayError(
                "The Foundry relay did not respond before the timeout."
            ) from error
        except httpx.HTTPStatusError as error:
            raise RelayError(
                f"The Foundry relay returned HTTP {error.response.status_code}."
            ) from error
        except httpx.RequestError as error:
            raise RelayError("The Foundry relay could not be reached.") from error
        try:
            return response.json()
        except ValueError as error:
            raise RelayError("The Foundry relay returned invalid JSON.") from error

    async def _delete_json(
        self,
        path: str,
        params: dict[str, str],
    ) -> Any:
        """Perform an authenticated DELETE and return its decoded JSON body."""

        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers={"x-api-key": self._api_key},
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.delete(path, params=params)
                response.raise_for_status()
        except httpx.TimeoutException as error:
            raise RelayError(
                "The Foundry relay did not respond before the timeout."
            ) from error
        except httpx.HTTPStatusError as error:
            raise RelayError(
                f"The Foundry relay returned HTTP {error.response.status_code}."
            ) from error
        except httpx.RequestError as error:
            raise RelayError("The Foundry relay could not be reached.") from error
        try:
            return response.json()
        except ValueError as error:
            raise RelayError("The Foundry relay returned invalid JSON.") from error

    async def list_connected_sessions(self) -> list[ConnectedSession]:
        """Return the Foundry browser sessions known to the relay."""

        payload = await self._get_json("/clients")

        try:
            parsed = ClientsResponse.model_validate(payload)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected clients response."
            ) from error

        return parsed.clients

    async def get_world_info(self, client_id: str | None = None) -> WorldInfo:
        """Return safe world metadata for one connected Foundry client."""

        params = {"clientId": client_id} if client_id is not None else None
        payload = await self._get_json("/world-info", params=params)

        try:
            parsed = WorldInfoResponse.model_validate(payload)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected world-info response."
            ) from error

        return parsed.data

    async def search_entities(
        self,
        query: str | None = None,
        document_type: DocumentType | None = None,
        subtype: str | None = None,
        exclude_compendiums: bool = False,
        limit: int = 25,
        client_id: str | None = None,
    ) -> list[SearchResult]:
        """Search Foundry documents and return minimal identifying fields."""

        if not 1 <= limit <= 100:
            raise ValueError("Search limit must be between 1 and 100.")

        clean_query = query.strip() if query is not None else None
        if clean_query == "":
            clean_query = None
        if clean_query is not None and len(clean_query) > 200:
            raise ValueError("Search query must be 200 characters or fewer.")

        clean_subtype = subtype.strip() if subtype is not None else None
        if clean_subtype == "":
            clean_subtype = None
        if clean_subtype is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]+", clean_subtype
        ):
            raise ValueError(
                "Subtype may contain only letters, numbers, underscores, and hyphens."
            )

        filter_parts: list[str] = []
        if document_type is not None:
            filter_parts.append(f"documentType:{document_type.value}")
        if clean_subtype is not None:
            filter_parts.append(f"subType:{clean_subtype}")

        params = {
            "excludeCompendiums": str(exclude_compendiums).lower(),
            "limit": str(limit),
            "minified": "true",
        }
        if clean_query is not None:
            params["query"] = clean_query
        if filter_parts:
            params["filter"] = ",".join(filter_parts)
        if client_id is not None:
            params["clientId"] = client_id

        payload = await self._get_json("/search", params=params)

        try:
            parsed = SearchResponse.model_validate(payload)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected search response."
            ) from error

        return parsed.results

    async def get_entity(
        self,
        uuid: str,
        client_id: str | None = None,
    ) -> EntityResult:
        """Retrieve one Foundry document by UUID and filter internal metadata."""

        clean_uuid = uuid.strip()
        if len(clean_uuid) > 500 or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)+",
            clean_uuid,
        ):
            raise ValueError("A valid Foundry document UUID is required.")

        params = {"uuid": clean_uuid}
        if client_id is not None:
            params["clientId"] = client_id

        payload = await self._get_json("/get", params=params)

        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry entity response exceeded 1 MiB.")

        sanitized_payload = sanitize_document(payload)

        try:
            parsed = EntityResponse.model_validate(sanitized_payload)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected entity response."
            ) from error

        document_type = parsed.uuid.split(".", maxsplit=1)[0]
        return EntityResult(
            uuid=parsed.uuid,
            document_type=document_type,
            data=parsed.data,
        )

    async def list_world_folders(
        self,
        document_types: list[FolderDocumentType] | None = None,
        recursive_depth: int = 5,
        client_id: str | None = None,
    ) -> list[WorldFolder]:
        """List selected world folders without compendium contents."""

        if not 1 <= recursive_depth <= 5:
            raise ValueError("Recursive depth must be between 1 and 5.")
        selected_types = document_types or [
            FolderDocumentType.ACTOR,
            FolderDocumentType.ITEM,
        ]
        if not selected_types:
            raise ValueError("At least one folder document type is required.")

        params = {
            "includeEntityData": "false",
            "recursive": "true",
            "recursiveDepth": str(recursive_depth),
            "types": ",".join(document_type.value for document_type in selected_types),
        }
        if client_id is not None:
            params["clientId"] = client_id

        payload = await self._get_json("/structure", params=params)
        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry structure response exceeded 1 MiB.")
        if not isinstance(payload, dict) or payload.get("type") != "structure-result":
            raise RelayError(
                "The Foundry relay returned an unexpected structure response."
            )

        data = payload.get("data")
        raw_folders = data.get("folders") if isinstance(data, dict) else None
        if not isinstance(raw_folders, dict):
            raise RelayError(
                "The Foundry relay returned an unexpected structure response."
            )

        folders: list[WorldFolder] = []

        def collect(
            folder_map: dict[str, Any],
            parent_folder: str | None = None,
        ) -> None:
            for name, raw_folder in folder_map.items():
                if not isinstance(raw_folder, dict):
                    raise RelayError(
                        "The Foundry relay returned an unexpected folder entry."
                    )
                normalized = {
                    **raw_folder,
                    "name": name,
                    "parentFolder": raw_folder.get("parentFolder", parent_folder),
                }
                try:
                    folder = WorldFolder.model_validate(normalized)
                except (ValueError, TypeError) as error:
                    raise RelayError(
                        "The Foundry relay returned an unexpected folder entry."
                    ) from error
                if folder.document_type in selected_types:
                    folders.append(folder)
                children = raw_folder.get("folders")
                if isinstance(children, dict):
                    collect(children, folder.id)
                # Installed module 3.2.3 nests named children directly in the
                # parent object, rather than beneath a "folders" wrapper.
                direct_children = {
                    child_name: child
                    for child_name, child in raw_folder.items()
                    if isinstance(child, dict)
                    and child.get("uuid", "").startswith("Folder.")
                    and "id" in child
                    and "type" in child
                }
                collect(direct_children, folder.id)

        collect(raw_folders)
        return sorted(folders, key=lambda folder: folder.name.casefold())

    async def create_npc(
        self,
        npc: CreateNpcInput,
        client_id: str | None = None,
    ) -> NpcCreationResult:
        """Create one validated D&D 5e NPC Actor through the relay."""

        existing_actors = await self.search_entities(
            query=npc.name,
            document_type=DocumentType.ACTOR,
            subtype="npc",
            exclude_compendiums=True,
            limit=100,
            client_id=client_id,
        )
        exact_match = next(
            (
                actor
                for actor in existing_actors
                if actor.name.casefold() == npc.name.casefold()
            ),
            None,
        )
        if exact_match is not None:
            return NpcCreationResult(
                created=False,
                uuid=exact_match.uuid,
                id=exact_match.id,
                name=exact_match.name,
                type="npc",
                reason="exact_name_match",
            )

        params = {"clientId": client_id} if client_id is not None else None
        payload = await self._post_json(
            "/create",
            body={"entityType": "Actor", "data": build_npc_actor_data(npc)},
            params=params,
        )

        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry create response exceeded 1 MiB.")

        try:
            parsed = CreateEntityResponse.model_validate(payload)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected create response."
            ) from error

        entity_type = getattr(parsed.entity, "type", None)
        if parsed.type != "create-result" or not parsed.uuid.startswith("Actor."):
            raise RelayError("The Foundry relay returned an invalid created Actor.")
        if entity_type != "npc":
            raise RelayError("The Foundry relay did not create an NPC Actor.")

        return NpcCreationResult(
            created=True,
            uuid=parsed.uuid,
            id=parsed.entity.id,
            name=parsed.entity.name,
            type=entity_type,
            reason="created",
        )

    async def find_exact_world_npc(
        self,
        name: str,
        client_id: str | None = None,
    ) -> SearchResult | None:
        """Find one exact case-insensitive world NPC without compendiums."""
        matches = await self.search_entities(
            query=name,
            document_type=DocumentType.ACTOR,
            subtype="npc",
            exclude_compendiums=True,
            limit=100,
            client_id=client_id,
        )
        return next(
            (match for match in matches if match.name.casefold() == name.casefold()),
            None,
        )

    async def ensure_actor_folder(
        self,
        folder_uuid: str,
        client_id: str | None = None,
    ) -> None:
        """Require an exact Actor world folder before a complete write."""
        folders = await self.list_world_folders(
            document_types=[FolderDocumentType.ACTOR],
            client_id=client_id,
        )
        if not any(folder.uuid == folder_uuid for folder in folders):
            raise ValueError("The requested Actor folder does not exist in this world.")

    async def create_actor_source(
        self,
        data: dict[str, Any],
        client_id: str | None = None,
    ) -> EntityResult:
        """Create one already-validated complete Actor source."""
        params = {"clientId": client_id} if client_id is not None else None
        payload = await self._post_json(
            "/create",
            body={"entityType": "Actor", "data": data, "keepId": False},
            params=params,
        )
        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry create response exceeded 1 MiB.")
        sanitized = sanitize_document(payload)
        try:
            parsed = CreateEntityResponse.model_validate(sanitized)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected create response."
            ) from error
        if parsed.type != "create-result" or not parsed.uuid.startswith("Actor."):
            raise RelayError("The Foundry relay returned an invalid created Actor.")
        if getattr(parsed.entity, "type", None) != "npc":
            raise RelayError("The Foundry relay did not create an NPC Actor.")
        return EntityResult(
            uuid=parsed.uuid,
            document_type="Actor",
            data=parsed.entity,
        )

    async def create_scene_source(
        self,
        data: dict[str, Any],
        client_id: str,
    ) -> EntityResult:
        """Create one already-validated Scene while forcing generated IDs."""

        payload = await self._post_json(
            "/create",
            body={"entityType": "Scene", "data": data, "keepId": False},
            params={"clientId": client_id},
        )
        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry create response exceeded 1 MiB.")
        sanitized = sanitize_document(payload)
        try:
            parsed = CreateEntityResponse.model_validate(sanitized)
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected create response."
            ) from error
        if parsed.type != "create-result" or not parsed.uuid.startswith("Scene."):
            raise RelayError("The Foundry relay returned an invalid created Scene.")
        return EntityResult(
            uuid=parsed.uuid,
            document_type="Scene",
            data=parsed.entity,
        )

    async def update_scene_source(
        self,
        scene_uuid: str,
        data: dict[str, Any],
        client_id: str,
    ) -> None:
        """Send one modeled patch to one exact world Scene."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        payload = await self._put_json(
            "/update",
            body={"data": data},
            params={"uuid": scene_uuid, "clientId": client_id},
        )
        if not isinstance(payload, dict) or payload.get("type") != "update-result":
            raise RelayError(
                "Scene update outcome uncertain; read the Scene before retrying."
            )

    async def activate_scene(self, scene_uuid: str, client_id: str) -> None:
        """Activate one exact world Scene through the dedicated relay route."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        scene_id = scene_uuid.removeprefix("Scene.")
        payload = await self._post_json(
            "/switch-scene",
            body={"sceneId": scene_id},
            params={"sceneId": scene_id, "clientId": client_id},
        )
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise RelayError(
                "Scene activation outcome uncertain; inspect before retrying."
            )

    async def delete_scene(self, scene_uuid: str, client_id: str) -> None:
        """Delete one exact world Scene through the dedicated relay route."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        payload = await self._delete_json(
            "/scene",
            params={
                "sceneId": scene_uuid.removeprefix("Scene."),
                "clientId": client_id,
            },
        )
        if not isinstance(payload, dict) or payload.get("success") is not True:
            raise RelayError(
                "Scene deletion outcome uncertain; inspect before retrying."
            )

    async def get_canvas_documents(
        self,
        scene_uuid: str,
        document_type: CanvasDocumentType,
        client_id: str,
        document_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read one bounded Scene-owned document collection."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        params = {
            "sceneId": scene_uuid.removeprefix("Scene."),
            "clientId": client_id,
        }
        if document_id is not None:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", document_id):
                raise ValueError("A valid canvas document ID is required.")
            params["documentId"] = document_id
        payload = await self._get_json(f"/canvas/{document_type.value}", params=params)
        return self._parse_canvas_documents(payload, document_type, scene_uuid)

    async def create_canvas_document(
        self,
        scene_uuid: str,
        document_type: CanvasDocumentType,
        data: dict[str, Any],
        client_id: str,
    ) -> list[dict[str, Any]]:
        """Create one Scene-owned document with a Foundry-generated ID."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        cleaned = sanitize_document(data)
        cleaned.pop("_id", None)
        cleaned.pop("id", None)
        payload = await self._post_json(
            f"/canvas/{document_type.value}",
            body={"data": cleaned},
            params={
                "sceneId": scene_uuid.removeprefix("Scene."),
                "clientId": client_id,
            },
        )
        return self._parse_canvas_documents(payload, document_type, scene_uuid)

    async def update_canvas_document(
        self,
        scene_uuid: str,
        document_type: CanvasDocumentType,
        document_id: str,
        data: dict[str, Any],
        client_id: str,
    ) -> list[dict[str, Any]]:
        """Update one exact Scene-owned document."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", document_id):
            raise ValueError("A valid canvas document ID is required.")
        cleaned = sanitize_document(data)
        cleaned.pop("_id", None)
        cleaned.pop("id", None)
        payload = await self._put_json(
            f"/canvas/{document_type.value}",
            body={"documentId": document_id, "data": cleaned},
            params={
                "sceneId": scene_uuid.removeprefix("Scene."),
                "documentId": document_id,
                "clientId": client_id,
            },
        )
        return self._parse_canvas_documents(payload, document_type, scene_uuid)

    async def delete_canvas_document(
        self,
        scene_uuid: str,
        document_type: CanvasDocumentType,
        document_id: str,
        client_id: str,
    ) -> None:
        """Delete one exact Scene-owned document."""

        if not re.fullmatch(r"Scene\.[A-Za-z0-9_-]+", scene_uuid):
            raise ValueError("A valid Scene UUID is required.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", document_id):
            raise ValueError("A valid canvas document ID is required.")
        payload = await self._delete_json(
            f"/canvas/{document_type.value}",
            params={
                "sceneId": scene_uuid.removeprefix("Scene."),
                "documentId": document_id,
                "clientId": client_id,
            },
        )
        try:
            parsed = CanvasDeletionResponse.model_validate(sanitize_document(payload))
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected canvas deletion response."
            ) from error
        if (
            parsed.type != "delete-canvas-document-result"
            or parsed.scene_id != scene_uuid.removeprefix("Scene.")
            or parsed.document_type != document_type.value
            or not parsed.success
        ):
            raise RelayError(
                "The Foundry relay returned an uncertain canvas deletion result."
            )

    @staticmethod
    def _parse_canvas_documents(
        payload: Any, document_type: CanvasDocumentType, scene_uuid: str
    ) -> list[dict[str, Any]]:
        if len(json.dumps(payload).encode("utf-8")) > 1_048_576:
            raise RelayError("The Foundry canvas response exceeded 1 MiB.")
        try:
            parsed = CanvasDocumentsResponse.model_validate(sanitize_document(payload))
        except (ValueError, TypeError) as error:
            raise RelayError(
                "The Foundry relay returned an unexpected canvas response."
            ) from error
        if (
            parsed.scene_id != scene_uuid.removeprefix("Scene.")
            or parsed.document_type != document_type.value
            or parsed.type
            not in {
                "get-canvas-documents-result",
                "create-canvas-document-result",
                "update-canvas-document-result",
            }
        ):
            raise RelayError(
                "The Foundry relay returned the wrong canvas document type."
            )
        if any(not isinstance(item.get("_id"), str) for item in parsed.data):
            raise RelayError(
                "The Foundry relay returned a canvas document without an ID."
            )
        return parsed.data

    async def update_item_container(
        self,
        item_uuid: str,
        container_id: str,
        client_id: str | None = None,
    ) -> None:
        """Move one exact embedded Item into one sibling container ID."""
        if not re.fullmatch(r"Actor\.[A-Za-z0-9_-]+\.Item\.[A-Za-z0-9_-]+", item_uuid):
            raise ValueError("A valid embedded Item UUID is required.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", container_id):
            raise ValueError("A valid container Item ID is required.")
        params = {"uuid": item_uuid}
        if client_id is not None:
            params["clientId"] = client_id
        payload = await self._put_json(
            "/update",
            body={"data": {"system.container": container_id}},
            params=params,
        )
        if not isinstance(payload, dict) or payload.get("type") != "update-result":
            raise RelayError(
                "The Foundry relay returned an unexpected update response."
            )

    async def update_actor_folder(
        self,
        actor_uuid: str,
        folder_id: str,
        client_id: str | None = None,
    ) -> None:
        """Place one exact Actor into one already-validated world folder."""
        if not re.fullmatch(r"Actor\.[A-Za-z0-9_-]+", actor_uuid):
            raise ValueError("A valid Actor UUID is required.")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
            raise ValueError("A valid Actor folder ID is required.")
        params = {"uuid": actor_uuid}
        if client_id is not None:
            params["clientId"] = client_id
        payload = await self._put_json(
            "/update",
            body={"data": {"folder": folder_id}},
            params=params,
        )
        if not isinstance(payload, dict) or payload.get("type") != "update-result":
            raise RelayError(
                "The Foundry relay returned an unexpected update response."
            )

    async def update_actor_artwork(
        self,
        request: "ArtworkRequest",
        client_id: str,
        preserve_texture: str | None = None,
    ) -> None:
        """Send only a validated portrait/prototype patch to one world Actor."""
        changes = request.changes()
        if preserve_texture is not None and "img" in changes:
            changes.setdefault("prototypeToken", {}).setdefault(
                "texture", {}
            ).setdefault("src", preserve_texture)
        payload = await self._put_json(
            "/update",
            body={"data": changes},
            params={"uuid": request.actor_uuid, "clientId": client_id},
        )
        if not isinstance(payload, dict) or payload.get("type") != "update-result":
            raise RelayError(
                "Artwork update outcome uncertain; read the Actor before retrying."
            )
