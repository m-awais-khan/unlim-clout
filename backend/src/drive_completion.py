"""Verify worker upload results before atomically replacing catalog entries."""
import asyncio

from fastapi import HTTPException

from . import replacement_service as service
from .bin_service import bin_lock
from .models import TransferJob, UploadStage


async def poll_upload(job_id, db_factory, routes, *, folder=False):
    while True:
        await asyncio.sleep(1)
        try:
            response = routes.requests.get(f"{routes.get_worker_url()}/jobs/{job_id}", timeout=3)
            if response.status_code != 200:
                continue
            info = response.json()
        except Exception:
            # Connectivity retries are separate from a failed catalog publication.
            continue
        with db_factory() as db:
            job, stage = db.get(TransferJob, job_id), db.get(UploadStage, job_id)
            if not job:
                return
            if not stage:
                job.status, job.error_message = "failed", "This unfinished job predates safe replacements. Restart the import; original items were preserved."
                db.commit()
                return
            if stage.status == "published":
                return
            remote_status = info.get("status")
            cancelled = job.status in ("cancelled", "cancelling")
            # Persist every known remote reference before validation or cleanup.
            ids = set()
            for row in stage.receipts:
                ids.update(row["message_ids"])
            for mid in info.get("uploaded_message_ids", []) + info.get("message_ids", []):
                if type(mid) is int and mid > 0:
                    ids.add(mid)
            for row in info.get("manifest", []):
                for mid in row.get("message_ids", []):
                    if type(mid) is int and mid > 0:
                        ids.add(mid)
            stage.receipts = [{"path": "worker-receipts", "size": 0, "message_ids": sorted(ids), "verified": False}]
            job.total_bytes = info.get("total_bytes", job.total_bytes)
            job.transferred_bytes = info.get("transferred_bytes", job.transferred_bytes)
            job.current_part = info.get("completed_files" if folder else "current_part", job.current_part)
            job.total_parts = info.get("total_files" if folder else "total_parts", job.total_parts)
            # Worker completion is not catalog completion. UI must wait for verification.
            if not cancelled:
                job.status = "verifying" if remote_status == "completed" else remote_status or "transferring"
            db.commit()
            if remote_status not in ("completed", "failed", "cancelled"):
                continue
            try:
                if cancelled or remote_status != "completed":
                    raise HTTPException(499 if cancelled or remote_status == "cancelled" else 502,
                                        "Drive upload cancelled." if cancelled else routes.sanitize_transfer_error(info.get("error")))
                files, rows = service.prepare_drive_manifest(stage, info)
                # Accessing an expired ORM stage starts a read transaction.
                # End it before Telegram awaits so cancellation can commit.
                db.rollback()
                verified = []
                for row in rows:
                    await service.verify_file(row["message_ids"], row["size"])
                    verified.append({**row, "verified": True})
                # Keep the complete receipts until all files have verified.
                stage = service.get_stage(db, job_id)
                stage.plan = {**stage.plan, "files": files}
                stage.receipts = verified
                db.commit()
                async with bin_lock:
                    service.publish(db, job_id, job_id=job_id)
            except Exception as exc:
                db.rollback()
                cancelled = cancelled or db.get(TransferJob, job_id).status in ("cancelled", "cancelling")
                detail = exc.detail if isinstance(exc, HTTPException) else "Could not save the verified Drive replacement."
                cleanup_failed = False
                try:
                    async with bin_lock:
                        await service.discard(db, job_id)
                except HTTPException as cleanup:
                    cleanup_failed = True
                    detail += " " + cleanup.detail
                job = db.get(TransferJob, job_id)
                job.status = "cancelled" if (cancelled or getattr(exc, "status_code", None) == 499) and not cleanup_failed else "failed"
                job.error_message = detail + " Original items were preserved."
                if info.get("cleanup_uncertain"):
                    job.status = "failed"
                    job.error_message += " The worker could not confirm every remote receipt; untracked Telegram chunks may remain."
                db.commit()
            return
