<h1 align="center">Isaac Sim Playgroud Service</h1>

<p align="center">独立部署的 Isaac Sim 仿真服务：FastAPI 提供 REST 控制、WebSocket/SSE 实时通道与内建网页端，覆盖「USD 场景管理 → watch 资源与原子操作赋能 → 指令编排编译 → 仿真执行与相机预览」全流程。</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.2.0-blue" alt="version">
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-3776AB" alt="python">
  <img src="https://img.shields.io/badge/node-%5E22.18%20%7C%7C%20%3E%3D24.12-339933" alt="node">
  <img src="https://img.shields.io/badge/Vue-3.5-4FC08D" alt="vue">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="fastapi">
  <img src="https://img.shields.io/badge/Isaac%20Sim-6.2-76B900" alt="isaacsim">
  <img src="https://img.shields.io/badge/platform-Windows%20%2F%20Linux-lightgrey" alt="platform">
  <img src="https://img.shields.io/badge/license-Proprietary-red" alt="license">
</p>

服务与任务编排系统完全解耦，可部署在不同主机：前端只通过 HTTP/WS 访问；服务既可以托管拉起 Isaac Sim，也可以发现手动启动的外部会话。

### 界面预览

<p align="center"><img src="docs/assets/dashboard.jpg" alt="仪表盘" height="300"></p>
<p align="center"><b>仪表盘</b><br/>汇总服务健康、Isaac Sim 在线会话、场景·任务·作业 KPI、实时通道状态与快捷入口。</p>

<p align="center"><img src="docs/assets/execute.jpg" alt="执行页" height="300"></p>
<p align="center"><b>执行页</b><br/>16:10 相机横条 + 三列（任务列表 / 命令作业 / 当前运行），悬停任务行点绿色播放键即运行。</p>

<p align="center"><img src="docs/assets/integrations.jpg" alt="集成中心" height="300"></p>
<p align="center"><b>集成中心</b><br/>原子命令 / 资源类型 / 节点类型 / 机器人资源的两层表格编辑、引用检查与 YAML 导出。</p>

<p align="center"><img src="docs/assets/scenes.jpg" alt="场景页" height="300"></p>
<p align="center"><b>场景页</b><br/>USD Prim 树勾选 watch 资源并指定类型，支持上传 / 导入 / 导出 YAML。</p>

<p align="center"><img src="docs/assets/dialog-command-edit.jpg" alt="命令编辑对话框" height="300"></p>
<p align="center"><b>命令编辑对话框</b><br/>双击表格行弹出的字段定义编辑器：顶层/参数字段增删、类型与必填配置，实时回填引用关系。</p>

<p align="center"><img src="docs/assets/dialog-logs.jpg" alt="日志抽屉" height="300"></p>
<p align="center"><b>日志抽屉</b><br/>结构化日志 / 进程日志双视图，支持级别、来源、作业·运行 ID 过滤与 SSE 实时滚动。</p>

<p align="center"><img src="docs/assets/dialog-yaml-preview.jpg" alt="YAML 导出预览" height="300"></p>
<p align="center"><b>生成预览 · 导出 YAML</b><br/>节点类型 1:1 投影成表，统一走 POST /api/v1/orchestrator/execute，支持复制 / 下载 / 全量导出 configs。</p>

<p align="center"><img src="docs/assets/dialog-task-menu.jpg" alt="任务运行菜单" height="300"></p>
<p align="center"><b>任务运行菜单</b><br/>执行页任务行右键弹出运行菜单；悬停行内绿色播放键亦可一键启动当前任务。</p>

## 功能特性

- **场景即 USD**：`scenes/*.usd(a|c|z)` 一个文件即完整工位（机械臂、物体、相机、锚点）；USD 只读，watch 资源与配置存 SQLite，支持 YAML 导入/导出与一键清除。
- **两层命令模型**：资源类型上的 L1 业务原子命令（如「末端上移 10cm」）映射到 22 个 L2 原子命令 kind；集成中心支持命令、资源类型、节点类型、机器人资源的编辑、引用检查与 YAML 双向同步。
- **指令编排与编译**：把原子操作组合为命名操作指令，编译为最小化的 `isaacsim-task/v1` 任务 YAML，支持 dry-run、同步/异步运行、取消、从指定步骤重跑。
- **可靠作业队列**：每条命令有 `job_id`、状态机、进度、超时、幂等键与取消；Kit 扩展经 WebSocket 接收作业并回报，旧轮询方式兼容。
- **实时相机预览**：默认 WebRTC（MediaMTX + ffmpeg + WHEP，15–120 fps），缺失组件或跨主机受限场景自动回退 JPEG 帧预览；附分辨率/帧率/码率/延迟/丢包统计。
- **内建 Vue 3 网页端**：六个 hash 路由页面（含仪表盘）+ 全局日志抽屉，响应式布局、浅/深/跟随系统主题，YAML/JSON 代码块带语法高亮与一键复制，构建产物由 FastAPI 直接托管，无需独立 Web 服务器。
- **开放集成**：`POST /api/v1/orchestrator/execute` 统一编排入口，导出的 `node-types.isaacsim.yaml` 可直接被外部编排系统导入。

## 架构概览

```mermaid
flowchart LR
    subgraph Client["浏览器"]
        UI["内建网页端 Vue 3 + TS<br/>场景 / 指令 / 集成 / 执行 / 设置"]
    end
    subgraph Service["FastAPI 服务 :18100"]
        API["REST /api/v1"]
        RT["实时通道<br/>WS /ws/v1 · SSE /sse/v1"]
        ENGINE["场景/指令编译 · 命令作业 · 任务引擎"]
        DB[("SQLite<br/>data/playgroud.db")]
    end
    subgraph Sim["Isaac Sim 主机（可同机 / 跨主机）"]
        KIT["isaacsim.playgroud 扩展<br/>心跳 · 推帧 · 作业执行与回报"]
        MM["MediaMTX + ffmpeg<br/>WebRTC/WHEP :8889"]
    end

    UI --> API
    UI -->|"订阅事件 / 提交指令"| RT
    RT -->|"状态与日志推送"| UI
    API --> ENGINE --> DB
    ENGINE -->|"事件广播 / 作业下发"| RT
    RT -->|"作业 dispatch"| KIT
    KIT -->|"心跳 / 遥测帧 / 作业回报"| RT
    KIT --> MM -->|"WHEP 视频流"| UI
```

## 首次使用指南（新用户先读这一节）

从零跑通只需三步：**装 Isaac Sim → 装 ffmpeg → 启动服务（前端已带构建产物，免构建）**。若只想浏览网页端与配置、暂不做真实仿真，可跳过 Isaac Sim 与 ffmpeg 直接启动服务。

### ① 下载安装 Isaac Sim 6.2

1. 从 NVIDIA 官网下载 **Isaac Sim 6.2 standalone（Windows 或 Linux）**：<https://docs.isaacsim.omniverse.nvidia.com/> ，解压到任意目录。
2. 本服务内置了**默认安装路径**，请核对是否与你的实际路径一致：

   | 系统 | 默认 `ISAAC_SIM_ROOT` |
   |---|---|
   | Windows | `D:\wk\dev\nv\isaac-sim-standalone-6.2.0-windows-x86_64` |
   | Linux | `/home/dell/data/nv/isaac-sim-standalone-6.2.0-linux-x86_64` |

   > **路径不一致时必须手动修改**：该默认值是开发机路径。若你的安装位置不同，运行前设置环境变量 `ISAAC_SIM_ROOT` 指向含 `isaac-sim.bat`（Windows）/ `isaac-sim.sh`（Linux）的目录：

   ```powershell
   # Windows（PowerShell，临时生效；写进系统环境变量可永久）
   $env:ISAAC_SIM_ROOT = "D:\你的路径\isaac-sim-standalone-6.2.0-windows-x86_64"
   ```

   ```bash
   # Linux（写进 ~/.bashrc 可永久）
   export ISAAC_SIM_ROOT="/opt/nvidia/isaac-sim-standalone-6.2.0-linux-x86_64"
   ```

3. 快速验证路径是否正确：确认该目录下能找到启动器 `isaac-sim.bat` / `isaac-sim.sh`，且根目录存在 `VERSION` 文件（服务用它读取版本号）。

### ② 安装 ffmpeg（用于 WebRTC 相机推流）

- 从 <https://ffmpeg.org/download.html> 下载任意较新版本，解压后把 `ffmpeg(.exe)` 所在目录加入系统 `PATH`。
- **未装也能跑**：服务会自动回退为 JPEG 帧预览，只是相机流畅度下降；装了才能获得 15–120 fps 的 WebRTC 实时预览。
- 若 `ffmpeg` 不在 PATH，可用环境变量 `ISAACSIM_FFMPEG_BIN` 指定其绝对路径（如 `C:\tools\ffmpeg\bin\ffmpeg.exe`）。

### ③ 启动服务（前端已内置，免构建）

> 仓库**已自带前端构建产物**（`src/isaacsim_playgroud_service/web/`），新用户无需安装 Node.js 即可直接使用网页端。只有在你要**修改前端源码**时，才需要按文末「前端开发」一节构建。

Windows：

```powershell
cd isaacsim_playgroud
.\run.ps1        # 首次会自动用 uv 同步依赖到 .venv
```

Linux：

```bash
cd isaacsim_playgroud
./run.sh
```

启动后打开 <http://127.0.0.1:18100> 即可。下方「快速开始」给出启动、准备场景、拉起仿真的完整细节。

---

## 快速开始

### 环境要求

| 组件 | 要求 | 何时需要 |
|---|---|---|
| Python | ≥ 3.10（推荐 [uv](https://docs.astral.sh/uv/)） | 运行服务；`run.ps1` 在 `.venv` 缺失且有 uv 时自动 `uv sync --group dev` |
| 操作系统 | Windows 10/11（PowerShell 5.1+）或 Linux | 提供 `run.ps1`/`run.bat` 与 `run.sh` |
| Node.js | `^22.18.0 \|\| >=24.12.0` + pnpm（npm 亦可） | 仅从 `web/` 源码构建前端时；仓库已带构建产物 |
| Isaac Sim | 6.2 standalone | 需要真实仿真、相机推流与命令执行时；仅浏览配置与 UI 可不装 |
| ffmpeg | 任意较新版本 | WebRTC 推流需要；缺失自动回退 JPEG 预览 |

### 1. 启动服务

Windows：

```powershell
cd isaacsim_playgroud
.\run.ps1        # 或执行 run.bat
```

Linux：

```bash
cd isaacsim_playgroud
./run.sh
```

启动后打开 <http://127.0.0.1:18100>，健康检查 `curl http://127.0.0.1:18100/health`，交互式 API 文档见 <http://127.0.0.1:18100/docs>。

> 脚本默认监听 `0.0.0.0:18100`（便于局域网/跨主机访问）；直接用 `python -m isaacsim_playgroud_service.main` 启动时模块默认 `127.0.0.1:18100`，可用 `--host`/`--port` 或环境变量覆盖。

### 2. 准备场景

仓库自带两个示例工位，首次启动自动把包内种子 `src/isaacsim_playgroud_service/seeds/scenes/seeds/` 下的 YAML 导入 SQLite（新场景 id 仅在不存在时播种，不会覆盖已有库）：

- [scenes/franka_cell.usda](scenes/franka_cell.usda)：基础抓放工位（Franka、方块 A/B、相机与目标锚点），种子 `franka_cell.yaml` 含 9 步叠放指令。
- [scenes/franka_challenge.usda](scenes/franka_challenge.usda)：物理挑战工位，新增 PhysicsScene、地面碰撞体与方块的 Collision/RigidBody/Mass API（碰撞、自由落体、摩擦材质）；种子 `franka_challenge.yaml` 除基础流程外，含 21 步挑战指令 `challenge_slip_realign`——运输途中夹爪快速松开再闭合使方块滑落（Kit 层 `slip` 参数 + 随机水平速度），按实际落点重新夹取，叠放时注入最大 3cm 随机 XY 偏移（`random_offset_xy`）造成未对齐，再二次夹取对准完成叠放。

在网页「场景」页选中对应场景即可查看。

### 3. 启动仿真

- **托管方式**：网页「执行」页选择启动模式（无头 / GUI，默认无头）后点「启动仿真」，或 `POST /api/v1/runtime/start`（请求体 `{"launch_mode": "gui"|"headless"}`）。
- **外部方式**：手动启动 Isaac Sim 并加载 `isaacsim.playgroud` 扩展，扩展会自动注册心跳：

```powershell
# Windows 一键脚本（去掉 -Headless 即带 GUI 窗口）
.\start-isaacsim.ps1 -SessionId cell-a -Headless
```

```bash
# Linux 手动等价命令
export ISAACSIM_SESSION_ID=cell-a
export ISAACSIM_SERVICE_URL=http://127.0.0.1:18100
<ISAAC_SIM_ROOT>/isaac-sim.sh --no-window \
  --ext-folder "$PWD/src/isaacsim_playgroud_service/kitside/exts" \
  --enable isaacsim.playgroud
```

完整的外部会话参数、跨主机部署与 WebRTC 排障见 [docs/08-部署运维手册.md](docs/08-部署运维手册.md)。

## 使用流程

```mermaid
flowchart LR
    A["1. 放入 USD 场景<br/>scenes/*.usda"] --> B["2. 场景页选 Prim<br/>勾选 watch 资源并赋能操作"]
    B --> C["3. 指令页组合步骤<br/>编译为 isaacsim-task/v1"]
    C --> D["4. 执行页启动仿真<br/>作业/任务运行 + 相机预览"]
```

网页端为 hash 路由，共六个页面 + 全局日志抽屉（`/` 默认重定向到仪表盘）：

| 路由 | 页面 | 主要能力 |
|---|---|---|
| `#/dashboard` | 仪表盘 | 服务健康、Kit 在线会话（心跳租约）、场景/任务/作业 KPI、最近任务与作业、实时通道状态、快捷入口，3 秒自动刷新 |
| `#/scenes` | 场景 | USD Prim 树（默认展开第一层级、搜索自动展开）、watch 资源勾选与详情、类型赋能、YAML 导入/导出/清除配置 |
| `#/instructions` | 指令 | 命名操作指令的步骤编排、参数表单、排序、编译预览（高亮可复制的任务 YAML + 底层原子命令）、一键运行 |
| `#/integrations` | 集成 | 原子命令 / 资源类型与 L1 操作 / 节点类型 / 机器人资源定义的表格编辑、引用检查、YAML 高亮预览导出 |
| `#/execute` | 执行 | 仿真生命周期（启动后等待 Kit 心跳就绪才解锁并 toast 提示、重载/停止、无头/GUI）、**重置场景**（不重启进程/不重载 USD，Kit 侧 timeline stop→复位→play）、当前运行/任务/作业面板、相机 WebRTC/JPEG 预览与帧率切换 |
| `#/settings` | 设置 | 服务与实时通道状态指标、路径脱敏展示、运行时配置修改与连通性检查、资源类型 JSON 高亮浏览与复制 |
| 抽屉 | 日志 | 按 `~` 或点击状态栏「日志」弹出，`Esc` 关闭；结构化事件过滤分页 + 进程日志 SSE 尾随下载 |

侧栏可折叠为图标栏（偏好持久化），窄屏自动变为顶部横向导航；主题键 `isaacsim-playgroud-theme`，支持浅色/深色/跟随系统。页面详细设计见 [docs/05-网页端设计.md](docs/05-网页端设计.md)。

## 常用配置

完整环境变量表（服务/存储/Kit/WebRTC 共 30 余项）见 [docs/08 §4 环境变量参考](docs/08-部署运维手册.md#4-环境变量参考)。最常用的几项：

| 变量 | 默认 | 说明 |
|---|---|---|
| `ISAACSIM_SERVICE_HOST` / `_PORT` | 脚本 `0.0.0.0` / 模块 `127.0.0.1`；端口 `18100` | 监听地址与端口 |
| `ISAAC_SIM_ROOT` | Isaac Sim 6.2 standalone 安装路径 | `isaac-sim.bat` / `isaac-sim.sh` 所在目录 |
| `ISAACSIM_SERVICE_SCENES_DIR` / `_DB` | `scenes/` / `data/playgroud.db` | USD 场景目录与 SQLite 权威库 |
| `ISAACSIM_SESSION_ID` / `ISAACSIM_SERVICE_URL` | 空 / `http://127.0.0.1:18100` | 外部 Isaac Sim 会话注册 |
| `ISAACSIM_WEBRTC_ENABLED` | `1` | 设为 `0` 强制使用 JPEG 预览 |
| `ISAACSIM_WEBRTC_PUBLIC_HOST` | 跟随浏览器主机 | 跨主机时指定浏览器访问 WHEP 的主机 |
| `ISAACSIM_FFMPEG_BIN` | `PATH` 中的 `ffmpeg` | WebRTC H.264 编码所需 |

## API 与实时通道

所有业务端点位于 `/api/v1` 前缀，完整端点总览、请求模型与错误码见 [docs/04-API契约.md](docs/04-API契约.md)：

- 场景与资源：`/scenes`、`/resource-types`、场景导入导出、watch 资源与指令保存、指令编译/运行。
- 集成中心：`/atomic-commands`、`/resource-types/...`、`/node-types`、`/robot-resources`、`/integrations/*`。
- 运行与任务：`/runtime/{start,reload,stop,status}`、`/commands/*`、`/tasks/*`、`/task-runs/*`、`/orchestrator/execute`。
- 相机与日志：`/frames`、`/preview`、`/log-events`、`/logs`、`/assets`、`/browse/tree`、`/usd/tree`。
- 实时通道：WebSocket `/ws/v1/service?role=ui|kit`（作业下发、心跳、帧、任务/日志事件）；SSE `/sse/v1/logs` 与 `/sse/v1/state`。

## 前端开发

```bash
cd web
pnpm install        # 也可使用 npm install
pnpm dev            # Vite 开发服务器 http://127.0.0.1:18110，代理 /api /ws /sse /health → 18100
pnpm type-check     # vue-tsc 类型检查
pnpm lint           # oxlint + eslint
pnpm test:unit      # Vitest：4 个 spec / 26 个用例（highlight、taskInputs、commandForm、format）
pnpm build          # 类型检查 + 构建，固定产物 index.html/app.js/app.css 输出到 ../src/isaacsim_playgroud_service/web
```

提交前建议依次通过 `pnpm type-check && pnpm lint && pnpm test:unit && pnpm build` 四道门禁。

## 测试

- **前端**：Vitest 单元测试 26 例（见上）。
- **后端**：当前以 HTTP 契约验证清单与手工冒烟为准（含场景/资源/指令、作业任务、WS/SSE、静态资源），步骤见 [docs/06-测试与迁移.md](docs/06-测试与迁移.md)。

## 文档导航

| 文档 | 内容 |
|---|---|
| [docs/README.md](docs/README.md) | 文档索引与术语速查 |
| [01-总体方案.md](docs/01-总体方案.md) | 设计目标、概念分层、系统架构、与既有模块的关系 |
| [02-场景与资源模型.md](docs/02-场景与资源模型.md) | USD 解析、watch 资源、SQLite + YAML 持久化、资源类型 |
| [03-原子操作与指令编排.md](docs/03-原子操作与指令编排.md) | L1/L2 命令、参数绑定、指令组合与任务编译 |
| [04-API契约.md](docs/04-API契约.md) | 端点总览、WS/SSE、作业/任务/编排入口、错误码 |
| [05-网页端设计.md](docs/05-网页端设计.md) | 六个页面交互、状态管理、构建与静态检查 |
| [06-测试与迁移.md](docs/06-测试与迁移.md) | 验证清单、SQLite 表结构、种子自愈、上线与回滚 |
| [07-命令体系关系全景.md](docs/07-命令体系关系全景.md) | 两层命令映射、存储/产物/链路总表与排查速查 |
| [08-部署运维手册.md](docs/08-部署运维手册.md) | 环境变量全表、Isaac Sim 接入、WebRTC 管线、四个导出 YAML 的任务编排系统接入指南、目录与排障 |

## 目录结构

```text
isaacsim_playgroud/
├── run.sh / run.ps1 / run.bat     # 服务启动脚本（默认 0.0.0.0:18100）
├── start-isaacsim.ps1             # Windows 外部 Isaac Sim 会话启动器
├── pyproject.toml / uv.lock       # Python 包定义与依赖（src 布局）
├── readme.md                      # 本文件
├── docs/                          # 设计、API、测试、运维文档
├── scenes/                        # USD 场景（franka_cell.usda 示例，只读输入）
├── configs/                       # 集成配置导出物（命令/资源类型/节点类型/机器人资源 YAML，生成物）
├── runtime/mediamtx/              # MediaMTX 可执行文件（按需启用 WebRTC）
├── data/                          # 运行时数据：SQLite、设置 JSON、generated/、task_runs/、sessions/、logs/、mediamtx/
├── web/                           # 前端源码（Vue 3 + TS + Vite + Pinia）
└── src/isaacsim_playgroud_service/
    ├── main.py / config.py        # 应用工厂、静态托管、引擎 tick、环境变量默认值
    ├── api/                       # routes / scenes / integrations / runtime_settings / ws / sse
    ├── domain/                    # commands / tasks / integrations / store / db / usd_tree / webrtc ...
    ├── seeds/                     # 包内种子（原子命令、资源类型、机器人资源、场景 YAML）
    ├── kitside/exts/isaacsim.playgroud/   # Kit 扩展：会话装配/推帧/WS/作业执行回报
    └── web/                       # 前端构建产物（勿手改）
```

## 常见问题

- **端口被占用或想改端口**：设置 `ISAACSIM_SERVICE_PORT`（前端开发服务器读 `ISAACSIM_WEB_PORT`）；MediaMTX 端口用 `ISAACSIM_WEBRTC_RTSP_PORT/WEB_PORT/UDP_PORT`。
- **网页能打开但显示服务离线**：确认后端进程与 `18100` 端口；跨主机访问需 `ISAACSIM_SERVICE_HOST=0.0.0.0` 并放行防火墙，反向代理需支持 WebSocket 升级与 SSE 长连接。
- **相机没有 WebRTC 画面**：检查 `runtime/mediamtx/mediamtx(.exe)` 与 `ffmpeg` 是否存在、`ISAACSIM_WEBRTC_ENABLED` 是否为 `1`、`data/mediamtx/` 日志；跨主机还需放行 TCP `8889` 与 UDP `8189`，详见 [docs/08 §5](docs/08-部署运维手册.md#5-相机预览管线与降级)。
- **Isaac Sim 启动失败/找不到安装**：设置 `ISAAC_SIM_ROOT` 指向含 `isaac-sim.bat`/`isaac-sim.sh` 的 6.2 安装目录；外部会话确认已设置 `ISAACSIM_SESSION_ID`。
- **网页行为与文档不一致**：浏览器强制刷新（Ctrl+Shift+R）；若自行构建过前端，重新执行 `pnpm build` 并确认 `src/isaacsim_playgroud_service/web/app.js` 时间戳已更新。
- **配置想恢复初始状态**：场景页可单独「清除配置」；设置页可重置运行时覆盖项；服务启动时会从包内 `seeds/` 自愈并重新导出 `configs/`（覆盖前保留 `*.bak`）。

更多排障条目见 [docs/08 §9 故障排查](docs/08-部署运维手册.md#9-故障排查)。
