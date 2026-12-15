import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.worker_runtime import WorkerRuntime, WorkerUnavailable


class WorkerRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.worker = WorkerRuntime('/disposable/catalog.db')

    def info(self, port='49160', running=True, owner=None):
        return {'Id': 'owned-container-id', 'Config': {'Labels': {self.worker.label: owner or self.worker.owner}},
                'State': {'Running': running}, 'NetworkSettings': {'Ports': {
                    '8001/tcp': [{'HostIp': '127.0.0.1', 'HostPort': port}]}}}

    def result(self, info):
        return Mock(returncode=0, stdout=json.dumps([info]), stderr='')

    def test_new_worker_uses_docker_assigned_loopback_port(self):
        missing = Mock(returncode=1, stdout='', stderr='Error: No such container')
        with patch.object(self.worker, 'command', side_effect=[missing, Mock(returncode=0), self.result(self.info())]) as command:
            self.assertEqual(self.worker.start(), 'http://127.0.0.1:49160')
        run = command.call_args_list[1].args
        self.assertIn('127.0.0.1::8001', run)
        self.assertIn(f'{self.worker.label}={self.worker.owner}', run)
        self.assertNotIn('8001:8001', run)

    def test_restart_rediscovers_changed_mapping(self):
        with patch.object(self.worker, 'command', side_effect=[self.result(self.info(running=False)), Mock(returncode=0), self.result(self.info('49161'))]) as command:
            self.assertEqual(self.worker.start(), 'http://127.0.0.1:49161')
            self.assertEqual(command.call_args_list[1].args, ('start', 'owned-container-id'))

    def test_name_collision_never_starts_or_stops_unowned_container(self):
        for action in [self.worker.start, self.worker.stop]:
            with patch.object(self.worker, 'command', return_value=self.result(self.info(owner='another-project'))) as command:
                with self.assertRaises(WorkerUnavailable):
                    action()
                self.assertEqual(command.call_count, 1)

    def test_stop_targets_owned_id_and_current_url(self):
        callback = Mock()
        with patch.object(self.worker, 'command', side_effect=[self.result(self.info()), Mock(returncode=0)]) as command:
            self.worker.stop(callback)
            callback.assert_called_once_with('http://127.0.0.1:49160')
            self.assertEqual(command.call_args_list[1].args, ('stop', 'owned-container-id'))
            self.assertIsNone(self.worker.last_url)

    def test_absent_stopped_or_invalid_bindings_never_fall_back_to_8001(self):
        for info in [None, self.info(running=False), self.info('0'), self.info('not-a-port')]:
            with self.assertRaises(WorkerUnavailable):
                self.worker.url_from_info(info)
        info = self.info()
        info['NetworkSettings']['Ports']['8001/tcp'][0]['HostIp'] = '0.0.0.0'
        with self.assertRaises(WorkerUnavailable):
            self.worker.url_from_info(info)

    def test_separate_catalogs_have_separate_container_names(self):
        self.assertNotEqual(self.worker.name, WorkerRuntime('/another/catalog.db').name)

    def test_inspect_error_does_not_attempt_create(self):
        with patch.object(self.worker, 'command', return_value=Mock(returncode=1, stderr='permission denied')) as command:
            with self.assertRaises(WorkerUnavailable):
                self.worker.start()
            self.assertEqual(command.call_count, 1)
