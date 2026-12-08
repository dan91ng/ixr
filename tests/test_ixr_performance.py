import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import types
from pathlib import Path
from unittest.mock import patch

import test_ixr_documented_bugs as fixtures

admin = fixtures.admin
JobQueue = admin.JobQueue
jobs = types.SimpleNamespace(fcntl=JobQueue.work.__globals__['fcntl'])
ROOT = Path(__file__).resolve().parents[1]
PHP = os.environ.get('IXR_TEST_PHP') or shutil.which('php')


class SnapshotTests(unittest.TestCase):
    save_canonical = fixtures.DocumentedAdminTests.save_canonical
    apply_config = fixtures.DocumentedAdminTests.apply_config

    def setUp(self):
        fixtures.DocumentedAdminTests.setUp(self)
        self.stack.enter_context(patch.multiple(
            admin, PROBE_CACHE=self.path / 'admin_probes.json',
            NODE_IP_CACHE=self.path / 'exit_ips.json', JOBS_DIR=self.path / 'jobs',
        ))
        self.stack.enter_context(patch.object(JobQueue, 'submit', return_value={
            'id': 'probe-' + 'a' * 32, 'status': 'queued',
        }))

    def test_cold_reads_never_connect_or_resolve(self):
        with patch.object(admin.socket, 'create_connection', side_effect=AssertionError('network in read')), \
             patch.object(admin.socket, 'gethostbyname', side_effect=AssertionError('DNS in read')), \
             patch.object(admin, 'open_lock', side_effect=AssertionError('global lock in read')):
            result = admin.dispatch('get_data', {})
        self.assertTrue(result['refreshing'])
        self.assertEqual(result['nodes'][0]['latency'], '待探测')
        self.assertEqual(result['nodes'][0]['checked_at'], 0)

    def test_subscription_never_schedules_a_probe(self):
        with patch.object(JobQueue, 'submit', side_effect=AssertionError('subscription scheduled probe')):
            result = admin.dispatch('get_subscription_data', {})
        self.assertFalse(result['refreshing'])
        self.assertEqual(len(result['nodes']), len(self.outbounds))

    def test_stale_snapshot_is_served_and_only_changed_node_is_invalidated(self):
        records = {item['name']: dict(fingerprint=admin.node_fingerprint(item),
                   checked_at=int(time.time()) - 120, latency='42ms', landing_ip='192.0.2.10') for item in self.outbounds}
        admin.PROBE_CACHE.write_text(json.dumps({'nodes': records}), encoding='utf-8')
        result = admin.panel_data()
        self.assertEqual(result['nodes'][0]['latency'], '42ms')
        self.assertTrue(result['nodes'][0]['stale'])
        self.outbounds[0]['remote_port'] = 8443
        self.save_canonical()
        result = admin.panel_data()
        self.assertEqual(result['nodes'][0]['latency'], '待探测')
        self.assertEqual(result['nodes'][1]['latency'], '42ms')

    def test_exit_cache_rejects_changed_credentials(self):
        item = self.outbounds[0]
        (self.path / 'probe_runtime.json').write_text(json.dumps({
            'generation': 'fixture', 'ready': True,
            'nodes': {node['name']: admin.node_fingerprint(node, True) for node in self.outbounds},
        }), encoding='utf-8')
        admin.NODE_IP_CACHE.write_text(json.dumps({'version': 3, 'generation': 'fixture', 'nodes': {item['name']: {
            'fingerprint': admin.node_fingerprint(item, True), 'ip': '203.0.113.4', 'checked_at': int(time.time()),
        }}}), encoding='utf-8')
        self.assertEqual(admin.panel_data()['nodes'][0]['exit_ip'], '203.0.113.4')
        self.outbounds[0]['id'] = '00000000-0000-4000-8000-000000000002'
        self.save_canonical()
        self.assertIn('待探测', admin.panel_data()['nodes'][0]['exit_ip'])

    def test_probe_network_work_holds_neither_config_nor_admin_lock(self):
        lock_held = False

        @contextlib.contextmanager
        def lock(_state):
            nonlocal lock_held
            lock_held = True
            try:
                yield
            finally:
                lock_held = False

        def resolve(address):
            self.assertFalse(lock_held)
            return address

        with patch.object(admin, 'config_file_lock', side_effect=lock), \
             patch.object(admin, 'open_lock', side_effect=AssertionError('probe global lock')), \
             patch.object(admin, 'file_profile', return_value=(0o600, 0, 0)), \
             patch.object(admin, 'resolve_ip', side_effect=resolve), \
             patch.object(admin, 'tcp_latency', return_value='25ms'):
            admin.dispatch('refresh_probes', {})
        self.assertEqual(admin.read_json(admin.PROBE_CACHE)['nodes']['Existing']['latency'], '25ms')

    def test_list_returns_while_an_apply_is_waiting(self):
        entered = threading.Event()
        release = threading.Event()
        errors = []

        def wait_for_apply(reason):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test did not release apply')

        def mutate():
            try:
                admin.edit_node({'old_tag': 'Existing', 'remote_port': 8443})
            except Exception as exc:
                errors.append(exc)

        self.apply_mock.side_effect = wait_for_apply
        worker = threading.Thread(target=mutate)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            started = time.monotonic()
            data = admin.dispatch('get_data', {})
            self.assertLess(time.monotonic() - started, 1)
            self.assertEqual(data['nodes'][0]['config_port'], 8443)
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(errors, errors)

    def test_actual_failure_restores_config_and_publishes_rollback_phase(self):
        phases = []
        self.apply_mock.side_effect = [RuntimeError('candidate rejected'), None]
        token = admin.PROGRESS.set(phases.append)
        try:
            with self.assertRaisesRegex(RuntimeError, 'candidate rejected'):
                admin.edit_node({'old_tag': 'Existing', 'remote_port': 8443})
        finally:
            admin.PROGRESS.reset(token)
        self.assertEqual(phases, ['applying', 'recovering', 'rolled_back'])
        self.assertEqual(admin.read_json(admin.OUTBOUNDS)[0]['remote_port'], 443)


class QueueTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.queue = JobQueue(self.path)
        self.lock = threading.RLock()

        @contextlib.contextmanager
        def locked(queue):
            with self.lock:
                queue.prepare()
                yield

        self.patch = patch.object(JobQueue, 'locked', locked)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.starter = patch.object(JobQueue, 'start_locked')
        self.start_mock = self.starter.start()
        self.addCleanup(self.starter.stop)

    def submit(self, value):
        return self.queue.submit('edit_node', {'value': value})

    def work(self, dispatcher):
        descriptor = os.open(self.path / 'worker', os.O_CREAT | os.O_RDWR, 0o600)
        # Windows has no flock; queue state-machine tests use a process-local
        # mutex above. Linux descriptor inheritance is validated separately.
        with patch.object(jobs.fcntl, 'flock', create=True), patch.object(jobs.fcntl, 'LOCK_UN', 8, create=True):
            return self.queue.work(descriptor, dispatcher, admin.PROGRESS)

    def test_concurrent_identical_submissions_share_one_job(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as executor:
            ids = list(executor.map(lambda _: self.submit(1)['id'], range(20)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(len(list(self.queue.jobs())), 1)

    def test_coalescing_does_not_erase_an_intervening_edit(self):
        first, second, third = self.submit(1), self.submit(2), self.submit(1)
        self.assertEqual(len({first['id'], second['id'], third['id']}), 3)
        self.assertEqual([first['version'], second['version'], third['version']], [1, 2, 3])

    def test_worker_applies_in_order_and_publishes_only_completed_results(self):
        first, second = self.submit(1), self.submit(2)
        values = []

        def dispatch(action, payload):
            self.assertEqual(self.queue.read([first, second][len(values)]['id'])['status'], 'running')
            values.append(payload['value'])
            admin.report_progress('applying')
            return {'success': True, 'message': 'applied'}

        self.assertEqual(self.work(dispatch), 0)
        self.assertEqual(values, [1, 2])
        self.assertEqual(self.queue.status(second['id'])['status'], 'succeeded')
        self.assertNotIn('input', self.queue.read(second['id']))
        self.assertNotIn('signature', self.queue.status(second['id']))

    def test_failure_does_not_report_success_and_next_task_can_run(self):
        first, second = self.submit(1), self.submit(2)

        def dispatch(action, payload):
            if payload['value'] == 1:
                admin.report_progress('rolled_back')
                raise RuntimeError('apply rejected')
            return {'success': True}

        self.work(dispatch)
        self.assertEqual(self.queue.status(first['id'])['phase'], 'rolled_back')
        self.assertEqual(self.queue.status(first['id'])['status'], 'failed')
        self.assertEqual(self.queue.status(second['id'])['status'], 'succeeded')

    def test_probe_lane_does_not_merge_with_config_jobs(self):
        config = self.submit(1)
        probe = JobQueue(self.path, 'probe').submit('refresh_probes', {})
        self.assertNotEqual(config['id'], probe['id'])
        self.assertEqual(len(list(self.queue.jobs())), 1)

    def test_invalid_job_id_cannot_escape_queue(self):
        with self.assertRaisesRegex(RuntimeError, '任务编号无效'):
            self.queue.read('../state')

    def test_failed_spawn_is_saved_as_failure_and_removes_sensitive_payload(self):
        self.start_mock.side_effect = OSError('spawn failed')
        with self.assertRaisesRegex(OSError, 'spawn failed'):
            self.submit(1)
        job = next(self.queue.jobs())
        self.assertEqual(job['status'], 'failed')
        self.assertNotIn('input', job)

    def test_abandoned_running_task_is_interrupted_instead_of_replayed(self):
        task = self.submit(1)
        job = self.queue.read(task['id'])
        job['status'] = 'running'
        self.queue.write(job)
        self.starter.stop()
        with contextlib.ExitStack() as stack:
            for name, value in [('LOCK_EX', 2), ('LOCK_NB', 4)]:
                stack.enter_context(patch.object(jobs.fcntl, name, value, create=True))
            stack.enter_context(patch.object(jobs.fcntl, 'flock', create=True))
            popen = stack.enter_context(patch.object(JobQueue.start_locked.__globals__['subprocess'], 'Popen'))
            self.queue.start_locked()
            self.assertEqual(popen.call_count, 1)
        job = self.queue.read(task['id'])
        self.assertEqual(job['status'], 'interrupted')
        self.assertNotIn('input', job)


class FrontHostQueueTests(unittest.TestCase):
    save_canonical = fixtures.DocumentedAdminTests.save_canonical
    apply_config = fixtures.DocumentedAdminTests.apply_config
    work = QueueTests.work

    def setUp(self):
        fixtures.DocumentedAdminTests.setUp(self)
        self.queue = JobQueue(self.path / 'jobs')
        self.stack.enter_context(patch.multiple(
            admin, JOBS_DIR=self.queue.root, FRONT_HOST_FILE=self.path / 'front_host',
        ))
        admin.FRONT_HOST_FILE.write_text('old.example.test\n', encoding='utf-8')
        self.routes['routes'] = [{'route_code': 'Existing', 'address': 'old.example.test', 'port': 10183}]
        self.save_canonical()
        queue_lock = threading.RLock()

        @contextlib.contextmanager
        def locked(queue):
            with queue_lock:
                queue.prepare()
                yield

        self.stack.enter_context(patch.object(JobQueue, 'locked', locked))
        self.stack.enter_context(patch.object(JobQueue, 'start_locked'))
        self.admin_lock = threading.RLock()
        self.stack.enter_context(patch.object(admin, 'open_lock', side_effect=lambda: self.admin_lock))

    @staticmethod
    def submit(operation, payload):
        return admin.handle_request('submit_task', {'operation': operation, 'payload': payload})

    def test_front_host_is_accepted_during_apply_and_runs_after_it(self):
        entered, release, accepted = threading.Event(), threading.Event(), threading.Event()
        errors, submissions = [], []

        def wait_for_apply(reason):
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test did not release apply')

        def submit_host():
            try:
                submissions.append(self.submit('edit_front_entry_host', {'front_entry_host': 'new.example.test'}))
            except Exception as exc:
                errors.append(exc)
            finally:
                accepted.set()

        self.apply_mock.side_effect = wait_for_apply
        first = self.submit('edit_node', {'old_tag': 'Existing', 'remote_port': 8443})
        worker = threading.Thread(target=self.work, args=(admin.dispatch,))
        submitter = threading.Thread(target=submit_host)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            submitter.start()
            self.assertTrue(accepted.wait(1), 'address submission waited for the running apply')
            self.assertFalse(errors, errors)
            second = submissions[0]
            self.assertTrue(second['accepted'])
            self.assertTrue(second['task_id'].startswith('config-'))
            self.assertEqual(self.queue.status(second['task_id'])['status'], 'queued')
            self.assertEqual(admin.FRONT_HOST_FILE.read_text(encoding='utf-8'), 'old.example.test\n')
        finally:
            release.set()
            worker.join(5)
            if submitter.ident is not None:
                submitter.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(submitter.is_alive())
        self.assertEqual(self.queue.status(first['task_id'])['status'], 'succeeded')
        result = admin.handle_request('task_status', {'task_id': second['task_id']})['task']
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['result']['front_entry_host'], 'new.example.test')
        self.assertEqual(admin.FRONT_HOST_FILE.read_text(encoding='utf-8'), 'new.example.test\n')
        self.assertEqual(admin.read_json(admin.IX_ROUTES)['routes'][0]['address'], 'new.example.test')
        self.assertEqual(admin.read_json(admin.OUTBOUNDS)[0]['remote_port'], 8443)
        self.assertEqual(self.apply_mock.call_count, 1)

    def test_queued_front_host_failure_restores_both_files_and_reports_failure(self):
        before = {path: path.read_bytes() for path in (admin.FRONT_HOST_FILE, admin.IX_ROUTES)}
        task = self.submit('edit_front_entry_host', {'front_entry_host': 'new.example.test'})
        with patch.object(admin, 'write_text', side_effect=OSError('host write failed')):
            self.assertEqual(self.work(admin.dispatch), 0)
        result = self.queue.status(task['task_id'])
        self.assertEqual(result['status'], 'failed')
        self.assertIn('host write failed', result['error'])
        for path, payload in before.items():
            self.assertEqual(path.read_bytes(), payload)
        self.apply_mock.assert_not_called()


def create_users_fixture(root, count):
    database = sqlite3.connect(root / 'users.db')
    migrations = ROOT / 'src/ixr-manager/migrations'
    for name in ('001_users.sql', '002_ix_routes.sql'):
        database.executescript((migrations / name).read_text(encoding='utf-8'))
    database.executescript('DROP INDEX idx_user_ports_active_port; ALTER TABLE user_ports ADD COLUMN uuid TEXT; ALTER TABLE user_ports ADD COLUMN xray_email TEXT;')
    now = '2026-01-01 00:00:00'
    database.executemany('INSERT INTO users(id,username,display_name,password_hash,subscription_token,enabled,traffic_limit_bytes,created_at,updated_at) VALUES(?,?,?,?,?,1,1000,?,?)',
                         [(i, f'user{i:04}', f'User {i}', 'unused', f'token-{i}', now, now) for i in range(1, count + 1)])
    for i in range(1, count + 1):
        for j in range(3):
            database.execute('INSERT INTO user_ports(user_id,port,label,active,traffic_used_bytes,assigned_at,updated_at,uuid,xray_email) VALUES(?,?,?,?,?,?,?,?,?)',
                             (i, 19000 + j, f'Port {j}', int(j < 2), 10 * (j + 1), now, now, f'uuid-{i}-{j}', f'u{i}.p{j}@ixr.local'))
        for j in range(3):
            database.execute('INSERT INTO user_routes(user_id,route_code,display_name,outbound_tag,uuid,xray_email,active,traffic_used_bytes,assigned_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                             (i, f'Route-{j}', f'Route {j}', f'via-Route-{j}', f'route-{i}-{j}', f'u{i}.r{j}@ixr.local', int(j < 2), 100 * (j + 1), now, now))
    database.commit()
    database.close()
    (root / 'state.json').write_text(json.dumps({'ports': [{'port': 19000 + i, 'uuid': 'uuid'} for i in range(50)]}), encoding='utf-8')
    (root / 'export.json').write_text('{"default_address":"proxy.example.test"}', encoding='utf-8')
    (root / 'ix_routes.json').write_text(json.dumps({'routes': [{'route_code': f'Route-{i}', 'display_name': f'Route {i}', 'outbound_tag': f'via-Route-{i}', 'address': 'proxy.example.test', 'port': 10183} for i in range(100)]}), encoding='utf-8')
    (root / 'admin_sub_secret').write_text('test-only', encoding='utf-8')


@unittest.skipUnless(PHP, 'Set IXR_TEST_PHP to a PHP CLI executable')
class PhpTaskPayloadTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.public = ROOT / 'src/ixr-manager/public'
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(admin, 'JOBS_DIR', self.path / 'jobs'))
        queue_lock = threading.RLock()

        @contextlib.contextmanager
        def locked(queue):
            with queue_lock:
                queue.prepare()
                yield

        # Exercise real queue persistence, replacing only OS locking and
        # worker launch so no privileged or network operation can run here.
        self.stack.enter_context(patch.object(JobQueue, 'locked', locked))
        self.starter = self.stack.enter_context(patch.object(JobQueue, 'start_locked'))

    def submit_php_request_to_python(self, operation, body=None):
        response = json.loads(run_php(self.path, self.public, 'ix-api', {'api': operation}, body=body))
        self.assertEqual(response['status'], 202)
        self.assertTrue(response['body']['accepted'])
        self.assertTrue(response['body']['task_id'])
        # Decode the exact bytes PHP wrote to the helper, preserving the
        # JSON array/object distinction. Never rebuild the payload in Python.
        raw = (self.path / 'helper-request.json').read_text(encoding='utf-8')
        request = json.loads(raw)
        output = io.StringIO()
        with patch.object(sys, 'argv', ['ixr-admin-xray']), \
             patch.object(sys, 'stdin', io.StringIO(raw)), contextlib.redirect_stdout(output):
            self.assertEqual(admin.main(), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result['success'])
        self.assertTrue(result['accepted'])
        self.assertEqual(result['task_id'], result['task']['id'])
        self.assertEqual(request['action'], 'submit_task')
        self.assertEqual(request['input']['operation'], operation)
        lane = 'probe' if operation == 'test_node_ips' else 'config'
        self.assertTrue(result['task_id'].startswith(lane + '-'))
        stored = JobQueue(admin.JOBS_DIR, lane).read(result['task_id'])
        self.assertEqual(stored['action'], operation)
        self.assertEqual(stored['input'], request['input']['payload'])
        self.assertEqual(stored['status'], 'queued')
        queried = admin.handle_request('task_status', {'task_id': result['task_id']})
        self.assertEqual(queried['task']['id'], result['task_id'])
        self.assertEqual(queried['task']['status'], 'queued')
        return request['input']['payload']

    def test_bodyless_buttons_submit_objects_to_the_correct_queues(self):
        for operation in ('test_node_ips', 'restart_service'):
            with self.subTest(operation=operation):
                self.assertEqual(self.submit_php_request_to_python(operation), {})
        self.assertEqual(len(list(admin.JOBS_DIR.glob('*.json'))), 2)

    def test_explicit_empty_object_stays_an_object(self):
        self.assertEqual(self.submit_php_request_to_python('restart_service', body='{}'), {})

    def test_task_fields_keep_their_values_and_types(self):
        payloads = {
            'edit_front_entry_host': {'front_entry_host': 'new.example.test'},
            'edit_node': {'old_tag': '测试节点', 'remote_port': 8443, 'enable_ix': False,
                          'aid': 0, 'host': '', 'sni': None, 'alpn': ['h2', 'http/1.1']},
        }
        for operation, payload in payloads.items():
            with self.subTest(operation=operation):
                actual = self.submit_php_request_to_python(operation, body=json.dumps(payload, ensure_ascii=False))
                self.assertIsInstance(actual, dict)
                self.assertEqual(actual, payload)

    def test_invalid_csrf_blocks_bodyless_and_field_requests_before_submission(self):
        for operation, body in (
            ('test_node_ips', None), ('restart_service', None),
            ('edit_front_entry_host', '{"front_entry_host":"new.example.test"}'),
        ):
            with self.subTest(operation=operation):
                response = json.loads(run_php(self.path, self.public, 'ix-api', {
                    'api': operation, 'invalid_csrf': True,
                }, body=body))
                self.assertEqual(response['status'], 403)
                self.assertFalse(response['body']['success'])
                self.assertIsNone(response['request'])
                self.assertFalse((self.path / 'helper-request.json').exists())
                self.assertFalse(admin.JOBS_DIR.exists())
        self.starter.assert_not_called()

    def test_python_still_rejects_nonobject_task_payloads(self):
        for payload in ([], ['invalid'], None, 'invalid', 1):
            with self.subTest(payload=payload):
                raw = json.dumps({'action': 'submit_task', 'input': {
                    'operation': 'restart_service', 'payload': payload,
                }})
                with patch.object(sys, 'argv', ['ixr-admin-xray']), \
                     patch.object(sys, 'stdin', io.StringIO(raw)):
                    with self.assertRaisesRegex(RuntimeError, '任务参数格式错误'):
                        admin.main()
        self.assertFalse(admin.JOBS_DIR.exists())
        self.starter.assert_not_called()


@unittest.skipUnless(PHP, 'Set IXR_TEST_PHP to a PHP CLI with PDO SQLite')
class UserPerformanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        create_users_fixture(self.path, 1000)
        self.public = ROOT / 'src/ixr-manager/public'

    def php(self, mode, request=None):
        return run_php(self.path, self.public, mode, request)

    def test_front_host_php_api_submits_task_and_returns_202(self):
        result = json.loads(self.php('ix-api', {'api': 'edit_front_entry_host'}))
        self.assertEqual(result['status'], 202)
        self.assertTrue(result['body']['accepted'])
        self.assertEqual(result['request']['action'], 'submit_task')
        self.assertEqual(result['request']['input']['operation'], 'edit_front_entry_host')

    def test_front_host_php_api_rejects_invalid_csrf_before_submission(self):
        result = json.loads(self.php('ix-api', {'api': 'edit_front_entry_host', 'invalid_csrf': True}))
        self.assertEqual(result['status'], 403)
        self.assertFalse(result['body']['success'])
        self.assertIsNone(result['request'])

    def test_page_uses_four_queries_and_includes_inactive_usage_without_join_multiplication(self):
        result = json.loads(self.php('list'))
        self.assertEqual(result['queries'], 4)
        self.assertEqual(result['count'], 50)
        self.assertEqual(result['first']['traffic_used_bytes'], 660)
        self.assertEqual(len(result['first']['ports']), 2)
        self.assertEqual(len(result['first']['routes']), 2)
        self.assertEqual(result['first']['ports'][0]['label'], 'IXR-19000')

    def test_pagination_contains_fifty_summaries_and_no_edit_forms(self):
        html = self.php('page', {'page': 2})
        self.assertEqual(html.count('class="user-summary-row"'), 50)
        self.assertIn('@user0051', html)
        self.assertNotIn('@user0001', html)
        self.assertEqual(html.count('name="action" value="update"'), 0)
        self.assertLess(len(html.encode()), 200000)

    def test_details_are_loaded_for_one_user_only(self):
        html = self.php('page', {'detail': 999})
        self.assertEqual(html.count('name="action" value="update"'), 1)
        self.assertIn('value="999"', html)
        self.assertIn('当前用户已授权', html)

    def test_focus_opens_the_page_containing_the_saved_user(self):
        html = self.php('page', {'focus': 999})
        self.assertIn('@user0999', html)
        self.assertNotIn('@user0001', html)

    def test_search_treats_sql_wildcards_as_literal_text(self):
        html = self.php('page', {'q': '%_'})
        self.assertEqual(html.count('class="user-summary-row"'), 0)

    def test_ajax_save_returns_one_row_and_preserves_usage_and_assignments(self):
        result = json.loads(self.php('post', {'action': 'update', 'user_id': 1, 'display_name': 'Updated',
            'enabled': 1, 'ports': [19000, 19001], 'routes': ['Route-0', 'Route-1']}))
        self.assertTrue(result['success'], result)
        self.assertEqual(result['row'].count('class="user-summary-row"'), 1)
        self.assertIn('Updated', result['row'])
        self.assertEqual(int(result['statistics']['total']), 1000)
        with contextlib.closing(sqlite3.connect(self.path / 'users.db')) as database:
            self.assertEqual(database.execute('SELECT SUM(traffic_used_bytes) FROM user_ports WHERE user_id=1').fetchone()[0], 60)
            self.assertEqual(database.execute('SELECT COUNT(*) FROM user_routes WHERE user_id=1 AND active=1').fetchone()[0], 2)


def run_php(data, public, mode, request=None, body=None):
    environment = {**os.environ, 'IXR_USERS_DB': str(data / 'users.db'),
        'IXR_STATE_FILE': str(data / 'state.json'), 'IXR_EXPORT_FILE': str(data / 'export.json'),
        'IXR_IX_ROUTES_FILE': str(data / 'ix_routes.json'),
        'IXR_ADMIN_PASSWORD_FILE': str(data / 'admin_password_hash'),
        'IXR_ADMIN_SUB_SECRET': str(data / 'admin_sub_secret'),
        'IXR_ADMIN_FRONT_HOST': str(data / 'front_host'), 'IXR_ADMIN_PASSWORD': 'change-me',
        'IXR_TEST_DATA': str(data)}
    arguments = [PHP]
    if os.name == 'nt':
        arguments += ['-n', '-d', 'extension_dir=' + str(Path(PHP).parent / 'ext'), '-d', 'extension=pdo_sqlite']
    disabled = 'shell_exec,proc_open,proc_close,file_get_contents' if mode == 'ix-api' else 'shell_exec'
    result = subprocess.run(arguments + ['-d', 'disable_functions=' + disabled,
        str(Path(__file__).with_name('php_user_performance.php')), str(public), mode,
        json.dumps(request or {})], input=body if body is not None else '', capture_output=True,
        text=True, encoding='utf-8', env=environment, timeout=20)
    if result.returncode or result.stderr:
        raise AssertionError(result.stderr + result.stdout[:2000])
    return result.stdout
