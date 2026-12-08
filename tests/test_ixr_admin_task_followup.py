import contextlib
import io
import json
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import test_ixr_documented_bugs as fixtures
import test_ixr_pending_bugs as pending

admin = fixtures.admin
apply = fixtures.apply
dynamic = pending.dynamic


class ExitProbeConsistencyTests(unittest.TestCase):
    save_canonical = fixtures.DocumentedAdminTests.save_canonical
    apply_config = fixtures.DocumentedAdminTests.apply_config

    def setUp(self):
        fixtures.DocumentedAdminTests.setUp(self)
        self.stack.enter_context(patch.multiple(
            admin, PROBE_CACHE=self.path / 'probes.json', NODE_IP_CACHE=self.path / 'exit_ips.json',
            JOBS_DIR=self.path / 'jobs',
        ))
        self.stack.enter_context(patch.object(admin.JobQueue, 'submit', return_value={
            'id': 'probe-' + 'a' * 32, 'status': 'queued',
        }))
        self.stack.enter_context(patch.object(admin, 'file_profile', return_value=(0o600, None, None)))
        self.runtime = [dict(item) for item in self.outbounds]
        # The actual full-apply pipeline establishes the initial applied
        # catalog, using only substitutes for Xray/systemd and ownership.
        self.stack.enter_context(patch.multiple(
            apply, DATA=self.path, STATE=admin.STATE, OUTS=admin.OUTBOUNDS,
            IX_LEGACY=admin.IX_LEGACY, XRAY_CONFIG=self.path / 'config.json',
        ))
        with patch.object(apply.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='')), \
             patch.object(apply.shutil, 'chown'), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(apply.main(), 0)
        self.curl = self.stack.enter_context(patch.object(admin.subprocess, 'run', side_effect=self.measure))

    def measure(self, command, **_kwargs):
        port = int(command[command.index('--proxy') + 1].rsplit(':', 1)[1])
        node = next(item for item in self.runtime if item['probe_port'] == port)
        ip = '203.0.113.20' if node['remote_port'] == 8443 else '203.0.113.10'
        return subprocess.CompletedProcess(command, 0, stdout=ip)

    def apply_runtime(self, reason):
        # Run the real full application with the runtime switch modeled at
        # successful return; neither network nor service commands are executed.
        with patch.object(apply.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='')), \
             patch.object(apply.shutil, 'chown'), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(apply.main(), 0)
        self.runtime = admin.read_json(admin.OUTBOUNDS)

    def existing_node(self):
        return next(item for item in admin.panel_data()['nodes'] if item['tag'] == 'Existing')

    def test_saved_but_unapplied_node_is_not_probed_or_cached(self):
        self.outbounds[0]['remote_port'] = 8443
        self.save_canonical()
        self.assertEqual(self.runtime[0]['remote_port'], 443)
        with self.assertRaisesRegex(RuntimeError, '应用'):
            admin.test_node_ips()
        self.curl.assert_not_called()
        self.assertFalse(admin.NODE_IP_CACHE.exists())
        self.assertIn('待探测', self.existing_node()['exit_ip'])

    def test_config_task_paused_before_apply_does_not_label_old_runtime_as_new(self):
        saved, release = threading.Event(), threading.Event()
        errors = []

        def paused_apply(reason):
            saved.set()
            if not release.wait(5):
                raise RuntimeError('test did not release apply')
            self.apply_runtime(reason)

        def edit():
            try:
                admin.edit_node({'old_tag': 'Existing', 'remote_port': 8443})
            except Exception as error:
                errors.append(error)

        self.apply_mock.side_effect = paused_apply
        worker = threading.Thread(target=edit)
        worker.start()
        try:
            self.assertTrue(saved.wait(2))
            self.assertEqual(admin.read_json(admin.OUTBOUNDS)[0]['remote_port'], 8443)
            self.assertEqual(self.runtime[0]['remote_port'], 443)
            with self.assertRaisesRegex(RuntimeError, '应用'):
                admin.test_node_ips()
            self.curl.assert_not_called()
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(errors, errors)
        self.assertFalse(admin.NODE_IP_CACHE.exists())
        admin.test_node_ips()
        self.assertEqual(self.existing_node()['exit_ip'], '203.0.113.20')

    def test_apply_completed_during_probe_discards_results_and_can_be_retested(self):
        switched = False

        def change_while_measuring(command, **kwargs):
            nonlocal switched
            result = self.measure(command, **kwargs)
            if not switched:
                switched = True
                self.apply_mock.side_effect = self.apply_runtime
                admin.edit_node({'old_tag': 'Existing', 'remote_port': 8443})
            return result

        self.curl.side_effect = change_while_measuring
        with self.assertRaisesRegex(RuntimeError, '重新测试'):
            admin.test_node_ips()
        self.assertFalse(admin.NODE_IP_CACHE.exists())
        self.assertIn('待探测', self.existing_node()['exit_ip'])
        self.curl.side_effect = self.measure
        admin.test_node_ips()
        admin.PROBE_CACHE.write_text(json.dumps({'nodes': {'Existing': {
            'fingerprint': admin.node_fingerprint(self.runtime[0]), 'checked_at': int(time.time()),
            'landing_ip': '203.0.113.20', 'latency': '10ms',
        }}}), encoding='utf-8')
        node = self.existing_node()
        self.assertEqual(node['exit_ip'], '203.0.113.20')
        self.assertEqual(node['probe_result'], '一致')

    def test_disk_change_during_probe_is_not_published(self):
        def save_only(command, **kwargs):
            result = self.measure(command, **kwargs)
            self.outbounds[0]['remote_port'] = 8443
            self.save_canonical()
            return result

        self.curl.side_effect = save_only
        with self.assertRaisesRegex(RuntimeError, '重新测试'):
            admin.test_node_ips()
        self.assertFalse(admin.NODE_IP_CACHE.exists())

    def test_apply_still_running_after_probe_does_not_publish(self):
        started = False

        def begin_apply(command, **kwargs):
            nonlocal started
            result = self.measure(command, **kwargs)
            if not started:
                started = True
                apply.begin_probe_runtime_update()
            return result

        self.curl.side_effect = begin_apply
        with self.assertRaisesRegex(RuntimeError, '重新测试'):
            admin.test_node_ips()
        self.assertFalse(admin.NODE_IP_CACHE.exists())

    def test_generation_change_with_same_node_parameters_invalidates_old_probe(self):
        self.apply_mock.side_effect = self.apply_runtime
        changed = False

        def reapply(command, **kwargs):
            nonlocal changed
            result = self.measure(command, **kwargs)
            if not changed:
                changed = True
                self.apply_runtime('same configuration')
            return result

        self.curl.side_effect = reapply
        with self.assertRaisesRegex(RuntimeError, '重新测试'):
            admin.test_node_ips()
        self.assertFalse(admin.NODE_IP_CACHE.exists())

    def test_exit_cache_expires_and_old_cache_schema_is_ignored(self):
        admin.test_node_ips()
        self.assertEqual(self.existing_node()['exit_ip'], '203.0.113.10')
        with patch.object(admin.time, 'time', return_value=time.time() + 30 * 86400):
            self.assertIn('待探测', self.existing_node()['exit_ip'])
        admin.NODE_IP_CACHE.write_text(json.dumps({'version': 2, 'nodes': {'Existing': {
            'fingerprint': admin.node_fingerprint(self.outbounds[0], True),
            'checked_at': int(time.time()), 'ip': '203.0.113.99',
        }}}), encoding='utf-8')
        self.assertIn('待探测', self.existing_node()['exit_ip'])

    def test_network_work_does_not_hold_configuration_or_admin_lock(self):
        held = False
        original_lock = admin.config_file_lock

        @contextlib.contextmanager
        def track_lock(*args):
            nonlocal held
            with original_lock(*args):
                held = True
                try:
                    yield
                finally:
                    held = False

        def check(command, **kwargs):
            self.assertFalse(held)
            return self.measure(command, **kwargs)

        self.curl.side_effect = check
        with patch.object(admin, 'config_file_lock', track_lock), \
             patch.object(admin, 'open_lock', side_effect=AssertionError('network held admin lock')):
            self.assertTrue(admin.test_node_ips()['success'])

    def test_unconfirmed_runtime_after_upgrade_requires_apply_without_network(self):
        (self.path / 'probe_runtime.json').unlink()
        with self.assertRaisesRegex(RuntimeError, '先应用 Xray'):
            admin.test_node_ips()
        self.curl.assert_not_called()
        self.assertFalse(admin.NODE_IP_CACHE.exists())


class AppliedProbeCatalogTests(unittest.TestCase):
    setUp = pending.EmptyPortsTests.setUp

    def test_failed_full_apply_does_not_confirm_probe_catalog(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(apply.main(), 0)
        with patch.object(apply.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, stdout='rejected')), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertNotEqual(apply.main(), 0)
        self.assertFalse(apply.probe_runtime_state()['ready'])

    def test_dynamic_no_change_confirms_applied_probe_catalog(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        desired = dynamic.build_desired_config()
        with patch.object(dynamic, 'file_lock', side_effect=lambda _path: contextlib.nullcontext()), \
             patch.object(dynamic, 'XRAY_CONFIG', self.path / 'current.json'), \
             patch.object(dynamic, 'service_active', return_value=True), \
             patch.object(dynamic, 'validate_config'), patch.object(dynamic, 'write_status'), \
             contextlib.redirect_stdout(io.StringIO()):
            (self.path / 'current.json').write_text(json.dumps(desired), encoding='utf-8')
            self.assertEqual(dynamic.smart_apply('fixture'), 0)
        state = apply.probe_runtime_state()
        self.assertTrue(state['ready'])
        self.assertEqual(set(state['nodes']), {'Existing'})

    def test_dynamic_apply_confirms_only_after_successful_runtime_change(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        catalog = []
        original_build = dynamic.build_desired_config

        def transition(_old, _new):
            self.assertFalse(apply.probe_runtime_state()['ready'])
            # A later disk edit must not be published as if it was applied.
            apply.OUTS.write_text('[]', encoding='utf-8')

        def capture(outbounds):
            result = original_build(outbounds)
            catalog.extend(outbounds)
            return result

        with patch.object(dynamic, 'file_lock', side_effect=lambda _path: contextlib.nullcontext()), \
             patch.object(dynamic, 'XRAY_CONFIG', self.path / 'current.json'), \
             patch.object(dynamic, 'service_active', return_value=True), \
             patch.object(dynamic, 'validate_config'), patch.object(dynamic, 'write_status'), \
             patch.object(dynamic, 'validate_dynamic_sections'), \
             patch.object(dynamic, 'ensure_dynamic_routing_supported'), patch.object(dynamic, 'runtime_tags'), \
             patch.object(dynamic, 'build_desired_config', side_effect=capture), \
             patch.object(dynamic, 'apply_runtime_transition', side_effect=transition), \
             patch.object(dynamic, 'install_config'), contextlib.redirect_stdout(io.StringIO()):
            (self.path / 'current.json').write_text('{"outbounds": []}', encoding='utf-8')
            self.assertEqual(dynamic.smart_apply('fixture'), 0)
        state = apply.probe_runtime_state()
        self.assertTrue(state['ready'])
        self.assertEqual(state['nodes'], {
            'Existing': apply.exit_probe_fingerprint(catalog[0]['managed']),
        })
        self.assertEqual(apply.read_json(apply.OUTS), [])

    def test_failed_dynamic_apply_leaves_probe_runtime_unconfirmed(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        with patch.object(dynamic, 'file_lock', side_effect=lambda _path: contextlib.nullcontext()), \
             patch.object(dynamic, 'XRAY_CONFIG', self.path / 'current.json'), \
             patch.object(dynamic, 'service_active', return_value=True), \
             patch.object(dynamic, 'validate_config'), patch.object(dynamic, 'write_status'), \
             patch.object(dynamic, 'validate_dynamic_sections'), \
             patch.object(dynamic, 'ensure_dynamic_routing_supported'), patch.object(dynamic, 'runtime_tags'), \
             patch.object(dynamic, 'apply_runtime_transition', side_effect=[RuntimeError('dynamic rejected'), None]):
            (self.path / 'current.json').write_text('{"outbounds": []}', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'dynamic rejected'):
                dynamic.smart_apply('fixture')
        self.assertFalse(apply.probe_runtime_state()['ready'])


if __name__ == '__main__':
    unittest.main()
