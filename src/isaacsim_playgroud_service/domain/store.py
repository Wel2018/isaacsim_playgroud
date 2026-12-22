"""会话存储、目录浏览与帧缓存。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from .models import (
    AssetInfo, BrowseTreeNode, BrowseTreeResponse, CommandModel, ConfigInfo,
    ConfigListResponse, LiveSessionInfo, SessionConfig,
    UsdBreadcrumb, UsdBrowseEntry, UsdBrowseResponse,
)
from ..config import configs_dir, isaac_root, live_ttl, logs_dir, usd_browse_roots

@dataclass
class _Runtime:
    process: subprocess.Popen[bytes] | None = None
    phase: str = "stopped"
    message: str = ""
    command: tuple[str, ...] = ()
    log_path: Path | None = None
    #: 最近一次实际启动使用的模式（gui / headless）；空字符串表示尚未启动。
    launch_mode: str = ""
    live_assets: list[dict[str, Any]] = field(default_factory=list)
    assets_reported_at: float | None = None
    pending_commands: deque[CommandModel] = field(default_factory=deque)


@dataclass
class _LiveLease:
    """一次 Isaac Sim 会话的心跳租约；由 Kit 扩展注册和续租。"""

    session_id: str
    pid: int | None = None
    host: str = ""
    mode: str = "external"
    started_at: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    cameras: list[str] = field(default_factory=list)


@dataclass
class ServiceState:
    sessions_dir: Path
    sessions: dict[str, SessionConfig] = field(default_factory=dict)
    runtimes: dict[str, _Runtime] = field(default_factory=dict)
    live: dict[str, _LiveLease] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def __post_init__(self) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self._load_all()

    def _path(self, session_id: str) -> Path:
        if not session_id or "/" in session_id or "\\" in session_id or session_id in {".", ".."}:
            raise HTTPException(status_code=400, detail=f"非法会话 ID: {session_id}")
        return self.sessions_dir / f"{session_id}.json"

    def _load_all(self) -> None:
        for path in sorted(self.sessions_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                cfg = SessionConfig.model_validate(data)
                self.sessions[cfg.id] = cfg
            except (ValueError, OSError):
                continue

    def reload_sessions(self) -> None:
        """重新扫描会话目录，让外部（如 run_session.sh）写入的会话立即可见。"""
        with self._lock:
            self._load_all()

    def put(self, cfg: SessionConfig) -> None:
        with self._lock:
            self.sessions[cfg.id] = cfg
            self._path(cfg.id).write_text(
                json.dumps(cfg.model_dump(by_alias=True), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def get(self, session_id: str) -> SessionConfig:
        """以磁盘为事实来源；主仓库新建/修改的会话无需重启即可被发现。"""
        with self._lock:
            path = self._path(session_id)
            if path.exists():
                try:
                    cfg = SessionConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
                except (ValueError, OSError) as exc:
                    raise HTTPException(status_code=422, detail=f"会话配置无效: {session_id}") from exc
                self.sessions[cfg.id] = cfg
            else:
                # 主仓库已删除该会话，丢弃可能残留的内存副本。
                self.sessions.pop(session_id, None)
            cfg = self.sessions.get(session_id)
            if cfg is None:
                raise HTTPException(status_code=404, detail=f"未知会话: {session_id}")
            return cfg

    def delete(self, session_id: str) -> None:
        with self._lock:
            if session_id not in self.sessions:
                raise HTTPException(status_code=404, detail=f"未知会话: {session_id}")
            del self.sessions[session_id]
            self._path(session_id).unlink(missing_ok=True)

    def assets(self, session_id: str, *, include_live: bool = False) -> list[AssetInfo]:
        cfg = self.get(session_id)
        result: list[AssetInfo] = []
        for robot in cfg.robots:
            result.append(
                AssetInfo(
                    id=robot.id,
                    kind=robot.kind,
                    usd=robot.usd,
                    prim_path=robot.prim_path,
                    position=robot.base_pose.position,
                    orientation=robot.base_pose.orientation,
                    capabilities=robot.capabilities,
                    metadata_json=json.dumps(
                        {
                            "model": robot.model,
                            "gripper": robot.gripper.model_dump() if robot.gripper else None,
                            "grasp_poses": {k: v.model_dump() for k, v in robot.grasp_poses.items()},
                        },
                        ensure_ascii=False,
                    ),
                )
            )
        for obj in cfg.objects:
            result.append(
                AssetInfo(
                    id=obj.id,
                    kind=obj.kind,
                    usd=obj.usd,
                    prim_path=obj.prim_path,
                    position=obj.initial_pose.position,
                    orientation=obj.initial_pose.orientation,
                    metadata_json=json.dumps(
                        {"size": obj.size, "mass": obj.mass,
                         "grasp_poses": {k: v.model_dump() for k, v in obj.grasp_poses.items()}},
                        ensure_ascii=False,
                    ),
                )
            )
        for cam in cfg.cameras:
            result.append(
                AssetInfo(
                    id=cam.id,
                    kind=cam.kind,
                    prim_path=cam.prim_path,
                    position=cam.position,
                    metadata_json=json.dumps(
                        {"look_at": cam.look_at, "resolution": cam.resolution,
                         "focal_length": cam.focal_length, "enabled": cam.enabled},
                        ensure_ascii=False,
                    ),
                )
            )
        if not include_live:
            return result
        rt = self.runtime(session_id)
        reported_at = rt.assets_reported_at
        by_id = {asset.id: asset for asset in result}
        for live in rt.live_assets:
            asset_id = str(live.get("id", ""))
            if not asset_id:
                continue
            loaded = live.get("loaded")
            merged_fields = {
                "loaded": bool(loaded) if isinstance(loaded, bool) else None,
                "prim_type": str(live.get("prim_type", "")),
                "runtime_message": str(live.get("message", "")),
                "reported_at": reported_at,
            }
            existing = by_id.get(asset_id)
            if existing is not None:
                for key, value in merged_fields.items():
                    setattr(existing, key, value)
                continue
            extra = AssetInfo(
                id=asset_id,
                kind="runtime_prim",
                usd=str(live.get("usd", "")),
                prim_path=str(live.get("prim_path", "")),
                metadata_json=json.dumps(
                    {"runtime_kind": live.get("kind", "")}, ensure_ascii=False
                ),
                **merged_fields,
            )
            by_id[asset_id] = extra
            result.append(extra)
        return result

    def runtime(self, session_id: str) -> _Runtime:
        with self._lock:
            return self.runtimes.setdefault(session_id, _Runtime())

    def touch_live(self, lease: _LiveLease) -> None:
        with self._lock:
            self.live[lease.session_id] = lease

    def drop_live(self, session_id: str) -> None:
        with self._lock:
            self.live.pop(session_id, None)

    def live_lease(self, session_id: str) -> _LiveLease | None:
        """返回仍在 TTL 内的租约，顺带清理过期项。"""
        ttl = _live_ttl()
        now = time.time()
        with self._lock:
            expired = [sid for sid, item in self.live.items() if now - item.last_seen > ttl]
            for sid in expired:
                self.live.pop(sid, None)
            lease = self.live.get(session_id)
            return lease if lease is not None and now - lease.last_seen <= ttl else None

    def live_sessions(self) -> list[LiveSessionInfo]:
        ttl = _live_ttl()
        now = time.time()
        with self._lock:
            expired = [sid for sid, item in self.live.items() if now - item.last_seen > ttl]
            for sid in expired:
                self.live.pop(sid, None)
            leases = [self.live[sid] for sid in sorted(self.live)]
        result: list[LiveSessionInfo] = []
        for lease in leases:
            rt = self.runtimes.get(lease.session_id)
            managed = rt is not None and rt.process is not None and rt.process.poll() is None
            name = ""
            config = self.sessions.get(lease.session_id)
            if config is not None:
                name = config.name
            result.append(
                LiveSessionInfo(
                    session_id=lease.session_id,
                    pid=lease.pid,
                    host=lease.host,
                    mode=lease.mode,
                    started_at=lease.started_at,
                    last_seen=lease.last_seen,
                    age_seconds=round(now - lease.last_seen, 2),
                    live=True,
                    managed=managed,
                    cameras=list(lease.cameras),
                    session_name=name,
                    phase="running",
                )
            )
        return result

    def runtime_view(self, session_id: str) -> tuple[bool, int | None, str, str, bool, bool]:
        """合并「本服务派生的进程」与「外部会话心跳」两种在线来源。

        返回 (running, pid, phase, message, managed, lease_live)。
        """
        rt = self.runtime(session_id)
        with self._lock:
            proc = rt.process
            spawned = proc is not None and proc.poll() is None
            lease = self.live.get(session_id)
            ttl = _live_ttl()
            lease_live = lease is not None and time.time() - lease.last_seen <= ttl
            if spawned:
                return True, proc.pid, rt.phase, rt.message, True, lease_live
            if lease_live:
                return True, lease.pid, "running", f"外部会话 host={lease.host or 'unknown'}", False, True
            return False, None, "stopped", "", False, False


@dataclass
class FrameCache:
    """最近一次相机 JPEG 帧； newest wins，超时自动失效。"""

    ttl_seconds: float = 30.0
    _frames: dict[tuple[str, str], tuple[float, bytes]] = field(default_factory=dict, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def put(self, session_id: str, camera: str, jpeg: bytes) -> None:
        with self._lock:
            self._frames[(session_id, camera)] = (time.monotonic(), jpeg)

    def get(self, session_id: str, camera: str) -> bytes | None:
        with self._lock:
            key = (session_id, camera)
            entry = self._frames.get(key)
            if entry is None:
                return None
            stamp, jpeg = entry
            if time.monotonic() - stamp > self.ttl_seconds:
                self._frames.pop(key, None)
                return None
            return jpeg

    def cameras(self, session_id: str) -> list[str]:
        with self._lock:
            now = time.monotonic()
            expired = [
                key for key, (stamp, _) in self._frames.items()
                if key[0] == session_id and now - stamp > self.ttl_seconds
            ]
            for key in expired:
                self._frames.pop(key, None)
            return sorted(name for (sid, name) in self._frames if sid == session_id)

def _live_ttl() -> float:
    """心跳租约有效期（秒）；超时未续租的会话自动从 live 列表移除。"""
    return live_ttl()


def _config_dir() -> Path:
    """供编排系统导入的 YAML 配置目录。"""
    return configs_dir()


_CONFIG_SUFFIXES = {".yaml", ".yml"}


def _config_kind(name: str) -> str:
    lowered = name.lower()
    if "node" in lowered:
        return "node_types"
    if "resource" in lowered:
        return "robot_resources"
    return "other"


def _config_infos() -> ConfigListResponse:
    directory = _config_dir()
    configs: list[ConfigInfo] = []
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in _CONFIG_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
                stat = path.stat()
            except OSError:
                continue
            match = re.search(r"^\s*description:\s*(.+?)\s*$", text, re.MULTILINE)
            description = match.group(1).strip("'\" ") if match else path.stem
            configs.append(
                ConfigInfo(
                    name=path.name,
                    kind=_config_kind(path.name),  # type: ignore[arg-type]
                    description=description,
                    sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    size=stat.st_size,
                    path=str(path),
                )
            )
    return ConfigListResponse(directory=str(directory), configs=configs)


def _resolve_config_file(name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or name in {".", ".."}:
        raise HTTPException(status_code=400, detail=f"非法配置名: {name}")
    directory = _config_dir().resolve()
    path = (directory / name).resolve()
    if path.parent != directory or path.suffix.lower() not in _CONFIG_SUFFIXES:
        raise HTTPException(status_code=403, detail=f"配置不在允许目录内: {name}")
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"配置不存在: {name}")
    return path


_USD_SUFFIXES = {".usd", ".usda", ".usdc", ".usdz"}


def _usd_browse_roots() -> list[Path]:
    """目录浏览白名单根：服务目录、Isaac Sim 安装目录、会话数据目录。"""
    return usd_browse_roots()


def _resolve_browse_path(raw: str) -> tuple[Path, list[Path]]:
    roots = _usd_browse_roots()
    if not roots:
        raise HTTPException(status_code=503, detail="未配置可浏览的目录根（ISAACSIM_SERVICE_USD_ROOTS）")
    if not raw.strip():
        return roots[0], roots
    try:
        target = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"非法路径: {raw}") from exc
    if not any(target == root or target.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=403, detail=f"路径不在允许浏览的目录内: {raw}")
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"目录不存在: {raw}")
    if not target.is_dir():
        raise HTTPException(status_code=400, detail=f"不是目录: {raw}")
    return target, roots


def _resolve_usd_file(raw: str) -> Path:
    """校验 USD 文件路径位于白名单目录内且存在（只读解析用）。"""
    roots = _usd_browse_roots()
    if not roots:
        raise HTTPException(status_code=503, detail="未配置可浏览的目录根（ISAACSIM_SERVICE_USD_ROOTS）")
    if not raw.strip():
        raise HTTPException(status_code=400, detail="缺少 USD 路径")
    try:
        target = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"非法路径: {raw}") from exc
    if not any(target == root or target.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=403, detail=f"路径不在允许解析的目录内: {raw}")
    if not target.exists():
        raise HTTPException(status_code=404, detail=f"USD 文件不存在: {raw}")
    if not target.is_file() or target.suffix.lower() not in _USD_SUFFIXES:
        raise HTTPException(status_code=400, detail=f"不是 USD 文件: {raw}")
    return target


def _browse_directory(target: Path, roots: list[Path]) -> UsdBrowseResponse:
    entries: list[UsdBrowseEntry] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"目录读取失败: {exc}") from exc
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            resolved_child = child.resolve()
        except OSError:
            continue
        if not any(resolved_child == root or resolved_child.is_relative_to(root) for root in roots):
            continue
        try:
            stat = resolved_child.stat()
        except OSError:
            continue
        is_dir = resolved_child.is_dir()
        usd = not is_dir and resolved_child.suffix.lower() in _USD_SUFFIXES
        if not is_dir and not usd:
            continue
        entries.append(
            UsdBrowseEntry(
                name=child.name,
                path=str(resolved_child),
                is_dir=is_dir,
                usd=usd,
                size=0 if is_dir else stat.st_size,
                mtime=stat.st_mtime,
            )
        )
    entries.sort(key=lambda item: (not item.is_dir, item.name.lower()))
    # 父目录只在仍位于白名单内时给出，避免面包屑越界。
    parent = target.parent
    parent_allowed = parent != target and any(
        parent == root or parent.is_relative_to(root) for root in roots
    )
    # 面包屑从命中的根开始，逐级到当前目录。
    containing_root = next(
        (root for root in roots if target == root or target.is_relative_to(root)),
        target,
    )
    breadcrumbs: list[UsdBreadcrumb] = []
    cursor = target
    while True:
        breadcrumbs.append(
            UsdBreadcrumb(name=cursor.name or str(cursor), path=str(cursor))
        )
        if cursor == containing_root or cursor.parent == cursor:
            break
        cursor = cursor.parent
    breadcrumbs.reverse()
    return UsdBrowseResponse(
        path=str(target),
        parent=str(parent) if parent_allowed else None,
        roots=[str(root) for root in roots],
        breadcrumbs=breadcrumbs,
        entries=entries,
    )


def _build_tree(
    target: Path,
    roots: list[Path],
    *,
    depth: int,
    max_depth: int,
    max_entries: int,
    budget: list[int],
) -> BrowseTreeNode:
    """递归构建目录层级；符号链接解析后必须仍在白名单内，防止越界读取。"""
    is_dir = target.is_dir()
    usd_count = 0
    children: list[BrowseTreeNode] = []
    truncated = False
    if is_dir and depth < max_depth:
        try:
            entries = sorted(
                (child for child in target.iterdir() if not child.name.startswith(".")),
                key=lambda item: item.name.lower(),
            )
        except OSError:
            entries = []
        shown = 0
        for child in entries:
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
                continue
            is_usd = not resolved.is_dir() and resolved.suffix.lower() in _USD_SUFFIXES
            if not resolved.is_dir() and not is_usd:
                continue
            if budget[0] <= 0 or shown >= max_entries:
                truncated = True
                break
            if resolved.is_dir():
                budget[0] -= 1
                children.append(
                    _build_tree(
                        resolved, roots,
                        depth=depth + 1, max_depth=max_depth,
                        max_entries=max_entries, budget=budget,
                    )
                )
            else:
                usd_count += 1
                children.append(
                    BrowseTreeNode(
                        name=resolved.name,
                        path=str(resolved),
                        is_dir=False,
                    )
                )
            shown += 1
    return BrowseTreeNode(
        name=target.name or str(target),
        path=str(target),
        is_dir=is_dir,
        usd_count=usd_count,
        children=children,
        truncated=truncated,
    )


def _browse_tree(path: str, max_depth: int, max_entries: int) -> BrowseTreeResponse:
    target, roots = _resolve_browse_path(path)
    depth_limit = max(1, min(max_depth, 6))
    per_dir_limit = max(1, min(max_entries, 200))
    budget = [500]
    if path.strip():
        nodes = [
            _build_tree(target, roots, depth=0, max_depth=depth_limit,
                        max_entries=per_dir_limit, budget=budget)
        ]
    else:
        nodes = []
        for root in roots:
            if budget[0] <= 0:
                break
            budget[0] -= 1
            nodes.append(
                _build_tree(root, roots, depth=0, max_depth=depth_limit,
                            max_entries=per_dir_limit, budget=budget)
            )
    return BrowseTreeResponse(
        roots=[str(root) for root in roots],
        nodes=nodes,
        max_depth=depth_limit,
        truncated=budget[0] <= 0 or any(node.truncated for node in nodes),
    )


def _process_log_dir() -> Path:
    return logs_dir()


def _process_log_path(session_id: str) -> Path:
    if not session_id or "/" in session_id or "\\" in session_id or session_id in {".", ".."}:
        raise HTTPException(status_code=400, detail=f"非法会话 ID: {session_id}")
    return _process_log_dir() / f"{session_id}.log"


def _write_log_marker(path: Path, action: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"\n=== {stamp} {action} ===\n")
        handle.flush()


def _default_sessions_dir() -> Path:
    from ..config import sessions_dir

    return sessions_dir()


state = ServiceState(_default_sessions_dir())
frames = FrameCache()


