#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
家庭服务门户 - 状态变化告警（ntfy / 通用 Webhook）
====================================================
设计原则（家庭场景）：
  * **默认完全静默**：不配置 PORTAL_ALERT_URL 就什么都不发，不打扰任何人
  * 只在「状态变化」时发一条；恢复（→在线）也发一条，让家人知道好了
  * 维护模式（MAINTENANCE）不算异常，进出维护都不告警
  * 持续异常按固定间隔重复提醒（默认 30 分钟），避免重复刷屏
  * 发送失败只记日志，绝不阻塞/影响健康采集

配置（环境变量）：
  PORTAL_ALERT_URL         接收 POST 纯文本的地址，例如：
                             https://ntfy.sh/your-family-topic
                             （ntfy 直接支持 `POST 纯文本` 到 topic URL）
  PORTAL_ALERT_REPEAT_MIN  持续异常重复提醒间隔（分钟，默认 30；0=不重复）
"""
from __future__ import annotations

import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("family-portal.alerts")

STATUS_CN = {"ONLINE": "在线", "DEGRADED": "响应慢", "OFFLINE": "离线", "MAINTENANCE": "维护中"}
_ABNORMAL = {"DEGRADED", "OFFLINE"}


class AlertNotifier:
    """状态变化检测 + 告警发送（纯标准库，无第三方依赖）。"""

    def __init__(self, url: str = "", repeat_minutes: int = 30, timeout: int = 5):
        self.url = (url or "").strip()
        self.repeat_seconds = max(0, int(repeat_minutes)) * 60
        self.timeout = timeout
        self._prev: dict[str, str] = {}
        self._last_sent: dict[str, float] = {}
        self.sent_count = 0
        self.failed_count = 0

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    # ---------- 主入口：每轮采集后调用 ----------
    def process(self, result: dict, now: float | None = None) -> list[str]:
        """对比上一轮状态，必要时发送告警。返回本轮已发送的文本列表。"""
        now = time.time() if now is None else now

        if not self.enabled:
            # 未启用也记录基线，便于以后启用时判断准确
            for key, v in result.items():
                self._prev[key] = v.get("status", "UNKNOWN")
            return []

        sent: list[str] = []
        for key, v in result.items():
            st = v.get("status", "UNKNOWN")
            name = v.get("name") or key
            prev = self._prev.get(key)
            self._prev[key] = st

            # 维护模式：不算异常，也不因进出维护而告警
            if st == "MAINTENANCE" or prev == "MAINTENANCE":
                continue
            # 首次采集只建立基线，不告警（避免重启刷屏）
            if prev is None:
                continue

            if st != prev:
                text = self._format(name, prev, st)
                if self._emit(key, text, now):
                    sent.append(text)
            elif st in _ABNORMAL:
                # 持续异常：按间隔重复提醒
                if self.repeat_seconds and now - self._last_sent.get(key, 0.0) >= self.repeat_seconds:
                    text = self._format(name, st, st, repeat=True)
                    if self._emit(key, text, now):
                        sent.append(text)
        return sent

    # ---------- 内部 ----------
    def _format(self, name: str, prev: str, st: str, repeat: bool = False) -> str:
        ts = time.strftime("%H:%M")
        if repeat:
            return f"【家庭门户】{name} 仍然{STATUS_CN.get(st, st)}（{ts}）"
        return f"【家庭门户】{name}：{STATUS_CN.get(prev, prev)} → {STATUS_CN.get(st, st)}（{ts}）"

    def _emit(self, key: str, text: str, now: float) -> bool:
        if self._send(text):
            self._last_sent[key] = now
            return True
        return False

    def _send(self, text: str) -> bool:
        req = urllib.request.Request(
            self.url,
            data=text.encode("utf-8"),
            method="POST",
            headers={
                "User-Agent": "family-portal-alerts/1.0",
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read(64)  # 不关心响应体
            self.sent_count += 1
            log.info("alert sent: %s", text)
            return True
        except (urllib.error.URLError, OSError, Exception) as ex:  # noqa: B014
            self.failed_count += 1
            log.warning("alert failed (non-fatal): %s | %s", text, ex)
            return False