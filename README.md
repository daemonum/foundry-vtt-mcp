# Foundry MCP

A Python MCP server for safely interacting with Foundry VTT through a private
ThreeHats Foundry REST API relay.

## Capabilities

Version 1.0.4 provides 66 MCP tools for Actor, Item and Effect authoring,
assets, Scenes and canvas documents, campaign content, chat and encounters,
compendiums, permissions and durable workflows. Tools expose typed request
schemas through MCP discovery. Writes use validated previews, exact identities
and read-back verification. PostgreSQL checkpoints support bounded workflow
replay and recovery.

Native class, species and background copies retain system data; character
advancement dialogs are not automated. Archive is an MCP marker. Uncertain
writes require inspection before retrying.

See [local asset operations](docs/LOCAL_ASSETS.md).

## Architecture

```text
Codex Desktop
      |
      | Private HTTPS, bearer-authenticated MCP Streamable HTTP
      v
Python MCP server in Kubernetes
      |
      | HTTPS with a scoped API key
      v
Private relay in Kubernetes
      |
      | Private WebSocket connection
      v
ThreeHats module in the open Foundry browser tab
      |
      v
Self-hosted Foundry world
```

The Foundry browser must be open, logged in, and paired with the relay when
world operations are performed. The MCP and relay remain private. Foundry itself has a public player gateway.

## Requirements

- Python 3.12 through 3.14
- uv
- Access to the private relay hostname
- A scoped relay API key
- A paired Foundry browser session

## Install

```bash
uv sync
```

## Configuration

Copy the example environment file:

```bash
cp .env.example .env
```

Edit `.env` and set the real API key:

```dotenv
FOUNDRY_RELAY_URL=https://foundry-relay.example.com
FOUNDRY_RELAY_API_KEY=replace-with-the-real-key
FOUNDRY_RELAY_TIMEOUT_SECONDS=10
FOUNDRY_LOCAL_ASSET_MOUNT=/assets
FOUNDRY_ASSET_CATEGORY_ROOT=
FOUNDRY_LOCAL_ASSET_WORLD_ID=your-world-id
```

Never commit `.env`.

The current read/write capability requires these relay scopes:

```text
clients:read
world:info
search
entity:read
entity:write
structure:read
```

Assets are a separate branch of the architecture: the MCP mounts only the
asset NFS export, not Foundry's game-data volume. See
[local asset operations and deployment](docs/LOCAL_ASSETS.md).

## Preview asset images without uploading

`preview_foundry_asset_image` accepts a `request` containing `content_base64`,
`declared_mime_type` (`image/png`, `image/jpeg`, or `image/webp`), and an optional
`filename` (at most 255 characters). Supply image bytes encoded as strict base64,
not a local path, URL, or data URI. Pillow fully decodes one still PNG, JPEG, or
WebP, checks the actual format against the MIME type, applies EXIF orientation,
and converts the pixels in memory to lossless WebP. Transparency is preserved;
source EXIF, ICC, and XMP metadata are not copied. ICC color management is not
performed, so color-profile-dependent appearance is not guaranteed.

Limits are 10 MiB for both source and converted bytes, 8192 pixels per side,
33,554,432 total pixels, and 13,981,016 base64 characters. Animated images, SVG,
unknown formats, corrupt pixel data, and filenames containing paths are rejected.
Names are normalized to a bounded ASCII stem with a derived `.webp` extension;
omitted or unusable stems get a name based on the converted checksum.

The result contains the source format/MIME/byte count, normalized filename,
output format/MIME/dimensions/byte count, and SHA-256 of the **converted WebP
bytes**. Repeated conversion is tested for identical bytes in the installed
encoder environment; identical output across Pillow/libwebp upgrades is not
promised. A future upload must compare its prepared bytes with the approved
checksum before storing them.

Despite its name, this tool previews metadata, not a rendered image. It performs
no relay or HTTP request, writes no file, and discards the converted bytes after
returning metadata. It does not generate artwork, record approval, upload an
image, or assign Actor/prototype-token artwork. `upload_foundry_asset` is a
separate tool disabled by default. `preview_foundry_actor_artwork` and `update_foundry_actor_artwork` separately
configure existing portraits and prototype tokens, with read-back verification.

Generate and display artwork outside Foundry storage first. The user must
review the rendered image and explicitly request that exact image be uploaded
before a later upload operation. Generation, Actor creation, and validation
never imply upload approval. Rejected images never enter asset storage.

## Fast NPC authoring

`get_foundry_npc_fast_path_catalog` returns the built-in item icon paths and
common 2024 spell UUIDs already proven by live NPC creation. A complete NPC item
can use an `icon` key from that catalog. The icon is written with the embedded
Item during the original Actor creation, removing the later per-Item search and
update cycle. Multiple copied spells are fetched concurrently before the single
Actor write.

After the portrait and token have both been rendered and reviewed,
`preview_foundry_npc_artwork_fast_path` validates both exact images together. It
requires a square token with real transparent pixels; an opaque checkerboard is
rejected. For generators that cannot produce reliable alpha, callers may label a
token `solid-green`. The server removes only green pixels connected to the image
edges, preserves enclosed artwork, and rejects cleanup that reaches the center or
removes most of the token. Its checksum binds both normalized WebP files, their
destinations, and the Actor's current artwork state.

Only after explicit approval of those two exact images,
`finalize_foundry_npc_artwork_fast_path` creates the portrait/token folders,
uploads both files, assigns both Actor paths, and verifies the Actor read-back.
It never replaces an existing file. An explicitly requested retry may reuse an
existing file only when its SHA-256 is identical. Actor creation and image
generation remain separate from upload approval.

## Start the MCP server

The default development mode uses MCP over standard input/output:

```bash
uv run foundry-mcp
```

For the Kubernetes deployment, set:

```dotenv
FOUNDRY_MCP_TRANSPORT=streamable-http
FOUNDRY_MCP_HOST=0.0.0.0
FOUNDRY_MCP_PORT=8000
FOUNDRY_MCP_BEARER_TOKEN=replace-with-at-least-32-random-characters
FOUNDRY_MCP_ALLOWED_HOSTS=["foundry-mcp.example.com"]
```

The deployed server exposes:

- `/mcp`: MCP Streamable HTTP; requires `Authorization: Bearer ...`.
- `/healthz`: unauthenticated process-health response for Kubernetes probes.

The bearer token and relay API key must come from Kubernetes Secrets rather than
the image or Git repository.

Codex Desktop can register the private server in its shared `config.toml`:

```toml
[mcp_servers.foundry-vtt]
url = "https://foundry-mcp.example.com/mcp"
bearer_token_env_var = "FOUNDRY_MCP_TOKEN"
default_tools_approval_mode = "writes"
```

`FOUNDRY_MCP_TOKEN` exists on the machine running Codex and contains the same secret
that the Kubernetes MCP service validates. Keep the existing stdio registration
until this remote configuration has passed the read-only verification.

## Container image

Build the production image from the repository root:

```bash
docker build --tag foundry-mcp:1.0.4 .
```

The container installs only production dependencies and runs as the unprivileged
user and group `10001`.

## GitHub Actions and image publishing

`.github/workflows/ci.yml` runs on pull requests, pushes to `main` and
manual `workflow_dispatch` runs (the **Run workflow** button). It checks
formatting, lint, types, lockfile consistency and package-version consistency,
then builds or publishes both container images:

- Pull requests (and any push to a non-`main` branch) only build both images
  and never push.
- Pushes to `main` and manual `workflow_dispatch` runs from any branch publish
  both images tagged with the short commit (`sha-<short>`) and the branch name
  (`main` for a push to `main`).

The images are:

```text
ghcr.io/daemonum/foundry-vtt-mcp
ghcr.io/daemonum/foundry-vtt-mcp/gameplay-bridge
```

Forks publish to `ghcr.io/OWNER/REPO` automatically.

Logging in to GHCR runs only when the images will be pushed. New GHCR packages
start private and must be set public once in the package settings after the
first publish.

To release:

1. Bump `version` in `pyproject.toml` (the runtime version comes from package
   metadata, so no `__init__` edit is needed).
2. Run `uv lock`.
3. Update `CHANGELOG.md`.
4. Tag `vX.Y.Z` and push the tag.

`.github/workflows/release.yml` verifies the tag matches `pyproject.toml`, reruns
the quality checks, builds the wheel and sdist, and extracts non-empty CHANGELOG
release notes before publishing both images to GHCR tagged with the version and
`latest`. It then creates the GitHub Release with the wheel, sdist and release
notes (or, on a re-run when the release already exists, uploads the artifacts
with `--clobber` and refreshes the release notes):

```text
ghcr.io/daemonum/foundry-vtt-mcp:<version>
ghcr.io/daemonum/foundry-vtt-mcp/gameplay-bridge:<version>
ghcr.io/daemonum/foundry-vtt-mcp:latest
ghcr.io/daemonum/foundry-vtt-mcp/gameplay-bridge:latest
```

## Security rules

- Never store real credentials in source-controlled files.
- Grant only the scopes required by implemented tools.
- Do not expose relay response fields unless an MCP tool needs them.
- Treat write operations as separate, intentionally designed tools.
- Do not add `macro:execute`, `macro:write`, or `execute-js` by default.
