# -*- coding: utf-8 -*-
"""runtime Mixin 的宿主内部表面契约。

:class:`RuntimeHost` 在 :class:`~isaacsim_playgroud.commands.host.StageHost`
（命令层最小契约）之上，补充舞台控制器内部子系统互相调用时依赖的字段与方法，让拆分后
的每个 runtime Mixin（``scene_builder`` / ``viewport`` / ``jobs`` / ``prim_ops`` /
``arm_kinematics`` / ``motion`` / ``grasp`` / ``perception`` / ``telemetry``）中的
``self`` 都有完整补全、悬浮文档、跳转与签名检查。

- 本文件由拆分脚本按原 ``session_stage.py`` 的真实定义生成骨架，随后手工补全文档；
  方法签名与字段名必须与 ``runtime/`` 各实现及瘦身后的 ``session_stage.py`` 保持一致。
  新增/重命名内部成员后需同步更新本文件（或用 AST 脚本重新生成骨架后再补文档）。
- 与 :class:`StageHost` 一样是纯类型层 :class:`typing.Protocol`：只含注解、三引号
  文档字符串与 ``...`` 方法体，运行时不增加任何行为，也不改变 MRO。

注释/文档约定（与 ``commands/host.py`` 一致）
---------------------------------------------

- 字段文档使用“注解 + 紧随其后的三引号字符串”（PEP 258 attribute docstring），
  VS Code 的 Pylance / BasedPyright 会在悬浮与补全列表中展示；不要使用 ``#:`` 井号
  尾注作为字段文档。
- 方法文档使用函数体首条三引号 docstring，复杂方法用 ``:param:`` / ``:returns:`` /
  ``:raises:`` 说明参数、返回与异常/边界。
- 类体中的分节横幅也是三引号字符串表达式；除第 1 行编码声明外，本文件不使用井号文档
  注释。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ..commands.host import StageHost

if TYPE_CHECKING:
    import numpy as np


class RuntimeHost(StageHost, Protocol):
    """全部 runtime 职责 Mixin 组装后的舞台控制器“内部表面”。

    继承 :class:`StageHost` 的全部成员（会话/舞台基础字段、Prim 与运动 helper、
    ``_execute_command`` 等），因此 runtime Mixin 中也能直接访问命令层契约；本类额外
    声明的是 runtime 九个域之间互调、以及瘦身后 ``session_stage.py`` 生命周期方法所
    依赖的内部状态（服务连接、构建重试、视口 annotator、作业队列、进度节流等）。

    成员按 runtime 域分为六组：

    1. 服务连接、会话与运行模式；
    2. 配置装配与资产/相机记录；
    3. 遥测与心跳回报；
    4. 无头渲染步进与主视口取帧；
    5. 仿真时钟与运动推进；
    6. 命令队列与作业状态机。

    方法分组与 ``runtime/`` 下的 Mixin 文件一一对应，见各分节横幅。
    """

    """════════════════════ 一、服务连接、会话与运行模式 ════════════"""

    _service_base_url: Any
    """本地 FastAPI 服务的根地址（不含 ``/api/v1``）。

    来自环境变量 ``ISAACSIM_SERVICE_URL`` 或旧名 ``ISAACSIM_CATALOG_URL``，默认
    ``http://127.0.0.1:18100``；初始化时去掉尾部 ``/``。WS、HTTP 轮询、心跳与资产
    回报都基于该地址拼接。
    """

    _catalog_url: Any
    """服务 API v1 根地址，等于 ``_service_base_url + "/api/v1"``。

    会话配置拉取（``/sessions/{id}``）、命令轮询、资产与心跳 HTTP 回退均挂在其下。
    """

    _sessions_dir: Any
    """服务共享的会话文件目录（``pathlib.Path`` 或 ``None``）。

    来自 ``ISAACSIM_SESSIONS_DIR`` / ``ISAACSIM_SERVICE_SESSIONS_DIR``；当 HTTP 拉取
    配置失败时，从该目录读取 ``{session_id}.json`` 作为本地回退。未配置时为 ``None``。
    """

    _opener: Any
    """绕过系统代理的 ``urllib.request.OpenerDirector``（``ProxyHandler({})``）。

    所有访问本机 127.0.0.1 服务的 HTTP 请求都通过它发出，避免环境里的 HTTP(S)_PROXY
    把本地请求劫持到代理服务器。
    """

    _service_socket: Any
    """与服务通信的 :class:`~isaacsim_playgroud.ws_client.ServiceSocket` 实例；无会话 id 时为 ``None``。

    负责 WS 长连接：接收 ``commands.dispatched`` / 取消 / 视口控制事件，发送心跳、
    资产清单与作业事件；未连接时各回报方法自动回退到 HTTP。
    """

    _live_mode: Any
    """会话运行模式字符串，来自 ``ISAACSIM_LIVE_MODE``，默认 ``"external"``；托管模式为 ``"managed"``。

    由服务 ``/runtime/start`` 注入；会随 WS 心跳/上线消息上报，服务据此判断仿真进程
    是由平台托管还是外部手动启动（影响停止/重启策略）。
    """

    _started_at: Any
    """控制器创建时刻的单调时钟值（``time.monotonic()``，秒）。

    用于计算启动延迟（``BUILD_DELAY_S``）与等待会话配置的总超时
    （``MAX_CONFIG_WAIT_S``），不受系统墙钟回拨影响。
    """

    """════════════════════ 二、配置装配与资产/相机记录 ════════════"""

    _built_at: Any
    """舞台装配成功时刻的单调时钟值（秒）；从未成功装配时为 ``0.0``。

    ``advance()`` 用它判断是否已过 ``HEADLESS_RENDER_START_DELAY_S`` 再请求首帧渲染。
    """

    _built: Any
    """会话舞台是否已按配置成功装配完成（布尔）。

    置为 ``True`` 后 ``maybe_build`` 不再重试，``advance`` 才开始驱动运动/命令/出图。
    对外通过 :attr:`built` property 暴露。
    """

    _failed: Any
    """配置获取等待超时或装配重试耗尽后的永久失败标志（布尔）。

    为 ``True`` 时扩展回落旧预览流程，``maybe_build`` 直接返回；对外通过
    :attr:`failed` property 暴露。
    """

    _build_attempts: Any
    """``_build()`` 连续失败的次数（整数）；装配成功后不再使用（不主动清零）。

    达到 ``MAX_BUILD_ATTEMPTS`` 后置 :attr:`_failed`；否则按 ``BUILD_RETRY_DELAY_S``
    安排下一次尝试。
    """

    _next_build_at: Any
    """允许下一次装配尝试的最早单调时钟时刻（秒）；``0.0`` 表示不限。

    装配失败后设置为 ``now + BUILD_RETRY_DELAY_S``，实现退避重试，避免每帧打异常日志。
    """

    _assets: Any
    """已装配资产的回报记录列表（``list[dict]``），供 ``/runtime/assets`` 与网页资产清单使用。

    每条记录含 ``id`` / ``kind`` / ``prim_path`` / ``usd`` / ``loaded`` /
    ``prim_type`` / ``message``；单个资产失败只把 ``loaded=False`` 与原因写进对应记录，
    不影响其它资产。
    """

    _cameras: Any
    """已装配运行相机的运行时表：``camera_id -> {"render_product", "annotator", "prim_path"}``。

    由 ``_assemble_camera`` 在 Replicator render product + rgb annotator 创建成功后写入；
    :meth:`frames` 从这些 annotator 取帧，:meth:`_destroy_camera`/``shutdown`` 负责释放。
    与保存原始配置的 :attr:`_camera_configs` 区分。
    """

    _camera_configs: Any
    """相机 id → 会话配置中原始相机字典的快照（``dict[str, dict]``）。

    保留分辨率、焦距、位姿、``enabled`` 等用户配置，供抓帧/配置命令回读；不持有
    Replicator/USD 运行对象（那些在 :attr:`_cameras`）。
    """

    """════════════════════ 三、遥测与心跳回报 ════════════"""

    _report_signature: Any
    """最近一次成功回报的资产清单序列化签名（``json.dumps(sort_keys=True)`` 字符串）。

    资产列表未变化且上次回报成功时跳过重复上报；置空字符串可强制下一次重试。
    """

    _report_ok: Any
    """最近一次资产清单回报是否已被服务成功接收（布尔）。

    为 ``False`` 时即使签名相同也会按 ``REPORT_RETRY_INTERVAL_S`` 节流重试。
    """

    _last_report_at: Any
    """最近一次尝试资产回报的单调时钟时刻（秒），用于重试节流。"""

    _next_heartbeat_at: Any
    """下一次允许发送 live 会话心跳的单调时钟时刻（秒）。

    :meth:`_heartbeat_if_needed` 按 ``HEARTBEAT_INTERVAL_S``（常量）节流，失败静默重试。
    """

    """════════════════════ 四、无头渲染步进与主视口取帧 ════════════"""

    _last_render_step_at: Any
    """最近一次调度 ``rep.orchestrator.step_async`` 的单调时钟时刻（秒）。

    ``advance()`` 至少间隔 1 秒且上一步进任务已完成时才请求新的渲染步进，避免堆积。
    """

    _render_step_task: Any
    """当前进行中的异步渲染步进任务（``asyncio.Task``）或 ``None``。

    由 ``_step_render_async`` 创建；``advance`` 通过 ``task.done()`` 判断是否可再次调度，
    ``shutdown`` 时取消未完成任务。
    """

    _render_logged: Any
    """是否已记录过“首帧渲染完成”日志（布尔）。

    无头模式在出图前会周期性 step，用该标志保证 INFO 日志只打一次，避免刷屏。
    """

    _viewport_fallback: Any
    """是否处于“无配置相机、回退抓取主窗口视口”的模式（布尔）。

    ``_build`` 装配后若没有任何启用的配置相机且存在活动 GUI 视口则置 ``True``；
    此时 :meth:`_viewport_preview_frame` 从主视口 annotator 取预览帧，遥测也据此上报
    视口可用性。
    """

    _viewport_frame: Any
    """最近一次缓存的主视口预览帧（numpy RGB 数组等）；无帧时为 ``None``。

    供 WS 预览/抓帧命令复用，避免短时间重复读取 annotator；``shutdown`` 时清空。
    """

    _viewport_capture_task: Any
    """当前进行中的主视口异步抓帧任务（``asyncio.Task``）或 ``None``。

    :meth:`_maybe_capture_viewport` 保证同一时刻只有一个捕获任务；``shutdown`` 取消它。
    """

    _last_viewport_capture_at: Any
    """最近一次调度主视口抓帧的单调时钟时刻（秒），用于抓帧节流。"""

    _viewport_logged: Any
    """是否已记录过“成功抓取主窗口视口画面”日志（布尔），保证该 INFO 只出现一次。"""

    _viewport_annotator: Any
    """绑定到活动视口 render product 的 Replicator rgb annotator；未绑定时为 ``None``。

    由 :meth:`_ensure_viewport_annotator` 创建并复用，:meth:`_detach_viewport_annotator`
    在重建/关闭时解除绑定。
    """

    _viewport_annotator_attached_at: Any
    """当前视口 annotator 成功绑定的单调时钟时刻（秒），用于判断绑定是否过早/需要重建。"""

    _viewport_annotator_retry_at: Any
    """允许再次尝试绑定视口 annotator 的最早单调时钟时刻（秒）。

    视口/render product 尚未就绪时按退避间隔重试，避免每帧尝试刷异常。
    """

    _viewport_annotator_failed: Any
    """视口 annotator 绑定是否已进入失败/不可用状态（布尔）。

    置位后停止高频重试（或降级为其它抓帧路径）；``shutdown`` 后复位为 ``False``。
    """

    _viewport_lock: Any
    """保护 :attr:`_viewport_events` 队列的 ``threading.Lock``。

    视口交互事件由 WS 接收线程入队、仿真主线程在 :meth:`_drain_viewport_events` 出队，
    必须加锁；``shutdown`` 清队列时也持有该锁。
    """

    _viewport_events: Any
    """网页端主视角交互事件的线程安全队列（``collections.deque[dict]``）。

    元素为 orbit/pan/zoom 增量事件；WS 线程只校验并入队，实际相机操作统一在仿真主线程
    执行（Kit/USD API 有线程亲和性）。
    """

    _main_view_state: Any
    """无头模式下自动创建的主视角相机轨道状态缓存（``dict``：eye/target 等）或 ``None``。

    无头（``--no-window``）时没有活动视口与视口相机状态，:meth:`_control_main_view_camera`
    用该字典维护轨道相机的 eye/target，使网页 orbit/pan/zoom 与 GUI 行为一致。
    """

    """════════════════════ 五、仿真时钟与运动推进 ════════════"""

    _gripper_motion: Any
    """当前夹爪开合补间状态字典；无夹爪运动时为 ``None``。

    由 :meth:`~StageHost._set_gripper_motion` 写入（目标值、起止、起始仿真时间、时长），
    由 ``MotionMixin._advance_arm_motion`` / ``_advance_motions`` 插值并回写
    :attr:`~StageHost._gripper_value` 与指关节 USD 位姿。
    """

    _last_advance_at: Any
    """上一帧 ``advance()`` 的单调时钟时刻（秒）；首次为 ``0.0``。

    用于计算真实帧间隔 ``raw_dt``（钳制在 ``[0, 0.1]`` 秒，首帧回退 0.016s），再把该
    ``dt`` 传给 :meth:`~StageHost._advance_motions`。
    """

    """════════════════════ 六、命令队列与作业状态机（多线程） ════════════"""

    _command_lock: Any
    """保护命令队列、活动作业与取消表的 ``threading.RLock/Lock``。

    WS 回调线程、HTTP 轮询线程（:attr:`_command_thread`）与仿真主线程都会访问
    :attr:`_pending_commands` / :attr:`_active_job` / :attr:`_cancel_requests`，
    所有复合读写均需持有该锁。
    """

    _command_thread: Any
    """HTTP 命令轮询后台线程（``threading.Thread``）或 ``None``。

    WS 不可用时由 :meth:`_poll_command_if_needed` 按需启动，在线程中阻塞请求服务命令
    队列，避免 HTTP 超时卡住仿真主循环；线程为 daemon，随进程退出。
    """

    _pending_commands: Any
    """已从 WS/HTTP 收到、等待仿真主线程消费的本地命令队列（``deque[dict]``）。

    元素是服务下发的命令信封（含 ``job_id`` 与 ``command``）；
    :meth:`_consume_pending_command` 按“控制类可并行/打断、普通命令独占”的规则出队。
    """

    _active_job: Any
    """当前独占执行中的作业状态字典；空闲时为 ``None``。

    内容含 ``job_id`` / ``command`` / ``kind`` / ``result`` / ``result_extra`` /
    ``last_progress`` / ``last_progress_at``；:meth:`_advance_active_job` 据此节流回报
    progress 并在动画结束时组装 completed 结果。
    """

    _cancel_requests: Any
    """待处理的取消请求表：``job_id -> 取消原因/来源``（``dict[str, str]``）。

    WS ``commands.canceled`` 与服务超时通知写入，:meth:`_apply_cancel_requests` 在主循环
    下一帧处理：能匹配活动作业则打断并回报 canceled，匹配排队项则直接移除。
    """

    _last_progress_at: Any
    """最近一次回报活动作业 progress 的仿真/单调时刻（秒），用于进度事件节流。"""

    _last_progress_value: Any
    """最近一次已回报的进度值（``0.0..1.0``）；``-1.0`` 表示尚无进度。

    仅当进度变化超过阈值或到达最小回报间隔时才再次发送，避免 WS 消息刷屏。
    """

    _next_command_poll_at: Any
    """下一次允许 HTTP 轮询服务命令队列的单调时钟时刻（秒）。

    :meth:`_poll_command_if_needed` 按轮询间隔与退避更新；WS 已连接时通常跳过轮询。
    """

    """════════════════════ 生命周期与主循环（session_stage.py 保留成员） ════════════"""

    @property
    def enabled(self) -> bool:
        """是否处于网页会话模式（只读）。

        :returns: ``bool(_session_id)``；为 ``False`` 时控制器的构建/推进逻辑整体短路。
        """
        ...

    @property
    def built(self) -> bool:
        """会话舞台是否已装配完成（只读）。

        :returns: 内部 :attr:`_built` 标志。
        """
        ...

    @property
    def failed(self) -> bool:
        """装配是否已最终失败并降级到旧预览流程（只读）。

        :returns: 内部 :attr:`_failed` 标志。
        """
        ...

    def _generated_dir(self) -> "Path | None":
        """读取 Isaac Kit 设置中的会话生成目录。

        :returns: ``/isaacsim/session/generated_dir`` 对应的 :class:`pathlib.Path`；
            非 Kit 环境、设置缺失或值为空时返回 ``None``。任何异常都静默回退，保证普通
            Python 环境可导入并运行隔离测试。
        """
        ...

    def _fetch_config(self) -> "dict[str, Any] | None":
        """按优先级读取当前会话的配置字典。

        查找顺序：

        1. 服务 HTTP：``GET {_catalog_url}/sessions/{_session_id}``（带超时，且校验
           返回体 ``id`` 与当前会话一致）；
        2. 共享会话目录：``{_sessions_dir}/{_session_id}.json``；
        3. Kit 生成目录：``{_generated_dir()}/manifest.json`` 中的 ``config`` 字段。

        :returns: 第一个成功读到的配置字典；三处均不可用时返回 ``None``，由
            :meth:`maybe_build` 决定继续等待还是超时失败。
        """
        ...

    def maybe_build(self) -> None:
        """每帧调用的装配状态机：延迟启动 → 拉配置 → 有限重试装配 → 回报资产。

        行为：未启用直接返回；先驱动心跳；已装配/已失败直接返回；未到启动延迟或重试
        时刻则等待；配置缺失时调用 :meth:`_fetch_config`，超过 ``MAX_CONFIG_WAIT_S``
        置失败；调用 :meth:`_build` 装配，异常时累加 :attr:`_build_attempts` 并按
        ``MAX_BUILD_ATTEMPTS`` / ``BUILD_RETRY_DELAY_S`` 决定失败或退避重试；成功后置
        :attr:`_built`、记录 :attr:`_built_at` 并立即回报一次资产清单。
        """
        ...

    def advance(self) -> None:
        """仿真主循环每帧调用的总推进入口（仅在 :attr:`built` 后工作）。

        单帧顺序：心跳 → 计算帧 ``dt`` → 处理取消请求 → 合并应用视口事件 →
        （未暂停时）累加 :attr:`~StageHost._sim_time` 并调用
        :meth:`~StageHost._advance_motions` → HTTP 命令轮询 → 消费本地命令队列 →
        推进活动作业（progress/completed）→ 补报资产 → 检查相机出图情况，必要时节流
        调度 :meth:`_step_render_async` 驱动 Replicator 渲染步进。任何子步骤的非致命
        异常都不应中断后续帧。
        """
        ...

    async def _step_render_async(self) -> None:
        """用 Kit 异步 orchestrator 推进一帧渲染，驱动 Replicator annotator 出图。

        无头模式下同步 step 不可用/会阻塞，必须 ``await
        rep.orchestrator.step_async(...)``，随后 ``wait_until_complete_async()``；
        不同 Isaac 版本 ``step_async`` 签名不同，先用带参形式调用，遇到 ``TypeError``
        回退无参形式。异常仅记录 warning，不影响主循环。
        """
        ...

    def shutdown(self) -> None:
        """扩展关闭/舞台重建前的完整资源清理。

        依次：关闭 :attr:`_service_socket` 并发送 DELETE 心跳注销；取消渲染步进与视口
        抓帧任务；解绑视口 annotator 并复位视口缓存/事件队列；逐个
        :meth:`_destroy_camera` 释放相机 render product 与 annotator；清空相机表并
        ``gc.collect()``；置 :attr:`_built` 为 ``False``。退出路径上的网络/清理异常均
        被吞掉或降为 debug 日志，保证关闭不被阻塞。
        """
        ...

    """════════════════════ 场景装配 SceneBuilderMixin ════════════"""

    def _build(self, config: dict[str, Any]) -> None:
        """按会话配置一次性装配完整 USD 舞台。

        流程要点：获取或新建 ``Usd.Stage``（无头启动时 Kit 可能尚未建 stage，需
        ``create_new_stage``）；创建 DomeLight/远光等默认灯光与地面；装配
        ``scene.ground_usd``；遍历 ``robots[]`` / ``objects[]`` / ``cameras[]`` 调用
        对应的 ``_assemble_*`` 并把记录追加到 :attr:`_assets`；无启用相机时设置
        :attr:`_viewport_fallback` 并取景；最后绑定机械臂 rig（``_bind_arm_rig``）、
        复位初始状态。单个资产失败只记录在其资产记录中，不中断整体装配。

        :param config: 已校验的 ``isaacsim-session/v1`` 会话配置字典。
        :raises RuntimeError: 当前没有可写 stage 等致命错误（由 :meth:`maybe_build`
            捕获并计入重试）。
        """
        ...

    def _frame_active_viewport(self, config: dict[str, Any]) -> None:
        """无配置相机时，把主窗口视口对准已装配的机械臂/物体。

        根据场景包围盒计算合适的 eye/target 与视口焦距，避免默认视角拍到空场景或距离
        过近；只操作活动 GUI 视口，无头模式走 :meth:`_main_view_camera_config`。

        :param config: 会话配置（用于读取 scene/robots/objects 的布局提示）。
        """
        ...

    def _main_view_camera_config(self, config: dict[str, Any]) -> "dict[str, Any]":
        """生成无头模式下稳定 id 为 ``viewport`` 的主视角相机配置。

        :param config: 会话配置。
        :returns: 可直接用于 :meth:`_assemble_camera` 的相机字典（id、prim_path、
            位置/朝向、分辨率等）；朝向目标取场景中的第一个物体或机械臂。
        """
        ...

    def _assemble_robot(self, stage: Any, robot: dict[str, Any]) -> dict[str, Any]:
        """装配单个机器人 USD 引用并登记 prim 路径与夹爪路径。

        :param stage: 当前 ``pxr.Usd.Stage``。
        :param robot: ``robots[]`` 中的机器人配置（``id``/``usd``/``prim_path``/
            ``gripper.prim_path``/初始关节等）。
        :returns: 资产回报记录（``loaded``/``prim_type``/``message`` 等）；成功时把
            ``id -> prim_path`` 与 ``"<id>:gripper" -> gripper_path`` 写入
            :attr:`_prim_paths`。
        """
        ...

    def _assemble_object(self, stage: Any, obj: dict[str, Any]) -> dict[str, Any]:
        """装配单个场景物体（基础几何体或 USD 引用）并记录初始位姿。

        :param stage: 当前 USD 舞台。
        :param obj: ``objects[]`` 配置（``id``/``kind``/``usd``/``prim_path``/
            ``initial_pose`` 等）；位置缺省 z=0.025 防止与地面 z-fighting。
        :returns: 资产回报记录；同时把归一化后的初始位姿写入
            :attr:`~StageHost._initial_poses`，供复位使用。
        """
        ...

    def _assemble_camera(self, stage: Any, camera: dict[str, Any]) -> dict[str, Any]:
        """装配单路相机：创建/引用 Camera prim、设置光学参数并挂 Replicator rgb annotator。

        :param stage: 当前 USD 舞台。
        :param camera: ``cameras[]`` 配置（``id``/``enabled``/``prim_path``/分辨率/
            焦距/位姿等）；``enabled is False`` 时直接返回未加载记录。
        :returns: 资产回报记录；成功时在 :attr:`_cameras` 保存
            render product/annotator/prim_path，在 :attr:`_camera_configs` 保存原始配置。
        """
        ...

    def _destroy_camera(self, camera_id: str) -> None:
        """释放一路相机的 Replicator annotator 与 render product 并移除 USD 相机 prim。

        :param camera_id: 相机配置 id。先从 :attr:`_cameras` 弹出运行时条目，detach
            annotator、销毁 render product，再清理 :attr:`_camera_configs`；重建场景或
            ``shutdown`` 时调用，避免残留渲染资源与同名 prim 冲突。
        """
        ...

    """════════════════════ 视口交互与取帧 ViewportMixin ════════════"""

    def _active_viewport(self) -> Any:
        """获取当前活动的 Kit 视口对象。

        :returns: ``omni.kit.viewport`` 活动视口；无 GUI 窗口、视口尚未就绪或导入失败时
            返回 ``None``。
        """
        ...

    def _on_viewport_control(self, data: dict[str, Any]) -> None:
        """WS ``viewport.control`` 主题回调（运行在 WS 接收线程）。

        :param data: 视口增量事件（orbit/pan/zoom/delta 等）。仅做字段校验、归一化并加锁
            推入 :attr:`_viewport_events`；**不**直接调用 Kit/USD API（线程亲和性），
            实际应用由主线程 :meth:`_drain_viewport_events` 完成。
        """
        ...

    def _drain_viewport_events(self) -> None:
        """仿真主线程每帧调用：合并并应用待处理的视口交互事件。

        在 :attr:`_viewport_lock` 下批量取出 :attr:`_viewport_events`，按当前是否有活动
        GUI 视口选择 :meth:`_control_gui_viewport` 或 :meth:`_control_main_view_camera`；
        单事件异常被捕获记录，不能影响仿真主循环。
        """
        ...

    def _control_gui_viewport(
        self,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> None:
        """把交互增量应用到 Isaac Sim GUI 的活动视口相机。

        :param orbit_dx: 环绕偏航增量（度/像素归一化量）。
        :param orbit_dy: 环绕俯仰增量。
        :param pan_dx: 水平平移增量。
        :param pan_dy: 竖直平移增量。
        :param zoom_delta: 滚轮缩放增量。

        最终通过 viewport camera state/操作接口写入，效果与用户直接用鼠标操作视口一致。
        """
        ...

    def _control_main_view_camera(
        self,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> None:
        """无头模式下直接改写自动创建的 ``viewport`` USD 相机世界位姿。

        参数含义同 :meth:`_control_gui_viewport`；基于 :attr:`_main_view_state` 中的
        eye/target 用 :meth:`_apply_view_math` 计算新轨道位姿并写回 Camera prim。
        """
        ...

    @staticmethod
    def _apply_view_math(
        eye: Any,
        target: Any,
        orbit_dx: float,
        orbit_dy: float,
        pan_dx: float,
        pan_dy: float,
        zoom_delta: float,
    ) -> "tuple[np.ndarray, np.ndarray]":
        """轨道相机数学：把鼠标/触控增量换算成新的相机位置与注视点。

        :param eye: 当前相机位置（三维向量）。
        :param target: 当前注视目标点（三维向量）。
        :param orbit_dx: 环绕水平增量（绕世界 Z 轴的偏航）。
        :param orbit_dy: 环绕竖直增量（俯仰，带俯仰角夹取防止翻转）。
        :param pan_dx: 相机右向量方向的平移增量。
        :param pan_dy: 相机上向量方向的平移增量。
        :param zoom_delta: 缩放增量（沿 eye→target 方向移动，带最近/最远距离夹取）。
        :returns: ``(new_eye, new_target)`` 两个 ``numpy.ndarray``。
        """
        ...

    def frames(self) -> "dict[str, Any]":
        """读取当前所有已装配相机的最新画面。

        :returns: ``{相机名: uint8 RGB numpy 数组}``；尚未出图的相机不出现在字典中。
            数据来自 :attr:`_cameras` 中各 annotator 的 ``get_data()``，并做颜色空间/
            通道规整。``advance()`` 用它判断是否所有相机都已出首帧。
        """
        ...

    def _viewport_preview_frame(self) -> Any:
        """获取主窗口视口的预览帧（供无相机会话的网页预览/抓帧命令）。

        优先使用 :meth:`_ensure_viewport_annotator` 绑定的 Replicator rgb annotator 持续
        取帧（满足 WebRTC/网页高帧率）；annotator 不可用时回退到
        ``omni.kit.viewport.utility`` 的截图接口。

        :returns: 连续 RGB ``uint8`` 数组；尚无画面时返回 ``None``。
        """
        ...

    def _ensure_viewport_annotator(self) -> Any:
        """把 Replicator rgb annotator 绑定到活动视口的 render product（成功一次后复用）。

        :returns: 已绑定的 annotator；视口/render product 未就绪或绑定失败时返回 ``None``
            并按 :attr:`_viewport_annotator_retry_at` 安排退避重试。
        """
        ...

    def _read_viewport_annotator(self, annotator: Any) -> Any:
        """读取视口 annotator 最新一帧并转换为连续 RGB uint8 数组。

        :param annotator: 已 attach 到视口 render product 的 rgb annotator。
        :returns: 规范化后的图像数组；没有新数据（``get_data()`` 为空）时返回 ``None``。
        """
        ...

    def _detach_viewport_annotator(self) -> None:
        """解除并清空主视口 rgb annotator 绑定。

        从 :attr:`_viewport_annotator` 取出实例后置空，调用 ``annotator.detach()``；
        清理失败只记 debug 日志。用于相机重建与 :meth:`shutdown`。
        """
        ...

    def _log_viewport_frame(self, source: str) -> None:
        """记录一次“已抓到主视口画面”的一次性 INFO 日志。

        :param source: 取帧来源标识（如 ``"annotator"`` / ``"capture"``），写入日志便于
            排查无头/回退路径。:attr:`_viewport_logged` 保证整个生命周期只记录一次。
        """
        ...

    def _maybe_capture_viewport(self) -> None:
        """按节流间隔调度一次主视口异步抓帧。

        仅当当前没有未完成的 :attr:`_viewport_capture_task` 且距上次抓帧超过节流间隔时，
        通过 ``asyncio.ensure_future`` 启动 :meth:`_capture_viewport_async`；抓帧结果写入
        :attr:`_viewport_frame`。
        """
        ...

    async def _capture_viewport_async(self) -> None:
        """异步抓取 Isaac Sim 主窗口活动视口的 LdrColor 缓冲。

        用于没有配置相机、但需要给网页返回预览图的会话；完成后缓存帧并触发一次性日志，
        异常仅记录 warning。任务由 :attr:`_viewport_capture_task` 跟踪与取消。
        """
        ...

    """════════════════════ 命令队列与作业状态机 JobMixin ════════════"""

    def _is_busy(self) -> bool:
        """判断舞台是否仍有未结束的动画/作业（决定后续命令是否排队）。

        :returns: 存在活动作业 :attr:`_active_job`、机械臂/夹爪/物体补间
            （:attr:`~StageHost._arm_motion` / :attr:`_gripper_motion` /
            :attr:`~StageHost._motions` / :attr:`~StageHost._falls` 非空）时返回
            ``True``；此时普通命令留在服务队列中按顺序执行，控制类命令除外。
        """
        ...

    def _on_ws_command(self, data: dict[str, Any]) -> None:
        """WS ``commands.dispatched`` 事件回调（WS 接收线程）：把命令信封放入本地队列。

        :param data: 服务下发的命令信封（``job_id``、``command`` 等）。加
            :attr:`_command_lock` 后追加到 :attr:`_pending_commands`，由仿真主线程
            :meth:`_consume_pending_command` 消费，避免在 WS 线程操作 USD/运动状态。
        """
        ...

    def _on_ws_cancel(self, data: dict[str, Any]) -> None:
        """WS 取消/超时事件回调（WS 接收线程）：登记待取消的作业 id。

        :param data: 含 ``job_id`` 与可选 ``reason`` 的取消通知；写入
            :attr:`_cancel_requests`，由主线程 :meth:`_apply_cancel_requests` 处理。
        """
        ...

    def _poll_command_if_needed(self, now: float) -> None:
        """WS 未连接时的 HTTP 回退：按需启动/唤醒后台线程轮询服务命令队列。

        :param now: 当前单调时钟时刻；受 :attr:`_next_command_poll_at` 节流。后台线程
            （:attr:`_command_thread`）阻塞请求服务端待执行命令，取回后同样进入
            :attr:`_pending_commands`，避免 HTTP 延迟卡住仿真主循环。
        """
        ...

    def _report_job(self, job_id: str, event: str, **fields: Any) -> None:
        """向服务回报作业生命周期事件。

        :param job_id: 作业 id；为空字符串/``None`` 时静默跳过（如无作业的内部控制调用）。
        :param event: 事件名，如 ``accepted`` / ``started`` / ``progress`` /
            ``completed`` / ``failed`` / ``canceled``。
        :param fields: 附加字段（``message``、``progress``、``result``、``error_code``
            等）。优先走 :attr:`_service_socket` WS，不可用时回退 HTTP 作业事件接口。
        """
        ...

    def _cancel_active_job(self, reason: str) -> bool:
        """取消当前活动作业并清理动画、回报 ``canceled``。

        :param reason: 取消原因（如 ``"user_cancel"`` / ``"timeout"``），写入回报事件。
        :returns: 确实存在活动作业并完成取消返回 ``True``；当前无活动作业返回 ``False``。
            会调用 :meth:`~StageHost._clear_motions` 停止补间并清空 :attr:`_active_job`。
        """
        ...

    def _apply_cancel_requests(self) -> None:
        """在仿真主线程处理 :attr:`_cancel_requests` 中的全部取消/超时请求。

        对每个 job_id：若匹配 :attr:`_active_job` 则 :meth:`_cancel_active_job` 打断；
        若仍在 :attr:`_pending_commands` 队列中则加锁移除并回报 canceled；找不到的请求
        （可能已完成）直接丢弃。处理完清空取消表。
        """
        ...

    def _consume_pending_command(self) -> None:
        """消费一条本地待执行命令（每帧调用）。

        规则：控制类命令（pause/resume/stop/cancel/reset 等，见命令 catalog 的
        ``control`` 标志）即使在 :meth:`_is_busy` 时也立即执行或用于打断；普通命令在忙时
        继续排队。出队的信封交给 :meth:`_start_job_entry` 并标记 ``is_control``。
        """
        ...

    def _start_job_entry(self, entry: dict[str, Any], *, is_control: bool) -> None:
        """执行一条已出队的命令信封：回报 accepted/started、建作业上下文、调分发器并收尾。

        :param entry: 命令信封，含 ``job_id`` 与 ``command``（非字典时按空命令处理，
            最终由分发器报 ``unknown_command_kind``）。
        :param is_control: 是否为控制类命令；``False`` 时创建 :attr:`_active_job` 占用
            独占执行槽，``True`` 时不占用（可与动画并行/打断）。

        执行体在 :attr:`_command_lock` 保护下调用
        :meth:`~StageHost._execute_command`；同步结果经 :meth:`_build_job_result` 组装并
        回报 completed，捕获 :class:`CommandError` 回报 failed，未知异常记录后回报
        ``internal_error``。运动类命令返回 ``None`` 时不立即完成，由
        :meth:`_advance_active_job` 在动画结束后汇总。
        """
        ...

    def _job_progress(self) -> "float | None":
        """按仿真时间估算当前动画作业的完成度。

        :returns: ``0.0..1.0`` 的进度；当前没有可估算的补间（无活动作业或动画状态缺少
            起止时间/时长）时返回 ``None``。
        """
        ...

    def _advance_active_job(self) -> None:
        """每帧推进活动作业：节流回报 progress，动画结束时组装并回报 completed。

        若 :meth:`_job_progress` 给出新进度且超过变化/时间阈值，则
        :meth:`_report_job` 发送 ``progress``；当 :meth:`_is_busy` 转为空闲（动画全部
        结束）且活动作业存在时，用 :meth:`_build_job_result` 生成最终结果，回报
        ``completed`` 并清空 :attr:`_active_job`。
        """
        ...

    def _build_job_result(self, active: dict[str, Any]) -> dict[str, Any]:
        """把活动作业的命令上下文、执行额外信息与当前机器人/场景状态组装成最终结果。

        :param active: :attr:`_active_job` 作业字典。
        :returns: 符合服务 ``command.completed`` 契约的结果字典：包含 ``target`` 解析出的
            ``prim_path``、当前 ``joints``（:attr:`~StageHost._arm_q`）、``gripper``、
            ``grasped``、``tool_pose``，并按 ``kind`` 合并命令特定字段（如
            ``arm.move_pose`` 的目标/到达位姿、物体位姿命令的位置朝向）与
            ``result_extra`` 中处理器回填的数据。
        """
        ...

    """════════════════════ 机械臂运动学 ArmKinematicsMixin ════════════"""

    def _bind_arm_rig(self, stage: Any, robot_path: str) -> None:
        """解析机器人 USD 的 PhysicsJoint 运动学树并生成 :attr:`~StageHost._arm_rig`。

        :param stage: 当前 USD 舞台。
        :param robot_path: 机器人根 prim 路径（来自 :attr:`~StageHost._prim_paths`）。

        遍历关节获得名称/prim/类型/上下限位与父子连杆关系，确定夹爪关节与 TCP/末端
        prim，初始化 :attr:`~StageHost._arm_q` 为当前关节角；供无物理步进时的 FK/IK 与
        关节动画使用。解析失败时保持 rig 为 ``None``，相关命令自动回退 Prim 动画。
        """
        ...

    def _arm_fk_poses(
        self, rig: dict[str, Any], q: "np.ndarray", gripper_value: float
    ) -> "dict[str, np.ndarray]":
        """正运动学：由关节角与夹爪开合度计算全部连杆相对机器人根部的位姿。

        :param rig: :meth:`_bind_arm_rig` 生成的运动学描述。
        :param q: 机械臂关节角向量（弧度）。
        :param gripper_value: 夹爪归一化开合度 ``[0, 1]``，用于驱动手指关节。
        :returns: ``{连杆/关节 prim 标识: 4×4 位姿矩阵}``，随后由 :meth:`_apply_arm_pose`
            写入 USD 局部变换。
        """
        ...

    def _apply_arm_pose(self) -> None:
        """把当前 :attr:`~StageHost._arm_q` 经 FK 计算后写回各连杆 USD 局部位姿。

        无物理/驱动步进时，用本方法让关节补间在视口中可见；rig 未绑定时直接返回。
        """
        ...

    def _solve_arm_ik(
        self, target_position: Any, target_orientation: "np.ndarray"
    ) -> "tuple[np.ndarray | None, float, float]":
        """阻尼最小二乘（DLS）逆运动学：求使 TCP 到达目标并保持目标姿态的关节角。

        :param target_position: 目标世界位置。
        :param target_orientation: 目标旋转（四元数/旋转矩阵，按实现内部口径）。
        :returns: ``(q_solution, position_error, orientation_error)``；无解或 rig 未绑定
            时 ``q_solution`` 为 ``None``，误差为迭代结束时的残余量，供调用方决定是否
            接受或回退。
        """
        ...

    def _guard_arm_target(self, target: "np.ndarray") -> "tuple[np.ndarray, list[str]]":
        """机械臂目标位姿的简化碰撞/安全保护。

        :param target: 期望的 TCP 世界位置。
        :returns: ``(guarded_target, warnings)``：``guarded_target`` 是夹取到工作空间/
            地面/障碍物安全边界后的位置；``warnings`` 是触发的保护说明列表（可写入作业
            结果或日志）。用于限制爪尖/手掌穿入地面或场景物体。
        """
        ...

    """════════════════════ 运动推进与夹持跟随 MotionMixin ════════════"""

    def _advance_arm_motion(self, now: float) -> None:
        """推进机械臂关节空间补间与夹爪开合补间。

        :param now: 当前仿真时间（:attr:`~StageHost._sim_time`）。按起止时间插值
        :attr:`~StageHost._arm_q` 与 :attr:`~StageHost._gripper_value`，调用
        :meth:`_apply_arm_pose` 刷新 USD；补间结束时清理
        :attr:`~StageHost._arm_motion` / :attr:`_gripper_motion` 并按需触发闭合规划。
        """
        ...

    def _carry_grasped_object(self, previous_tool_pose: "np.ndarray | None") -> None:
        """夹持物体随机械臂运动同步平移（基于 TCP 帧间增量）。

        :param previous_tool_pose: 上一帧 TCP 的 4×4 位姿；为 ``None`` 时跳过。通过当前
            TCP 与上一帧 TCP 的变换差，左乘到被持物体的世界位姿上，保持抓取时的相对
            关系；随后调用 :meth:`_pin_grasped_object` 做精确对齐。
        """
        ...

    def _pin_grasped_object(self) -> None:
        """夹持期间把物体绝对定位到“当前工具中心 + 抓取时记录的固定偏移”。

        相比增量跟随，逐帧绝对对齐可避免浮点漂移；偏移保存在
        :attr:`~StageHost._grasped_object` 中。
        """
        ...

    """════════════════════ 抓取几何检测 GraspMixin ════════════"""

    def _object_boxes(self) -> "list[dict[str, Any]]":
        """枚举场景中可抓取物体的包围盒信息。

        :returns: 每项含物体 id/prim 路径、世界中心与三边半长（AABB）等；用于抓取接触
            检测、闭合扫掠碰撞与安全保护。
        """
        ...

    def _find_grasp_candidate(self, tool_pose: "np.ndarray") -> "dict[str, Any] | None":
        """夹爪闭合前检测位于两指之间、可被抓取的物体。

        :param tool_pose: 当前 TCP 4×4 世界位姿（提供手掌位置与手指开合方向）。
        :returns: 命中的候选物体信息（id/prim_path/接触点/抓取偏移等）；无候选返回
            ``None``。采用简化几何接触检测而非精确物理碰撞。
        """
        ...

    def _find_close_blocker(
        self, tool_pose: "np.ndarray", target_value: float
    ) -> "dict[str, Any] | None":
        """检测夹爪从当前开度合拢到 ``target_value`` 的扫掠体积内是否存在阻挡物体。

        :param tool_pose: 当前 TCP 位姿。
        :param target_value: 计划闭合到的归一化开合度。
        :returns: 阻挡物信息（id/prim_path/穿透深度等）；安全可闭合时返回 ``None``。
            用于防止手指直接插入/穿过物体，并为 :meth:`~StageHost._plan_gripper_close`
            提供中止原因。
        """
        ...

    """════════════════════ Prim 工具、感知与遥测 ════════════"""

    def _usd_world_matrix(self, prim_path: str) -> "np.ndarray | None":
        """读取 prim 的本地到世界（local-to-world）4×4 变换矩阵。

        :param prim_path: 目标 prim 路径。
        :returns: 行主序 ``float64`` 的 4×4 ``numpy.ndarray``（由
            ``UsdGeom.Xformable.ComputeLocalToWorldTransform`` 得到）；舞台为空、prim
            无效或发生任何异常时返回 ``None``。:meth:`~StageHost._prim_position` /
            :meth:`~StageHost._prim_orientation` 基于本矩阵分解。
        """
        ...

    def _capture_dir(self) -> Path:
        """解析抓帧/图像产物的输出目录（必要时由调用方创建）。

        :returns: 依次取 ``ISAACSIM_SERVICE_CAPTURE_DIR``、
            ``ISAACSIM_SERVICE_SESSIONS_DIR`` 同级 ``captures/``、默认
            ``<cwd>/data/captures``。返回 :class:`pathlib.Path`，本方法不负责建目录。
        """
        ...

    def _heartbeat_if_needed(self, now: float) -> None:
        """按间隔向服务续租 live 会话心跳。

        :param now: 当前单调时钟时刻；到达 :attr:`_next_heartbeat_at` 时通过
        :attr:`_service_socket`（或 HTTP）发送心跳并推进下一次时刻。失败静默处理并按
        间隔重试，绝不影响仿真主循环。
        """
        ...

    def _report_assets_if_needed(self) -> None:
        """在资产清单变化或上次回报失败时，按节流间隔向服务回报 :attr:`_assets`。

        用 :attr:`_report_signature`（序列化签名）+ :attr:`_report_ok` 去重，用
        :attr:`_last_report_at` 做 ``REPORT_RETRY_INTERVAL_S`` 节流；优先 WS
        （:meth:`ServiceSocket.assets` 且连接正常），否则回退
        ``POST {_catalog_url}/runtime/assets``。成功后更新签名与成功标志。
        """
        ...
