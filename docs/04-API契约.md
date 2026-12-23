# 04 API 契约

所有场景相关端点挂在 `/api/v1` 前缀下。本设计不承诺旧版网页端或旧会话编辑流程的兼容性；只复用执行命令与任务运行的运行时端点。

## 1. 新增端点一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/scenes` | 列出 `scenes/` 下的 USD 场景及其 SQLite 配置状态 |
| GET | `/api/v1/scenes/{scene_id}` | 场景详情：USD Prim 树、候选 watch、资源配置、操作指令、资源类型定义 |
| PUT | `/api/v1/scenes/{scene_id}` | 整体保存场景配置到 SQLite |
| GET | `/api/v1/scenes/{scene_id}/export` | 导出场景配置为 YAML（`application/yaml`） |
| PUT | `/api/v1/scenes/{scene_id}/import` | 从 YAML 文本导入并覆盖 SQLite 中的场景配置 |
| DELETE | `/api/v1/scenes/{scene_id}` | 删除 SQLite 中的场景配置（**不删除 USD**） |
| PUT | `/api/v1/scenes/{scene_id}/resources` | 仅保存 watch 资源与场景元信息 |
| PUT | `/api/v1/scenes/{scene_id}/instructions` | 仅保存操作指令 |
| POST | `/api/v1/scenes/{scene_id}/session` | 按场景当前配置生成/刷新运行时内部会话（执行页启动仿真、相机与作业查询前调用） |
| POST | `/api/v1/scenes/{scene_id}/instructions/{instruction_id}/compile` | 编译指令为任务 YAML + 底层原子命令预览（不写文件） |
| POST | `/api/v1/scenes/{scene_id}/instructions/{instruction_id}/run` | 生成任务文件并调用既有任务运行器 |
| GET | `/api/v1/resource-types` | 返回资源类型与原子操作定义（DB 权威，`configs/scenes/resource-types.yaml` 为导出物） |
| GET | `/api/v1/atomic-commands` | 两层命令全集：`items`=L2 原子命令目录（22 条），`resource_ops`=L1 业务原子命令投影（10 条） |
| PATCH | `/api/v1/atomic-commands/{kind}` | 编辑 L2 命令的名称/分类/说明/超时/`required`/`fields`/`param_fields`/启停；body 可选 `backfill_step_defaults: bool`，为 true 时把视图中带默认值的字段回填到引用步骤缺失的 `params` 键，响应附加 `backfill: {steps, fields}` |
| GET | `/api/v1/atomic-commands/{kind}/references` | 引用检查：`{kind, l1_op_count, step_count, l1_ops[], steps[]}`，供删除确认对话框与编辑回填条使用 |
| DELETE | `/api/v1/atomic-commands/{kind}` | 删除 L2 命令；query `cascade_ops` / `cascade_steps`（默认均 `false`）。存在 L1 引用且 `cascade_ops=false` → `409 command_in_use`；存在步骤引用且 `cascade_steps=false` → `409 command_steps_in_use`；两种 409 的 `detail.references` 与 GET 同构。级联删除顺序：引用步骤 → 引用它的 L1 op（内部连带级联删步骤）→ 命令本体；返回 `{deleted, deleted_steps, deleted_ops, cleaned_scenes}`；内置 kind 写入删除墓碑，重启不补种 |
| POST | `/api/v1/atomic-commands/sync-builtin` | 显式修复动作：清空墓碑并把缺失内置命令补齐 |
| GET | `/api/v1/resource-types/{type_id}/ops/{op_id}/references` | L1 业务原子命令的步骤引用检查：`{type_id, op_id, step_count, steps[]}` |
| PATCH | `/api/v1/resource-types/{type_id}/ops/{op_id}` | 编辑 L1 业务原子命令：中文名/说明/`params`/`command` 模板（op id 不可改）；同样支持 `backfill_step_defaults` 与响应 `backfill` |
| DELETE | `/api/v1/resource-types/{type_id}/ops/{op_id}` | 删除 L1 业务原子命令；query `cascade_steps`（默认 `false`），有步骤引用且未级联 → `409 op_steps_in_use`（`detail.references` 为 GET 同构体）；级联时先删步骤；成功后从所有场景同类型资源的 `ops[]` 赋能列表联动摘除，返回 `{deleted, deleted_steps, cleaned_scenes}` |
| GET | `/api/v1/integrations/preview/{target}` | 集成中心预览：`node_types` / `robot_resources` / `atomic_commands` / `resource_types` 双视图数据 |
| POST | `/api/v1/integrations/export-configs` | 全量重写 `configs/` 下四类 YAML 生成物 |

`scene_id` 正则 `[A-Za-z0-9][A-Za-z0-9._-]*`，非法返回 `400`；未知场景返回 `404`。

## 2. 场景列表与详情

`GET /api/v1/scenes` → `SceneSummary[]`：

```json
[
  {
    "id": "franka_cell",
    "name": "Franka 工作台",
    "description": "A→B 叠放示例场景",
    "usd": "scenes/franka_cell.usda",
    "configured": true,
    "resources_count": 4,
    "instructions_count": 1,
    "session_id": "scene.franka_cell",
    "size": 12345,
    "updated_at": 1766000000.0
  }
]
```

`GET /api/v1/scenes/{scene_id}` → `SceneDetail`：

```json
{
  "id": "franka_cell",
  "name": "Franka 工作台",
  "description": "...",
  "usd": "scenes/franka_cell.usda",
  "usd_path": "D:/.../scenes/franka_cell.usda",
  "session_id": "scene.franka_cell",
  "configured": true,
  "tree": { "path": "/", "name": "", "type": "", "children": [] },
  "tree_error": null,
  "prim_count": 42,
  "truncated": false,
  "candidates": [
    {
      "prim_path": "/World/Franka",
      "name": "Franka",
      "type": "Xform",
      "suggested_type": "robot_arm",
      "confidence": 0.9,
      "suggested_id": "arm_l",
      "watched": true,
      "resource_id": "arm_l"
    }
  ],
  "resources": [],
  "instructions": [],
  "resource_types": { "schema": "isaacsim-resource-types/v1", "types": [] }
}
```

- USD 解析失败时 `tree=null`、`tree_error` 为原因字符串，仍可编辑 SQLite 中已有配置。
- `candidates[]` 由 `parse_usd_tree()` 的结果按资源类型 `match` 规则评分生成。
- 场景详情只读，不修改 USD 文件。

## 3. 保存、导入导出与删除场景配置

`PUT /api/v1/scenes/{scene_id}` 的请求体为 `SceneConfigPayload`（`schema` 字段可省略，服务端固定写 `isaacsim-scene/v1`；`id` 若给出必须等于路径 `scene_id`）：

| 字段 | 类型 | 约束 |
|---|---|---|
| `name` / `description` | `string` | 可选，默认空 |
| `usd` | `string` | 可选，默认 `scenes/<id>.<实际后缀>`；必须落在 `scenes_dir()` 内 |
| `session_id` | `string` | 可选；运行时内部会话 id（默认 `scene.<id>`） |
| `resources` | `Resource[]` | 默认 `[]`；`id` 场景内唯一、无空白，`prim_path` 以 `/` 开头，`type` 必须已定义 |
| `instructions` | `Instruction[]` | 默认 `[]`；`resource` 必须引用已配置资源；`op` 可以是该资源 `ops[]` 中已赋能的 L1 业务原子命令 id，也可以是命令目录中的 L2 原子命令 `kind`（点分命名，如 `arm.move_by`） |

保存时校验所有引用关系，任一非法返回 `422 {"detail": "..."}`；合法则在单个 SQLite 事务内写入 `scene_configs` / `watch_resources` / `instructions` / `instruction_steps`，返回最新的 `SceneConfigPayload`。

`PUT /api/v1/scenes/{scene_id}/resources` 接受 `{name?, description?, session_id?, resources}`：更新 resources 并保留原 instructions；若删除了被指令引用的资源，返回 `422`。

`PUT /api/v1/scenes/{scene_id}/instructions` 接受 `{instructions}`：更新 instructions 并保留原 resources。

`POST /api/v1/scenes/{scene_id}/session` 按当前场景配置导出内部会话并写入运行时会话存储（`session_id` 或 `scene.<场景 id>`），返回完整 `SessionConfig`。执行页在选中/切换场景时调用它，保证「启动仿真」、命令作业与相机预览使用最新场景资源配置；网页端不展示旧 `data/sessions/*.json` 的会话选择列表。

`GET /api/v1/scenes/{scene_id}/export` 从 SQLite 导出 YAML 文本（响应头 `Content-Disposition: attachment; filename="<id>.scene.yaml"`）。

`PUT /api/v1/scenes/{scene_id}/import` 请求体为 YAML 文本（`Content-Type: application/yaml`），解析后走与 `PUT /scenes/{id}` 相同的校验与保存路径；YAML 非法返回 `422`。

`DELETE /api/v1/scenes/{scene_id}` 仅删除该场景在 SQLite 中的配置行，返回 `204`；USD 文件不受影响。

## 4. 资源类型与业务原子命令（L1）定义

权威存储为 SQLite `resource_types` 表（启动时由包内种子 `seeds/scenes/resource-types.yaml` 自愈导入），`configs/scenes/resource-types.yaml` 仅是导出物；网页 `PATCH/DELETE /resource-types/{type_id}/ops/{op_id}` 修改后会自动重写该 YAML。`GET /api/v1/resource-types` 返回：

```json
{
  "schema": "isaacsim-resource-types/v1",
  "warning": null,
  "types": [
    {
      "id": "robot_arm",
      "label": "机械臂",
      "description": "...",
      "match": { "prim_name_patterns": [], "prim_types": [] },
      "ops": [
        {
          "id": "ee_up",
          "label": "末端上移",
          "description": "...",
          "params": [
            { "id": "distance", "label": "距离", "type": "number", "unit": "m", "default": 0.1, "min": 0, "required": true }
          ],
          "command": { "kind": "arm.move_by", "target": "${resource.id}", "params": { "delta": [0, 0, "${params.distance}"] } }
        }
      ]
    }
  ]
}
```

读取顺序为 SQLite `resource_types` 表 → 包内种子 YAML 自愈 → 代码内建最小定义；种子/DB 均不可用时 `warning` 给出原因并回退内建最小定义（三类资源各含基础操作）。

### 4.1 删除/编辑前的引用检查与级联策略

引用扫描跨全部场景的已保存指令步骤（`instruction_steps`），不扫描未保存的前端草稿。步骤命中分两类：`via="direct"` 表示 `step.op` 直接等于 L2 kind；`via="l1"` 表示步骤使用 L1 业务原子命令，而该 op 的 `command.kind`（或资源类型 + op 组合）解析到目标 L2 命令。

`GET /atomic-commands/{kind}/references` 响应：

```json
{
  "kind": "arm.set_gripper",
  "l1_op_count": 2,
  "step_count": 3,
  "l1_ops": [
    { "type_id": "robot_arm", "op_id": "gripper_open", "label": "张开夹爪", "kind": "arm.set_gripper" }
  ],
  "steps": [
    {
      "scene_id": "franka_cell", "scene_name": "Franka 工作台",
      "instruction_id": "stack_a_on_b", "instruction_name": "抓取方块 A 搬运到 B 并叠放",
      "step_id": "open_gripper", "step_name": "张开夹爪",
      "resource": "franka", "op": "gripper_open",
      "via": "l1", "resolved_kind": "arm.set_gripper"
    }
  ]
}
```

`GET /resource-types/{type_id}/ops/{op_id}/references` 的 `steps[]` 结构相同（无 `l1_ops`/`via` 恒为该 op 直接引用）。

删除约定：

- **默认安全拒绝**：不带 `cascade_*` 参数时，只要存在未处理引用即返回 `409`，响应体在标准 `{detail: {code, message}}` 上展开 `detail.references`（结构同 GET），前端据此渲染引用对话框而非直接删除。
- **显式级联**：用户在对话框勾选策略后，前端才带 `?cascade_steps=true&cascade_ops=true`（L2）或 `?cascade_steps=true`（L1）重发 DELETE；级联删除只移除步骤行，**保留所属指令与场景**，并按 scene 分组提交一次 `scene_db.save`。
- **编辑回填**：`PATCH` 携带 `backfill_step_defaults=true` 时，后端从保存后视图的 `field_docs`/`param_docs` 收集非 `null` 默认值，仅填补引用步骤 `params` 中**尚不存在的键**（已有值不覆盖），返回 `backfill: {steps: 被改动步骤数, fields: [实际填入的字段名]}`；无默认值的新增字段自动跳过。

## 5. 编译与运行

`POST /api/v1/scenes/{scene_id}/instructions/{instruction_id}/compile`

可选请求体 `{ "instruction": { ... } }`：提供时编译该临时指令（供网页实时预览，不落盘）；省略时编译 SQLite 中保存的指令。

每个步骤的 `op` 按两条路径解析：

1. **L1 业务原子命令**：命中资源类型 `ops[]` 且在该 watch 资源的赋能列表中时，用 `params` 渲染 `command` 模板（`${params.*}` / `${resource.*}` 占位符）；
2. **L2 原子命令直选**：未命中 L1 时，若 `op` 是命令目录中的已知 `kind`，则直接生成 `{kind, target: <步骤资源 id>, params: <步骤参数>}`，`target` 自动绑定当前资源，`duration` / `timeout_s` 由步骤级字段注入，再统一走 `normalize_command()` 校验。

响应 `CompileResponse`：

```json
{
  "valid": true,
  "errors": [],
  "warnings": [],
  "task_id": "scene.franka_cell.pick_a",
  "yaml": "schema: isaacsim-task/v1\nid: scene.franka_cell.pick_a\n...",
  "commands": [
    { "kind": "arm.approach_object", "target": "block_a", "height": 0.05, "duration": 1.0 }
  ],
  "plan": [],
  "inputs": {},
  "session_id": "scene.franka_cell"
}
```

`POST /api/v1/scenes/{scene_id}/instructions/{instruction_id}/run`

请求体 `TaskRunRequest` 的既有字段（`session_id` / `inputs` / `dry_run` / `wait` / `timeout`）。行为：

1. 若请求未显式指定 `session_id`，则按场景当前资源配置刷新派生会话（`config.session_id` 或 `scene.<scene_id>`；`scene.scene_usd` = 场景 USD、`robots`/`objects`/`cameras` 按资源类型映射、`position_hint`/`look_at_hint` 映射到运行时会话位姿）并写入 `state`；若显式指定了不存在的 `session_id` 则报 `unknown_session`。
2. 生成 `ISAACSIM_SERVICE_TASKS_DIR/scene.<scene_id>.<instruction_id>.yaml`（默认 `data/generated/`），刷新 `task_loader` 缓存。
3. 调用既有 `task_runner.start(task_id, request)`，返回 `TaskRun`（沿用 `409 TASK_ALREADY_RUNNING` 等语义）。

编译与运行过程中的错误码：

| code | 含义 |
|---|---|
| `unknown_scene` / `unknown_instruction` / `unknown_resource` | 找不到场景 / 指令 / 引用资源 |
| `op_not_enabled` | L1 业务原子命令存在于资源类型，但未赋能到该 watch 资源 |
| `unknown_op` | 既不是资源类型操作，也不是命令目录中的已知原子命令 `kind` |
| `command_in_use` | 删除 L2 命令时仍被 L1 业务原子命令引用（`409`，`detail.references.l1_ops`），需先解除引用或带 `cascade_ops=true` |
| `command_steps_in_use` | 删除 L2 命令时仍有已保存指令步骤直接/经 L1 引用它（`409`，`detail.references.steps`），需手动调整或带 `cascade_steps=true` |
| `op_steps_in_use` | 删除 L1 业务原子命令时仍有已保存指令步骤引用它（`409`，`detail.references.steps`），需手动调整或带 `cascade_steps=true` |
| `invalid_parameter` / `unresolved_placeholder` | 参数类型或范围非法 / 占位符无法解析 |
| `unknown_session` | 会话配置不存在 |
| 命令目录原始错误码 | `normalize_command()` 校验失败 |

## 6. 配套运行时端点

「执行」「日志」「设置」页直接使用以下运行时端点，无需为场景设计新增：

- 运行历史 / 取消 / 重试 / 日志：`/api/v1/tasks`、`/api/v1/task-runs/{run_id}[/logs|cancel|retry]`；
- 命令作业与目录：`/api/v1/commands/catalog`、`/api/v1/sessions/{id}/commands[/jobs|/queue|/library]`；
- 相机预览：`/api/v1/frames`、`/api/v1/frames/{camera}`、`/api/v1/preview`；
- 结构化日志与进程日志：`/api/v1/log-events`、`/api/v1/logs`、`/sse/v1/logs`；
- 实时事件：`/ws/v1/service?role=ui`。

会话 JSON 仍由服务内部生成并用于启动仿真，但不作为新网页端的编辑对象。

---

## 7. HTTP 端点总览（当前实现）

所有业务端点位于 `/api/v1` 前缀下；下表按代码中的实际路由整理（2026-12）。

| 分组 | 端点 |
|---|---|
| 健康 | `GET /health`（无前缀，零 IO）、`GET /api/v1/health` |
| 资源类型目录 | `GET /resource-types`（资源类型与 L1 业务原子命令定义） |
| 场景 | `GET /scenes`、`GET /scenes/{id}`、`PUT /scenes/{id}`、`DELETE /scenes/{id}`、`GET /scenes/{id}/export`、`PUT /scenes/{id}/import` |
| 场景配置 | `PUT /scenes/{id}/resources`（watch 资源与赋能）、`PUT /scenes/{id}/instructions`（操作指令整体保存）、`POST /scenes/{id}/session`（派生/同步运行时会话） |
| 指令编译运行 | `POST /scenes/{id}/instructions/{instruction_id}/compile`（支持临时指令体，不落盘）、`POST /scenes/{id}/instructions/{instruction_id}/run` |
| 集成中心 | `GET/POST /atomic-commands`、`GET/PATCH/DELETE /atomic-commands/{kind}`、`GET /atomic-commands/{kind}/references`、`POST /atomic-commands/sync-builtin`、`GET /atomic-commands/{kind}/node-template`；`GET/PATCH/DELETE /resource-types/{type_id}/ops/{op_id}`（含 `.../references`）；`GET/PUT /node-types/group`、`GET/POST /node-types`、`GET/PUT/DELETE /node-types/{uuid}`；`GET/PUT /robot-resource-definition`、`GET/POST /robot-resources`、`GET /robot-resources/scene-options`、`GET /robot-resources/sync-preview`、`POST /robot-resources/sync-from-scene`、`GET/PUT/DELETE /robot-resources/{uuid}`；`POST /integrations/generate`、`GET /integrations/preview/{target}`、`POST /integrations/export-configs`、`GET /integrations/{atomic-commands,resource-types,node-types,robot-resources}.yaml` |
| 运行时设置 | `GET/PUT /runtime-settings`、`POST /runtime-settings/reset`、`POST /runtime-settings/check-path`（响应额外含 `project_root`，仅供前端路径脱敏匹配） |
| 会话 | `GET /sessions`、`GET /sessions/{id}`、`PUT /config`、`DELETE /sessions/{id}` |
| USD 浏览 | `GET /usd/tree`、`GET /browse`、`GET /browse/tree` |
| 配置文件 | `GET /configs`、`GET /configs/{name}`（读取 `ISAACSIM_SERVICE_CONFIG_DIR` 下的导出 YAML；前端已无入口，保留给外部编排系统） |
| 生命周期 | `POST /runtime/start`、`POST /runtime/reload`、`POST /runtime/stop`、`GET /runtime/status`（start/reload 请求体可带 `launch_mode: "gui" \| "headless"`）、`GET /status`（含当前 `launch_mode`） |
| 实时控制（兼容入口） | `POST /runtime/command`（`plan_arm` / `move_object` / `drop_object` / `set_gripper` 等旧载荷）、`GET /runtime/command`（旧 Kit 轮询）、`POST /isaacsim/control_world` |
| 原子命令/作业 | `GET /commands/catalog`、`POST /sessions/{id}/commands`、`GET /sessions/{id}/commands/{jobs,queue,library}`、`GET /commands/jobs/{job_id}`、`POST /commands/jobs/{job_id}/{cancel,report}` |
| 任务与运行 | `GET /tasks`、`GET /tasks/{task_id}`、`POST /tasks/validate`、`POST /tasks/{task_id}/run`、`GET /tasks/{task_id}/runs`、`GET /task-runs/{run_id}`、`GET /task-runs/{run_id}/logs`、`POST /task-runs/{run_id}/{cancel,retry}` |
| 编排统一入口 | `POST /orchestrator/execute`（见第 9 节） |
| 资产 | `GET /assets`、`GET/POST /runtime/assets` |
| 相机/预览 | `POST /frames`、`GET /frames`（含 `webrtc` 播放信息与 `preview` 帧率）、`GET /frames/{camera}`、`GET/PUT /preview`（帧率 1–120，默认 30） |
| Live 心跳 | `POST/DELETE /runtime/heartbeat`、`GET /live/sessions` |
| 日志 | `GET /logs`（进程日志）、`GET /log-events`（结构化事件，支持 `session_id` / `level` / `source` / `job_id` / `task_run_id` / `q` 等过滤与分页） |

## 8. 实时通道

### 8.1 WebSocket：`/ws/v1/service?role=ui|kit&session_id=`

统一信封：`{type, session_id, request_id, ts, payload}`。

- UI → 服务：`ping`、`command.request`、`world.control`。
- Kit → 服务：`heartbeat`、`heartbeat.off`、`telemetry.frame`、`telemetry.assets`。
- 服务 → 订阅者：`status`、`assets`、`frames`、`commands`、`tasks`、`live`、`preview`、`log` 等事件；`preview` 主题携带 `{session_id, fps}`，Kit 连入时立即下发当前帧率。
- 控制命令的执行入口始终是服务端作业队列，WS 事件只做通知，避免重复执行。
- Kit 侧 `role=kit` 连接建立后，服务端经 WS 下发命令作业（`command.dispatch`），Kit 以 `command.ack` / `command.report` 回报 `accepted/started/progress/completed/failed/canceled`；未升级的旧 Kit 仍走 `GET /api/v1/runtime/command` 轮询并 `POST /api/v1/commands/jobs/{id}/report` 回报（超时无回报时作业提示 `kit_version_unsupported`）。

### 8.2 SSE

- `GET /sse/v1/logs?session_id=`：进程日志尾随。
- `GET /sse/v1/state?session_id=`：状态 / 资产 / 帧等实时事件流。

> 旧版文档中的 `/sse/v1/tasks` 已不存在；任务与步骤事件统一经 WS 的 `tasks` 主题与 `GET /task-runs/{run_id}/logs` 获取。

## 9. 原子命令、任务系统与编排入口

### 9.1 原子命令目录与作业队列

`GET /api/v1/commands/catalog` 返回 22 个内置原语（机械臂 `arm.move_pose`/`arm.move_joints`/`arm.move_by`/`arm.approach_object`/`arm.home`/`arm.stop`/`arm.set_gripper`、夹爪、物体 `object.move`/`object.move_by`/`object.drop`/`object.reset_pose`/`object.get_pose`、查询 `robot.get_state`/`scene.get_state`、相机 `camera.capture`/`camera.configure`/`sensor.read`、世界 `world.pause`/`world.resume`/`world.step`/`world.reset`/`world.load_scene` 等；历史别名已收敛为正式 kind）。其中 `arm.move_by`、`arm.approach_object`、`object.move_by` 为相对运动原语，支撑「末端上移 10cm」「到达物体上方 5cm」「方块左移 10cm」等 L1 业务原子命令。

每条命令统一进入作业队列，具备 `job_id`、状态机（`queued/dispatched/running/succeeded/failed/canceled/timed_out`）、进度、结果、错误与超时；支持 `idempotency_key` 幂等提交、取消（`INTERRUPT_KINDS` 可中断当前作业）以及只读/控制类命令并发策略。

命令定义中的字段分两层：`fields`（合并中文文档后为 `field_docs`）是与 `kind` / `target` 同级的**顶层字段**；`param_fields`（种子 YAML 键为 `params`，文档键为 `param_docs`）是命令 JSON 的 `params` 对象内的**参数字段**。`required` 只约束顶层字段，`params` 内字段由 `normalize_command` 的 kind 特化校验与 L1 op 的业务参数声明负责；L1 业务参数（`resource-types` 的 op `params`）经 `command` 模板 `${params.xxx}` 渲染后可落入任意一层。两层定位、设计动机与 `ee_up` / `ee_above_object` 端到端示例见 [03-原子操作与指令编排.md §1.5](./03-原子操作与指令编排.md#15-字段中文语义模型顶层字段参数字段与业务参数)。

### 9.2 任务系统

不再手工编写 `tasks/**/*.yaml`。网页「指令」页把原子操作组合为命名操作指令并编译成最小化的 `isaacsim-task/v1` 任务（仅 `schema/id/name/session/steps[{id,name,use}]`），写入 `ISAACSIM_SERVICE_TASKS_DIR`（默认 `data/generated/`）。任务引擎支持 `dry_run`、同步/异步运行、取消、从指定步骤重跑（`POST /task-runs/{id}/retry`）、历史与日志查询；运行快照落盘 `data/task_runs/<run_id>.json`。随仓库示例为 `scenes/franka_cell.usda` + 包内种子 `seeds/scenes/seeds/franka_cell.yaml`（首次启动导入 SQLite）。

### 9.3 编排统一入口

`POST /api/v1/orchestrator/execute` 供外部任务编排系统同步调用：

- 传 `task_id` 执行任务（`inputs`、`params` 或请求顶层字段作为任务输入）；
- 或传 `session_id` + `command_id` / `kind` / `command` 提交原子命令；
- `wait` 默认 `true`；返回 `{success, accepted, mode, status, job_id|task_run_id, result, error, error_code, message}`；
- `wait=false` 立即返回 `accepted=true` 与句柄；等待超时返回 `success=false, error_code="execute_timeout"`。

`configs/node-types.isaacsim.yaml` 由集成中心导出，提供 `ISAACSIM_RUN_TASK`（指向 `/orchestrator/execute`）、`ISAACSIM_EXECUTE_COMMAND`、`ISAACSIM_JOINT_MOVE`、`ISAACSIM_GET_STATE` 及 `ISAACSIM_PICK/PLACE/SET_GRIPPER` 等投影节点类型。
