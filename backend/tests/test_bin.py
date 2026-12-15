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
from backup_cases import BackupRestoreCases
from replacement_cases import ReplacementCases
from connection_cases import ConnectionCases
from offline_delete_cases import OfflineDeleteCases
from copy_race_cases import CopyRaceCases
from content_cases import ContentCases

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class BinTests(BackupRestoreCases, ReplacementCases, ConnectionCases, OfflineDeleteCases, CopyRaceCases, ContentCases, unittest.TestCase):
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
            for model in (self.models.MissingRemotePart, self.models.UploadStage, self.models.TransferJob, self.models.FilePart, self.models.File, self.models.Folder, self.models.ApplicationSettings):
                db.query(model).delete()
            db.commit()
        self.tu.active_uploads.clear()
        self.tu.active_upload_tasks.clear()
        self.tu.active_downloads.clear()
        self.tu.set_telegram_credentials('', None)
        self.api.connection_status = 'uninitialized'
        self.api.connection_task = None
        self.remote_delete = AsyncMock()
        self.patches = [
            patch.object(self.drive, 'get_worker_url', return_value='http://127.0.0.1:18001'),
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

    def test_managed_token_allows_native_download_and_cors_but_rejects_shutdown(self):
        token = 'synthetic-launch-token'
        self.api.app.state.launch_token = token
        self.addCleanup(setattr, self.api.app.state, 'launch_token', '')
        self.assertEqual(self.request('POST', '/api/system/shutdown')[0], 401)
        self.assertEqual(self.request('GET', '/api/folders?launch_token=' + token)[0], 401)
        request = urllib.request.Request(self.url + '/api/folders', method='OPTIONS', headers={
            'Origin': 'http://127.0.0.1:5273', 'Access-Control-Request-Method': 'GET',
            'Access-Control-Request-Headers': 'X-Unlim-Clout-Token'})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
        prepared = Path(self.temp.name) / 'token-download.txt'
        prepared.write_bytes(b'authenticated download')
        self.tu.active_downloads['token-download'] = {'status': 'ready', 'tmp_path': str(prepared), 'filename': prepared.name}
        with urllib.request.urlopen(self.url + '/api/download/file/token-download?launch_token=' + token, timeout=5) as response:
            self.assertEqual(response.read(), b'authenticated download')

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

    def test_disconnected_bin_delete_explains_connection_and_preserves_item_until_retry(self):
        item = self.file()
        self.trash('file', item)
        disconnected = Mock(is_connected=False, start=AsyncMock(), delete_messages=AsyncMock())
        with patch.object(self.tu, 'delete_messages_from_telegram', self.real_delete_messages), patch.object(self.tu, 'init_client', new=AsyncMock()) as init:
            for client in (None, disconnected):
                with self.subTest(client=client), patch.object(self.tu, 'app', client):
                    status, response = self.request('DELETE', f'/api/bin/file/{item}')
                    self.assertEqual(status, 503)
                    self.assertIn('Connect to Telegram first', response['detail'])
                    self.assertIn('has not been deleted', response['detail'])
                    self.assertEqual(self.bin_items()[0]['id'], item)
                    with self.database.SessionLocal() as db:
                        self.assertEqual(db.query(self.models.FilePart).count(), 1)
            init.assert_not_awaited()
            disconnected.start.assert_not_awaited()
            disconnected.delete_messages.assert_not_awaited()
            connected = self.deletion_client()
            with patch.object(self.tu, 'app', connected):
                self.purge('file', item)
                self.assertEqual(connected.invoke.await_count, 2)
                connected.delete_messages.assert_not_awaited()
                self.assertEqual(self.bin_items(), [])

    def test_disconnected_folder_delete_preserves_whole_tree(self):
        folder = self.folder()
        child = self.folder('child', folder)
        item = self.file(folder=child)
        self.trash('folder', folder)
        with patch.object(self.tu, 'delete_messages_from_telegram', self.real_delete_messages), patch.object(self.tu, 'app', None):
            status, response = self.request('DELETE', f'/api/bin/folder/{folder}')
        self.assertEqual(status, 503)
        self.assertIn('Connect to Telegram first', response['detail'])
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.Folder).count(), 2)
            self.assertIsNotNone(db.get(self.models.File, item))
            self.assertEqual(db.query(self.models.FilePart).count(), 1)

    def test_offline_trash_restore_and_unshared_reference_removal_still_work(self):
        item = self.file()
        copy = self.ok('POST', f'/api/files/{item}/copy')['id']
        with patch.object(self.tu, 'delete_messages_from_telegram', self.real_delete_messages), patch.object(self.tu, 'app', None):
            self.trash('file', item)
            self.restore('file', item)
            self.trash('file', item)
            self.purge('file', item)  # The copy still holds the remote content.
            self.assertEqual(self.ok('GET', '/api/folders')['files'][0]['id'], copy)
            empty = self.folder('empty')
            self.trash('folder', empty)
            self.purge('folder', empty)

    def test_best_effort_cleanup_can_still_start_disconnected_client(self):
        client = Mock(is_connected=False, start=AsyncMock(), delete_messages=AsyncMock())
        with patch.object(self.tu, 'app', client):
            asyncio.run(self.real_delete_messages([101]))
        client.start.assert_awaited_once()
        client.delete_messages.assert_awaited_once()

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

    def test_clipboard_copy_to_folder_and_root_preserves_original_and_parts(self):
        source = self.folder('source')
        destination = self.folder('destination')
        original = self.file('report.txt', source, messages=(501, 502), size=24)
        for target in (destination, None):
            copied = self.ok('POST', f'/api/files/{original}/copy', {'new_folder_id': target})
            self.assertEqual(copied['filename'], 'report.txt')
            self.assertEqual(copied['folder_id'], target)
            with self.database.SessionLocal() as db:
                self.assertEqual(db.get(self.models.File, original).folder_id, source)
                self.assertEqual(db.get(self.models.File, copied['id']).file_size, 24)
                parts = db.query(self.models.FilePart).filter_by(file_id=copied['id']).order_by(self.models.FilePart.part_number).all()
                self.assertEqual([(p.telegram_message_id, p.part_number) for p in parts], [(501, 1), (502, 2)])
        self.remote_delete.assert_not_awaited()

    def test_clipboard_copy_conflicts_and_repeated_pastes_never_overwrite(self):
        original = self.file('report.txt')
        target = self.folder()
        existing = self.file('report.txt', target, messages=(202,))
        for destination in (target, None):
            names = [self.ok('POST', f'/api/files/{original}/copy', {'new_folder_id': destination})['filename'] for _ in range(3)]
            self.assertEqual(names, ['Copy of report.txt', 'Copy (1) of report.txt', 'Copy (2) of report.txt'])
        with self.database.SessionLocal() as db:
            self.assertEqual(db.get(self.models.File, existing).filename, 'report.txt')
            self.assertEqual(db.query(self.models.FilePart).filter_by(file_id=existing).one().telegram_message_id, 202)

    def test_copy_without_body_keeps_legacy_make_copy_behavior(self):
        folder = self.folder()
        original = self.file(folder=folder)
        for name in ('Copy of file.txt', 'Copy (1) of file.txt'):
            copied = self.ok('POST', f'/api/files/{original}/copy')
            self.assertEqual(copied['filename'], name)
            self.assertEqual(copied['folder_id'], folder)

    def test_clipboard_copy_rejects_missing_or_binned_destination_and_source(self):
        original = self.file()
        folder = self.folder()
        self.trash('folder', folder)
        for destination in (folder, 999999):
            self.assertEqual(self.request('POST', f'/api/files/{original}/copy', {'new_folder_id': destination})[0], 404)
        self.trash('file', original)
        self.assertEqual(self.request('POST', f'/api/files/{original}/copy', {'new_folder_id': None})[0], 404)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.File).count(), 1)

    def test_copy_parts_failure_rolls_back_entire_copy(self):
        from sqlalchemy import event
        original = self.file()
        def fail_insert(*args):
            raise RuntimeError('Simulated part insert failure')
        event.listen(self.models.FilePart, 'before_insert', fail_insert)
        try:
            with self.database.SessionLocal() as db:
                with self.assertRaisesRegex(RuntimeError, 'Simulated part insert failure'):
                    self.api._copy_file(original, None, db)
        finally:
            event.remove(self.models.FilePart, 'before_insert', fail_insert)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.File).count(), 1)
            self.assertEqual(db.query(self.models.FilePart).count(), 1)

    def test_concurrent_copy_requests_get_unique_names(self):
        from concurrent.futures import ThreadPoolExecutor
        original = self.file()
        with ThreadPoolExecutor(max_workers=4) as pool:
            copies = list(pool.map(lambda _: self.ok('POST', f'/api/files/{original}/copy', {'new_folder_id': None}), range(4)))
        self.assertEqual(len({copy['filename'] for copy in copies}), 4)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.FilePart).count(), 5)

    def test_clipboard_copy_to_folder_survives_original_purge(self):
        original = self.file()
        destination = self.folder()
        copied = self.ok('POST', f'/api/files/{original}/copy', {'new_folder_id': destination})
        self.trash('file', original)
        self.purge('file', original)
        self.remote_delete.assert_not_awaited()
        self.assertEqual(self.ok('GET', f'/api/folders/{destination}')['files'][0]['id'], copied['id'])

    def test_folder_copy_preserves_nested_files_empty_folders_and_parts(self):
        source = self.folder('Project')
        nested = self.folder('nested', source)
        empty = self.folder('empty', nested)
        self.file('readme.txt', source, (601,), 5)
        self.file('movie.bin', nested, (602, 603), 24)
        target = self.folder('Target')
        copied = self.ok('POST', f'/api/folders/{source}/copy', {'new_folder_id': target})
        self.assertEqual((copied['name'], copied['parent_id']), ('Project', target))
        root_contents = self.ok('GET', f'/api/folders/{copied["id"]}')
        self.assertEqual([file['filename'] for file in root_contents['files']], ['readme.txt'])
        copied_nested = root_contents['folders'][0]
        self.assertEqual(copied_nested['name'], 'nested')
        nested_contents = self.ok('GET', f'/api/folders/{copied_nested["id"]}')
        self.assertEqual(nested_contents['folders'][0]['name'], 'empty')
        self.assertNotEqual(nested_contents['folders'][0]['id'], empty)
        movie = nested_contents['files'][0]
        self.assertEqual((movie['filename'], movie['file_size']), ('movie.bin', 24))
        with self.database.SessionLocal() as db:
            parts = db.query(self.models.FilePart).filter_by(file_id=movie['id']).order_by(self.models.FilePart.part_number).all()
            self.assertEqual([(p.telegram_message_id, p.part_number) for p in parts], [(602, 1), (603, 2)])
            self.assertIsNone(db.get(self.models.Folder, source).parent_id)
            self.assertEqual(db.query(self.models.File).count(), 4)
        self.remote_delete.assert_not_awaited()

    def test_folder_copy_excludes_binned_files_and_whole_binned_subtrees(self):
        source = self.folder('Project')
        active = self.folder('active', source)
        hidden = self.folder('hidden', source)
        deeper = self.folder('deeper', hidden)
        self.file('keep', active)
        removed = self.file('removed', source)
        self.file('hidden-file', deeper)
        self.trash('file', removed)
        self.trash('folder', hidden)
        copied = self.ok('POST', f'/api/folders/{source}/copy')
        contents = self.ok('GET', f'/api/folders/{copied["id"]}')
        self.assertEqual(contents['files'], [])
        self.assertEqual([folder['name'] for folder in contents['folders']], ['active'])
        self.assertEqual([row['filename'] for row in self.ok('GET', f'/api/folders/{contents["folders"][0]["id"]}')['files']], ['keep'])
        self.assertEqual({row['id'] for row in self.bin_items()}, {removed, hidden})

    def test_empty_folder_copy_naming_root_destination_and_legacy_action(self):
        parent = self.folder('parent')
        source = self.folder('Project', parent)
        existing = self.folder('Project')
        for expected in ('Copy of Project', 'Copy (1) of Project', 'Copy (2) of Project'):
            copied = self.ok('POST', f'/api/folders/{source}/copy', {'new_folder_id': None})
            self.assertEqual(copied['name'], expected)
            self.assertIsNone(copied['parent_id'])
        same_parent = self.ok('POST', f'/api/folders/{source}/copy')
        self.assertEqual((same_parent['name'], same_parent['parent_id']), ('Copy of Project', parent))
        same_again = self.ok('POST', f'/api/folders/{source}/copy', {'new_folder_id': parent})
        self.assertEqual(same_again['name'], 'Copy (1) of Project')
        with self.database.SessionLocal() as db:
            self.assertEqual(db.get(self.models.Folder, existing).name, 'Project')

    def test_folder_copy_rejects_self_descendant_missing_and_binned_targets(self):
        source = self.folder('source')
        child = self.folder('child', source)
        grandchild = self.folder('grandchild', child)
        hidden = self.folder('hidden')
        self.trash('folder', hidden)
        for target, status in ((source, 400), (child, 400), (grandchild, 400), (hidden, 404), (999999, 404)):
            self.assertEqual(self.request('POST', f'/api/folders/{source}/copy', {'new_folder_id': target})[0], status)
        self.assertEqual(self.request('POST', f'/api/folders/{hidden}/copy')[0], 404)
        self.assertEqual(self.request('POST', '/api/folders/999999/copy')[0], 404)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.Folder).count(), 4)

    def test_folder_copy_ignores_binned_name_conflict(self):
        source = self.folder('Project')
        target = self.folder('target')
        hidden = self.folder('Project', target)
        self.trash('folder', hidden)
        copied = self.ok('POST', f'/api/folders/{source}/copy', {'new_folder_id': target})
        self.assertEqual(copied['name'], 'Project')
        self.assertNotEqual(copied['id'], hidden)

    def test_folder_copy_failure_rolls_back_all_folders_files_and_parts(self):
        from sqlalchemy import event
        source = self.folder('Project')
        child = self.folder('child', source)
        self.file('first', source, (701,))
        self.file('fail-later', child, (702,))
        def fail_later(mapper, connection, part):
            if part.telegram_message_id == 702:
                raise RuntimeError('Simulated nested part failure')
        event.listen(self.models.FilePart, 'before_insert', fail_later)
        try:
            with self.database.SessionLocal() as db:
                with self.assertRaisesRegex(RuntimeError, 'Simulated nested part failure'):
                    self.api.copy_service.copy_folder(db, source, None, make_copy=True)
                # The service explicitly rolls back, leaving this session usable.
                self.assertEqual(db.query(self.models.Folder).count(), 2)
                self.assertEqual(db.query(self.models.File).count(), 2)
                self.assertEqual(db.query(self.models.FilePart).count(), 2)
        finally:
            event.remove(self.models.FilePart, 'before_insert', fail_later)
        self.remote_delete.assert_not_awaited()

    def test_folder_copy_shares_content_safely_until_last_tree_is_purged(self):
        source = self.folder('Project')
        child = self.folder('child', source)
        self.file('data', child, (801, 802))
        copied = self.ok('POST', f'/api/folders/{source}/copy')
        self.trash('folder', copied['id'])
        self.purge('folder', copied['id'])
        self.remote_delete.assert_not_awaited()
        copied_again = self.ok('POST', f'/api/folders/{source}/copy')
        self.trash('folder', source)
        self.trash('folder', copied_again['id'])
        self.purge('folder', source)
        self.remote_delete.assert_not_awaited()
        self.restore('folder', copied_again['id'])
        self.assertEqual(len(self.ok('GET', f'/api/folders/{copied_again["id"]}')['folders']), 1)
        self.trash('folder', copied_again['id'])
        self.purge('folder', copied_again['id'])
        self.remote_delete.assert_awaited_once_with([801, 802], strict=True)

    def test_folder_copy_rejects_corrupt_cycle_without_writing(self):
        source = self.folder('Project')
        child = self.folder('child', source)
        with self.database.SessionLocal() as db:
            db.get(self.models.Folder, source).parent_id = child
            db.commit()
        self.assertEqual(self.request('POST', f'/api/folders/{source}/copy', {'new_folder_id': None})[0], 409)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.Folder).count(), 2)

    def test_folder_copy_handles_deep_hierarchy(self):
        source = self.folder('Project')
        with self.database.SessionLocal() as db:
            parent_id = source
            for index in range(70):
                folder = self.models.Folder(name=f'level-{index}', parent_id=parent_id)
                db.add(folder)
                db.flush()
                parent_id = folder.id
            db.commit()
        self.file('leaf', parent_id)
        copied = self.ok('POST', f'/api/folders/{source}/copy')
        with self.database.SessionLocal() as db:
            copied_ids = self.bin.subtree(db, copied['id'])
            self.assertEqual(len(copied_ids), 71)
            self.assertEqual(db.query(self.models.File).filter(self.models.File.folder_id.in_(copied_ids)).count(), 1)

    def test_concurrent_folder_copies_have_unique_names_and_complete_trees(self):
        from concurrent.futures import ThreadPoolExecutor
        source = self.folder('Project')
        self.file(folder=source)
        with ThreadPoolExecutor(max_workers=3) as pool:
            copies = list(pool.map(lambda _: self.ok('POST', f'/api/folders/{source}/copy'), range(3)))
        self.assertEqual({copy['name'] for copy in copies}, {'Copy of Project', 'Copy (1) of Project', 'Copy (2) of Project'})
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.FilePart).count(), 4)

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
        async def fake_download(message_ids, output_path, *, download_id, total_size):
            self.assertEqual(message_ids, [301, 302])
            Path(output_path).write_bytes(b'restored')
            self.tu.active_downloads[download_id]['status'] = 'ready'
        with patch.object(self.api.content_service, 'download_content', side_effect=fake_download):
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
            from src.replacement_service import create_stage
            create_stage(db, None, 'files', [], name='drive.txt', stage_id='drive', drive=True)
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'message_ids': [103], 'total_bytes': 3, 'transferred_bytes': 3}
        with patch('src.replacement_service.verify_file', new=AsyncMock()), patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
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
            from src.replacement_service import create_stage
            create_stage(db, None, 'folder', [], name='Drive folder', stage_id='drive-folder', drive=True)
            db.commit()
        response = Mock(status_code=200)
        response.json.return_value = {'status': 'completed', 'manifest': [{'filename': 'saved.txt', 'rel_path': 'nested/saved.txt', 'file_size': 5, 'message_ids': [205]}],
                                      'total_files': 1, 'completed_files': 1, 'total_bytes': 5, 'transferred_bytes': 5,
                                      'expected_files': [{'rel_path': 'nested/saved.txt', 'file_size': 5}]}
        with patch('src.replacement_service.verify_file', new=AsyncMock()), patch.object(self.drive.requests, 'get', return_value=response), patch.object(self.drive.asyncio, 'sleep', new=AsyncMock()):
            asyncio.run(self.drive._poll_upload_folder_job('drive-folder', self.database.SessionLocal))
        folders = self.ok('GET', '/api/folders')['folders']
        self.assertEqual(len(folders), 1)
        self.assertNotEqual(folders[0]['id'], old_folder)
        nested = self.ok('GET', f'/api/folders/{folders[0]["id"]}')['folders'][0]
        self.assertEqual(self.ok('GET', f'/api/folders/{nested["id"]}')['files'][0]['filename'], 'saved.txt')
        self.assertEqual(self.bin_items()[0]['id'], old_folder)

    def test_strict_telegram_delete_reports_errors_without_changing_cleanup_default(self):
        fake = self.deletion_client(AsyncMock(side_effect=[None, RuntimeError('delete failed')]))
        fake.delete_messages = AsyncMock(side_effect=RuntimeError('delete failed'))
        with patch.object(self.tu, 'app', fake):
            with self.assertRaises(self.tu.TelegramDeletionUncertainError):
                asyncio.run(self.real_delete_messages([1], strict=True))
        with patch.object(self.tu, 'app', fake):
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
