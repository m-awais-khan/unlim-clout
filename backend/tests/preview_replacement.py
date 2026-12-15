"""Disposable replacement preview; all remote operations are synthetic."""
import asyncio
import itertools
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from test_bin import BinTests


if __name__ == '__main__':
    BinTests.setUpClass()
    fixture = BinTests()
    fixture.setUp()
    fixture.file('report.txt', messages=(101,), size=3)
    folder = fixture.folder('Project')
    fixture.file('old.txt', folder, messages=(102,), size=3)
    fixture.file('fail.txt', messages=(103,), size=3)
    sizes, counter = {}, itertools.count(600)

    async def upload(path, upload_id=None, file_name=None, on_part=None):
        await asyncio.sleep(1)
        if file_name == 'fail.txt':
            raise RuntimeError('Synthetic transfer failure')
        message_id = next(counter)
        sizes[message_id] = Path(path).stat().st_size
        if on_part:
            on_part([message_id])
        return [message_id]

    async def messages(chat, ids):
        return [Mock(id=mid, empty=False, document=Mock(file_size=sizes[mid])) for mid in ids]

    fixture.tu.set_telegram_credentials('123:synthetic-preview-only', '-1001')
    fixture.tu.app = Mock(is_connected=True, get_messages=messages, stop=AsyncMock())
    fixture.tu.init_client = AsyncMock()
    fixture.tu.upload_file_to_telegram = upload
    fixture.api.connection_status = 'connected'
    print('ISOLATED_API=' + fixture.url + '/api', flush=True)
    try:
        fixture.thread.join()
    except KeyboardInterrupt:
        pass
    finally:
        fixture.doCleanups()
        BinTests.tearDownClass()
