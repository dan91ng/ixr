import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

BIN_DIR = Path(__file__).resolve().parents[1] / 'src' / 'ixr-manager' / 'bin'
sys.path.insert(0, str(BIN_DIR))
import ixr_apply as apply
import test_ixr_documented_bugs as fixtures

with patch.dict(sys.modules, {
    name: types.ModuleType(name) for name in ('fcntl',)
    if importlib.util.find_spec(name) is None
}):
    import ixr_admin_apply as dynamic


class EmptyPortsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(
            apply, DATA=self.path, STATE=self.path / 'state.json', OUTS=self.path / 'outbounds.json',
            HEALTH=self.path / 'health.json', USERS_DB=self.path / 'users.db',
            IX_LEGACY=self.path / 'ix_legacy.json', XRAY_CONFIG=self.path / 'config.json',
        ))
        outbound = apply.normalize_managed_outbound({
            'name': 'Existing', 'address': '192.0.2.10', 'remote_port': 443,
            'probe_port': 19010, 'id': '00000000-0000-4000-8000-000000000001',
        })
        self.stack.enter_context(patch.object(apply, 'discover_outbounds', return_value=[
            apply.xray_config_from_managed(outbound, outbound['tag']),
        ]))
        # The real discovery output retains the managed metadata for probes.
        self.stack.enter_context(patch.object(apply, 'managed_outbounds', return_value=[outbound]))
        apply.IX_LEGACY.write_text(json.dumps({'version': 1, 'inbounds': [{
            'tag': 'mixed', 'port': 10183, 'protocol': 'vmess', 'settings': {'clients': []},
        }]}), encoding='utf-8')
        self.stack.enter_context(patch.object(apply.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, stdout='')))
        self.stack.enter_context(patch.object(apply.shutil, 'chown'))

    def assert_no_ixr(self, config):
        tags = {inbound['tag'] for inbound in config['inbounds']}
        self.assertFalse(any(tag.startswith('in-') for tag in tags), tags)
        self.assertIn('mixed', tags)
        self.assertIn('api', tags)
        self.assertIn(19010, [inbound['port'] for inbound in config['inbounds']])

    def test_dynamic_apply_preserves_explicit_empty_ports(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        self.assert_no_ixr(dynamic.build_desired_config())
        self.assertEqual(apply.read_json(apply.STATE)['ports'], [])

    def test_full_apply_preserves_explicit_empty_ports(self):
        apply.STATE.write_text('{"ports": []}', encoding='utf-8')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(apply.main(), 0)
        self.assert_no_ixr(apply.read_json(apply.XRAY_CONFIG))
        self.assertEqual(apply.read_json(apply.STATE)['ports'], [])

    def test_missing_state_still_initializes_default_ports(self):
        for full in (False, True):
            with self.subTest(full=full):
                apply.STATE.unlink(missing_ok=True)
                with contextlib.redirect_stdout(io.StringIO()):
                    if full:
                        self.assertEqual(apply.main(), 0)
                        config = apply.read_json(apply.XRAY_CONFIG)
                        self.assertEqual([item['port'] for item in apply.read_json(apply.STATE)['ports']], [10186, 10187])
                    else:
                        config = dynamic.build_desired_config()
                self.assertTrue({'in-10186', 'in-10187'}.issubset({item['tag'] for item in config['inbounds']}))


PHP_BIN = os.environ.get('IXR_TEST_PHP') or shutil.which('php')


@unittest.skipUnless(PHP_BIN, 'Set IXR_TEST_PHP to a PHP CLI executable for POST and cross-process locking tests')
class PhpAdminTests(unittest.TestCase):
    setUp = fixtures.DocumentedAdminTests.setUp
    save_canonical = fixtures.DocumentedAdminTests.save_canonical
    apply_config = fixtures.DocumentedAdminTests.apply_config

    def php_request(self, request, wait=True, unreadable=None):
        request_file = self.path / (uuid.uuid4().hex + '.json')
        request_file.write_text(json.dumps(request), encoding='utf-8')
        process = subprocess.Popen([
            PHP_BIN, '-n', '-d', 'disable_functions=shell_exec' + (',file_get_contents' if unreadable else ''),
            str(Path(__file__).with_name('php_admin_request.php')), str(request_file),
            str(BIN_DIR.parent / 'public' / 'admin.php'),
        ], env={**os.environ, 'IXR_DATA': str(self.path), 'IXR_ADMIN_PASSWORD': 'change-me',
                'IXR_TEST_UNREADABLE': str(unreadable or '')},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        self.addCleanup(self.close_process, process)
        if wait:
            return self.finish_request(process)
        return process, Path(str(request_file) + '.started')

    @staticmethod
    def close_process(process):
        if process.poll() is None:
            process.kill()
        process.communicate()

    def finish_request(self, process):
        stdout, stderr = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr + stdout)
        self.assertEqual(stderr, '')
        result = json.loads(stdout)
        self.assertIsNone(result['error'], result)
        return result

    def build_dynamic_config(self):
        with patch.multiple(
            apply, DATA=self.path, STATE=fixtures.admin.STATE,
            OUTS=fixtures.admin.OUTBOUNDS, IX_LEGACY=fixtures.admin.IX_LEGACY,
        ):
            return dynamic.build_desired_config()

    def test_add_port_rejects_all_listener_conflicts_without_saving_or_scheduling(self):
        export_file = self.path / 'export.json'
        export_file.write_text('{"aliases":{"19001":"Original"}}', encoding='utf-8')
        before = {path: path.read_bytes() for path in (fixtures.admin.STATE, export_file)}
        for port in (19001, 10183, 19002, 19010, 19011, 10085, 10185, 10198, 10199):
            with self.subTest(port=port):
                result = self.php_request({'act': 'add_port', 'port': port})
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertIn(str(port), result['flash']['body'])
                self.assertIn('占用', result['flash']['body'])
                self.assertEqual(before, {path: path.read_bytes() for path in before})
                self.assertFalse((self.path / 'scheduled.log').exists())
                self.apply_config('rejected port')
                listeners = [item['port'] for item in self.applied[-1]['inbounds']]
                self.assertEqual(len(listeners), len(set(listeners)))

    def test_add_free_port_saves_alias_and_schedules_valid_config(self):
        self.php_request({'act': 'add_port', 'port': 19020})
        state = fixtures.admin.read_json(fixtures.admin.STATE)
        self.assertEqual([item['port'] for item in state['ports']], [19001, 19020])
        self.assertEqual(apply.read_json(self.path / 'export.json')['aliases']['19020'], 'IXR-19020')
        self.assertTrue((self.path / 'scheduled.log').is_file())
        self.apply_config('added port')
        listeners = [item['port'] for item in self.applied[-1]['inbounds']]
        self.assertIn(19020, listeners)
        self.assertEqual(len(listeners), len(set(listeners)))

    def test_pure_ixr_adds_free_port_without_legacy_catalog(self):
        fixtures.admin.IX_LEGACY.unlink()
        export_file = self.path / 'export.json'
        export_file.write_text('{"aliases":{"19001":"Original"}}', encoding='utf-8')
        before = self.build_dynamic_config()
        self.assertNotIn(19020, [item['port'] for item in before['inbounds']])
        self.assertNotIn('mixed', [item['tag'] for item in before['inbounds']])

        result = self.php_request({'act': 'add_port', 'port': 19020})
        self.assertIn('已添加端口 19020', result['flash']['title'])
        state = fixtures.admin.read_json(fixtures.admin.STATE)
        self.assertEqual([item['port'] for item in state['ports']], [19001, 19020])
        self.assertEqual(apply.read_json(export_file)['aliases'], {
            '19001': 'Original', '19020': 'IXR-19020',
        })
        self.assertEqual(len((self.path / 'scheduled.log').read_text(encoding='utf-8').splitlines()), 1)
        config = self.build_dynamic_config()
        listeners = [item['port'] for item in config['inbounds']]
        self.assertEqual(listeners.count(19020), 1)
        self.assertEqual(len(listeners), len(set(listeners)))
        self.assertNotIn('mixed', [item['tag'] for item in config['inbounds']])
        self.assertFalse(fixtures.admin.IX_LEGACY.exists())

    def test_pure_ixr_rejects_listener_conflicts_without_legacy_catalog(self):
        fixtures.admin.IX_LEGACY.unlink()
        export_file = self.path / 'export.json'
        export_file.write_text('{"aliases":{"19001":"Original"}}', encoding='utf-8')
        before = {path: path.read_bytes() for path in (fixtures.admin.STATE, export_file)}
        for port in (19001, 19010, 19011, 10085, 10185, 10198, 10199):
            with self.subTest(port=port):
                result = self.php_request({'act': 'add_port', 'port': port})
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertIn(str(port), result['flash']['body'])
                self.assertIn('占用', result['flash']['body'])
                self.assertNotIn('无法确认', result['flash']['body'])
                self.assertEqual(before, {path: path.read_bytes() for path in before})
                self.assertFalse((self.path / 'scheduled.log').exists())
                self.assertFalse((self.path / 'apply_status.json').exists())
        listeners = [item['port'] for item in self.build_dynamic_config()['inbounds']]
        self.assertEqual(len(listeners), len(set(listeners)))
        self.assertFalse(fixtures.admin.IX_LEGACY.exists())

    def test_unreadable_listener_catalog_rejects_add_without_writing(self):
        self.legacy['shared_port'] = 19003
        self.legacy['inbounds'][0]['port'] = 19003
        self.save_canonical()
        export_file = self.path / 'export.json'
        export_file.write_text('{"aliases":{"19001":"Original"}}', encoding='utf-8')
        before = {path: path.read_bytes() for path in (fixtures.admin.STATE, export_file)}
        for catalog, port in ((fixtures.admin.IX_LEGACY, 19003), (fixtures.admin.OUTBOUNDS, 19010)):
            with self.subTest(catalog=catalog.name):
                result = self.php_request({'act': 'add_port', 'port': port}, unreadable=catalog)
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertIn('无法确认', result['flash']['body'])
                self.assertEqual(before, {path: path.read_bytes() for path in before})
                self.assertFalse((self.path / 'scheduled.log').exists())
                self.assertFalse((self.path / 'apply_status.json').exists())
                self.apply_config('unreadable catalog rejected')
                listeners = [item['port'] for item in self.applied[-1]['inbounds']]
                self.assertEqual(len(listeners), len(set(listeners)))

        # Once catalog reads work again, a free port must remain usable with
        # the nondefault legacy shared listener still present.
        self.php_request({'act': 'add_port', 'port': 19020})
        self.apply_config('catalog access restored')
        listeners = [item['port'] for item in self.applied[-1]['inbounds']]
        self.assertIn(19003, listeners)
        self.assertIn(19020, listeners)
        self.assertEqual(len(listeners), len(set(listeners)))

    def test_invalid_legacy_catalog_rejects_add(self):
        before = fixtures.admin.STATE.read_bytes()
        for content in ('', '{invalid', 'null', '{}', '{"version":1,"inbounds":"invalid"}'):
            with self.subTest(content=content):
                fixtures.admin.IX_LEGACY.write_text(content, encoding='utf-8')
                result = self.php_request({'act': 'add_port', 'port': 19003})
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertIn('无法确认', result['flash']['body'])
                self.assertEqual(fixtures.admin.STATE.read_bytes(), before)
                self.assertFalse((self.path / 'export.json').exists())
                self.assertFalse((self.path / 'scheduled.log').exists())

    def test_invalid_probe_catalog_rejects_add(self):
        before = fixtures.admin.STATE.read_bytes()
        for content in (None, '{}', 'null', '["invalid"]', '[{"name":"Invalid"}]'):
            with self.subTest(content=content):
                if content is None:
                    fixtures.admin.OUTBOUNDS.unlink()
                else:
                    fixtures.admin.OUTBOUNDS.write_text(content, encoding='utf-8')
                result = self.php_request({'act': 'add_port', 'port': 19003})
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertIn('无法确认', result['flash']['body'])
                self.assertEqual(fixtures.admin.STATE.read_bytes(), before)
                self.assertFalse((self.path / 'export.json').exists())
                self.assertFalse((self.path / 'scheduled.log').exists())

    def test_rejected_port_does_not_normalize_or_rewrite_older_rules(self):
        self.state['ports'][0]['rules'] = [{'name': 'Older rule', 'outbound': 'Other'}]
        self.save_canonical()
        before = fixtures.admin.STATE.read_bytes()
        self.php_request({'act': 'add_port', 'port': 10183})
        self.assertEqual(fixtures.admin.STATE.read_bytes(), before)
        self.assertFalse((self.path / 'export.json').exists())
        self.assertFalse((self.path / 'scheduled.log').exists())

    def test_add_port_rejects_invalid_numbers_without_saving(self):
        before = fixtures.admin.STATE.read_bytes()
        for port in ('', 0, -1, 65536, '19020x', '19.5'):
            with self.subTest(port=port):
                result = self.php_request({'act': 'add_port', 'port': port})
                self.assertIn('端口添加失败', result['flash']['title'])
                self.assertEqual(fixtures.admin.STATE.read_bytes(), before)
                self.assertFalse((self.path / 'export.json').exists())
                self.assertFalse((self.path / 'scheduled.log').exists())

    def test_delete_last_port_saves_empty_list_and_removes_alias(self):
        (self.path / 'export.json').write_text('{"aliases":{"19001":"Original"}}', encoding='utf-8')
        self.php_request({'act': 'delete_port', 'port': 19001})
        self.assertEqual(fixtures.admin.read_json(fixtures.admin.STATE)['ports'], [])
        self.assertNotIn('19001', apply.read_json(self.path / 'export.json')['aliases'])
        self.apply_config('deleted last port')
        self.assertFalse(any(item['tag'].startswith('in-') for item in self.applied[-1]['inbounds']))

    def test_rollback_window_blocks_php_editor_until_restored_state_is_saved(self):
        admin = fixtures.admin
        self.state['ports'][0]['rules'] = [
            {'id': 'existing', 'name': 'Existing rule', 'domains': 'domain:existing.test', 'ips': '', 'outbound': 'Existing'},
            {'id': 'other', 'name': 'Other rule', 'domains': 'domain:before.test', 'ips': '', 'outbound': 'Other'},
        ]
        self.save_canonical()
        original_write = admin.atomic_write_bytes
        restoring = False
        editor = None

        def edit_request(domain):
            return {'act': 'save_rule', 'port': 19001, 'rule_id': 'other',
                    'name': 'Other rule', 'domains': domain, 'outbound': 'Other'}

        def pause_rollback_write(path, *args):
            nonlocal editor
            if restoring and path == admin.STATE:
                editor, ready = self.php_request(edit_request('domain:second-edit.test'), wait=False)
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(ready.exists(), 'PHP request did not start')
                # It has reached the POST handler, but cannot finish reading
                # and writing state while rollback owns the shared lock.
                with self.assertRaises(subprocess.TimeoutExpired):
                    editor.wait(timeout=0.25)
                self.assertEqual(admin.read_json(admin.STATE)['ports'][0]['rules'][0]['domains'], 'domain:first-edit.test')
            return original_write(path, *args)

        def fail_after_first_edit(reason):
            nonlocal restoring
            if reason != 'IX Admin 失败自动恢复':
                self.php_request(edit_request('domain:first-edit.test'))
                restoring = True
                raise RuntimeError('fixture apply failed')
            self.assertIsNotNone(editor)
            self.finish_request(editor)
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_first_edit
        with patch.object(admin, 'atomic_write_bytes', side_effect=pause_rollback_write):
            with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
                admin.delete_node({'tag': 'Existing'})
        rules = admin.read_json(admin.STATE)['ports'][0]['rules']
        self.assertEqual([item['id'] for item in rules], ['existing', 'other'])
        self.assertEqual(rules[0], self.state['ports'][0]['rules'][0])
        self.assertEqual(rules[1]['domains'], 'domain:second-edit.test')
        self.assertEqual(len((self.path / 'scheduled.log').read_text(encoding='utf-8').splitlines()), 2)
        generated = {item.get('ruleTag'): item for item in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['Existing rule']['outboundTag'], 'p19001-via-Existing')
        self.assertEqual(generated['Other rule']['domain'], ['domain:second-edit.test'])


if __name__ == '__main__':
    unittest.main()
