# -*- coding: utf-8 -*-
"""API 集成测试：卡片 CRUD / 乐观锁 / 校验 / 健康汇总 / 可用率。"""
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone


def _utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def test_live(client):
    r = client.get("/api/v1/health/live")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"]


def test_meta(client):
    r = client.get("/api/v1/meta")
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["app"] == "family-portal"
    assert data["cards"] >= 10           # 预置卡片已 seed
    assert data["raw_retention_days"] == 7
    assert data["daily_retention_days"] == 90


def test_seed_cards_have_category(client):
    r = client.get("/api/v1/service-cards")
    cards = r.json()["data"]
    assert len(cards) >= 10
    by_biz = {c["biz_id"]: c for c in cards}
    assert by_biz["openwrt"]["category"] == "网络"
    assert by_biz["gatus"]["category"] == "监控"
    # 按 sort_order 升序
    orders = [c["order"] for c in cards]
    assert orders == sorted(orders)


def test_card_crud_flow(client):
    # 新建
    payload = {
        "name": "测试服务", "url": "http://192.168.1.99:9000",
        "icon": "server", "category": "测试", "port": "9000", "order": 999,
        "biz_id": "pytest-card-" + uuid.uuid4().hex[:8],
    }
    r = client.post("/api/v1/service-cards", json=payload)
    assert r.status_code == 201, r.text
    card = r.json()["data"]
    assert card["name"] == "测试服务"
    assert card["category"] == "测试"
    assert card["version"] == 0
    cid = card["id"]

    # 出现在列表
    r = client.get("/api/v1/service-cards")
    assert any(c["id"] == cid for c in r.json()["data"])

    # 更新（正确版本）
    r = client.put(f"/api/v1/service-cards/{cid}", json={"name": "改名服务", "version": 0})
    assert r.status_code == 200
    assert r.json()["data"]["name"] == "改名服务"
    assert r.json()["data"]["version"] == 1

    # 乐观锁冲突（旧版本）
    r = client.put(f"/api/v1/service-cards/{cid}", json={"name": "再改", "version": 0})
    assert r.status_code == 409

    # 停用 → 默认列表不出现，include_disabled 出现
    r = client.put(f"/api/v1/service-cards/{cid}", json={"status": "DISABLED", "version": 1})
    assert r.status_code == 200
    assert all(c["id"] != cid for c in client.get("/api/v1/service-cards").json()["data"])
    assert any(c["id"] == cid for c in client.get(
        "/api/v1/service-cards?include_disabled=true").json()["data"])

    # 删除（软删）
    r = client.delete(f"/api/v1/service-cards/{cid}")
    assert r.status_code == 200
    assert all(c["id"] != cid for c in client.get(
        "/api/v1/service-cards?include_disabled=true").json()["data"])

    # 重复删除 → 404
    assert client.delete(f"/api/v1/service-cards/{cid}").status_code == 404


def test_create_card_validation(client):
    # 非法 URL
    r = client.post("/api/v1/service-cards", json={"name": "x", "url": "ftp://a/b"})
    assert r.status_code == 422
    # 超长名称
    r = client.post("/api/v1/service-cards", json={"name": "n" * 60, "url": "http://a"})
    assert r.status_code == 422


def test_update_invalid_status(client):
    cards = client.get("/api/v1/service-cards").json()["data"]
    cid = cards[0]["id"]
    r = client.put(f"/api/v1/service-cards/{cid}", json={"status": "WHATEVER"})
    assert r.status_code == 400


def test_duplicate_biz_id(client):
    payload = {"name": "重复A", "url": "http://a.local", "biz_id": "dup-" + uuid.uuid4().hex[:8]}
    assert client.post("/api/v1/service-cards", json=payload).status_code == 201
    payload["name"] = "重复B"
    assert client.post("/api/v1/service-cards", json=payload).status_code == 409


def test_collect_and_snapshot(client, fake_probe, db_path):
    calls = fake_probe("ONLINE", 15)
    r = client.post("/api/v1/health/collect")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] >= 10
    assert body["online"] == body["total"]
    assert calls["n"] >= 10                     # 并行探针确实执行

    # 快照读库
    r = client.get("/api/v1/health/snapshot")
    rows = r.json()["data"]
    assert len(rows) >= 10
    assert all(x["status"] == "ONLINE" and x["latency_ms"] == 15 for x in rows)

    # 汇总
    r = client.get("/api/v1/health/summary")
    s = r.json()["data"]
    assert s["total"] >= 10
    assert s["online"] == s["total"]
    assert s["overall"] == "HEALTHY"


def test_summary_critical_when_offline(client, fake_probe, db_path):
    fake_probe("OFFLINE", None)
    client.post("/api/v1/health/collect")
    s = client.get("/api/v1/health/summary").json()["data"]
    assert s["offline"] == s["total"]
    assert s["overall"] == "CRITICAL"


def test_collector_status(client):
    r = client.get("/api/v1/health/collector")
    d = r.json()["data"]
    assert d["interval_seconds"] == 60
    # 测试环境关闭了自启动线程
    assert d["running"] is False


def test_snapshot_live_bypass(client, fake_probe):
    fake_probe("DEGRADED", 2500)
    r = client.get("/api/v1/health/snapshot?live=true")
    rows = r.json()["data"]
    assert r.json()["live"] is True
    assert all(x["status"] == "DEGRADED" for x in rows)


def test_uptime_endpoint(client, db_path):
    """构造 3 天日聚合 + 今日原始快照，验证可用率计算口径。"""
    now = datetime.now(timezone.utc)
    sid = "uptime-test-svc"
    yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    ts_yday = yday + " 12:00:00"
    conn = sqlite3.connect(db_path)
    try:
        # 2 天前：日聚合（100%）
        day2 = (now - timedelta(days=2)).strftime("%Y-%m-%d")
        conn.execute(
            "INSERT OR REPLACE INTO t_health_daily "
            "(service_id, day, probes, online, degraded, offline, avg_latency_ms) "
            "VALUES (?,?,?,?,?,?,?)",
            (sid, day2, 100, 100, 0, 0, 30),
        )
        # 昨天：仅存在于原始表（40 ONLINE + 10 DEGRADED + 50 OFFLINE → 50%）
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)",
            [(str(uuid.uuid4()), sid, "ONLINE", 20, ts_yday) for _ in range(40)] +
            [(str(uuid.uuid4()), sid, "DEGRADED", 2500, ts_yday) for _ in range(10)] +
            [(str(uuid.uuid4()), sid, "OFFLINE", None, ts_yday) for _ in range(50)],
        )
        # 今日：50 条原始，40 ONLINE + 5 DEGRADED → 90%
        today = now.strftime("%Y-%m-%d %H:%M:%S")
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)",
            [(str(uuid.uuid4()), sid, "ONLINE", 20, today) for _ in range(40)] +
            [(str(uuid.uuid4()), sid, "DEGRADED", 2500, today) for _ in range(5)] +
            [(str(uuid.uuid4()), sid, "OFFLINE", None, today) for _ in range(5)],
        )
        conn.commit()
    finally:
        conn.close()

    r = client.get("/api/v1/uptime?days=7")
    assert r.status_code == 200
    data = {u["service_id"]: u for u in r.json()["data"]}
    assert sid in data
    u = data[sid]
    assert len(u["days"]) == 7
    # 总可达 = 100 + (40+10) + (40+5) = 195 / 250 = 78%
    assert u["uptime_pct"] == 78.0
    days = {d["day"]: d for d in u["days"]}
    d2 = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    assert days[d2]["uptime_pct"] == 100.0
    # 合并验证：昨天的数据只有原始快照（尚未滚动聚合），也必须能算出来
    assert days[yday]["uptime_pct"] == 50.0
    assert days[yday]["probes"] == 100


def test_uptime_days_validation(client):
    assert client.get("/api/v1/uptime?days=0").status_code == 422
    assert client.get("/api/v1/uptime?days=91").status_code == 422