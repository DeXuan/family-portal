# -*- coding: utf-8 -*-
"""pytest 夹具：为每个测试会话准备独立临时 DB / 日志目录，并关闭采集器自启动。"""
import os
import sys
import tempfile

import pytest


def _bootstrap_env() -> str:
    """必须在 import app 之前设置环境变量（模块级读取配置）。"""
    tmp = tempfile.mkdtemp(prefix="portal-test-")
    os.environ["PORTAL_DB_PATH"] = os.path.join(tmp, "test.db")
    os.environ["PORTAL_LOG_DIR"] = os.path.join(tmp, "logs")
    os.environ["PORTAL_ENV"] = "test"
    os.environ["PORTAL_COLLECTOR_AUTOSTART"] = "0"
    return tmp


TMP_ROOT = _bootstrap_env()

# 让 tests/ 能 import 项目根目录的 app.py / health_collector.py
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as portal_app          # noqa: E402
import health_collector as hc     # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session")
def client() -> TestClient:
    """进入 lifespan（建表/迁移/seed）的测试客户端。"""
    with TestClient(portal_app.app) as c:
        yield c


@pytest.fixture()
def fake_probe(monkeypatch):
    """把探针替换为可控假实现，避免测试依赖真实网络。"""
    def _patch(status="ONLINE", latency=12):
        calls = {"n": 0}

        def fake(url, timeout=6):
            calls["n"] += 1
            return status, latency

        monkeypatch.setattr(hc, "probe_url", fake)
        monkeypatch.setattr(portal_app, "probe_url", fake)
        return calls

    return _patch


@pytest.fixture()
def db_path() -> str:
    return os.environ["PORTAL_DB_PATH"]