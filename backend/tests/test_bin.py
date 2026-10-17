"""Regression tests using disposable SQLite and mocked external services.

Run from the repository root:
  backend/.venv/Scripts/python.exe -m unittest discover -s backend/tests -v
No Telegram credentials, real catalog, Docker, or network services are used.
"""
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class BinTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='clout-bin-tests-')
        cls.env = patch.dict(os.environ, {'UNLIM_CLOUT_DATA_DIR': cls.temp.name, 'BOT_TOKEN': '', 'TARGET_CHAT_ID': ''})
        cls.env.start()
        # Do not load the developer's .env or existing application settings.
        with patch('dotenv.load_dotenv'):
            from src import main, database, models, bin_service, drive_routes, telegram_utils
        cls.api, cls.database, cls.models = main, database, models
        cls.bin, cls.drive, cls.tu = bin_service, drive_routes, telegram_utils
        cls.real_delete_messages = staticmethod(telegram_utils.delete_messages_from_telegram)
        assert Path(database.DB_PATH).parent == Path(cls.temp.name)
        cls.tu.BOT_TOKEN, cls.tu.TARGET_CHAT_ID = '', None
        import uvicorn
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        cls.url = f'http://127.0.0.1:{sock.getsockname()[1]}'
        cls.server = uvicorn.Server(uvicorn.Config(main.app, log_level='error', access_log=False))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={'sockets': [sock]}, daemon=True)
        cls.thread.start()
        for _ in range(100):
            if cls.server.started:
                break
            time.sleep(.05)
        if not cls.server.started:
            raise RuntimeError('Disposable test server did not start')

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(5)
        cls.database.engine.dispose()
        cls.env.stop()
        cls.temp.cleanup()

    def setUp(self):
        with self.database.SessionLocal() as db:
            for model in (self.models.TransferJob, self.models.FilePart, self.models.File, self.models.Folder):
                db.query(model).delete()
            db.commit()
        self.tu.active_uploads.clear()
        self.tu.active_upload_tasks.clear()
        self.tu.active_downloads.clear()
        self.remote_delete = AsyncMock()
        self.patches = [
            patch.object(self.tu, 'delete_messages_from_telegram', self.remote_delete),
            patch.object(self.drive.requests, 'get', side_effect=AssertionError('Unexpected external HTTP GET')),
            patch.object(self.drive.requests, 'post', side_effect=AssertionError('Unexpected external HTTP POST')),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={'Content-Type': 'application/json'})
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None

    def ok(self, method, path, body=None):
        status, result = self.request(method, path, body)
        self.assertEqual(status, 200, result)
        return result

    def folder(self, name='folder', parent=None):
        return self.ok('POST', '/api/folders', {'name': name, 'parent_id': parent})['id']

    def file(self, name='file.txt', folder=None, messages=(101,), size=12):
        with self.database.SessionLocal() as db:
            item = self.models.File(filename=name, folder_id=folder, file_size=size)
            db.add(item)
            db.flush()
            for part, message in enumerate(messages, 1):
                db.add(self.models.FilePart(file_id=item.id, telegram_message_id=message, part_number=part))
            db.commit()
            return item.id

    def bin_items(self):
        return self.ok('GET', '/api/bin')['items']

    def trash(self, kind, item_id):
        return self.ok('DELETE', f'/api/{kind}s/{item_id}')

    def restore(self, kind, item_id):
        return self.ok('POST', f'/api/bin/{kind}/{item_id}/restore')

    def purge(self, kind, item_id):
        return self.ok('DELETE', f'/api/bin/{kind}/{item_id}')

    def test_file_trash_is_offline_reversible_and_preserves_parts_storage(self):
        item = self.file()
        self.trash('file', item)
        self.assertEqual(self.ok('GET', '/api/folders')['files'], [])
        self.assertEqual(self.ok('GET', '/api/storage')['used_bytes'], 12)
        self.assertEqual(self.bin_items()[0]['id'], item)
        self.remote_delete.assert_not_awaited()
        self.restore('file', item)
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], item)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.FilePart).count(), 1)
        self.assertEqual(self.bin_items(), [])

    def test_folder_restore_retains_hierarchy_and_previously_binned_items(self):
        root = self.folder('root')
        child = self.folder('child', root)
        active = self.file('active', child)
        earlier = self.file('earlier', child, (102,))
        self.trash('file', earlier)
        self.trash('folder', root)
        self.assertEqual({(r['type'], r['id']) for r in self.bin_items()}, {('folder', root), ('file', earlier)})
        self.assertEqual(self.ok('GET', '/api/all-folders'), [])
        self.assertEqual(self.request('GET', f'/api/folders/{child}')[0], 404)
        self.restore('folder', root)
        self.assertEqual([r['id'] for r in self.ok('GET', f'/api/folders/{child}')['files']], [active])
        self.assertEqual([r['id'] for r in self.bin_items()], [earlier])
        self.restore('file', earlier)
        self.assertEqual(len(self.ok('GET', f'/api/folders/{child}')['files']), 2)

    def test_previously_binned_child_folder_keeps_its_batch(self):
        root = self.folder('root')
        child = self.folder('child', root)
        self.file(folder=child)
        self.trash('folder', child)
        self.trash('folder', root)
        self.restore('folder', root)
        self.assertEqual(self.ok('GET', f'/api/folders/{root}')['folders'], [])
        self.restore('folder', child)
        self.assertEqual(len(self.ok('GET', f'/api/folders/{child}')['files']), 1)

    def test_restore_uses_root_when_original_parent_is_in_bin(self):
        parent = self.folder()
        item = self.file(folder=parent)
        self.trash('file', item)
        self.trash('folder', parent)
        result = self.restore('file', item)
        self.assertTrue(result['restored_to_root'])
        self.purge('folder', parent)
        self.remote_delete.assert_not_awaited()
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], item)

    def test_restore_conflict_changes_nothing(self):
        original = self.file()
        self.trash('file', original)
        replacement = self.file(messages=(102,))
        self.assertEqual(self.request('POST', f'/api/bin/file/{original}/restore')[0], 409)
        self.assertEqual(self.bin_items()[0]['id'], original)
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], replacement)
        self.ok('PUT', f'/api/files/{replacement}/rename', {'new_name': 'replacement.txt'})
        self.restore('file', original)

    def test_folder_restore_conflict_keeps_entire_subtree_in_bin(self):
        original = self.folder()
        self.file(folder=original)
        self.trash('folder', original)
        replacement = self.folder()
        self.assertEqual(self.request('POST', f'/api/bin/folder/{original}/restore')[0], 409)
        self.assertEqual(self.request('GET', f'/api/folders/{original}')[0], 404)
        self.assertEqual(self.ok('GET', '/api/all-folders')[0]['id'], replacement)

    def test_permanent_delete_is_explicit_and_rejects_active_items(self):
        item = self.file(messages=(101, 102))
        self.assertEqual(self.request('DELETE', f'/api/bin/file/{item}')[0], 404)
        self.trash('file', item)
        self.purge('file', item)
        self.remote_delete.assert_awaited_once_with([101, 102], strict=True)
        self.assertEqual(self.bin_items(), [])
        self.assertEqual(self.ok('GET', '/api/storage')['used_bytes'], 0)

    def test_remote_failure_keeps_catalog_for_retry(self):
        item = self.file()
        self.trash('file', item)
        self.remote_delete.side_effect = RuntimeError('offline')
        self.assertEqual(self.request('DELETE', f'/api/bin/file/{item}')[0], 502)
        self.assertEqual(self.bin_items()[0]['id'], item)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.FilePart).count(), 1)
        self.remote_delete.side_effect = None
        self.purge('file', item)

    def test_active_copy_survives_original_permanent_delete(self):
        original = self.file()
        copy = self.ok('POST', f'/api/files/{original}/copy')['id']
        self.trash('file', original)
        self.purge('file', original)
        self.remote_delete.assert_not_awaited()
        self.trash('file', copy)
        self.purge('file', copy)
        self.remote_delete.assert_awaited_once_with([101], strict=True)

    def test_binned_copy_also_protects_shared_content(self):
        first = self.file('first')
        second = self.file('second')
        self.trash('file', first)
        self.trash('file', second)
        self.purge('file', first)
        self.remote_delete.assert_not_awaited()
        self.restore('file', second)
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], second)

    def test_folder_purge_includes_previously_binned_children_and_deduplicates_messages(self):
        root = self.folder()
        child = self.folder('child', root)
        first = self.file('first', child)
        self.file('second', child)
        self.trash('file', first)
        self.trash('folder', root)
        self.purge('folder', root)
        self.remote_delete.assert_awaited_once_with([101], strict=True)
        with self.database.SessionLocal() as db:
            for model in (self.models.FilePart, self.models.File, self.models.Folder):
                self.assertEqual(db.query(model).count(), 0)

    def test_empty_folder_can_be_permanently_deleted_offline(self):
        folder = self.folder()
        self.trash('folder', folder)
        self.purge('folder', folder)
        self.remote_delete.assert_not_awaited()

    def test_descendants_cannot_be_restored_or_purged_outside_parent_batch(self):
        parent = self.folder()
        item = self.file(folder=parent)
        self.trash('folder', parent)
        self.assertEqual(self.request('POST', f'/api/bin/file/{item}/restore')[0], 409)
        self.assertEqual(self.request('DELETE', f'/api/bin/file/{item}')[0], 409)

    def test_delete_is_idempotent_and_restore_is_not_repeated(self):
        item = self.file()
        self.trash('file', item)
        before = self.bin_items()
        self.trash('file', item)
        self.assertEqual(self.bin_items(), before)
        self.restore('file', item)
        self.assertEqual(self.request('POST', f'/api/bin/file/{item}/restore')[0], 404)

    def test_binned_items_cannot_be_renamed_copied_moved_downloaded_or_exported(self):
        folder = self.folder()
        item = self.file(folder=folder)
        self.trash('folder', folder)
        checks = [
            ('PUT', f'/api/files/{item}/rename', {'new_name': 'x'}),
            ('POST', f'/api/files/{item}/copy', None),
            ('PUT', f'/api/files/{item}/move', {'new_folder_id': None}),
            ('POST', f'/api/download/start/{item}', None),
            ('GET', f'/api/download/{item}', None),
            ('PUT', f'/api/folders/{folder}/rename', {'new_name': 'x'}),
            ('PUT', f'/api/folders/{folder}/move', {'new_folder_id': None}),
        ]
        for method, path, body in checks:
            with self.subTest(path=path):
                self.assertEqual(self.request(method, path, body)[0], 404)
        with patch.object(self.drive, 'load_settings', return_value={'drive_enabled': True}):
            self.assertEqual(self.request('POST', f'/api/drive/export/{item}', {})[0], 404)

    def test_cannot_create_move_or_import_into_binned_folder(self):
        folder = self.folder()
        item = self.file()
        active_folder = self.folder('active')
        self.trash('folder', folder)
        checks = [
            ('POST', '/api/folders', {'name': 'child', 'parent_id': folder}),
            ('PUT', f'/api/files/{item}/move', {'new_folder_id': folder}),
            ('PUT', f'/api/folders/{active_folder}/move', {'new_folder_id': folder}),
            ('POST', '/api/drive/upload', {'drive_file_path': 'a', 'destination_folder_id': folder}),
            ('POST', '/api/drive/import-folder', {'drive_folder_path': 'a', 'destination_folder_id': folder}),
        ]
        for method, path, body in checks:
            with self.subTest(path=path):
                self.assertEqual(self.request(method, path, body)[0], 404)

    def test_active_rename_move_copy_and_same_name_as_bin_still_work(self):
        folder = self.folder()
        old = self.file('same', folder)
        self.trash('file', old)
        active = self.file('new')
        self.ok('PUT', f'/api/files/{active}/rename', {'new_name': 'same'})
        self.ok('PUT', f'/api/files/{active}/move', {'new_folder_id': folder})
        copied = self.ok('POST', f'/api/files/{active}/copy')['id']
        self.assertEqual({f['id'] for f in self.ok('GET', f'/api/folders/{folder}')['files']}, {active, copied})
        self.assertEqual([f['id'] for f in self.bin_items()], [old])

    def test_active_local_transfer_blocks_trash(self):
        folder = self.folder()
        item = self.file(folder=folder)
        self.tu.active_uploads['up'] = {'folder_id': folder}
        self.assertEqual(self.request('DELETE', f'/api/folders/{folder}')[0], 409)
        self.tu.active_uploads.clear()
        self.tu.active_downloads['dl'] = {'file_id': item, 'status': 'downloading'}
        self.assertEqual(self.request('DELETE', f'/api/files/{item}')[0], 409)
        self.tu.active_downloads.clear()
        self.trash('folder', folder)

    def test_drive_transfer_blocks_trash_and_terminal_job_does_not(self):
        folder = self.folder()
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='job', job_type='drive_to_telegram', source_name='a', destination_folder_id=folder, status='transferring'))
            db.commit()
        self.assertEqual(self.request('DELETE', f'/api/folders/{folder}')[0], 409)
        with self.database.SessionLocal() as db:
            db.get(self.models.TransferJob, 'job').status = 'completed'
            db.commit()
        self.trash('folder', folder)
        self.purge('folder', folder)
        with self.database.SessionLocal() as db:
            self.assertIsNone(db.get(self.models.TransferJob, 'job').destination_folder_id)

    def test_prepared_download_does_not_block_bin_after_remote_transfer_finishes(self):
        item = self.file()
        self.tu.active_downloads['ready'] = {'file_id': item, 'status': 'ready'}
        self.trash('file', item)
        self.purge('file', item)
        self.assertIn('ready', self.tu.active_downloads)

    def test_backup_round_trip_preserves_bin_and_independent_child_deletions(self):
        root = self.folder()
        item = self.file(folder=root)
        self.trash('file', item)
        self.trash('folder', root)
        backup = self.ok('GET', '/api/settings/export-data')
        self.assertEqual(backup['version'], '1.1')
        self.restore('folder', root)
        self.ok('POST', '/api/settings/import-data', backup)
        self.assertEqual(len(self.bin_items()), 2)
        self.restore('folder', root)
        self.assertEqual(len(self.bin_items()), 1)
        self.restore('file', item)

    def test_old_backup_without_bin_fields_still_restores(self):
        item = self.file()
        backup = self.ok('GET', '/api/settings/export-data')
        backup['version'] = '1.0'
        for kind in ('folders', 'files'):
            for row in backup['database'][kind]:
                row.pop('trashed_at')
                row.pop('trash_batch_id')
        backup['checksum'] = hashlib.sha256(json.dumps(backup['database'], sort_keys=True).encode()).hexdigest()
        self.trash('file', item)
        self.ok('POST', '/api/settings/import-data', backup)
        self.assertEqual(self.bin_items(), [])
        self.assertEqual(len(self.ok('GET', '/api/folders')['files']), 1)

    def test_invalid_bin_metadata_backup_is_rejected_before_deleting_catalog(self):
        item = self.file()
        backup = self.ok('GET', '/api/settings/export-data')
        backup['database']['files'][0]['trashed_at'] = 'not-a-date'
        backup.pop('checksum')
        self.assertEqual(self.request('POST', '/api/settings/import-data', backup)[0], 400)
        self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], item)

    def test_existing_schema_upgrade_preserves_data_and_is_repeatable(self):
        from sqlalchemy import create_engine, text, inspect
        engine = create_engine('sqlite://')
        try:
            with engine.begin() as connection:
                connection.execute(text('CREATE TABLE folders (id INTEGER PRIMARY KEY, name VARCHAR NOT NULL, parent_id INTEGER, created_at DATETIME)'))
                connection.execute(text('CREATE TABLE files (id INTEGER PRIMARY KEY, filename VARCHAR NOT NULL, folder_id INTEGER, file_size INTEGER NOT NULL, created_at DATETIME)'))
                connection.execute(text("INSERT INTO folders (id, name) VALUES (7, 'existing')"))
                connection.execute(text("INSERT INTO files (id, filename, folder_id, file_size) VALUES (8, 'saved.txt', 7, 42)"))
            self.database.init_db(engine)
            self.database.init_db(engine)
            with engine.connect() as connection:
                self.assertEqual(connection.execute(text('SELECT filename, file_size, trashed_at, trash_batch_id FROM files')).one(), ('saved.txt', 42, None, None))
                self.assertIn('trashed_at', {c['name'] for c in inspect(connection).get_columns('folders')})
        finally:
            engine.dispose()

    def test_active_upload_ignores_same_name_bin_entry_and_restores_content(self):
        old = self.file('upload.txt')
        self.trash('file', old)
        upload = AsyncMock(return_value=[202])
        from starlette.datastructures import UploadFile
        request = Mock()
        request.is_disconnected = AsyncMock(return_value=False)
        with self.database.SessionLocal() as db, patch.object(self.api, 'upload_file_to_telegram', upload):
            result = asyncio.run(self.api.upload_file(request, UploadFile(filename='upload.txt', file=io.BytesIO(b'new')), folder_id=None, upload_id='test-upload', relative_path=None, db=db))
        self.assertNotEqual(result['id'], old)
        self.assertNotIn('test-upload', self.tu.active_uploads)
        self.assertEqual(self.bin_items()[0]['id'], old)

    def test_duplicate_upload_cleans_transfer_guard(self):
        self.file('duplicate.txt')
        from starlette.datastructures import UploadFile
        from fastapi import HTTPException
        request = Mock()
        request.is_disconnected = AsyncMock(return_value=False)
        with self.database.SessionLocal() as db:
            with self.assertRaises(HTTPException):
                asyncio.run(self.api.upload_file(request, UploadFile(filename='duplicate.txt', file=io.BytesIO(b'x')), folder_id=None, upload_id='duplicate', relative_path=None, db=db))
        self.assertNotIn('duplicate', self.tu.active_uploads)
        self.assertNotIn('duplicate', self.tu.active_upload_tasks)

    def test_download_after_restore_has_original_parts(self):
        item = self.file(messages=(301, 302))
        self.trash('file', item)
        self.restore('file', item)
        async def fake_download(**kwargs):
            self.assertEqual(kwargs['message_ids'], [301, 302])
            Path(kwargs['output_path']).write_bytes(b'restored')
            self.tu.active_downloads[kwargs['download_id']]['status'] = 'ready'
        with patch.object(self.api, 'download_file_from_telegram', side_effect=fake_download):
            started = self.ok('POST', f'/api/download/start/{item}')
            download_id = started['download_id']
            for _ in range(30):
                if self.ok('GET', f'/api/download/progress/{download_id}')['status'] == 'ready':
                    break
                time.sleep(.02)
            with urllib.request.urlopen(self.url + f'/api/download/file/{download_id}', timeout=5) as response:
                self.assertEqual(response.read(), b'restored')

    def test_drive_file_completion_preserves_active_and_already_binned_versions(self):
        old = self.file('drive.txt', messages=(101,))
        self.trash('file', old)
        previous = self.file('drive.txt', messages=(102,))
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='drive', job_type='drive_to_telegram', status='transferring', source_name='drive.txt'))
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'message_ids': [103], 'total_bytes': 3}
        with patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_job('drive', self.database.SessionLocal))
        self.assertEqual({r['id'] for r in self.bin_items()}, {old, previous})
        active = self.ok('GET', '/api/folders')['files']
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['filename'], 'drive.txt')
        self.remote_delete.assert_not_awaited()

    def test_drive_folder_completion_does_not_reuse_binned_folders(self):
        old_folder = self.folder('Drive folder')
        self.file('saved.txt', old_folder)
        self.trash('folder', old_folder)
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='drive-folder', job_type='drive_folder_to_telegram', status='transferring', source_name='Drive folder'))
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'manifest': [{'filename': 'saved.txt', 'rel_path': 'nested/saved.txt', 'file_size': 5, 'message_ids': [205]}]}
        with patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_folder_job('drive-folder', self.database.SessionLocal))
        folders = self.ok('GET', '/api/folders')['folders']
        self.assertEqual(len(folders), 1)
        self.assertNotEqual(folders[0]['id'], old_folder)
        nested = self.ok('GET', f'/api/folders/{folders[0]["id"]}')['folders'][0]
        self.assertEqual(self.ok('GET', f'/api/folders/{nested["id"]}')['files'][0]['filename'], 'saved.txt')
        self.assertEqual(self.bin_items()[0]['id'], old_folder)

    def test_strict_telegram_delete_reports_errors_without_changing_cleanup_default(self):
        fake = Mock(is_connected=True)
        fake.delete_messages = AsyncMock(side_effect=RuntimeError('delete failed'))
        with patch.object(self.tu, 'app', fake):
            with self.assertRaises(RuntimeError):
                asyncio.run(self.real_delete_messages([1], strict=True))
            asyncio.run(self.real_delete_messages([1]))

    def test_purge_clears_transfer_references_with_foreign_keys_enabled(self):
        from sqlalchemy import create_engine, event
        from sqlalchemy.orm import sessionmaker
        engine = create_engine('sqlite://')
        @event.listens_for(engine, 'connect')
        def enable_foreign_keys(connection, _record):
            connection.execute('PRAGMA foreign_keys=ON')
        self.database.init_db(engine)
        try:
            with sessionmaker(bind=engine, autoflush=False)() as db:
                root = self.models.Folder(name='root')
                db.add(root)
                db.flush()
                child = self.models.Folder(name='child', parent_id=root.id)
                db.add(child)
                db.flush()
                item = self.models.File(filename='a', folder_id=child.id, file_size=1)
                db.add(item)
                db.flush()
                db.add(self.models.FilePart(file_id=item.id, telegram_message_id=909, part_number=1))
                db.add(self.models.TransferJob(id='history', job_type='telegram_to_drive', source_name='a', status='completed', file_id=item.id, destination_folder_id=child.id))
                db.commit()
                self.bin.move_to_bin(db, 'folder', root.id)
                asyncio.run(self.bin.permanently_delete(db, 'folder', root.id))
                db.expire_all()
                self.assertEqual(db.query(self.models.Folder).count(), 0)
                self.assertIsNone(db.get(self.models.TransferJob, 'history').file_id)
        finally:
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
