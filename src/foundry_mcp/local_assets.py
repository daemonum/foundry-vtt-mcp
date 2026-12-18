"""Filesystem operations confined to the separately mounted Foundry assets export.

Directory descriptors and O_NOFOLLOW prevent symlink traversal. No database,
configuration or module volume is mounted here. Callers provide relative paths.
"""

import base64
import hashlib
import os
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from pydantic import BaseModel

from foundry_mcp.assets import (
    MAX_IMAGE_BYTES,
    AssetCategory,
    AssetEntry,
    AssetFolderResult,
    AssetListing,
    AssetUploadResult,
    PrepareAssetUploadInput,
    _safe_relative_path,
    prepare_asset_image,
)

MAX_INSPECT_BYTES = 100 * 1024 * 1024


class LocalAssetInfo(BaseModel):
    path: str
    size_bytes: int
    sha256: str


class LocalAssetContent(LocalAssetInfo):
    content_base64: str


class LocalAssetDeletion(BaseModel):
    path: str
    deleted: bool = True
    type: str


def parts(path: str) -> list[str]:
    if len(path) > 512 or not _safe_relative_path(path):
        raise ValueError("Use a safe relative asset path, without traversal or URLs.")
    result = path.split("/")
    if any(p.startswith(".") or len(p.encode()) > 255 for p in result):
        raise ValueError("Hidden names and oversized path components are not allowed.")
    return result


class LocalAssets:
    def __init__(
        self, root: str, *, require_mount: bool = True, category_root: str = ""
    ):
        if not os.path.isabs(root) or root == "/":
            raise ValueError("Local assets require an absolute, dedicated mount.")
        if require_mount:
            os.stat(root)  # Preserve NFS errors instead of ismount masking them.
        if require_mount and not os.path.ismount(root):
            raise ValueError("The dedicated asset filesystem is not mounted.")
        self.root = root
        self.category_root = "/".join(parts(category_root)) if category_root else ""

    @contextmanager
    def directory(
        self, components: list[str], *, create: bool = False
    ) -> Iterator[int]:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for name in components:
                created = False
                if create:
                    try:
                        os.mkdir(name, mode=0o2775, dir_fd=fd)
                        created = True
                    except FileExistsError:
                        pass
                child = os.open(
                    name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                os.close(fd)
                fd = child
                if created:
                    os.fchmod(fd, 0o2775)
            yield fd
        finally:
            os.close(fd)

    def category_path(self, category: AssetCategory | None) -> str | None:
        if category is None:
            return None
        return "/".join(p for p in [self.category_root, category.value] if p)

    def listing(
        self, category: AssetCategory | None, folder: str | None
    ) -> AssetListing:
        path = "/".join(p for p in [self.category_path(category), folder] if p)
        components = parts(path) if path else []
        directory = "/".join(["assets", *components])
        entries = []
        with self.directory(components) as fd:
            names = os.listdir(fd)
            if len(names) > 2000:
                raise ValueError("Folder exceeds the 2000-entry listing limit.")
            for name in sorted(names):
                try:
                    parts(name)
                except ValueError:
                    continue
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
                    entries.append(
                        AssetEntry(
                            name=name,
                            path=f"{directory}/{name}",
                            type="directory" if stat.S_ISDIR(info.st_mode) else "file",
                        )
                    )
        return AssetListing(
            category=category, source="data", path=directory, entries=entries
        )

    def create_folder(self, folder: str) -> AssetFolderResult:
        components = parts(folder)
        if len(components) != 2 or components[0] not in AssetCategory:
            raise ValueError("Asset folders require assets/<category>/<name>")
        with self.directory(components, create=True):
            pass
        return AssetFolderResult(source="data", path="assets/" + folder)

    def upload(self, request: PrepareAssetUploadInput) -> AssetUploadResult:
        image = prepare_asset_image(request.image)
        if image.validation.sha256 != request.expected_sha256:
            raise ValueError("Image checksum differs from the reviewed preview.")
        path = "/".join(
            p
            for p in [
                self.category_path(request.category),
                request.folder,
            ]
            if p
        )
        components = parts(path) if path else []
        name = image.validation.filename
        with self.directory(components) as fd:
            # O_EXCL prevents overwriting even when another client creates it.
            out = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o664,
                dir_fd=fd,
            )
            with os.fdopen(out, "wb") as stream:
                os.fchmod(stream.fileno(), 0o664)
                stream.write(image.content)
                stream.flush()
                os.fsync(stream.fileno())
            info = self._inspect(fd, name, "/".join([*components, name]))
            if info.sha256 != image.validation.sha256:
                raise ValueError(
                    "Upload outcome uncertain: stored checksum differs; inspect before retrying."
                )
        return AssetUploadResult(
            category=request.category,
            source="data",
            path=info.path,
            image=image.validation,
            stored_bytes_verified=True,
        )

    def _read(
        self, parent: int, name: str, path: str, limit: int
    ) -> tuple[LocalAssetInfo, bytes]:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError(
                    "Only ordinary, singly linked asset files are supported."
                )
            if before.st_size > limit:
                raise ValueError("File exceeds the operation size limit.")
            content = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
            if len(content) > limit or (
                before.st_size,
                before.st_mtime_ns,
            ) != (after.st_size, after.st_mtime_ns):
                raise ValueError("File changed during inspection; retry inspection.")
        return LocalAssetInfo(
            path="assets/" + path,
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        ), content

    def _inspect(self, parent: int, name: str, path: str) -> LocalAssetInfo:
        return self._read(parent, name, path, MAX_INSPECT_BYTES)[0]

    def retrieve(self, path: str) -> LocalAssetContent:
        """Return exact stored bytes, bounded to 10 MiB, through remote MCP."""
        components = parts(path)
        with self.directory(components[:-1]) as fd:
            info, content = self._read(fd, components[-1], path, MAX_IMAGE_BYTES)
        return LocalAssetContent(
            **info.model_dump(), content_base64=base64.b64encode(content).decode()
        )

    def replace(
        self, path: str, expected_current_sha256: str, request: PrepareAssetUploadInput
    ) -> AssetUploadResult:
        """Replace a reviewed WebP with staged bytes after checking its old checksum.

        Rename publishes complete bytes. The final check and rename are not an
        atomic compare-and-swap; concurrent external writers must be stopped.
        """
        components = parts(path)
        if not path.lower().endswith(".webp"):
            raise ValueError(
                "Replacement preserves a WebP path; upload a new file for other formats"
            )
        if request.category is not None or request.folder is not None:
            raise ValueError(
                "Replacement uses the exact path, not a category or folder"
            )
        image = prepare_asset_image(request.image)
        if image.validation.sha256 != request.expected_sha256:
            raise ValueError("Image checksum differs from the reviewed preview")
        with self.directory(components[:-1]) as fd:
            name = components[-1]
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            original = self._inspect(fd, name, path)
            if original.sha256 != expected_current_sha256:
                raise ValueError("File no longer matches the inspected checksum")
            temporary = ".mcp-replace-" + uuid.uuid4().hex
            out = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o664,
                dir_fd=fd,
            )
            try:
                with os.fdopen(out, "wb") as stream:
                    os.fchmod(stream.fileno(), 0o664)
                    stream.write(image.content)
                    stream.flush()
                    os.fsync(stream.fileno())
                staged = self._inspect(fd, temporary, path)
                if staged.sha256 != image.validation.sha256:
                    raise ValueError("Staged replacement checksum differs")
                after = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (
                    before.st_dev,
                    before.st_ino,
                    before.st_size,
                    before.st_mtime_ns,
                ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
                    raise ValueError("File changed before replacement; inspect again")
                os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
            info = self._inspect(fd, name, path)
            if info.sha256 != image.validation.sha256:
                raise ValueError(
                    "Replacement outcome uncertain; inspect before retrying"
                )
        return AssetUploadResult(
            path=info.path,
            image=image.validation.model_copy(update={"filename": name}),
            stored_bytes_verified=True,
        )

    def inspect(self, path: str) -> LocalAssetInfo:
        components = parts(path)
        with self.directory(components[:-1]) as fd:
            return self._inspect(fd, components[-1], path)

    def delete(self, path: str, expected_sha256: str) -> LocalAssetDeletion:
        components = parts(path)
        with self.directory(components[:-1]) as fd:
            before = os.stat(components[-1], dir_fd=fd, follow_symlinks=False)
            info = self._inspect(fd, components[-1], path)
            if info.sha256 != expected_sha256:
                raise ValueError("File no longer matches the inspected checksum.")
            after = os.stat(components[-1], dir_fd=fd, follow_symlinks=False)
            if (before.st_ino, before.st_dev, before.st_mtime_ns, before.st_size) != (
                after.st_ino,
                after.st_dev,
                after.st_mtime_ns,
                after.st_size,
            ):
                raise ValueError("File changed before deletion; inspect again.")
            os.unlink(components[-1], dir_fd=fd)
        return LocalAssetDeletion(path=info.path, type="file")

    def delete_folder(self, folder: str) -> LocalAssetDeletion:
        components = parts(folder)
        if len(components) != 2 or components[0] not in AssetCategory:
            raise ValueError("Asset folders require assets/<category>/<name>")
        with self.directory(components[:-1]) as fd:
            os.rmdir(components[-1], dir_fd=fd)
        return LocalAssetDeletion(path="assets/" + folder, type="directory")
