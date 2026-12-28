"""The usage chart and the ranking (N-01)."""
from datetime import UTC, date, datetime, timedelta

import pytest
from conftest import PASSWORD, sign_in
from ixr import history, manage
from ixr.app import create_app
from ixr.db.models import Grant, TrafficDaily, TrafficHourly
from ixr.errors import ApiError
from ixr.manage import PortIn, UserIn
from ixr.settings import store
from sqlalchemy import select
from starlette.testclient import TestClient

NOW = datetime(2030, 3, 10, 5, 30, tzinfo=UTC)  # 13:30 in Shanghai
TODAY = datetime(2030, 3, 9, 16, tzinfo=UTC)  # when that day began there
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


@pytest.fixture
def web(cfg, db, admin, monkeypatch):
    monkeypatch.setattr(history, "utcnow", lambda: NOW)
    with db.write() as s:
        store.put(s, {"system.timezone": "Asia/Shanghai"}, "test")
        ports = [manage.save_port(s, cfg, PortIn(port=20001 + i, alias=f"p{i}")) for i in (0, 1)]
        s.flush()
        a = manage.save_user(s, UserIn(username="alice", password=PASSWORD, port_ids=[p.id for p in ports]))
        b = manage.save_user(s, UserIn(username="bob", password=PASSWORD, port_ids=[ports[0].id]))
        s.flush()
        g = {(x.user_id, x.port_id): x.id for x in s.scalars(select(Grant))}
        a0, a1, b0 = g[a.id, ports[0].id], g[a.id, ports[1].id], g[b.id, ports[0].id]

        def add(table, at, up, down, *objects):
            s.add_all(table(bucket=at, dimension=d, object_id=i, up=up, down=down) for d, i in objects)
        for table, at in ((TrafficHourly, NOW.replace(minute=0)), (TrafficDaily, TODAY)):
            add(table, at, 10, 100, ("user", a.id), ("grant", a0), ("port", ports[0].id))
            add(table, at, 1, 1000, ("user", b.id), ("grant", b0), ("port", 0))
        add(TrafficHourly, NOW.replace(minute=0) - 23 * HOUR, 0, 5, ("user", a.id), ("grant", a1))
        add(TrafficHourly, NOW.replace(minute=0) - 24 * HOUR, 0, 7, ("user", a.id), ("grant", a1))  # too old for 24 hours
        add(TrafficDaily, TODAY - 6 * DAY, 0, 20, ("user", a.id), ("grant", a1))
        add(TrafficDaily, TODAY - 7 * DAY, 0, 40, ("user", a.id), ("grant", a1))
        add(TrafficDaily, TODAY - 40 * DAY, 0, 80, ("user", a.id), ("grant", a1))
        ids = {"alice": a.id, "bob": b.id}
    with TestClient(create_app(cfg), client=("127.0.0.1", 5), base_url="http://panel") as c:
        c.ids = ids
        yield c


def total(r):
    return r["up"] + r["down"]


def test_ranges_and_ranking(web, admin):
    sign_in(web, admin)

    def get(status=200, **q):
        r = web.get("/api/admin/history", params=q)
        assert r.status_code == status, r.text
        return r.json()
    r = get(range="24h")
    assert (r["unit"], len(r["points"]), r["up"], r["down"]) == ("hour", 24, 11, 1105)
    assert r["points"][-1]["at"].startswith("2030-03-10T05:00") and total(r["points"][-1]) == 1111 and total(r["points"][0]) == 5
    assert [(x["name"], total(x)) for x in r["ranking"]] == [("bob", 1001), ("alice", 115)]
    r = get(range="7d")
    assert (r["unit"], len(r["points"]), total(r)) == ("day", 7, 1131) and r["points"][-1]["at"].startswith("2030-03-09T16:00")
    assert total(get(range="30d")) == 1171 and len(get(range="30d")["points"]) == 30
    # One user: what they used, port by port.
    r = get(range="7d", id=web.ids["alice"])
    assert total(r) == 130
    assert [(x["name"], x["kind"], total(x)) for x in r["ranking"]] == [("p0", "port", 110), ("p1", "port", 20)]
    assert [x["name"] for x in get(dimension="port")["ranking"]] == ["IX 共享入口", "p0（20001）"]
    assert get(dimension="node")["ranking"] == [] and total(get(dimension="port", id=0)) == 1001

    # Any span: few days by the hour as long as hours are kept, many by the month.
    r = get(range="custom", since="2030-03-10", until="2030-03-12")
    assert (r["unit"], len(r["points"]), total(r)) == ("hour", 14, 1111)
    assert get(range="custom", since="2029-01-01", until="2029-01-01")["unit"] == "day"
    r = get(range="custom", since="2029-12-15", until="2030-03-10")
    assert r["unit"] == "day"
    r = get(range="custom", since="2029-12-05", until="2030-03-10")
    assert r["unit"] == "month" and [total(p) for p in r["points"]] == [0, 80, 0, 1171]
    for q in ({"range": "custom"}, {"range": "custom", "since": "2030-03-02", "until": "2030-03-01"}, {"range": "1y"},
              {"range": "custom", "since": "2030-04-01", "until": "2030-04-02"}, {"dimension": "grant"},
              {"range": "custom", "since": "1999-01-01", "until": "2030-03-01"}, {"range": "custom", "since": "x", "until": "y"}):
        get(422, **q)


def test_users_see_their_own_only(web):
    r = web.post("/api/auth/login", json={"username": "bob", "password": PASSWORD})
    assert r.status_code == 200
    for q in ({}, {"id": web.ids["alice"], "object_id": web.ids["alice"], "dimension": "port"}):
        r = web.get("/api/portal/history", params={"range": "24h", **q}).json()
        assert total(r) == 1001 and [x["name"] for x in r["ranking"]] == ["p0"]
    assert web.get("/api/admin/history").status_code in (401, 403)


def test_days_with_23_and_25_hours(db):
    with db.write() as s:
        store.put(s, {"system.timezone": "Europe/Berlin", "stats.hourly_days": 90}, "test")
        for day, hours in ((date(2030, 3, 31), 23), (date(2030, 10, 27), 25)):
            w = history.span(s, "custom", day, day, datetime(2030, day.month, 31, 22, tzinfo=UTC) if day.month == 10 else
                             datetime(2030, 4, 1, 22, tzinfo=UTC))
            assert (w.unit, len(list(w.slots()))) == ("hour", hours)
        w = history.span(s, "custom", date(2030, 3, 1), date(2030, 4, 30), datetime(2030, 5, 1, tzinfo=UTC))
        assert w.unit == "day" and len(set(w.slots())) == 61
        with pytest.raises(ApiError):
            history.span(s, "custom", date(2030, 6, 1), date(2030, 6, 1), datetime(2030, 5, 1, tzinfo=UTC))
