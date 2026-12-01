# -*- coding: utf-8 -*-
"""告警模块单测：状态变化 / 恢复 / 重复提醒 / 维护模式豁免 / 采集器集成。"""
import http.server
import threading

import health_collector as hc
from notify import AlertNotifier


class _Capture(http.server.BaseHTTPRequestHandler):
    received: list[str] = []

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length", 0) or 0)
        _Capture.received.append(self.rfile.read(n).decode("utf-8"))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):  # 静音
        pass


def _start_server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/topic"


def _res(status: str, name: str = "测试服务") -> dict:
    return {"svc": {"status": status, "name": name, "latency_ms": 10}}


def test_disabled_by_default():
    n = AlertNotifier("")
    assert n.enabled is False
    assert n.process(_res("OFFLINE")) == []
    assert n.process(_res("ONLINE")) == []
    assert n.sent_count == 0


def test_transition_and_recovery():
    _Capture.received.clear()
    srv, url = _start_server()
    try:
        n = AlertNotifier(url, repeat_minutes=30)
        assert n.process(_res("ONLINE"), now=1000) == []          # 首次只建基线
        sent = n.process(_res("OFFLINE"), now=1060)               # 在线 -> 离线
        assert len(sent) == 1 and "离线" in sent[0]
        assert n.process(_res("OFFLINE"), now=1120) == []         # 重复期内不刷
        sent = n.process(_res("ONLINE"), now=1180)                # 恢复
        assert len(sent) == 1 and "→ 在线" in sent[0]
        assert len(_Capture.received) == 2
        assert "【家庭门户】" in _Capture.received[0]
    finally:
        srv.shutdown()


def test_repeat_reminder():
    _Capture.received.clear()
    srv, url = _start_server()
    try:
        n = AlertNotifier(url, repeat_minutes=30)
        n.process(_res("ONLINE"), now=0)
        n.process(_res("OFFLINE"), now=10)                        # 变化告警
        assert len(_Capture.received) == 1
        sent = n.process(_res("OFFLINE"), now=10 + 31 * 60)       # 超过重复间隔
        assert len(sent) == 1 and "仍然离线" in sent[0]
    finally:
        srv.shutdown()


def test_maintenance_ignored():
    _Capture.received.clear()
    srv, url = _start_server()
    try:
        n = AlertNotifier(url)
        n.process(_res("ONLINE"), now=0)
        assert n.process(_res("MAINTENANCE"), now=10) == []       # 进入维护不告警
        assert n.process(_res("OFFLINE"), now=20) == []           # 维护 -> 离线不告警
        assert n.process(_res("MAINTENANCE"), now=30) == []       # 回到维护不告警
        assert _Capture.received == []
    finally:
        srv.shutdown()


def test_collector_invokes_notifier(db_path, client, monkeypatch):
    """采集器应把每轮结果交给 notifier（用假对象验证，不打网络）。"""
    calls = []

    class FakeNotifier:
        def process(self, result):
            calls.append(dict(result))
            return []

    monkeypatch.setattr(hc, "probe_url", lambda url, timeout=6: ("ONLINE", 3))
    collector = hc.HealthCollector(db_path, interval=60, notifier=FakeNotifier())
    result = collector.collect_once()
    assert len(calls) == 1
    assert set(calls[0].keys()) == set(result.keys())
    assert all(v["status"] == "ONLINE" for v in calls[0].values())


def test_notifier_failure_does_not_break_collect(db_path, client, monkeypatch):
    """notifier 抛异常时采集必须正常返回业务结果。"""
    class BoomNotifier:
        def process(self, result):
            raise RuntimeError("boom")

    monkeypatch.setattr(hc, "probe_url", lambda url, timeout=6: ("ONLINE", 3))
    collector = hc.HealthCollector(db_path, interval=60, notifier=BoomNotifier())
    result = collector.collect_once()
    assert len(result) >= 10