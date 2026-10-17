# Unlim Clout project audit and completion backlog

Reviewed: 17 October 2026. This is a code-based inventory for planning, not a claim that live Telegram, Google Drive, Colab, or installed desktop flows have passed end-to-end tests.

Implementation update: A01 is implemented in source with a Bin page, restore, explicit permanent deletion, bulk controls, existing-database migration, and backup compatibility. A02's shared-message deletion risk is also protected by the new purge path. See `docs/bin.md` for behavior and verification. Other items remain open unless separately recorded.

## Baseline

The repository already contains a React file manager, FastAPI/SQLite catalog, Pyrogram transfers, a Docker/Colab bridge, a Tauri desktop shell, and Windows release automation. Preserve this work and improve it incrementally.

Implemented paths include file/folder upload, large-file splitting and merging, individual downloads, folder navigation, rename, cut/paste moves, file copies, selection, sorting, progress/cancellation, Telegram setup, Drive imports, individual Drive exports, and catalog backup/restore. Presence of implementation does not mean each path is reliable.

Verification performed:

- Frontend production build: passed (`npm run build --prefix frontend`).
- Frontend lint: exited successfully but emitted warnings, including unused code, React refs/state patterns, and hook dependencies.
- Python AST syntax: passed for 12 backend/worker Python files using the existing backend environment (Python 3.14.7).
- No automated test suite found in the inspected source tree.
- No live account transfers, real catalog restore/delete operations, Docker build, Rust build, installer test, or browser interaction performed.
- No application implementation changed during this audit.

Status legend: **Fix** means existing implementation has a concrete defect or risky behavior; **Finish** means a partial or placeholder feature; **Add** means missing supporting functionality; **Optional** means a product decision, not a release requirement.

## A. Data safety and correctness — first

| ID | Status | Required work and evidence |
| --- | --- | --- |
| A01 | Fix | Implement a real Bin with restore and separate permanent deletion. UI says “Moved to bin,” but delete endpoints remove database records and attempt Telegram deletion immediately. `frontend/src/App.jsx:1511`, `backend/src/main.py:581`. |
| A02 | Fix | Make copies safe to delete independently. `copy_file` reuses Telegram message IDs, while delete removes those messages without checking other references. `backend/src/main.py:690` and `:582`. |
| A03 | Fix | Make restore atomic and validate the entire backup first. Current restore commits deletion, folders, files, and parts separately; a later failure cannot roll back earlier commits. Back up the current catalog before replacing it. `backend/src/drive_routes.py:467-548`. |
| A04 | Fix | Upload and verify replacements before retiring the original. Current replacement deletes existing files/folders before starting the new upload. `frontend/src/App.jsx:888`. |
| A05 | Fix | Commit file metadata and all part records together. Local upload and copy commit the file before its parts; Drive completion also uses multiple commits. Failed saves can leave incomplete catalog entries. `backend/src/main.py:333-353`, `:703-722`; Drive polling helpers. |
| A06 | Fix | Handle failed remote deletion and orphaned chunks. Delete currently removes local metadata even if Telegram deletion fails. Multipart upload cleans up cancellation, but generic failures can leave previously uploaded messages unrecorded. Drive replacement removes old catalog entries without removing their remote messages. |
| A07 | Add | Store content and part checksums; verify expected part count, size, and final content before declaring a download ready. Existing SHA-256 covers backup catalog JSON only. `backend/src/models.py`; `backend/src/telegram_utils.py:351`. |
| A08 | Fix | Capture the destination once for a multi-file upload. The upload loop reads the changing current-folder ref for each file, so navigating during a batch can redirect subsequent files. `frontend/src/App.jsx:1074-1090`. |
| A09 | Fix | Report partial batch failures accurately and offer retry for failed files. `failedUploads` is counted but completion follows any successful upload. `frontend/src/App.jsx:1065-1183`. |
| A10 | Add | Validate filenames, paths, upload/download identifiers, parent IDs, backup references, and folder cycles. Add database constraints and foreign-key enforcement. The current model/API accepts names and relationships with limited validation. |
| A11 | Add | Associate stored objects with their storage channel/profile. File parts contain message IDs but no channel identity; downloads use the current global channel. Prevent changing storage settings from silently reinterpreting an existing catalog. `backend/src/models.py`, `backend/src/telegram_utils.py`. |

## B. Existing interface features to finish

| ID | Status | Required work and evidence |
| --- | --- | --- |
| B01 | Finish | Global search across filenames/folders, with working search options. Header input is not connected to a query or filter. `frontend/src/components/Header.jsx:72`. |
| B02 | Finish | Type and Created filters. Buttons have no action handlers. `frontend/src/components/Toolbar.jsx:481`. |
| B03 | Finish | Persistent stars and a working Starred page. Stars only live in React state; sidebar button has no navigation handler. `frontend/src/App.jsx:1826`, `components/Sidebar.jsx`. |
| B04 | Finish | Recursive folder download, preserving structure or using a ZIP. Current handler says “coming soon.” `frontend/src/App.jsx:1816`. |
| B05 | Finish | Multi-selection/batch download. Context menu and toolbar contain “coming soon” messages. `components/ItemActionMenu.jsx:224`, `components/Toolbar.jsx:413`. |
| B06 | Finish | Actual file preview for supported images, text, PDF, and eventually media. “Preview / Open” currently invokes download. `components/ItemActionMenu.jsx:201`. |
| B07 | Finish | Define and implement sharing. Current Share copies the application page URL, not an item-specific usable link, and reports success even on clipboard failure. Public sharing requires a deliberate access/delivery design. `frontend/src/App.jsx:1805`. |
| B08 | Finish | A real details panel showing location, size, dates, part count, and transfer/integrity state. Current actions display short toasts. `components/ItemActionMenu.jsx:564`, `components/Toolbar.jsx:336`. |
| B09 | Finish | Persistent activity history. Current Activity action only displays a toast. `components/ItemActionMenu.jsx:575`. |
| B10 | Finish | Persistent folder colors. Choosing a color only shows a success toast. `components/ItemActionMenu.jsx:513`. |
| B11 | Finish | Real shortcuts, including missing-target behavior. Current Add shortcut only displays a toast. `components/ItemActionMenu.jsx:468`. |
| B12 | Finish | Help, troubleshooting, and About/version information. Header Help button has no handler. |
| B13 | Finish | Storage dashboard showing counts, sizes by type, largest items, bin usage, and local temporary space. Current Storage action only displays total bytes. |
| B14 | Add | Drag-and-drop file/folder upload. README advertises it, but no corresponding file-drop handlers were found in the frontend or desktop shell. Folder selection through the file input already exists. |
| B15 | Finish | Complete clipboard operations, recursive folder copy, and an explicit Move destination picker. Cut/paste moves and individual “Make a copy” exist; advertised Ctrl+C copy flow and folder copy are incomplete. |
| B16 | Finish | Either implement or remove Ask Gemini from release UI. Current menu action only displays a toast; AI integration is optional. |

## C. Transfers and recovery

| ID | Status | Required work and evidence |
| --- | --- | --- |
| C01 | Add | A durable transfer queue shared by local and Drive jobs, with bounded concurrency. Local upload batches are sequential and UI blocks concurrent Drive transfers. |
| C02 | Add | Pause/resume, restart recovery, retry/backoff, and network reconnect behavior. Local state and worker active jobs are in memory; persisted Drive job rows do not provide a full restart-resume path. |
| C03 | Add | A transfer center with per-file results, history, retry failed items, and clear cancellation/cleanup status. Existing widgets are a useful starting point. |
| C04 | Fix | Bound polling and handle disappeared jobs/offline backends. Drive pollers loop indefinitely on non-200 replies; async helpers also make blocking `requests` calls. `backend/src/drive_routes.py:838`. |
| C05 | Add | Disk-space checks, temporary-file quotas, startup cleanup, and cleanup of prepared downloads never collected. Large files are staged and split locally; there is no general lifecycle cleanup policy. |
| C06 | Fix | Protect transfers during close/reload and shut down gracefully. Frontend unload sends shutdown; backend uses `os._exit`; Tauri force-kills processes. `frontend/src/App.jsx:319`, `backend/src/main.py:74`, `src-tauri/src/main.rs`. |
| C07 | Add | Native download destination selection and reliable saved-file completion feedback. Current UI declares completion before the browser/native file delivery is confirmed. |
| C08 | Add | Folder/batch export from Telegram to Drive. Existing export endpoint handles a single file ID. |
| C09 | Fix | Standardize duplicate/conflict behavior for local and Drive transfers: skip, keep both, replace, merge folders. Drive completion currently replaces same-name metadata automatically. |
| C10 | Add | Preserve empty folders in local and Drive imports, with a folder manifest and tests. Current structure is largely reconstructed from uploaded file paths. |

## D. Security and backup protection

| ID | Status | Required work and evidence |
| --- | --- | --- |
| D01 | Add | Authenticate desktop-to-backend and backend-to-worker requests. Restrict allowed origins and host access. Current APIs lack an auth guard and both servers allow wildcard CORS. |
| D02 | Fix | Bind the published Docker worker port to loopback unless remote access is deliberately configured. Both Compose and automatic `docker run` publish `8001:8001`. |
| D03 | Add | Protect credentials with OS credential storage; redact secrets from logs/errors/API responses; offer encrypted backups and optional omission of credentials. Settings and exported backups currently contain plaintext bot credentials. |
| D04 | Fix | Prevent packaging local `.env` secrets. PyInstaller includes `backend/.env` when present, and the frozen launcher copies bundled environment data into AppData. `backend/unlim_clout_backend.spec`, `backend/run_server.py`. |
| D05 | Add | A restrictive desktop content security policy and validated external URLs. Current Tauri CSP is null; opener accepts a string without a scheme allowlist. |
| D06 | Optional | Client-side file encryption with a key recovery design, encrypted metadata policy, and migration support. This is already on the README roadmap but absent from current transfer paths. |
| D07 | Add | Scheduled/versioned catalog backups and a catalog recovery design independent of a single local database. Existing backup is a catalog plus credentials, not a second copy of file content. |

## E. Setup, desktop lifecycle, and releases

| ID | Status | Required work and evidence |
| --- | --- | --- |
| E01 | Fix | Make fresh backend installs consistent. Project metadata requires Python >=3.14 while Docker/release setup targets 3.12; runtime imports `requests` but project dependencies omit it. Build requirements and project requirements diverge. |
| E02 | Fix | Repair Python package metadata and executable entrypoint. `unlim-clout = unlim_clout:main` targets a package absent from the source tree; backend code is under `src`. |
| E03 | Fix | Fix frozen startup when `UNLIM_CLOUT_DATA_DIR` is already set: `clout_dir` is assigned only in the branch where it is unset but used afterward. `backend/run_server.py:8-19`. |
| E04 | Fix | Provide a fresh-install Drive worker provisioning path. Startup expects a named worker image; release workflow builds a differently tagged image without publishing it, and installer config does not bundle worker sources. Standardize image/version, volume names, pull/build instructions, and readiness checks. |
| E05 | Add | Backend health handshake, visible startup failure, restart controls, configurable/free port handling, and single-instance ownership. API URL is hardcoded; Tauri currently kills processes by generic backend executable names. |
| E06 | Fix | Make developer startup reproducible from a clean checkout. Document Python environment, backend launch/sidecar build, root dependencies, frontend, Docker setup, and safe example configuration. Backend README is empty; frontend README is template text. |
| E07 | Fix | Separate CI validation, artifact builds, and public release publishing. Current workflow sets `is_release=true` even for ordinary branch pushes and the described artifact-only manual run. Docker validation is not a dependency of the desktop job. |
| E08 | Add | Installer upgrade/uninstall/portable-mode validation, signing strategy, release checksums, changelog, and optional signed updater. Current builds target Windows and versions differ across components. |
| E09 | Fix | Correct documentation claims against verified behavior, especially drag/drop, safe restore, privacy boundaries with Colab, and unmeasured performance figures. Add supported/unfinished feature status. |
| E10 | Add | Honest connection diagnostics: distinguish configured, authenticated, channel-accessible, and ready. Telegram settings may report connected after network validation fails; channel selection should be explicit when multiple chats are discovered. |

## F. Engineering and usability work

| ID | Status | Required work and evidence |
| --- | --- | --- |
| F01 | Add | Automated regression coverage for deletion/copies, failed replacement/restore, folder moves, chunk boundaries, interrupted transfers, and installer startup. Use fake Telegram/Drive adapters and disposable databases first. |
| F02 | Add | Pull-request CI checks for frontend lint/build/tests and backend checks/tests, separate from publishing releases. |
| F03 | Add | Versioned database migrations and a stable versioned backup schema. `create_all` alone cannot migrate existing installations as fields/features are added. |
| F04 | Fix | Break the large App component and backend route modules into focused state, API, transfer, catalog, and presentation modules; address lint findings. |
| F05 | Add | Pagination/server-side query support and virtualized lists for large catalogs. Directory endpoints currently return all matching records. |
| F06 | Add | Consistent errors, bounded retries, log rotation/redaction, and user-exportable diagnostics. A backend log already exists, but there is no complete support/diagnostics workflow. |
| F07 | Add | Keyboard/focus and screen-reader review, modal focus handling, smaller-window layouts, persisted view/sort preferences, and optional light/system theme. Existing dark styling and some shortcuts already work in code. |

## G. Optional expansion ideas — decide later

These are potential additions, not defects or required commitments:

- G01: Video/audio streaming with seeking and an appropriate chunk/range design.
- G02: File versions and restore previous version.
- G03: Multiple Telegram channels/storage profiles with explicit per-object ownership.
- G04: Folder synchronization and scheduled local backups with conflict rules.
- G05: Tags, notes, recent files, and saved searches.
- G06: Duplicate detection based on verified content hashes.
- G07: Tray/background mode, notifications, bandwidth controls, scheduled transfers.
- G08: macOS/Linux builds, then a separate mobile companion scope.
- G09: Additional storage providers through a provider interface.
- G10: AI-assisted search/organization only after privacy, provider, and cost choices.

## Proposed implementation order

1. Establish regression fixtures and fix A01-A06: Bin, independent copies, atomic restore and replacement, transaction integrity, and orphan handling.
2. Harden channel ownership, input validation, credentials/API boundaries, and startup/setup (remaining A, D01-D05, key E fixes).
3. Finish everyday file management: search, filters, persistent stars, details, folder/batch download, clipboard and drag/drop.
4. Build durable transfer/recovery behavior and complete the Drive bridge.
5. Complete tests, migrations, accessibility, performance, documentation, and release checks for a stable Windows version.
6. Choose optional expansion features individually. Public sharing, encryption, sync, and mobile each require a separate design decision.

For each selected item: define acceptance criteria, implement the smallest complete change, run focused tests, verify the user-facing flow, then mark it complete before taking the next item.
