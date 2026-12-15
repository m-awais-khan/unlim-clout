"""Replacement failure cases run against BinTests' disposable HTTP API/catalog."""
import asyncio
import json
import subprocess
import sys
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


class ReplacementCases:
    def stage(self, files, *, kind='files', old=None, name=None, destination=None):
        replacements = [{'type': 'folder' if kind == 'folder' else 'file', 'id': old}] if old else []
        return self.ok('POST', '/api/uploads/staged', {
            'kind': kind, 'name': name, 'files': [{'path': p, 'size': n} for p, n in files],
            'destination_folder_id': destination, 'replacements': replacements})['stage_id']

    def stage_file(self, stage_id, path, body=b'new', ids=None, *, failure=None):
        async def fake_upload(target, upload_id, file_name=None, on_part=None):
            if on_part and ids:
                on_part(ids)
            if failure:
                raise failure
            return ids or [202]
        boundary = 'clout-test-boundary'
        data = (f'--{boundary}\r\nContent-Disposition: form-data; name="path"\r\n\r\n{path}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="test.bin"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n').encode() + body + f'\r\n--{boundary}--\r\n'.encode()
        request = urllib.request.Request(self.url + f'/api/uploads/staged/{stage_id}/files', data=data,
                                        headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
        with patch.object(self.tu, 'upload_file_to_telegram', side_effect=fake_upload), patch('src.replacement_service.verify_file', new=AsyncMock()):
            try:
                response = urllib.request.urlopen(request, timeout=5)
            except urllib.error.HTTPError as exc:
                response = exc
            with response:
                return response.status, json.loads(response.read())

    def test_replacement_keeps_original_active_until_atomic_publish_and_can_replay_publish(self):
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.assertEqual(self.stage_file(stage, 'report.txt')[0], 200)
        self.assertEqual([f['id'] for f in self.ok('GET', '/api/folders')['files']], [old])
        self.assertEqual(self.bin_items(), [])
        result = self.ok('POST', f'/api/uploads/staged/{stage}/publish')
        self.assertEqual(self.ok('POST', f'/api/uploads/staged/{stage}/publish'), result)
        self.assertEqual(self.bin_items()[0]['id'], old)
        self.assertEqual(len(self.ok('GET', '/api/folders')['files']), 1)
        self.assertEqual(self.ok('DELETE', f'/api/uploads/staged/{stage}')['status'], 'published')
        self.remote_delete.assert_not_awaited()

    def test_folder_replacement_does_not_publish_a_partial_tree(self):
        old = self.folder('Project')
        original_file = self.file('old.txt', old)
        stage = self.stage([('Project/a.txt', 3), ('Project/nested/b.txt', 3)], kind='folder', name='Project', old=old)
        self.assertEqual(self.stage_file(stage, 'Project/a.txt')[0], 200)
        self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 400)
        self.assertEqual(self.ok('GET', f'/api/folders/{old}')['files'][0]['id'], original_file)
        self.assertEqual(self.stage_file(stage, 'Project/nested/b.txt', ids=[203])[0], 200)
        result = self.ok('POST', f'/api/uploads/staged/{stage}/publish')
        self.assertNotEqual(result['folder_id'], old)
        self.assertEqual(self.bin_items()[0]['id'], old)
        nested = self.ok('GET', f'/api/folders/{result["folder_id"]}')['folders'][0]
        self.assertEqual(self.ok('GET', f'/api/folders/{nested["id"]}')['files'][0]['filename'], 'b.txt')

    def test_replacement_failure_and_cancellation_preserve_original_and_cleanup_receipts(self):
        old = self.file('report.txt')
        for failure in (RuntimeError('part failed'), asyncio.CancelledError()):
            stage = self.stage([('report.txt', 3)], old=old)
            status, _ = self.stage_file(stage, 'report.txt', ids=[202], failure=failure)
            self.assertIn(status, (499, 502))
            self.assertEqual(self.ok('GET', f'/api/uploads/staged/{stage}')['status'], 'cancelled')
            self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)
            self.assertEqual(self.bin_items(), [])
        self.assertEqual(self.remote_delete.await_count, 2)

    def test_failed_cleanup_is_durable_visible_and_can_be_retried(self):
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt', ids=[202])
        self.remote_delete.side_effect = RuntimeError('offline')
        status, result = self.request('DELETE', f'/api/uploads/staged/{stage}')
        self.assertEqual(status, 502)
        self.assertIn(stage, result['detail'])
        self.assertEqual(self.ok('GET', '/api/uploads/staged')[0]['status'], 'cleanup_required')
        with self.database.SessionLocal() as db:
            self.assertEqual(db.get(self.models.UploadStage, stage).receipts[0]['message_ids'], [202])
        self.remote_delete.side_effect = None
        self.ok('DELETE', f'/api/uploads/staged/{stage}')
        self.assertEqual(self.ok('GET', '/api/uploads/staged'), [])
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)

    def test_replacement_part_insert_failure_rolls_back_bin_file_and_all_parts(self):
        from sqlalchemy import event
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt')
        def fail(mapper, connection, row):
            if row.telegram_message_id == 202:
                raise OSError('injected insert failure')
        event.listen(self.models.FilePart, 'before_insert', fail)
        try:
            self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 500)
        finally:
            event.remove(self.models.FilePart, 'before_insert', fail)
        self.assertEqual(self.bin_items(), [])
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.File).count(), 1)
            self.assertEqual(db.query(self.models.FilePart).count(), 1)
        self.ok('DELETE', f'/api/uploads/staged/{stage}')

    def test_replacement_commit_failure_preserves_previous_catalog(self):
        from sqlalchemy.orm import Session
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt')
        with patch.object(Session, 'commit', side_effect=OSError('injected commit failure')):
            self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 500)
        self.assertEqual(self.bin_items(), [])
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)

    def test_replacement_process_crash_before_commit_preserves_original_and_receipts(self):
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt')
        code = '''
import os, sys
from unittest.mock import patch
sys.path.insert(0, 'backend')
with patch('dotenv.load_dotenv'):
    from src.database import SessionLocal
    from src.replacement_service import publish
from sqlalchemy import event
from sqlalchemy.orm import Session
event.listen(Session, 'before_commit', lambda db: os._exit(17))
with SessionLocal() as db:
    publish(db, sys.argv[1])
'''
        child = subprocess.run([sys.executable, '-c', code, stage], timeout=20, capture_output=True)
        self.assertEqual(child.returncode, 17, child.stderr.decode(errors='replace'))
        self.assertEqual(self.bin_items(), [])
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.get(self.models.UploadStage, stage).receipts[0]['message_ids'], [202])
        self.ok('DELETE', f'/api/uploads/staged/{stage}')

    def test_replacement_stays_invisible_to_other_readers_until_commit(self):
        from sqlalchemy import event, text
        from sqlalchemy.orm import Session
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt')
        observed = []
        def inspect(session):
            with self.database.engine.connect() as reader:
                observed.append(reader.execute(text('SELECT id, trashed_at FROM files')).all())
        event.listen(Session, 'before_commit', inspect)
        try:
            self.ok('POST', f'/api/uploads/staged/{stage}/publish')
        finally:
            event.remove(Session, 'before_commit', inspect)
        self.assertEqual(observed, [[(old, None)]])

    def test_destination_rename_during_upload_prevents_publication(self):
        destination = self.folder('Destination')
        old = self.file('report.txt', destination)
        stage = self.stage([('report.txt', 3)], old=old, destination=destination)
        self.stage_file(stage, 'report.txt')
        self.ok('PUT', f'/api/folders/{destination}/rename', {'new_name': 'Changed'})
        self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 409)
        self.assertEqual(self.bin_items(), [])

    def test_unstaged_upload_part_insert_failure_also_rolls_back_file(self):
        from sqlalchemy import event
        from starlette.datastructures import UploadFile
        import io
        def fail(mapper, connection, row):
            raise OSError('injected insert failure')
        request = Mock(is_disconnected=AsyncMock(return_value=False))
        event.listen(self.models.FilePart, 'before_insert', fail)
        try:
            with self.database.SessionLocal() as db, patch.object(self.api, 'upload_file_to_telegram', new=AsyncMock(return_value=[202])), \
                    patch.object(self.api, 'delete_messages_from_telegram', self.remote_delete):
                with self.assertRaises(OSError):
                    asyncio.run(self.api.upload_file(request, UploadFile(filename='upload.txt', file=io.BytesIO(b'new')),
                                                     folder_id=None, upload_id='failing-upload', relative_path=None, db=db))
        finally:
            event.remove(self.models.FilePart, 'before_insert', fail)
        self.assertEqual(self.ok('GET', '/api/folders')['files'], [])

    def test_second_replacement_conflicts_instead_of_overwriting_the_first(self):
        old = self.file('report.txt')
        first = self.stage([('report.txt', 3)], old=old)
        second = self.stage([('report.txt', 3)], old=old)
        self.stage_file(first, 'report.txt', ids=[202])
        self.stage_file(second, 'report.txt', ids=[203])
        self.ok('POST', f'/api/uploads/staged/{first}/publish')
        self.assertEqual(self.request('POST', f'/api/uploads/staged/{second}/publish')[0], 409)
        self.ok('DELETE', f'/api/uploads/staged/{second}')
        self.remote_delete.assert_awaited_once_with([203], strict=True)
        self.assertEqual(len(self.ok('GET', '/api/folders')['files']), 1)

    def test_rename_during_upload_and_new_descendant_both_block_publication(self):
        old = self.folder('Project')
        self.file('old.txt', old)
        stage = self.stage([('Project/new.txt', 3)], kind='folder', name='Project', old=old)
        self.stage_file(stage, 'Project/new.txt')
        added = self.file('added.txt', old)
        self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 409)
        self.assertIn(added, [f['id'] for f in self.ok('GET', f'/api/folders/{old}')['files']])

    def test_unconfirmed_conflict_and_unsafe_manifest_are_rejected(self):
        self.file('report.txt')
        self.assertEqual(self.request('POST', '/api/uploads/staged', {'kind': 'files', 'files': [{'path': 'report.txt', 'size': 3}]})[0], 409)
        for paths in ([('../report.txt', 3)], [('a', 3), ('a/b', 3)], [('a', 3), ('A', 3)]):
            payload = {'kind': 'files', 'files': [{'path': p, 'size': n} for p, n in paths]}
            self.assertEqual(self.request('POST', '/api/uploads/staged', payload)[0], 400)

    def test_incorrect_upload_size_preserves_original(self):
        old = self.file('report.txt')
        stage = self.stage([('report.txt', 9)], old=old)
        self.assertEqual(self.stage_file(stage, 'report.txt')[0], 400)
        self.remote_delete.assert_not_awaited()
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)

    def test_pending_replacement_blocks_restore_and_credential_switch(self):
        from src.settings_manager import save_settings
        from fastapi import HTTPException
        self.file('report.txt')
        backup = self.ok('GET', '/api/settings/export-data')
        stage = self.stage([('report.txt', 3)], old=self.ok('GET', '/api/folders')['files'][0]['id'])
        self.assertEqual(self.request('POST', '/api/settings/import-data', backup)[0], 409)
        with self.assertRaises(HTTPException):
            save_settings({'bot_token': 'different-test-bot'})
        self.ok('DELETE', f'/api/uploads/staged/{stage}')
        self.ok('POST', '/api/settings/import-data', backup)

    def test_verification_checks_each_remote_part_size_and_presence(self):
        from src.replacement_service import verify_file
        from fastapi import HTTPException
        fake = Mock(is_connected=True)
        for sizes in ([4, 2], [4, 1], [4]):
            messages = [Mock(id=i + 201, empty=False, document=Mock(file_size=size)) for i, size in enumerate(sizes)]
            fake.get_messages = AsyncMock(return_value=messages)
            with patch.object(self.tu, 'app', fake), patch.object(self.tu, 'LIMIT_SIZE', 4):
                if sizes == [4, 2]:
                    asyncio.run(verify_file([201, 202], 6))
                else:
                    with self.assertRaises(HTTPException):
                        asyncio.run(verify_file([201, 202], 6))

    def test_cleanup_never_deletes_existing_or_shared_catalog_messages(self):
        old = self.file('report.txt', messages=(101,))
        stage = self.stage([('report.txt', 3)], old=old)
        self.stage_file(stage, 'report.txt', ids=[101])
        self.assertEqual(self.request('POST', f'/api/uploads/staged/{stage}/publish')[0], 409)
        self.ok('DELETE', f'/api/uploads/staged/{stage}')
        self.remote_delete.assert_not_awaited()

    def test_drive_incomplete_manifest_fails_without_hiding_original(self):
        from src.replacement_service import create_stage
        old = self.folder('Drive folder')
        self.file('saved.txt', old)
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='drive-incomplete', job_type='drive_folder_to_telegram', status='transferring', source_name='Drive folder'))
            create_stage(db, None, 'folder', [], name='Drive folder', stage_id='drive-incomplete', drive=True)
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'manifest': [{'rel_path': 'new.txt', 'file_size': 3, 'message_ids': [202]}],
                                      'expected_files': [{'rel_path': 'new.txt', 'file_size': 3}, {'rel_path': 'missing.txt', 'file_size': 3}],
                                      'total_files': 2, 'completed_files': 1, 'total_bytes': 6, 'transferred_bytes': 3}
        with patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_folder_job('drive-incomplete', self.database.SessionLocal))
        self.assertEqual(self.ok('GET', '/api/drive/jobs/drive-incomplete')['status'], 'failed')
        self.assertEqual(self.ok('GET', '/api/folders')['folders'][0]['id'], old)
        self.assertEqual(self.bin_items(), [])
        self.remote_delete.assert_awaited_once_with([202], strict=True)

    def drive_stage(self, job_id='drive-race'):
        from src.replacement_service import create_stage
        old = self.file('drive.txt')
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id=job_id, job_type='drive_to_telegram', status='transferring', source_name='drive.txt'))
            create_stage(db, None, 'files', [], name='drive.txt', stage_id=job_id, drive=True)
            db.commit()
        return old

    def test_drive_cancel_during_verification_preserves_original(self):
        old = self.drive_stage()
        verification_errors = []
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'message_ids': [202], 'total_bytes': 3, 'transferred_bytes': 3}
        async def verify(ids, size):
            try:
                result = self.ok('POST', '/api/drive/jobs/drive-race/cancel')
                self.assertEqual(result['status'], 'cancelling')
            except Exception as exc:
                verification_errors.append(repr(exc))
                raise
        with patch.object(self.drive.requests, 'get', return_value=response), \
                patch.object(self.drive.requests, 'post', return_value=Mock(status_code=200)), \
                patch('src.replacement_service.verify_file', side_effect=verify), \
                patch('src.drive_completion.asyncio', SimpleNamespace(sleep=AsyncMock())):
            # Do not replace global asyncio.sleep: Uvicorn needs it to yield
            # while this verifier makes a real request to the disposable API.
            asyncio.run(self.drive._poll_upload_job('drive-race', self.database.SessionLocal))
        self.assertEqual(verification_errors, [])
        job = self.ok('GET', '/api/drive/jobs/drive-race')
        self.assertEqual(job['status'], 'cancelled', job)
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)
        self.assertEqual(self.bin_items(), [])

    def test_drive_cancel_after_publication_cannot_relabel_committed_success(self):
        self.drive_stage()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'message_ids': [202], 'total_bytes': 3, 'transferred_bytes': 3}
        with patch.object(self.drive.requests, 'get', return_value=response), \
                patch('src.replacement_service.verify_file', new=AsyncMock()), \
                patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_job('drive-race', self.database.SessionLocal))
        result = self.ok('POST', '/api/drive/jobs/drive-race/cancel')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.ok('GET', '/api/drive/jobs/drive-race')['status'], 'completed')

    def test_drive_cancel_cleanup_failure_is_reported_and_keeps_receipts(self):
        old = self.drive_stage()
        with self.database.SessionLocal() as db:
            db.get(self.models.TransferJob, 'drive-race').status = 'cancelling'
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'cancelled', 'uploaded_message_ids': [202]}
        self.remote_delete.side_effect = RuntimeError('offline')
        with patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_job('drive-race', self.database.SessionLocal))
        job = self.ok('GET', '/api/drive/jobs/drive-race')
        self.assertEqual(job['status'], 'failed')
        self.assertIn('cleanup failed', job['error_message'])
        self.assertEqual(self.ok('GET', '/api/uploads/staged')[0]['status'], 'cleanup_required')
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], old)
