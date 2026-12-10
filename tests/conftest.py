"""测试配置：提供临时数据库 fixture。"""
import os
import sys
import sqlite3
import tempfile
import pytest


def pytest_addoption(parser):
    parser.addoption("--run-live", action="store_true", help="运行需要真实浏览器和外部服务的手动验收测试")


def pytest_ignore_collect(collection_path, config):
    # 实机脚本会在导入时访问正在运行的控制台，必须在收集前隔离。
    is_live = collection_path.name == "test_core_features_live.py" or "e2e_browser" in collection_path.parts
    return is_live and not config.getoption("--run-live")

# 确保项目根目录在 sys.path 中
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _PROJECT_ROOT)
sys.path.insert(0, os.path.join(_PROJECT_ROOT, "interview"))


@pytest.fixture()
def test_db(tmp_path, monkeypatch):
    """每个测试使用独立的临时数据库（仅显式请求的测试才启用）。"""
    db_path = tmp_path / "test_boss.db"
    monkeypatch.setattr("boss_app.core.database.DB_PATH", db_path)

    # 重置线程本地连接缓存
    from boss_app.core.database import init_db, _local, _ctx_conn
    # 上游同时使用了 ContextVar 和 thread-local；两个缓存都需要隔离。
    token = _ctx_conn.set(None)
    if hasattr(_local, "conn") and _local.conn:
        try:
            _local.conn.close()
        except Exception:
            pass
        _local.conn = None
    init_db()

    yield db_path

    # 清理
    conn = _ctx_conn.get()
    if conn is not None:
        conn.close()
    _ctx_conn.reset(token)
    if hasattr(_local, "conn") and _local.conn:
        try:
            _local.conn.close()
        except Exception:
            pass
        _local.conn = None
