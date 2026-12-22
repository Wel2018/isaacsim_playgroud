"""Isaac Sim 端基本操作原语（原子命令）目录与参数校验。

命令统一归一化为扁平结构（字段 + params），供服务端作业队列与 Kit 处理器使用。

目录事实源是 YAML 文件 ``configs/commands/atomic-commands.yaml``（见
:func:`catalog_file_candidates` 的查找顺序），加载器带 mtime 热缓存；
本模块只保留无法数据化的参数校验/归一化逻辑（类型、范围、向量长度以及各 kind
的特化分支）。集成中心数据库 ``atomic_commands`` 表仅是网页可编辑的展示覆盖层，
不参与 :func:`normalize_command` 的身份与契约判定。

新增原语需要：

1. 在 ``atomic-commands.yaml`` 增加一条命令元数据；
2. 在 Kit 侧 ``session_stage.py`` 的处理器注册表中实现同名 handler；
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

from ...config import configs_dir, project_root

#: 目录 YAML 相对 configs 根的位置。
CATALOG_RELATIVE_PATH = Path("commands") / "atomic-commands.yaml"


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
    #: 中文短名（展示用，权威源为 YAML label）。
    label: str = ""
    aliases: tuple[str, ...] = ()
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


def catalog_file_candidates() -> list[Path]:
    """YAML 目录候选路径（按优先级，去重）。

    1. ``$ISAACSIM_SERVICE_CONFIG_DIR/commands/atomic-commands.yaml``（测试/部署覆盖）；
    2. 随仓库发布的 ``<project_root>/configs/commands/atomic-commands.yaml``。

    即使环境变量把 config 目录指向空的临时目录，也能回退到仓库内的权威文件。
    """
    candidates = [
        configs_dir() / CATALOG_RELATIVE_PATH,
        project_root() / "configs" / CATALOG_RELATIVE_PATH,
    ]
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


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

        aliases = tuple(str(a) for a in (item.get("aliases") or []))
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
                aliases=aliases,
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

    by_kind: dict[str, CommandSpec] = {}
    for spec in specs:
        by_kind[spec.kind] = spec
        for alias in spec.aliases:
            if alias in by_kind:
                raise ValueError(f"命令别名冲突：{alias}")
            by_kind[alias] = spec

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


class _CatalogCache:
    """按 (路径, mtime_ns, size) 热缓存编译结果，对齐 resource_types 的做法。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.key: tuple[str, int, int] | None = None
        self.catalog: CommandCatalog | None = None

    def _resolve_path(self) -> Path:
        for path in catalog_file_candidates():
            if path.is_file():
                return path
        searched = "\n  - ".join(str(p) for p in catalog_file_candidates())
        raise FileNotFoundError(f"未找到原子命令目录文件，已查找：\n  - {searched}")

    def get(self) -> CommandCatalog:
        path = self._resolve_path()
        try:
            stat = path.stat()
            key = (str(path), stat.st_mtime_ns, stat.st_size)
        except OSError as exc:
            raise FileNotFoundError(f"无法读取原子命令目录：{path}: {exc}") from exc
        with self.lock:
            if self.key == key and self.catalog is not None:
                return self.catalog
        catalog = self._load(path)
        with self.lock:
            self.key = key
            self.catalog = catalog
        return catalog

    @staticmethod
    def _load(path: Path) -> CommandCatalog:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ValueError(f"原子命令目录 YAML 解析失败 {path}: {exc}") from exc
        return _compile_catalog(raw or {}, path)

    def reload(self) -> CommandCatalog:
        with self.lock:
            self.key = None
            self.catalog = None
        return self.get()


_cache = _CatalogCache()


def get_catalog() -> CommandCatalog:
    """获取当前目录（按 YAML mtime 自动热重载）。"""
    return _cache.get()


def reload_catalog() -> CommandCatalog:
    """强制清空缓存并重新加载（测试/手工刷新用）。"""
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
    if kind == "plan_arm" and "position" not in command:
        raise CommandValidationError(
            "plan_arm 缺少 position", code="missing_parameter", detail="position"
        )
    if kind == "move_object" and "position" not in command:
        raise CommandValidationError(
            "move_object 缺少 position", code="missing_parameter", detail="position"
        )
    if kind == "set_gripper" and "value" not in command:
        raise CommandValidationError(
            "set_gripper 缺少 value", code="missing_parameter", detail="value"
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


def catalog_payload() -> dict[str, Any]:
    """供 /commands/catalog 与编排系统导入的命令目录（含中文展示元数据）。"""
    catalog = get_catalog()
    items: list[dict[str, Any]] = []
    for spec in catalog.specs:
        items.append(
            {
                "kind": spec.kind,
                "label": spec.label,
                "aliases": list(spec.aliases),
                "category": spec.category,
                "description": spec.description,
                "capabilities": list(spec.capabilities),
                "read_only": spec.read_only,
                "animated": spec.animated,
                "control": spec.control,
                "interrupt": spec.interrupt,
                "default_timeout_s": spec.default_timeout_s,
                "required": list(spec.required),
                "fields": spec.fields,
                "params": spec.param_fields,
            }
        )
    return {
        "schema": "isaacsim-command-catalog/v1",
        "source": str(catalog.source_path),
        "flags_meta": catalog.flags_meta,
        "category_meta": catalog.category_meta,
        "field_docs": catalog.field_docs,
        "kinds": [spec.kind for spec in catalog.specs],
        "aliases": {
            alias: spec.kind for spec in catalog.specs for alias in spec.aliases
        },
        "commands": items,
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
