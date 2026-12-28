"""Configurations for Clash/Mihomo and sing-box (N-06)."""
import json
import re

import pytest
from conftest import sign_in
from ixr import clients, manage, subscription
from ixr.app import create_app
from ixr.manage import PortIn, UserIn
from ixr.seed.initial import INITIAL_SETTINGS
from ixr.settings import store
from ixr.subscription import Entry
from starlette.testclient import TestClient

GROUPS, RULES = INITIAL_SETTINGS["subscription.groups"], INITIAL_SETTINGS["subscription.rules"]
URL = "http://probe.example.com/204"
UID = "11111111-2222-4333-8444-555555555555"


def entry(name, port=443):
    return Entry(grant_id=1, kind="port", name=name, address="relay.example.com", port=port, uuid=UID)


def read_yaml(text):
    """The part of YAML that is used here: "key: word" and lists whose items are written like JSON."""
    out, items = {}, None
    for line in text.splitlines():
        if line.startswith("  - "):
            items.append(json.loads(line[4:]))
        elif line:
            key, value = re.fullmatch(r"([a-z-]+):(?: (\S+))?", line).groups()
            out[key] = value if value else (items := [])
    return out


def test_clash():
    names = ["a | IXR | p", 'say "hi": #1, {x}', "节点选择", "direct"]
    y = read_yaml(clients.clash([entry(n) for n in names], clients.parse(GROUPS, RULES), URL))
    assert y["mixed-port"] == "7890" and y["mode"] == "rule"
    given = [p["name"] for p in y["proxies"]]
    assert given == [*names[:2], "节点选择 (2)", "direct (2)"]  # not the name of a group or of something built in
    p = y["proxies"][0]
    assert (p["type"], p["server"], p["port"], p["uuid"], p["alterId"], p["network"]) == (
        "vmess", "relay.example.com", 443, UID, 0, "tcp")
    select, auto = y["proxy-groups"]
    assert select == {"name": "节点选择", "type": "select", "proxies": ["自动选择", *given]}
    assert auto["type"] == "url-test" and auto["url"] == URL and auto["proxies"] == given
    assert "DOMAIN-SUFFIX,dn42,节点选择" in y["rules"] and y["rules"][-1] == "MATCH,节点选择"


def test_sing_box():
    rules = ["DOMAIN,a.example.com,DIRECT", "DOMAIN,b.example.com,DIRECT", "DOMAIN-KEYWORD,ads,REJECT",
             "IP-CIDR,10.1.2.3/8,自动选择", "GEOIP,LAN,DIRECT", "GEOIP,CN,DIRECT", "MATCH,DIRECT"]
    j = json.loads(clients.sing_box([entry("n"), entry("direct")], clients.parse(GROUPS, rules), URL))
    tags = {x["tag"]: x for x in j["outbounds"]}
    assert list(tags) == ["节点选择", "自动选择", "n", "direct (2)", "direct"]
    assert tags["节点选择"]["outbounds"] == ["自动选择", "n", "direct (2)"] and tags["自动选择"]["type"] == "urltest"
    assert (tags["n"]["type"], tags["n"]["server_port"], tags["n"]["uuid"]) == ("vmess", 443, UID)
    assert j["route"]["rules"][2:] == [
        {"domain": ["a.example.com", "b.example.com"], "outbound": "direct"},
        {"domain_keyword": ["ads"], "action": "reject"},
        {"ip_cidr": ["10.0.0.0/8"], "outbound": "自动选择"}, {"ip_is_private": True, "outbound": "direct"}]
    assert j["route"]["final"] == "direct"
    for r in j["route"]["rules"]:
        assert r.get("outbound", "direct") in tags


@pytest.mark.parametrize("groups, rules, words", [
    (["节点选择"], None, "格式不对"), (["a = select"], None, "格式不对"), (["a = random, {nodes}"], None, "类型"),
    (["a = select, b"], None, "{nodes}"), (["a = select, {nodes}, b"], None, "不存在"),
    (["DIRECT = select, {nodes}"], None, "不能用"),
    (["a = select, {nodes}", "a = select, {nodes}"], None, "同一个名称"), (["a = select, {nodes}, {nodes}"], None, "重复"),
    (["a = select, b, {nodes}", "b = select, a"], None, "循环"), (["a = select, a, {nodes}"], None, "循环"),
    (None, [], "最后一行"), (None, ["DOMAIN,a.example.com,DIRECT"], "最后一行"), (None, ["MATCH,nowhere"], "不存在"),
    (None, ["MATCH,DIRECT", "MATCH,DIRECT"], "格式不对"), (None, ["DOMAIN,a.example.com,nowhere", "MATCH,DIRECT"], "不存在"),
    (None, ["IP-CIDR,300.1.1.1/8,DIRECT", "MATCH,DIRECT"], "网段"), (None, ["DOMAIN,a b,DIRECT", "MATCH,DIRECT"], "域名"),
    (None, ["SCRIPT,x,DIRECT", "MATCH,DIRECT"], "支持"), (None, ["GEOIP,China,DIRECT", "MATCH,DIRECT"], "国家"),
    (None, ["DOMAIN,a.example.com,DIRECT,no-resolve", "MATCH,DIRECT"], "IP 规则")])
def test_wrong_groups_and_rules(groups, rules, words):
    with pytest.raises(ValueError, match=re.escape(words)):
        clients.parse(groups or GROUPS, RULES if rules is None else rules)


@pytest.mark.parametrize("asked, program, want", [
    ("", "", "v2ray"), ("", "Mozilla/5.0", "v2ray"), ("", "v2rayN/7.1", "v2ray"), ("", "clash-verge/v2.0", "clash"),
    ("", "ClashMetaForAndroid/2.11", "clash"), ("", "mihomo/1.19", "clash"), ("", "Stash/3.0 Clash/1.9", "clash"),
    ("", "SFA/1.12 (1; sing-box 1.12.0)", "sing-box"), ("", "Surge iOS/3000", "surge"), ("surge", "clash", "surge"),
    ("base64", "clash", "v2ray"), (" Mihomo ", "", "clash"), ("singbox", "", "sing-box"), ("yaml", "clash", None)])
def test_which_format(asked, program, want):
    assert subscription.wanted(asked, program) == want


def test_through_the_interface(cfg, db, admin):
    with db.write() as s:
        store.put(s, {"system.public_url": "https://panel.example.com", "entry.ixr_address": "relay.example.com"}, "test")
        p = manage.save_port(s, cfg, PortIn(port=20001, alias="main"))
        s.flush()
        token = manage.save_user(s, UserIn(username="alice", port_ids=[p.id])).sub_token
        nobody = manage.save_user(s, UserIn(username="bob")).sub_token
    with TestClient(create_app(cfg), client=("127.0.0.1", 5), base_url="http://panel") as c:
        def get(program="", fmt="", token=token):
            q = {"token": token, **({"format": fmt} if fmt else {})}
            return c.get("/subscription.php", params=q, headers={"User-Agent": program})
        r = get("clash-verge/v2")
        assert read_yaml(r.text)["proxies"][0]["name"] == "alice | IXR | main"
        assert r.headers["profile-update-interval"] == "24" and 'ixr-clash.yaml"' in r.headers["content-disposition"]
        assert r.headers["subscription-userinfo"].startswith("upload=0")
        assert json.loads(get("clash", "sing-box").text)["route"]["final"] == "节点选择"
        assert "[Proxy]" in get("Surge Mac/2000").text and get("clash", "nonsense").status_code == 400
        assert get("clash", token=nobody).status_code == 503 and get("", token=nobody).status_code == 200

        sign_in(c, admin)
        def put(**kw):
            r = c.put("/api/admin/settings", json={f"subscription.{k}": v for k, v in kw.items()})
            return r.status_code, (r.json().get("error") or {}).get("field")
        assert put(groups=["新分组 = select, {nodes}"]) == (422, "subscription.rules")  # the rules still name the old ones
        assert put(rules=["MATCH,nowhere"]) == (422, "subscription.rules")
        assert put(groups=["a = nonsense, {nodes}"]) == (422, "subscription.groups")
        with db.write() as s:
            manage.save_settings(s, cfg, {"subscription.groups": ["新分组 = select, {nodes}"],
                                          "subscription.rules": [" MATCH,新分组 ", ""]})
        assert read_yaml(get("clash").text)["rules"] == ["MATCH,新分组"]
