# -*- coding: utf-8 -*-
"""API 契约测试（只读）

覆盖 7 类对外契约，供前端 / 外部监控长期依赖：
  1. 统一响应信封 {code, message, data}，成功时 code == 0
  2. 响应 Content-Type 为 application/json
  3. 404 错误信封：code == 404、message 为字符串、data 为 None
  4. 请求体校验失败返回 422
  5. OpenAPI 文档可用且包含核心路径
  6. 存活探针幂等（连续两次 200 且 status == "ok"）
  7. 列表接口 total 与 data 长度一致

说明：
  * 本文件只做只读断言，不创建 / 不修改业务数据，可与其他测试任意顺序执行。
  * 不假设 reorder / history / 认证等新增接口存在（其他分支并行开发中）。
"""
import pytest

# 需要校验统一信封的核心读取接口
ENVELOPE_PATHS = [
    "/api/v1/service-cards",
    "/api/v1/health/summary",
    "/api/v1/uptime",
]

JSON_CONTENT_TYPE = "application/json"


def _json_content_type(resp) -> str:
    """取 Content-Type 的媒体类型部分（去掉 charset 等参数并转小写）。"""
    return resp.headers.get("content-type", "").split(";")[0].strip().lower()


def _assert_success_envelope(body: dict) -> None:
    """统一成功信封：三键齐全、code == 0、message 为字符串。"""
    assert isinstance(body, dict), f"响应体应为 JSON 对象，实际为 {type(body)}"
    missing = {"code", "message", "data"} - set(body)
    assert not missing, f"响应缺少统一信封字段: {sorted(missing)}"
    assert body["code"] == 0, f"成功响应 code 应为 0，实际为 {body['code']}"
    assert isinstance(body["message"], str), "message 应为字符串"


@pytest.mark.parametrize("path", ENVELOPE_PATHS)
def test_success_envelope(client, path):
    """契约 1：核心查询接口均返回 {code: 0, message: str, data: ...}。"""
    resp = client.get(path)
    assert resp.status_code == 200, f"{path} 期望 200，实际 {resp.status_code}: {resp.text}"
    _assert_success_envelope(resp.json())


@pytest.mark.parametrize("path", ENVELOPE_PATHS)
def test_content_type_is_json(client, path):
    """契约 2：核心查询接口的 Content-Type 必须是 application/json。"""
    resp = client.get(path)
    assert resp.status_code == 200, f"{path} 期望 200，实际 {resp.status_code}"
    actual = resp.headers.get("content-type")
    assert _json_content_type(resp) == JSON_CONTENT_TYPE, (
        f"{path} Content-Type 期望 {JSON_CONTENT_TYPE}，实际 {actual}"
    )


def test_error_envelope_404(client):
    """契约 3：删除不存在的卡片 → 404，错误体沿用统一信封。"""
    resp = client.delete("/api/v1/service-cards/not-exist")
    assert resp.status_code == 404, f"期望 404，实际 {resp.status_code}: {resp.text}"
    assert _json_content_type(resp) == JSON_CONTENT_TYPE

    body = resp.json()
    assert isinstance(body, dict), "错误响应体应为 JSON 对象"
    assert body.get("code") == 404, f"错误信封 code 应为 404，实际为 {body.get('code')}"
    assert isinstance(body.get("message"), str) and body["message"], "message 应为非空字符串"
    assert "data" in body and body["data"] is None, "错误信封 data 必须为 None"


def test_validation_error_422(client):
    """契约 4：POST 空 body（缺必填字段）→ 422 参数校验错误。"""
    resp = client.post("/api/v1/service-cards", json={})
    assert resp.status_code == 422, f"期望 422，实际 {resp.status_code}: {resp.text}"
    assert _json_content_type(resp) == JSON_CONTENT_TYPE

    body = resp.json()
    assert isinstance(body, dict), "422 响应体应为 JSON 对象"
    assert "detail" in body, "FastAPI 校验错误体应包含 detail 字段"


def test_openapi_document_available(client):
    """契约 5：/openapi.json 可访问，且核心路径已注册。"""
    resp = client.get("/openapi.json")
    assert resp.status_code == 200, f"OpenAPI 期望 200，实际 {resp.status_code}: {resp.text}"

    spec = resp.json()
    assert spec.get("openapi"), "OpenAPI 文档缺少 openapi 版本字段"
    paths = spec.get("paths", {})
    for expected in ("/api/v1/service-cards", "/api/v1/health/summary"):
        assert expected in paths, f"OpenAPI 缺少路径 {expected}"


def test_health_live_idempotent(client):
    """契约 6：存活探针幂等——连续两次均 200 且 status == "ok"。"""
    for i in range(2):
        resp = client.get("/api/v1/health/live")
        assert resp.status_code == 200, f"第 {i + 1} 次调用失败: {resp.text}"
        assert resp.json().get("status") == "ok", f"第 {i + 1} 次调用 status 非 ok"


def test_service_cards_total_matches_data(client):
    """契约 7：列表接口 total 与 data 实际条数一致（分页/总量口径）。"""
    body = client.get("/api/v1/service-cards").json()
    _assert_success_envelope(body)
    assert "total" in body, "列表接口必须返回 total"
    assert isinstance(body["data"], list), "data 应为数组"
    assert body["total"] == len(body["data"]), (
        f"total({body['total']}) 与 data 长度({len(body['data'])}) 不一致"
    )

def test_unmatched_route_uses_envelope(client):
    """未匹配路由的 404 也必须走统一信封（StarletteHTTPException handler）。"""
    r = client.get("/api/v1/definitely-not-exist")
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == 404
    assert body["data"] is None
    assert isinstance(body["message"], str)
