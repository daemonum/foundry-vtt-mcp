# Changelog

All notable changes to this project are documented in this file.

## [1.0.4] - 2026-10-20

- Create standalone world Items in an exact Item folder through the typed,
  checksum-bound lifecycle workflow.

## [1.0.3] - 2026-10-20

- Support Foundry 14.368 with the D&D 5e 6.0.0 compatibility gates.

## [1.0.2] - 2026-09-15

- Require every uploaded asset to use `assets/<category>/<name>/`, add the
  `items` category and custom embedded-Item artwork, and reject unknown
  categories instead of guessing.

## [1.0.1] - 2026-09-12

- Read the service version from installed package metadata so MCP initialization
  and service health cannot retain an obsolete development version.
- Add a release/runtime version consistency check.

## [1.0.0] - 2026-09-12

- Complete typed Actor, Item and Effect lifecycle operations and character
  authoring; verify native D&D 6 defaults, ammunition, resources and activities.
- Pass integrated live acceptance and exact approved cleanup with 66 tools.

- Verify workflow ownership flags using the internal readback, rather than the
  public Actor response that intentionally removes those flags.
- Extend the guarded folder workflow to Actor, Item and Scene folders, including
  type-preserving updates and empty-only, non-recursive deletion.
- Start v1.0 integrated acceptance: verify all translated Actor fields on final
  readback, use persisted D&D 6 movement/bonus fields, preserve source and token
  display inputs, and refuse unsupported derived NPC XP overrides.
- Preserve workflow prototype overrides during Actor verification and accept
  portrait-only or prototype-only workflows without sending forbidden null patches.

## [0.9.0] - 2026-09-11

- Add durable bounded NPC workflows with Scene placements, exact
  artwork references, PostgreSQL checkpoints, guarded rollback, service status and rate limits.
- Reuse existing PostgreSQL storage with a restricted TLS login; verify restart,
  backup/restore, credential rotation, dependency recovery and safe replay.
- Match D&D 6 Armor Class storage and accept unspecified Item-image defaults.
- Complete approved cleanup of 41 disposable identities and final 64-tool smoke.

## [0.8.0] - 2026-09-11

- Add native compendium import/export, MCP-owned packs, exact user
  ownership updates and bounded field patches with preview/readback.
- Verify native stored source data without calculated-value substitutions.
- Pass 478 Python tests, 16 native tests, static checks and module build; complete
  54 disposable live steps and exact approved cleanup of 58 identities.

## [0.7.0] - 2026-09-11

- Add with bounded chat and encounter discovery, exact world/version
  checks, typed response projection and private validation errors.
- Add checksum-bound gameplay previews and apply operations for explicit public
  chat/whispers, exact message deletion, native formula/Actor/activity rolls and
  encounter lifecycle management.
- Add a narrow version-bound native module/relay bridge without arbitrary code
  execution or method selection. Native side effects are described in previews.
- Pass 454 Python tests, static checks and native bridge/relay checks. Verify
  disposable gameplay and all 22 approved cleanup identities.
- Deploy both immutable v0.7.0 images; verify all 54 tools, connected world and
  approved cleanup absence. Apply the explicitly approved charter update.

## [0.6.0] - 2026-09-11

- Add typed campaign-content preview/apply/read operations for Journals, pages,
  Roll Tables, results, Playlists, tracks and campaign folders.
- Add checksum-reviewed PCM WAV upload and exact Scene playlist association.
- Validate installed schemas, links, assets, ownership, ordering, archive markers
  and playback; guard writes with state checksums and verify read-back.
- Pass 384 tests and static checks; verify deployed authoring and playback proofs.
- Complete explicitly approved cleanup of 17 disposable document UUIDs and one
  silent WAV, with fresh previews and read-back verification.
- Record installed-schema coverage and release evidence in
  `docs/V0_6_RELEASE_COVERAGE.md`.

## [0.5.0] - 2026-09-10

### Added

- Typed Foundry 14 Scene summaries, Scene-folder discovery, configuration
  previews, and checksum-bound create/update operations with read-back checks.
- Explicit Scene activation/deactivation and exact inactive-Scene deletion with
  checksum-bound previews and post-operation verification.
- Checksum-bound cloning of one exact Scene to a unique inactive Scene, with
  optional canvas inclusion, folder targeting, a new Scene ID, and read-back
  verification of Foundry's Scene-scoped embedded documents.
- Exact Actor-backed token placement using the Actor's current prototype token,
  Scene-bound coordinate checks, duplicate detection, generated IDs, and
  exact-token read-back verification.
- Checksum-bound updates for an exact placed token's position, size, elevation,
  rotation, visibility, lock, and linked state, plus separately previewed exact
  token deletion with post-operation verification.
- Typed, checksum-bound creation of one Wall/door, AmbientLight, or AmbientSound
  on an exact Scene, with bounds and level checks, exact duplicate prevention,
  Foundry-generated IDs, and nested requested-field read-back verification.
- Exact-ID, checksum-bound updates and guarded deletion for Walls/doors,
  AmbientLights, and AmbientSounds, with typed partial patches and post-operation
  verification.
- Typed creation of bounded Tiles, rectangle/ellipse/polygon/text Drawings, and
  Journal-linked map Notes using the installed Foundry 14.367 schemas. Visual
  assets must exist on the approved NFS export before creation.
- Typed, checksum-bound updates and exact-ID deletion for Tiles, Drawings, and
  Journal-linked map Notes, including bounds, NFS dependency, linked-Journal,
  unchanged-retry, and post-operation read-back checks.
- Typed bounded Region creation, update, retry, and exact deletion for circle,
  cone, rectangle, polygon, and measured-ray geometry, plus exact existing-level
  name, elevation, and artwork updates.

### Verified

- Candidate `44370c60` created one disposable Scene; corrected candidate
  `9454dcc8` updated it through the deployed MCP. Foundry-generated level IDs,
  a null initial-level selection, navigation, dimensions, and configuration
  read back successfully.
- Candidate `da1d00b8` activated and deactivated an exact disposable Scene,
  prepared its guarded deletion, then deleted it with no exact UUID remaining.
  The connected world reported Foundry 14.367 and D&D5e 6.0.0.
- Candidate `97bf3dea` placed and read back one linked Actor token with all
  modeled fields verified. Repeating the same request returned the existing
  token unchanged, leaving exactly one token and preserving the active Scene.
- Candidate `60209f78` moved, rotated, hid, and locked that exact token with no
  read-back mismatches. Repeating the update returned unchanged; its guarded
  deletion then verified zero tokens remaining while preserving the active Scene.
- Candidate `f5ef1553` created and exactly read back one closed door Wall and one
  animated AmbientLight on the disposable Scene. Identical retries returned the
  same UUIDs unchanged and left exactly one Wall and one light. No approved audio
  asset existed on the NFS export, so AmbientSound remains schema-tested only.
- Candidate `a8bd7823` exactly updated those retained Wall and AmbientLight
  documents, returned unchanged for identical retries, then deleted only their
  checksum-bound UUIDs after approval. Final Scene readback reported zero Walls
  and zero lights while preserving the Scene.
- Candidate `7aa42fbd` created and read back one NFS-backed Tile, one
  Journal-linked map Note, and rectangle Drawings on the disposable Scene. Its
  identical Drawing retry exposed that Foundry adds nested shape defaults during
  storage. Corrected candidate `a2a5035f` matched only requested nested fields;
  the same request returned the existing Drawing unchanged and preserved both
  pre-existing Drawing IDs with no third copy.
- Candidate `f57437a9` updated and exactly read back that Tile, primary Drawing,
  and Note in 0.69 seconds; identical retries returned unchanged. After explicit
  approval, it deleted the Tile, both Drawings, and Note by exact UUID in 0.64
  seconds. Final Scene readback reported zero Tiles, Drawings, and Notes.
- Candidate `f57437a9` updated the retained Tile, primary Drawing, and linked
  Note with exact requested-field readback. Identical retries returned unchanged
  while preserving the same one Tile, two Drawings, and one Note. Read-only
  checksum-bound deletion previews selected all four exact disposable UUIDs.
- Candidate `8c4bd1f0` cloned the exact disposable Scene through the deployed MCP
  to `Scene.qSKWmn0yqKFkSdwo`; the clone was inactive, absent from navigation,
  and verified with no mismatches while preserving the source.
- The Region/level candidate created and updated
  `Scene.qSKWmn0yqKFkSdwo.Region.hGrif4BNpxCFk3tR`, returned unchanged for an
  identical retry, updated exact level `Gpj7UkygBdUsSAE5`, and returned unchanged
  for its level retry. The combined proof completed in 0.93 seconds.
- Deployed candidate `d88d1dc8` discovered all 45 MCP tools, created and updated
  measured-ray Region `Scene.qSKWmn0yqKFkSdwo.Region.zY6mK6JS1bewSqlL`, returned
  unchanged for identical Region and exact-level retries, and prepared its exact
  deletion checksum. The acceptance run completed in 0.74 seconds.
- After explicit approval, fresh checksum-bound previews deleted the three
  disposable Regions and both inactive clone Scenes in 1.08 seconds. Every
  deletion verified, and source Scene `Scene.Bmgu01DpGhEBhYxZ` remained with its
  disposable Region absent.
- Release tag `v0.5.0` points to merge commit `4f9389e`. Its pipeline published
  image `0.5.0` at digest
  `sha256:ba47eaedbec1ac35688519350ffa4bd172aa30eedefda41cae9c45513cf50773`.
  GitOps commit `4cf3715` deployed that exact image 1/1 ready. A final read-only
  smoke test discovered all 45 tools, confirmed every required v0.5 operation,
  read Foundry 14.367/D&D5e 6.0.0, and retained the source disposable Scene.

## [0.4.0] - 2026-09-10

### Added

- Constrained shared-NFS asset listing, folder creation, image upload, exact byte
  retrieval, checksum-guarded WebP replacement, single-file deletion and empty
  folder deletion. Stored bytes are verified. Uploads never overwrite implicitly.
- Portrait and prototype-token preview/update tools with world targeting,
  before-state checksums and read-back verification of authored and untouched
  artwork fields. Token models follow installed Foundry 14.367 schemas.
- Portrait and handout category shortcuts alongside maps and tokens.
- Full-size image requests through the authenticated remote MCP transport.
- A complete-NPC fast path with a live-proven icon/spell catalog, embedded Item
  icons in the original Actor write, concurrent copied-spell reads, and one
  reviewed portrait/token upload-and-assignment bundle.
- Real transparency metadata and rejection of opaque checkerboard token images
  in the NPC artwork fast path.
- Deterministic edge-connected green-screen cleanup for generators that cannot
  emit reliable alpha, with subject-preservation guards before upload.

### Changed

- Replaced the hosted-storage backend and macro with the dedicated self-hosted
  asset export. No Sqyre runtime code or arbitrary macro execution remains.
- Live NFS upload, HTTPS byte verification and guarded test cleanup passed on
  build `04fcdbf9`. Candidate tools passed live relay/NFS verification,
  including every authored token field and cleanup. The official `0.4.0` image
  is deployed by immutable digest and exposes all 22 expected MCP tools.

## [0.3.0] - 2026-09-08

### Added

- Typed complete-NPC authoring requests for D&D5e Actor data.
- Preview and create tools for complete NPCs.
- Embedded weapons, equipment, consumables, containers, feats, and spells.
- Typed activities, skills, Active Effects, and copied-spell support.
- Actor-folder validation and post-create folder assignment.
- Generated-ID container linking and read-back verification.
- Exact case-insensitive world-Actor duplicate prevention.

### Changed

- Duplicate results now distinguish successful write prevention from content
  comparison.
- D&D5e activity translation uses the system's ID-keyed storage shape.
- Standard skills include their governing abilities during translation.
- Actor AC validation rejects additive AC effects with flat AC mode.

### Verified

- The immutable `f1374f18` image was deployed to Kubernetes and passed live
  authoring and duplicate-prevention checks against Foundry VTT 14.367 with
  D&D5e 5.3.3 using the 2024 rules.

## [0.2.0] - 2026-09-08

### Added

- Read-only connected-session, world-information, search, entity, and folder
  tools.
- Controlled basic NPC creation with exact-name duplicate prevention.
- Private Streamable HTTP transport with bearer authentication.
- Container build, reusable GitLab CI delivery, and Kubernetes deployment.
