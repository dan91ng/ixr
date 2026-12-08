import contextlib
import io
import os
import runpy
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN_DIR = Path(__file__).resolve().parents[1] / 'src' / 'ixr-manager' / 'bin'
sys.path.insert(0, str(BIN_DIR))
import ixr_apply as apply
import ixr_usage_stats as usage


class RoutingTests(unittest.TestCase):
    def setUp(self):
        health = patch.object(apply, 'read_json', side_effect=lambda path, default=None: default)
        health.start()
        self.addCleanup(health.stop)

    def build(self, outbounds=(), rules=(), **kwargs):
        state = {'ports': [{'port': 19001, 'rules': list(rules)}]}
        return apply.build_config(state, list(outbounds), **kwargs)

    @staticmethod
    def node(name, port):
        item = apply.normalize_managed_outbound({
            'name': name,
            'address': '192.0.2.10',
            'remote_port': 443,
            'probe_port': port,
            'id': '00000000-0000-4000-8000-000000000001',
        })
        return apply.xray_config_from_managed(item, item['tag'])

    def test_builtin_outbound_references_are_defined(self):
        node = self.node('Tokyo-East', 19010)
        inactive = {'port': 19001, 'email': 'fixture@ixr.local', 'status': 'expired', 'assignment_id': 1}
        config = self.build([node], ixr_port_assignments=[inactive])
        outbounds = {entry['tag']: entry['protocol'] for entry in config['outbounds']}
        self.assertEqual(config['outbounds'][0]['tag'], node['tag'])
        self.assertEqual(outbounds['dns-out'], 'dns')
        self.assertEqual(outbounds['direct'], 'freedom')
        self.assertEqual(outbounds['block'], 'blackhole')
        for rule in config['routing']['rules']:
            if 'outboundTag' in rule and rule['outboundTag'] != 'api':
                self.assertIn(rule['outboundTag'], outbounds)
        for balancer in config['routing']['balancers']:
            self.assertIn(balancer['fallbackTag'], outbounds)

    def test_empty_catalog_blocks_the_default_proxy_route(self):
        config = self.build()
        self.assertEqual(config['outbounds'][0]['tag'], 'block')
        self.assertEqual(config['routing']['balancers'], [])
        self.assertNotIn('observatory', config)
        route = next(rule for rule in config['routing']['rules'] if rule['inboundTag'] == ['in-19001'] and 'port' not in rule)
        self.assertEqual(route['outboundTag'], 'block')

    def test_wildcard_omits_both_conditions(self):
        for domains, ips in [('domain:example.test', '*'), ('*', '192.0.2.0/24'), ('', '')]:
            with self.subTest(domains=domains, ips=ips):
                rule = {'name': 'fixture', 'domains': domains, 'ips': ips, 'outbound': 'localip:192.0.2.1'}
                emitted = next(rule for rule in self.build(rules=[rule])['routing']['rules'] if rule['ruleTag'] == 'fixture')
                self.assertNotIn('domain', emitted)
                self.assertNotIn('ip', emitted)
                self.assertEqual(emitted['inboundTag'], ['in-19001'])
        rule = {'name': 'fixture', 'domains': 'domain:example.test', 'ips': '192.0.2.0/24', 'outbound': 'localip:192.0.2.1'}
        emitted = next(rule for rule in self.build(rules=[rule])['routing']['rules'] if rule['ruleTag'] == 'fixture')
        self.assertEqual(emitted['domain'], ['domain:example.test'])
        self.assertEqual(emitted['ip'], ['192.0.2.0/24'])

    def test_similar_names_keep_distinct_tags_and_legacy_assignments_resolve(self):
        plain = self.node('Tokyo-East', 19010)
        spaced = self.node('Tokyo East', 19011)
        config = self.build([plain, spaced])
        self.assertEqual(plain['tag'], 'via-Tokyo-East')
        for entries in (config['inbounds'], config['outbounds']):
            self.assertEqual(len(entries), len({entry['tag'] for entry in entries}))
        mapping = {node['name']: node['tag'] for node in (plain, spaced)}
        self.assertEqual(apply.route_outbound_tag('Tokyo East', mapping, 'via-Tokyo-East'), spaced['tag'])
        self.assertEqual(apply.route_outbound_tag('old-route-code', mapping, spaced['tag']), spaced['tag'])
        self.assertEqual(apply.route_outbound_tag('via-Tokyo-East', {'Tokyo East': spaced['tag']}), spaced['tag'])

    def test_explicit_outbound_tag_and_route_name_have_distinct_resolution(self):
        mapping = {'New': 'via-New', 'via-New': 'via-via-New'}
        self.assertEqual(apply.route_outbound_tag('via-New', mapping), 'via-via-New')
        self.assertEqual(apply.route_outbound_tag('', mapping, 'via-New'), 'via-New')
        self.assertEqual(apply.route_outbound_tag('unrelated', mapping, 'via-New'), 'via-New')

    def test_legacy_outbound_tag_resolves_exact_tag_before_node_name(self):
        mapping = {'New': 'via-New', 'via-New': 'via-via-New'}
        source = {'type': 'field', 'port': '443', 'outboundTag': 'via-New'}
        emitted = apply.normalize_legacy_rule(source, mapping)
        self.assertEqual(emitted['outboundTag'], 'via-New')
        self.assertEqual(source['outboundTag'], 'via-New')

    def test_legacy_outbound_name_and_old_tag_remain_supported(self):
        mapping = {'Tokyo East': apply.managed_outbound_tag('Tokyo East')}
        for reference in ('Tokyo East', 'via-Tokyo-East'):
            with self.subTest(reference=reference):
                source = {'type': 'field', 'port': '443', 'outboundTag': reference}
                emitted = apply.normalize_legacy_rule(source, mapping)
                self.assertEqual(emitted['outboundTag'], mapping['Tokyo East'])


class AccountingTests(unittest.TestCase):
    email = 'fixture@ixr.local'
    route_email = 'route@ixr.local'

    def setUp(self):
        workspace = Path(__file__).resolve().parents[2]
        directory = tempfile.TemporaryDirectory(dir=workspace)
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        self.database = path / 'usage-test.db'
        settings = patch.multiple(
            usage, DATA=path, USERS_DB=self.database, OUTS=path / 'outbounds.json',
            STATE=path / 'state.json', BASELINE=path / 'baseline.json', USAGE=path / 'usage.json',
            ensure_user_database_permissions=lambda: None,
        )
        settings.start()
        self.addCleanup(settings.stop)
        with contextlib.closing(sqlite3.connect(self.database)) as database, database:
            migrations = BIN_DIR.parent / 'migrations'
            for name in ('001_users.sql', '002_ix_routes.sql'):
                database.executescript((migrations / name).read_text(encoding='utf-8'))
            shared_ports = runpy.run_path(str(migrations / '003_shared_ixr_ports.py'))
            shared_ports['ensure_schema'](database)
            shared_ports['create_indexes'](database)
            database.executescript("""
                INSERT INTO users(id, username, display_name, password_hash, subscription_token,
                                  traffic_limit_bytes, created_at, updated_at)
                VALUES (1, 'fixture', 'Fixture', 'unused', 'unused', 300, '', '');
                INSERT INTO user_ports(user_id, port, label, uuid, xray_email, last_counter_epoch, assigned_at, updated_at)
                VALUES (1, 19001, 'Fixture', '00000000-0000-4000-8000-000000000001', 'fixture@ixr.local', 7, '', '');
                INSERT INTO user_routes(user_id, route_code, display_name, outbound_tag, uuid,
                                        xray_email, last_counter_epoch, assigned_at, updated_at)
                VALUES (1, 'Existing', 'Existing', 'via-Existing', '00000000-0000-4000-8000-000000000002',
                        'route@ixr.local', 7, '', '');
            """)

    def sample(self, counters, epoch=7):
        return usage.sync_user_accounting({self.email: counters, self.route_email: counters}, epoch)

    def get_accounting(self):
        fields = 'traffic_used_bytes, last_uplink_bytes, last_downlink_bytes, last_counter_epoch'
        with contextlib.closing(sqlite3.connect(self.database)) as database:
            return (
                database.execute(f'SELECT {fields} FROM user_ports').fetchone(),
                database.execute(f'SELECT {fields} FROM user_routes').fetchone(),
                database.execute('SELECT status FROM users').fetchone()[0],
            )

    def test_missing_user_or_direction_does_not_duplicate_traffic(self):
        self.sample({'uplink': 100, 'downlink': 30})
        usage.sync_user_accounting({}, 7)
        self.sample({'uplink': 100}, 0)
        self.sample({'uplink': 100, 'downlink': 30})
        self.assertEqual(self.get_accounting(), ((130, 100, 30, 7), (130, 100, 30, 7), 'active'))

    def test_restart_counts_new_epoch_even_when_only_one_direction_arrives(self):
        self.sample({'uplink': 20, 'downlink': 30})
        usage.sync_user_accounting({}, 8)
        self.sample({'uplink': 25}, 8)
        self.sample({'uplink': 25, 'downlink': 35}, 8)
        self.assertEqual(self.get_accounting(), ((110, 25, 35, 8), (110, 25, 35, 8), 'active'))

    def test_stats_parser_distinguishes_omission_from_measured_zero(self):
        raw = {'stat': [{'name': f'user>>>{self.email}>>>traffic>>>uplink', 'value': '0'}]}
        self.assertEqual(usage.parse_user_stats(raw), {self.email: {'uplink': 0}})

    def test_restart_with_temporarily_unknown_epoch_does_not_bill_twice(self):
        for table, email in (('user_ports', self.email), ('user_routes', self.route_email)):
            with self.subTest(table=table):
                with contextlib.closing(sqlite3.connect(self.database)) as database, database:
                    database.execute("UPDATE users SET traffic_limit_bytes=130, status='active'")
                    for name in ('user_ports', 'user_routes'):
                        database.execute(f'UPDATE {name} SET traffic_used_bytes=0, last_uplink_bytes=0, last_downlink_bytes=0, last_counter_epoch=7')
                for counter, epoch in ((100, 7), (20, 0), (25, 8)):
                    usage.sync_user_accounting({email: {'uplink': counter}}, epoch)
                rows = self.get_accounting()
                self.assertEqual(rows[0 if table == 'user_ports' else 1], (125, 25, 0, 8))
                self.assertEqual(rows[2], 'active')

    def test_unknown_restart_resets_missing_direction_before_epoch_recovers(self):
        self.sample({'uplink': 100, 'downlink': 30})
        self.sample({'uplink': 20}, 0)
        usage.sync_user_accounting({}, 8)
        self.sample({'downlink': 5}, 8)
        self.sample({'uplink': 25, 'downlink': 8}, 8)
        self.assertEqual(self.get_accounting(), ((163, 25, 8, 8), (163, 25, 8, 8), 'quota_exhausted'))

    def test_restart_without_counter_drop_reconciles_unknown_epoch_credit(self):
        for table, email in (('user_ports', self.email), ('user_routes', self.route_email)):
            with self.subTest(table=table):
                with contextlib.closing(sqlite3.connect(self.database)) as database, database:
                    database.execute("UPDATE users SET traffic_limit_bytes=230, status='active'")
                    for name in ('user_ports', 'user_routes'):
                        database.execute(f'UPDATE {name} SET traffic_used_bytes=0, last_uplink_bytes=0, last_downlink_bytes=0, last_counter_epoch=7')
                for counter, epoch in ((100, 7), (120, 0), (125, 8)):
                    usage.sync_user_accounting({email: {'uplink': counter}}, epoch)
                rows = self.get_accounting()
                self.assertEqual(rows[0 if table == 'user_ports' else 1], (225, 125, 0, 8))
                self.assertEqual(rows[2], 'active')

    def test_unknown_epoch_credit_survives_missing_samples_and_direction(self):
        self.sample({'uplink': 100, 'downlink': 30})
        self.sample({'uplink': 120}, 0)
        self.sample({'downlink': 40}, 0)
        usage.sync_user_accounting({}, 8)
        self.sample({'uplink': 125}, 8)
        self.sample({'downlink': 45}, 8)
        self.assertEqual(self.get_accounting(), ((300, 125, 45, 8), (300, 125, 45, 8), 'quota_exhausted'))

    def test_unknown_epoch_credit_confirmed_as_same_process_is_not_subtracted(self):
        self.sample({'uplink': 100, 'downlink': 30})
        self.sample({'uplink': 120}, 0)
        self.sample({'uplink': 125}, 7)
        self.sample({'uplink': 5, 'downlink': 8}, 8)
        self.assertEqual(self.get_accounting(), ((168, 5, 8, 8), (168, 5, 8, 8), 'quota_exhausted'))

    def test_multiple_unknown_samples_reconcile_only_once(self):
        for counter, epoch in ((100, 7), (120, 0), (123, 0), (125, 8), (125, 8)):
            self.sample({'uplink': counter}, epoch)
        self.assertEqual(self.get_accounting(), ((225, 125, 0, 8), (225, 125, 0, 8), 'quota_exhausted'))

    def test_reconciliation_does_not_reuse_an_unobserved_old_direction(self):
        self.sample({'uplink': 100, 'downlink': 30})
        self.sample({'uplink': 120}, 0)
        self.sample({'uplink': 125}, 8)
        self.assertEqual(self.get_accounting()[:2], ((255, 125, 0, 8), (255, 125, 0, 8)))
        self.sample({'downlink': 5}, 8)
        self.assertEqual(self.get_accounting()[:2], ((260, 125, 5, 8), (260, 125, 5, 8)))

    def test_manual_quota_reset_invalidates_pending_credit(self):
        self.sample({'uplink': 100})
        self.sample({'uplink': 120}, 0)
        with contextlib.closing(sqlite3.connect(self.database)) as database, database:
            for table in ('user_ports', 'user_routes'):
                database.execute(f'UPDATE {table} SET traffic_used_bytes=0, last_uplink_bytes=130')
        self.sample({'uplink': 125}, 8)
        self.assertEqual(self.get_accounting(), ((125, 125, 0, 8), (125, 125, 0, 8), 'active'))

    def test_accounting_failure_rolls_back_pending_credit_with_usage(self):
        self.sample({'uplink': 100})
        with contextlib.closing(sqlite3.connect(self.database)) as database, database:
            database.execute('UPDATE users SET traffic_limit_bytes=230')
            database.execute('DROP TABLE audit_logs')
        with self.assertRaises(sqlite3.OperationalError):
            self.sample({'uplink': 120}, 0)
        self.assertEqual(self.get_accounting(), ((100, 100, 0, 7), (100, 100, 0, 7), 'active'))
        with contextlib.closing(sqlite3.connect(self.database)) as database, database:
            self.assertEqual(database.execute('SELECT COUNT(*) FROM usage_counter_pending').fetchone()[0], 0)
            database.execute('UPDATE users SET traffic_limit_bytes=NULL')
        self.sample({'uplink': 125}, 8)
        self.assertEqual(self.get_accounting(), ((225, 125, 0, 8), (225, 125, 0, 8), 'active'))

    def test_accounting_failure_rolls_back_and_main_exits_unsuccessfully(self):
        with contextlib.closing(sqlite3.connect(self.database)) as database, database:
            database.execute('UPDATE users SET traffic_limit_bytes = 1')
            database.execute('DROP TABLE audit_logs')
        raw = {'stat': [{'name': f'user>>>{self.email}>>>traffic>>>uplink', 'value': '100'}]}
        log = io.StringIO()
        with patch.multiple(usage, query_stats=lambda _: raw, get_xray_started_at=lambda: 7, synchronize_runtime=lambda _: True):
            with patch.object(os, 'chmod'), contextlib.redirect_stdout(log):
                self.assertEqual(usage.main(), 1)
        self.assertIn('audit_logs', log.getvalue())
        self.assertNotIn('OK: usage stats updated', log.getvalue())
        self.assertEqual(self.get_accounting(), ((0, 0, 0, 7), (0, 0, 0, 7), 'active'))


if __name__ == '__main__':
    unittest.main()
