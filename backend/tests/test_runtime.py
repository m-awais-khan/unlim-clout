"""Real process/socket tests; all catalog and runtime files are disposable."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='clout-runtime-tests-')
        self.addCleanup(self.temp.cleanup)
        self.children = []
        self.addCleanup(self.stop_children)

    def stop_children(self):
        for child in self.children:
            if child.poll() is None:
                if os.name == 'nt':
                    # The Windows virtualenv Python launcher may have a child.
                    subprocess.run(['taskkill', '/F', '/T', '/PID', str(child.pid)], capture_output=True, timeout=10)
                else:
                    child.terminate()
                child.wait(timeout=10)
            child.stdout.close()

    def launch(self, name, port=0):
        directory = Path(self.temp.name) / name
        directory.mkdir(exist_ok=True)
        runtime = directory / 'runtime.json'
        env = {**os.environ, 'UNLIM_CLOUT_DATA_DIR': str(directory), 'PYTHON_DOTENV_DISABLED': '1', 'BOT_TOKEN': '', 'TARGET_CHAT_ID': ''}
        child = subprocess.Popen([sys.executable, str(ROOT / 'backend/run_server.py'), '--port', str(port), '--runtime-file', str(runtime)],
                                 cwd=directory, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.children.append(child)
        return child, runtime

    def ready(self, child, file):
        for _ in range(300):
            if file.exists():
                return json.loads(file.read_text())
            if child.poll() is not None:
                self.fail('Backend failed: ' + child.stdout.read())
            time.sleep(.05)
        self.fail('Backend startup timed out')

    def request(self, runtime, route, token=None, method='GET', body=None):
        headers = {'Content-Type': 'application/json'}
        if token is not None:
            headers['X-Unlim-Clout-Token'] = token
        request = urllib.request.Request(runtime['apiBase'] + route, method=method, headers=headers,
                                         data=json.dumps(body).encode() if body is not None else None)
        try:
            response = urllib.request.urlopen(request, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.loads(response.read())

    def test_two_instances_use_distinct_ports_tokens_and_catalogs(self):
        a = self.ready(*self.launch('a'))
        b = self.ready(*self.launch('b'))
        self.assertNotEqual(a['apiBase'], b['apiBase'])
        self.assertNotEqual(a['token'], b['token'])
        self.assertEqual(self.request(a, '/health')[0], 401)
        self.assertEqual(self.request(a, '/health', b['token'])[0], 401)
        self.assertEqual(self.request(a, '/health', a['token']), (200, {'status': 'ok', 'app': 'unlim-clout'}))
        self.assertEqual(self.request(a, '/folders', a['token'], 'POST', {'name': 'only-in-a'})[0], 200)
        self.assertEqual(self.request(b, '/folders', b['token'])[1]['folders'], [])
        # Query tokens are accepted only for native downloads, never mutations.
        self.assertEqual(self.request(a, '/folders?launch_token=' + a['token'])[0], 401)
        self.assertEqual(self.request(a, '/download/file/missing?launch_token=' + a['token'])[0], 404)

    def test_occupied_explicit_port_fails_without_touching_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            child, runtime = self.launch('occupied', port)
            output, _ = child.communicate(timeout=15)
            self.assertNotEqual(child.returncode, 0)
            self.assertIn('Choose another port', output)
            self.assertFalse(runtime.exists())
            with socket.create_connection(('127.0.0.1', port), timeout=1):
                connection, _ = listener.accept()
                connection.close()
            # The automatic path succeeds while the other listener remains open.
            automatic = self.ready(*self.launch('automatic'))
            self.assertNotEqual(int(automatic['apiBase'].split(':')[-1].split('/')[0]), port)

    def test_invalid_port_rejected_before_database_creation(self):
        child, runtime = self.launch('invalid', 65536)
        output, _ = child.communicate(timeout=15)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn('Port must be', output)
        self.assertFalse((runtime.parent / 'cloud_storage.db').exists())

    def test_second_launch_for_same_catalog_fails_without_stopping_first(self):
        first = self.ready(*self.launch('shared'))
        child, _ = self.launch('shared')
        output, _ = child.communicate(timeout=20)
        self.assertNotEqual(child.returncode, 0)
        self.assertIn('already running', output)
        self.assertEqual(self.request(first, '/health', first['token'])[0], 200)

    def test_frozen_startup_creates_explicit_data_folder_before_logging(self):
        directory = Path(self.temp.name) / 'new-frozen-data'
        script = '''
import os, runpy, sys
from unittest.mock import patch
real_exists = os.path.exists
sys.frozen = True
sys.argv = [sys.argv[1], '--port', '65536']
# A bundled or adjacent env is not a first-install credential source.
runpy.run_path(sys.argv[0], run_name='__main__')
'''
        result = subprocess.run([sys.executable, '-c', script, str(ROOT / 'backend/run_server.py')],
                                env={**os.environ, 'UNLIM_CLOUT_DATA_DIR': str(directory)},
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertIn('Port must be', result.stderr)
        self.assertTrue((directory / 'backend.log').exists())
        self.assertFalse((directory / '.env').exists())

    def test_frozen_startup_without_console_uses_file_logging(self):
        directory = Path(self.temp.name) / 'windowless-frozen-data'
        directory.mkdir()
        runtime = directory / 'runtime.json'
        script = '''
import runpy, sys
sys.frozen = True
sys.stdout = sys.stderr = None
sys.argv = [sys.argv[1], '--port', '0', '--runtime-file', sys.argv[2]]
runpy.run_path(sys.argv[0], run_name='__main__')
'''
        child = subprocess.Popen([sys.executable, '-c', script, str(ROOT / 'backend/run_server.py'), str(runtime)],
                                 cwd=directory, env={**os.environ, 'UNLIM_CLOUT_DATA_DIR': str(directory),
                                                     'PYTHON_DOTENV_DISABLED': '1', 'BOT_TOKEN': '', 'TARGET_CHAT_ID': ''},
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.children.append(child)
        info = self.ready(child, runtime)
        self.assertEqual(self.request(info, '/health', info['token'])[0], 200)
        self.assertIn('Application startup complete', (directory / 'backend.log').read_text())
