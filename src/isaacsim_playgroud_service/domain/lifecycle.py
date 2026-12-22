"""Isaac Sim 进程生命周期管理（纯 REST/WS，无 ROS2）。"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from fastapi import HTTPException

from .models import OperationStatus, SessionConfig
from .store import _process_log_path, _write_log_marker, state
from ..config import (
    is_windows,
    isaac_root,
    service_port,
    webrtc_enabled,
    webrtc_fps_default,
    webrtc_rtsp_url,
)


def _isaac_launch_command(cfg: SessionConfig, generated_dir: str) -> list[str]:
    """构造 Isaac Sim 启动命令；只启用会话扩展，不依赖 ROS2。"""
    root = Path(isaac_root())
    if is_windows():
        # .bat 需经 cmd.exe 才能稳定执行；停止时用 taskkill /T 结束整棵进程树。
        launcher = root / "isaac-sim.bat"
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(launcher)]
    else:
        cmd = [str(root / "isaac-sim.sh")]
    if cfg.launch_mode == "headless":
        cmd.append("--no-window")
    cmd += ["--ext-folder", str(Path(__file__).resolve().parents[1] / "kitside" / "exts"), "--enable", "isaacsim.playgroud"]
    # 中文字体：carb 只在启动时读取一次，缺省会烘焙成方框；文件存在才追加。
    data_dir = Path(__file__).resolve().parents[1] / "kitside" / "exts" / "isaacsim.playgroud" / "data"
    font_path = data_dir / "pnp_font.ttf"
    glyph_path = data_dir / "cjk_glyphs.txt"
    if font_path.is_file():
        cmd.append(f"--/app/font/customFontPath={font_path}")
    if glyph_path.is_file():
        cmd.append(f"--/app/font/customRegionFiles=[{glyph_path}]")
    if generated_dir:
        cmd += ["--/isaacsim/session/generated_dir", generated_dir]
    return cmd


def terminate_process(proc: subprocess.Popen[bytes], timeout: float = 10.0) -> None:
    """停止 Isaac Sim 子进程；Windows 下连同 cmd 派生的 kit 进程树一起结束。"""
    if is_windows():
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# REST 端点
# ---------------------------------------------------------------------------


def _launch_runtime(
    cfg: SessionConfig,
    session_id: str,
    generated_dir: str,
    *,
    launch_mode: str | None = None,
) -> OperationStatus:
    """启动或重启 Isaac Sim 进程（复用启动/重新加载逻辑）。"""
    rt = state.runtime(session_id)
    with state._lock:
        if rt.process is not None and rt.process.poll() is None:
            return OperationStatus(session_id=session_id, running=True, pid=rt.process.pid, phase=rt.phase, message="已在运行")
        env = os.environ.copy()
        # Kit 扩展据此把相机帧回报本服务；未启动推帧器时预览只显示占位。
        env["ISAACSIM_SESSION_ID"] = session_id
        env["ISAACSIM_LIVE_MODE"] = "managed"
        service_url = env.get("ISAACSIM_SERVICE_URL")
        if not service_url:
            service_url = f"http://127.0.0.1:{service_port()}"
        env["ISAACSIM_SERVICE_URL"] = service_url.rstrip("/")
        # 扩展在 HTTP 不可达时可直接读取会话目录作为回退。
        env["ISAACSIM_SERVICE_SESSIONS_DIR"] = str(state.sessions_dir)
        # Kit 侧按此地址把相机帧经 ffmpeg 推到本服务托管的 MediaMTX；已显式配置时沿用外部值。
        env.setdefault("ISAACSIM_WEBRTC_ENABLED", "1" if webrtc_enabled() else "0")
        env.setdefault("ISAACSIM_WEBRTC_RTSP_URL", webrtc_rtsp_url())
        env.setdefault("ISAACSIM_WEBRTC_FPS", str(webrtc_fps_default()))
        # 跨主机时生成目录属于编排侧，服务主机上并不存在；HTTP 获取配置已足够。
        local_generated = generated_dir if generated_dir and Path(generated_dir).is_dir() else ""
        mode = launch_mode if launch_mode in {"gui", "headless"} else cfg.launch_mode
        launch_cfg = cfg.model_copy(update={"launch_mode": mode})
        cmd = _isaac_launch_command(launch_cfg, local_generated)
        log_path = _process_log_path(session_id)
        try:
            # 每次启动追加分隔标记，stdout/stderr 合并写入同一文件；父进程句柄可立即关闭。
            log_path.parent.mkdir(parents=True, exist_ok=True)
            _write_log_marker(log_path, "start")
            with log_path.open("a", encoding="utf-8") as log_file:
                log_file.seek(0, 2)
                rt.process = subprocess.Popen(cmd, env=env, stdout=log_file, stderr=subprocess.STDOUT)
            rt.log_path = log_path
            rt.phase = "starting"
            rt.command = tuple(cmd)
            rt.launch_mode = mode
            rt.message = " ".join(cmd)
            rt.live_assets = []
            rt.assets_reported_at = None
            rt.pending_commands.clear()
            return OperationStatus(session_id=session_id, running=True, pid=rt.process.pid, phase=rt.phase, message=rt.message)
        except OSError as exc:
            rt.phase = "faulted"
            rt.message = str(exc)
            raise HTTPException(status_code=500, detail=f"启动失败: {exc}") from exc



_PHASE_BY_COMMAND = {
    "load_scene": "loading",
    "pause": "paused",
    "resume": "running",
    "step": "stepped",
    "reset": "reset",
}

