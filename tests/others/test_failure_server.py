"""deploy/failure-server/server.py 单文件服务的契约测试。

服务端不在包内, 用 importlib 从文件路径加载。覆盖:
- lifespan 起停: 启动钩子(API_KEY 检查/建库/保留清理/维护循环)与关闭回收
- 公开上报端点 + 鉴权读端点
- 请求体上限中间件(Content-Length 超限 413)

环境变量 API_KEY 用含非十六进制字符的占位串, 避免触发卫生测试对
「32 位以上 hex 赋给 token/key 变量」的误报; DATA_DIR 指向 tmp_path。
"""

import importlib.util
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).parent.parent.parent
SERVER_PY = REPO_ROOT / "deploy" / "failure-server" / "server.py"
# ≥32 字符且含非十六进制字符(字母 g-z 与连字符), 不可能被当作真实凭据
FAKE_KEY = "integration-test-key-not-hex-0123456789-zyxwv!"
REPORT_URL = "https://www.bilibili.com/video/BV1xx411c7mD"


@pytest.fixture
def server_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """以假 key 与 tmp 数据目录加载单文件服务, 每个测试拿到全新的限流桶。"""
    monkeypatch.setenv("API_KEY", FAKE_KEY)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    spec = importlib.util.spec_from_file_location("failure_server_under_test", SERVER_PY)
    assert spec is not None and spec.loader is not None, "server.py 加载失败"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _auth_header() -> dict[str, str]:
    return {"Authorization": f"Bearer {FAKE_KEY}"}


def test_lifespan_startup_and_shutdown(server_module, tmp_path: Path):
    """with TestClient 进入/退出 lifespan: 启动钩子生效, 关闭回收后台任务。"""
    with TestClient(server_module.app) as client:
        # 启动钩子: 建库 + 保留清理已执行, 维护循环任务已启动且被持引用
        assert (tmp_path / "failures.db").exists()
        assert server_module._maintenance_task is not None
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
    # 关闭钩子: 维护任务被取消并置空
    assert server_module._maintenance_task is None


def test_report_and_authed_read(server_module):
    """合法上报入库; 读端点无 key 返回 401, 带正确 key 可查到该记录。"""
    with TestClient(server_module.app) as client:
        assert client.get("/api/failures").status_code == 401
        assert (
            client.get("/api/failures", headers={"Authorization": "Bearer wrong-key"}).status_code
            == 403
        )

        resp = client.post(
            "/api/report",
            json={"url": REPORT_URL, "platform": "bilibili", "error": "unit-test failure"},
        )
        assert resp.status_code == 200

        listed = client.get("/api/failures", headers=_auth_header())
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert len(items) == 1
        assert items[0]["platform"] == "bilibili"
        assert items[0]["url"] == REPORT_URL


def test_oversized_body_rejected_with_413(server_module):
    """Content-Length 超过应用层上限直接 413, 不进入鉴权/限流/白名单逻辑。"""
    with TestClient(server_module.app) as client:
        oversized = b"x" * (server_module._MAX_BODY_BYTES + 1)
        resp = client.post(
            "/api/report",
            content=oversized,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 413
        # 上限内的小请求不受影响(仅超上限拦截)
        resp = client.post(
            "/api/report",
            json={"url": REPORT_URL, "platform": "bilibili", "error": "unit-test failure"},
        )
        assert resp.status_code == 200
