"""Deterministic HTTP races against the real shared copy/Bin lock."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from unittest.mock import patch


class ObservedLock:
    """Delegate to the production lock; gates only control request arrival."""

    def __init__(self, inner, *, hold_first=False):
        self.inner = inner
        self.hold_first = hold_first
        self.arrived = [threading.Event() for _ in range(3)]
        self.acquired = [threading.Event() for _ in range(3)]
        self.release_first = threading.Event()
        self.arrivals = []
        self.acquisition_order = []

    async def __aenter__(self):
        ordinal = len(self.arrivals)
        self.arrivals.append(ordinal)
        self.arrived[ordinal].set()
        await self.inner.acquire()
        self.acquisition_order.append(ordinal)
        self.acquired[ordinal].set()
        if self.hold_first and ordinal == 0:
            try:
                while not self.release_first.is_set():
                    await asyncio.sleep(.005)
            except BaseException:
                self.inner.release()
                raise
        return self

    async def __aexit__(self, *_):
        self.inner.release()


class CopyRaceCases:
    def race_fixture(self, kind):
        if kind == 'file':
            return self.file('race.bin', messages=(711, 712, 713), size=31)
        root = self.folder('Race tree')
        nested = self.folder('nested', root)
        self.folder('empty', nested)
        self.file('root.bin', root, messages=(711, 712), size=19)
        self.file('nested.bin', nested, messages=(713, 714, 715), size=31)
        return root

    def race_snapshot(self, kind, item_id):
        with self.database.SessionLocal() as db:
            files, folders = {}, set()

            def add_file(item, relative):
                self.assertIsNone(item.trashed_at)
                parts = db.query(self.models.FilePart).filter_by(file_id=item.id).order_by(self.models.FilePart.part_number).all()
                self.assertTrue(parts)
                files[relative] = (item.file_size, tuple((p.telegram_message_id, p.part_number) for p in parts))

            if kind == 'file':
                add_file(db.get(self.models.File, item_id), '')
            else:
                pending = [(item_id, '')]
                while pending:
                    folder_id, relative = pending.pop()
                    folder = db.get(self.models.Folder, folder_id)
                    self.assertIsNotNone(folder)
                    self.assertIsNone(folder.trashed_at)
                    folders.add(relative)
                    for item in db.query(self.models.File).filter_by(folder_id=folder_id):
                        add_file(item, (relative + '/' if relative else '') + item.filename)
                    for child in db.query(self.models.Folder).filter_by(parent_id=folder_id):
                        pending.append((child.id, (relative + '/' if relative else '') + child.name))
            return folders, files

    def check_copy_wins_purge_race(self, kind):
        original = self.race_fixture(kind)
        expected = self.race_snapshot(kind, original)
        probe = ObservedLock(self.bin.bin_lock, hold_first=True)
        with patch.object(self.bin, 'bin_lock', probe), ThreadPoolExecutor(max_workers=3) as pool:
            try:
                copy = pool.submit(self.request, 'POST', f'/api/{kind}s/{original}/copy')
                self.assertTrue(probe.acquired[0].wait(2), 'Copy never acquired the lock')
                # Purge is valid only after moving the source to Bin. Queue that
                # lifecycle step before purge, while copy owns the same lock.
                trash = pool.submit(self.request, 'DELETE', f'/api/{kind}s/{original}')
                self.assertTrue(probe.arrived[1].wait(2), 'Trash request did not overlap copy')
                purge = pool.submit(self.request, 'DELETE', f'/api/bin/{kind}/{original}')
                self.assertTrue(probe.arrived[2].wait(2), 'Purge request did not overlap copy')
                self.assertFalse(probe.acquired[1].is_set())
                self.assertFalse(probe.acquired[2].is_set())
                self.assertFalse(trash.done())
                self.assertFalse(purge.done())
            finally:
                probe.release_first.set()
            copy_status, copied = copy.result(5)
            self.assertEqual(copy_status, 200, copied)
            self.assertEqual(trash.result(5)[0], 200)
            self.assertEqual(purge.result(5)[0], 200)
        self.assertEqual(probe.acquisition_order, [0, 1, 2])
        self.remote_delete.assert_not_awaited()
        self.assertEqual(self.race_snapshot(kind, copied['id']), expected)
        with self.database.SessionLocal() as db:
            model = self.models.File if kind == 'file' else self.models.Folder
            self.assertIsNone(db.get(model, original))
            self.assertEqual(db.query(self.models.File).count(), len(expected[1]))
            self.assertEqual(db.query(self.models.FilePart).count(), sum(len(row[1]) for row in expected[1].values()))
            self.assertEqual(db.query(self.models.Folder).count(), len(expected[0]))

    def check_purge_wins_copy_race(self, kind):
        original = self.race_fixture(kind)
        expected = self.race_snapshot(kind, original)
        self.trash(kind, original)
        remote_entered, release_remote = threading.Event(), threading.Event()

        async def delayed_remote_delete(*_args, **_kwargs):
            remote_entered.set()
            while not release_remote.is_set():
                await asyncio.sleep(.005)

        self.remote_delete.side_effect = delayed_remote_delete
        probe = ObservedLock(self.bin.bin_lock)
        with patch.object(self.bin, 'bin_lock', probe), ThreadPoolExecutor(max_workers=2) as pool:
            try:
                purge = pool.submit(self.request, 'DELETE', f'/api/bin/{kind}/{original}')
                self.assertTrue(remote_entered.wait(2), 'Purge never reached the remote await')
                copy = pool.submit(self.request, 'POST', f'/api/{kind}s/{original}/copy')
                self.assertTrue(probe.arrived[1].wait(2), 'Copy request did not overlap purge')
                self.assertFalse(probe.acquired[1].is_set())
                self.assertFalse(copy.done())
                with self.database.SessionLocal() as db:
                    self.assertEqual(db.query(self.models.File).count(), len(expected[1]))
            finally:
                release_remote.set()
            self.assertEqual(purge.result(5)[0], 200)
            status, result = copy.result(5)
        self.assertEqual(probe.acquisition_order, [0, 1])
        self.assertEqual(status, 404, result)
        self.assertIn('not found', result['detail'].lower())
        self.remote_delete.assert_awaited_once()
        args, kwargs = self.remote_delete.await_args
        self.assertEqual(set(args[0]), {message for row in expected[1].values() for message, _ in row[1]})
        self.assertEqual(kwargs, {'strict': True})
        with self.database.SessionLocal() as db:
            for model in (self.models.FilePart, self.models.File, self.models.Folder):
                self.assertEqual(db.query(model).count(), 0, 'A partial/broken copy was published')

    def test_file_copy_wins_overlapping_trash_and_purge(self):
        self.check_copy_wins_purge_race('file')

    def test_folder_copy_wins_overlapping_trash_and_purge(self):
        self.check_copy_wins_purge_race('folder')

    def test_file_copy_waits_for_purge_then_fails_without_partial_records(self):
        self.check_purge_wins_copy_race('file')

    def test_folder_copy_waits_for_purge_then_fails_without_partial_tree(self):
        self.check_purge_wins_copy_race('folder')
