# Safe replacement uploads

Implemented in source on 24 October 2026 (A04).

## Behavior

Replacing local files or a folder leaves the original active while new data
uploads. A replacement selection, including nonconflicting files selected in
the same batch, publishes as one unit. A folder switches only after every file
in the selected tree uploads and verifies. The destination is captured when the
selection is made; navigating elsewhere does not redirect later files.

After verification, one SQLite transaction moves the original items to Bin,
inserts every new folder/file/part, and records publication. Failure or cancellation
before commit preserves the originals. A successfully published replacement is
idempotent: retrying publication, or losing its HTTP response, does not publish a
second version. Cancelling after publication reports that publication already won.
If an outage prevents both publication-response reconciliation and cleanup checks,
the UI reports an unknown outcome and asks for reconnection/refresh instead of
claiming that rollback occurred.

Drive files and folders use the same publication transaction. The UI confirms
same-name folder replacements; this replaces the entire folder rather than
merging per-file updates. Completed worker output is not reported as a completed
catalog transfer until validation and publication finish.
Drive cancellation remains in a cancelling state until the worker result and
cleanup are known. A cancellation cannot relabel an already published job.

Original Telegram messages are retained with their Bin records. Restoring an
original later uses the existing Bin conflict rules: rename or move the new
active version before restoring to the same name.

## Validation and concurrency

The staging plan captures original IDs and metadata/parts, the original folder
subtree, and the destination ancestry. Publication starts a fresh SQLite write
transaction and rechecks them. An intervening replacement, rename, move, Bin
operation or changed subtree blocks publication instead of overwriting new work.
Originals with affected active transfers still use the Bin transfer guard.

Manifests reject duplicate paths, unsafe path components, file/folder path
collisions, unexpected files and incorrect sizes. Each uploaded file must have
the expected number of distinct Telegram message IDs, and each remote document
must exist with the expected part size. File parts cannot reuse existing saved
content during publication. Drive folder results must match the worker's source
file manifest and complete file/byte totals. Exit code zero alone is insufficient
evidence of a completed worker upload.

These are metadata/size checks, not content checksum verification. Content and
part hashes remain A07 work. Empty local folders cannot be enumerated through
the browser file input, and empty Drive folders remain unsupported (C10).

## Staging and recovery

`upload_stages` is an additive SQLite table, separate from the browsable catalog.
Local receipts are saved after each acknowledged part. Worker status preserves
acknowledged message IDs and the source manifest across progress/error updates;
backend polling persists observed worker receipts before verification.

Failed uploads clean up only staged remote messages. Cleanup excludes messages
referenced by any active or binned catalog file. A failed deletion retains the
receipts and displays an unfinished-upload reminder, with a retry-cleanup action,
after the active transfer ends and after a page reload. The record also retains
its upload reference for diagnostics. This supports discard/retry of cleanup;
it does not resume interrupted uploads.

Finish or discard unfinished stages before restoring a backup or changing
Telegram credentials. This prevents receipts from being interpreted against
another storage channel. Existing backup format 1.1 remains unchanged; staging
records are local recovery state and are not included in catalog exports.

SQLite and Telegram/Colab do not share a distributed transaction. A process or
network loss between Telegram acknowledging a part and a receipt reaching durable
storage can still leave an untracked remote chunk. Worker cancellation attempts
to collect the last remote status; if it cannot, the job reports uncertainty.
Broader orphan reconciliation and disconnected-worker recovery remain A06/C02/C04
work. Originals are not retired because a remote upload merely started or failed.

## Compatibility

Rebuild/restart the Drive worker with the updated `worker/transfer_engine.py`.
An older worker without the complete folder source manifest is rejected safely.
In-progress jobs created before this change lack an original-item snapshot and
must be restarted; they cannot automatically replace catalog entries.
The installed desktop application and installer have not been rebuilt.

## Verification

Recorded on 24 October 2026: all 108 backend tests and 23 frontend tests passed.
The frontend production build, targeted lint of replacement components/utilities,
and `git diff --check` passed. Repository-wide lint exits successfully with its
existing warnings. Python emitted deprecation warnings and a test-loop resource
warning; there were no failing assertions in the final run.

Browser verification against the disposable preview covered successful file and
whole-folder replacement, originals retained in Bin, a simulated upload failure
with the original still active, published folder contents/reload, and the
unfinished-upload reminder after reload. The expected synthetic 502 failure was
the only captured browser error. No real Telegram/Drive transfers, user-catalog
changes, live Docker worker tests, or installed desktop/installer rebuild occurred.

Use disposable catalogs and synthetic Telegram/Drive adapters:

```powershell
rtk proxy backend\.venv\Scripts\python.exe -u -m unittest discover -s backend/tests -v
rtk npm test --prefix frontend
rtk npm run build --prefix frontend
rtk npm run lint --prefix frontend
rtk git diff --check
```

Regression cases cover atomic file/folder publication, incomplete manifests,
upload failure/cancellation, cleanup failure and retry, shared-message protection,
concurrent replacements, changed destinations/subtrees, injected inserts/commits,
reader isolation, pre-commit process exit, remote part-size verification, and
worker result/receipt handling. Frontend tests cover captured plans, lost-response
reconciliation, rejected publication and cancellation/publication races.

`backend/tests/preview_replacement.py` provides a disposable browser preview.
It seeds `report.txt`, `fail.txt` and `Project`; remote operations are synthetic.
`fail.txt` deliberately fails. The fixture files are under
`backend/tests/fixtures/replacement/`. Start Vite separately with the printed
`ISOLATED_API` URL as `VITE_API_BASE`, without pointing at a real catalog.
