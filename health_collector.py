#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
家庭服务系统 - 统一家庭门户 M1   健康采集器  (v1.1)
===================================================
职责：定时（默认 60s）并行探测所有启用卡片 → 写原始快照 → 定期滚动为日聚合。

设计要点（v1.1）：
  * 并行探测：ThreadPoolExecutor，10 张卡片一轮 <2s，不再受串行超时拖累
  * 两级存储：t_health_snapshot 保留 RAW_RETENTION_DAYS(7) 天原始数据；
    更早数据按天聚合进 t_health_daily（保留 DAILY_RETENTION_DAYS=90 天）
  * 弱依赖：采集异常绝不抛出/污染业务，降级由前端角标承担
  * 探测语义：「家庭成员从门户点过去能不能连通」——直接对卡片 url 做 HTTP GET
"""
from __future__ import annotations

import logging
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("family-portal.health")

# ---------- 采集参数 ----------
PROBE_INTERVAL = 60         # 采集周期（秒）
PROBE_TIMEOUT = 6           # 单次探测超时（秒）
DEGRADED_MS = 2000          # 超过此延迟判为 DEGRADED
PROBE_WORKERS = 8           # 并行探测线程数
RAW_RETENTION_DAYS = 7      # 原始快照保留天数
DAILY_RETENTION_DAYS = 90   # 日聚合保留天数
AGGREGATE_EVERY = 60        # 每 N 轮做一次聚合/清理（60 轮 × 60s ≈ 1 小时）


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# 家庭服务多为自签证书，探测只关心可达性，跳过证书校验
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE


def probe_url(url: str, timeout: int = PROBE_TIMEOUT) -> tuple[str, int | None]:
    """探测单个服务可达性。返回 (status, latency_ms)，status ∈ ONLINE/DEGRADED/OFFLINE。"""
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": "family-portal-health/1.1", "Accept": "*/*"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX) as resp:
            resp.read(512)  # 只读极小片段，避免整页传输
            code = int(getattr(resp, "status", 200) or 200)
        ms = int((time.perf_counter() - t0) * 1000)
        if code >= 500:
            return "DEGRADED", ms
        return ("ONLINE" if ms < DEGRADED_MS else "DEGRADED"), ms

    except urllib.error.HTTPError as ex:
        # 4xx = TCP 通、服务在跑（登录页/鉴权页很常见），仍算 ONLINE
        ms = int((time.perf_counter() - t0) * 1000)
        if ex.code >= 500:
            return "DEGRADED", ms
        return ("ONLINE" if ms < DEGRADED_MS else "DEGRADED"), ms

    except urllib.error.URLError as ex:
        reason = str(getattr(ex, "reason", ex))
        if "timed out" in reason.lower() or "timeout" in reason.lower():
            return "DEGRADED", int((time.perf_counter() - t0) * 1000)
        return "OFFLINE", None

    except Exception:
        return "OFFLINE", None


class HealthCollector:
    """后台线程采集器：定时并行探测 → 写快照；每小时滚动聚合。"""

    def __init__(self, db_path: str, interval: int = PROBE_INTERVAL, notifier=None):
        self.db_path = db_path
        self.interval = interval
        self._notifier = notifier  # 可选：AlertNotifier（留空=不告警）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._round = 0
        self.last_result: dict = {}

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="health-collector", daemon=True)
        self._thread.start()
        log.info("health collector started (interval=%ss, db=%s)", self.interval, self.db_path)

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        log.info("health collector stopped")

    # ---------- 主循环 ----------
    def _loop(self) -> None:
        time.sleep(3)  # 启动后稍候再首采，避开服务冷启动
        while not self._stop.is_set():
            try:
                self.collect_once()
            except Exception as ex:
                log.warning("collect round failed (non-fatal): %s", ex)
            self._round += 1
            if self._round % AGGREGATE_EVERY == 0:
                try:
                    self.aggregate()
                except Exception as ex:
                    log.warning("aggregate failed (non-fatal): %s", ex)
            self._stop.wait(self.interval)

    # ---------- 单轮采集（并行）----------
    def collect_once(self) -> dict:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            cards = conn.execute(
                "SELECT id, biz_id, name, url FROM t_service_card "
                "WHERE deleted=0 AND status='ACTIVE' AND maintenance=0 ORDER BY sort_order"
            ).fetchall()
            if not cards:
                self.last_result = {}
                return {}

            round_ts = _now()  # 整轮共用同一时间戳，确保「最新一轮」查询分组完整

            def probe_one(c):
                st, ms = probe_url(c["url"])
                key = c["biz_id"] or c["id"]
                return (str(uuid.uuid4()), key, st, ms, round_ts), key, st, ms, c["name"]

            rows, result = [], {}
            with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
                for row, key, st, ms, name in pool.map(probe_one, cards):
                    rows.append(row)
                    result[key] = {"status": st, "latency_ms": ms, "name": name}

            conn.executemany(
                "INSERT INTO t_health_snapshot (id, service_id, status, latency_ms, checked_at) "
                "VALUES (?,?,?,?,?)",
                rows,
            )
            conn.commit()

            self.last_result = result
            if self._notifier is not None:
                try:
                    self._notifier.process(result)
                except Exception as ex:  # 告警失败绝不能影响采集
                    log.warning("alert processing failed (non-fatal): %s", ex)
            online = sum(1 for v in result.values() if v["status"] == "ONLINE")
            log.info("health round done: %d cards, %d online", len(rows), online)
            return result
        finally:
            conn.close()

    # ---------- 滚动聚合 + 清理 ----------
    def aggregate(self) -> int:
        """
        原始快照超过 RAW_RETENTION_DAYS → 聚合成日统计写入 t_health_daily 后删除。
        返回本次清理的原始行数。
        """
        raw_cutoff = (datetime.now(timezone.utc) - timedelta(days=RAW_RETENTION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        daily_cutoff = (datetime.now(timezone.utc) - timedelta(days=DAILY_RETENTION_DAYS)).strftime("%Y-%m-%d")
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.execute(
                """
                INSERT INTO t_health_daily (service_id, day, probes, online, degraded, offline, avg_latency_ms)
                SELECT service_id,
                       substr(checked_at, 1, 10) AS day,
                       COUNT(*),
                       SUM(CASE WHEN status='ONLINE'   THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status='DEGRADED' THEN 1 ELSE 0 END),
                       SUM(CASE WHEN status='OFFLINE'  THEN 1 ELSE 0 END),
                       CAST(AVG(latency_ms) AS INTEGER)
                FROM t_health_snapshot
                WHERE checked_at < ?
                GROUP BY service_id, substr(checked_at, 1, 10)
                ON CONFLICT(service_id, day) DO UPDATE SET
                  probes         = excluded.probes,
                  online         = excluded.online,
                  degraded       = excluded.degraded,
                  offline        = excluded.offline,
                  avg_latency_ms = excluded.avg_latency_ms
                """,
                (raw_cutoff,),
            )
            removed = conn.execute("DELETE FROM t_health_snapshot WHERE checked_at < ?", (raw_cutoff,)).rowcount
            purged = conn.execute("DELETE FROM t_health_daily WHERE day < ?", (daily_cutoff,)).rowcount
            conn.commit()
            if removed or purged:
                log.info("aggregate: %d raw rows rolled up, %d stale daily rows purged", removed, purged)
            return removed or 0
        finally:
            conn.close()