#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
家庭服务系统 - 统一家庭门户 M1  后端主程序  (v1.2)
=================================================
定位：家庭服务器的统一入口。卡片承载全部家庭服务，健康采集器 60s 一轮
主动探测，门户首页实时回显在线/降级/离线状态与近 7 天可用率。

v1.2 相比 v1.1 的变化：
  * 安全：可选应用层 Token 鉴权（PORTAL_API_TOKEN），仅拦写接口，GET 仍交给反向代理
  * API：新增 /health/history/{service_id} 趋势接口（原始快照分桶降采样，≤120 点）

v1.1 相比 v1.0 的变化：
  * 数据治理：新增 t_health_daily 日聚合表；原始快照仅保留 7 天，
    更早数据自动滚动为「天粒度」统计（保留 90 天）——DB 从 80MB 降到 ~5MB
  * 性能：健康探针并行化（ThreadPoolExecutor），10 服务一轮 <2s
  * API：新增 /health/summary、/uptime、/meta；卡片新增 category 字段
  * 工程：FastAPI lifespan 取代废弃的 on_event；结构分区清晰
"""
from __future__ import annotations

import hmac
import logging
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, Field, field_validator

from health_collector import HealthCollector, probe_url, PROBE_INTERVAL, RAW_RETENTION_DAYS, DAILY_RETENTION_DAYS
from notify import AlertNotifier

APP_VERSION = "1.4.0"

# ============================================================
# 配置（环境变量由 systemd EnvironmentFile 注入，见 deploy/env.example）
# ============================================================
DB_PATH = os.environ.get("PORTAL_DB_PATH", "/mnt/fast/home-portal/data/family_portal.db")
LOG_DIR = os.environ.get("PORTAL_LOG_DIR", "/var/log/family-portal")
BIND_HOST = os.environ.get("PORTAL_BIND_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("PORTAL_BIND_PORT", "8001"))
APP_ENV = os.environ.get("PORTAL_ENV", "prod")
COLLECTOR_AUTOSTART = os.environ.get("PORTAL_COLLECTOR_AUTOSTART", "1") == "1"
ALERT_URL = os.environ.get("PORTAL_ALERT_URL", "").strip()
ALERT_REPEAT_MIN = int(os.environ.get("PORTAL_ALERT_REPEAT_MIN", "30") or 30)

Path(LOG_DIR).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    handlers=[
        logging.FileHandler(os.path.join(LOG_DIR, "app.log"), encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
log = logging.getLogger("family-portal")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ============================================================
# 应用层 Token 鉴权（可选，默认关闭保持后向兼容）
#   门禁只加在写操作上：读接口由反向代理 nginx 统一认证，写操作加应用层兜底
# ============================================================
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
API_WRITE_PREFIX = "/api/v1/"


def _api_token() -> str:
    """读取 PORTAL_API_TOKEN。每次调用实时读环境变量（便于测试注入/撤销）。"""
    return os.environ.get("PORTAL_API_TOKEN", "").strip()


def _request_token(request: Request) -> str:
    """提取调用方 token：优先 Authorization: Bearer，其次 X-Portal-Token。"""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-portal-token", "").strip()


# ============================================================
# 数据库层
#   t_service_card   服务卡片（软删 + 乐观锁 + 分类）
#   t_health_snapshot 原始健康快照（7 天，60s 粒度）
#   t_health_daily   日聚合统计（90 天，天粒度）
# ============================================================
SCHEMA = """
CREATE TABLE IF NOT EXISTS t_service_card (
  id TEXT NOT NULL PRIMARY KEY,
  biz_id TEXT UNIQUE,
  name TEXT NOT NULL,
  url TEXT NOT NULL,
  icon TEXT NOT NULL,
  port TEXT,
  category TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  maintenance INTEGER NOT NULL DEFAULT 0,
  sort_order INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'ACTIVE',
  version INTEGER NOT NULL DEFAULT 0,
  created_by TEXT,
  created_time TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_by TEXT,
  updated_time TEXT DEFAULT CURRENT_TIMESTAMP,
  deleted INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS uk_biz_id ON t_service_card(biz_id);
CREATE INDEX IF NOT EXISTS idx_status ON t_service_card(status);

CREATE TABLE IF NOT EXISTS t_health_snapshot (
  id TEXT NOT NULL PRIMARY KEY,
  service_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'UNKNOWN',
  latency_ms INTEGER,
  checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_service_checked ON t_health_snapshot(service_id, checked_at);
CREATE INDEX IF NOT EXISTS idx_checked ON t_health_snapshot(checked_at);

CREATE TABLE IF NOT EXISTS t_health_daily (
  service_id TEXT NOT NULL,
  day TEXT NOT NULL,
  probes INTEGER NOT NULL DEFAULT 0,
  online INTEGER NOT NULL DEFAULT 0,
  degraded INTEGER NOT NULL DEFAULT 0,
  offline INTEGER NOT NULL DEFAULT 0,
  avg_latency_ms INTEGER,
  PRIMARY KEY (service_id, day)
);
"""

# 卡片分类（网络/监控/导航/工具/智能家居），biz_id -> category 默认映射
CATEGORY_BY_BIZ = {
    "searxng": "工具",
    "adguard": "网络",
    "gatus": "监控",
    "openwrt": "网络",
    "uptime-kuma": "监控",
    "homeassistant": "智能家居",
    "glance": "导航",
    "homepage": "导航",
    "speedtest": "监控",
    "mihomo": "网络",
}


# 预置服务的用途说明（家庭易读，migrate 时仅补空值）
DESCRIPTION_BY_BIZ = {
    "searxng": "聚合搜索，无广告无追踪",
    "adguard": "全家设备 DNS 去广告",
    "gatus": "服务健康监控看板",
    "openwrt": "软路由管理后台",
    "uptime-kuma": "网站/服务可用性监控",
    "homeassistant": "智能家居控制中心",
    "glance": "信息聚合看板",
    "homepage": "服务导航面板",
    "speedtest": "定时测速记录",
    "mihomo": "代理与分流面板",
}


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(SCHEMA)
    log.info("schema initialized at %s", DB_PATH)


def migrate() -> None:
    """幂等迁移：补 category 列 / 回填分类 / 压缩历史快照为日聚合 / 清理废弃表。"""
    with get_conn() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(t_service_card)")}
        if "category" not in cols:
            conn.execute("ALTER TABLE t_service_card ADD COLUMN category TEXT NOT NULL DEFAULT ''")
            log.info("migrated: added t_service_card.category")
        if "description" not in cols:
            conn.execute("ALTER TABLE t_service_card ADD COLUMN description TEXT NOT NULL DEFAULT ''")
            log.info("migrated: added t_service_card.description")
        if "maintenance" not in cols:
            conn.execute("ALTER TABLE t_service_card ADD COLUMN maintenance INTEGER NOT NULL DEFAULT 0")
            log.info("migrated: added t_service_card.maintenance")

        # 用途说明回填（仅补空值）
        for biz_id, desc in DESCRIPTION_BY_BIZ.items():
            conn.execute(
                "UPDATE t_service_card SET description=? WHERE biz_id=? AND (description IS NULL OR description='')",
                (desc, biz_id),
            )

        # 分类回填（仅补空值，不覆盖用户自定义）
        for biz_id, cat in CATEGORY_BY_BIZ.items():
            conn.execute(
                "UPDATE t_service_card SET category=? WHERE biz_id=? AND (category IS NULL OR category='')",
                (cat, biz_id),
            )

        # 历史原始快照 -> 日聚合（保住可用率趋势，释放磁盘）
        cutoff = _raw_cutoff()
        conn.execute(
            """
            INSERT INTO t_health_daily (service_id, day, probes, online, degraded, offline, avg_latency_ms)
            SELECT service_id,
                   substr(checked_at, 1, 10) AS day,
                   COUNT(*)                                     AS probes,
                   SUM(CASE WHEN status='ONLINE'   THEN 1 ELSE 0 END) AS online,
                   SUM(CASE WHEN status='DEGRADED' THEN 1 ELSE 0 END) AS degraded,
                   SUM(CASE WHEN status='OFFLINE'  THEN 1 ELSE 0 END) AS offline,
                   CAST(AVG(latency_ms) AS INTEGER)             AS avg_latency_ms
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
            (cutoff,),
        )
        removed = conn.execute("DELETE FROM t_health_snapshot WHERE checked_at < ?", (cutoff,)).rowcount
        if removed:
            log.info("migrated: rolled up %d raw snapshots older than %s days", removed, RAW_RETENTION_DAYS)

        # 日聚合保留窗口
        daily_cutoff = _daily_cutoff()
        conn.execute("DELETE FROM t_health_daily WHERE day < ?", (daily_cutoff,))

        # v1.0 遗留死表（无任何代码引用），移除
        conn.execute("DROP TABLE IF EXISTS t_portal_user")


def _raw_cutoff() -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) - timedelta(days=RAW_RETENTION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")


def _daily_cutoff() -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) - timedelta(days=DAILY_RETENTION_DAYS)).strftime("%Y-%m-%d")


def seed_cards() -> int:
    """预置服务卡片（幂等，按 biz_id 去重；分类随 CATEGORY_BY_BIZ）。"""
    seeds = [
        ("searxng",       "SearXNG 搜索",       "http://192.168.1.93:8888", "search",   "8888",  "工具",     10),
        ("adguard",       "AdGuard 去广告",     "http://192.168.1.93:3000", "shield",   "3000",  "网络",     20),
        ("gatus",         "Gatus 监控",         "http://192.168.1.93:8181", "gauge",    "8181",  "监控",     25),
        ("openwrt",       "OpenWrt 路由",       "http://192.168.1.93:8180", "router",   "8180",  "网络",     30),
        ("uptime-kuma",   "Uptime Kuma 监控",   "http://192.168.1.93:3001", "pulse",    "3001",  "监控",     40),
        ("homeassistant", "Home Assistant",     "http://192.168.1.20:8123", "home",     "8123",  "智能家居", 50),
        ("glance",        "Glance 信息聚合",    "http://192.168.1.93:3456", "grid",     "3456",  "导航",     55),
        ("homepage",      "Homepage 导航",      "http://192.168.1.93:3002", "home",     "3002",  "导航",     60),
        ("speedtest",     "Speedtest 测速",     "http://192.168.1.93:8282", "download", "8282",  "监控",     65),
        ("mihomo",        "mihomo 面板",        "https://192.168.1.93/metacubexd/", "proxy", "16756", "网络",     70),
    ]
    added = 0
    with get_conn() as conn:
        for biz_id, name, url, icon, port, category, order in seeds:
            cur = conn.execute("SELECT id FROM t_service_card WHERE biz_id=?", (biz_id,))
            if cur.fetchone() is None:
                conn.execute(
                    "INSERT INTO t_service_card (id,biz_id,name,url,icon,port,category,sort_order,status,version,created_by,updated_by) "
                    "VALUES (?,?,?,?,?,?,?,?,'ACTIVE',0,'system','system')",
                    (str(uuid.uuid4()), biz_id, name, url, icon, port, category, order),
                )
                added += 1
    if added:
        log.info("seeded %d service cards", added)
    return added


# ============================================================
# DTO
# ============================================================
def _validate_url(v: str) -> str:
    if not (v.startswith("http://") or v.startswith("https://")):
        raise ValueError("url 必须是 http/https 开头")
    return v


class ServiceCardCreateRequest(BaseModel):
    name: str = Field(..., max_length=50, description="服务名")
    url: str = Field(..., description="跳转 URL")
    icon: str = Field(default="grid", description="图标标识（见前端 ICONS 白名单）")
    port: str = Field(default="", description="服务端口")
    category: str = Field(default="", max_length=20, description="分类")
    description: str = Field(default="", max_length=100, description="用途说明（一行）")
    maintenance: bool = Field(default=False, description="维护模式：暂停探测，卡片仍可点击")
    order: int = Field(default=0, description="卡片排序")
    biz_id: Optional[str] = Field(default=None, description="外部业务唯一标识")
    biz_fields: dict = Field(default_factory=dict, description="扩展字段")

    @field_validator("url")
    @classmethod
    def url_must_be_http(cls, v: str) -> str:
        return _validate_url(v)


class ServiceCardUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=50)
    url: Optional[str] = None
    icon: Optional[str] = None
    port: Optional[str] = None
    category: Optional[str] = Field(default=None, max_length=20)
    description: Optional[str] = Field(default=None, max_length=100)
    maintenance: Optional[bool] = None
    order: Optional[int] = None
    status: Optional[str] = None
    version: Optional[int] = Field(default=None, description="乐观锁版本")

    @field_validator("url")
    @classmethod
    def url_must_be_http(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            return _validate_url(v)
        return v


def row_to_vo(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "biz_id": r["biz_id"],
        "name": r["name"],
        "url": r["url"],
        "icon": r["icon"],
        "port": r["port"],
        "category": r["category"],
        "description": r["description"],
        "maintenance": bool(r["maintenance"]),
        "order": r["sort_order"],
        "status": r["status"],
        "version": r["version"],
        "created_time": r["created_time"],
        "updated_time": r["updated_time"],
    }


# ============================================================
# FastAPI 应用
# ============================================================
_notifier = AlertNotifier(ALERT_URL, repeat_minutes=ALERT_REPEAT_MIN)
_collector = HealthCollector(DB_PATH, interval=PROBE_INTERVAL, notifier=_notifier)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    migrate()
    n = seed_cards()
    log.info("portal v%s started (env=%s, db=%s, seeded=%d)", APP_VERSION, APP_ENV, DB_PATH, n)
    if COLLECTOR_AUTOSTART:
        _collector.start()
    yield
    _collector.stop()


app = FastAPI(
    title="家庭服务系统 - 统一家庭门户",
    version=APP_VERSION,
    docs_url=None if APP_ENV == "prod" else "/docs",
    redoc_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def api_token_guard(request: Request, call_next):
    """
    写接口 Token 兜底鉴权。
    PORTAL_API_TOKEN 为空 = 不启用（后向兼容）；启用后所有 POST/PUT/PATCH/DELETE
    /api/v1/* 必须携带 Authorization: Bearer <token> 或 X-Portal-Token: <token>。
    GET 请求不校验（含只读存活探针 /api/v1/health/live）。
    """
    expected = _api_token()
    if expected and request.method in WRITE_METHODS and request.url.path.startswith(API_WRITE_PREFIX):
        provided = _request_token(request)
        if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            log.warning("api token rejected: %s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=401,
                content={"code": 401, "message": "未授权：缺少或无效的 API Token", "data": None},
            )
    return await call_next(request)


# ---------- 存活 / 元信息 ----------
@app.get("/api/v1/health/live")
def health_live() -> dict:
    """存活探针（供 Nginx / 外部监控使用）"""
    return {"status": "ok", "time": utcnow(), "version": APP_VERSION}


@app.get("/api/v1/metrics")
def metrics():
    """Prometheus 文本格式指标（无需额外依赖，可被 Grafana/VictoriaMetrics 直接抓取）。"""
    from fastapi import Response

    with get_conn() as conn:
        cards = conn.execute(
            "SELECT biz_id, id, name, maintenance FROM t_service_card "
            "WHERE deleted=0 AND status='ACTIVE' ORDER BY sort_order"
        ).fetchall()
        rows = conn.execute(
            """
            SELECT h.service_id, h.status
            FROM t_health_snapshot h
            INNER JOIN (
                SELECT service_id, MAX(checked_at) AS mx FROM t_health_snapshot GROUP BY service_id
            ) t ON h.service_id = t.service_id AND h.checked_at = t.mx
            """
        ).fetchall()
        raw = conn.execute("SELECT COUNT(*) FROM t_health_snapshot").fetchone()[0]

    latest = {r["service_id"]: r["status"] for r in rows}
    value = {"ONLINE": 1, "DEGRADED": 0.5, "OFFLINE": 0, "UNKNOWN": -1, "MAINTENANCE": -2}

    lines = [
        "# HELP portal_service_status 最新探测状态：1=在线 0.5=降级 0=离线 -1=未知 -2=维护",
        "# TYPE portal_service_status gauge",
    ]
    for c in cards:
        key = c["biz_id"] or c["id"]
        if c["maintenance"]:
            st = "MAINTENANCE"
        else:
            st = latest.get(key, "UNKNOWN")
            if st not in value:
                st = "UNKNOWN"
        name = (c["name"] or "").replace('"', "'")
        lines.append(f'portal_service_status{{service="{key}",name="{name}"}} {value[st]}')

    db_size = Path(DB_PATH).stat().st_size if Path(DB_PATH).exists() else 0
    lines += [
        "# HELP portal_collector_rounds 采集轮次",
        "# TYPE portal_collector_rounds counter",
        f"portal_collector_rounds {_collector._round}",
        "# HELP portal_snapshot_rows 原始快照行数",
        "# TYPE portal_snapshot_rows gauge",
        f"portal_snapshot_rows {raw}",
        "# HELP portal_db_size_bytes 数据库文件字节数",
        "# TYPE portal_db_size_bytes gauge",
        f"portal_db_size_bytes {db_size}",
        "# HELP portal_alerts_sent_total 已发送告警数",
        "# TYPE portal_alerts_sent_total counter",
        f"portal_alerts_sent_total {_notifier.sent_count}",
    ]
    return Response(content="\n".join(lines) + "\n",
                    media_type="text/plain; version=0.0.4; charset=utf-8")


@app.get("/api/v1/meta")
def meta() -> dict:
    """运行元信息（运维观测：DB 体积、数据量、采集器状态）"""
    db_size = Path(DB_PATH).stat().st_size if Path(DB_PATH).exists() else 0
    with get_conn() as conn:
        cards = conn.execute("SELECT COUNT(*) FROM t_service_card WHERE deleted=0").fetchone()[0]
        raw = conn.execute("SELECT COUNT(*) FROM t_health_snapshot").fetchone()[0]
        daily = conn.execute("SELECT COUNT(*) FROM t_health_daily").fetchone()[0]
    t = _collector._thread
    return {
        "code": 0,
        "message": "success",
        "data": {
            "app": "family-portal",
            "version": APP_VERSION,
            "env": APP_ENV,
            "db_path": DB_PATH,
            "db_size_mb": round(db_size / 1024 / 1024, 2),
            "cards": cards,
            "snapshots_raw": raw,
            "daily_rows": daily,
            "raw_retention_days": RAW_RETENTION_DAYS,
            "daily_retention_days": DAILY_RETENTION_DAYS,
            "collector": {
                "running": bool(t and t.is_alive()),
                "interval_seconds": _collector.interval,
                "rounds": _collector._round,
            },
            "alerts": {
                "enabled": _notifier.enabled,
                "repeat_minutes": ALERT_REPEAT_MIN,
                "sent": _notifier.sent_count,
                "failed": _notifier.failed_count,
            },
        },
    }


# ---------- 卡片管理 ----------
@app.get("/api/v1/service-cards")
def list_cards(include_disabled: bool = Query(default=False)) -> dict:
    sql = "SELECT * FROM t_service_card WHERE deleted=0"
    if not include_disabled:
        sql += " AND status='ACTIVE'"
    sql += " ORDER BY sort_order ASC, created_time ASC"
    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()
    return {"code": 0, "message": "success", "data": [row_to_vo(r) for r in rows], "total": len(rows)}


@app.post("/api/v1/service-cards", status_code=201)
def create_card(req: ServiceCardCreateRequest) -> dict:
    new_id = str(uuid.uuid4())
    with get_conn() as conn:
        if req.biz_id:
            dup = conn.execute("SELECT id FROM t_service_card WHERE biz_id=?", (req.biz_id,)).fetchone()
            if dup:
                raise HTTPException(status_code=409, detail=f"biz_id 已存在: {req.biz_id}")
        try:
            conn.execute(
                "INSERT INTO t_service_card (id,biz_id,name,url,icon,port,category,description,maintenance,sort_order,status,version,created_by,updated_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'ACTIVE',0,'api','api')",
                (new_id, req.biz_id, req.name, req.url, req.icon, req.port, req.category,
                 req.description, int(req.maintenance), req.order),
            )
        except sqlite3.IntegrityError as ex:
            raise HTTPException(status_code=409, detail=str(ex))
        row = conn.execute("SELECT * FROM t_service_card WHERE id=?", (new_id,)).fetchone()
    log.info("card created: %s (%s)", req.name, new_id)
    return {"code": 0, "message": "success", "data": row_to_vo(row)}


@app.put("/api/v1/service-cards/{card_id}")
def update_card(card_id: str, req: ServiceCardUpdateRequest) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM t_service_card WHERE id=? AND deleted=0", (card_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="卡片不存在")
        if req.version is not None and req.version != row["version"]:
            raise HTTPException(
                status_code=409,
                detail=f"版本冲突：期望 {req.version}，实际 {row['version']}（可能已被其他客户端修改，请刷新后重试）",
            )
        sets, vals = [], []
        if req.name is not None:     sets.append("name=?");       vals.append(req.name)
        if req.url is not None:      sets.append("url=?");        vals.append(req.url)
        if req.icon is not None:     sets.append("icon=?");       vals.append(req.icon)
        if req.port is not None:     sets.append("port=?");       vals.append(req.port)
        if req.category is not None: sets.append("category=?");   vals.append(req.category)
        if req.description is not None: sets.append("description=?"); vals.append(req.description)
        if req.maintenance is not None: sets.append("maintenance=?"); vals.append(int(req.maintenance))
        if req.order is not None:    sets.append("sort_order=?"); vals.append(req.order)
        if req.status is not None:
            if req.status not in ("ACTIVE", "DISABLED"):
                raise HTTPException(status_code=400, detail="status 仅允许 ACTIVE/DISABLED")
            sets.append("status=?"); vals.append(req.status)
        if not sets:
            return {"code": 0, "message": "no change", "data": row_to_vo(row)}
        sets += ["version=version+1", "updated_by=?", "updated_time=?"]
        vals += ["api", utcnow(), card_id]
        conn.execute(f"UPDATE t_service_card SET {', '.join(sets)} WHERE id=?", vals)
        row = conn.execute("SELECT * FROM t_service_card WHERE id=?", (card_id,)).fetchone()
    log.info("card updated: %s", card_id)
    return {"code": 0, "message": "success", "data": row_to_vo(row)}


@app.delete("/api/v1/service-cards/{card_id}")
def delete_card(card_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM t_service_card WHERE id=? AND deleted=0", (card_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="卡片不存在")
        conn.execute("UPDATE t_service_card SET deleted=1, updated_time=? WHERE id=?", (utcnow(), card_id))
    log.info("card soft-deleted: %s", card_id)
    return {"code": 0, "message": "success", "data": None}


# ---------- 健康快照 ----------
@app.get("/api/v1/health/snapshot")
def health_snapshot(live: bool = Query(default=False, description="true=实时探测，不落库")) -> dict:
    """每个服务的最新健康快照；表里没有数据时自动实时探测兜底。"""
    if live:
        return _live_probe()

    sql = """
    SELECT h.service_id, h.status, h.latency_ms, h.checked_at
    FROM t_health_snapshot h
    INNER JOIN (
        SELECT service_id, MAX(checked_at) AS mx
        FROM t_health_snapshot GROUP BY service_id
    ) t ON h.service_id = t.service_id AND h.checked_at = t.mx
    ORDER BY h.service_id
    """
    with get_conn() as conn:
        rows = conn.execute(sql).fetchall()
        maint = conn.execute(
            "SELECT biz_id, id FROM t_service_card "
            "WHERE deleted=0 AND status='ACTIVE' AND maintenance=1"
        ).fetchall()

    if not rows and not maint:
        return _live_probe()

    maint_keys = {m["biz_id"] or m["id"] for m in maint}
    data = [
        {
            "service_id": r["service_id"],
            "status": r["status"],
            "latency_ms": r["latency_ms"],
            "checked_at": r["checked_at"],
        }
        for r in rows if r["service_id"] not in maint_keys
    ]
    now = utcnow()
    data.extend(
        {"service_id": k, "status": "MAINTENANCE", "latency_ms": None, "checked_at": now}
        for k in sorted(maint_keys)
    )
    return {"code": 0, "message": "success", "data": data, "total": len(data)}


def _live_probe() -> dict:
    """实时探测所有启用卡片（不落库）。"""
    with get_conn() as conn:
        cards = conn.execute(
            "SELECT id, biz_id, name, url, maintenance FROM t_service_card "
            "WHERE deleted=0 AND status='ACTIVE' ORDER BY sort_order"
        ).fetchall()
    out = []
    now = utcnow()
    for c in cards:
        key = c["biz_id"] or c["id"]
        if c["maintenance"]:
            out.append({"service_id": key, "status": "MAINTENANCE", "latency_ms": None, "checked_at": now})
            continue
        st, ms = probe_url(c["url"])
        out.append({"service_id": key, "status": st, "latency_ms": ms, "checked_at": now})
    return {"code": 0, "message": "success", "data": out, "total": len(out), "live": True}


# 历史趋势：状态聚合优先级（桶内取最差）与降采样上限
STATUS_RANK = {"UNKNOWN": 0, "ONLINE": 1, "DEGRADED": 2, "OFFLINE": 3}
HISTORY_MAX_POINTS = 120


def _resolve_service_key(service_id: str) -> str:
    """
    快照表 service_id 归一化：采集器写入的是 biz_id（无 biz_id 时用卡片 id）。
    先按 biz_id 匹配卡片，再按卡片 id 反查 biz_id；找不到原样返回（服务可能已删除）。
    """
    with get_conn() as conn:
        row = conn.execute(
            "SELECT biz_id, id FROM t_service_card WHERE biz_id=? OR id=? LIMIT 1",
            (service_id, service_id),
        ).fetchone()
    if row is None:
        return service_id
    return row["biz_id"] or row["id"]


@app.get("/api/v1/health/history/{service_id}")
def health_history(
    service_id: str,
    hours: int = Query(default=24, ge=1, le=168, description="回溯小时数（1..168）"),
) -> dict:
    """
    某服务近 N 小时健康趋势：原始快照按时间分桶降采样，最多返回 120 个点。
    每点：ts（桶起始时间）、status（桶内最差状态 OFFLINE>DEGRADED>ONLINE）、
    latency_ms（桶内平均延迟）、probes（桶内条数）。无数据返回空列表（不 404）。
    """
    from datetime import timedelta

    sid = _resolve_service_key(service_id)
    end_dt = datetime.now(timezone.utc).replace(microsecond=0)
    start_dt = end_dt - timedelta(hours=hours)
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")

    with get_conn() as conn:
        rows = conn.execute(
            "SELECT status, latency_ms, checked_at FROM t_health_snapshot "
            "WHERE service_id=? AND checked_at >= ? ORDER BY checked_at ASC",
            (sid, start_str),
        ).fetchall()

    # 窗口内等分桶（相对窗口起点对齐），ceil 除法保证桶数不超过 HISTORY_MAX_POINTS
    window_seconds = hours * 3600
    bucket_seconds = -(-window_seconds // HISTORY_MAX_POINTS)
    start_epoch = int(start_dt.timestamp())

    buckets: dict[int, dict] = {}
    for r in rows:
        try:
            ts_epoch = int(datetime.strptime(
                r["checked_at"], "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=timezone.utc).timestamp())
        except (TypeError, ValueError):
            continue  # 脏数据跳过，不影响整体趋势
        idx = min(HISTORY_MAX_POINTS - 1, max(0, (ts_epoch - start_epoch) // bucket_seconds))
        b = buckets.get(idx)
        if b is None:
            b = buckets[idx] = {"probes": 0, "status": "UNKNOWN", "lat_sum": 0, "lat_n": 0}
        b["probes"] += 1
        st = r["status"] if r["status"] in STATUS_RANK else "UNKNOWN"
        if STATUS_RANK[st] > STATUS_RANK[b["status"]]:
            b["status"] = st
        if r["latency_ms"] is not None:
            b["lat_sum"] += int(r["latency_ms"])
            b["lat_n"] += 1

    data = []
    for idx in sorted(buckets):
        b = buckets[idx]
        ts = datetime.fromtimestamp(
            start_epoch + idx * bucket_seconds, tz=timezone.utc
        ).strftime("%Y-%m-%d %H:%M:%S")
        data.append({
            "ts": ts,
            "status": b["status"],
            "latency_ms": int(b["lat_sum"] / b["lat_n"]) if b["lat_n"] else None,
            "probes": b["probes"],
        })

    return {
        "code": 0,
        "message": "success",
        "data": data,
        "total": len(data),
        "service_id": sid,
        "hours": hours,
    }


@app.get("/api/v1/health/summary")
def health_summary() -> dict:
    """健康汇总：总数/各状态计数 + 总体判定（HEALTHY / WARNING / CRITICAL）。"""
    with get_conn() as conn:
        cards = conn.execute(
            "SELECT biz_id, id, maintenance FROM t_service_card WHERE deleted=0 AND status='ACTIVE'"
        ).fetchall()
        rows = conn.execute(
            """
            SELECT h.service_id, h.status
            FROM t_health_snapshot h
            INNER JOIN (
                SELECT service_id, MAX(checked_at) AS mx
                FROM t_health_snapshot GROUP BY service_id
            ) t ON h.service_id = t.service_id AND h.checked_at = t.mx
            """
        ).fetchall()

    latest = {r["service_id"]: r["status"] for r in rows}
    counts = {"ONLINE": 0, "DEGRADED": 0, "OFFLINE": 0, "UNKNOWN": 0, "MAINTENANCE": 0}
    for c in cards:
        if c["maintenance"]:
            counts["MAINTENANCE"] += 1
            continue
        key = c["biz_id"] or c["id"]
        st = latest.get(key, "UNKNOWN")
        if st == "MAINTENANCE" or st not in counts:
            st = "UNKNOWN"
        counts[st] += 1

    total = len(cards)
    if total == 0:
        overall = "UNKNOWN"
    elif counts["OFFLINE"] > 0:
        overall = "CRITICAL"
    elif counts["DEGRADED"] > 0 or counts["UNKNOWN"] > 0:
        overall = "WARNING"
    else:
        overall = "HEALTHY"

    return {
        "code": 0,
        "message": "success",
        "data": {
            "total": total,
            "online": counts["ONLINE"],
            "degraded": counts["DEGRADED"],
            "offline": counts["OFFLINE"],
            "unknown": counts["UNKNOWN"],
            "maintenance": counts["MAINTENANCE"],
            "overall": overall,
            "generated_at": utcnow(),
        },
    }


@app.get("/api/v1/uptime")
def uptime(days: int = Query(default=7, ge=1, le=90, description="统计天数")) -> dict:
    """
    每个服务近 N 天可用率（按天）。口径：ONLINE 与 DEGRADED 均计为「可达」。
    数据源：t_health_daily（历史日聚合）+ t_health_snapshot（窗口内尚未滚动的原始数据）。
    两者按「天」merge：有原始数据的当天以原始为准（更完整），否则用日聚合。
    """
    from datetime import timedelta

    start_day = (datetime.now(timezone.utc) - timedelta(days=days - 1)).strftime("%Y-%m-%d")

    with get_conn() as conn:
        daily = conn.execute(
            "SELECT service_id, day, probes, online, degraded, offline, avg_latency_ms "
            "FROM t_health_daily WHERE day >= ? ORDER BY day ASC",
            (start_day,),
        ).fetchall()
        raw_rows = conn.execute(
            """
            SELECT service_id,
                   substr(checked_at, 1, 10) AS day,
                   COUNT(*) AS probes,
                   SUM(CASE WHEN status='ONLINE'   THEN 1 ELSE 0 END) AS online,
                   SUM(CASE WHEN status='DEGRADED' THEN 1 ELSE 0 END) AS degraded,
                   SUM(CASE WHEN status='OFFLINE'  THEN 1 ELSE 0 END) AS offline,
                   CAST(AVG(latency_ms) AS INTEGER) AS avg_latency_ms
            FROM t_health_snapshot
            WHERE checked_at >= ?
            GROUP BY service_id, substr(checked_at, 1, 10)
            """,
            (start_day,),
        ).fetchall()

    by_service: dict[str, dict] = {}
    for r in daily:
        by_service.setdefault(r["service_id"], {})[r["day"]] = dict(r)
    for r in raw_rows:  # 原始数据更完整，覆盖同日聚合值
        by_service.setdefault(r["service_id"], {})[r["day"]] = dict(r)

    data = []
    for sid in sorted(by_service):
        per_day = by_service[sid]
        total_p = total_up = total_lat_n = 0
        total_lat = 0
        day_list = []
        d = datetime.now(timezone.utc) - timedelta(days=days - 1)
        for _ in range(days):
            key = d.strftime("%Y-%m-%d")
            row = per_day.get(key)
            if row and row["probes"]:
                up = row["online"] + row["degraded"]
                pct = round(up / row["probes"] * 100, 1)
                total_p += row["probes"]
                total_up += up
                if row["avg_latency_ms"] is not None:
                    total_lat += row["avg_latency_ms"] * row["probes"]
                    total_lat_n += row["probes"]
                day_list.append({"day": key, "uptime_pct": pct, "probes": row["probes"]})
            else:
                day_list.append({"day": key, "uptime_pct": None, "probes": 0})
            d += timedelta(days=1)
        data.append({
            "service_id": sid,
            "uptime_pct": round(total_up / total_p * 100, 2) if total_p else None,
            "probes": total_p,
            "avg_latency_ms": int(total_lat / total_lat_n) if total_lat_n else None,
            "days": day_list,
        })

    return {"code": 0, "message": "success", "data": data, "total": len(data), "days": days}


# ---------- 采集器管理 ----------
@app.post("/api/v1/health/collect")
def trigger_collect() -> dict:
    """手动触发一轮健康采集（运维用）。"""
    try:
        res = _collector.collect_once()
    except Exception as ex:
        raise HTTPException(status_code=500, detail=f"采集失败: {ex}")
    online = sum(1 for v in res.values() if v["status"] == "ONLINE")
    return {"code": 0, "message": "success", "data": res, "total": len(res), "online": online}


@app.get("/api/v1/health/collector")
def collector_status() -> dict:
    t = _collector._thread
    return {
        "code": 0,
        "message": "success",
        "data": {
            "running": bool(t and t.is_alive()),
            "interval_seconds": _collector.interval,
            "rounds": _collector._round,
            "last_result": _collector.last_result,
        },
    }


# ---------- 统一异常 ----------
@app.exception_handler(HTTPException)
async def http_exc_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.status_code, "message": str(exc.detail), "data": None},
    )


@app.exception_handler(StarletteHTTPException)
async def starlette_http_exc_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    """兜住未匹配路由(404)/方法不允许(405)等框架层异常，保持统一响应信封。"""
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.status_code, "message": str(exc.detail), "data": None},
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=BIND_HOST, port=BIND_PORT, log_level="info")