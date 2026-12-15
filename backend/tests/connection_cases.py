"""Connection regressions using fake clients; no Telegram messages or credentials."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


class ConnectionCases:
    def test_cold_login_longer_than_old_timeout_can_finish(self):
        async def run():
            real_wait_for = asyncio.wait_for
            client = SimpleNamespace(is_connected=False, is_initialized=False)

            async def start():
                # Scale 36 seconds down to 36 ms; the old 15-second budget fails.
                await asyncio.sleep(.036)
                client.is_connected = client.is_initialized = True

            client.start = AsyncMock(side_effect=start)

            async def scaled_wait_for(awaitable, timeout):
                return await real_wait_for(awaitable, timeout=timeout / 1000)

            with patch.object(self.tu, 'BOT_TOKEN', 'test-token'), patch.object(self.tu, 'TARGET_CHAT_ID', -1001), \
                 patch.object(self.tu, 'app', client), patch.object(self.tu, 'init_client', AsyncMock()), \
                 patch.object(self.tu, 'disconnect_client', AsyncMock()) as cleanup, \
                 patch.object(self.tu, 'ensure_connection', AsyncMock()) as channel, \
                 patch.object(self.api.asyncio, 'wait_for', side_effect=scaled_wait_for):
                await self.api._connect_telegram()
                self.assertEqual(self.api.connection_status, 'connected')
                self.assertIsNone(self.api.connection_error)
                client.start.assert_awaited_once()
                channel.assert_awaited_once()
                cleanup.assert_awaited_once()
        asyncio.run(run())

    def test_timeout_cleans_up_and_does_not_claim_servers_unreachable(self):
        async def run():
            client = SimpleNamespace(is_initialized=False, start=AsyncMock(side_effect=lambda: None))

            async def blocked():
                await asyncio.Event().wait()

            client.start = AsyncMock(side_effect=blocked)
            with patch.object(self.tu, 'BOT_TOKEN', 'test-token'), patch.object(self.tu, 'TARGET_CHAT_ID', -1001), \
                 patch.object(self.tu, 'app', client), patch.object(self.tu, 'init_client', AsyncMock()), \
                 patch.object(self.tu, 'disconnect_client', AsyncMock()) as cleanup, \
                 patch.object(self.tu, 'ensure_connection', AsyncMock()) as channel, \
                 patch.object(self.api, 'TELEGRAM_CONNECT_TIMEOUT', .01):
                await self.api._connect_telegram()
                self.assertEqual(self.api.connection_status, 'failed')
                self.assertIn('90 seconds', self.api.connection_error)
                self.assertNotIn('unreachable', self.api.connection_error)
                self.assertEqual(cleanup.await_count, 2)
                channel.assert_not_awaited()
        asyncio.run(run())

    def test_existing_initialized_client_still_checks_channel(self):
        async def run():
            client = SimpleNamespace(is_connected=True, is_initialized=True, start=AsyncMock())
            with patch.object(self.tu, 'BOT_TOKEN', 'test-token'), patch.object(self.tu, 'TARGET_CHAT_ID', -1001), \
                 patch.object(self.tu, 'app', client), patch.object(self.tu, 'init_client', AsyncMock()) as init, \
                 patch.object(self.tu, 'disconnect_client', AsyncMock()) as cleanup, \
                 patch.object(self.tu, 'ensure_connection', AsyncMock(side_effect=ValueError('channel inaccessible'))):
                await self.api._connect_telegram()
                self.assertEqual(self.api.connection_status, 'failed')
                init.assert_not_awaited()
                client.start.assert_not_awaited()
                cleanup.assert_awaited_once()
        asyncio.run(run())

    def test_disconnect_cancels_login_before_resetting_status(self):
        async def run():
            entered = asyncio.Event()

            async def blocked():
                entered.set()
                await asyncio.Event().wait()

            client = SimpleNamespace(is_initialized=False, start=AsyncMock(side_effect=blocked))
            with patch.object(self.tu, 'BOT_TOKEN', 'test-token'), patch.object(self.tu, 'TARGET_CHAT_ID', -1001), \
                 patch.object(self.tu, 'app', client), patch.object(self.tu, 'init_client', AsyncMock()), \
                 patch.object(self.tu, 'disconnect_client', AsyncMock()) as cleanup:
                self.api.connection_status = 'connecting'
                task = self.api.connection_task = asyncio.create_task(self.api._connect_telegram())
                await entered.wait()
                await self.api.disconnect_connection()
                self.assertTrue(task.cancelled())
                self.assertIsNone(self.api.connection_task)
                self.assertEqual(self.api.connection_status, 'uninitialized')
                self.assertIsNone(self.api.connection_error)
                self.assertGreaterEqual(cleanup.await_count, 2)
        asyncio.run(run())

    def test_retry_during_login_keeps_one_attempt(self):
        async def run():
            async def blocked():
                await asyncio.Event().wait()
            with patch.object(self.tu, 'BOT_TOKEN', 'test-token'), patch.object(self.tu, 'TARGET_CHAT_ID', -1001), \
                 patch.object(self.api, '_connect_telegram', AsyncMock(side_effect=blocked)) as connect:
                await self.api.start_connection()
                first = self.api.connection_task
                await self.api.start_connection()
                self.assertIs(self.api.connection_task, first)
                await asyncio.sleep(0)
                self.assertEqual(connect.await_count, 1)
                await self.api._cancel_connection_attempt()
        asyncio.run(run())

    def test_partial_client_closes_transport_and_storage_without_stop(self):
        session = SimpleNamespace(connection=SimpleNamespace(close=AsyncMock()), stop=AsyncMock())
        storage = SimpleNamespace(conn=object(), close=AsyncMock())
        client = SimpleNamespace(is_connected=False, is_initialized=False, session=session,
                                 storage=storage, stop=AsyncMock(), disconnect=AsyncMock())
        with patch.object(self.tu, 'app', client):
            asyncio.run(self.tu.disconnect_client())
            self.assertIsNone(self.tu.app)
        session.stop.assert_awaited_once()
        storage.close.assert_awaited_once()
        client.stop.assert_not_awaited()
        client.disconnect.assert_not_awaited()

    def test_connected_uninitialized_client_uses_disconnect(self):
        client = SimpleNamespace(is_connected=True, is_initialized=False,
                                 stop=AsyncMock(), disconnect=AsyncMock())
        with patch.object(self.tu, 'app', client):
            asyncio.run(self.tu.disconnect_client())
            self.assertIsNone(self.tu.app)
        client.disconnect.assert_awaited_once()
        client.stop.assert_not_awaited()

    def test_failed_stop_falls_back_to_transport_and_storage_cleanup(self):
        session = SimpleNamespace(connection=SimpleNamespace(close=AsyncMock()),
                                  stop=AsyncMock(side_effect=RuntimeError('partial startup')))
        storage = SimpleNamespace(conn=object(), close=AsyncMock())
        client = SimpleNamespace(is_connected=True, is_initialized=True, session=session,
                                 storage=storage, stop=AsyncMock(side_effect=RuntimeError('stop failed')))
        with patch.object(self.tu, 'app', client):
            asyncio.run(self.tu.disconnect_client())
            self.assertIsNone(self.tu.app)
        session.connection.close.assert_awaited_once()
        storage.close.assert_awaited_once()
