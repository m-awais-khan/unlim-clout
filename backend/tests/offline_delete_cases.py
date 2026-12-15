"""Explicit deletion must not wait for or replay on a later connection."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import socket
import threading
import time


class OfflineDeleteCases:
    def deletion_client(self, invoke=None, ready=True):
        from pyrogram.raw.types import InputPeerChannel
        started = asyncio.Event()
        if ready:
            started.set()
        transport = Mock()
        session = SimpleNamespace(is_started=started, connection=SimpleNamespace(
            protocol=SimpleNamespace(writer=SimpleNamespace(transport=transport))))
        return SimpleNamespace(is_connected=True, is_initialized=True, session=session,
                               invoke=invoke or AsyncMock(), resolve_peer=AsyncMock(return_value=InputPeerChannel(channel_id=1001, access_hash=1)),
                               start=AsyncMock(), stop=AsyncMock(), delete_messages=AsyncMock())

    def test_stale_connected_offline_preflight_expires_without_later_delete(self):
        item = self.file()
        self.trash('file', item)
        cancelled = threading.Event()
        async def blocked(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        client = self.deletion_client(AsyncMock(side_effect=blocked))
        with patch.object(self.tu, 'delete_messages_from_telegram', self.real_delete_messages), \
             patch.object(self.tu, 'app', client), patch.object(self.tu, 'STRICT_DELETE_PREFLIGHT_TIMEOUT', .03):
            status, response = self.request('DELETE', f'/api/bin/file/{item}')
            self.assertEqual(status, 503)
            self.assertIn('No automatic retry', response['detail'])
            self.assertTrue(cancelled.is_set())
            self.assertEqual(client.invoke.await_count, 1)  # Ping only; no delete.
            self.assertEqual(type(client.invoke.await_args.args[0]).__name__, 'Ping')
            client.session.connection.protocol.writer.transport.abort.assert_called_once()
            client.start.assert_not_awaited()
            self.assertEqual(self.bin_items()[0]['id'], item)
            # Simulate connectivity returning. There is no task left to wake/replay.
            time.sleep(.06)
            self.assertEqual(client.invoke.await_count, 1)
            self.assertEqual(self.bin_items()[0]['id'], item)
            fresh = self.deletion_client()
            with patch.object(self.tu, 'app', fresh):
                self.purge('file', item)  # A fresh, explicit request is required.
                self.assertEqual(fresh.invoke.await_count, 2)
                for call in fresh.invoke.await_args_list:
                    self.assertEqual(call.kwargs['retries'], 0)
                    self.assertEqual(call.kwargs['sleep_threshold'], 0)
                fresh.delete_messages.assert_not_awaited()

    def test_reconnecting_session_never_waits_to_send_deletion(self):
        client = self.deletion_client(ready=False)
        with patch.object(self.tu, 'app', client):
            with self.assertRaises(self.tu.TelegramConnectionRequiredError):
                asyncio.run(self.real_delete_messages([101], strict=True))
            client.session.is_started.set()
            self.assertEqual(client.invoke.await_count, 0)
            client.start.assert_not_awaited()

    def test_connection_change_after_probe_does_not_send_delete_on_new_transport(self):
        client = self.deletion_client()
        async def changed(*args, **kwargs):
            client.session.connection = object()
        client.invoke.side_effect = changed
        with patch.object(self.tu, 'app', client):
            with self.assertRaises(self.tu.TelegramConnectionRequiredError):
                asyncio.run(self.real_delete_messages([101], strict=True))
        self.assertEqual(client.invoke.await_count, 1)

    def test_lost_delete_acknowledgement_keeps_catalog_and_does_not_retry(self):
        item = self.file()
        self.trash('file', item)
        cancelled = threading.Event()
        async def invoke(query, **kwargs):
            if type(query).__name__ == 'Ping':
                return None
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        client = self.deletion_client(AsyncMock(side_effect=invoke))
        with patch.object(self.tu, 'delete_messages_from_telegram', self.real_delete_messages), \
             patch.object(self.tu, 'app', client), patch.object(self.tu, 'STRICT_DELETE_RPC_TIMEOUT', .03):
            status, response = self.request('DELETE', f'/api/bin/file/{item}')
            self.assertEqual(status, 502)
            self.assertIn('may already have been deleted', response['detail'])
            self.assertTrue(cancelled.is_set())
            self.assertEqual(client.invoke.await_count, 2)
            self.assertEqual(self.bin_items()[0]['id'], item)
            time.sleep(.06)
            self.assertEqual(client.invoke.await_count, 2)
            self.assertEqual(self.bin_items()[0]['id'], item)

    def test_expired_purge_releases_bin_lock_and_preserves_records(self):
        item = self.file()
        self.trash('file', item)
        cancelled = threading.Event()
        async def blocked(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        with patch.object(self.tu, 'delete_messages_from_telegram', AsyncMock(side_effect=blocked)), \
             patch.object(self.api, 'BIN_PURGE_TIMEOUT', .03):
            status, response = self.request('DELETE', f'/api/bin/file/{item}')
        self.assertEqual(status, 504)
        self.assertTrue(cancelled.is_set())
        self.assertIn('No automatic retry', response['detail'])
        self.assertEqual(self.bin_items()[0]['id'], item)
        self.restore('file', item)  # The lock is free immediately for offline use.

    def test_purge_expiring_behind_another_request_never_runs_when_lock_releases(self):
        first, second = self.file('first', messages=(101,)), self.file('second', messages=(202,))
        self.trash('file', first)
        self.trash('file', second)
        entered, release = threading.Event(), threading.Event()
        calls = []
        async def blocked(messages, **kwargs):
            calls.append(messages)
            entered.set()
            while not release.is_set():
                await asyncio.sleep(.005)
        response = []
        with patch.object(self.tu, 'delete_messages_from_telegram', AsyncMock(side_effect=blocked)):
            worker = threading.Thread(target=lambda: response.append(self.request('DELETE', f'/api/bin/file/{first}')))
            worker.start()
            self.assertTrue(entered.wait(2))
            try:
                with patch.object(self.api, 'BIN_PURGE_TIMEOUT', .03):
                    self.assertEqual(self.request('DELETE', f'/api/bin/file/{second}')[0], 504)
            finally:
                release.set()
                worker.join(3)
        self.assertEqual(response[0][0], 200)
        self.assertEqual(calls, [[101]])
        self.assertEqual([i['id'] for i in self.bin_items()], [second])

    def test_client_disconnect_cancels_remote_wait_without_later_catalog_commit(self):
        item = self.file()
        self.trash('file', item)
        entered, cancelled = threading.Event(), threading.Event()
        async def blocked(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        from urllib.parse import urlparse
        parsed = urlparse(self.url)
        with patch.object(self.tu, 'delete_messages_from_telegram', AsyncMock(side_effect=blocked)):
            connection = socket.create_connection((parsed.hostname, parsed.port), timeout=3)
            connection.sendall(f'DELETE /api/bin/file/{item} HTTP/1.1\r\nHost: {parsed.netloc}\r\nContent-Length: 0\r\n\r\n'.encode())
            self.assertTrue(entered.wait(2))
            connection.close()
            self.assertTrue(cancelled.wait(2))
        self.assertEqual(self.bin_items()[0]['id'], item)
        self.restore('file', item)
