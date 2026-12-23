"""isaacsim_playgroud_service 配置：全部经环境变量注入，默认值指向本项目目录。"""

from __future__ import annotations

import os
import re
from pathlib import Path

SERVICE_NAME = "isaacsim_playgroud_service"
SCHEMA = "isaacsim-session/v1"
USD_SUFFIXES = {".usd", ".usda", ".usdc", ".usdz"}


def is_windows() -> bool:
    return os.name == "nt"


DEFAULT_ISAAC_ROOT = (
    r"D:\wk\dev\nv\isaac-sim-standalone-6.2.0-windows-x86_64"
    if is_windows()
    else "/home/dell/data/nv/isaac-sim-standalone-6.2.0-linux-x86_64"
)


def project_root() -> Path:
    """src/isaacsim_playgroud_service/config.py -> 项目根。"""
    return Path(__file__).resolve().parents[2]


def sessions_dir() -> Path:
    override = os.getenv("ISAACSIM_SERVICE_SESSIONS_DIR", "").strip()
    return Path(override) if override else project_root() / "data" / "sessions"


def logs_dir() -> Path:
    override = os.getenv("ISAACSIM_SERVICE_LOG_DIR", "").strip()
    return Path(override) if override else project_root() / "data" / "logs"


def configs_dir() -> Path:
    override = os.getenv("ISAACSIM_SERVICE_CONFIG_DIR", "").strip()
    return Path(override) if override else project_root() / "configs"


def tasks_dir() -> Path:
    """编译生成的任务定义目录（由操作指令生成，不再手工编写）。"""
    override = os.getenv("ISAACSIM_SERVICE_TASKS_DIR", "").strip()
    return Path(override) if override else project_root() / "data" / "generated"


def db_path() -> Path:
    """SQLite3 场景配置库路径。"""
    override = os.getenv("ISAACSIM_SERVICE_DB", "").strip()
    return Path(override) if override else project_root() / "data" / "playgroud.db"


def package_root() -> Path:
    """Python 包根目录（src/isaacsim_playgroud_service）。"""
    return Path(__file__).resolve().parent


def package_seeds_dir() -> Path:
    """随包发布的出厂种子目录（仅空库/缺行时导入，运行时以数据库为准）。"""
    return package_root() / "seeds"


def scene_seeds_dir() -> Path:
    """随包发布的场景配置 YAML 种子目录（首次启动时导入 SQLite）。"""
    return package_seeds_dir() / "scenes" / "seeds"


def scenes_dir() -> Path:
    """场景目录（scenes/*.usd(a|c|z)；场景配置持久化在 SQLite）。"""
    override = os.getenv("ISAACSIM_SERVICE_SCENES_DIR", "").strip()
    return Path(override) if override else project_root() / "scenes"


def task_runs_dir() -> Path:
    """任务运行记录目录（<run_id>.json）。"""
    override = os.getenv("ISAACSIM_SERVICE_TASK_RUNS_DIR", "").strip()
    return Path(override) if override else project_root() / "data" / "task_runs"


def log_retention_days() -> int:
    """结构化日志保留天数（默认 7 天，最小 1 天）。"""
    raw = os.getenv("ISAACSIM_SERVICE_LOG_RETENTION_DAYS", "7").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 7


def web_dir() -> Path:
    return Path(__file__).resolve().parent / "web"


def isaac_root() -> str:
    return os.getenv("ISAAC_SIM_ROOT", DEFAULT_ISAAC_ROOT)


def service_version() -> str:
    """服务版本：优先读已安装分发包元数据，回退源码树 pyproject.toml。"""
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("isaacsim-playgroud-service")
        except PackageNotFoundError:
            pass
    except Exception:
        pass
    try:
        import tomllib

        data = tomllib.loads((project_root() / "pyproject.toml").read_text(encoding="utf-8"))
        return str(data.get("project", {}).get("version") or "0.0.0")
    except Exception:
        return "0.0.0"


def isaacsim_version() -> str:
    """Isaac Sim 版本：读取安装根目录 VERSION 文件（首行），回退从目录名解析；未知返回空串。"""
    root = Path(isaac_root())
    version_file = root / "VERSION"
    if version_file.is_file():
        try:
            text = version_file.read_text(encoding="utf-8", errors="ignore").strip()
            if text:
                return text.splitlines()[0].strip()
        except OSError:
            pass
    match = re.search(r"(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)", root.name)
    return match.group(1) if match else ""


def live_ttl() -> float:
    raw = os.getenv("ISAACSIM_SERVICE_LIVE_TTL_S", "15").strip()
    try:
        return max(3.0, float(raw))
    except ValueError:
        return 15.0


def usd_browse_roots() -> list[Path]:
    override = os.getenv("ISAACSIM_SERVICE_USD_ROOTS", "").strip()
    # Windows 盘符自带冒号，必须按平台分隔符（Windows 为 ';'）拆分。
    candidates = (
        [Path(item.strip()).expanduser() for item in override.split(os.pathsep) if item.strip()]
        if override
        else [project_root(), Path(isaac_root()), project_root() / "data"]
    )
    roots: list[Path] = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def service_port() -> int:
    raw = os.getenv("ISAACSIM_SERVICE_PORT", "18100").strip()
    try:
        return int(raw)
    except ValueError:
        return 18100


def service_host() -> str:
    return os.getenv("ISAACSIM_SERVICE_HOST", "127.0.0.1").strip() or "127.0.0.1"


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


def _env_port(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        port = int(raw)
    except ValueError:
        return default
    return port if 1 <= port <= 65535 else default


def webrtc_enabled() -> bool:
    """是否启用 WebRTC 相机预览（默认启用；禁用后网页端回退为 JPEG 帧预览）。"""
    return _env_flag("ISAACSIM_WEBRTC_ENABLED", True)


def mediamtx_dir() -> Path:
    """MediaMTX 组件目录（含 mediamtx / mediamtx.exe 与默认配置）。"""
    return project_root() / "runtime" / "mediamtx"


def mediamtx_bin() -> Path | None:
    override = os.getenv("ISAACSIM_WEBRTC_MEDIAMTX_BIN", "").strip()
    name = "mediamtx.exe" if is_windows() else "mediamtx"
    candidate = Path(override) if override else mediamtx_dir() / name
    return candidate if candidate.is_file() else None


def webrtc_dir() -> Path:
    """服务生成的 MediaMTX 运行配置与日志目录。"""
    override = os.getenv("ISAACSIM_WEBRTC_DATA_DIR", "").strip()
    return Path(override) if override else project_root() / "data" / "mediamtx"


def webrtc_rtsp_port() -> int:
    return _env_port("ISAACSIM_WEBRTC_RTSP_PORT", 8554)


def webrtc_web_port() -> int:
    return _env_port("ISAACSIM_WEBRTC_WEB_PORT", 8889)


def webrtc_udp_port() -> int:
    return _env_port("ISAACSIM_WEBRTC_UDP_PORT", 8189)


def webrtc_rtsp_url() -> str:
    """Kit 侧推流使用的 RTSP 基地址（注入给托管的 Isaac Sim 进程）。"""
    override = os.getenv("ISAACSIM_WEBRTC_RTSP_URL", "").strip()
    return override.rstrip("/") if override else f"rtsp://127.0.0.1:{webrtc_rtsp_port()}"


def webrtc_public_host() -> str:
    """浏览器访问 WebRTC 使用的服务主机名/IP；空表示跟随浏览器地址栏主机。"""
    return os.getenv("ISAACSIM_WEBRTC_PUBLIC_HOST", "").strip()


#: 相机预览（WebRTC 推流）帧率：默认 30fps，允许 1..120fps。
WEBRTC_FPS_DEFAULT = 30
WEBRTC_FPS_MIN = 1
WEBRTC_FPS_MAX = 120


def webrtc_fps_default() -> int:
    """默认推流帧率：可由 ISAACSIM_WEBRTC_FPS 覆盖，超出 1..120 时夹紧。"""
    raw = os.getenv("ISAACSIM_WEBRTC_FPS", "").strip()
    try:
        value = int(round(float(raw))) if raw else WEBRTC_FPS_DEFAULT
    except ValueError:
        value = WEBRTC_FPS_DEFAULT
    return max(WEBRTC_FPS_MIN, min(WEBRTC_FPS_MAX, value))
