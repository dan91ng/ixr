import re

import pytest
from conftest import ROOT
from ixr.db.models import DnsServer, Node, Pool, Port, Rule, Setting, Tutorial, TutorialImage
from ixr.seed.initial import INITIAL_SETTINGS
from ixr.settings import store
from ixr.settings.registry import GROUPS, SETTINGS, SettingError
from sqlalchemy import select


def test_every_setting_has_an_initial_value_and_a_group():
    assert set(INITIAL_SETTINGS) == set(SETTINGS)
    assert {s.group for s in SETTINGS.values()} == set(GROUPS)


def test_put_and_get(db):
    with db.write() as s:
        assert store.put(s, {"health.interval": 90, "ui.page_size": 50}, "admin") == {"health.interval": (60, 90)}
    with db.read() as s:
        assert store.get(s, "health.interval") == 90
        assert s.get(Setting, "health.interval").updated_by == "admin"
        assert s.get(Setting, "ui.page_size").updated_by == "system"


def test_optional_can_be_cleared(db):
    with db.write() as s:
        store.put(s, {"entry.ix_port": 20002}, "admin")
        store.put(s, {"entry.ix_port": ""}, "admin")
        assert store.get(s, "entry.ix_port") is None


@pytest.mark.parametrize("key, value", [
    ("health.interval", 1), ("health.interval", True), ("health.interval", "60"), ("health.interval", None),
    ("route.hijack_dns", 1), ("route.exempt_networks", ["172.20.0.1/14"]), ("route.exempt_networks", "10.0.0.0/8"),
    ("system.public_url", "panel.example.com"), ("system.public_url", "https://panel.example.com/x"),
    ("system.public_url", "https://a:b@panel.example.com"), ("system.monitor_url", "javascript:alert(1)"),
    ("system.timezone", "Mars/Base"), ("system.timezone", "../../etc/passwd"),
    ("entry.ixr_address", "https://x.example.com"), ("entry.ixr_address", "300.1.1.1"), ("entry.ixr_address", "a b"),
    ("subscription.port_name", "{password}"), ("subscription.port_name", "{username.__class__}"),
    ("subscription.port_name", "{username"), ("security.password_min", 4), ("security.login_account_limit", 1000),
    ("entry.probe_port_last", 32100), ("no.such.key", 1),
])
def test_bad_values_are_refused(db, key, value):
    with db.write() as s:
        before = store.get_all(s)
        with pytest.raises(SettingError):
            store.put(s, {"ui.page_size": 77, key: value}, "admin")
        assert store.get_all(s) == before


def test_missing_value_raises(db):
    with db.write() as s:
        s.delete(s.get_one(Setting, "health.interval"))
        s.flush()
        with pytest.raises(SettingError, match="缺少"):
            store.get(s, "health.interval")


def test_seed(db):
    with db.read() as s:
        assert not s.scalars(select(Node)).all() and not s.scalars(select(Port)).all()  # B-22
        pools = {p.name: p for p in s.scalars(select(Pool))}
        assert pools["auto-fast"].is_system and pools["DN42"].keyword == "DN42"
        assert {p.fallback_type for p in pools.values()} == {"block"}
        rules = s.scalars(select(Rule).order_by(Rule.sort_order)).all()
        assert [(r.domains, r.ips) for r in rules] == [(["domain:dn42"], []), ([], ["172.20.0.0/14", "fd00::/8"])]
        assert {r.outlet_pool_id for r in rules} == {pools["DN42"].id} and {r.port_id for r in rules} == {None}
        dns = s.scalars(select(DnsServer).order_by(DnsServer.sort_order)).all()
        assert [d.skip_fallback for d in dns] == [True, False, False]
        assert [d.outlet_pool_id for d in dns] == [pools["DN42"].id, pools["auto-fast"].id, pools["auto-fast"].id]


def test_tutorial_images_all_exist_and_are_used(db):
    with db.read() as s:
        tutorials = s.scalars(select(Tutorial)).all()
        assert len(tutorials) == 2
        for t in tutorials:
            names = set(s.scalars(select(TutorialImage.name).where(TutorialImage.tutorial_id == t.id)))
            assert set(re.findall(r"\(image:([^)]+)\)", t.body)) == names


def test_business_values_only_in_seed():
    """Spec 8.7: no business names, ports, DNS addresses, domain rules or real domains outside the seed file."""
    pattern = re.compile(r"cloudc|jp-it7|domain:dn42|172\.2\d\.|1\.1\.1\.1|8\.8\.8\.8|gstatic|ipify|github\.com|"
                         r"\b10(183|186|187)\b|\b13(15|16|19)\d\b|\b32(200|999)\b", re.I)
    for f in (ROOT / "backend/ixr").rglob("*.py"):
        if "seed" not in f.parts:
            assert not pattern.search(f.read_text()), f
