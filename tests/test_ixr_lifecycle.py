import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN_DIR = Path(__file__).resolve().parents[1] / 'src' / 'ixr-manager' / 'bin'
sys.path.insert(0, str(BIN_DIR))
import ixr_apply as apply
import ixr_health_check as health


class UserRouteLifecycleTests(unittest.TestCase):
    def test_inactive_user_keeps_exit_route_for_runtime_reactivation(self):
        managed = apply.normalize_managed_outbound({
            'name': 'Fixture-Exit',
            'address': '192.0.2.10',
            'remote_port': 443,
            'probe_port': 19010,
            'id': '00000000-0000-4000-8000-000000000001',
        })
        outbound = apply.xray_config_from_managed(managed, managed['tag'])
        legacy = {
            'version': 1,
            'inbounds': [{
                'tag': 'mixed', 'port': 10183, 'protocol': 'vmess',
                'settings': {'clients': []},
            }],
        }
        for status in ('disabled', 'expired', 'quota_exhausted', 'active'):
            with self.subTest(status=status):
                assignment = {
                    'assignment_id': 1, 'route_code': managed['name'],
                    'outbound_tag': managed['tag'], 'status': status,
                    'uuid': '00000000-0000-4000-8000-000000000002',
                    'email': 'route@ixr.local',
                }
                with patch.object(apply, 'read_json', side_effect=lambda path, default=None: default):
                    config = apply.build_config(
                        {'ports': []}, [outbound], ix_legacy=legacy,
                        ix_assignments=[assignment],
                    )
                inbound = next(item for item in config['inbounds'] if item['tag'] == 'mixed')
                self.assertEqual(len(inbound['settings']['clients']), int(status == 'active'))
                user_rules = [
                    rule for rule in config['routing']['rules']
                    if rule.get('inboundTag') == ['mixed']
                    and ('user' not in rule or assignment['email'] in rule['user'])
                ]
                expected = managed['tag'] if status == 'active' else 'block'
                self.assertEqual(user_rules[0]['outboundTag'], expected)
                # Runtime reactivation removes blocking rules and adds the client;
                # its assigned exit must still precede the shared direct fallback.
                restored_rules = [
                    rule for rule in user_rules
                    if not rule.get('ruleTag', '').startswith('ixr-user-block-')
                ]
                self.assertEqual(restored_rules[0]['outboundTag'], managed['tag'])


class HealthApplyLifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        settings = patch.multiple(
            health, DATA=path, OUTS=path / 'outbounds.json', HEALTH=path / 'health.json',
            STATE=path / 'state.json',
        )
        settings.start()
        self.addCleanup(settings.stop)
        health.OUTS.write_text(json.dumps([{
            'name': 'Fixture-Exit', 'probe_port': 19010,
        }]), encoding='utf-8')
        health.HEALTH.write_text(json.dumps({'nodes': {
            'Fixture-Exit': {'status': 'healthy', 'fail_count': 2},
        }}), encoding='utf-8')
        probe = patch.object(health, 'probe_node', return_value=(False, None, [], None, {}))
        probe.start()
        self.addCleanup(probe.stop)
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    @staticmethod
    def result(code):
        return subprocess.CompletedProcess(['ixr-apply'], code, stdout='fixture')

    def test_failed_apply_retries_until_success_with_unchanged_health(self):
        with patch.object(health.subprocess, 'run', side_effect=[
            self.result(1), self.result(1), self.result(0),
        ]) as run:
            self.assertEqual(health.main(), 1)
            self.assertEqual(health.main(), 1)
            self.assertEqual(health.main(), 0)
            self.assertEqual(health.main(), 0)
        self.assertEqual(run.call_count, 3)

    def test_timed_out_apply_is_retried_on_next_check(self):
        with patch.object(health.subprocess, 'run', side_effect=[
            subprocess.TimeoutExpired(['ixr-apply'], 60), self.result(0),
        ]) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                health.main()
            self.assertEqual(health.main(), 0)
        self.assertEqual(run.call_count, 2)

    def test_successful_apply_does_not_repeat_without_health_change(self):
        with patch.object(health.subprocess, 'run', return_value=self.result(0)) as run:
            self.assertEqual(health.main(), 0)
            self.assertEqual(health.main(), 0)
        self.assertEqual(run.call_count, 1)


if __name__ == '__main__':
    unittest.main()
