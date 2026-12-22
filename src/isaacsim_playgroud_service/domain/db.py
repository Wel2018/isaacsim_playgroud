"""共享 SQLModel/SQLAlchemy 引擎与会话工厂。

场景配置与集成中心两类数据共用同一个 SQLite 文件（默认
``data/playgroud.db``，可用环境变量 ``ISAACSIM_SERVICE_DB`` 覆盖）。
引擎按 :func:`isaacsim_playgroud_service.config.db_path` 惰性建立，
当数据库路径变化时自动释放旧引擎并重建，以配合运行参数页对数据库
路径的切换（该项标注为重启生效，但仓储层仍保持与旧实现一致的惰性
换库能力）。
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.orm import registry
from sqlmodel import Session, SQLModel, create_engine

from ..config import db_path

#: 项目自有的 ORM 注册表与元数据。所有表模型继承 :class:`AppSQLModel`，
#: 而不是直接使用 SQLModel 的全局 ``SQLModel.metadata``：测试会通过删除
#: 并重新导入 ``isaacsim_playgroud_service`` 模块来模拟重启，独立元数据
#: 会随模块重载一起重建，避免同进程内“表重复定义”冲突。
app_registry = registry()


class AppSQLModel(SQLModel, registry=app_registry):
    """全部表模型的声明基类（绑定 :data:`app_registry`）。"""

    __abstract__ = True


_lock = threading.RLock()
_engine = None
_engine_path: Path | None = None


def _build_engine(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # as_posix() 让 Windows 盘符路径也能组成合法的 sqlite:/// URL。
    engine = create_engine(
        f"sqlite:///{path.as_posix()}",
        echo=False,
        connect_args={"check_same_thread": False, "timeout": 10.0},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    return engine


def _create_all(engine) -> None:
    # 局部导入以确保所有表都注册到 app_registry，同时避免导入环。
    from .integrations import db_models as _integrations_models  # noqa: F401
    from .scenes import db_models as _scenes_models  # noqa: F401

    app_registry.metadata.create_all(engine)


def get_engine():
    """返回当前数据库路径对应的进程级引擎（路径变化时自动重建）。

    引擎首次建立（或随路径切换重建）时幂等执行 ``create_all``，与旧原生
    ``sqlite3`` 仓储“首次取连接即执行建表 DDL”的惰性自愈行为保持一致，
    因此即使调用方没有显式执行 :func:`init_db`，表也一定存在。
    """
    global _engine, _engine_path
    path = db_path().resolve()
    with _lock:
        if _engine is None or _engine_path != path:
            if _engine is not None:
                _engine.dispose()
            engine = _build_engine(path)
            _create_all(engine)
            _engine = engine
            _engine_path = path
        return _engine


def init_db() -> None:
    """确保引擎已建立且全部表已创建（幂等）。"""
    get_engine()


@contextmanager
def session_scope() -> Iterator[Session]:
    """事务性 Session：正常提交，异常回滚。"""
    session = Session(get_engine(), expire_on_commit=False)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def dispose_engine() -> None:
    """释放引擎（主要用于测试隔离与显式关闭）；下次访问时惰性重建。"""
    global _engine, _engine_path
    with _lock:
        if _engine is not None:
            _engine.dispose()
        _engine = None
        _engine_path = None
