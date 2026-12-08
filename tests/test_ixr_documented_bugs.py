import base64
import contextlib
import copy
import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

BIN_DIR = Path(__file__).resolve().parents[1] / 'src' / 'ixr-manager' / 'bin'
sys.path.insert(0, str(BIN_DIR))
import ixr_apply as apply
import ixr_health_check as health

# Windows lacks these POSIX modules. These tests exercise the real JSON mutation
# and configuration code; host locking and file ownership are outside their scope.
missing_posix = {
    name: types.ModuleType(name) for name in ('fcntl', 'grp', 'pwd')
    if importlib.util.find_spec(name) is None
}
with patch.dict(sys.modules, missing_posix):
    import ixr_admin_xray as admin


def node(name, probe_port):
    return apply.normalize_managed_outbound({
        'name': name, 'address': '192.0.2.10', 'remote_port': 443,
        'probe_port': probe_port, 'id': '00000000-0000-4000-8000-000000000001',
    })


class DocumentedHealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(
            health, DATA=self.path, OUTS=self.path / 'outbounds.json',
            HEALTH=self.path / 'health.json',
        ))
        self.stack.enter_context(patch.object(health, 'STATE', self.path / 'state.json', create=True))
        self.stack.enter_context(patch.object(apply, 'HEALTH', health.HEALTH))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.outbounds = [node('A-DN42', 19010), node('B-DN42', 19011)]
        self.state = {'ports': [{'port': 19001, 'rules': []}]}
        self.save(health.OUTS, self.outbounds)
        self.save(health.STATE, self.state)
        self.save(health.HEALTH, {'nodes': {
            item['name']: {'status': 'healthy'} for item in self.outbounds
        }})
        self.failed = set()
        self.stack.enter_context(patch.object(health, 'probe_node', side_effect=self.probe))
        self.applied_selectors = []
        self.runner = self.stack.enter_context(patch.object(
            health.subprocess, 'run', side_effect=self.apply_config,
        ))

    @staticmethod
    def save(path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def probe(self, outbound):
        ok = outbound['name'] not in self.failed
        return ok, 0.01 if ok else None, [], None, {}

    def selectors(self):
        outbounds = [apply.xray_config_from_managed(item, item['tag']) for item in self.outbounds]
        config = apply.build_config(self.state, outbounds)
        return next(
            item['selector'] for item in config['routing']['balancers']
            if item['tag'] == 'dn42-auto-dns'
        )

    def apply_config(self, *args, **kwargs):
        self.applied_selectors.append(self.selectors())
        return subprocess.CompletedProcess(args[0], 0, stdout='fixture')

    def test_dn42_warning_and_recovery_apply_changed_selectors(self):
        self.assertEqual(self.selectors(), ['via-A-DN42', 'via-B-DN42'])
        self.failed = {'A-DN42'}
        self.assertEqual(health.main(), 0)
        self.assertEqual(self.selectors(), ['via-B-DN42'])
        self.failed.clear()
        self.assertEqual(health.main(), 0)
        self.assertEqual(self.applied_selectors, [
            ['via-B-DN42'], ['via-A-DN42', 'via-B-DN42'],
        ])

    def test_dn42_selector_change_retries_after_failed_apply(self):
        self.failed = {'A-DN42'}
        self.runner.side_effect = [
            subprocess.CompletedProcess(['ixr-apply'], 1, stdout='fixture'),
            subprocess.CompletedProcess(['ixr-apply'], 0, stdout='fixture'),
        ]
        self.assertEqual(health.main(), 1)
        self.assertTrue(health.read_json(health.HEALTH, {})['apply_pending'])
        self.assertEqual(health.main(), 0)
        self.assertFalse(health.read_json(health.HEALTH, {})['apply_pending'])
        self.assertEqual(self.runner.call_count, 2)

    def test_latency_and_probe_time_changes_do_not_apply_config(self):
        self.assertEqual(health.main(), 0)
        self.assertEqual(health.main(), 0)
        self.runner.assert_not_called()

    def test_ordinary_warning_does_not_apply_when_members_are_unchanged(self):
        self.outbounds.append(node('Ordinary', 19012))
        self.save(health.OUTS, self.outbounds)
        previous = health.read_json(health.HEALTH, {})
        previous['nodes']['Ordinary'] = {'status': 'healthy'}
        self.save(health.HEALTH, previous)
        self.failed = {'Ordinary'}
        self.assertEqual(health.main(), 0)
        self.runner.assert_not_called()

    def test_all_dn42_warnings_keep_nonisolated_fallback_members(self):
        self.failed = {'A-DN42', 'B-DN42'}
        self.assertEqual(health.main(), 0)
        self.assertEqual(self.selectors(), ['via-A-DN42', 'via-B-DN42'])
        self.runner.assert_not_called()

    def test_dn42_keyword_pool_uses_the_same_membership_rules(self):
        self.outbounds = [node('Alpha', 19010), node('Beta', 19011)]
        self.state['smart_pools'] = [{
            'id': 'private', 'name': 'Private', 'keyword': 'DN42',
            'members': ['Alpha', 'Beta'],
        }]
        self.save(health.OUTS, self.outbounds)
        self.save(health.STATE, self.state)
        self.save(health.HEALTH, {'nodes': {
            item['name']: {'status': 'healthy'} for item in self.outbounds
        }})
        self.failed = {'Alpha'}
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess(['ixr-apply'], 0, stdout='fixture')
        self.assertEqual(health.main(), 0)
        self.runner.assert_called_once()


class DocumentedAdminTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.multiple(
            admin, DATA=self.path, OUTBOUNDS=self.path / 'outbounds.json',
            STATE=self.path / 'state.json', IX_LEGACY=self.path / 'ix_legacy.json',
            IX_ROUTES=self.path / 'ix_routes.json', USERS_DB=self.path / 'users.db',
            VISIBILITY_FILE=self.path / 'visibility.json',
        ))
        self.stack.enter_context(patch.object(admin.os, 'chown', create=True))
        self.stack.enter_context(patch.object(admin, 'front_host', return_value='proxy.example.test'))
        self.stack.enter_context(patch.multiple(
            apply, HEALTH=self.path / 'health.json', USERS_DB=admin.USERS_DB,
        ))
        self.outbounds = [node('Existing', 19010), node('Other', 19011)]
        self.state = {
            'ports': [{'port': 19001, 'rules': []}], 'smart_pools': [],
        }
        self.legacy = {
            'version': 1, 'shared_tag': 'mixed', 'shared_port': 10183,
            'inbounds': [{
                'tag': 'mixed', 'port': 10183, 'protocol': 'vmess',
                'settings': {'clients': []},
            }, {
                'tag': 'legacy-extra', 'port': 19002, 'protocol': 'socks',
                'settings': {},
            }],
            'legacy_routes': [], 'global_rules': [],
        }
        self.routes = {'version': 1, 'routes': []}
        self.save_canonical()
        self.applied = []
        self.apply_mock = self.stack.enter_context(patch.object(
            admin, 'apply_xray', side_effect=self.apply_config,
        ))
        self.write_mock = self.stack.enter_context(patch.object(
            admin, 'write_canonical', wraps=admin.write_canonical,
        ))

    def save_canonical(self):
        for path, value in (
            (admin.OUTBOUNDS, self.outbounds), (admin.STATE, self.state),
            (admin.IX_LEGACY, self.legacy), (admin.IX_ROUTES, self.routes),
            (admin.VISIBILITY_FILE, {}),
        ):
            path.write_text(json.dumps(value), encoding='utf-8')

    def apply_config(self, reason):
        outbounds, state, legacy, _routes = admin.load_canonical()
        exits = [
            apply.xray_config_from_managed(clean, clean['tag'])
            for clean in map(apply.normalize_managed_outbound, outbounds)
        ]
        self.applied.append(apply.build_config(
            state, exits, ix_legacy=legacy, ix_assignments=apply.active_ix_assignments(),
        ))

    def create_users_database(self):
        migrations = BIN_DIR.parent / 'migrations'
        with contextlib.closing(sqlite3.connect(admin.USERS_DB)) as database:
            for name in ('001_users.sql', '002_ix_routes.sql'):
                database.executescript((migrations / name).read_text(encoding='utf-8'))
            database.execute('''
                INSERT INTO users(username, display_name, password_hash, subscription_token, created_at, updated_at)
                VALUES ('fixture', 'Fixture', 'unused', 'unused', 'before', 'before')
            ''')
            for index, outbound in enumerate(self.outbounds, start=1):
                database.execute('''
                    INSERT INTO user_routes(user_id, route_code, display_name, outbound_tag, uuid,
                                            xray_email, assigned_at, updated_at)
                    VALUES (1, ?, ?, ?, ?, ?, 'before', 'before')
                ''', (outbound['name'], outbound['name'], outbound['tag'],
                      f'00000000-0000-4000-8000-{index:012d}', f'route-{index}@ixr.local'))
            database.commit()

    def read_database(self, query):
        with contextlib.closing(sqlite3.connect(admin.USERS_DB)) as database:
            return database.execute(query).fetchall()

    def prepare_legacy_bindings(self):
        self.routes['routes'] = [
            {'route_code': item['name'], 'outbound_tag': item['tag']}
            for item in self.outbounds
        ]
        self.legacy['inbounds'][0]['settings']['clients'] = [{
            'id': '00000000-0000-4000-8000-000000000003', 'email': 'fixture@example.test',
        }]
        self.save_canonical()

    def create(self, probe_port):
        return admin.create_node({
            'name': 'New', 'address': '192.0.2.20', 'remote_port': 443,
            'id': '00000000-0000-4000-8000-000000000002',
            'probe_port': probe_port, 'enable_ix': False,
        })

    def assert_rejected_before_apply(self, operation):
        before = {path: path.read_bytes() for path in (
            admin.OUTBOUNDS, admin.STATE, admin.IX_LEGACY,
            admin.IX_ROUTES, admin.VISIBILITY_FILE,
        )}
        with self.assertRaisesRegex(RuntimeError, '本地探测端口.*(占用|预留)'):
            operation()
        self.write_mock.assert_not_called()
        self.apply_mock.assert_not_called()
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_create_rejects_all_configured_and_reserved_listener_ports(self):
        for port in (19010, 19011, 19001, 10183, 19002, 10085, 10185, 10198, 10199):
            with self.subTest(port=port):
                self.save_canonical()
                self.write_mock.reset_mock()
                self.apply_mock.reset_mock()
                self.assert_rejected_before_apply(lambda: self.create(port))

    def test_edit_rejects_other_listeners_before_writing(self):
        for port in (19011, 19001, 10183, 19002, 10085, 10185, 10198, 10199):
            with self.subTest(port=port):
                self.save_canonical()
                self.write_mock.reset_mock()
                self.apply_mock.reset_mock()
                self.assert_rejected_before_apply(lambda: admin.edit_node({
                    'old_tag': 'Existing', 'probe_port': port,
                }))

    def test_edit_can_keep_its_own_probe_port(self):
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'probe_port': 19010})['success'])
        self.assertEqual(admin.read_json(admin.OUTBOUNDS)[0]['probe_port'], 19010)
        self.apply_mock.assert_called_once()

    def test_free_manual_port_is_accepted_on_create_and_edit(self):
        self.assertTrue(self.create(19012)['success'])
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'probe_port': 19013})['success'])
        ports = [item['port'] for item in self.applied[-1]['inbounds']]
        self.assertEqual(len(ports), len(set(ports)))

    def test_blank_create_and_edit_automatically_avoid_used_ports(self):
        self.state['ports'].append({'port': 31200, 'rules': []})
        self.outbounds[1].update(probe_port=31201, port=31201)
        self.legacy['inbounds'].append({
            'tag': 'legacy-auto-range', 'port': 31202, 'protocol': 'socks', 'settings': {},
        })
        self.save_canonical()
        self.assertTrue(self.create('')['success'])
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'probe_port': ''})['success'])
        ports = [item['port'] for item in self.applied[-1]['inbounds']]
        self.assertEqual(len(ports), len(set(ports)))
        saved = {item['name']: item for item in admin.read_json(admin.OUTBOUNDS)}
        self.assertEqual(saved['New']['probe_port'], 31203)
        self.assertEqual(saved['Existing']['probe_port'], 31204)

    def test_edit_does_not_exempt_a_conflicting_port_just_because_it_is_its_own(self):
        self.outbounds[0].update(probe_port=19001, port=19001)
        self.save_canonical()
        self.assert_rejected_before_apply(lambda: admin.edit_node({'old_tag': 'Existing'}))

    def test_rename_updates_name_and_tag_global_rules_and_preserves_other_fields(self):
        self.legacy['global_rules'] = [
            {'type': 'field', 'domain': ['domain:example.test'], 'outboundTag': 'Existing', 'ruleTag': 'by-name'},
            {'type': 'field', 'ip': ['192.0.2.0/24'], 'outboundTag': 'via-Existing', 'ruleTag': 'by-tag'},
            {'type': 'field', 'network': 'udp', 'outboundTag': 'via-Other', 'ruleTag': 'unrelated'},
            {'type': 'field', 'port': '53', 'outboundTag': 'direct', 'ruleTag': 'builtin'},
        ]
        self.state['ports'][0]['rules'] = [{
            'name': 'IXR rule', 'domains': 'domain:example.test', 'outbound': 'Existing',
        }]
        self.state['smart_pools'] = [{
            'id': 'custom', 'name': 'Custom', 'members': ['Existing', 'Other'],
        }]
        self.save_canonical()
        self.apply_config('before rename')
        expected = copy.deepcopy(self.legacy['global_rules'])
        expected[0]['outboundTag'] = 'via-New'
        expected[1]['outboundTag'] = 'via-New'
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'name': 'New'})['success'])
        saved = admin.read_json(admin.IX_LEGACY)
        self.assertEqual(saved['global_rules'], expected)
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['by-name']['outboundTag'], 'via-New')
        self.assertEqual(generated['by-tag']['outboundTag'], 'via-New')
        self.assertEqual(generated['unrelated']['outboundTag'], 'via-Other')
        state = admin.read_json(admin.STATE)
        self.assertEqual(state['ports'][0]['rules'][0]['outbound'], 'New')
        self.assertEqual(state['smart_pools'][0]['members'], ['New', 'Other'])

    def test_rename_failure_restores_global_rules_and_outbound_files(self):
        self.legacy['global_rules'] = [{
            'type': 'field', 'domain': ['domain:example.test'],
            'outboundTag': 'via-Existing',
        }]
        self.save_canonical()
        self.apply_mock.side_effect = [RuntimeError('fixture apply failed'), None]
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.edit_node({'old_tag': 'Existing', 'name': 'New'})
        self.assertEqual(admin.read_json(admin.IX_LEGACY), self.legacy)
        self.assertEqual(admin.read_json(admin.OUTBOUNDS), self.outbounds)
        self.assertEqual(self.apply_mock.call_count, 2)

    def test_rename_preserves_builtin_global_outbounds_with_the_same_node_name(self):
        self.outbounds[0].update(name='direct', tag='via-direct')
        self.legacy['global_rules'] = [
            {'type': 'field', 'port': '53', 'outboundTag': 'direct'},
            {'type': 'field', 'port': '443', 'outboundTag': 'via-direct'},
        ]
        self.save_canonical()
        self.assertTrue(admin.edit_node({'old_tag': 'direct', 'name': 'New'})['success'])
        rules = admin.read_json(admin.IX_LEGACY)['global_rules']
        self.assertEqual([rule['outboundTag'] for rule in rules], ['direct', 'via-New'])

    def test_rename_distinguishes_source_tag_from_another_node_name(self):
        self.outbounds[1].update(name='via-Existing', tag='via-via-Existing')
        self.legacy['global_rules'] = [
            {'type': 'field', 'port': '80', 'outboundTag': 'Existing'},
            {'type': 'field', 'port': '443', 'outboundTag': 'via-Existing'},
            {'type': 'field', 'port': '22', 'outboundTag': 'via-via-Existing'},
        ]
        self.save_canonical()
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'name': 'New'})['success'])
        rules = admin.read_json(admin.IX_LEGACY)['global_rules']
        self.assertEqual([rule['outboundTag'] for rule in rules], ['via-New', 'via-New', 'via-via-Existing'])
        rules = [rule for rule in self.applied[-1]['routing']['rules'] if rule.get('port') in ('80', '443', '22')]
        self.assertEqual([rule['outboundTag'] for rule in rules], ['via-New', 'via-New', 'via-via-Existing'])

    def test_rename_target_tag_is_not_reinterpreted_as_another_node_name(self):
        self.outbounds[1].update(name='via-New', tag='via-via-New')
        self.legacy['global_rules'] = [
            {'type': 'field', 'port': '80', 'outboundTag': 'Existing', 'ruleTag': 'by-name'},
            {'type': 'field', 'port': '443', 'outboundTag': 'via-Existing', 'ruleTag': 'by-tag'},
            {'type': 'field', 'port': '22', 'outboundTag': 'via-via-New', 'ruleTag': 'other-node'},
        ]
        self.save_canonical()
        self.apply_config('before rename')
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'name': 'New'})['success'])
        rules = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(rules['by-name']['outboundTag'], 'via-New')
        self.assertEqual(rules['by-tag']['outboundTag'], 'via-New')
        self.assertEqual(rules['other-node']['outboundTag'], 'via-via-New')

        # Reload from saved JSON and rename again: the written tag must keep
        # identifying the same node in both the mutator and config generator.
        self.assertTrue(admin.edit_node({'old_tag': 'New', 'name': 'Newest'})['success'])
        rules = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(rules['by-name']['outboundTag'], 'via-Newest')
        self.assertEqual(rules['by-tag']['outboundTag'], 'via-Newest')
        self.assertEqual(rules['other-node']['outboundTag'], 'via-via-New')

    def test_rename_ix_route_updates_catalog_and_legacy_binding_together(self):
        self.routes['routes'] = [{
            'route_code': 'Existing', 'display_name': 'Existing', 'outbound_tag': 'via-Existing',
        }]
        self.legacy['inbounds'][0]['settings']['clients'] = [{
            'id': '00000000-0000-4000-8000-000000000003', 'email': 'fixture@example.test',
        }]
        self.legacy['legacy_routes'] = [{'email': 'fixture@example.test', 'route_code': 'Existing'}]
        self.legacy['global_rules'] = [{'type': 'field', 'port': '443', 'outboundTag': 'via-Existing'}]
        self.save_canonical()
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'name': 'New'})['success'])
        route = admin.read_json(admin.IX_ROUTES)['routes'][0]
        self.assertEqual((route['route_code'], route['outbound_tag']), ('New', 'via-New'))
        legacy = admin.read_json(admin.IX_LEGACY)
        self.assertEqual(legacy['legacy_routes'][0]['route_code'], 'New')
        self.assertEqual(legacy['global_rules'][0]['outboundTag'], 'via-New')

    def test_invalid_manual_probe_ports_are_rejected(self):
        for port in ('invalid', -1, 65536):
            for operation in (lambda: self.create(port), lambda: admin.edit_node({
                'old_tag': 'Existing', 'probe_port': port,
            })):
                with self.subTest(port=port):
                    with self.assertRaisesRegex(RuntimeError, '本地探测端口必须在'):
                        operation()
                    self.write_mock.assert_not_called()
                    self.apply_mock.assert_not_called()

    def test_delete_failure_preserves_concurrent_database_commits(self):
        self.create_users_database()
        self.apply_config('before delete')
        before = self.read_database('SELECT id, active, unassigned_at, updated_at FROM user_routes ORDER BY id')

        def fail_after_concurrent_commit(reason):
            self.apply_config(reason)
            if reason != 'IX Admin 失败自动恢复':
                self.assertEqual(self.read_database('SELECT active FROM user_routes WHERE id = 1'), [(0,)])
                with contextlib.closing(sqlite3.connect(admin.USERS_DB)) as writer:
                    writer.execute("UPDATE user_routes SET updated_at = 'concurrent', traffic_used_bytes = 42 WHERE id = 2")
                    writer.execute('''
                        INSERT INTO audit_logs(actor, action, target_type, details_json, created_at)
                        VALUES ('fixture', 'concurrent', 'ix_route', '{}', 'concurrent')
                    ''')
                    writer.commit()
                # A third connection must see the commit before the apply fails.
                self.assertEqual(self.read_database('SELECT updated_at FROM user_routes WHERE id = 2'), [('concurrent',)])
                raise RuntimeError('fixture apply failed')

        self.apply_mock.side_effect = fail_after_concurrent_commit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(self.read_database('SELECT id, active, unassigned_at, updated_at FROM user_routes WHERE id = 1'), before[:1])
        self.assertEqual(self.read_database('SELECT active, updated_at, traffic_used_bytes FROM user_routes WHERE id = 2'), [(1, 'concurrent', 42)])
        self.assertEqual(self.read_database('SELECT action FROM audit_logs'), [('concurrent',)])
        self.assertEqual(admin.read_json(admin.OUTBOUNDS), self.outbounds)
        recovered = {rule['user'][0]: rule['outboundTag'] for rule in self.applied[-1]['routing']['rules'] if rule.get('user')}
        self.assertEqual(recovered, {'route-1@ixr.local': 'via-Existing', 'route-2@ixr.local': 'via-Other'})
        self.assertEqual(self.apply_mock.call_count, 2)

    def test_delete_failure_preserves_concurrent_counters_on_the_target_assignment(self):
        self.create_users_database()

        def fail_after_counter_commit(reason):
            if reason != 'IX Admin 失败自动恢复':
                with contextlib.closing(sqlite3.connect(admin.USERS_DB)) as writer:
                    writer.execute("UPDATE user_routes SET traffic_used_bytes = 73, updated_at = 'concurrent' WHERE id = 1")
                    writer.commit()
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_counter_commit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(self.read_database('SELECT active, unassigned_at, traffic_used_bytes, updated_at FROM user_routes WHERE id = 1'), [(1, None, 73, 'concurrent')])

    def test_delete_success_deactivates_only_target_assignments(self):
        self.create_users_database()
        result = admin.delete_node({'tag': 'Existing'})
        self.assertTrue(result['success'])
        self.assertIn('1 个用户授权', result['message'])
        self.assertEqual(self.read_database('SELECT route_code, active FROM user_routes ORDER BY id'), [('Existing', 0), ('Other', 1)])
        self.assertIsNotNone(self.read_database('SELECT unassigned_at FROM user_routes WHERE id = 1')[0][0])
        self.assertEqual(self.read_database('SELECT action FROM audit_logs'), [('route_assignments_deactivated',)])
        generated = {rule['user'][0]: rule['outboundTag'] for rule in self.applied[-1]['routing']['rules'] if rule.get('user')}
        self.assertEqual(generated, {'route-2@ixr.local': 'via-Other'})

    def test_delete_failure_does_not_reactivate_a_replaced_assignment(self):
        self.create_users_database()

        def fail_after_replacement(reason):
            if reason != 'IX Admin 失败自动恢复':
                with contextlib.closing(sqlite3.connect(admin.USERS_DB)) as writer:
                    writer.execute('''
                        INSERT INTO user_routes(user_id, route_code, display_name, outbound_tag, uuid,
                                                xray_email, assigned_at, updated_at)
                        VALUES (1, 'Existing', 'Existing', 'via-Existing',
                                '00000000-0000-4000-8000-000000000099', 'replacement@ixr.local',
                                'concurrent', 'concurrent')
                    ''')
                    writer.commit()
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_replacement
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(self.read_database('SELECT id, active FROM user_routes ORDER BY id'), [(1, 0), (2, 1), (3, 1)])
        generated = {rule['user'][0]: rule['outboundTag'] for rule in self.applied[-1]['routing']['rules'] if rule.get('user')}
        self.assertEqual(generated, {'replacement@ixr.local': 'via-Existing', 'route-2@ixr.local': 'via-Other'})

    def test_delete_failure_after_partial_file_write_restores_assignments_and_files(self):
        self.create_users_database()
        before = {path: path.read_bytes() for path in (
            admin.OUTBOUNDS, admin.STATE, admin.IX_LEGACY,
            admin.IX_ROUTES, admin.VISIBILITY_FILE,
        )}

        def fail_write(outbounds, state, legacy, routes):
            profile = admin.file_profile(admin.OUTBOUNDS, 0o664, 'www-data', 'www-data')
            admin.write_json(admin.OUTBOUNDS, outbounds, profile)
            raise OSError('fixture write failed')

        self.write_mock.side_effect = fail_write
        with self.assertRaisesRegex(OSError, 'fixture write failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(before, {path: path.read_bytes() for path in before})
        self.assertEqual(self.read_database('SELECT active, unassigned_at, updated_at FROM user_routes ORDER BY id'), [(1, None, 'before'), (1, None, 'before')])
        self.assertEqual(self.read_database('SELECT action FROM audit_logs'), [])
        self.apply_mock.assert_called_once_with('IX Admin 失败自动恢复')

    def test_delete_preserves_state_references_to_a_node_named_like_the_removed_tag(self):
        self.outbounds[1] = node('via-Existing', 19011)
        self.state['ports'][0]['rules'] = [
            {'name': 'removed', 'domains': 'domain:removed.test', 'outbound': 'Existing'},
            {'name': 'retained', 'domains': 'domain:retained.test', 'outbound': 'via-Existing'},
            {'name': 'pool', 'domains': 'domain:pool.test', 'outbound': 'Custom'},
        ]
        self.state['smart_pools'] = [{
            'id': 'custom', 'name': 'Custom', 'members': ['Existing', 'via-Existing'],
        }]
        self.save_canonical()
        self.apply_config('before delete')
        self.assertTrue(admin.delete_node({'tag': 'Existing'})['success'])
        state = admin.read_json(admin.STATE)
        self.assertEqual([rule['outbound'] for rule in state['ports'][0]['rules']], ['via-Existing', 'Custom'])
        self.assertEqual(state['smart_pools'][0]['members'], ['via-Existing'])
        self.assertEqual([item['name'] for item in admin.read_json(admin.OUTBOUNDS)], ['via-Existing'])
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['retained']['outboundTag'], 'p19001-via-via-Existing')
        self.assertNotIn('removed', generated)
        pool = next(item for item in self.applied[-1]['routing']['balancers'] if item['tag'] == generated['pool']['balancerTag'])
        self.assertEqual(pool['selector'], ['p19001-via-via-Existing'])

    def test_delete_resolves_legacy_global_rules_before_removing_the_node(self):
        for other_name in ('Other', 'via-Existing'):
            with self.subTest(other_name=other_name):
                self.outbounds[1] = node(other_name, 19011)
                self.legacy['global_rules'] = [
                    {'type': 'field', 'port': '80', 'outboundTag': 'Existing', 'ruleTag': 'by-name'},
                    {'type': 'field', 'port': '443', 'outboundTag': 'via-Existing', 'ruleTag': 'by-tag'},
                    {'type': 'field', 'port': '22', 'outboundTag': self.outbounds[1]['tag'], 'ruleTag': 'other'},
                    *[{'type': 'field', 'port': '53', 'outboundTag': tag, 'ruleTag': tag}
                      for tag in ('direct', 'block', 'dns-out')],
                ]
                self.save_canonical()
                self.apply_config('before delete')
                before = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
                self.assertEqual(before['by-tag']['outboundTag'], 'via-Existing')
                self.assertTrue(admin.delete_node({'tag': 'Existing'})['success'])
                self.assertEqual(admin.read_json(admin.IX_LEGACY)['global_rules'], self.legacy['global_rules'][2:])
                generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
                self.assertNotIn('by-name', generated)
                self.assertNotIn('by-tag', generated)
                for tag in ('other', 'direct', 'block', 'dns-out'):
                    self.assertEqual(generated[tag], before[tag])

    def test_delete_preserves_builtin_outbound_with_the_same_node_name(self):
        self.outbounds[0] = node('direct', 19010)
        self.legacy['global_rules'] = [
            {'type': 'field', 'port': '53', 'outboundTag': 'direct', 'ruleTag': 'builtin'},
            {'type': 'field', 'port': '443', 'outboundTag': 'via-direct', 'ruleTag': 'node'},
        ]
        self.save_canonical()
        self.assertTrue(admin.delete_node({'tag': 'direct'})['success'])
        self.assertEqual(admin.read_json(admin.IX_LEGACY)['global_rules'], self.legacy['global_rules'][:1])
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['builtin']['outboundTag'], 'direct')
        self.assertNotIn('node', generated)

    def test_delete_does_not_silently_retarget_a_tag_to_another_node_name(self):
        self.outbounds[1] = node('via-Existing', 19011)
        self.legacy['global_rules'] = [{
            'type': 'field', 'port': '443', 'outboundTag': 'via-Existing', 'ruleTag': 'target',
        }]
        self.save_canonical()
        self.apply_config('before delete')
        self.assertTrue(admin.delete_node({'tag': 'Existing'})['success'])
        self.assertEqual(admin.read_json(admin.IX_LEGACY)['global_rules'], [])
        self.assertFalse(any(rule.get('ruleTag') == 'target' for rule in self.applied[-1]['routing']['rules']))

    def test_delete_preserves_a_global_rule_using_the_removed_name_as_another_nodes_tag(self):
        self.outbounds[1] = node('via-Existing', 19011)
        self.legacy['global_rules'] = [
            {'type': 'field', 'port': '443', 'outboundTag': 'via-Existing', 'ruleTag': 'retained'},
            {'type': 'field', 'port': '22', 'outboundTag': 'via-via-Existing', 'ruleTag': 'removed'},
        ]
        self.save_canonical()
        self.assertTrue(admin.delete_node({'tag': 'via-Existing'})['success'])
        self.assertEqual(admin.read_json(admin.IX_LEGACY)['global_rules'], self.legacy['global_rules'][:1])
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['retained']['outboundTag'], 'via-Existing')
        self.assertNotIn('removed', generated)

    def test_delete_failure_restores_removed_global_rules_and_state_references(self):
        self.legacy['global_rules'] = [{'type': 'field', 'port': '443', 'outboundTag': 'via-Existing'}]
        self.state['ports'][0]['rules'] = [{'name': 'target', 'outbound': 'Existing'}]
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'Custom', 'members': ['Existing', 'Other']}]
        self.save_canonical()

        def fail_first_apply(reason):
            self.apply_config(reason)
            if reason != 'IX Admin 失败自动恢复':
                raise RuntimeError('fixture apply failed')

        self.apply_mock.side_effect = fail_first_apply
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(admin.read_json(admin.IX_LEGACY), self.legacy)
        self.assertEqual(admin.read_json(admin.STATE), self.state)
        self.assertEqual(admin.read_json(admin.OUTBOUNDS), self.outbounds)
        self.assertEqual(self.apply_mock.call_count, 2)

    def test_binding_rejects_a_user_bound_to_another_route_until_explicitly_unbound(self):
        self.prepare_legacy_bindings()
        email = 'fixture@example.test'
        self.assertTrue(admin.update_binding({'tag': 'Existing', 'email': email})['success'])
        before = admin.IX_LEGACY.read_bytes()
        self.write_mock.reset_mock()
        self.apply_mock.reset_mock()
        with self.assertRaisesRegex(RuntimeError, '已绑定.*Existing.*先.*解绑'):
            admin.update_binding({'tag': 'Other', 'email': email})
        self.write_mock.assert_not_called()
        self.apply_mock.assert_not_called()
        self.assertEqual(admin.IX_LEGACY.read_bytes(), before)
        self.apply_config('after rejection')
        rules = [rule for rule in self.applied[-1]['routing']['rules'] if rule.get('user') == [email]]
        self.assertEqual([rule['outboundTag'] for rule in rules], ['via-Existing'])
        self.assertTrue(admin.update_binding({'tag': 'Existing', 'email': ''})['success'])
        self.assertTrue(admin.update_binding({'tag': 'Other', 'email': email})['success'])
        self.assertEqual(admin.read_json(admin.IX_LEGACY)['legacy_routes'], [{'email': email, 'route_code': 'Other'}])
        rules = [rule for rule in self.applied[-1]['routing']['rules'] if rule.get('user') == [email]]
        self.assertEqual([rule['outboundTag'] for rule in rules], ['via-Other'])

    def test_binding_the_same_user_to_the_same_route_is_idempotent(self):
        self.prepare_legacy_bindings()
        for _ in range(2):
            self.assertTrue(admin.update_binding({'tag': 'Existing', 'email': 'fixture@example.test'})['success'])
        bindings = admin.read_json(admin.IX_LEGACY)['legacy_routes']
        self.assertEqual(bindings, [{'email': 'fixture@example.test', 'route_code': 'Existing'}])
        generated = [rule for rule in self.applied[-1]['routing']['rules'] if rule.get('user') == ['fixture@example.test']]
        self.assertEqual(len(generated), 1)

    def test_delete_rollback_preserves_independently_saved_route_edits(self):
        self.state['ports'][0]['rules'] = [
            {'id': 'existing', 'name': 'Existing rule', 'domains': 'domain:existing.test', 'outbound': 'Existing'},
            {'id': 'other', 'name': 'Other rule', 'domains': 'domain:before.test', 'outbound': 'Other'},
        ]
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'Custom', 'members': ['Existing', 'Other']}]
        self.save_canonical()

        def edit_from_another_writer():
            state = admin.read_json(admin.STATE)
            state['ports'][0]['rules'][0]['domains'] = 'domain:updated.test'
            state['smart_pools'][0]['keyword'] = 'Other'
            admin.STATE.write_text(json.dumps(state), encoding='utf-8')

        def fail_after_route_commit(reason):
            if reason != 'IX Admin 失败自动恢复':
                with ThreadPoolExecutor(max_workers=1) as writer:
                    writer.submit(edit_from_another_writer).result()
                self.assertEqual(admin.read_json(admin.STATE)['ports'][0]['rules'][0]['domains'], 'domain:updated.test')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_route_commit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        state = admin.read_json(admin.STATE)
        self.assertEqual([rule['id'] for rule in state['ports'][0]['rules']], ['existing', 'other'])
        self.assertEqual(state['ports'][0]['rules'][0], self.state['ports'][0]['rules'][0])
        self.assertEqual(state['ports'][0]['rules'][1]['domains'], 'domain:updated.test')
        self.assertEqual(state['smart_pools'][0]['members'], ['Existing', 'Other'])
        self.assertEqual(state['smart_pools'][0]['keyword'], 'Other')
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['Other rule']['domain'], ['domain:updated.test'])
        self.assertEqual(generated['Existing rule']['outboundTag'], 'p19001-via-Existing')

    def test_delete_rollback_preserves_concurrent_rule_additions_deletions_and_order(self):
        self.state['ports'][0]['rules'] = [
            {'id': 'existing', 'name': 'Existing rule', 'outbound': 'Existing'},
            {'id': 'other', 'name': 'Other rule', 'outbound': 'Other'},
            {'id': 'removed-by-editor', 'name': 'Removed by editor', 'outbound': 'Other'},
        ]
        self.save_canonical()

        def fail_after_edit(reason):
            if reason != 'IX Admin 失败自动恢复':
                state = admin.read_json(admin.STATE)
                rules = state['ports'][0]['rules']
                rules.pop()
                rules.insert(0, {'id': 'new', 'name': 'New rule', 'domains': 'domain:new.test', 'outbound': 'Other'})
                admin.STATE.write_text(json.dumps(state), encoding='utf-8')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_edit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        rules = admin.read_json(admin.STATE)['ports'][0]['rules']
        self.assertEqual([rule['id'] for rule in rules], ['new', 'existing', 'other'])
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertIn('New rule', generated)
        self.assertIn('Existing rule', generated)
        self.assertNotIn('Removed by editor', generated)

    def test_delete_rollback_preserves_legacy_rules_without_ids_when_another_rule_is_edited(self):
        self.state['ports'][0]['rules'] = [
            {'outbound': 'Existing', 'domains': 'domain:existing.test'},
            {'outbound': 'Other', 'domains': 'domain:before.test'},
        ]
        self.save_canonical()

        def fail_after_edit(reason):
            if reason != 'IX Admin 失败自动恢复':
                state = admin.read_json(admin.STATE)
                state['ports'][0]['rules'][0]['domains'] = 'domain:updated.test'
                admin.STATE.write_text(json.dumps(state), encoding='utf-8')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_edit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        self.assertEqual(admin.read_json(admin.STATE)['ports'][0]['rules'], [
            self.state['ports'][0]['rules'][0],
            {'outbound': 'Other', 'domains': 'domain:updated.test'},
        ])

    def test_delete_rollback_handles_state_normalized_by_the_apply_process(self):
        self.state['ports'][0]['rules'] = [
            {'outbound': 'Existing', 'domains': 'domain:existing.test'},
            {'outbound': 'Other', 'domains': 'domain:before.test'},
        ]
        self.save_canonical()

        def fail_after_normalization(reason):
            if reason != 'IX Admin 失败自动恢复':
                state = apply.normalize_state(admin.read_json(admin.STATE))
                state['ports'][0]['rules'][0]['domains'] = 'domain:updated.test'
                admin.STATE.write_text(json.dumps(state), encoding='utf-8')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_normalization
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.delete_node({'tag': 'Existing'})
        rules = admin.read_json(admin.STATE)['ports'][0]['rules']
        self.assertEqual([(rule['outbound'], rule['domains']) for rule in rules], [
            ('Existing', 'domain:existing.test'), ('Other', 'domain:updated.test'),
        ])
        self.assertTrue(rules[1]['id'])

    def test_rename_rollback_preserves_other_rule_edits_and_new_ports(self):
        self.state['ports'][0]['rules'] = [
            {'id': 'existing', 'name': 'Existing rule', 'outbound': 'Existing'},
            {'id': 'other', 'name': 'Other rule', 'domains': 'domain:before.test', 'outbound': 'Other'},
        ]
        self.save_canonical()

        def fail_after_edit(reason):
            if reason != 'IX Admin 失败自动恢复':
                state = admin.read_json(admin.STATE)
                state['ports'][0]['rules'][1]['domains'] = 'domain:updated.test'
                state['ports'].append({'port': 19003, 'rules': []})
                admin.STATE.write_text(json.dumps(state), encoding='utf-8')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_edit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.edit_node({'old_tag': 'Existing', 'name': 'New'})
        state = admin.read_json(admin.STATE)
        self.assertEqual(state['ports'][0]['rules'][0]['outbound'], 'Existing')
        self.assertEqual(state['ports'][0]['rules'][1]['domains'], 'domain:updated.test')
        self.assertEqual([port['port'] for port in state['ports']], [19001, 19003])
        generated = {rule.get('ruleTag'): rule for rule in self.applied[-1]['routing']['rules']}
        self.assertEqual(generated['Existing rule']['outboundTag'], 'p19001-via-Existing')
        self.assertEqual(generated['Other rule']['domain'], ['domain:updated.test'])
        self.assertIn('in-19003', {inbound['tag'] for inbound in self.applied[-1]['inbounds']})

    def test_rename_rollback_restores_an_unnamed_rule_and_keeps_its_new_domain(self):
        self.state['ports'][0]['rules'] = [{'outbound': 'Existing', 'domains': 'domain:before.test'}]
        self.save_canonical()

        def fail_after_edit(reason):
            if reason != 'IX Admin 失败自动恢复':
                state = admin.read_json(admin.STATE)
                state['ports'][0]['rules'][0]['domains'] = 'domain:updated.test'
                admin.STATE.write_text(json.dumps(state), encoding='utf-8')
                raise RuntimeError('fixture apply failed')
            self.apply_config(reason)

        self.apply_mock.side_effect = fail_after_edit
        with self.assertRaisesRegex(RuntimeError, 'fixture apply failed'):
            admin.edit_node({'old_tag': 'Existing', 'name': 'New'})
        self.assertEqual(admin.read_json(admin.STATE)['ports'][0]['rules'], [
            {'outbound': 'Existing', 'domains': 'domain:updated.test'},
        ])

    def test_new_imported_and_renamed_nodes_reject_smart_pool_name_collisions(self):
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'New', 'members': ['Other']}]
        self.save_canonical()
        uri = 'vmess://' + base64.b64encode(json.dumps({
            'ps': 'New', 'add': '192.0.2.20', 'port': 443,
            'id': '00000000-0000-4000-8000-000000000002',
        }).encode()).decode()
        for operation in (
            lambda: self.create(19012),
            lambda: admin.add_node({'uri': uri}),
            lambda: admin.edit_node({'old_tag': 'Existing', 'name': 'New'}),
        ):
            with self.subTest(operation=operation):
                before = {path: path.read_bytes() for path in (
                    admin.OUTBOUNDS, admin.STATE, admin.IX_LEGACY,
                    admin.IX_ROUTES, admin.VISIBILITY_FILE,
                )}
                with self.assertRaisesRegex(RuntimeError, '自动.*池.*(同名|重合|占用|使用)'):
                    operation()
                self.assertEqual(before, {path: path.read_bytes() for path in before})
                self.write_mock.assert_not_called()
                self.apply_mock.assert_not_called()

    def test_delete_an_existing_node_with_a_pool_name_keeps_pool_rules(self):
        self.outbounds.append(node('New', 19012))
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'New', 'members': ['New', 'Other']}]
        self.state['ports'][0]['rules'] = [{'name': 'Pool rule', 'domains': 'domain:pool.test', 'outbound': 'New'}]
        self.save_canonical()
        self.apply_config('before delete')
        before = next(rule for rule in self.applied[-1]['routing']['rules'] if rule.get('ruleTag') == 'Pool rule')
        self.assertIn('balancerTag', before)
        self.assertTrue(admin.delete_node({'tag': 'New'})['success'])
        state = admin.read_json(admin.STATE)
        self.assertEqual(state['ports'][0]['rules'], self.state['ports'][0]['rules'])
        self.assertEqual(state['smart_pools'][0]['members'], ['Other'])
        rule = next(rule for rule in self.applied[-1]['routing']['rules'] if rule.get('ruleTag') == 'Pool rule')
        self.assertEqual(rule, before)
        pool = next(pool for pool in self.applied[-1]['routing']['balancers'] if pool['tag'] == rule['balancerTag'])
        self.assertEqual(pool['selector'], ['p19001-via-Other'])

    def test_rename_an_existing_node_with_a_pool_name_keeps_pool_rules(self):
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'Existing', 'members': ['Existing', 'Other']}]
        self.state['ports'][0]['rules'] = [{'name': 'Pool rule', 'domains': 'domain:pool.test', 'outbound': 'Existing'}]
        self.save_canonical()
        self.assertTrue(admin.edit_node({'old_tag': 'Existing', 'name': 'New'})['success'])
        state = admin.read_json(admin.STATE)
        self.assertEqual(state['ports'][0]['rules'][0]['outbound'], 'Existing')
        self.assertEqual(state['smart_pools'][0]['members'], ['New', 'Other'])
        rule = next(rule for rule in self.applied[-1]['routing']['rules'] if rule.get('ruleTag') == 'Pool rule')
        self.assertIn('balancerTag', rule)

    def test_edit_legacy_node_with_spaces_keeps_name_and_updates_address(self):
        self.outbounds[0] = node('Tokyo East', 19010)
        self.state['ports'][0]['rules'] = [{'name': 'Legacy rule', 'outbound': 'Tokyo East'}]
        self.save_canonical()
        for name_field in ({}, {'name': 'Tokyo East'}):
            with self.subTest(name_field=name_field):
                self.assertTrue(admin.edit_node({'old_tag': 'Tokyo East', 'address': '192.0.2.99', **name_field})['success'])
                saved = admin.read_json(admin.OUTBOUNDS)[0]
                self.assertEqual((saved['name'], saved['address']), ('Tokyo East', '192.0.2.99'))
                rule = next(rule for rule in self.applied[-1]['routing']['rules'] if rule.get('ruleTag') == 'Legacy rule')
                self.assertEqual(rule['outboundTag'], apply.port_out_tag(19001, saved['tag']))

    def test_rename_legacy_node_with_spaces_updates_all_existing_references(self):
        self.outbounds[0] = node('Tokyo East', 19010)
        self.state['ports'][0]['rules'] = [{'name': 'Legacy rule', 'outbound': 'Tokyo East'}]
        self.state['smart_pools'] = [{'id': 'custom', 'name': 'Custom', 'members': ['Tokyo East', 'Other']}]
        self.legacy['global_rules'] = [{'type': 'field', 'port': '443', 'outboundTag': self.outbounds[0]['tag']}]
        self.prepare_legacy_bindings()
        self.legacy['legacy_routes'] = [{'email': 'fixture@example.test', 'route_code': 'Tokyo East'}]
        self.save_canonical()
        self.apply_config('before rename')
        self.assertTrue(admin.edit_node({'old_tag': 'Tokyo East', 'name': 'Tokyo-East'})['success'])
        self.assertEqual(admin.read_json(admin.OUTBOUNDS)[0]['name'], 'Tokyo-East')
        state = admin.read_json(admin.STATE)
        self.assertEqual(state['ports'][0]['rules'][0]['outbound'], 'Tokyo-East')
        self.assertEqual(state['smart_pools'][0]['members'], ['Tokyo-East', 'Other'])
        self.assertEqual(admin.read_json(admin.IX_ROUTES)['routes'][0]['route_code'], 'Tokyo-East')
        legacy = admin.read_json(admin.IX_LEGACY)
        self.assertEqual(legacy['legacy_routes'][0]['route_code'], 'Tokyo-East')
        self.assertEqual(legacy['global_rules'][0]['outboundTag'], 'via-Tokyo-East')

    def test_legacy_node_edits_still_reject_invalid_new_names(self):
        self.outbounds[0] = node('Tokyo East', 19010)
        self.save_canonical()
        for name in ('New Name', 'bad/name', '', 'New.Name'):
            with self.subTest(name=name):
                with self.assertRaisesRegex(RuntimeError, '标签只能包含'):
                    admin.edit_node({'old_tag': 'Tokyo East', 'name': name})
                self.write_mock.assert_not_called()
                self.apply_mock.assert_not_called()

    def test_create_still_rejects_names_with_spaces(self):
        with self.assertRaisesRegex(RuntimeError, '标签只能包含'):
            admin.create_node({
                'name': 'Tokyo East', 'address': '192.0.2.20', 'remote_port': 443,
                'id': '00000000-0000-4000-8000-000000000002', 'probe_port': 19012,
            })
        self.write_mock.assert_not_called()
        self.apply_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
