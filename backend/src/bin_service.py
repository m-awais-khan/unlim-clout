"""Catalog-only trash/restore and explicit permanent deletion.

Each move to Bin has a batch ID. Descendants already in Bin retain their own
batch, so restoring a parent never restores something deleted earlier.
"""
import asyncio
import datetime
import uuid

from fastapi import HTTPException
from sqlalchemy import or_

from .models import File, FilePart, Folder, TransferJob
from . import telegram_utils as tu

# Serialize trash, restore and purge across the await used for remote deletion.
bin_lock = asyncio.Lock()


def require_active_folder(db, folder_id):
    if folder_id is None:
        return None
    folder = db.get(Folder, folder_id)
    if folder is None or folder.trashed_at is not None:
        raise HTTPException(404, "Destination folder not found or is in the Bin.")
    return folder


def subtree(db, folder_id):
    ids, pending, seen = [], [folder_id], set()
    while pending:
        current = pending.pop()
        if current in seen:
            raise HTTPException(409, "Invalid folder hierarchy. No changes were made.")
        seen.add(current)
        ids.append(current)
        pending.extend(row.id for row in db.query(Folder).filter(Folder.parent_id == current))
    return ids


def ensure_not_busy(db, folder_ids, file_ids):
    active_job = db.query(TransferJob).filter(
        TransferJob.status.notin_(("completed", "failed", "cancelled")),
        or_(TransferJob.destination_folder_id.in_(folder_ids), TransferJob.file_id.in_(file_ids)),
    ).first()
    local_upload = any(info.get("folder_id") in folder_ids for info in tu.active_uploads.values())
    local_download = any(
        info.get("file_id") in file_ids and info.get("status") not in ("failed", "cancelled", "ready")
        for info in tu.active_downloads.values()
    )
    if active_job or local_upload or local_download:
        raise HTTPException(409, "An affected item has an active transfer. Finish or cancel it first.")


def move_to_bin(db, kind, item_id, *, commit=True):
    model = Folder if kind == "folder" else File
    item = db.get(model, item_id)
    if item is None:
        raise HTTPException(404, "Item not found.")
    if item.trashed_at is not None:
        return {"status": "trashed"}
    folder_ids = subtree(db, item_id) if kind == "folder" else []
    files = db.query(File).filter(File.folder_id.in_(folder_ids)).all() if folder_ids else [item]
    ensure_not_busy(db, folder_ids, [file.id for file in files])
    batch = uuid.uuid4().hex
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    folders = db.query(Folder).filter(Folder.id.in_(folder_ids)).all()
    for entry in [*folders, *files]:
        if entry.trashed_at is None:
            entry.trashed_at, entry.trash_batch_id = now, batch
    if commit:
        db.commit()
    return {"status": "trashed"}


def is_bin_root(db, kind, item):
    parent_id = item.parent_id if kind == "folder" else item.folder_id
    parent = db.get(Folder, parent_id) if parent_id is not None else None
    return not (parent and parent.trashed_at and parent.trash_batch_id == item.trash_batch_id)


def bin_item(db, kind, item_id):
    if kind not in ("file", "folder"):
        raise HTTPException(404, "Unknown item type.")
    item = db.get(Folder if kind == "folder" else File, item_id)
    if item is None or item.trashed_at is None:
        raise HTTPException(404, "Item not found in the Bin.")
    if not is_bin_root(db, kind, item):
        raise HTTPException(409, "Restore or delete this item's containing Bin folder instead.")
    return item


def list_bin(db):
    from .content_service import missing_file_ids
    missing = missing_file_ids(db)
    # Binned trees hide their descendant rows, so warn on the visible root too.
    missing_folders = set()
    parents = dict(db.query(Folder.id, Folder.parent_id).all())
    for (folder_id,) in db.query(File.folder_id).filter(File.id.in_(missing)).distinct():
        seen = set()
        while folder_id is not None and folder_id not in seen:
            seen.add(folder_id)
            missing_folders.add(folder_id)
            folder_id = parents.get(folder_id)
    result = []
    for kind, model in (("folder", Folder), ("file", File)):
        for item in db.query(model).filter(model.trashed_at.isnot(None)):
            if not is_bin_root(db, kind, item):
                continue
            parent_id = item.parent_id if kind == "folder" else item.folder_id
            parent = db.get(Folder, parent_id) if parent_id is not None else None
            result.append({
                "id": item.id, "type": kind,
                "name": item.name if kind == "folder" else item.filename,
                "file_size": None if kind == "folder" else item.file_size,
                "trashed_at": item.trashed_at.isoformat() + "Z",
                "original_location": parent.name if parent else "My Clout",
                "restore_to_root": parent_id is not None and (parent is None or parent.trashed_at is not None),
                "content_status": 'missing' if item.id in (missing if kind == 'file' else missing_folders) else 'unknown',
            })
    return {"items": sorted(result, key=lambda row: row["trashed_at"], reverse=True)}


def restore_item(db, kind, item_id):
    item = bin_item(db, kind, item_id)
    parent_id = item.parent_id if kind == "folder" else item.folder_id
    parent = db.get(Folder, parent_id) if parent_id is not None else None
    destination = parent_id if parent and parent.trashed_at is None else None
    model = Folder if kind == "folder" else File
    name_column = Folder.name if kind == "folder" else File.filename
    parent_column = Folder.parent_id if kind == "folder" else File.folder_id
    name = item.name if kind == "folder" else item.filename
    if db.query(model).filter(model.trashed_at.is_(None), name_column == name, parent_column == destination).first():
        raise HTTPException(409, f'An item named "{name}" already exists in the restore location. Rename or move it first.')
    batch = item.trash_batch_id
    if kind == "folder":
        item.parent_id = destination
        ids = subtree(db, item.id)
        entries = [
            *db.query(Folder).filter(Folder.id.in_(ids), Folder.trash_batch_id == batch).all(),
            *db.query(File).filter(File.folder_id.in_(ids), File.trash_batch_id == batch).all(),
        ]
    else:
        item.folder_id = destination
        entries = [item]
    for entry in entries:
        entry.trashed_at = None
        entry.trash_batch_id = None
    db.commit()
    return {"status": "restored", "destination_folder_id": destination, "restored_to_root": parent_id is not None and destination is None}


async def permanently_delete(db, kind, item_id):
    item = bin_item(db, kind, item_id)
    folder_ids = subtree(db, item.id) if kind == "folder" else []
    files = db.query(File).filter(File.folder_id.in_(folder_ids)).all() if folder_ids else [item]
    file_ids = [file.id for file in files]
    ensure_not_busy(db, folder_ids, file_ids)
    # Never remove remote content still referenced by another active OR binned copy.
    references_elsewhere = db.query(FilePart.telegram_message_id).filter(FilePart.file_id.notin_(file_ids))
    messages = [row[0] for row in db.query(FilePart.telegram_message_id).filter(
        FilePart.file_id.in_(file_ids), FilePart.telegram_message_id.notin_(references_elsewhere)
    ).distinct()]
    if messages:
        try:
            await tu.delete_messages_from_telegram(messages, strict=True)
        except tu.TelegramConnectionRequiredError as exc:
            raise HTTPException(503, "You're offline or Telegram is unavailable. Connect to Telegram first, then confirm deletion again. The item has not been deleted. No automatic retry will run.") from exc
        except tu.TelegramDeletionUncertainError as exc:
            raise HTTPException(502, "Telegram did not confirm deletion. Catalog records remain in Bin, but some remote data may already have been deleted. No automatic retry will run; check the items before confirming again.") from exc
        except Exception as exc:
            # Keep catalog references for retry instead of losing track of data.
            raise HTTPException(502, "Telegram deletion failed. The item remains in the Bin; reconnect and retry.") from exc
    db.query(TransferJob).filter(TransferJob.file_id.in_(file_ids)).update({"file_id": None}, synchronize_session=False)
    db.query(TransferJob).filter(TransferJob.destination_folder_id.in_(folder_ids)).update({"destination_folder_id": None}, synchronize_session=False)
    db.query(FilePart).filter(FilePart.file_id.in_(file_ids)).delete(synchronize_session=False)
    db.query(File).filter(File.id.in_(file_ids)).delete(synchronize_session=False)
    for folder_id in reversed(folder_ids):
        db.query(Folder).filter(Folder.id == folder_id).delete(synchronize_session=False)
    db.commit()
    return {"status": "deleted"}
