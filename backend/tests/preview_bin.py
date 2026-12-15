"""Start a disposable UI-test backend with fake Telegram operations.

Use the printed API URL as VITE_API_BASE for a separate frontend dev server.
Ctrl+C stops the server and removes the temporary catalog.
"""
import time
from test_bin import BinTests

if __name__ == '__main__':
    BinTests.setUpClass()
    fixture = BinTests('test_file_trash_is_offline_reversible_and_preserves_parts_storage')
    fixture.setUp()
    try:
        folder = fixture.folder('Sample project')
        fixture.file('notes.txt', folder)
        nested = fixture.folder('Documents', folder)
        fixture.file('nested-notes.txt', nested, messages=(401,))
        fixture.folder('Empty nested folder', folder)
        deleted_draft = fixture.file('Deleted draft.txt', folder, messages=(402,))
        fixture.trash('file', deleted_draft)
        fixture.file('Keep this file.txt', messages=(201,))
        trashed = fixture.file('Restore this file.txt', messages=(301,))
        fixture.trash('file', trashed)
        empty = fixture.folder('Empty folder to restore')
        fixture.trash('folder', empty)
        print(f'ISOLATED_API={BinTests.url}/api', flush=True)
        while True:
            time.sleep(.2)
    except KeyboardInterrupt:
        pass
    finally:
        fixture.doCleanups()
        BinTests.tearDownClass()
