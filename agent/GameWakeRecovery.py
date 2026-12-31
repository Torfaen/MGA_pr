import re
import subprocess
import time
from dataclasses import dataclass
from functools import lru_cache

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

from GameMasterCache import GameRunningDuringRepair, prepare_game_master_cache, restore_game_master_cache


_PACKAGE = "com.bandainamcoent.gget_WW"
_STARTUP_GRACE = 15.0


@dataclass
class _WakeProcess:
    seen_foreground: bool = False
    relaunched: bool = False
    missing_since: float | None = None
    next_probe: float = 0.0
    grace_until: float = 0.0


@lru_cache(maxsize=16)
def _wake_process(task_id, device):
    return _WakeProcess()


def _adb_device(controller):
    info = controller.info
    if info.get("type") == "adb" and info.get("adb_path") and info.get("adb_serial"):
        return info["adb_path"], info["adb_serial"]
    return None


def _read_android(device, *command):
    adb, serial = device
    result = subprocess.run(
        [adb, "-s", serial, "shell", *command], capture_output=True, timeout=4, check=True
    )
    return result.stdout.decode("utf-8", "replace")


def _package_process(device):
    names = {line.split()[0] for line in _read_android(device, "ps", "-A", "-o", "ARGS").splitlines()
             if line.strip()}
    if "system_server" not in names:
        raise ValueError("无法验证 Android 进程列表")
    if _PACKAGE in names:
        return "main"
    return "child" if any(name.startswith(_PACKAGE + ":") for name in names) else "absent"


def _game_focused(device):
    activities = _read_android(device, "dumpsys", "activity", "activities")
    focused = [line for line in activities.splitlines()
               if re.match(r"\s*(?:mResumedActivity|topResumedActivity|ResumedActivity)\s*[:=]", line)]
    if not focused:
        windows = _read_android(device, "dumpsys", "window")
        focused = [line for line in windows.splitlines() if line.lstrip().startswith("mCurrentFocus=")]
    return any(re.search(r"\b" + re.escape(_PACKAGE) + "/", line) for line in focused)


def _boosting_target(context, image):
    if image is None:
        return False
    # Refresh the icon before using the three OCR regions relative to that icon.
    icon = context.run_recognition("加速器原生_锚点图标", image)
    if not icon or not icon.hit:
        return False
    row = context.run_recognition("加速器原生_目标游戏已在加速", image)
    return bool(row and row.hit)


@AgentServer.custom_recognition("识别唤醒中已退出的游戏")
class ExitedGameInWake(CustomRecognition):
    def analyze(self, context, argv):
        if argv.task_detail.entry != "开始唤醒":
            return None
        device = _adb_device(context.tasker.controller)
        if not device:
            return None
        state = _wake_process(argv.task_detail.task_id, device)
        now = time.monotonic()
        if now < state.next_probe:
            return None
        state.next_probe = now + 1.0
        try:
            process = _package_process(device)
            if process != "absent":
                state.missing_since = None
                if process == "main" and not state.seen_foreground and _game_focused(device):
                    state.seen_foreground = True
                return None
            if not state.seen_foreground or now < state.grace_until or not _boosting_target(context, argv.image):
                state.missing_since = None
                return None
        except (OSError, ValueError, subprocess.SubprocessError):
            state.missing_since = None
            return None
        if state.missing_since is None:
            state.missing_since = now
            return None
        return (0, 0, 1, 1) if now - state.missing_since >= 1.0 else None


@AgentServer.custom_action("重新拉起唤醒中退出的游戏")
class RelaunchExitedGame(CustomAction):
    def run(self, context, argv):
        controller = context.tasker.controller
        device = _adb_device(controller)
        if not device or argv.task_detail.entry != "开始唤醒":
            return False
        state = _wake_process(argv.task_detail.task_id, device)
        try:
            # Revalidate the UI and process before touching the cache or launching.
            image = controller.post_screencap().wait().get()
            if (not state.seen_foreground or state.missing_since is None
                    or time.monotonic() - state.missing_since < 1.0
                    or not _boosting_target(context, image) or _package_process(device) != "absent"):
                state.missing_since = None
                return True
            if state.relaunched:
                raise RuntimeError("一次重新拉起后游戏进程仍已退出")
            restored = prepare_game_master_cache(*device)
            state.missing_since = None
            latest = controller.post_screencap().wait().get()
            if not _boosting_target(context, latest) or _package_process(device) != "absent":
                return True
            if not context.override_next("游戏唤醒_状态轮询", ["游戏唤醒_恢复后轮询", "游戏唤醒_数据恢复失败"]):
                raise RuntimeError("无法设置重新拉起后的唤醒期限")
            state.relaunched = True
            started = context.run_action("启动游戏执行")
            if not started or not started.success:
                raise RuntimeError("启动游戏动作失败")
            state.grace_until = time.monotonic() + _STARTUP_GRACE
            print(f"[游戏唤醒] 游戏进程已退出，确认目标仍在加速。当前清单新增 "
                  f"{restored or 0} 个表文件，已重新拉起一次", flush=True)
            return True
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [游戏唤醒] 退出恢复失败：{exc}，停止后续任务", flush=True)
            context.tasker.post_stop()
            return False


@AgentServer.custom_action("停止未登录的任务队列")
class AbortOnLoginFailure(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        print(f"MGA_TASK_FAILED: [游戏唤醒] {argv.node_name}，请求停止后续任务", flush=True)
        # AUTO-MAS checks tasker.stopping before posting the next task. The
        # host must be able to finish this callback while processing the stop.
        context.tasker.post_stop()
        return False


@AgentServer.custom_action("冷启动前检查主数据缓存")
class GameLaunchPreflight(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            device = _adb_device(context.tasker.controller)
            if device is None:
                print("[启动游戏] 当前控制器没有 ADB 连接信息，跳过缓存预检", flush=True)
                return True
            restored = prepare_game_master_cache(*device)
            if restored is None:
                print("[启动游戏] 游戏已运行或尚未生成主数据清单，跳过缓存预检", flush=True)
            else:
                print(f"[启动游戏] 冷启动缓存预检完成，新增 {restored} 个表文件", flush=True)
        except Exception as exc:
            print(f"[启动游戏] 缓存预检失败，继续由游戏自行启动：{exc}", flush=True)
            return False
        return True


@AgentServer.custom_action("修复游戏主数据缓存")
class GameWakeRecovery(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            controller = context.tasker.controller
            device = _adb_device(controller)
            if device is None:
                raise RuntimeError("当前控制器未提供已连接的 ADB 路径和设备序列号")

            # 只在本次恢复之后限制唤醒轮询次数，其他任务沿用原流程。
            if not context.override_next("游戏唤醒_状态轮询", ["游戏唤醒_恢复后轮询", "游戏唤醒_数据恢复失败"]):
                raise RuntimeError("无法设置恢复后的轮询上限")
            if not controller.post_stop_app("com.bandainamcoent.gget_WW").wait().succeeded:
                raise RuntimeError("停止游戏失败")
            state = _wake_process(argv.task_detail.task_id, device)
            state.seen_foreground = False
            state.missing_since = None
            try:
                restored = restore_game_master_cache(*device)
            except GameRunningDuringRepair:
                if _game_focused(device):
                    raise
                print("[游戏唤醒] 补库期间游戏包在后台重新出现，停止后台进程后重试一次", flush=True)
                _read_android(device, "am", "force-stop", "--user", "current", _PACKAGE)
                restored = restore_game_master_cache(*device)
            start_action = context.run_action("启动游戏执行")
            if start_action is None or not start_action.success:
                raise RuntimeError("重新启动游戏失败")
            state.grace_until = time.monotonic() + _STARTUP_GRACE
            print(f"[游戏唤醒] 主数据缓存校验完成，新增 {restored} 个表文件，已重启游戏", flush=True)
            return True
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [游戏唤醒] {exc}", flush=True)
            return False
