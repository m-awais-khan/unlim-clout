"""Atomic folder copies that share protected Telegram content references."""
from fastapi import HTTPException
from sqlalchemy.orm import selectinload

from . import bin_service
from .models import File, FilePart, Folder


def copy_folder(db, folder_id, target_folder_id, *, make_copy=False):
    source = db.query(Folder).filter(Folder.id == folder_id, Folder.trashed_at.is_(None)).first()
    if source is None:
        raise HTTPException(404, "Folder not found or is in the Bin.")
    if make_copy:
        target_folder_id = source.parent_id
    bin_service.require_active_folder(db, target_folder_id)

    # Snapshot before inserting anything. Walk iteratively to support deep trees,
    # and stop at binned folders so none of their contents are copied.
    pending, seen, folders, files = [source], set(), [], {}
    while pending:
        folder = pending.pop()
        if folder.id in seen:
            raise HTTPException(409, "Invalid folder hierarchy. No changes were made.")
        seen.add(folder.id)
        folders.append(folder)
        files[folder.id] = db.query(File).options(selectinload(File.parts)).filter(
            File.folder_id == folder.id, File.trashed_at.is_(None)
        ).all()
        pending.extend(db.query(Folder).filter(
            Folder.parent_id == folder.id, Folder.trashed_at.is_(None)
        ).all())

    if target_folder_id in seen:
        raise HTTPException(400, "Cannot copy a folder into itself or its descendants.")

    candidate = source.name
    counter = 0
    if make_copy or target_folder_id == source.parent_id:
        candidate = f"Copy of {source.name}"
        counter = 1
    while db.query(Folder).filter(
        Folder.parent_id == target_folder_id, Folder.name == candidate, Folder.trashed_at.is_(None)
    ).first():
        candidate = f"Copy of {source.name}" if counter == 0 else f"Copy ({counter}) of {source.name}"
        counter += 1

    # A single commit covers the entire hierarchy, empty folders, files and parts.
    # The caller holds bin_lock through this commit to serialize with remote purge.
    copies = {}
    try:
        for folder in folders:
            parent_id = target_folder_id if folder.id == source.id else copies[folder.parent_id].id
            copied_folder = Folder(name=candidate if folder.id == source.id else folder.name, parent_id=parent_id)
            db.add(copied_folder)
            db.flush()
            copies[folder.id] = copied_folder
            for file in files[folder.id]:
                copied_file = File(filename=file.filename, folder_id=copied_folder.id, file_size=file.file_size)
                db.add(copied_file)
                db.flush()
                db.add_all([
                    FilePart(file_id=copied_file.id, telegram_message_id=part.telegram_message_id, part_number=part.part_number)
                    for part in file.parts
                ])
        db.commit()
        root = copies[source.id]
        return {"id": root.id, "name": root.name, "parent_id": root.parent_id}
    except Exception:
        db.rollback()
        raise
