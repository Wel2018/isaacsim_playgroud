# -*- coding: utf-8 -*-
"""命令 Mixin 依赖的宿主表面契约：``SessionStageController`` 向命令层提供什么。

为什么需要这个文件（Mixin 的静态类型难题）
----------------------------------------

每个命令处理器都写在独立的 Mixin 类里，方法中的 ``self`` 静态类型默认只是该 Mixin
自身，因此 Pylance / BasedPyright / mypy 看不到最终由
``SessionStageController(StageRuntimeMixin, AllCommandsMixin)`` 提供的状态字段与
helper，像 ``self._gripper_value``、``self._arm_q``、``self._prim_position(...)``
都会报“无法访问的属性 / 未知类型”，也没有补全。

让命令 Mixin 继承本 :class:`StageHost`（一个 :class:`typing.Protocol`）后：

- 类型检查器把 ``self`` 视为拥有完整宿主表面的对象，补全、跳转、签名校验全部恢复；
- 契约是**纯类型层**：Protocol 只含注解、文档字符串与 ``...`` 方法体，运行时不增加
  任何行为，也不改变 MRO（所有 Mixin 共享同一个 Protocol 根，属于安全的菱形继承）；
- ``SessionStageController`` 结构性满足该契约；命令层新用到宿主成员时，把声明补到
  这里即可，相当于命令包对宿主的“最小依赖清单”。

如果不希望命令类在运行时继承 Protocol，也可以改为在每个处理器方法上标注
``def _cmd_x(self: "StageHost", ctx: CommandContext) -> ...``，效果相同但每个方法
都要写一次；本项目统一采用类继承方式。

注释/文档约定（重要）
--------------------

- **字段文档一律使用“注解 + 紧随其后的三引号字符串”**（PEP 258 attribute
  docstring），例如::

      _gripper_value: float
      \"\"\"夹爪当前开合度，[0, 1]；1 为全开、0 为全合。\"\"\"

  这种写法会被 VS Code 的 Pylance / BasedPyright 识别，鼠标悬浮与自动补全列表中都能
  看到说明；不要改回 ``#:`` 井号尾注——井号注释不会作为字段文档进入语言服务器的
  补全/悬浮提示。
- 方法文档使用函数体首条三引号 docstring，参数/返回/异常用 reST 字段标签
  （``:param:`` / ``:returns:`` / ``:raises:``）书写，VS Code 悬浮时会排版展示。
- 分节横幅同样是缩进在类体中的三引号字符串表达式（纯说明、无运行时效果），
  全文件除第 1 行的 ``# -*- coding: utf-8 -*-`` 编码声明外不使用井号文档注释。

维护约定
--------

- 这里只声明**命令层实际用到**的字段/方法，签名与
  ``isaacsim_playgroud/session_stage.py`` 及 ``isaacsim_playgroud/runtime/`` 中的
  真实定义保持一致；不要把控制器的全部实现细节搬进来（runtime 内部表面见
  :class:`isaacsim_playgroud.runtime.host.RuntimeHost`）。
- ``pxr`` / ``numpy`` / ``omni`` 等 Isaac 内置依赖只在 ``TYPE_CHECKING`` 下导入或
  直接用 ``Any``，保证普通 Python 环境导入 ``commands`` 包做隔离测试时不缺依赖。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import numpy as np

    from .context import CommandContext


class StageHost(Protocol):
    """命令处理器所依赖的舞台控制器表面（运行态字段 + 公共 helper + 分发入口）。

    本类是命令子系统（``commands/`` 下 22 个命令 Mixin 与
    :class:`~isaacsim_playgroud.commands.dispatcher.CommandDispatcherMixin`）对最终
    宿主 :class:`~isaacsim_playgroud.session_stage.SessionStageController` 的全部类型
    依赖的唯一声明处。所有成员均为“声明”，没有可执行实现；真实实现在 runtime 包或
    组合根中。

    字段按用途分为五组：会话与舞台基础状态、运动与夹持运行态、Prim/数值通用访问、
    机械臂与运动规划、场景/相机/传感器与分发入口。
    """

    """════════════════════ 一、会话与舞台基础状态 ════════════"""

    _session_id: str
    """当前会话 id。

    来自环境变量 ``ISAACSIM_SESSION_ID``（由服务 ``/runtime/start`` 注入），用于 WS
    频道订阅、HTTP 路径（``/api/v1/sessions/{id}``）、作业与日志关联。为空字符串时
    会话舞台整体禁用（``SessionStageController.enabled == False``）。
    """

    _config: dict[str, Any] | None
    """归一化后的会话配置字典（``isaacsim-session/v1``）。

    典型键：``scene``（地面/灯光）、``robots[]``、``objects[]``、``cameras[]``。
    由 ``_fetch_config()`` 按“服务 HTTP → 共享会话目录 JSON → 生成目录 manifest”顺序
    懒加载；尚未取到时为 ``None``，装配成功后保持为实际使用的配置对象。
    """

    _stage: Any
    """当前 ``pxr.Usd.Stage`` 舞台对象；舞台未创建时为 ``None``。

    静态类型故意写成 ``Any``：``pxr`` 仅存在于 Isaac Sim 的 Kit Python 中，普通分析/
    测试环境没有该包，写成 ``Any`` 可避免硬依赖与导入错误。运行时由
    ``isaacsim.core.experimental.utils.stage.get_current_stage()`` 或
    ``create_new_stage()`` 产生。
    """

    _prim_paths: dict[str, str]
    """配置资产 id → USD prim 路径的映射表。

    装配机器人/物体/相机时写入，例如 ``{"robot": "/World/robot",
    "robot:gripper": "/World/robot/panda_hand", "cube_a": "/World/cube_a"}``。
    命令的 ``target`` 经 :meth:`_resolve_command_prim` 优先查本表，因此新增可被命令
    引用的资产时必须在此登记。
    """

    _initial_poses: dict[str, dict[str, Any]]
    """物体/机器人 id → 初始位姿快照，用于复位（reset）。

    值结构为 ``{"position": [x, y, z], "orientation": [w, x, y, z]}``（四元数标量在前
    即 ``w`` 分量在前）。装配物体时按 ``objects[].initial_pose`` 写入并补默认值，
    ``world.reset`` / ``_reset_scene_state()`` 据此把物体写回初始位姿。
    """

    _sim_time: float
    """脚本侧仿真时钟，单位秒（单调累加的虚拟时间，非墙钟）。

    由 :meth:`~isaacsim_playgroud.runtime.host.RuntimeHost.advance` 在未暂停时按帧
    ``dt`` 累加；所有补间/夹爪闭合调度（``_start_arm_motion(..., now)``、
    ``_pending_gripper_close_at`` 等）都使用该时钟，暂停期间冻结。与
    ``omni.timeline`` 的播放/暂停相互独立但在命令层保持语义同步。
    """

    _paused: bool
    """脚本侧暂停标志；``True`` 时 ``advance()`` 不推进 ``_sim_time`` 与补间。

    由 ``world.pause`` / ``world.resume`` 命令切换。注意暂停只冻结脚本运动推进，USD
    物理/时间线状态由对应命令另行操作。
    """

    """════════════════════ 二、运动、补间与夹持运行态 ════════════"""

    _motions: list[dict[str, Any]]
    """进行中的物体/通用位姿补间状态列表，由 ``MotionMixin._advance_motions`` 逐帧推进。

    每个元素是一个可变状态字典（至少含 prim 标识、起止位姿、时长、起始 ``now`` 与
    完成回调所需上下文）；补间结束后从列表移除。命令处理器通常只通过
    ``_start_arm_motion`` / ``_start_arm_follow`` 等启动，不直接读写本列表。
    """

    _falls: list[dict[str, Any]]
    """进行中的脚本自由落体/滑动状态列表（``object.drop`` 的简化落体模型）。

    元素记录 prim、当前速度、支撑面高度（:meth:`_support_floor` 估算）等；由
    ``_advance_motions`` 积分推进，落地后清除。无物理步进（或物理不可用）时用它模拟
    掉落，避免依赖 PhysX 场景。
    """

    _arm_motion: dict[str, Any] | None
    """当前机械臂关节空间补间状态；无机械臂运动时为 ``None``。

    由 ``_start_arm_motion`` / ``_execute_arm_plan`` 写入，由
    ``MotionMixin._advance_arm_motion`` 插值 ``_arm_q`` 并刷新连杆 USD 位姿；结束后置空。
    """

    _arm_q: "np.ndarray | None"
    """机械臂当前关节角向量（7 轴 ``numpy.ndarray``，弧度）；运动学未绑定时为 ``None``。

    ``_bind_arm_rig`` 成功后从机器人 USD/驱动读取初始角；IK 解与关节补间都原地更新它，
    ``robot.get_state`` 直接 ``self._arm_q.tolist()`` 回报。``numpy`` 仅在
    ``TYPE_CHECKING`` 下导入，故注解以字符串形式前向引用。
    """

    _arm_rig: dict[str, Any] | None
    """机械臂运动学/装配描述（rig）；未绑定机器人时为 ``None``。

    由 ``ArmKinematicsMixin._bind_arm_rig`` 解析 USD PhysicsJoint 树后生成，通常包含
    关节 prim 路径/名称顺序、关节限位、末端（TCP/夹爪）关节名与相对位姿、连杆索引等，
    供 FK（``_arm_fk_poses``）/IK（``_solve_arm_ik``）使用。
    """

    _gripper_value: float
    """夹爪当前开合度，归一化到 ``[0.0, 1.0]``：``1.0`` 全开、``0.0`` 全合。

    ``robot.get_state`` 原样回报；``_set_gripper_motion`` 启动的指关节补间会逐帧更新
    本值；夹持规划 ``_plan_gripper_close`` 以它作为闭合扫掠起点。
    """

    _pending_gripper_close_at: "float | None"
    """“快速松开再闭合”恶作剧动作的二段闭合时刻（``_sim_time`` 秒）；无待执行关键帧时为 ``None``。

    夹爪先快速张开，再由 ``_advance_motions`` 在到达该仿真时间后规划并执行真正的
    闭合/抓取；触发后置回 ``None``。
    """

    _grasped_object: dict[str, Any] | None
    """当前夹持状态字典；未夹持任何物体时为 ``None``。

    典型内容：被夹物体的 ``prim_path``/配置 ``id``、抓取瞬间 TCP 与物体的相对偏移
    （``offset``）、支撑/跟随所需参数。由 ``_plan_gripper_close`` 在闭合检测命中时
    创建，由 ``_release_grasped_object`` 或 ``world.reset`` 清除；``robot.get_state``
    的 ``grasped`` 字段来自 :meth:`_grasped_id`。
    """

    """════════════════════ 三、通用解析、数值与 Prim 位姿访问 ════════════"""

    @staticmethod
    def _number(value: Any, default: float, *, minimum: "float | None" = ...) -> float:
        """把命令入参安全转换为 ``float``，非法/缺失时回退默认值，并可强制下限。

        :param value: 原始参数，允许 ``int``/``float``/数字字符串/``None``；
            无法转换（非数字字符串、NaN 语义等）时不抛异常，改用 ``default``。
        :param default: 转换失败或为 ``None`` 时返回的兜底数值。
        :param minimum: 可选下限；给出时结果满足 ``result >= minimum``
            （常用于时长、高度等不允许为负的参数）。
        :returns: 归一化后的有限浮点值。
        """
        ...

    def _resolve_command_prim(self, command: dict[str, Any]) -> str:
        """按命令中的 ``target`` / ``id`` / ``prim_path`` 解析目标 USD prim 路径。

        解析顺序通常为：显式 ``prim_path`` → :attr:`_prim_paths` 别名映射（含
        ``"<robot>:gripper"`` 这类复合键）→ 按 id 拼默认路径 ``/World/<id>``。

        :param command: 完整命令字典（读取 ``target``、``params.target``、
            ``prim_path`` 等候选字段）。
        :returns: 解析出的 prim 路径字符串；无法确定目标时返回空字符串 ``""``
            （调用方随后可用 :meth:`_require_prim` 抛 ``target_required`` 类错误）。
        """
        ...

    def _require_prim(self, prim_path: str, target: str = ...) -> Any:
        """校验 prim 路径非空且在当前舞台中真实存在、有效，否则抛出命令错误。

        :param prim_path: 待校验的 USD prim 路径。
        :param target: 面向用户的目标标识（配置 id 或原始 target），仅用于拼接可读的
            错误消息；缺省时由实现自行回退到 ``prim_path``。
        :returns: 有效的 ``pxr.Usd.Prim`` 对象（静态类型为 ``Any``），方便调用方继续
            读取属性。
        :raises CommandError: 路径为空或 prim 不存在/已失效时抛
            ``CommandError("prim_not_found", ...)``，由作业框架捕获并回传
            ``command.failed``，不会拖垮扩展。
        """
        ...

    def _prim_position(self, prim_path: str) -> "list[float] | None":
        """读取 prim 的世界平移坐标。

        :param prim_path: 目标 prim 路径。
        :returns: ``[x, y, z]`` 世界坐标（米）；prim 不存在或矩阵不可读时返回
            ``None``，调用方需自行决定报错还是跳过。
        """
        ...

    def _prim_orientation(self, prim_path: str) -> list[float]:
        """读取 prim 的世界旋转四元数。

        :param prim_path: 目标 prim 路径。
        :returns: ``[w, x, y, z]`` 四元数（**实部 w 在前**，与 USD/Gf 口径一致）；
            读取失败时回退单位四元数 ``[1.0, 0.0, 0.0, 0.0]``，保证运动命令可继续。
        """
        ...

    def _set_prim_pose(
        self,
        prim_path: str,
        position: list[float],
        orientation: "list[float] | None",
    ) -> bool:
        """立即写入 prim 的世界位姿（硬设置，不做补间动画）。

        内部处理父级 Xform 变换反算与可编辑属性创建，适合复位/逐帧跟随等需要瞬时生效
        的场景；平滑移动应使用 :meth:`_start_arm_motion` 等补间接入。

        :param prim_path: 目标 prim 路径。
        :param position: 世界平移 ``[x, y, z]``。
        :param orientation: 世界旋转 ``[w, x, y, z]``；为 ``None`` 时保持原朝向。
        :returns: 写入成功返回 ``True``；prim 无效或写入异常返回 ``False``。
        """
        ...

    """════════════════════ 四、机械臂 / 夹爪 / 运动规划 ════════════"""

    def _arm_tool_pose(self, q: "np.ndarray | None" = ...) -> "np.ndarray | None":
        """正运动学计算工具中心点（TCP）的 4×4 世界位姿矩阵。

        :param q: 可选的指定关节角向量；为 ``None`` 时使用当前 :attr:`_arm_q`。
        :returns: 工具坐标系相对机器人根部/世界的 4×4 ``numpy.ndarray``；rig 未绑定或
            关节角缺失时返回 ``None``。
        """
        ...

    def _tool_world_pose_dict(self) -> "dict[str, Any] | None":
        """返回 TCP 的可 JSON 序列化位姿字典。

        :returns: ``{"position": [x, y, z], "orientation": [w, x, y, z]}``；
            运动学未绑定时返回 ``None``。``robot.get_state`` 的 ``tool_pose`` 字段直接
            使用本方法结果。
        """
        ...

    def _grasped_id(self) -> "str | None":
        """获取当前夹持物体的配置 id。

        :returns: :attr:`_grasped_object` 中记录的物体 ``id``；未夹持返回 ``None``
            （对应 ``robot.get_state`` 的 ``grasped: null``）。
        """
        ...

    def _support_floor(self, prim_path: str, center: Any, half: float) -> float:
        """估算物体自由落体的支撑面高度（地面或下方物体的顶面）。

        :param prim_path: 下落物体自身的 prim 路径（检测时排除自身）。
        :param center: 物体当前包围盒中心（世界坐标，数组/向量）。
        :param half: 物体包围盒竖直半高（米），用于把“中心落点”换算成“底面落点”。
        :returns: 支撑面的世界 ``z`` 高度；无下方物体时返回地面高度（通常为 0）。
        """
        ...

    def _start_arm_motion(
        self,
        target_position: Any,
        duration: float,
        now: float,
    ) -> bool:
        """启动末端工具中心到目标点的 IK 关节空间补间。

        :param target_position: 目标世界位置（任意可转为三维向量的序列）。
        :param duration: 期望运动时长（秒）；实现会按关节速度/峰值因子做最小时长夹取。
        :param now: 起始仿真时间（:attr:`_sim_time` 秒），用于逐帧插值。
        :returns: 成功生成 IK 解并接管运动返回 ``True``；未绑定运动学、IK 无解或已有
            冲突运动时返回 ``False``，调用方可回退到 Prim 位姿动画。
        """
        ...

    def _start_arm_follow(
        self,
        object_from: Any,
        object_to: Any,
        duration: float,
        now: float,
    ) -> bool:
        """物体做位姿补间移动时，让机械臂 TCP 按夹持偏移同步跟随。

        用于“夹着物体一起移动”的复合命令：物体从 ``object_from`` 插值到
        ``object_to`` 的同一时间段内，TCP 依据抓取时记录的相对偏移生成跟随关节运动。

        :param object_from: 物体起始位姿/位置。
        :param object_to: 物体目标位姿/位置。
        :param duration: 同步运动时长（秒）。
        :param now: 起始仿真时间。
        :returns: 成功启动跟随返回 ``True``；当前未夹持该物体或无法求解时返回 ``False``。
        """
        ...

    def _set_gripper_motion(self, value: float, duration: float, now: float) -> None:
        """启动夹爪开合补间（写内部 ``_gripper_motion`` 状态，由主循环推进）。

        :param value: 目标开合度 ``[0, 1]``（1=全开，0=全合）。
        :param duration: 补间时长（秒），过小会被实现夹到下限。
        :param now: 起始仿真时间（:attr:`_sim_time`）。
        """
        ...

    def _plan_gripper_close(
        self,
        requested_value: float,
    ) -> "tuple[float, dict[str, Any] | None, str | None]":
        """夹爪闭合前的统一安全规划：扫掠检测 + 抓取候选匹配。

        :param requested_value: 命令请求的目标开合度（可能为夹取力度/归一化值）。
        :returns: 三元组 ``(target_value, grasped_state, abort_reason)``：

            - ``target_value``：经过安全夹取/阻挡修正后实际执行的开合度；
            - ``grasped_state``：检测到可抓物体时生成的新 :attr:`_grasped_object`
              字典，未命中为 ``None``；
            - ``abort_reason``：检测到硬性阻挡需中止闭合时的稳定原因码/说明，
              正常时为 ``None``。
        """
        ...

    def _release_grasped_object(self) -> None:
        """解除当前夹持登记并恢复夹爪相关状态。

        清空 :attr:`_grasped_object`；若被持物体处于悬空状态，按简化自由落体
        （:attr:`_falls` + :meth:`_support_floor`）下落至支撑面，而不是悬浮在空中。
        已在地面/支撑面上的物体仅解除跟随约束。
        """
        ...

    def _clear_motions(self) -> None:
        """立即清空机械臂/夹爪/物体/落体等全部进行中的脚本运动状态。

        保留各 prim 当前已应用的位姿与夹持关系（“停在当前帧”），不做回零。
        用于 ``arm.stop``、作业取消（``_cancel_active_job``）与场景复位前的运动清理。
        """
        ...

    def _execute_arm_plan(
        self,
        target: str,
        prim_path: str,
        position: Any,
        orientation: Any,
        duration: float,
        now: float,
        job: "dict[str, Any] | None",
    ) -> "dict[str, Any] | None":
        """``arm.move_pose`` / 规划类命令的统一执行通道。

        优先走 IK + 关节动画（:meth:`_solve_arm_ik` 与机械臂补间）；当运动学未绑定或
        IK 失败时，回退为两段 Prim 动画（先抬升到安全高度、再直线移动到目标），保证
        无 rig 的简易机器人/物体也能完成位姿移动。

        :param target: 目标资产 id（用于配置查询、错误消息与抓取位姿表查找）。
        :param prim_path: 末端/被驱动 prim 的路径。
        :param position: 目标世界位置。
        :param orientation: 目标世界朝向（四元数或欧拉，按命令上下文口径）。
        :param duration: 期望运动时长（秒）。
        :param now: 起始仿真时间。
        :param job: 关联的活动作业字典（用于进度/结果回填）；非作业上下文可为 ``None``。
        :returns: 命令结果字典（实际使用的路径、IK/回退模式等）；纯异步启动、由作业
            框架稍后汇总时可返回 ``None``。
        """
        ...

    def _find_robot_grasp_pose(
        self,
        target: str,
        pose_name: str,
    ) -> "dict[str, Any] | None":
        """在机器人配置的命名位姿/抓取位姿表中查找指定条目。

        :param target: 机器人资产 id（对应 ``robots[].id``）。
        :param pose_name: 位姿名称，例如 ``"home"``、``"approach"``、配置中定义的
            抓取预备位姿名。
        :returns: 位姿字典（通常含 ``position``/``orientation``/``joints`` 等）；
            机器人或位姿不存在时返回 ``None``。
        """
        ...

    def _advance_motions(self, now: float, dt: float) -> None:
        """逐帧推进全部脚本运动。

        由 ``SessionStageController.advance`` 在未暂停时每帧调用，依次推进机械臂关节
        补间（``_advance_arm_motion``）、夹爪开合、物体位姿补间/夹持跟随
        （``_carry_grasped_object`` / ``_pin_grasped_object``）与自由落体积分。

        :param now: 当前仿真时间（:attr:`_sim_time` 秒）。
        :param dt: 距上一帧的仿真时间增量（秒），调用方已做上限夹取（如 ≤0.1s）以防
            断点/卡帧后大步长穿透。
        """
        ...

    """════════════════════ 五、场景复位、相机、传感器 ════════════"""

    def _reset_scene_state(self) -> None:
        """复位会话场景（不重启 Isaac Sim 进程）。

        清空全部脚本运动与夹持登记（:meth:`_clear_motions`、
        :meth:`_release_grasped_object`），机械臂关节回到初始/零位，所有物体按
        :attr:`_initial_poses` 写回初始位姿，仿真时钟与相关调度时间归零。
        对应 ``world.reset`` 命令。
        """
        ...

    def _capture_camera(self, command: dict[str, Any]) -> dict[str, Any]:
        """执行一次相机抓帧并返回可直接回报/落盘的结果字典。

        内部完成相机选择（``target`` 或命令参数中的 camera id）、按需配置成像参数、
        渲染/读取 Replicator rgb annotator、图像编码（PNG/JPEG/base64 或文件路径）。

        :param command: 完整命令字典（读取 ``target`` 与 ``params`` 中的分辨率、格式、
            保存目录等）。
        :returns: 抓帧结果（至少包含相机标识与图像数据/路径，可能含尺寸、时间戳）；
            相机不存在或渲染未就绪时抛 :class:`~isaacsim_playgroud.commands.errors.CommandError`
            或返回带错误码的结果，由具体实现约定。
        """
        ...

    def _configure_camera_target(
        self,
        target: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """配置目标相机的成像参数或位姿，并回读生效后的配置。

        :param target: 相机资产 id（对应 ``cameras[].id`` / :attr:`_prim_paths` 键）。
        :param params: 配置参数，例如分辨率、焦距/fov、clipping、世界位姿或注视目标。
        :returns: 实际生效的相机配置结果字典（含 prim 路径与归一化后的参数）。
        """
        ...

    def _read_sensor(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        """按传感器定义采样一次并返回读数字典。

        :param target: 传感器/承载资产 id。
        :param params: 采样参数（传感器类型、通道、单位、采样时长等）。
        :returns: 结构化读数（如 RFID 标签列表、距离/力/图像衍生量等，取决于传感器类型）；
            硬件/仿真未就绪时通常返回带 ``ok=False`` 与原因的字典而非抛出。
        """
        ...

    """════════════════════ 六、命令分发入口（命令子系统自实现，runtime 回调） ════════════"""

    def _execute_command(
        self, command: dict[str, Any], job: "dict[str, Any] | None" = None
    ) -> "dict[str, Any] | None":
        """按 ``command['kind']`` 查注册表并分发到对应的 ``_cmd_*`` 处理器。

        本方法由命令子系统自身的
        :class:`~isaacsim_playgroud.commands.dispatcher.CommandDispatcherMixin`
        实现（因此声明在根契约 :class:`StageHost` 上——其实现者本身就是
        ``StageHost`` 的子类型），但调用方是 runtime 作业框架
        （``JobMixin._start_job_entry`` 在命令工作线程中回调），属于两个子系统之间的
        主入口。

        :param command: 原始命令字典，至少含 ``kind``；其余字段由
            :class:`~isaacsim_playgroud.commands.context.CommandContext` 解析。
        :param job: 关联的活动作业字典（用于进度/结果回填与取消检查）；无作业上下文
            （如内部直接调用）时为 ``None``。
        :returns: 处理器返回的结果字典；异步/无返回值的命令返回 ``None``，由作业框架
            统一组装 ``command.completed`` 事件。
        :raises CommandError: 未知 ``kind``（``unknown_command_kind``）、处理器未组装
            （``handler_not_assembled``）或处理器主动抛出的业务错误。
        """
        ...


class AssembledCommandHost(StageHost, Protocol):
    """全部命令 Mixin 与宿主组装完成后的“扩展表面”类型。

    普通命令 Mixin 只继承 :class:`StageHost` 即可；本协议仅服务于少数需要**显式调用
    兄弟命令处理器**的委托场景。典型用例是 ``object.move_by``：它把相对位移换算成绝对
    目标后，用 :func:`dataclasses.replace` 派生一个 ``kind="object.move"`` 的
    :class:`~isaacsim_playgroud.commands.context.CommandContext`，再显式调用
    :meth:`_cmd_object_move`，从而完整复用目标命令的参数解包、Prim 校验与动画路径。

    命令 Mixin 之间**不要互相继承**来获得该方法——域聚合多继承曾因此触发 C3 MRO
    冲突。需要兄弟能力时，在单个处理器方法上把 ``self`` 窄标注为本类型（见
    ``commands/object/move_by.py`` 的 ``def _cmd_object_move_by(self:
    AssembledCommandHost, ctx)``），或使用函数别名复用（见
    ``commands/arm/approach_object.py``）。
    """

    def _cmd_object_move(
        self, ctx: "CommandContext"
    ) -> "dict[str, Any] | None":
        """``object.move`` 命令处理器（由 ``ObjectCommandsMixin`` 组装后提供）。

        :param ctx: 已派生好的命令上下文（委托场景下通常由原 ``ctx`` 通过
            ``dataclasses.replace(ctx, kind="object.move", position=...)`` 得到）。
        :returns: 与直接下发 ``object.move`` 完全一致的结果字典或 ``None``。
        """
        ...
