# Windows desktop build — 0.1.1

Built on **8 November 2026** from the current working tree, including all existing
uncommitted Bin, copy, clipboard, restore, replacement, startup and missing-content
changes. Git HEAD alone does not identify this build.

## Install and test

1. Close the old Clout application and any earlier backend error dialog.
2. Run `dist-desktop/0.1.1/nsis/Unlim Clout_0.1.1_x64-setup.exe`.
3. Complete setup, open Clout and perform the installed-desktop checks in
   `PENDING_VERIFICATION_CHECKLIST.md`, starting with START-10.

The MSI alternative is `dist-desktop/0.1.1/msi/Unlim Clout_0.1.1_x64_en-US.msi`.
Use one installer. Building did not install either package or change the registered
installation, which was still **0.1.0**, with its EXE dated 4 October 2026.
Old project installers dated 21 September remain in the original output folders;
use the **0.1.1** subfolder for the new build.

The desktop's normal data directory is `%APPDATA%\UnlimClout`. The browser
acceptance catalog under `build/verification/2026-10-24/catalog` is separate and
is not automatically copied into an installed app. Use the existing backup
workflow if you intentionally transfer a catalog; importing replaces the current
catalog. Keep backups private because they may include credentials.

The portable EXE is also in `dist-desktop/0.1.1`; keep its adjacent `backend.exe`
with it. `backend.exe` is an internal service, not the file to launch manually.

## Build command

```powershell
rtk npm run build:desktop
```

The script uses `backend/.venv` when available, builds the frontend and Tauri
shell, checks native command failures, and collects version-matching artifacts
under `dist-desktop/<version>`. Building does not install into AppData, stop
unrelated applications, or update the installed copy. Existing npm dependencies
are used; `npm ci` is used when frontend dependencies are absent.

PyInstaller excludes local `.env` credentials. The frozen launcher no longer
copies bundled/adjacent `.env` files into the data directory; existing user
configuration is still read normally. The windowless backend keeps file logging
instead of Uvicorn's console logging, fixing the `NoneType.isatty` startup crash.

## Verification recorded for 0.1.1

- Full backend suite before the windowless logging fix: **143 passed**.
- All **6 runtime tests**, including a new no-console startup regression: passed
  after that fix. All **42 frontend tests** and production frontend builds passed.
- Real frozen EXE: authenticated startup/health, clean unconfigured first launch,
  folder creation, Move to Bin, restore and shutdown passed in a disposable catalog.
- PyInstaller entrypoint and 10 key backend modules were compared to current
  source bytecode. Archive contains no local `.env`, database, Telegram session
  or `settings.json`. Both EXE/MSI payloads were extracted without installation;
  their backend SHA-256 matches the tested backend.
- `dist-desktop/0.1.1/BUILD_INFO.json` records source and artifact hashes.
  `SHA256SUMS.txt` records deliverable checksums. Evidence/logs are under `build/`.
- Installer execution, installed desktop UI, upgrade behavior and real account
  acceptance remain user checks. No installer was run and no catalog was migrated.

The installer is ready for local testing; wider release gates in the checklist
remain open, including Drive worker provisioning and other recorded security,
data-safety and recovery work.
