"""Missing Telegram content and download integrity via disposable HTTP/catalog."""
from pathlib import Path
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, patch


class ContentCases:
    def content_client(self, contents, missing=()):
        client = SimpleNamespace(is_connected=True, is_initialized=True)
        client.get_chat = AsyncMock(return_value=SimpleNamespace(id=-100123))

        async def messages(channel, ids):
            return [SimpleNamespace(id=value, empty=value in missing,
                                    document=None if value in missing else SimpleNamespace(file_size=len(contents[value])))
                    for value in ids]

        async def download(message, file_name, **kwargs):
            Path(file_name).write_bytes(contents[message.id])
            return file_name

        client.get_messages = AsyncMock(side_effect=messages)
        client.download_media = AsyncMock(side_effect=download)
        patcher = patch.object(self.tu, 'app', client)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tu.set_telegram_credentials('123:synthetic-token', -100123)
        return client

    def wait_content_download(self, file_id, name='content-test'):
        self.ok('POST', f'/api/download/start/{file_id}?download_id={name}')
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            state = self.ok('GET', f'/api/download/progress/{name}')
            if state['status'] in ('ready', 'failed', 'cancelled'):
                return state
            time.sleep(.01)
        self.fail('Download did not settle')

    def content_status(self, file_id, folder=None):
        path = '/api/folders' if folder is None else f'/api/folders/{folder}'
        return next(row['content_status'] for row in self.ok('GET', path)['files'] if row['id'] == file_id)

    def test_missing_message_marks_all_shared_copies_and_bin_without_removing_rows(self):
        original = self.file(messages=(501,), size=3)
        copy = self.ok('POST', f'/api/files/{original}/copy')['id']
        binned = self.ok('POST', f'/api/files/{original}/copy')['id']
        self.trash('file', binned)
        client = self.content_client({501: b'abc'}, missing={501})
        state = self.wait_content_download(original)
        self.assertEqual((state['status'], state['error_code']), ('failed', 'remote_content_missing'))
        self.assertIn('catalog entry is kept', state['error'])
        for value in (original, copy):
            self.assertEqual(self.content_status(value), 'missing')
        self.assertEqual(self.bin_items()[0]['content_status'], 'missing')
        client.download_media.assert_not_awaited()
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.File).count(), 3)
            self.assertEqual(db.query(self.models.FilePart).count(), 3)
            self.assertEqual(db.query(self.models.MissingRemotePart).count(), 1)
        self.assertEqual(self.request('GET', '/api/download/file/content-test')[0], 400)
        # New copies inherit the observation through the shared message ID.
        new_copy = self.ok('POST', f'/api/files/{copy}/copy')['id']
        self.assertEqual(self.content_status(new_copy), 'missing')

    def test_multipart_missing_middle_or_last_never_downloads_or_merges(self):
        for absent in (502, 503):
            with self.subTest(absent=absent):
                file_id = self.file(name=f'multipart-{absent}', messages=(501, 502, 503), size=6)
                client = self.content_client({501: b'ab', 502: b'cd', 503: b'ef'}, missing={absent})
                state = self.wait_content_download(file_id, f'missing-{absent}')
                self.assertEqual(state['error_code'], 'remote_content_missing')
                client.download_media.assert_not_awaited()
                info = self.tu.active_downloads[f'missing-{absent}']
                self.assertFalse(Path(info['tmp_path']).exists())
                self.assertFalse(Path(info['tmp_path'] + '_parts').exists())

    def test_available_single_and_multipart_downloads_have_exact_bytes(self):
        contents = {501: b'ab', 502: b'cd', 503: b'ef'}
        self.content_client(contents)
        for ids in ((501,), (501, 502, 503)):
            name = f'valid-{len(ids)}'
            file_id = self.file(name=name, messages=ids, size=sum(len(contents[i]) for i in ids))
            state = self.wait_content_download(file_id, name)
            self.assertEqual(state['status'], 'ready', state)
            prepared = Path(self.tu.active_downloads[name]['tmp_path'])
            self.addCleanup(prepared.unlink, missing_ok=True)
            self.assertEqual(prepared.read_bytes(), b''.join(contents[i] for i in ids))

    def test_connection_and_permission_failures_do_not_mark_content_missing(self):
        import pyrogram
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'})
        for exc, code in ((OSError('offline'), 'telegram_unavailable'),
                          (pyrogram.errors.ChannelPrivate(), 'telegram_access_denied'),
                          (pyrogram.errors.FloodWait(2), 'telegram_unavailable')):
            with self.subTest(code=code, exc=type(exc).__name__):
                client.get_chat.side_effect = exc
                state = self.wait_content_download(file_id)
                self.assertEqual(state['error_code'], code)
                self.assertEqual(self.content_status(file_id), 'unknown')
                with self.database.SessionLocal() as db:
                    self.assertEqual(db.query(self.models.MissingRemotePart).count(), 0)
        client.download_media.assert_not_awaited()

    def test_lost_access_after_channel_check_and_incomplete_lookup_are_not_deletion(self):
        import pyrogram
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'})
        client.get_messages.side_effect = pyrogram.errors.ChannelPrivate()
        state = self.wait_content_download(file_id)
        self.assertEqual(state['error_code'], 'telegram_access_denied')
        client.get_messages.side_effect = None
        client.get_messages.return_value = []
        state = self.wait_content_download(file_id)
        self.assertEqual(state['error_code'], 'telegram_unavailable')
        self.assertEqual(self.content_status(file_id), 'unknown')

    def test_download_none_truncation_and_size_mismatch_cannot_report_success(self):
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'})
        client.download_media.side_effect = None
        client.download_media.return_value = None
        self.assertEqual(self.wait_content_download(file_id)['error_code'], 'download_incomplete')

        async def truncated(message, file_name, **kwargs):
            Path(file_name).write_bytes(b'a')
            return file_name
        client.download_media.side_effect = truncated
        self.assertEqual(self.wait_content_download(file_id)['error_code'], 'download_incomplete')
        self.assertFalse(Path(self.tu.active_downloads['content-test']['tmp_path']).exists())
        with self.database.SessionLocal() as db:
            db.get(self.models.File, file_id).file_size = 99
            db.commit()
        client.download_media.reset_mock()
        self.assertEqual(self.wait_content_download(file_id)['error_code'], 'download_incomplete')
        client.download_media.assert_not_awaited()
        self.assertEqual(self.content_status(file_id), 'unknown')

    def test_check_again_clears_only_verified_parts_and_preserves_warning_on_outage(self):
        file_id = self.file(messages=(501, 502), size=6)
        copy = self.ok('POST', f'/api/files/{file_id}/copy')['id']
        self.trash('file', copy)
        self.content_client({501: b'abc', 502: b'def'}, missing={501, 502})
        result = self.ok('POST', f'/api/files/{file_id}/check-content')
        self.assertEqual(result['content_status'], 'missing')
        client = self.content_client({501: b'abc', 502: b'def'}, missing={502})
        self.ok('POST', f'/api/files/{copy}/check-content')
        with self.database.SessionLocal() as db:
            self.assertEqual([row.message_id for row in db.query(self.models.MissingRemotePart)], [502])
        client.get_chat.side_effect = OSError('offline')
        self.assertEqual(self.request('POST', f'/api/files/{copy}/check-content')[0], 503)
        self.assertEqual(self.bin_items()[0]['content_status'], 'missing')
        self.content_client({501: b'abc', 502: b'def'})
        self.assertEqual(self.ok('POST', f'/api/files/{copy}/check-content')['content_status'], 'available')
        self.assertEqual(self.content_status(file_id), 'unknown')
        self.assertEqual(self.bin_items()[0]['content_status'], 'unknown')

    def test_missing_observations_survive_reopen_and_are_scoped_to_bot_and_channel(self):
        file_id = self.file(messages=(501,), size=3)
        self.content_client({501: b'abc'}, missing={501})
        self.ok('POST', f'/api/files/{file_id}/check-content')
        self.database.engine.dispose()  # Force new SQLite connections, not in-memory state.
        self.assertEqual(self.content_status(file_id), 'missing')
        self.tu.set_telegram_credentials('123:rotated-token', -100123)
        self.assertEqual(self.content_status(file_id), 'missing')
        self.tu.set_telegram_credentials('456:other-bot', -100123)
        self.assertEqual(self.content_status(file_id), 'unknown')
        self.tu.set_telegram_credentials('123:synthetic-token', -100456)
        self.assertEqual(self.content_status(file_id), 'unknown')

    def test_legacy_download_returns_clear_gone_error_and_keeps_catalog(self):
        file_id = self.file(messages=(501,), size=3)
        self.content_client({501: b'abc'}, missing={501})
        status, data = self.request('GET', f'/api/download/{file_id}')
        self.assertEqual(status, 410, data)
        self.assertIn('catalog entry is kept', data['detail'])
        self.assertEqual(self.content_status(file_id), 'missing')

    def test_invalid_catalog_part_order_is_rejected_before_remote_access(self):
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'})
        with self.database.SessionLocal() as db:
            db.query(self.models.FilePart).filter_by(file_id=file_id).first().part_number = 2
            db.commit()
        self.assertEqual(self.request('POST', f'/api/download/start/{file_id}')[0], 409)
        self.assertEqual(self.request('POST', f'/api/files/{file_id}/check-content')[0], 409)
        client.get_chat.assert_not_awaited()

    def test_lookup_timeout_is_bounded_and_does_not_mark_missing(self):
        import asyncio
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'})
        async def stalled(channel):
            await asyncio.sleep(10)
        client.get_chat.side_effect = stalled
        with patch.object(self.tu, 'REMOTE_LOOKUP_TIMEOUT', .02):
            state = self.wait_content_download(file_id)
        self.assertEqual(state['error_code'], 'telegram_unavailable')
        self.assertEqual(self.content_status(file_id), 'unknown')

    def test_partial_multipart_download_and_bad_merge_remove_all_temporary_bytes(self):
        file_id = self.file(messages=(501, 502), size=6)
        client = self.content_client({501: b'abc', 502: b'def'})
        async def truncated(message, file_name, **kwargs):
            Path(file_name).write_bytes(b'abc' if message.id == 501 else b'd')
            return file_name
        client.download_media.side_effect = truncated
        state = self.wait_content_download(file_id)
        self.assertEqual(state['error_code'], 'download_incomplete')
        info = self.tu.active_downloads['content-test']
        self.assertFalse(Path(info['tmp_path']).exists())
        self.assertFalse(Path(info['tmp_path'] + '_parts').exists())
        self.content_client({501: b'abc', 502: b'def'})
        with patch.object(self.tu, 'merge_parts', side_effect=lambda folder, path, names: Path(path).write_bytes(b'ab')):
            state = self.wait_content_download(file_id)
        self.assertEqual(state['error_code'], 'download_incomplete')
        self.assertFalse(Path(info['tmp_path']).exists())
        self.assertFalse(Path(info['tmp_path'] + '_parts').exists())

    def test_changed_credentials_during_lookup_do_not_record_missing(self):
        file_id = self.file(messages=(501,), size=3)
        client = self.content_client({501: b'abc'}, missing={501})
        get_messages = client.get_messages.side_effect
        async def switch(channel, ids):
            result = await get_messages(channel, ids)
            self.tu.set_telegram_credentials('456:other-bot', -100456)
            return result
        client.get_messages.side_effect = switch
        self.assertEqual(self.request('POST', f'/api/files/{file_id}/check-content')[0], 503)
        with self.database.SessionLocal() as db:
            self.assertEqual(db.query(self.models.MissingRemotePart).count(), 0)

    def test_binned_folder_warns_about_missing_descendant_and_restore_keeps_warning(self):
        root = self.folder('missing tree')
        nested = self.folder('nested', root)
        file_id = self.file(folder=nested, messages=(501,), size=3)
        self.content_client({501: b'abc'}, missing={501})
        self.ok('POST', f'/api/files/{file_id}/check-content')
        self.trash('folder', root)
        self.assertEqual(self.bin_items()[0]['content_status'], 'missing')
        self.restore('folder', root)
        self.assertEqual(self.content_status(file_id, nested), 'missing')

    def test_successful_retry_download_clears_shared_warning(self):
        file_id = self.file(messages=(501,), size=3)
        copy = self.ok('POST', f'/api/files/{file_id}/copy')['id']
        self.content_client({501: b'abc'}, missing={501})
        self.ok('POST', f'/api/files/{file_id}/check-content')
        self.content_client({501: b'abc'})
        self.assertEqual(self.wait_content_download(copy)['status'], 'ready')
        self.addCleanup(Path(self.tu.active_downloads['content-test']['tmp_path']).unlink, missing_ok=True)
        self.assertEqual(self.content_status(file_id), 'unknown')
        self.assertEqual(self.content_status(copy), 'unknown')

    def test_large_part_count_uses_catalog_order_not_filename_sort_order(self):
        contents = {value: f'{value},'.encode() for value in range(2000, 3001)}
        ids = tuple(contents)
        expected = b''.join(contents.values())
        self.content_client(contents)
        file_id = self.file(messages=ids, size=len(expected))
        self.assertEqual(self.wait_content_download(file_id)['status'], 'ready')
        prepared = Path(self.tu.active_downloads['content-test']['tmp_path'])
        self.addCleanup(prepared.unlink, missing_ok=True)
        self.assertEqual(prepared.read_bytes(), expected)
