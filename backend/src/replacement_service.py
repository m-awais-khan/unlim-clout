"""Stage remote uploads privately, then publish a whole replacement in one commit.

Callers serialize mutations with bin_lock. Network uploads/verification happen
outside SQLite write transactions. Receipts survive cancellation and restart.
"""
import hashlib
import json
import uuid

from fastapi import HTTPException
from sqlalchemy import text

from . import telegram_utils as tu
from .bin_service import move_to_bin, require_active_folder, subtree
from .models import File, FilePart, Folder, TransferJob, UploadStage


def safe_path(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise HTTPException(400, "Invalid upload path.")
    parts = value.split("/")
    if any(not p or p in (".", "..") or p != p.strip() or any(c in p for c in ':\x00') for p in parts):
        raise HTTPException(400, "Invalid upload path.")
    return value


def validate_files(files):
    if not isinstance(files, list) or not files:
        raise HTTPException(400, "The upload manifest must contain files.")
    result, names = [], set()
    for row in files:
        if not isinstance(row, dict):
            raise HTTPException(400, "Invalid upload manifest entry.")
        path = safe_path(row.get("path"))
        size = row.get("size")
        if type(size) is not int or size < 0 or path.casefold() in names:
            raise HTTPException(400, "Invalid or duplicate upload manifest entry.")
        names.add(path.casefold())
        result.append({"path": path, "size": size})
    for path in names:
        parts = path.split("/")
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            raise HTTPException(400, "A manifest path is both a file and a folder.")
    return result


def channel_key():
    # Fingerprint only. Never persist credentials or print them in errors.
    return hashlib.sha256(json.dumps([tu.BOT_TOKEN, str(tu.TARGET_CHAT_ID), tu.API_ID, tu.API_HASH]).encode()).hexdigest()


def _rows(db, model, **filters):
    return db.query(model).filter_by(**filters).all()


def _signature(db, kind, item):
    if item is None:
        return None
    folders = _rows(db, Folder) if kind == "folder" else []
    ids = set(subtree(db, item.id)) if folders else set()
    files = [f for f in _rows(db, File) if f.folder_id in ids] if folders else [item]
    def values(row):
        return {c.name: (v.isoformat() if hasattr(v, "isoformat") else v)
                for c in row.__table__.columns for v in [getattr(row, c.name)]}
    file_ids = {f.id for f in files}
    return {"folders": sorted([values(f) for f in folders if f.id in ids], key=lambda r: r["id"]),
            "files": sorted([values(f) for f in files], key=lambda r: r["id"]),
            "parts": sorted([values(p) for p in _rows(db, FilePart) if p.file_id in file_ids], key=lambda r: r["id"])}


def _root(db, kind, name, destination):
    matches = []
    for model, column in ((File, "folder_id"), (Folder, "parent_id")):
        for row in db.query(model).filter(model.trashed_at.is_(None), getattr(model, column) == destination):
            if (row.filename if model is File else row.name).casefold() == name.casefold():
                matches.append(("file" if model is File else "folder", row))
    if len(matches) > 1 or (matches and matches[0][0] != kind):
        raise HTTPException(409, "The destination contains a conflicting file or folder. No replacement was published.")
    return matches[0][1] if matches else None


def _destination(db, destination):
    chain, seen = [], set()
    while destination is not None:
        if destination in seen:
            raise HTTPException(409, "Invalid destination hierarchy.")
        seen.add(destination)
        row = require_active_folder(db, destination)
        chain.append([row.id, row.name, row.parent_id, row.created_at.isoformat()])
        destination = row.parent_id
    return chain


def create_stage(db, destination, kind, files, *, name=None, replacements=None, stage_id=None, drive=False):
    _destination(db, destination)
    if kind not in ("files", "folder"):
        raise HTTPException(400, "Invalid replacement type.")
    files = validate_files(files) if files else []
    if kind == "folder":
        name = safe_path(name)
        if "/" in name or any(not f["path"].startswith(name + "/") for f in files):
            raise HTTPException(400, "The folder manifest must have one root.")
        roots = [("folder", name)]
    else:
        if any("/" in f["path"] for f in files):
            raise HTTPException(400, "A file upload cannot contain folder paths.")
        roots = [("file", f["path"]) for f in files] if files else [("file", safe_path(name))]
    if replacements is not None and (not isinstance(replacements, list) or any(
            not isinstance(r, dict) or r.get("type") not in ("file", "folder")
            or type(r.get("id")) is not int or r["id"] <= 0 for r in replacements)):
        raise HTTPException(400, "Invalid replacement confirmation.")
    expected = {(r["type"], r["id"]) for r in (replacements or [])}
    actual, snapshots = set(), []
    for root_kind, root_name in roots:
        old = _root(db, root_kind, root_name, destination)
        if old:
            actual.add((root_kind, old.id))
        snapshots.append({"kind": root_kind, "name": root_name, "id": old.id if old else None,
                          "snapshot": _signature(db, root_kind, old)})
    if replacements is not None and expected != actual:
        raise HTTPException(409, "The destination changed. Review the replacement confirmation again.")
    stage = UploadStage(id=stage_id or uuid.uuid4().hex, status="pending", receipts=[], plan={
        "destination": destination, "chain": _destination(db, destination), "kind": kind,
        "roots": snapshots, "files": files, "channel": channel_key(), "drive": drive})
    db.add(stage)
    db.flush()
    return stage


def get_stage(db, stage_id, *, pending=True):
    stage = db.get(UploadStage, stage_id)
    if stage is None:
        raise HTTPException(404, "Upload staging record not found.")
    if pending and stage.status != "pending":
        raise HTTPException(409, "This upload is no longer accepting files.")
    if stage.status not in ("published", "cancelled") and stage.plan["channel"] != channel_key():
        raise HTTPException(409, "Storage credentials changed. Reconnect the original storage account before retrying this upload or its cleanup.")
    return stage


def record_receipt(db, stage_id, path, size, ids, *, verified=False):
    stage = get_stage(db, stage_id)
    receipts = [r for r in stage.receipts if r["path"] != path]
    receipts.append({"path": path, "size": size, "message_ids": list(ids), "verified": verified})
    stage.receipts = receipts
    db.commit()


async def verify_file(ids, size):
    count = max(1, (size + tu.LIMIT_SIZE - 1) // tu.LIMIT_SIZE)
    if (not isinstance(ids, list) or len(ids) != count or len(set(ids)) != count
            or any(type(i) is not int or i <= 0 for i in ids)):
        raise HTTPException(400, "The uploaded file has missing or invalid Telegram parts.")
    if not tu.app or not tu.app.is_connected:
        await tu.init_client()
    messages = await tu.app.get_messages(tu.TARGET_CHAT_ID, ids)
    by_id = {m.id: m for m in messages if m and not getattr(m, "empty", False)}
    for index, message_id in enumerate(ids):
        document = getattr(by_id.get(message_id), "document", None)
        expected = min(tu.LIMIT_SIZE, size - index * tu.LIMIT_SIZE)
        if document is None or document.file_size != expected:
            raise HTTPException(400, "Telegram verification failed: a file part is missing or has the wrong size.")


def publish(db, stage_id, *, job_id=None):
    """No awaits; caller holds bin_lock. A fresh write transaction serializes checks."""
    db.rollback()
    try:
        db.execute(text("BEGIN IMMEDIATE"))
        stage = get_stage(db, stage_id, pending=False)
        if stage.status == "published":
            return stage.result
        if stage.status != "pending":
            raise HTTPException(409, "The replacement was cancelled or needs cleanup.")
        plan = stage.plan
        if _destination(db, plan["destination"]) != plan["chain"]:
            raise HTTPException(409, "The destination changed during upload. The original was preserved.")
        expected = validate_files(plan["files"])
        receipts = {r["path"]: r for r in stage.receipts}
        if len(receipts) != len(stage.receipts) or set(receipts) != {r["path"] for r in expected}:
            raise HTTPException(400, "The replacement is incomplete. The original was preserved.")
        message_ids = []
        for row in expected:
            receipt = receipts[row["path"]]
            if not receipt.get("verified") or receipt["size"] != row["size"]:
                raise HTTPException(400, "The replacement has unverified files. The original was preserved.")
            message_ids.extend(receipt["message_ids"])
        if len(set(message_ids)) != len(message_ids):
            raise HTTPException(400, "The replacement reuses Telegram parts across different files.")
        if db.query(FilePart).filter(FilePart.telegram_message_id.in_(message_ids)).first():
            raise HTTPException(409, "The uploaded parts already belong to saved content.")
        for root in plan["roots"]:
            old = _root(db, root["kind"], root["name"], plan["destination"])
            if (old.id if old else None) != root["id"] or _signature(db, root["kind"], old) != root["snapshot"]:
                raise HTTPException(409, "An original item changed during upload. The replacement was not published.")
            if old:
                move_to_bin(db, root["kind"], old.id, commit=False)
        folders, file_ids = {}, []
        for row in expected:
            parts = row["path"].split("/")
            parent = plan["destination"]
            for index, name in enumerate(parts[:-1], 1):
                path = "/".join(parts[:index])
                if path not in folders:
                    folder = Folder(name=name, parent_id=parent)
                    db.add(folder)
                    db.flush()
                    folders[path] = folder.id
                parent = folders[path]
            file = File(filename=parts[-1], folder_id=parent, file_size=row["size"])
            db.add(file)
            db.flush()
            file_ids.append(file.id)
            db.add_all([FilePart(file_id=file.id, telegram_message_id=mid, part_number=i)
                        for i, mid in enumerate(receipts[row["path"]]["message_ids"], 1)])
        result = {"status": "published", "file_ids": file_ids,
                  "folder_id": next(iter(folders.values()), None), "stage_id": stage.id}
        stage.status, stage.result = "published", result
        if job_id:
            job = db.get(TransferJob, job_id)
            if job.status in ("cancelled", "cancelling", "failed"):
                raise HTTPException(409, "The Drive transfer was cancelled before publication.")
            job.status, job.file_id = "completed", file_ids[0] if plan["kind"] == "files" else None
            job.transferred_bytes = sum(r["size"] for r in expected)
            job.error_message = None
        db.flush()
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


async def discard(db, stage_id):
    """Never delete an original/shared message. Retain failed receipts for retry."""
    db.rollback()
    stage = get_stage(db, stage_id, pending=False)
    if stage.status == "published":
        return {"status": "published", "result": stage.result}
    ids = sorted({mid for r in stage.receipts for mid in r["message_ids"]
                  if type(mid) is int and mid > 0})
    referenced = {mid for (mid,) in db.query(FilePart.telegram_message_id).filter(FilePart.telegram_message_id.in_(ids))}
    ids = [mid for mid in ids if mid not in referenced]
    stage.status = "cleanup_required"
    db.commit()
    try:
        if ids:
            await tu.delete_messages_from_telegram(ids, strict=True)
    except Exception:
        stage.error = "Remote cleanup failed. Original items are unchanged; retry cleanup when Telegram is connected."
        db.commit()
        raise HTTPException(502, stage.error + " Upload reference: " + stage.id) from None
    stage.status, stage.receipts, stage.error = "cancelled", [], None
    db.commit()
    return {"status": "cancelled"}


def prepare_drive_manifest(stage, info):
    """Require an explicit, complete worker result, including byte/file totals."""
    if info.get("status") != "completed":
        raise HTTPException(400, "The Drive worker did not finish the upload.")
    if stage.plan["kind"] == "folder":
        manifest = info.get("manifest")
        if not isinstance(manifest, list) or not manifest:
            raise HTTPException(400, "The Drive folder manifest is missing.")
        root = stage.plan["roots"][0]["name"]
        rows = [{"path": root + "/" + safe_path(r.get("rel_path")), "size": r.get("file_size"),
                 "message_ids": r.get("message_ids", [])} for r in manifest]
        files = validate_files(rows)
        if info.get("total_files") != len(files) or info.get("completed_files") != len(files):
            raise HTTPException(400, "The Drive folder manifest is incomplete.")
        advertised = info.get("expected_files")
        if not isinstance(advertised, list) or validate_files([
                {"path": root + "/" + safe_path(r.get("rel_path")), "size": r.get("file_size")} for r in advertised]) != files:
            raise HTTPException(400, "The Drive folder result does not match its original file manifest. Update the worker and retry.")
    else:
        rows = [{"path": stage.plan["roots"][0]["name"], "size": info.get("total_bytes"),
                 "message_ids": info.get("message_ids", [])}]
        files = validate_files(rows)
    total = sum(r["size"] for r in files)
    if info.get("total_bytes") != total or info.get("transferred_bytes") != total:
        raise HTTPException(400, "The Drive upload byte totals do not match its manifest.")
    return files, rows
