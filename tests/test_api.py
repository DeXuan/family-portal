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


# ---------- v1.2：历史趋势 / 可选 Token 鉴权 ----------


def test_history_empty(client):
    """不存在的 service_id：返回空列表，不是 404。"""
    r = client.get("/api/v1/health/history/not-exist-svc")
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == 0
    assert body["data"] == []
    assert body["total"] == 0
    assert body["service_id"] == "not-exist-svc"
    assert body["hours"] == 24


def test_history_with_data(client, db_path):
    """分桶降采样：最差状态优先、平均延迟只算有效值、点数 ≤120。"""
    now = datetime.now(timezone.utc)
    sid = "history-test-svc"
    dense_sid = "history-dense-svc"
    ts_now = _utc(now)
    ts_old = _utc(now - timedelta(hours=2))

    conn = sqlite3.connect(db_path)
    try:
        # 同一桶：2 ONLINE + 1 OFFLINE → 最差 OFFLINE；平均延迟 (10+20)/2=15
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)",
            [
                (str(uuid.uuid4()), sid, "ONLINE", 10, ts_now),
                (str(uuid.uuid4()), sid, "ONLINE", 20, ts_now),
                (str(uuid.uuid4()), sid, "OFFLINE", None, ts_now),
                (str(uuid.uuid4()), sid, "ONLINE", 100, ts_old),
                (str(uuid.uuid4()), sid, "ONLINE", 100, ts_old),
            ],
        )
        # 密集序列：近 23 小时每 7 分钟一条，共 190 条 → 验证降采样点数上限
        base = now - timedelta(hours=23)
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)",
            [
                (str(uuid.uuid4()), dense_sid, "ONLINE", 30, _utc(base + timedelta(minutes=7 * i)))
                for i in range(190)
            ],
        )
        conn.commit()
    finally:
        conn.close()

    r = client.get(f"/api/v1/health/history/{sid}?hours=24")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["code"] == 0
    assert body["service_id"] == sid
    assert body["hours"] == 24
    assert body["total"] == len(body["data"])
    assert 0 < body["total"] <= 120

    # 桶内取最差状态：ONLINE 混 OFFLINE → OFFLINE，延迟只平均非空值
    mixed = [p for p in body["data"] if p["probes"] == 3]
    assert len(mixed) == 1
    assert mixed[0]["status"] == "OFFLINE"
    assert mixed[0]["latency_ms"] == 15

    old = [p for p in body["data"] if p["probes"] == 2]
    assert len(old) == 1
    assert old[0]["status"] == "ONLINE"
    assert old[0]["latency_ms"] == 100

    for p in body["data"]:
        datetime.strptime(p["ts"], "%Y-%m-%d %H:%M:%S")   # ts 格式合法
        assert p["status"] in ("ONLINE", "DEGRADED", "OFFLINE", "UNKNOWN")

    # 密集序列：190 条原始快照必须被压到 ≤120 个桶，且 probes 总数守恒
    dense = client.get(f"/api/v1/health/history/{dense_sid}?hours=24").json()
    assert 0 < dense["total"] <= 120
    assert sum(p["probes"] for p in dense["data"]) == 190
    assert all(p["status"] == "ONLINE" and p["latency_ms"] == 30 for p in dense["data"])


def test_history_hours_validation(client):
    assert client.get("/api/v1/health/history/whatever?hours=0").status_code == 422
    assert client.get("/api/v1/health/history/whatever?hours=169").status_code == 422


def test_api_token_required(client, monkeypatch):
    """PORTAL_API_TOKEN 启用后仅拦写接口；未启用时保持后向兼容。"""
    monkeypatch.setenv("PORTAL_API_TOKEN", "secret123")
    payload = {"name": "Token 保护服务", "url": "http://192.168.1.98:9001"}

    # 缺少 token → 401 + 统一错误体
    r = client.post("/api/v1/service-cards", json=payload)
    assert r.status_code == 401
    assert r.json() == {
        "code": 401,
        "message": "未授权：缺少或无效的 API Token",
        "data": None,
    }

    # 错误 token → 401
    r = client.post("/api/v1/service-cards", json=payload,
                    headers={"Authorization": "Bearer wrong-token"})
    assert r.status_code == 401

    # 正确 token → 201
    payload["biz_id"] = "token-test-" + uuid.uuid4().hex[:8]
    r = client.post("/api/v1/service-cards", json=payload,
                    headers={"Authorization": "Bearer secret123"})
    assert r.status_code == 201, r.text
    cid = r.json()["data"]["id"]

    # DELETE 同样受保护；X-Portal-Token 与 Bearer 等价
    assert client.delete(f"/api/v1/service-cards/{cid}").status_code == 401
    r = client.delete(f"/api/v1/service-cards/{cid}",
                      headers={"X-Portal-Token": "secret123"})
    assert r.status_code == 200

    # GET 不受影响（含只读存活探针）
    assert client.get("/api/v1/service-cards").status_code == 200
    assert client.get("/api/v1/health/live").status_code == 200

    # 撤销 token → 写接口恢复可用（后向兼容）
    monkeypatch.delenv("PORTAL_API_TOKEN")
    r = client.post("/api/v1/service-cards", json={
        "name": "无 Token 服务", "url": "http://192.168.1.98:9002",
        "biz_id": "no-token-" + uuid.uuid4().hex[:8],
    })
    assert r.status_code == 201, r.text

def test_maintenance_mode_and_description(client, fake_probe):
    """维护模式：暂停探测、卡片仍存在、汇总单独计数；description 可读写。"""
    biz = "maint-" + uuid.uuid4().hex[:8]
    payload = {
        "name": "维护测试服务", "url": "http://192.168.1.99:9999", "biz_id": biz,
        "description": "这是一个测试服务", "maintenance": True, "category": "测试",
    }
    r = client.post("/api/v1/service-cards", json=payload)
    assert r.status_code == 201, r.text
    card = r.json()["data"]
    assert card["description"] == "这是一个测试服务"
    assert card["maintenance"] is True

    # 采集时跳过维护卡
    fake_probe("ONLINE", 5)
    res = client.post("/api/v1/health/collect").json()
    assert biz not in (res.get("data") or {}), "维护中的服务不应被探测"

    # 快照中显示 MAINTENANCE
    rows = {x["service_id"]: x for x in client.get("/api/v1/health/snapshot").json()["data"]}
    assert rows[biz]["status"] == "MAINTENANCE"
    assert rows[biz]["latency_ms"] is None

    # 汇总单独计数，各状态之和等于总数
    s = client.get("/api/v1/health/summary").json()["data"]
    assert s["maintenance"] >= 1
    assert s["total"] == s["online"] + s["degraded"] + s["offline"] + s["unknown"] + s["maintenance"]

    # 关闭维护 → 恢复探测；同时更新说明
    r = client.put(
        f"/api/v1/service-cards/{card['id']}",
        json={"maintenance": False, "description": "恢复正常", "version": card["version"]},
    )
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["maintenance"] is False
    assert body["description"] == "恢复正常"

    client.post("/api/v1/health/collect")
    rows = {x["service_id"]: x for x in client.get("/api/v1/health/snapshot").json()["data"]}
    assert rows[biz]["status"] == "ONLINE"
    assert rows[biz]["latency_ms"] == 5

    client.delete(f"/api/v1/service-cards/{card['id']}")


def test_metrics_endpoint(client, fake_probe):
    """Prometheus 指标端点：格式、服务明细、采集器计数。"""
    fake_probe("ONLINE", 7)
    client.post("/api/v1/health/collect")
    r = client.get("/api/v1/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "# TYPE portal_service_status gauge" in body
    assert 'portal_service_status{service="' in body
    assert "portal_collector_rounds" in body
    assert "portal_db_size_bytes" in body
    assert "portal_alerts_sent_total" in body


def test_snapshot_tie_break_same_second(client, db_path):
    """回归：同一秒内两轮采集（checked_at 相同）时，最新快照必须每服务只返回一行。"""
    import sqlite3

    con = sqlite3.connect(db_path)
    try:
        # 同一服务、同一时间戳、两条不同状态（模拟同秒两轮）
        con.execute(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), "tie-test", "OFFLINE", None, "2026-12-01 10:00:00"),
        )
        con.execute(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) VALUES (?,?,?,?,?)",
            (str(uuid.uuid4()), "tie-test", "ONLINE", 8, "2026-12-01 10:00:00"),
        )
        con.commit()
    finally:
        con.close()

    rows = [x for x in client.get("/api/v1/health/snapshot").json()["data"] if x["service_id"] == "tie-test"]
    assert len(rows) == 1, f"同一服务应只返回最新一行，实际 {len(rows)} 行"
    assert rows[0]["status"] == "ONLINE" and rows[0]["latency_ms"] == 8
