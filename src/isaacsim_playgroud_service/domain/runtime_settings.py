"""设置页可编辑的运行时配置注册表、持久化与实时生效。

设计约束（最小侵入）：

- ``config.py`` 仍是所有配置的唯一读取入口，其 getter 每次调用都读
  ``os.getenv``；本模块只负责把网页提交的值校验后写入 ``os.environ``，
  从而让后续调用立即拿到新值（实时生效）。
- 网页修改持久化到 ``data/runtime-settings.json``（可用环境变量
  ``ISAACSIM_SERVICE_RUNTIME_SETTINGS`` 指向别处，供测试隔离）。
- 优先级：进程启动时已存在的环境变量（启动脚本 / 测试 monkeypatch）
  高于网页持久化值，``apply_persisted`` 只做 ``setdefault``；
  但网页 PUT 会直接覆盖当前进程的 ``os.environ``，因此当前进程实时生效，
  重启后若启动脚本显式注入同名变量，则以启动注入为准。
- 不引入新的第三方依赖。
"""

from __future__ import annotations

import json
import os
import platform as platform_mod
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import config


class RuntimeSettingError(Exception):
    """配置读写/校验业务错误；code 作为 API 稳定错误标识。"""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------

#: 表单控件类型。
SettingType = str  # "text" | "path" | "path_list" | "number" | "boolean"

#: 路径存在性检查方式：None 不检查；path 通用；dir/file 精确；isaac_root 校验启动脚本标记。
PathCheck = str | None


@dataclass(frozen=True)
class SettingSpec:
    key: str
    env: str
    group: str
    label: str
    type: SettingType
    default: Any = None
    help: str = ""
    #: 实时值读取器（优先于环境变量/默认值），保证 UI 显示的就是服务实际使用的值。
    getter: Callable[[], Any] | None = None
    integer: bool = False
    min_value: float | None = None
    max_value: float | None = None
    step: float | None = None
    required: bool = False
    restart_required: bool = False
    check: PathCheck = None


def _project_path(*parts: str) -> str:
    return str(config.project_root().joinpath(*parts))


def _default_usd_roots() -> list[str]:
    return [
        str(config.project_root()),
        str(Path(config.DEFAULT_ISAAC_ROOT)),
        _project_path("data"),
    ]


def _default_mediamtx_bin() -> str:
    name = "mediamtx.exe" if config.is_windows() else "mediamtx"
    return str(config.mediamtx_dir() / name)


SETTING_GROUPS: list[dict[str, str]] = [
    {"key": "isaac", "title": "Isaac Sim 平台", "description": "安装根目录与当前运行平台（自动判断）。"},
    {"key": "paths", "title": "目录与存储", "description": "会话、日志、配置、场景与数据库等路径；修改后对新的读写操作立即生效。"},
    {"key": "runtime", "title": "服务与运行时", "description": "监听地址、超时与日志保留等进程参数。"},
    {"key": "webrtc", "title": "WebRTC 相机预览", "description": "MediaMTX 端口、推流地址与帧率；对新发起的预览/推流生效。"},
]

SETTING_SPECS: list[SettingSpec] = [
    # ---- Isaac Sim 平台 ---------------------------------------------------
    SettingSpec(
        key="isaac_root",
        env="ISAAC_SIM_ROOT",
        group="isaac",
        label="Isaac Sim 安装根目录",
        type="path",
        default=config.DEFAULT_ISAAC_ROOT,
        help="Isaac Sim Standalone 目录，Windows 下应包含 isaac-sim.bat 与 python.bat，Linux 下为 isaac-sim.sh / python.sh。",
        getter=config.isaac_root,
        required=True,
        check="isaac_root",
    ),
    # ---- 目录与存储 -------------------------------------------------------
    SettingSpec(
        key="sessions_dir",
        env="ISAACSIM_SERVICE_SESSIONS_DIR",
        group="paths",
        label="会话目录",
        type="path",
        default=lambda: _project_path("data", "sessions"),
        getter=lambda: str(config.sessions_dir()),
        check="dir",
    ),
    SettingSpec(
        key="logs_dir",
        env="ISAACSIM_SERVICE_LOG_DIR",
        group="paths",
        label="日志目录",
        type="path",
        default=lambda: _project_path("data", "logs"),
        getter=lambda: str(config.logs_dir()),
        check="dir",
    ),
    SettingSpec(
        key="configs_dir",
        env="ISAACSIM_SERVICE_CONFIG_DIR",
        group="paths",
        label="配置目录（YAML 生成写回处）",
        type="path",
        default=lambda: _project_path("configs"),
        getter=lambda: str(config.configs_dir()),
        help="集成中心生成的 node-types / robot-resources YAML 会写回此目录。",
        check="dir",
    ),
    SettingSpec(
        key="tasks_dir",
        env="ISAACSIM_SERVICE_TASKS_DIR",
        group="paths",
        label="生成任务目录",
        type="path",
        default=lambda: _project_path("data", "generated"),
        getter=lambda: str(config.tasks_dir()),
        check="dir",
    ),
    SettingSpec(
        key="scenes_dir",
        env="ISAACSIM_SERVICE_SCENES_DIR",
        group="paths",
        label="场景资产目录",
        type="path",
        default=lambda: _project_path("scenes"),
        getter=lambda: str(config.scenes_dir()),
        check="dir",
    ),
    SettingSpec(
        key="task_runs_dir",
        env="ISAACSIM_SERVICE_TASK_RUNS_DIR",
        group="paths",
        label="任务运行记录目录",
        type="path",
        default=lambda: _project_path("data", "task_runs"),
        getter=lambda: str(config.task_runs_dir()),
        check="dir",
    ),
    SettingSpec(
        key="db_path",
        env="ISAACSIM_SERVICE_DB",
        group="paths",
        label="SQLite 数据库文件",
        type="path",
        default=lambda: _project_path("data", "playgroud.db"),
        getter=lambda: str(config.db_path()),
        help="场景库与集成中心库共用此 SQLite 文件；运行中的连接不会热切换，修改后需重启服务。",
        check="path",
        restart_required=True,
    ),
    SettingSpec(
        key="usd_roots",
        env="ISAACSIM_SERVICE_USD_ROOTS",
        group="paths",
        label="USD 浏览根目录列表",
        type="path_list",
        default=_default_usd_roots,
        help=f"每行一个目录；持久化时按当前平台路径分隔符 {os.pathsep!r} 拼接。留空恢复默认（项目根 + Isaac 根 + data）。",
    ),
    SettingSpec(
        key="mediamtx_bin",
        env="ISAACSIM_WEBRTC_MEDIAMTX_BIN",
        group="paths",
        label="MediaMTX 可执行文件",
        type="path",
        default=_default_mediamtx_bin,
        help="留空时使用 runtime/mediamtx 下的 mediamtx(.exe)。",
        check="file",
    ),
    SettingSpec(
        key="webrtc_data_dir",
        env="ISAACSIM_WEBRTC_DATA_DIR",
        group="paths",
        label="MediaMTX 运行数据目录",
        type="path",
        default=lambda: _project_path("data", "mediamtx"),
        getter=lambda: str(config.webrtc_dir()),
        check="dir",
    ),
    # ---- 服务与运行时 -----------------------------------------------------
    SettingSpec(
        key="service_host",
        env="ISAACSIM_SERVICE_HOST",
        group="runtime",
        label="监听地址",
        type="text",
        default="127.0.0.1",
        getter=config.service_host,
        required=True,
        restart_required=True,
    ),
    SettingSpec(
        key="service_port",
        env="ISAACSIM_SERVICE_PORT",
        group="runtime",
        label="监听端口",
        type="number",
        default=18100,
        getter=config.service_port,
        integer=True,
        min_value=1,
        max_value=65535,
        step=1,
        restart_required=True,
    ),
    SettingSpec(
        key="live_ttl_s",
        env="ISAACSIM_SERVICE_LIVE_TTL_S",
        group="runtime",
        label="实时状态 TTL（秒）",
        type="number",
        default=15.0,
        getter=config.live_ttl,
        min_value=3.0,
        step=0.5,
    ),
    SettingSpec(
        key="log_retention_days",
        env="ISAACSIM_SERVICE_LOG_RETENTION_DAYS",
        group="runtime",
        label="日志保留天数",
        type="number",
        default=7,
        getter=config.log_retention_days,
        integer=True,
        min_value=1,
        step=1,
    ),
    # ---- WebRTC -----------------------------------------------------------
    SettingSpec(
        key="webrtc_enabled",
        env="ISAACSIM_WEBRTC_ENABLED",
        group="webrtc",
        label="启用 WebRTC 相机预览",
        type="boolean",
        default=True,
        getter=config.webrtc_enabled,
        help="关闭后网页端自动回退为 JPEG 帧预览。",
    ),
    SettingSpec(
        key="webrtc_rtsp_port",
        env="ISAACSIM_WEBRTC_RTSP_PORT",
        group="webrtc",
        label="RTSP 端口",
        type="number",
        default=8554,
        getter=config.webrtc_rtsp_port,
        integer=True,
        min_value=1,
        max_value=65535,
        step=1,
    ),
    SettingSpec(
        key="webrtc_web_port",
        env="ISAACSIM_WEBRTC_WEB_PORT",
        group="webrtc",
        label="WebRTC 信令/Web 端口",
        type="number",
        default=8889,
        getter=config.webrtc_web_port,
        integer=True,
        min_value=1,
        max_value=65535,
        step=1,
    ),
    SettingSpec(
        key="webrtc_udp_port",
        env="ISAACSIM_WEBRTC_UDP_PORT",
        group="webrtc",
        label="WebRTC UDP 端口",
        type="number",
        default=8189,
        getter=config.webrtc_udp_port,
        integer=True,
        min_value=1,
        max_value=65535,
        step=1,
    ),
    SettingSpec(
        key="webrtc_rtsp_url",
        env="ISAACSIM_WEBRTC_RTSP_URL",
        group="webrtc",
        label="Kit 推流 RTSP 基地址",
        type="text",
        default=lambda: f"rtsp://127.0.0.1:{config.webrtc_rtsp_port()}",
        getter=config.webrtc_rtsp_url,
        help="留空时按 RTSP 端口自动拼装为 rtsp://127.0.0.1:<port>。",
    ),
    SettingSpec(
        key="webrtc_public_host",
        env="ISAACSIM_WEBRTC_PUBLIC_HOST",
        group="webrtc",
        label="浏览器访问 WebRTC 的主机名",
        type="text",
        default="",
        getter=config.webrtc_public_host,
        help="留空表示跟随浏览器地址栏主机。",
    ),
    SettingSpec(
        key="webrtc_fps",
        env="ISAACSIM_WEBRTC_FPS",
        group="webrtc",
        label="默认推流帧率（fps）",
        type="number",
        default=30,
        getter=config.webrtc_fps_default,
        integer=True,
        min_value=1,
        max_value=120,
        step=1,
    ),
]

SPEC_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in SETTING_SPECS}


# ---------------------------------------------------------------------------
# 持久化存储
# ---------------------------------------------------------------------------


def runtime_settings_path() -> Path:
    override = os.getenv("ISAACSIM_SERVICE_RUNTIME_SETTINGS", "").strip()
    if override:
        return Path(override)
    return config.project_root() / "data" / "runtime-settings.json"


class RuntimeSettingsStore:
    """JSON 文件持久化 + 当前进程 os.environ 实时覆盖（单例）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._loaded = False
        #: key -> {"value": env 字符串, "updated_at": epoch}
        self._data: dict[str, dict[str, Any]] = {}
        #: 本进程内通过 API 改过的键（source 展示为 runtime）。
        self._dirty: set[str] = set()
        #: 模块导入时进程里已经存在的注册表环境变量（启动脚本/测试注入）。
        self._startup_env: dict[str, str] = {
            spec.env: os.environ[spec.env]
            for spec in SETTING_SPECS
            if spec.env in os.environ
        }

    # ---- 文件读写 ---------------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        path = runtime_settings_path()
        data: dict[str, dict[str, Any]] = {}
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, dict):
                for key, entry in raw.items():
                    if key in SPEC_BY_KEY and isinstance(entry, dict) and "value" in entry:
                        data[key] = {
                            "value": str(entry["value"]),
                            "updated_at": entry.get("updated_at"),
                        }
        self._data = data
        self._loaded = True

    def reload(self) -> None:
        """丢弃缓存重新读盘（主要供测试与多进程场景使用）。"""
        with self._lock:
            self._loaded = False
            self._dirty.clear()
            self._ensure_loaded()

    def _persist_locked(self) -> None:
        path = runtime_settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            key: {"value": entry["value"], "updated_at": entry.get("updated_at")}
            for key, entry in self._data.items()
        }
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def apply_persisted(self) -> int:
        """启动时把网页保存的值以 setdefault 方式注入 os.environ。

        进程启动时已存在的环境变量优先，不会被持久化值覆盖。返回应用条数。
        """
        with self._lock:
            self._ensure_loaded()
            applied = 0
            for key, entry in self._data.items():
                spec = SPEC_BY_KEY.get(key)
                if spec is None:
                    continue
                if spec.env not in os.environ:
                    os.environ[spec.env] = entry["value"]
                    applied += 1
            return applied

    # ---- 类型转换 / 校验 ---------------------------------------------------

    @staticmethod
    def _default_value(spec: SettingSpec) -> Any:
        return spec.default() if callable(spec.default) else spec.default

    def _to_form_value(self, spec: SettingSpec, value: Any) -> Any:
        if spec.type == "path_list":
            if isinstance(value, (list, tuple)):
                return [str(item) for item in value]
            text = str(value or "")
            return [item.strip() for item in text.split(os.pathsep) if item.strip()]
        if isinstance(value, Path):
            return str(value)
        return value

    def _read_effective(self, spec: SettingSpec) -> Any:
        if spec.getter is not None:
            try:
                return self._to_form_value(spec, spec.getter())
            except Exception:  # noqa: BLE001 - getter 异常时回退到环境/默认值
                pass
        env_value = os.environ.get(spec.env)
        if env_value is not None:
            return self._to_form_value(spec, env_value)
        return self._to_form_value(spec, self._default_value(spec))

    def _coerce_and_validate(self, spec: SettingSpec, raw: Any) -> str:
        """把前端提交的表单值转换为写入 os.environ 的字符串，并做校验。"""
        if spec.type == "boolean":
            if not isinstance(raw, bool):
                raise RuntimeSettingError(
                    "invalid_value", f"{spec.label} 必须是布尔值（true/false）"
                )
            return "1" if raw else "0"

        if spec.type == "number":
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                raise RuntimeSettingError("invalid_value", f"{spec.label} 必须是数字")
            value = float(raw)
            if spec.integer:
                if not float(value).is_integer():
                    raise RuntimeSettingError("invalid_value", f"{spec.label} 必须是整数")
                value = int(value)
            if spec.min_value is not None and value < spec.min_value:
                raise RuntimeSettingError(
                    "out_of_range", f"{spec.label} 不能小于 {spec.min_value}"
                )
            if spec.max_value is not None and value > spec.max_value:
                raise RuntimeSettingError(
                    "out_of_range", f"{spec.label} 不能大于 {spec.max_value}"
                )
            return str(value)

        if spec.type == "path_list":
            if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
                raise RuntimeSettingError("invalid_value", f"{spec.label} 必须是字符串数组")
            items = [item.strip() for item in raw if item.strip()]
            return os.pathsep.join(items)

        # text / path
        if not isinstance(raw, str):
            raise RuntimeSettingError("invalid_value", f"{spec.label} 必须是字符串")
        value = raw.strip()
        if spec.required and not value:
            raise RuntimeSettingError("invalid_value", f"{spec.label} 不能为空")
        return value

    # ---- 查询 / 更新 / 重置 ----------------------------------------------

    def describe(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_loaded()
            settings: list[dict[str, Any]] = []
            for spec in SETTING_SPECS:
                value = self._read_effective(spec)
                default_value = self._to_form_value(spec, self._default_value(spec))
                if spec.key in self._dirty:
                    source = "runtime"
                elif spec.env in self._startup_env:
                    source = "env"
                elif spec.key in self._data:
                    source = "saved"
                else:
                    source = "default"
                item: dict[str, Any] = {
                    "key": spec.key,
                    "env": spec.env,
                    "group": spec.group,
                    "label": spec.label,
                    "help": spec.help,
                    "type": spec.type,
                    "value": value,
                    "default": default_value,
                    "required": spec.required,
                    "restart_required": spec.restart_required,
                    "check": spec.check,
                    "source": source,
                    "saved": spec.key in self._data,
                }
                if spec.type == "number":
                    item["min"] = spec.min_value
                    item["max"] = spec.max_value
                    item["step"] = spec.step
                    item["integer"] = spec.integer
                settings.append(item)
            return {
                "platform": self.platform_info(),
                "groups": SETTING_GROUPS,
                "settings": settings,
                # 供设置页把项目根前缀脱敏为「项目目录」令牌，避免在界面裸露本机绝对路径。
                "project_root": str(config.project_root()),
            }

    @staticmethod
    def platform_info() -> dict[str, Any]:
        system = platform_mod.system().lower()
        if system.startswith("win"):
            label = "Windows"
            kind = "windows"
        elif system == "linux":
            label = "Linux"
            kind = "linux"
        elif system == "darwin":
            label = "macOS"
            kind = "darwin"
        else:
            label = platform_mod.system() or "Unknown"
            kind = system or "unknown"
        return {
            "system": kind,
            "label": label,
            "is_windows": config.is_windows(),
            "is_linux": kind == "linux",
            "path_sep": os.pathsep,
            "default_isaac_root": config.DEFAULT_ISAAC_ROOT,
        }

    def update(self, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict) or not values:
            raise RuntimeSettingError("empty_update", "没有需要保存的配置项", 400)
        with self._lock:
            self._ensure_loaded()
            # 先全量校验/转换，避免半成品写入。
            converted: dict[str, str] = {}
            for key, raw in values.items():
                spec = SPEC_BY_KEY.get(key)
                if spec is None:
                    raise RuntimeSettingError("unknown_setting", f"未知配置项：{key}", 400)
                converted[key] = self._coerce_and_validate(spec, raw)

            now = time.time()
            for key, env_value in converted.items():
                spec = SPEC_BY_KEY[key]
                os.environ[spec.env] = env_value
                self._data[key] = {"value": env_value, "updated_at": now}
                self._dirty.add(key)
            self._persist_locked()
            return self.describe()

    def reset(self, keys: list[str] | None = None) -> dict[str, Any]:
        """删除网页覆盖并恢复默认/启动环境；keys 为空表示清空全部网页覆盖。"""
        with self._lock:
            self._ensure_loaded()
            target_keys = list(self._data.keys()) if not keys else []
            if keys:
                for key in keys:
                    if key not in SPEC_BY_KEY:
                        raise RuntimeSettingError("unknown_setting", f"未知配置项：{key}", 400)
                    target_keys.append(key)
            for key in target_keys:
                spec = SPEC_BY_KEY[key]
                self._data.pop(key, None)
                self._dirty.discard(key)
                if spec.env in self._startup_env:
                    # 恢复启动脚本/测试注入值。
                    os.environ[spec.env] = self._startup_env[spec.env]
                else:
                    os.environ.pop(spec.env, None)
            self._persist_locked()
            return self.describe()

    # ---- 路径检查 ---------------------------------------------------------

    @staticmethod
    def check_path(value: str, kind: str = "path") -> dict[str, Any]:
        raw = str(value or "").strip()
        expanded = str(Path(raw).expanduser()) if raw else ""
        result: dict[str, Any] = {
            "value": raw,
            "expanded": expanded,
            "kind": kind,
            "exists": False,
            "is_dir": False,
            "is_file": False,
            "markers": [],
            "message": "",
        }
        if not raw:
            result["message"] = "路径为空"
            return result

        path = Path(expanded)
        result["exists"] = path.exists()
        result["is_dir"] = path.is_dir()
        result["is_file"] = path.is_file()

        if kind == "dir":
            if path.is_dir():
                result["message"] = "目录存在"
            elif path.exists():
                result["message"] = "路径存在但不是目录"
            else:
                result["message"] = "目录不存在"
            return result

        if kind == "file":
            if path.is_file():
                result["message"] = "文件存在"
            elif path.exists():
                result["message"] = "路径存在但不是文件"
            else:
                result["message"] = "文件不存在"
            return result

        if kind == "isaac_root":
            marker_names = (
                ["isaac-sim.bat", "python.bat"]
                if config.is_windows()
                else ["isaac-sim.sh", "python.sh"]
            )
            markers = [
                {"name": name, "exists": (path / name).is_file()} for name in marker_names
            ]
            result["markers"] = markers
            if not path.is_dir():
                result["message"] = "Isaac Sim 根目录不存在"
            elif all(item["exists"] for item in markers):
                result["message"] = "Isaac Sim 根目录有效（启动脚本与 Python 环境齐全）"
            else:
                missing = ", ".join(item["name"] for item in markers if not item["exists"])
                result["message"] = f"目录存在，但缺少标记文件：{missing}"
            return result

        # kind == "path"：通用存在性
        if path.exists():
            result["message"] = "路径存在" + ("（目录）" if path.is_dir() else "（文件）" if path.is_file() else "")
        else:
            result["message"] = "路径不存在"
        return result


#: 进程内单例。
runtime_settings_store = RuntimeSettingsStore()
