"""Isaac Sim 端基本操作原语（原子命令）目录与参数校验。

命令统一归一化为扁平结构（字段 + params），供服务端作业队列与 Kit 处理器使用。

运行时目录的唯一事实源是数据库 ``atomic_commands`` 表与
``integration_settings['command_catalog_meta_v1']``（见
:func:`get_catalog`）；数据库为空/缺表/旧库未迁移时，回退到随包发布的出厂种子
``seeds/commands/atomic-commands.yaml`` 编译的内存目录，保证模块导入期安全。
``configs/commands/atomic-commands.yaml`` 仅是数据库导出的生成物。
本模块只保留无法数据化的参数校验/归一化逻辑（类型、范围、向量长度以及各 kind
的特化分支）。

命名规范：``<域>.<动作>``，机械臂（含夹爪）统一为 ``arm.*``，场景物体为
``object.*``；不提供命令别名，输入 kind 必须与规范名完全一致。

新增原语需要：

1. 在包内种子 ``atomic-commands.yaml`` 增加一条命令元数据（或通过网页集成中心/DB）；
2. 在 Kit 侧 ``kitside/exts/isaacsim.playgroud/isaacsim_playgroud/commands/`` 新包中，
   按 ``<域>/<动作>.py`` 新增一个 Mixin 处理器（方法 ``_cmd_<域>_<动作>``），
   加入对应域 ``__init__.py`` 的聚合 Mixin，并在 ``registry.py`` 的
   ``COMMAND_HANDLERS`` 注册 ``"<域>.<动作>"``；分发器见 ``commands/dispatcher.py``；
3. 如存在无法用字段声明表达的跨字段校验，在本模块补特化分支。
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ...config import configs_dir, package_seeds_dir

#: 目录 YAML 相对种子/configs 根的位置。
CATALOG_RELATIVE_PATH = Path("commands") / "atomic-commands.yaml"

#: 命令目录 meta 在 integration_settings 中的键。
COMMAND_META_SETTING_KEY = "command_catalog_meta_v1"


class CommandValidationError(ValueError):
    """命令参数校验失败；code 会作为 API 错误的稳定标识。"""

    def __init__(self, message: str, code: str = "invalid_command", detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class CommandSpec:
    """一条原子命令的元数据（由 YAML 目录编译而来）。"""

    kind: str
    category: str
    description: str
    #: 中文短名（展示用，权威源为 DB label 列 / 出厂种子 label）。
    label: str = ""
    capabilities: tuple[str, ...] = ()
    read_only: bool = False
    animated: bool = False
    control: bool = False
    interrupt: bool = False
    default_timeout_s: float = 10.0
    #: 运动类超时随 duration 放宽：max(default_timeout_s, duration * factor + 5)。
    timeout_per_duration_s: float = 0.0
    #: 必填字段（顶层统一字段名，如 target / position / value）。
    required: tuple[str, ...] = ()
    #: 允许的参数说明（用于 /commands/catalog 展示与网页表单生成）。
    fields: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: params 下的专用字段（文档/表单用）。
    param_fields: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class CommandCatalog:
    """编译后的完整目录：spec 元组 + 各类派生索引与中文展示元数据。"""

    specs: tuple[CommandSpec, ...]
    by_kind: dict[str, CommandSpec]
    kinds: frozenset[str]
    read_only_kinds: frozenset[str]
    control_kinds: frozenset[str]
    interrupt_kinds: frozenset[str]
    #: 四个调度标志的中文 label/tag 颜色/说明。
    flags_meta: dict[str, dict[str, Any]]
    #: 命令分类的中文 label/说明。
    category_meta: dict[str, dict[str, Any]]
    #: 全量字段词典（label/type/中文说明/单位/范围）。
    field_docs: dict[str, dict[str, Any]]
    source_path: Path
    warning: str | None = None


def _resolve_field_refs(
    names: Any,
    field_docs: dict[str, dict[str, Any]],
    overrides: dict[str, Any] | None,
    *,
    kind: str,
    section: str,
) -> dict[str, dict[str, Any]]:
    """把 YAML 中的字段名列表解析为字段定义 dict，并合并内联覆盖。"""
    if names is None:
        resolved: dict[str, dict[str, Any]] = {}
    elif isinstance(names, list):
        resolved = {}
        for name in names:
            key = str(name)
            doc = field_docs.get(key)
            if doc is None:
                raise ValueError(
                    f"命令 {kind} 的 {section} 引用了未在 field_docs 定义的字段：{key}"
                )
            resolved[key] = dict(doc)
    else:
        raise ValueError(f"命令 {kind} 的 {section} 必须是字段名列表")
    if overrides:
        if not isinstance(overrides, dict):
            raise ValueError(f"命令 {kind} 的 {section}_overrides 必须是对象")
        for key, override in overrides.items():
            if not isinstance(override, dict):
                raise ValueError(f"命令 {kind} 的字段覆盖 {key} 必须是对象")
            merged = dict(resolved.get(str(key), {}))
            merged.update(override)
            resolved[str(key)] = merged
    return resolved


def _compile_catalog(raw: dict[str, Any], source_path: Path) -> CommandCatalog:
    if not isinstance(raw, dict):
        raise ValueError("原子命令目录顶层必须是对象")
    commands_raw = raw.get("commands")
    if not isinstance(commands_raw, list) or not commands_raw:
        raise ValueError("原子命令目录必须包含非空 commands 列表")

    field_docs_raw = raw.get("field_docs") or {}
    if not isinstance(field_docs_raw, dict):
        raise ValueError("field_docs 必须是对象")
    field_docs: dict[str, dict[str, Any]] = {
        str(name): dict(doc) if isinstance(doc, dict) else {"description": str(doc)}
        for name, doc in field_docs_raw.items()
    }
    flags_meta = raw.get("flags_meta") or {}
    category_meta = raw.get("category_meta") or {}

    specs: list[CommandSpec] = []
    seen: set[str] = set()
    for index, item in enumerate(commands_raw):
        if not isinstance(item, dict) or not item.get("kind"):
            raise ValueError(f"commands[{index}] 缺少 kind")
        kind = str(item["kind"]).strip()
        if kind in seen:
            raise ValueError(f"命令 kind 重复：{kind}")
        seen.add(kind)

        flags = item.get("flags") or {}
        if not isinstance(flags, dict):
            raise ValueError(f"命令 {kind} 的 flags 必须是对象")
        timeout = item.get("timeout") or {}
        if not isinstance(timeout, dict):
            raise ValueError(f"命令 {kind} 的 timeout 必须是对象")

        capabilities = tuple(str(c) for c in (item.get("capabilities") or []))
        required = tuple(str(r) for r in (item.get("required") or []))
        fields = _resolve_field_refs(
            item.get("fields"),
            field_docs,
            item.get("field_overrides"),
            kind=kind,
            section="fields",
        )
        param_fields = _resolve_field_refs(
            item.get("params"),
            field_docs,
            item.get("param_overrides"),
            kind=kind,
            section="params",
        )

        specs.append(
            CommandSpec(
                kind=kind,
                category=str(item.get("category") or ""),
                description=str(item.get("description") or ""),
                label=str(item.get("label") or ""),
                capabilities=capabilities,
                read_only=bool(flags.get("read_only", False)),
                animated=bool(flags.get("animated", False)),
                control=bool(flags.get("control", False)),
                interrupt=bool(flags.get("interrupt", False)),
                default_timeout_s=float(timeout.get("default_s", 10.0)),
                timeout_per_duration_s=float(timeout.get("per_duration_s", 0.0)),
                required=required,
                fields=fields,
                param_fields=param_fields,
            )
        )

    by_kind: dict[str, CommandSpec] = {spec.kind: spec for spec in specs}

    return CommandCatalog(
        specs=tuple(specs),
        by_kind=by_kind,
        kinds=frozenset(spec.kind for spec in specs),
        read_only_kinds=frozenset(spec.kind for spec in specs if spec.read_only),
        control_kinds=frozenset(spec.kind for spec in specs if spec.control),
        interrupt_kinds=frozenset(spec.kind for spec in specs if spec.interrupt),
        flags_meta=dict(flags_meta) if isinstance(flags_meta, dict) else {},
        category_meta=dict(category_meta) if isinstance(category_meta, dict) else {},
        field_docs=field_docs,
        source_path=source_path,
    )


# ---------------------------------------------------------------------------
# 出厂种子 YAML（仅用于空库自愈与导入期兜底；运行时权威是数据库）
# ---------------------------------------------------------------------------

SEED_CATALOG_PATH = package_seeds_dir() / CATALOG_RELATIVE_PATH


def load_seed_raw(path: Path | None = None) -> dict[str, Any]:
    """读取并解析包内出厂命令种子（不做字段引用编译）。"""
    target = path or SEED_CATALOG_PATH
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"原子命令种子 YAML 解析失败 {target}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"原子命令种子 YAML 顶层必须是对象：{target}")
    return raw


def compile_seed_catalog(path: Path | None = None) -> CommandCatalog:
    """把出厂种子 YAML 编译为内存目录（DB 不可用时的兜底）。"""
    target = path or SEED_CATALOG_PATH
    return _compile_catalog(load_seed_raw(target), target)


def _catalog_from_db(rows: list[dict[str, Any]], meta: dict[str, Any]) -> CommandCatalog:
    specs: list[CommandSpec] = []
    for row in rows:
        kind = str(row.get("kind") or "").strip()
        if not kind:
            continue
        specs.append(
            CommandSpec(
                kind=kind,
                category=str(row.get("category") or ""),
                description=str(row.get("description") or ""),
                label=str(row.get("label") or row.get("display_name") or kind),
                capabilities=tuple(str(c) for c in (row.get("capabilities") or [])),
                read_only=bool(row.get("read_only")),
                animated=bool(row.get("animated")),
                control=bool(row.get("control")),
                interrupt=bool(row.get("interrupt")),
                default_timeout_s=float(row.get("default_timeout_s", 10.0) or 10.0),
                timeout_per_duration_s=float(row.get("timeout_per_duration_s") or 0.0),
                required=tuple(str(r) for r in (row.get("required") or [])),
                fields=dict(row.get("fields") or {}),
                param_fields=dict(row.get("param_fields") or {}),
            )
        )
    return CommandCatalog(
        specs=tuple(specs),
        by_kind={spec.kind: spec for spec in specs},
        kinds=frozenset(spec.kind for spec in specs),
        read_only_kinds=frozenset(spec.kind for spec in specs if spec.read_only),
        control_kinds=frozenset(spec.kind for spec in specs if spec.control),
        interrupt_kinds=frozenset(spec.kind for spec in specs if spec.interrupt),
        flags_meta=dict((meta or {}).get("flags_meta") or {}),
        category_meta=dict((meta or {}).get("category_meta") or {}),
        field_docs=dict((meta or {}).get("field_docs") or {}),
        source_path=configs_dir() / CATALOG_RELATIVE_PATH,
    )


class _CatalogCache:
    """进程内目录缓存：写操作/种子后由 :func:`reload_catalog` 显式失效。

    读取顺序：数据库 ``atomic_commands``（权威）→ 包内种子 YAML（空库/缺表/旧库
    未迁移时的内存兜底，保证模块导入期与测试安全）。
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.catalog: CommandCatalog | None = None

    def get(self) -> CommandCatalog:
        with self.lock:
            if self.catalog is not None:
                return self.catalog
        catalog = self._load()
        with self.lock:
            self.catalog = catalog
        return catalog

    def _load(self) -> CommandCatalog:
        try:
            # 延迟导入，避免 catalog <-> integrations.db 的包初始化循环。
            from ..integrations.db import integration_db

            rows = integration_db.list_commands()
            if rows:
                meta = integration_db.get_setting(COMMAND_META_SETTING_KEY, {}) or {}
                return _catalog_from_db(rows, meta if isinstance(meta, dict) else {})
        except Exception:
            # 旧库缺列 / 表未建 / 引擎未初始化等：安全回退到出厂种子。
            pass
        return compile_seed_catalog()

    def reload(self) -> CommandCatalog:
        with self.lock:
            self.catalog = None
        return self.get()


_cache = _CatalogCache()


def get_catalog() -> CommandCatalog:
    """获取当前目录（数据库权威；写操作后调 :func:`reload_catalog` 失效缓存）。"""
    return _cache.get()


def reload_catalog() -> CommandCatalog:
    """强制清空缓存并重新从数据库/种子加载（种子、写操作、测试用）。"""
    return _cache.reload()


# ---------------------------------------------------------------------------
# 向后兼容的模块级快照常量。
#
# 新代码请在函数/请求路径中使用 :func:`get_catalog`，以便 YAML 修改后按 mtime
# 自动生效；这些常量仅为兼容 ``from catalog import COMMAND_SPECS`` 形式的旧调用
# 与 ``commands/__init__.py`` 的再导出而保留，值为进程首次导入时的快照。
# ---------------------------------------------------------------------------
_BOOTSTRAP_CATALOG = get_catalog()
COMMAND_SPECS: tuple[CommandSpec, ...] = _BOOTSTRAP_CATALOG.specs
_BY_KIND: dict[str, CommandSpec] = _BOOTSTRAP_CATALOG.by_kind
KINDS: frozenset[str] = _BOOTSTRAP_CATALOG.kinds
READ_ONLY_KINDS: frozenset[str] = _BOOTSTRAP_CATALOG.read_only_kinds
CONTROL_KINDS: frozenset[str] = _BOOTSTRAP_CATALOG.control_kinds
INTERRUPT_KINDS: frozenset[str] = _BOOTSTRAP_CATALOG.interrupt_kinds


def resolve_spec(kind: str) -> CommandSpec:
    catalog = get_catalog()
    spec = catalog.by_kind.get(str(kind or "").strip())
    if spec is None:
        raise CommandValidationError(
            f"未知命令类型: {kind}", code="unknown_command_kind", detail=sorted(catalog.kinds)
        )
    return spec


def default_timeout(spec: CommandSpec, command: dict[str, Any]) -> float:
    if spec.timeout_per_duration_s <= 0:
        return spec.default_timeout_s
    try:
        duration = float(command.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    return max(spec.default_timeout_s, duration * spec.timeout_per_duration_s + 5.0)


def _as_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandValidationError(
            f"{field_name} 必须是数字: {value!r}", code="invalid_parameter", detail=field_name
        )
    number = float(value)
    if not math.isfinite(number):
        raise CommandValidationError(
            f"{field_name} 必须是有限数值: {value!r}", code="invalid_parameter", detail=field_name
        )
    return number


def _as_vector(value: Any, length: int, field_name: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != length:
        raise CommandValidationError(
            f"{field_name} 必须是 {length} 元数组: {value!r}",
            code="invalid_parameter",
            detail=field_name,
        )
    return [_as_number(item, f"{field_name}[{index}]") for index, item in enumerate(value)]


def _check_quaternion(value: Any) -> list[float]:
    quat = _as_vector(value, 4, "orientation")
    norm = math.sqrt(sum(item * item for item in quat))
    if abs(norm - 1.0) > 1e-3:
        raise CommandValidationError(
            "orientation 必须是单位四元数 wxyz", code="invalid_parameter", detail="orientation"
        )
    return quat


def normalize_command(payload: dict[str, Any]) -> dict[str, Any]:
    """校验并归一化一条原子命令；未知 kind / 参数非法抛 CommandValidationError。"""
    if not isinstance(payload, dict):
        raise CommandValidationError("命令必须是对象", code="invalid_command")
    spec = resolve_spec(str(payload.get("kind") or ""))
    params_raw = payload.get("params")
    if params_raw is None:
        params: dict[str, Any] = {}
    elif isinstance(params_raw, dict):
        params = dict(params_raw)
    else:
        raise CommandValidationError("params 必须是对象", code="invalid_parameter", detail="params")

    def pick(name: str, default: Any = None) -> Any:
        if name in payload and payload[name] is not None:
            return payload[name]
        if name in params and params[name] is not None:
            return params[name]
        return default

    target_raw = pick("target", "")
    target = "" if target_raw is None else str(target_raw).strip()
    if "target" in spec.required and not target:
        raise CommandValidationError(
            f"{spec.kind} 缺少 target", code="missing_parameter", detail="target"
        )

    command: dict[str, Any] = {
        "kind": spec.kind,
        "target": target,
        "params": params,
    }
    if payload.get("id"):
        command["id"] = str(payload["id"])
    if payload.get("description"):
        command["description"] = str(payload["description"])

    if pick("position") is not None:
        command["position"] = _as_vector(pick("position"), 3, "position")
    if pick("orientation") is not None:
        command["orientation"] = _check_quaternion(pick("orientation"))
    if pick("duration") is not None:
        duration = _as_number(pick("duration"), "duration")
        if duration < 0:
            raise CommandValidationError(
                "duration 不能为负数", code="invalid_parameter", detail="duration"
            )
        command["duration"] = duration
    if pick("height") is not None:
        height = _as_number(pick("height"), "height")
        if height < 0:
            raise CommandValidationError(
                "height 不能为负数", code="invalid_parameter", detail="height"
            )
        command["height"] = height
    if pick("value") is not None:
        value = _as_number(pick("value"), "value")
        if not 0.0 <= value <= 1.0:
            raise CommandValidationError(
                "value 必须在 0..1 之间", code="invalid_parameter", detail="value"
            )
        command["value"] = value
    if payload.get("timeout_s") is not None:
        timeout_s = _as_number(payload["timeout_s"], "timeout_s")
        if timeout_s <= 0:
            raise CommandValidationError(
                "timeout_s 必须大于 0", code="invalid_parameter", detail="timeout_s"
            )
        command["timeout_s"] = timeout_s

    _validate_kind_fields(spec, command, pick)
    return command


def _validate_kind_fields(spec: CommandSpec, command: dict[str, Any], pick: Any) -> None:
    kind = spec.kind
    if spec.animated and "duration" not in command:
        command["duration"] = 1.0
    if kind == "arm.move_pose" and "position" not in command:
        raise CommandValidationError(
            "arm.move_pose 缺少 position", code="missing_parameter", detail="position"
        )
    if kind == "object.move" and "position" not in command:
        raise CommandValidationError(
            "object.move 缺少 position", code="missing_parameter", detail="position"
        )
    if kind == "arm.set_gripper" and "value" not in command:
        raise CommandValidationError(
            "arm.set_gripper 缺少 value", code="missing_parameter", detail="value"
        )
    if kind in {"arm.move_by", "object.move_by"}:
        delta_raw = pick("delta")
        if delta_raw is None:
            delta_raw = (command.get("params") or {}).get("delta")
        command["params"] = dict(command.get("params") or {})
        if delta_raw is None:
            raise CommandValidationError(
                f"{kind} 缺少 delta", code="missing_parameter", detail="delta"
            )
        delta = _as_vector(delta_raw, 3, "delta")
        command["params"]["delta"] = delta
    if kind == "arm.approach_object":
        if "height" not in command:
            raise CommandValidationError(
                "arm.approach_object 缺少 height",
                code="missing_parameter",
                detail="height",
            )
    if kind == "arm.move_joints":
        joints_raw = pick("joints")
        if not isinstance(joints_raw, (list, tuple)) or not joints_raw:
            raise CommandValidationError(
                "arm.move_joints 缺少 joints（非空数字数组）",
                code="missing_parameter",
                detail="joints",
            )
        command["joints"] = [
            _as_number(item, f"joints[{index}]") for index, item in enumerate(joints_raw)
        ]
        if pick("max_speed_rad_s") is not None:
            speed = _as_number(pick("max_speed_rad_s"), "max_speed_rad_s")
            if speed <= 0:
                raise CommandValidationError(
                    "max_speed_rad_s 必须大于 0",
                    code="invalid_parameter",
                    detail="max_speed_rad_s",
                )
            command["max_speed_rad_s"] = speed
        if pick("duration") is None:
            command["duration"] = 0.0
    if kind == "arm.home":
        pose = pick("pose", "home")
        if not isinstance(pose, str) or not pose.strip():
            raise CommandValidationError(
                "arm.home 的 pose 必须是非空字符串",
                code="invalid_parameter",
                detail="pose",
            )
        command["pose"] = pose.strip()
        if pick("position") is not None:
            command["position"] = _as_vector(pick("position"), 3, "position")
        if pick("orientation") is not None:
            command["orientation"] = _check_quaternion(pick("orientation"))
        if pick("duration") is None:
            command["duration"] = 1.0
    if kind == "world.step":
        frames_raw = pick("frames", 1)
        if isinstance(frames_raw, bool) or not isinstance(frames_raw, (int, float)):
            raise CommandValidationError(
                "frames 必须是正整数", code="invalid_parameter", detail="frames"
            )
        frames = int(frames_raw)
        if frames < 1 or frames != frames_raw:
            raise CommandValidationError(
                "frames 必须是正整数", code="invalid_parameter", detail="frames"
            )
        command["frames"] = frames
    if kind == "scene.get_state" and pick("ids") is not None:
        ids_raw = pick("ids")
        if not isinstance(ids_raw, (list, tuple)) or not all(
            isinstance(item, str) for item in ids_raw
        ):
            raise CommandValidationError(
                "ids 必须是字符串数组", code="invalid_parameter", detail="ids"
            )
        command["ids"] = list(ids_raw)
    if kind == "world.load_scene" and pick("scene_usd") is not None:
        scene_usd = str(pick("scene_usd") or "").strip()
        if scene_usd:
            command["scene_usd"] = scene_usd
    if kind == "world.reset" and pick("scene") is not None:
        command["scene"] = str(pick("scene") or "")
    if kind == "camera.capture":
        target = command.get("target") or "viewport"
        command["target"] = str(target)
        params = dict(command.get("params") or {})
        fmt = str(params.get("format") or "jpg").strip().lower()
        if fmt not in {"jpg", "png"}:
            raise CommandValidationError(
                "camera.capture 的 format 只支持 jpg/png",
                code="invalid_parameter",
                detail="format",
            )
        params["format"] = fmt
        raw_name = str(params.get("name") or "").strip()
        if raw_name:
            cleaned = re.sub(r"[\\/]+", "_", raw_name).replace("..", "_")
            cleaned = re.sub(r"_+", "_", cleaned).strip("._")
            if cleaned:
                params["name"] = cleaned
            else:
                params.pop("name", None)
        command["params"] = params
    if kind == "camera.configure":
        params = dict(command.get("params") or {})
        if "resolution" in params and params["resolution"] is not None:
            res = _as_vector(params["resolution"], 2, "resolution")
            if any(item <= 0 or item != int(item) for item in res):
                raise CommandValidationError(
                    "resolution 必须是正整数二元组 [width, height]",
                    code="invalid_parameter",
                    detail="resolution",
                )
            params["resolution"] = [int(res[0]), int(res[1])]
        if "position" in params and params["position"] is not None:
            params["position"] = _as_vector(params["position"], 3, "position")
        if "look_at" in params and params["look_at"] is not None:
            params["look_at"] = _as_vector(params["look_at"], 3, "look_at")
        if "enabled" in params and params["enabled"] is not None:
            if not isinstance(params["enabled"], bool):
                raise CommandValidationError(
                    "enabled 必须是布尔值", code="invalid_parameter", detail="enabled"
                )
        if "fps" in params and params["fps"] is not None:
            fps = _as_number(params["fps"], "fps")
            if not 1 <= fps <= 120:
                raise CommandValidationError(
                    "fps 必须在 1..120 之间", code="invalid_parameter", detail="fps"
                )
            params["fps"] = int(round(fps))
        command["params"] = params
    if kind == "sensor.read":
        params = dict(command.get("params") or {})
        if params.get("metric") is not None:
            params["metric"] = str(params.get("metric") or "")
        command["params"] = params


def catalog_payload(catalog: CommandCatalog | None = None) -> dict[str, Any]:
    """供 /commands/catalog 与编排系统导入的命令目录（含中文展示元数据）。"""
    catalog = catalog or get_catalog()
    items: list[dict[str, Any]] = []
    for index, spec in enumerate(catalog.specs):
        items.append(
            {
                "kind": spec.kind,
                "label": spec.label,
                "category": spec.category,
                "description": spec.description,
                "capabilities": list(spec.capabilities),
                "read_only": spec.read_only,
                "animated": spec.animated,
                "control": spec.control,
                "interrupt": spec.interrupt,
                "default_timeout_s": spec.default_timeout_s,
                "timeout_per_duration_s": spec.timeout_per_duration_s,
                "required": list(spec.required),
                "fields": spec.fields,
                "params": spec.param_fields,
                "sort_order": index,
            }
        )
    return {
        "schema": "isaacsim-command-catalog/v1",
        "authority": "database",
        "source": str(catalog.source_path),
        "flags_meta": catalog.flags_meta,
        "category_meta": catalog.category_meta,
        "field_docs": catalog.field_docs,
        "kinds": [spec.kind for spec in catalog.specs],
        "commands": items,
    }


def catalog_export_document() -> dict[str, Any]:
    """构造写入 ``configs/commands/atomic-commands.yaml`` 的导出文档。

    与出厂种子同构（含 field_docs/meta 与每条命令的完整字段/参数文档），
    但事实来源是数据库当前内容。
    """
    payload = catalog_payload()
    return {
        "schema": payload["schema"],
        "version": 1,
        "generated_from": "database",
        "category_meta": payload["category_meta"],
        "flags_meta": payload["flags_meta"],
        "field_docs": payload["field_docs"],
        "commands": [
            {
                "kind": item["kind"],
                "label": item["label"],
                "category": item["category"],
                "description": item["description"],
                "capabilities": item["capabilities"],
                "flags": {
                    name: True
                    for name in ("read_only", "animated", "control", "interrupt")
                    if item[name]
                },
                "timeout": {
                    "default_s": item["default_timeout_s"],
                    **(
                        {"per_duration_s": item["timeout_per_duration_s"]}
                        if item.get("timeout_per_duration_s")
                        else {}
                    ),
                },
                "required": item["required"],
                "fields": item["fields"],
                "params": item["params"],
            }
            for item in payload["commands"]
        ],
    }


def session_command_library(commands: list[Any]) -> list[dict[str, Any]]:
    """校验会话命令库，返回逐条校验状态（供 /sessions/{id}/commands/library）。"""
    library: list[dict[str, Any]] = []
    for item in commands:
        raw = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        command_id = str(raw.get("id") or "")
        try:
            normalized = normalize_command(raw)
        except CommandValidationError as exc:
            library.append(
                {
                    "id": command_id,
                    "valid": False,
                    "errors": [{"code": exc.code, "message": exc.message}],
                }
            )
            continue
        library.append(
            {
                "id": command_id,
                "valid": True,
                "errors": [],
                "kind": normalized["kind"],
                "command": normalized,
            }
        )
    return library
