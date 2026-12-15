# File clipboard

- Select one or more files or folders, press Ctrl+C, open the destination, then press Ctrl+V. Mixed selections are supported.
- Copying to another folder keeps the filename when available. Copying into the same folder, or into a folder containing that name, generates `Copy of ...`, then `Copy (1) of ...`, etc. Existing files are never replaced.
- Copied items remain on the app clipboard for repeated pastes. They do not appear faded like cut items.
- Ctrl+X and Ctrl+V move selected files or folders. Successful moves leave the clipboard; failed moves remain available for retry. The result reports partial failures.
- The selection toolbar's **Move** button prepares selected files/folders for moving. Open the destination folder and click **Paste**, or press Ctrl+V. The app shows the next step after Move; it does not move anything until Paste.
- **Paste** appears in the toolbar whenever the app clipboard contains items, including after copying. It is disabled while its request is in progress. Successful cuts disappear from the clipboard; copied items and failed cuts remain available. The button uses the same operation as the keyboard shortcut.
- Folder copies include nested files and empty folders. Binned files and entire binned subtrees are excluded. Copying a folder into itself or a descendant is rejected. Folder name conflicts create a uniquely named copy instead of merging or overwriting.
- The Make a copy action supports individual files and folders in list/grid menus and the item context menu. It creates the copy alongside the original.
- Shortcuts are disabled in the Bin, while a dialog is open, and while typing in an input, select, textarea, or editable element. Command shortcuts are also recognized.
- Paste ignores held-key repeats and overlapping paste operations. A newer clipboard selection is retained if an earlier paste is still completing.
- This clipboard works within the running app. It does not import Windows Explorer files or persist after closing the app.

## API compatibility and data protection

`POST /api/files/{id}/copy` without a body retains the existing Make a copy behaviour. A JSON body of `{"new_folder_id": 123}` copies to that active folder; `{"new_folder_id": null}` copies to root. A missing or binned source/destination is rejected.

`POST /api/folders/{id}/copy` accepts the same optional body. Without a body, it creates a sibling copy. It snapshots the active hierarchy before inserting new records and walks iteratively, avoiding recursion-depth limits. Each folder copy is one transaction: a failure rolls back every new folder, file and part in that tree. In a multi-selection, each selected item is an independent operation; successful items remain copied if another selected item fails, and the UI reports partial failures. Only already-saved content is copied; files from unfinished uploads are not included.

The copied records and their shared Telegram references commit in one transaction. Copy creation shares the Bin operation lock to prevent permanent deletion from removing remote content while a copy is being created. The existing Bin reference checks continue to protect active and binned copies. No Telegram re-upload is needed.

## Validation

On 25 October 2026, A02-07 passed four deterministic copy/purge concurrency
regressions using real overlapping HTTP requests and disposable SQLite, with
Telegram deletion mocked. Copy-first cases verify Bin/purge wait until complete
file/folder references commit and no remote delete is requested. Purge-first
cases verify copy waits across the remote await, then returns clear 404 without
publishing partial records. Recursive nested/empty folders and multipart
references are covered. The scheduling wrapper delegates to the production
shared lock. All 127 backend tests passed, with zero failures/errors/skips.
See `backend/tests/copy_race_cases.py` and ignored
`build/verification/2026-10-25/a02-07/a02-07-report.json`. Live Telegram timing
races and multi-process behavior were not tested by these regressions.

Live A02-06 acceptance on 25 October 2026 passed recursive shared-reference
protection for a fresh tree with three file depths and an empty folder. Purging
the original preserved its sole active copy; purging the next counterpart
preserved the sole binned tree, which then restored. All three files downloaded
with matching SHA-256 hashes in both survivor states (six downloads through the
normal frontend download APIs and real Telegram). Catalog checks verified
hierarchy, retained parts, complete removal of purged trees and unchanged
pre-existing records. Browser checks covered recursive copy, Bin, purge, restore,
empty folder and nested navigation. Evidence:
`build/verification/2026-10-25/a02-06/live-a02-06-report.json`.

On 25 October 2026, live A02-01 verification created and renamed a copy, used
toolbar Move plus destination Paste, reloaded, and downloaded both the moved copy
and unchanged original through real Telegram. Both 115-byte saved files matched
the source SHA-256. Read-only SQLite checks confirmed separate active locations
and retained shared part references. All 42 frontend tests, frontend build and
whitespace checks passed; targeted lint exited successfully with existing
`App.jsx` warnings. Evidence is in ignored
`build/verification/2026-10-25/copy-safety/d8db3c53/live-a02-01-after-move-report.json`.
This validates the mouse workflow; physical shortcuts and wider folder/mixed
selection acceptance remain separate checks.

- Backend: `backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v` — 48 tests passed, including nested/empty folders, a 71-folder hierarchy, Bin exclusions, destination/root copying, naming conflicts, self/descendant rejection, corrupt-cycle rejection, concurrent copies, rollback on nested part-insert failure, legacy compatibility, and shared-content protection in either deletion order.
- Frontend: `npm test --prefix frontend` — 13 tests passed for shortcut dispatch, mixed file/folder copy routing, cut/move routing, repeated pastes, sequential completion, and partial/network failures.
- `npm run build --prefix frontend` passed. Lint completed with existing project warnings; the new utility and tests pass targeted lint.
- Disposable browser preview: folder Make a copy worked in list and grid views; the copied tree contained the nested file and empty folder, excluded the binned draft, and repeated copying generated a unique name. Storage refreshed and no browser warnings/errors were captured. The earlier file Make a copy UI check also passed.
- Live Ctrl+C/Ctrl+V/Ctrl+X verification was limited by the browser automation tool intercepting clipboard chords. Shortcut logic is covered by automated tests, but physical desktop keyboard verification remains outstanding. The installed desktop app was not rebuilt.
