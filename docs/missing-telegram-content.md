# Missing Telegram content

Implemented 25 October 2026 for local Clout downloads and file availability checks.

When someone removes a stored Telegram message outside Clout, Clout keeps the
catalog entry, location and part references. Discovery happens on download or
**Check again**, rather than automatically scanning the channel. Deleted or
otherwise unavailable document messages produce **Missing from Telegram** in
list/grid views and Bin. All catalog copies referencing an observed missing
message share the warning, including copies created afterward. A binned folder
warns when it contains affected descendants; restore it to check individual files.

The warning offers **Check again**. A successful check clears the observation for
the verified message IDs across all copies. Downloading again also rechecks and
clears recovered content. To replace missing content, use the existing upload
and replacement flow with your original local file. Bin restore and catalog
backups do not recreate missing Telegram bytes.

## Detection and download safety

- Check channel access and fetch all expected message IDs in batches of up to
  200. Each lookup has a 15-second deadline. Missing placeholders or messages
  without their document are unavailable content, not proof of permanent deletion.
- Network/VPN failure, channel/authentication errors, rate limiting, malformed
  lookup results and connection changes leave availability observations unchanged.
  Errors distinguish unavailable Telegram, denied channel access, missing content
  and an incomplete download.
- Require ordered, contiguous catalog parts and unique Telegram message IDs.
  Validate document sizes against the catalog before downloading, require every
  downloaded part to exist with the expected size, and merge in catalog order.
  Validate the final byte count before marking ready. Missing/truncated parts
  fail without serving a partial file; temporary output is removed.
- Availability observations live in the additive `missing_remote_parts` table,
  keyed by a hash of bot ID and configured channel plus the message ID. Tokens
  are not stored there. Token rotation for the same bot retains observations;
  switching bot/channel does not apply another destination's observations.
- The observation table is local diagnostic state, outside the backup format.
  Catalog records are never automatically deleted or moved because content is
  missing. No deletion notifications, full-catalog scan or automatic repair was
  added. Drive/Colab export has a separate worker path and is outside this change.
- Size validation does not detect arbitrary same-size corruption. Stored hashes
  and full integrity verification remain the separate A07 backlog work.

## Verification

16 new developer regressions in `backend/tests/content_cases.py` run with the
existing disposable SQLite/HTTP fixture. All **143 backend tests passed** on
25 October 2026, including single/multipart missing content, shared/new/binned
copies, nested Bin folder warnings, reconnection checks, scopes, persistence,
permission/rate-limit/timeout cases, invalid part order, truncation/failed merge,
valid byte-for-byte output and a 1,001-part manifest-order check using tiny parts.
The last test exposed the old filename-sorting limitation and now uses explicit
manifest order; it is not a full-size upload test.

All **42 frontend tests** and the frontend production build passed. Targeted
lint exited successfully with existing warnings. An isolated browser preview
using fake Telegram verified list/grid/Bin warnings, offline retries preserving
warnings, missing-content guidance and successful rechecks clearing shared
warnings. The retry message remains visible until a successful recheck.

The updated normal acceptance app at `http://127.0.0.1:65340/` also checked and
downloaded retained A02 fixture file 2 from real Telegram: 115 bytes, SHA-256
`8ea92f578ce50d553b9b20881fcefdf09d32438763806802771e4a4197539fa9`.
Existing catalog/settings/staging/history row hashes matched across startup.
No real Telegram file was uploaded or deleted for this feature check.

Evidence is ignored under `build/verification/2026-10-25/`:
`missing-content-backend.log`, `live-content-download-report.json` and the
credential-free startup hash snapshot. Screenshot: `telegram-missing-content.png`
in this chat's visualization folder. Manual deletion in a real disposable
Telegram channel and installed-desktop testing remain pending.
