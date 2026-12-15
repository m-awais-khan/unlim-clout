"""Local replacement upload endpoints. The active catalog changes only at publish."""
import asyncio
import tempfile
from pathlib import Path
from typing import Optional

import pyrogram
from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request, UploadFile
from sqlalchemy import text

from . import replacement_service as service, telegram_utils as tu
from .bin_service import bin_lock
from .database import get_db
from .models import UploadStage, TransferJob

router = APIRouter(prefix="/api/uploads/staged", tags=["replacement uploads"])
# Locks live only for the process. Durable stage status is authoritative on restart.
_locks = {}


def stage_lock(stage_id):
    return _locks.setdefault(stage_id, asyncio.Lock())


@router.post("")
async def start(payload: dict = Body(...), db=Depends(get_db)):
    async with bin_lock:
        try:
            db.execute(text("BEGIN IMMEDIATE"))
            files = service.validate_files(payload.get("files"))
            stage = service.create_stage(db, payload.get("destination_folder_id"), payload.get("kind"), files,
                                         name=payload.get("name"), replacements=payload.get("replacements", []))
            stage_id = stage.id
            db.commit()
            return {"stage_id": stage_id}
        except BaseException:
            db.rollback()
            raise


@router.get("")
def pending(db=Depends(get_db)):
    return [{"stage_id": s.id, "status": s.status, "error": s.error,
             "can_cleanup": not s.plan.get("drive") or db.get(TransferJob, s.id) is None
             or db.get(TransferJob, s.id).status in ("completed", "failed", "cancelled"),
             "names": [r["name"] for r in s.plan["roots"]]}
            for s in db.query(UploadStage).filter(UploadStage.status.in_(("pending", "cleanup_required")))]


@router.get("/{stage_id}")
def status(stage_id: str, db=Depends(get_db)):
    stage = service.get_stage(db, stage_id, pending=False)
    return {"status": stage.status, "result": stage.result, "error": stage.error}


@router.post("/{stage_id}/files")
async def upload(stage_id: str, request: Request, file: UploadFile, path: str = Form(...),
                 upload_id: Optional[str] = Form(None), db=Depends(get_db)):
    async with stage_lock(stage_id):
        stage = service.get_stage(db, stage_id)
        expected = next((r for r in stage.plan["files"] if r["path"] == path), None)
        if expected is None or any(r["path"] == path for r in stage.receipts):
            raise HTTPException(409, "This file is unexpected or has already been uploaded. Restart the replacement.")
        upload_id = upload_id or stage_id
        if upload_id in tu.active_uploads:
            raise HTTPException(409, "An upload already uses this identifier.")
        tu.active_uploads[upload_id] = {"folder_id": stage.plan["destination"], "stage_id": stage_id}
        tu.active_upload_tasks[upload_id] = asyncio.current_task()
        current = asyncio.current_task()

        async def watch():
            while True:
                if await request.is_disconnected():
                    current.cancel()
                    return
                await asyncio.sleep(.5)

        watcher = asyncio.create_task(watch())
        ids = []
        # End the read transaction before remote awaits/receipt commits.
        db.rollback()
        try:
            with tempfile.TemporaryDirectory(prefix="clout-replacement-") as temp:
                target = Path(temp) / service.safe_path(path).split("/")[-1]
                size = 0
                with target.open("wb") as stream:
                    while chunk := await file.read(1024 * 1024):
                        size += len(chunk)
                        if size > expected["size"]:
                            raise HTTPException(400, "Uploaded size exceeds the confirmed manifest.")
                        stream.write(chunk)
                if size != expected["size"]:
                    raise HTTPException(400, "Uploaded size does not match the confirmed manifest.")

                def receipt(part_ids):
                    ids[:] = part_ids
                    service.record_receipt(db, stage_id, path, size, ids)

                uploaded = await tu.upload_file_to_telegram(str(target), upload_id, file_name=target.name, on_part=receipt)
                ids[:] = uploaded
                # Persist before verification, so a failed check still has cleanup receipts.
                service.record_receipt(db, stage_id, path, size, ids)
                await service.verify_file(ids, size)
                service.record_receipt(db, stage_id, path, size, ids, verified=True)
                return {"status": "staged", "path": path}
        except (Exception, asyncio.CancelledError) as exc:
            db.rollback()
            if ids:
                service.record_receipt(db, stage_id, path, expected["size"], ids)
            async with bin_lock:
                await service.discard(db, stage_id)
            if isinstance(exc, (asyncio.CancelledError, pyrogram.StopTransmission)):
                raise HTTPException(499, "Replacement cancelled. Original items were preserved.") from None
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(502, "Replacement upload failed. Original items were preserved.") from None
        finally:
            watcher.cancel()
            tu.active_uploads.pop(upload_id, None)
            tu.active_upload_tasks.pop(upload_id, None)


@router.post("/{stage_id}/publish")
async def publish(stage_id: str, db=Depends(get_db)):
    async with stage_lock(stage_id), bin_lock:
        try:
            return service.publish(db, stage_id)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(500, "Replacement could not be saved. Original items were preserved.") from None


@router.delete("/{stage_id}")
async def cancel(stage_id: str, db=Depends(get_db)):
    stage = service.get_stage(db, stage_id, pending=False)
    job = db.get(TransferJob, stage_id) if stage.plan.get("drive") else None
    if job and job.status not in ("completed", "failed", "cancelled"):
        raise HTTPException(409, "Cancel the active Drive transfer before discarding its upload.")
    db.rollback()
    for upload_id, info in list(tu.active_uploads.items()):
        if info.get("stage_id") == stage_id:
            task = tu.active_upload_tasks.get(upload_id)
            if task and not task.done():
                task.cancel()
    async with stage_lock(stage_id), bin_lock:
        return await service.discard(db, stage_id)
