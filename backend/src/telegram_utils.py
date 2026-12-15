import os
import asyncio
import hashlib
from typing import Any

try:
    asyncio.get_running_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

import shutil
import pyrogram
from pyrogram import Client
from dotenv import load_dotenv
import logging

def reload_credentials():
    global API_ID, API_HASH, BOT_TOKEN, TARGET_CHAT_ID
    from .settings_manager import load_settings
    settings = load_settings()

    load_dotenv(override=True)
    data_dir_env = os.environ.get("UNLIM_CLOUT_DATA_DIR")
    if data_dir_env and os.path.exists(os.path.join(data_dir_env, ".env")):
        load_dotenv(os.path.join(data_dir_env, ".env"), override=True)

    # Explicitly saved/restored credentials belong to the current catalog.
    # Do not let an older .env silently switch it back to another channel.
    if settings.get("telegram_credentials_saved"):
        set_telegram_credentials(
            settings.get("bot_token", ""), settings.get("target_chat_id"),
            settings.get("api_id", 6), settings.get("api_hash", "eb06d4abfb49dc3eeb1aeb98ae0f581e")
        )
        return

    # 1. API_ID & API_HASH default to official Telegram Android client credentials
    raw_api_id = os.getenv("API_ID") or settings.get("api_id") or 6
    try:
        API_ID = int(raw_api_id)
    except (ValueError, TypeError):
        API_ID = 6

    API_HASH = os.getenv("API_HASH") or settings.get("api_hash") or "eb06d4abfb49dc3eeb1aeb98ae0f581e"

    # 2. BOT_TOKEN and TARGET_CHAT_ID from settings or env
    BOT_TOKEN = (os.getenv("BOT_TOKEN") or settings.get("bot_token") or "").strip()
    raw_target_chat = os.getenv("TARGET_CHAT_ID") or settings.get("target_chat_id")
    if raw_target_chat:
        try:
            TARGET_CHAT_ID = int(str(raw_target_chat).strip())
        except (ValueError, TypeError):
            TARGET_CHAT_ID = str(raw_target_chat).strip()
    else:
        TARGET_CHAT_ID = None

def set_telegram_credentials(bot_token: str, target_chat_id: Any, api_id: int = 6, api_hash: str = "eb06d4abfb49dc3eeb1aeb98ae0f581e"):
    global API_ID, API_HASH, BOT_TOKEN, TARGET_CHAT_ID
    API_ID = api_id
    API_HASH = api_hash
    BOT_TOKEN = (bot_token or "").strip()
    if target_chat_id:
        try:
            TARGET_CHAT_ID = int(str(target_chat_id).strip())
        except (ValueError, TypeError):
            TARGET_CHAT_ID = str(target_chat_id).strip()
    else:
        TARGET_CHAT_ID = None

reload_credentials()

LIMIT_SIZE = 1984 * 1024 * 1024  # 1984MB in bytes

logger = logging.getLogger(__name__)

from pyrogram.handlers import MessageHandler

# We will initialize this during FastAPI lifespan
app: Client = None
found_event = asyncio.Event()

# Dictionary to track upload progress: upload_id -> dict
active_uploads = {}

# Dictionary to track upload asyncio tasks: upload_id -> asyncio.Task
active_upload_tasks = {}

# Dictionary to track download progress: download_id -> dict
active_downloads = {}

async def _progress(current, total, upload_id, offset, total_size):
    if upload_id:
        if active_uploads.get(upload_id, {}).get("cancelled"):
            raise pyrogram.StopTransmission("Upload cancelled by user")
        if upload_id not in active_uploads:
            active_uploads[upload_id] = {}
        active_uploads[upload_id].update({
            "current": current + offset,
            "total": total_size,
            "percent": ((current + offset) / total_size * 100) if total_size > 0 else 0
        })

async def _download_progress(current, total, download_id, offset, total_size):
    if download_id and download_id in active_downloads:
        if active_downloads[download_id].get("cancelled"):
            raise asyncio.CancelledError("Download cancelled by user")
        cumulative = offset + current
        tot = total_size if total_size and total_size > 0 else (offset + total)
        percent = round((cumulative / tot * 100), 1) if tot > 0 else 0
        active_downloads[download_id].update({
            "current": cumulative,
            "total": tot,
            "percent": min(99.9, percent),
            "status": "downloading"
        })

async def init_client():
    global app
    reload_credentials()

    if not BOT_TOKEN or not API_ID or not API_HASH:
        raise ValueError(
            "Telegram credentials missing: API_ID, API_HASH, or BOT_TOKEN is not set. "
            "Please check your .env configuration in %APPDATA%\\UnlimClout\\.env"
        )
    if not TARGET_CHAT_ID:
        raise ValueError("TARGET_CHAT_ID is missing in configuration.")
    
    def get_proxy():
        proxy_str = os.getenv("TELEGRAM_PROXY") or os.getenv("HTTPS_PROXY")
        if not proxy_str:
            return None
        try:
            from urllib.parse import urlparse
            p = urlparse(proxy_str)
            if not p.scheme or not p.hostname:
                return None
            pd = {
                "scheme": p.scheme.lower(),
                "hostname": p.hostname,
                "port": p.port or (1080 if "socks" in p.scheme else 8080)
            }
            if p.username:
                pd["username"] = p.username
            if p.password:
                pd["password"] = p.password
            return pd
        except Exception:
            return None

    session_workdir = os.environ.get("UNLIM_CLOUT_DATA_DIR", ".")
    # A restored bot must never reuse another bot's already-authorized session.
    # Keep the legacy session for installations still using only JSON/.env.
    from .settings_manager import load_settings
    session_name = "cloud_storage_bot"
    if load_settings().get("telegram_credentials_saved"):
        identity = hashlib.sha256(f"{API_ID}:{BOT_TOKEN}".encode()).hexdigest()[:24]
        session_name = f"cloud_storage_bot_{identity}"
    app = Client(
        session_name,
        workdir=session_workdir,
        api_id=API_ID,
        api_hash=API_HASH,
        bot_token=BOT_TOKEN,
        proxy=get_proxy()
    )

    
    async def capture_access_hash(client, message):
        if message.chat.id == TARGET_CHAT_ID:
            if message.text == "Init Session":
                print(f"\n[SUCCESS] Captured Access Hash for: {message.chat.title}")
                print("   [INFO] Deleting ping message...")
                try:
                    await message.delete()
                    print("   [SUCCESS] Message deleted successfully!")
                except Exception as e:
                    print(f"   [ERROR] Could not delete message: {e}")
            found_event.set()
            
    app.add_handler(MessageHandler(capture_access_hash))
    return app

async def disconnect_client():
    global app
    # Detach first so another caller cannot reuse a half-authorized client.
    client, app = app, None
    if client is None:
        return
    closed = False
    try:
        if getattr(client, "is_initialized", False):
            await asyncio.wait_for(client.stop(), timeout=3.0)
            closed = True
        elif getattr(client, "is_connected", False):
            await asyncio.wait_for(client.disconnect(), timeout=3.0)
            closed = True
    except Exception as e:
        logger.warning("Error disconnecting client: %s", type(e).__name__)
    if not closed:
        # start() may be cancelled before is_connected becomes true. Pyrogram's
        # public stop/disconnect methods reject that state, but SQLite and the
        # transport may already be open. Close both without deleting the session.
        session = getattr(client, "session", None)
        try:
            if session is not None and getattr(session, "connection", None) is not None:
                await asyncio.wait_for(session.stop(), timeout=3.0)
        except Exception as e:
            logger.warning("Error stopping partial Telegram session: %s", type(e).__name__)
            try:
                await asyncio.wait_for(session.connection.close(), timeout=3.0)
            except Exception:
                pass
        finally:
            storage = getattr(client, "storage", None)
            if storage is not None and getattr(storage, "conn", None) is not None:
                try:
                    await storage.close()
                except Exception as e:
                    logger.warning("Error closing Telegram session storage: %s", type(e).__name__)

async def ensure_connection():
    try:
        await app.resolve_peer(TARGET_CHAT_ID)
        print("[SUCCESS] Bot is already connected and knows the Target Chat!")
        return
    except Exception:
        print(f"[INFO] Automatically connecting to channel {TARGET_CHAT_ID}...")
        found_event.clear()
        
        # Send an automated ping using the Bot API to force Pyrogram to learn the Access Hash
        loop = asyncio.get_running_loop()
        def send_ping():
            import urllib.request
            import urllib.parse
            import json
            url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
            data = json.dumps({"chat_id": TARGET_CHAT_ID, "text": "Init Session"}).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
            try:
                urllib.request.urlopen(req, timeout=8)
            except Exception as e:
                print(f"[ERROR] Auto-ping failed (is your VPN on?): {e}")

        loop.run_in_executor(None, send_ping)
        try:
            await asyncio.wait_for(found_event.wait(), timeout=10.0)
        except Exception:
            pass
        await app.resolve_peer(TARGET_CHAT_ID)



def split_file(original_file, base_filename: str = None):
    """Splits a large file into parts <= 1984MB exactly as per the notebook."""
    parts_folder = os.path.join(os.path.dirname(original_file), "Parts")
    os.makedirs(parts_folder, exist_ok=True)
    part_paths = []

    part_num = 1
    bytes_written = 0
    base_name = base_filename or os.path.basename(original_file)

    f = open(original_file, "rb")
    part_name = os.path.join(parts_folder, f"{base_name}.part{part_num:03d}")
    chunk_file = open(part_name, "wb")
    part_paths.append(part_name)

    while True:
        read_size = min(10 * 1024 * 1024, LIMIT_SIZE - bytes_written)
        chunk = f.read(read_size)

        if not chunk:
            break

        chunk_file.write(chunk)
        bytes_written += len(chunk)

        if bytes_written >= LIMIT_SIZE:
            chunk_file.close()
            part_num += 1
            part_name = os.path.join(parts_folder, f"{base_name}.part{part_num:03d}")
            chunk_file = open(part_name, "wb")
            part_paths.append(part_name)
            bytes_written = 0

    chunk_file.close()
    f.close()

    # Clean up the last part file if it is 0 bytes
    if os.path.getsize(part_paths[-1]) == 0:
        os.remove(part_paths[-1])
        part_paths.pop()

    return parts_folder, part_paths


def merge_parts(parts_folder, output_file, part_names=None):
    """Merges split files back together."""
    parts = part_names if part_names is not None else sorted([f for f in os.listdir(parts_folder) if ".part" in f])
    
    with open(output_file, "wb") as outfile:
        for part in parts:
            part_path = os.path.join(parts_folder, part)
            with open(part_path, "rb") as infile:
                while True:
                    chunk = infile.read(10 * 1024 * 1024)
                    if not chunk:
                        break
                    outfile.write(chunk)


async def upload_file_to_telegram(file_path: str, upload_id: str = None, file_name: str = None, on_part=None) -> list[int]:
    """
    Uploads a file to Telegram with clean original filename.
    If it's > 1984MB, it splits it and uploads each part.
    Returns a list of message IDs.
    """
    if not TARGET_CHAT_ID:
        raise ValueError("TARGET_CHAT_ID is not configured.")

    file_size = os.path.getsize(file_path)
    message_ids = []

    clean_display_name = file_name or os.path.basename(file_path)
    if clean_display_name.startswith("upload_"):
        clean_display_name = clean_display_name[7:]
    elif clean_display_name.startswith("upl_") and "_" in clean_display_name[4:]:
        clean_display_name = clean_display_name.split("_", 2)[-1]
    
    if upload_id:
        if upload_id not in active_uploads:
            active_uploads[upload_id] = {}
        active_uploads[upload_id].update({
            "current": 0,
            "total": file_size,
            "percent": 0,
            "cancelled": active_uploads[upload_id].get("cancelled", False)
        })

    if upload_id and active_uploads.get(upload_id, {}).get("cancelled"):
        raise pyrogram.StopTransmission("Upload cancelled by user")

    try:
        if file_size <= LIMIT_SIZE:
            logger.info(f"Uploading file directly: {file_path} as '{clean_display_name}'")
            msg = await app.send_document(
                chat_id=TARGET_CHAT_ID,
                document=file_path,
                file_name=clean_display_name,
                progress=_progress,
                progress_args=(upload_id, 0, file_size)
            )
            message_ids.append(msg.id)
            if on_part:
                on_part(message_ids)
        else:
            logger.info(f"File > 1984MB. Splitting: {file_path}")
            parts_folder, part_paths = split_file(file_path, base_filename=clean_display_name)
            try:
                offset = 0
                for part_path in part_paths:
                    if upload_id and active_uploads.get(upload_id, {}).get("cancelled"):
                        raise pyrogram.StopTransmission("Upload cancelled by user")
                    part_display_name = os.path.basename(part_path)
                    logger.info(f"Uploading part: {part_path} as '{part_display_name}'")
                    msg = await app.send_document(
                        chat_id=TARGET_CHAT_ID,
                        document=part_path,
                        file_name=part_display_name,
                        progress=_progress,
                        progress_args=(upload_id, offset, file_size)
                    )
                    message_ids.append(msg.id)
                    if on_part:
                        on_part(message_ids)
                    offset += os.path.getsize(part_path)
            finally:
                logger.info("Cleaning up local parts...")
                shutil.rmtree(parts_folder, ignore_errors=True)

        if upload_id and active_uploads.get(upload_id, {}).get("cancelled"):
            if message_ids and not on_part:
                try:
                    await delete_messages_from_telegram(message_ids)
                except Exception:
                    pass
            raise pyrogram.StopTransmission("Upload cancelled by user")

        return message_ids
    except (pyrogram.StopTransmission, asyncio.CancelledError) as e:
        logger.info(f"Upload {upload_id} cancelled or aborted: {e}")
        if message_ids and not on_part:
            try:
                await delete_messages_from_telegram(message_ids)
            except Exception:
                pass
        raise

class RemoteContentError(Exception):
    code = 'telegram_unavailable'
    status_code = 503


class RemoteContentMissingError(RemoteContentError):
    code = 'remote_content_missing'
    status_code = 410

    def __init__(self, checked_ids, missing_ids):
        self.checked_ids, self.missing_ids = list(checked_ids), list(missing_ids)
        super().__init__('File content is missing or unavailable on Telegram. Your catalog entry is kept. '
                         'Check again, or upload a replacement from your original file.')


class RemoteContentAccessError(RemoteContentError):
    code = 'telegram_access_denied'
    status_code = 403


class DownloadIntegrityError(RemoteContentError):
    code = 'download_incomplete'
    status_code = 502


REMOTE_LOOKUP_TIMEOUT = 15.0


def _content_error(exc):
    if isinstance(exc, RemoteContentError):
        return exc
    if isinstance(exc, pyrogram.errors.FloodWait):
        return RemoteContentError('Telegram is limiting requests. Wait a little, then check again. '
                                  'Availability status was not changed.')
    if isinstance(exc, (pyrogram.errors.Forbidden, pyrogram.errors.Unauthorized,
                        pyrogram.errors.ChannelPrivate, pyrogram.errors.ChannelInvalid,
                        pyrogram.errors.PeerIdInvalid)):
        return RemoteContentAccessError('Cannot access the Telegram storage channel. Check your bot, '
                                        'channel and permissions, then retry. Availability status was not changed.')
    return RemoteContentError('Cannot reach Telegram or verify this file. Check your internet/VPN '
                              'and Telegram connection, then retry. Availability status was not changed.')


async def inspect_remote_content(message_ids, total_size=None):
    """Check channel access before treating empty messages as missing content."""
    client, channel = app, TARGET_CHAT_ID
    if client is None or not client.is_connected or not client.is_initialized:
        raise RemoteContentError('Connect to Telegram to check or download this file. '
                                 'Availability status was not changed.')
    if not message_ids or len(message_ids) != len(set(message_ids)):
        raise DownloadIntegrityError('The catalog has invalid file parts. No download was prepared.')
    messages = []
    try:
        await asyncio.wait_for(client.get_chat(channel), REMOTE_LOOKUP_TIMEOUT)
        for offset in range(0, len(message_ids), 200):
            batch = message_ids[offset:offset + 200]
            result = await asyncio.wait_for(client.get_messages(channel, batch), REMOTE_LOOKUP_TIMEOUT)
            # Missing placeholders keep their IDs. A malformed response is not proof of deletion.
            if not isinstance(result, (list, tuple)) or len(result) != len(batch):
                raise RemoteContentError('Telegram returned an incomplete availability check. '
                                         'Retry; availability status was not changed.')
            by_id = {getattr(message, 'id', None): message for message in result}
            if len(by_id) != len(batch) or set(by_id) != set(batch):
                raise RemoteContentError('Telegram returned an unexpected availability check. '
                                         'Retry; availability status was not changed.')
            messages.extend(by_id[message_id] for message_id in batch)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise _content_error(exc) from exc
    if app is not client or TARGET_CHAT_ID != channel:
        raise RemoteContentError('The Telegram connection changed. Check this file again.')
    missing = [message.id for message in messages if message.empty or message.document is None]
    if missing:
        raise RemoteContentMissingError(message_ids, missing)
    sizes = [message.document.file_size for message in messages]
    if any(not isinstance(size, int) or size < 0 for size in sizes) or (
            total_size is not None and sum(sizes) != total_size):
        raise DownloadIntegrityError('Telegram file sizes do not match the catalog. '
                                     'No download was prepared; check the original file before replacing it.')
    return messages


async def download_file_from_telegram(message_ids: list[int], output_path: str, download_id: str = None, total_size: int = None):
    """
    Downloads a file or its parts from Telegram and merges them if necessary.
    Supports progress tracking via active_downloads[download_id].
    """
    if not message_ids:
        raise ValueError("No message IDs provided for download.")

    if download_id:
        if download_id not in active_downloads:
            active_downloads[download_id] = {}
        active_downloads[download_id].update({
            "status": "downloading",
            "current": 0,
            "total": total_size,
            "percent": 0,
            "tmp_path": output_path,
            "cancelled": active_downloads[download_id].get('cancelled', False),
            "error": None
        })

    try:
        if download_id and active_downloads.get(download_id, {}).get('cancelled'):
            raise asyncio.CancelledError('Download cancelled by user')
        messages = await inspect_remote_content(message_ids, total_size)
        client = app
        def ensure_not_cancelled():
            if download_id and active_downloads.get(download_id, {}).get('cancelled'):
                raise asyncio.CancelledError('Download cancelled by user')

        async def download_part(message, path, offset):
            ensure_not_cancelled()
            try:
                downloaded = await client.download_media(
                    message, file_name=path, progress=_download_progress if download_id else None,
                    progress_args=(download_id, offset, total_size))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                raise _content_error(exc) from exc
            ensure_not_cancelled()
            if not downloaded or not os.path.isfile(path) or os.path.getsize(path) != message.document.file_size:
                raise DownloadIntegrityError('The download is incomplete. No file was saved. '
                                             'Check your connection and try again.')

        if len(message_ids) == 1:
            logger.info(f"Downloading single file message: {message_ids[0]}")
            await download_part(messages[0], output_path, 0)

            if download_id and download_id in active_downloads:
                active_downloads[download_id]["status"] = "ready"
                active_downloads[download_id]["percent"] = 100
                active_downloads[download_id]["current"] = total_size or (os.path.getsize(output_path) if os.path.exists(output_path) else 0)
        else:
            logger.info(f"Downloading {len(message_ids)} parts for: {output_path}")
            # Download all parts into a temporary folder
            parts_folder = output_path + "_parts"
            os.makedirs(parts_folder, exist_ok=True)
            if download_id and download_id in active_downloads:
                active_downloads[download_id]["parts_folder"] = parts_folder

            try:
                offset = 0
                for i, msg in enumerate(messages):
                    if download_id and active_downloads.get(download_id, {}).get("cancelled"):
                        raise asyncio.CancelledError("Download cancelled by user")

                    part_name = f"part_{i:03d}.part"
                    part_path = os.path.join(parts_folder, part_name)

                    await download_part(msg, part_path, offset)

                    if os.path.exists(part_path):
                        offset += os.path.getsize(part_path)

                # All parts downloaded from Telegram! Transition to merging state
                if download_id and download_id in active_downloads:
                    active_downloads[download_id]["status"] = "merging"
                    active_downloads[download_id]["percent"] = 100

                logger.info("Merging downloaded parts...")
                # Use the manifest order, including part numbers beyond three digits.
                await asyncio.to_thread(merge_parts, parts_folder, output_path,
                                        [f'part_{i:03d}.part' for i in range(len(messages))])
                ensure_not_cancelled()
                expected_size = sum(message.document.file_size for message in messages)
                if not os.path.isfile(output_path) or os.path.getsize(output_path) != expected_size:
                    raise DownloadIntegrityError('The merged download is incomplete. No file was saved. Retry the download.')

                if download_id and download_id in active_downloads:
                    active_downloads[download_id]["status"] = "ready"
                    active_downloads[download_id]["percent"] = 100
                    active_downloads[download_id]["current"] = total_size or (os.path.getsize(output_path) if os.path.exists(output_path) else 0)
            finally:
                shutil.rmtree(parts_folder, ignore_errors=True)
    except asyncio.CancelledError:
        logger.info(f"Download {download_id} cancelled.")
        if download_id and download_id in active_downloads:
            active_downloads[download_id]["status"] = "cancelled"
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except Exception:
                pass
        raise
    except Exception as e:
        logger.error(f"Download failed for {download_id}: {e}", exc_info=True)
        if download_id and download_id in active_downloads:
            active_downloads[download_id]["status"] = "failed"
            active_downloads[download_id]["error"] = str(e)
            active_downloads[download_id]["error_code"] = getattr(e, 'code', 'download_failed')
        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except Exception:
                pass
        raise

class TelegramConnectionRequiredError(ConnectionError):
    """Explicit deletion requires the user to connect Telegram first."""

class TelegramDeletionUncertainError(ConnectionError):
    """A sent deletion was not acknowledged; never queue or automatically retry it."""

STRICT_DELETE_PREFLIGHT_TIMEOUT = 5.0
STRICT_DELETE_RPC_TIMEOUT = 5.0

async def _discard_delete_connection(client):
    # Drop buffered writes and prevent the failed session from restarting them.
    # A request Telegram already received cannot be recalled.
    session = getattr(client, 'session', None)
    try:
        if session is not None:
            session.is_started.clear()
            connection = getattr(session, 'connection', None)
            writer = getattr(getattr(connection, 'protocol', None), 'writer', None)
            transport = getattr(writer, 'transport', None)
            if transport is not None:
                transport.abort()
    except Exception as exc:
        logger.warning('Could not abort failed Telegram transport: %s', type(exc).__name__)
    finally:
        if app is client:
            await disconnect_client()

async def _strict_delete_messages(message_ids):
    client = app
    if client is None or not client.is_connected or not client.is_initialized:
        raise TelegramConnectionRequiredError('Connect to Telegram before deleting file data.')
    session = client.session
    if not session.is_started.is_set():
        raise TelegramConnectionRequiredError('Telegram is reconnecting. Confirm deletion again after connecting.')
    connection = session.connection

    async def preflight():
        await client.invoke(pyrogram.raw.functions.Ping(ping_id=0), retries=0,
                            timeout=STRICT_DELETE_PREFLIGHT_TIMEOUT, sleep_threshold=0)
        return await client.resolve_peer(TARGET_CHAT_ID)
    try:
        peer = await asyncio.wait_for(preflight(), timeout=STRICT_DELETE_PREFLIGHT_TIMEOUT)
    except asyncio.CancelledError:
        await _discard_delete_connection(client)
        raise
    except Exception as exc:
        await _discard_delete_connection(client)
        raise TelegramConnectionRequiredError('Telegram is unavailable. Deletion was not started.') from exc
    if app is not client or session.connection is not connection or not session.is_started.is_set():
        raise TelegramConnectionRequiredError('The connection changed. Confirm deletion again after connecting.')
    query = (pyrogram.raw.functions.channels.DeleteMessages(channel=peer, id=list(message_ids))
             if isinstance(peer, pyrogram.raw.types.InputPeerChannel)
             else pyrogram.raw.functions.messages.DeleteMessages(id=list(message_ids), revoke=True))
    try:
        # The high-level delete_messages() uses automatic RPC retries. Explicit
        # Bin deletion must expire rather than resume when the network returns.
        await asyncio.wait_for(client.invoke(query, retries=0, timeout=STRICT_DELETE_RPC_TIMEOUT,
                                              sleep_threshold=0), timeout=STRICT_DELETE_RPC_TIMEOUT)
    except asyncio.CancelledError:
        await _discard_delete_connection(client)
        raise
    except Exception as exc:
        await _discard_delete_connection(client)
        raise TelegramDeletionUncertainError('Telegram did not confirm deletion. No automatic retry will run.') from exc


async def delete_messages_from_telegram(message_ids: list[int], strict: bool = False):
    """Delete remote messages; explicit Bin purges must report failures."""
    if not message_ids:
        return
    if strict:
        return await _strict_delete_messages(message_ids)
    try:
        global app
        if app is None:
            await init_client()
        if not app.is_connected:
            await app.start()
        await app.delete_messages(chat_id=TARGET_CHAT_ID, message_ids=message_ids)
    except Exception as e:
        logger.warning(f"Could not delete message(s) {message_ids} from Telegram (permission denied or already deleted): {e}")
