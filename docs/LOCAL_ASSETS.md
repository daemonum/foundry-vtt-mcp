# Local Foundry asset operations

This replaces the hosted-storage backend and upload macro. The MCP and Foundry
mount the same `nas.example.com:/export/assets` export:

- MCP: `/assets`, with `FOUNDRY_LOCAL_ASSET_MOUNT=/assets`.
- Foundry: `/data/Data/assets`, served as `assets/...`.

Neither Foundry's storage volume nor NAS credentials are exposed to the MCP.
NFS mount traffic comes from Kubernetes nodes and requires appropriate NAS
export permissions. The pod's network policy does not govern mounted-file I/O.
Run MCP as UID 10001 with supplemental group 100. New files use mode 0664 and
new directories 02775 so Foundry's group 100 can manage them too. Existing NAS
permissions must allow those identities; code never changes existing ownership.

## Asset layout

The export root is the campaign asset root. `FOUNDRY_ASSET_CATEGORY_ROOT` is empty.

```text
assets/
├── maps/
├── scenes/
├── handouts/
├── players/
├── npcs/
├── monsters/
├── items/
├── tiles/
└── audio/
```

`scenes` contains theater-of-the-mind artwork in scene-specific folders,
for example `assets/scenes/landing_page/welcome_screen.png`.

Every asset is stored beneath exactly one category and one named subject folder:
`assets/<category>/<name>/<file>`. Players, NPCs and monsters each have one
subfolder per character, such as
`assets/npcs/example_npc/portrait.webp` and
`assets/npcs/example_npc/token.webp`. The NPC artwork fast path uses its
requested character folder under `npcs` and assigns these two standard filenames. Existing image references must use export-relative Foundry paths.

Item artwork uses one folder per item, such as
`assets/items/example_item/item.webp`. If the asset category is not known,
the caller must ask the user instead of guessing or uploading.

The join page uses `handouts/logo.png`, `handouts/login_art.jpeg` and
`handouts/background.jpeg`. Previous logos are `logo_old.png` and `logo_old_2.png`;
the previous panel image is `login_art_old.png`.

## Configuration and targeting

`FOUNDRY_LOCAL_ASSET_WORLD_ID` is required. Every storage operation first reads
world metadata through the authenticated relay and rejects another world.
The logged-in browser requirement therefore still applies. The filesystem
root must be an actual mount; missing mounts fail closed. Callers cannot
choose an absolute path or storage source. Do not mount other filesystems
inside this export or let untrusted administrators replace its directories.

Upload/folder creation require `FOUNDRY_ASSET_UPLOAD_ENABLED=true`.
Deletion requires `FOUNDRY_ASSET_DELETE_ENABLED=true`. Both default to false.
Each write still requires an explicit user request; image upload additionally
requires viewing the exact image. Checksums identify bytes, not consent.

## Tools

- `list_foundry_assets`: immediate entries only, maximum 2000. Omit category
  for the root, or use maps/scenes/players/npcs/monsters/handouts/audio/tiles as shortcuts. Folder is relative to that
  selected location. Hidden entries, symlinks and special files are omitted.
- `preview_foundry_asset_image`: no writes; decodes PNG/JPEG/WebP and converts
  to lossless WebP, retaining existing size/dimension/metadata checks.
- `create_foundry_asset_folder`: explicit parent creation under assets/.
- `upload_foundry_asset`: revalidates image/checksum, opens exclusively without
  overwriting, writes/fsyncs, and verifies stored SHA-256. Parent folders must
  already exist. Uploads require both an explicit category and one named subject
  folder; uncategorized or deeper ad-hoc destinations are rejected. A failed write
  may leave a partial file: inspect before any retry.
- `inspect_foundry_asset`: size and SHA-256 for one regular file, up to 100 MiB.
- `retrieve_foundry_asset`: exact base64 bytes, size and SHA-256, up to 10 MiB.
- `replace_foundry_asset`: a reviewed image replaces one existing WebP path after
  checking both old and new checksums. Requires both write gates. Stages, fsyncs,
  verifies and renames complete bytes, then verifies the destination.
- `delete_foundry_asset`: permanent single-file deletion with the inspected
  checksum. It does not search or repair world references. No implicit cleanup.
- `delete_foundry_asset_folder`: empty directories only; root deletion and
  recursive deletion are not supported.

Inspection/deletion paths omit `assets/`, e.g. `npcs/goblin/token.webp`. Results
include the Foundry prefix, e.g. `assets/npcs/goblin/token.webp`.
Paths reject traversal, hidden components, URLs, encoding, backslashes, and
control characters. Directory-relative OS calls with O_NOFOLLOW reject symlink
traversal. Hardlinked files cannot be inspected/deleted. Retrieval is confined to this export; no arbitrary host file download, generic rename, implicit overwrite or database access is exposed.

NFS does not offer an atomic compare-checksum-and-unlink operation. The tool
checks checksum and stat identity immediately before unlink, but a concurrent
NAS writer could still replace/edit that filename in the remaining interval.
Replacement has the same final-check race before rename. Stop concurrent edits
to the selected path before deletion or replacement. This is not a
transactional multi-writer deletion protocol. Keep independent backups.
