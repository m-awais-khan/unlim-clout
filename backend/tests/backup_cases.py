"""Atomic restore cases using BinTests' isolated HTTP server and temporary DB."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy import event


class BackupRestoreCases:
    def archive(self):
        return {
            'app': 'unlim-clout', 'version': '1.1',
            'database': {
                # Deliberately child-first to exercise ordering under FK enforcement.
                'folders': [{'id': 102, 'name': 'nested', 'parent_id': 101}, {'id': 101, 'name': 'restored', 'parent_id': None}],
                'files': [{'id': 103, 'filename': 'restored.txt', 'folder_id': 102, 'file_size': 10}],
                'file_parts': [{'id': 104, 'file_id': 103, 'telegram_message_id': 110, 'part_number': 1}],
            },
            'credentials': {'bot_token': 'synthetic-restored-token', 'target_chat_id': '-100123', 'api_id': 6, 'api_hash': 'synthetic-hash'},
            'settings': {'drive_enabled': False, 'auto_cleanup_parts': False},
        }

    def restore_snapshot(self):
        from src.settings_manager import load_settings
        with self.database.SessionLocal() as db:
            rows = {}
            for model in (self.models.Folder, self.models.File, self.models.FilePart, self.models.TransferJob, self.models.ApplicationSettings):
                rows[model.__tablename__] = [
                    {column.name: deepcopy(getattr(row, column.name)) for column in model.__table__.columns}
                    for row in db.query(model).order_by(model.id).all()
                ]
        return rows, load_settings(), (self.tu.BOT_TOKEN, self.tu.TARGET_CHAT_ID, self.tu.API_ID, self.tu.API_HASH)

    def seed_previous_restore_state(self):
        from src.settings_manager import save_settings
        root = self.folder('original')
        item = self.file('original.txt', root, (900,))
        self.trash('file', item)
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='history', job_type='telegram_to_drive', status='completed', source_name='original.txt', file_id=item))
            db.commit()
        save_settings({'bot_token': 'synthetic-old-token', 'target_chat_id': '-100999', 'auto_cleanup_parts': True})
        self.tu.set_telegram_credentials('synthetic-old-token', '-100999')
        return self.restore_snapshot()

    def test_restore_rejects_malformed_archives_without_touching_state(self):
        before = self.seed_previous_restore_state()
        variants = []
        def changed(change):
            payload = self.archive()
            change(payload)
            variants.append(payload)
        changed(lambda p: p.update(database={}))
        changed(lambda p: p.update(version='9.0'))
        changed(lambda p: p.update(checksum='incorrect'))
        changed(lambda p: p['database'].update(files={}))
        changed(lambda p: p['database']['files'][0].pop('filename'))
        changed(lambda p: p['database']['files'][0].update(file_size=-1))
        changed(lambda p: p['database']['files'][0].update(id=True))
        changed(lambda p: p['database']['files'][0].update(created_at='bad-date'))
        changed(lambda p: p['database']['folders'][0].update(parent_id=999))
        changed(lambda p: p['database']['folders'][1].update(parent_id=102))
        changed(lambda p: p['database']['files'][0].update(folder_id=999))
        changed(lambda p: p['database']['file_parts'][0].update(file_id=999))
        changed(lambda p: p['database']['file_parts'][0].update(part_number=2))
        changed(lambda p: p['database']['file_parts'].clear())
        changed(lambda p: p['database']['folders'].append(deepcopy(p['database']['folders'][0])))
        changed(lambda p: p['database']['file_parts'].append(deepcopy(p['database']['file_parts'][0])))
        changed(lambda p: p.update(credentials=[]))
        changed(lambda p: p['credentials'].update(bot_token=['invalid']))
        changed(lambda p: p['credentials'].update(api_id='invalid'))
        changed(lambda p: p['credentials'].update(target_chat_id={}))
        changed(lambda p: p['settings'].update(drive_enabled='yes'))
        changed(lambda p: p['database']['folders'][1].update(trashed_at='2026-01-01', trash_batch_id='bin-batch'))
        for index, payload in enumerate(variants):
            with self.subTest(variant=index):
                status, result = self.request('POST', '/api/settings/import-data', payload)
                self.assertEqual(status, 400, result)
                self.assertIn('No data was changed', result['detail'])
                self.assertEqual(self.restore_snapshot(), before)

    def test_restore_failure_during_part_insert_keeps_catalog_jobs_settings_and_client(self):
        before = self.seed_previous_restore_state()
        old_client = Mock(is_connected=True, stop=AsyncMock())
        def fail(*args):
            raise RuntimeError('synthetic-secret-must-not-appear')
        event.listen(self.models.FilePart, 'before_insert', fail)
        try:
            with patch.object(self.tu, 'app', old_client):
                status, result = self.request('POST', '/api/settings/import-data', self.archive())
                self.assertIs(self.tu.app, old_client)
                old_client.stop.assert_not_awaited()
        finally:
            event.remove(self.models.FilePart, 'before_insert', fail)
        self.assertEqual(status, 500)
        self.assertIn('preserved', result['detail'])
        self.assertNotIn('synthetic-secret', result['detail'])
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_settings_write_failure_rolls_back_catalog_too(self):
        before = self.seed_previous_restore_state()
        def fail(*args):
            raise OSError('Simulated settings storage failure')
        event.listen(self.models.ApplicationSettings, 'before_update', fail)
        try:
            self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 500)
        finally:
            event.remove(self.models.ApplicationSettings, 'before_update', fail)
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_commit_failure_rolls_back_everything(self):
        from sqlalchemy.orm import Session
        before = self.seed_previous_restore_state()
        with patch.object(Session, 'commit', side_effect=OSError('Simulated commit failure')):
            self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 500)
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_uncommitted_data_is_invisible_to_other_connections(self):
        before = self.seed_previous_restore_state()
        observed = []
        def inspect_midway(*args):
            observed.append(self.restore_snapshot())
        event.listen(self.models.FilePart, 'before_insert', inspect_midway)
        try:
            self.ok('POST', '/api/settings/import-data', self.archive())
        finally:
            event.remove(self.models.FilePart, 'before_insert', inspect_midway)
        self.assertEqual(observed, [before])

    def test_restore_process_exit_before_commit_preserves_previous_state(self):
        before = self.seed_previous_restore_state()
        archive_path = Path(self.temp.name) / 'crash-test.clout'
        archive_path.write_text(json.dumps(self.archive()), encoding='utf-8')
        script = '''
import os, sys, json
from unittest.mock import patch
with patch('dotenv.load_dotenv'):
    from src.database import SessionLocal
    from src.backup_service import prepare_backup, restore_catalog
from sqlalchemy import event
from sqlalchemy.orm import Session
def crash(session):
    os._exit(17)
event.listen(Session, 'before_commit', crash)
with open(sys.argv[1], encoding='utf-8') as source:
    prepared = prepare_backup(json.load(source))
with SessionLocal() as db:
    restore_catalog(db, prepared)
'''
        result = subprocess.run([sys.executable, '-c', script, str(archive_path)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 17, 'Crash fixture did not reach pre-commit phase')
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_success_persists_credentials_and_ignores_stale_environment(self):
        from src.settings_manager import load_settings
        self.seed_previous_restore_state()
        old_client = Mock(is_connected=True, stop=AsyncMock())
        with patch.object(self.tu, 'app', old_client), patch.object(self.tu, 'init_client', new=AsyncMock()) as init:
            result = self.ok('POST', '/api/settings/import-data', self.archive())
            self.assertFalse(result['client_reconnected'])
            self.assertIsNone(self.tu.app)
            old_client.stop.assert_awaited_once()
            init.assert_not_awaited()
        self.assertEqual(self.api.connection_status, 'uninitialized')
        with patch.dict(os.environ, {'BOT_TOKEN': 'synthetic-env-token', 'TARGET_CHAT_ID': '-100888'}), patch.object(self.tu, 'load_dotenv'):
            self.tu.reload_credentials()
        self.assertEqual((self.tu.BOT_TOKEN, self.tu.TARGET_CHAT_ID), ('synthetic-restored-token', -100123))
        self.assertFalse(load_settings()['auto_cleanup_parts'])
        exported = self.ok('GET', '/api/settings/export-data')
        self.assertEqual(exported['database']['files'][0]['filename'], 'restored.txt')
        self.assertEqual(exported['credentials']['bot_token'], 'synthetic-restored-token')
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.TransferJob).count(), 0)

    def test_restore_detached_client_stop_failure_does_not_report_restore_failure(self):
        self.seed_previous_restore_state()
        client = Mock(is_connected=True, stop=AsyncMock(side_effect=RuntimeError('offline')))
        with patch.object(self.tu, 'app', client):
            self.ok('POST', '/api/settings/import-data', self.archive())
            self.assertIsNone(self.tu.app)
        self.assertEqual(self.api.connection_status, 'uninitialized')
        self.assertEqual(self.ok('GET', '/api/folders')['folders'][0]['name'], 'restored')

    def test_restore_blocks_active_local_and_drive_transfers(self):
        before = self.seed_previous_restore_state()
        for registry, entry in ((self.tu.active_uploads, {'folder_id': None}),
                                (self.tu.active_downloads, {'status': 'downloading'}),
                                (self.tu.active_upload_tasks, Mock(done=Mock(return_value=False)))):
            registry['active'] = entry
            try:
                self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 409)
                self.assertEqual(self.restore_snapshot(), before)
            finally:
                registry.clear()
        with self.database.SessionLocal() as db:
            db.add(self.models.TransferJob(id='pending', job_type='drive_to_telegram', status='pending', source_name='a'))
            db.commit()
        before = self.restore_snapshot()
        self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 409)
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_blocks_in_progress_telegram_connection(self):
        before = self.seed_previous_restore_state()
        with patch.object(self.api, 'connection_task', Mock(done=Mock(return_value=False))):
            self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 409)
        self.assertEqual(self.restore_snapshot(), before)

    def test_restore_accepts_complete_empty_archive_but_not_missing_tables(self):
        self.seed_previous_restore_state()
        archive = self.archive()
        archive['database'] = {'folders': [], 'files': [], 'file_parts': []}
        self.ok('POST', '/api/settings/import-data', archive)
        self.assertEqual(self.ok('GET', '/api/folders'), {'folders': [], 'files': []})

    def test_settings_json_is_read_compatibly_and_sqlite_updates_are_authoritative(self):
        from src.settings_manager import get_settings_file, load_settings, save_settings
        path = Path(get_settings_file())
        legacy = json.dumps({'bot_token': 'synthetic-legacy', 'target_chat_id': '-100777', 'colab_runtime_type': 'gpu'})
        path.write_text(legacy, encoding='utf-8')
        try:
            self.assertEqual(load_settings()['bot_token'], 'synthetic-legacy')
            save_settings({'auto_cleanup_parts': False})
            self.assertFalse(load_settings()['auto_cleanup_parts'])
            self.assertEqual(load_settings()['colab_runtime_type'], 'gpu')
            self.assertEqual(path.read_text(encoding='utf-8'), legacy)
            self.ok('POST', '/api/settings/import-data', self.archive())
            self.assertEqual(load_settings()['bot_token'], 'synthetic-restored-token')
            self.assertEqual(load_settings()['colab_runtime_type'], 'gpu')
        finally:
            path.unlink()

    def test_restore_with_foreign_keys_enabled_and_child_first_backup(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from src.backup_service import prepare_backup, restore_catalog
        engine = create_engine('sqlite://')
        @event.listens_for(engine, 'connect')
        def enable(connection, record):
            connection.execute('PRAGMA foreign_keys = ON')
        self.database.init_db(engine)
        try:
            factory = sessionmaker(bind=engine, autoflush=False)
            with factory() as db:
                db.add(self.models.Folder(id=1, name='old'))
                db.flush()
                db.add(self.models.Folder(id=2, name='child', parent_id=1))
                db.commit()
                restore_catalog(db, prepare_backup(self.archive()))
                self.assertEqual(db.get(self.models.Folder, 102).parent_id, 101)
                self.assertEqual(db.get(self.models.FilePart, 104).file_id, 103)
        finally:
            engine.dispose()

    def test_restore_legacy_parts_without_ids_do_not_collide_with_explicit_ids(self):
        archive = self.archive()
        archive['database']['file_parts'].insert(0, {'file_id': 103, 'telegram_message_id': 111, 'part_number': 2})
        self.ok('POST', '/api/settings/import-data', archive)
        with self.database.SessionLocal() as db:
            parts = db.query(self.models.FilePart).all()
            self.assertEqual(len(parts), 2)
            self.assertEqual(len({part.id for part in parts}), 2)

    def test_normal_settings_api_remains_persistent_after_storage_migration(self):
        from src.settings_manager import load_settings
        self.ok('POST', '/api/settings', {'bot_token': 'synthetic-settings', 'target_chat_id': '-100321', 'drive_enabled': True})
        self.assertEqual(load_settings()['bot_token'], 'synthetic-settings')
        self.assertTrue(self.ok('GET', '/api/settings')['drive_enabled'])
        self.ok('POST', '/api/settings', {'drive_enabled': False})
        self.assertEqual(load_settings()['bot_token'], 'synthetic-settings')
        self.assertFalse(self.ok('GET', '/api/settings')['drive_enabled'])

    def test_restore_first_settings_insert_failure_preserves_legacy_settings(self):
        from src.settings_manager import get_settings_file
        path = Path(get_settings_file())
        legacy = json.dumps({'bot_token': 'synthetic-legacy', 'target_chat_id': '-100777'})
        path.write_text(legacy, encoding='utf-8')
        self.file()
        before = self.restore_snapshot()
        def fail(*args):
            raise OSError('First settings write failed')
        event.listen(self.models.ApplicationSettings, 'before_insert', fail)
        try:
            self.assertEqual(self.request('POST', '/api/settings/import-data', self.archive())[0], 500)
            self.assertEqual(self.restore_snapshot(), before)
            self.assertEqual(path.read_text(encoding='utf-8'), legacy)
        finally:
            event.remove(self.models.ApplicationSettings, 'before_insert', fail)
            path.unlink()

    def test_restored_bot_uses_its_own_telegram_session(self):
        from src.settings_manager import save_settings
        names = []
        with patch.object(self.tu, 'app', None), patch.object(self.tu, 'load_dotenv'), patch.object(self.tu, 'Client') as client:
            for token in ('synthetic-bot-a', 'synthetic-bot-b', 'synthetic-bot-a'):
                save_settings({'bot_token': token, 'target_chat_id': '-100123'})
                asyncio.run(self.tu.init_client())
                names.append(client.call_args.args[0])
                self.assertEqual(client.call_args.kwargs['bot_token'], token)
                self.assertNotIn(token, names[-1])
        self.assertNotEqual(names[0], 'cloud_storage_bot')
        self.assertNotEqual(names[0], names[1])
        self.assertEqual(names[0], names[2])

    def test_restore_can_be_read_by_a_fresh_process_after_commit(self):
        self.ok('POST', '/api/settings/import-data', self.archive())
        script = '''
from unittest.mock import patch
with patch('dotenv.load_dotenv'):
    from src import telegram_utils as tu
from src.database import SessionLocal
from src.models import File
from src.settings_manager import load_settings
assert tu.BOT_TOKEN == 'synthetic-restored-token'
assert tu.TARGET_CHAT_ID == -100123
assert load_settings()['auto_cleanup_parts'] is False
with SessionLocal() as db:
    assert db.query(File).one().filename == 'restored.txt'
print('restart verified')
'''
        env = {**os.environ, 'BOT_TOKEN': 'synthetic-stale-env', 'TARGET_CHAT_ID': '-100888'}
        result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1],
                                env=env, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, 'Fresh process did not read restored state')
        self.assertIn(b'restart verified', result.stdout)
