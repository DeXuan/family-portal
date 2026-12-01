# -*- coding: utf-8 -*-
"""采集器单测：探针判定 / 日聚合滚动 / 保留期清理。"""
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

import health_collector as hc
import app as portal_app


def _utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def test_probe_url_offline():
    """连接拒绝 → OFFLINE, latency=None（用不可达端口验证判定分支）"""
    st, ms = hc.probe_url("http://127.0.0.1:1/", timeout=1)
    assert st == "OFFLINE"
    assert ms is None


def test_probe_url_http_error_counts_online(monkeypatch):
    """4xx/5xx 语义：4xx 算 ONLINE（服务在跑），5xx 算 DEGRADED。"""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        code = 404
        def do_GET(self):
            self.send_response(self.code)
            self.end_headers()
            self.wfile.write(b"x")

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        st, ms = hc.probe_url(f"http://127.0.0.1:{port}/")
        assert st == "ONLINE"
        Handler.code = 500
        st, ms = hc.probe_url(f"http://127.0.0.1:{port}/")
        assert st == "DEGRADED"
    finally:
        srv.shutdown()


def test_collect_once_parallel(monkeypatch, db_path, client):
    """collect_once 并行探测并落库一行/服务。"""
    calls = {"n": 0}
    def fake(url, timeout=6):
        calls["n"] += 1
        return "ONLINE", 10
    monkeypatch.setattr(hc, "probe_url", fake)

    collector = hc.HealthCollector(db_path, interval=60)
    result = collector.collect_once()
    assert len(result) >= 10
    assert calls["n"] >= 10

    conn = sqlite3.connect(db_path)
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM t_health_snapshot WHERE checked_at >= datetime('now','-1 minute')"
        ).fetchone()[0]
    finally:
        conn.close()
    assert n >= 10


def test_aggregate_rolls_up_and_purges(db_path, client):
    """超过 RAW_RETENTION_DAYS 的原始行 → 聚合进 daily 并删除。"""
    conn = sqlite3.connect(db_path)
    try:
        old_day = (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
        ts = old_day + " 12:00:00"
        rows = [(str(uuid.uuid4()), "agg-test", "ONLINE", 10, ts) for _ in range(6)] + \
               [(str(uuid.uuid4()), "agg-test", "OFFLINE", None, ts) for _ in range(2)]
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()

    collector = hc.HealthCollector(db_path, interval=60)
    removed = collector.aggregate()
    assert removed >= 8

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        daily = conn.execute(
            "SELECT * FROM t_health_daily WHERE service_id='agg-test' AND day=?", (old_day,)
        ).fetchone()
        raw_left = conn.execute(
            "SELECT COUNT(*) FROM t_health_snapshot WHERE service_id='agg-test'"
        ).fetchone()[0]
    finally:
        conn.close()

    assert daily is not None
    assert daily["probes"] == 8
    assert daily["online"] == 6
    assert daily["offline"] == 2
    assert raw_left == 0


def test_aggregate_upsert_idempotent(db_path, client):
    """重复聚合同一天 → ON CONFLICT 覆盖而非重复插入。"""
    conn = sqlite3.connect(db_path)
    try:
        old_day = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%d")
        ts = old_day + " 08:00:00"
        conn.executemany(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)",
            [(str(uuid.uuid4()), "agg2", "ONLINE", 5, ts) for _ in range(3)])
        conn.commit()
    finally:
        conn.close()

    collector = hc.HealthCollector(db_path, interval=60)
    collector.aggregate()
    # 再插一批同一天数据（模拟第二次聚合周期补录）
    conn = sqlite3.connect(db_path)
    try:
        old_day = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%d")
        ts = old_day + " 09:00:00"
        conn.execute(
            "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
            "VALUES (?,?,?,?,?)", (str(uuid.uuid4()), "agg2", "ONLINE", 5, ts))
        conn.commit()
    finally:
        conn.close()

    collector.aggregate()
    conn = sqlite3.connect(db_path)
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM t_health_daily WHERE service_id='agg2'").fetchone()[0]
        probes = conn.execute(
            "SELECT probes FROM t_health_daily WHERE service_id='agg2'").fetchone()[0]
    finally:
        conn.close()
    # 主键 (service_id, day) 保证每天只有一行；覆盖语义 = 以最新一轮原始行重算，
    # 崩溃重算时可自愈（不会因「先加后删」二次累计而虚增）
    assert n == 1
    assert probes == 1