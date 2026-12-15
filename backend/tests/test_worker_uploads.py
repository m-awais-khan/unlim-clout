"""Execute generated upload code and monitor decisions with fake remote adapters."""
import ast
import asyncio
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, mock_open, patch

spec = importlib.util.spec_from_file_location('tested_transfer_engine', Path(__file__).parents[2] / 'worker' / 'transfer_engine.py')
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class WorkerUploadTests(unittest.TestCase):
    def generated(self, folder=False):
        engine = worker.TransferEngine()
        engine._get_colab_client = Mock(return_value=(SimpleNamespace(name='synthetic'), Mock()))
        engine._execute_and_monitor_colab_job = AsyncMock(return_value=[])
        method = engine.upload_drive_folder_to_telegram if folder else engine.upload_drive_file_to_telegram
        asyncio.run(method('synthetic', 'folder' if folder else 'file.txt', '-1001', 6, 'test', 'test'))
        code = engine._execute_and_monitor_colab_job.call_args.kwargs['colab_script']
        return ast.parse(code)

    def test_generated_file_and_folder_status_updates_keep_cleanup_receipts(self):
        for folder in (False, True):
            tree = self.generated(folder)
            function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'write_status')
            with tempfile.TemporaryDirectory() as temp:
                status_path = Path(temp) / 'status.json'
                scope = {'os': os, 'json': json, 'STATUS_FILE': str(status_path)}
                exec(compile(ast.Module(body=[function], type_ignores=[]), '<worker-status>', 'exec'), scope)
                scope['write_status']({'uploaded_message_ids': [201], 'expected_files': [{'rel_path': 'a', 'file_size': 3}]})
                scope['write_status']({'status': 'failed', 'error': 'synthetic'})
                final = json.loads(status_path.read_text())
                self.assertEqual(final['uploaded_message_ids'], [201])
                self.assertEqual(final['status'], 'failed')
                self.assertEqual(final['expected_files'][0]['file_size'], 3)

    def test_generated_folder_upload_reports_complete_manifest_and_source_sizes(self):
        tree = self.generated(folder=True)
        functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and node.name in ('main', 'write_status')]
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'Project'
            folder.mkdir()
            (folder / 'a.txt').write_bytes(b'abc')
            (folder / 'b.txt').write_bytes(b'defg')
            messages = iter([SimpleNamespace(id=201), SimpleNamespace(id=202)])
            client = Mock(start=AsyncMock(), stop=AsyncMock(), resolve_peer=AsyncMock(),
                          send_document=AsyncMock(side_effect=lambda **kw: next(messages)))
            scope = {'os': os, 'json': json, 'asyncio': asyncio, 'shutil': shutil, 'time': time,
                     'Client': lambda *a, **kw: client, 'DRIVE_FOLDER_PATH': str(folder), 'JOB_ID': 'synthetic',
                     'API_ID': 6, 'API_HASH': 'test', 'BOT_TOKEN': 'test', 'TARGET_CHAT_ID': -1001,
                     'LIMIT_SIZE': 999, 'STATUS_FILE': str(Path(temp) / 'status.json')}
            exec(compile(ast.Module(body=functions, type_ignores=[]), '<worker-folder>', 'exec'), scope)
            with patch.object(os, 'makedirs'), patch.object(shutil, 'rmtree'), contextlib.redirect_stdout(io.StringIO()):
                asyncio.run(scope['main']())
            final = json.loads(Path(scope['STATUS_FILE']).read_text())
            self.assertEqual(final['status'], 'completed')
            self.assertEqual(final['total_bytes'], 7)
            self.assertEqual(final['completed_files'], 2)
            self.assertEqual(final['uploaded_message_ids'], [201, 202])
            self.assertEqual(final['expected_files'], [{'rel_path': 'a.txt', 'file_size': 3}, {'rel_path': 'b.txt', 'file_size': 4}])
            self.assertEqual([r['file_size'] for r in final['manifest']], [3, 4])

    def monitor(self, result):
        engine = worker.TransferEngine()
        engine.active_jobs['synthetic'] = {'job_type': 'drive_folder_to_telegram', 'status': 'transferring',
                                           'total_bytes': 0, 'transferred_bytes': 0}
        stdout = b'' if result is None else ('__CLOUT_JOB_RESULT__' + json.dumps(result)).encode()
        process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(stdout, b'')))
        with patch.object(worker.asyncio, 'create_subprocess_exec', new=AsyncMock(return_value=process)), \
                patch.object(worker, 'open', mock_open(), create=True), patch.object(worker.os.path, 'exists', return_value=False):
            value = asyncio.run(engine._execute_and_monitor_colab_job('synthetic', 'synthetic', Mock(), 'pass'))
        return engine.active_jobs['synthetic'], value

    def test_zero_exit_without_explicit_upload_completion_is_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'Transfer failed'):
            self.monitor(None)

    def test_fast_worker_exit_preserves_complete_result_without_a_status_poll(self):
        final = {'status': 'completed', 'total_bytes': 3, 'transferred_bytes': 3, 'total_files': 1, 'completed_files': 1,
                 'manifest': [{'rel_path': 'a.txt', 'file_size': 3, 'message_ids': [201]}],
                 'expected_files': [{'rel_path': 'a.txt', 'file_size': 3}], 'uploaded_message_ids': [201]}
        status, manifest = self.monitor(final)
        self.assertEqual(status['total_bytes'], 3)
        self.assertEqual(status['expected_files'], final['expected_files'])
        self.assertEqual(status['uploaded_message_ids'], [201])
        self.assertEqual(manifest, final['manifest'])
