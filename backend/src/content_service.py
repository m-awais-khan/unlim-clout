"""Availability observations shared by all references to Telegram content.

These observations are not catalog backups or proof of permanent deletion.
Only a successful lookup in an accessible channel can update them.
"""
import hashlib

from .models import FilePart, MissingRemotePart
from . import telegram_utils as tu


def storage_scope():
    # Token rotation for the same bot should retain observations. Never store tokens.
    identity = f'{tu.BOT_TOKEN.split(":", 1)[0]}:{tu.TARGET_CHAT_ID}'
    return hashlib.sha256(identity.encode()).hexdigest()


def record_observation(db, scope, checked_ids, missing_ids=()):
    checked, missing = set(checked_ids), set(missing_ids)
    if scope != storage_scope():
        return  # Credentials changed while the request was awaiting Telegram.
    db.query(MissingRemotePart).filter(
        MissingRemotePart.scope == scope, MissingRemotePart.message_id.in_(checked)
    ).delete(synchronize_session=False)
    db.add_all(MissingRemotePart(scope=scope, message_id=value) for value in missing & checked)
    db.commit()


def missing_file_ids(db):
    return {row[0] for row in db.query(FilePart.file_id).join(
        MissingRemotePart, FilePart.telegram_message_id == MissingRemotePart.message_id
    ).filter(MissingRemotePart.scope == storage_scope()).distinct()}


def describe_files(db, files):
    missing = missing_file_ids(db)
    return [dict(id=file.id, filename=file.filename, folder_id=file.folder_id,
                 file_size=file.file_size, created_at=file.created_at,
                 content_status='missing' if file.id in missing else 'unknown') for file in files]


async def check_content(db, message_ids, total_size):
    scope = storage_scope()
    try:
        messages = await tu.inspect_remote_content(message_ids, total_size)
    except tu.RemoteContentMissingError as exc:
        record_observation(db, scope, exc.checked_ids, exc.missing_ids)
        raise
    record_observation(db, scope, message_ids)
    return messages


async def download_content(message_ids, output_path, *, download_id, total_size):
    # Keep the request's Session out of background work.
    from .database import SessionLocal
    scope = storage_scope()
    try:
        await tu.download_file_from_telegram(message_ids, output_path, download_id, total_size)
    except tu.RemoteContentMissingError as exc:
        with SessionLocal() as db:
            record_observation(db, scope, exc.checked_ids, exc.missing_ids)
        raise
    else:
        with SessionLocal() as db:
            record_observation(db, scope, message_ids)
