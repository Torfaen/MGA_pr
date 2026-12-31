"""Replay a recorded game exit into UU. ADB, the cache and the controller are simulated."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
from maa.agent_client import AgentClient
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "com.bandainamcoent.gget_WW"


def frame(path):
    with Image.open(path) as source:
        return np.asarray(source.convert("RGB").resize((1280, 720)))[:, :, ::-1].copy()


class OfflineUU(CustomController):
    def __init__(self, uu, game=None):
        super().__init__()
        self.uu = uu
        self.game = game
        self.captures = 0
        self.starts = []

    def connect(self): return True
    def request_uuid(self): return "wake-process-offline"
    def get_features(self): return 0
    def screencap(self):
        self.captures += 1
        return self.game if self.game is not None and self.captures <= 3 else self.uu
    def start_app(self, package):
        self.starts.append(package)
        return True


def serve(identifier, game, uu, repeat, graph):
    from maa.agent.agent_server import AgentServer
    from maa.custom_action import CustomAction

    sys.path.insert(0, str(ROOT / "agent"))
    import GameWakeRecovery as wake

    if graph:
        samples = iter(("main", "main"))
        wake._adb_device = lambda controller: ("offline-adb", "offline-id")
        wake._game_focused = lambda device: True
        wake._package_process = lambda device: next(samples, "absent")
        preflight = Mock(return_value=5)
        wake.prepare_game_master_cache = preflight
        assert AgentServer.start_up(identifier)
        AgentServer.join()
        AgentServer.shut_down()
        preflight.assert_called_once_with("offline-adb", "offline-id")
        print("WAKE_PROCESS_CASE_PASSED", flush=True)
        return

    @AgentServer.custom_action("CheckWakeProcess")
    class Check(CustomAction):
        def run(self, context, argv):
            assert argv.task_detail.entry == "开始唤醒"
            clock = SimpleNamespace(now=10.0)
            process = SimpleNamespace(output="", focused=False)

            def read(device, *command):
                assert device == ("offline-adb", "offline-id")
                if command[0] == "ps":
                    if process.output == "error":
                        raise OSError("simulated disconnected device")
                    return "ARGS\nsystem_server\n" + process.output
                assert command[:2] == ("dumpsys", "activity")
                name = PACKAGE if process.focused else "com.netease.uu"
                return f"topResumedActivity=ActivityRecord{{0 u0 {name}/.Main t1}}"

            recognition = wake.ExitedGameInWake()
            def check(image, output, *, elapsed=2):
                clock.now += elapsed
                process.output = output
                return recognition.analyze(context, SimpleNamespace(task_detail=argv.task_detail, image=image))

            game_image, uu_image = frame(game), frame(uu)
            without_name = uu_image.copy()
            without_name[183:227, 335:665] = 255
            without_status = uu_image.copy()
            without_status[225:270, 405:605] = 255
            without_timer = uu_image.copy()
            without_timer[180:260, 908:1065] = 255
            preflight = Mock(return_value=5)
            with patch.object(wake, "_adb_device", return_value=("offline-adb", "offline-id")), \
                    patch.object(wake, "_read_android", side_effect=read), \
                    patch.object(wake, "prepare_game_master_cache", preflight), \
                    patch.object(wake, "time", SimpleNamespace(monotonic=lambda: clock.now)):
                assert wake._boosting_target(context, uu_image)
                for negative in (game_image, without_name, without_status, without_timer):
                    assert not wake._boosting_target(context, negative)
                assert not check(uu_image, "") and not check(uu_image, "")
                assert not check(uu_image, PACKAGE)  # Only a background game beforehand.
                assert not check(uu_image, "") and not check(uu_image, "")
                process.focused = True
                assert not check(game_image, PACKAGE)
                for negative in (without_name, without_status, without_timer):
                    assert not check(negative, "") and not check(negative, "")
                assert not check(uu_image, "")
                assert not check(uu_image, PACKAGE + ":worker")
                assert not check(uu_image, "")
                assert not check(uu_image, "error")
                assert not check(uu_image, "")
                assert not check(uu_image, "", elapsed=0.1)
                clock.now += 2
                node = "游戏唤醒_进程退出恢复"
                hit = context.run_recognition(node, uu_image)
                assert hit and hit.hit
                action = wake.RelaunchExitedGame()
                process.output = PACKAGE  # Process reappeared before the action started.
                assert action.run(context, argv) and not preflight.called
                assert not check(uu_image, "") and check(uu_image, "")
                assert action.run(context, argv)
                preflight.assert_called_once_with("offline-adb", "offline-id")
                assert not check(uu_image, "") and not check(uu_image, "")
                if repeat:
                    assert not check(uu_image, "", elapsed=16) and check(uu_image, "")
                    assert not action.run(context, argv)
                else:
                    assert not check(game_image, PACKAGE, elapsed=16)
                preflight.assert_called_once()
            print("WAKE_PROCESS_CASE_PASSED", flush=True)
            return True

    assert AgentServer.start_up(identifier)
    AgentServer.join()
    AgentServer.shut_down()


def replay(game, uu, repeat=False, graph=False):
    resource = Resource()
    assert resource.post_bundle(ROOT / "assets/resource").wait().succeeded
    controller = OfflineUU(frame(uu), frame(game) if graph else None)
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    client = AgentClient.create_tcp()
    assert client.bind(resource) and client.set_timeout(120000)
    command = [sys.executable, "-B", __file__, str(game), str(uu), "--agent", client.identifier]
    if repeat:
        command.append("--repeat")
    if graph:
        command.append("--graph")
    with subprocess.Popen(command, stdout=subprocess.PIPE) as child:
        try:
            assert client.connect()
            assert "识别唤醒中已退出的游戏" in client.custom_recognition_list
            override = {"开始唤醒": {"action": {"type": "Custom", "param": {"custom_action": "CheckWakeProcess"}},
                                "next": []}}
            if graph:
                scan = ["游戏唤醒_进程退出恢复", "测试再次取样"]
                override = {"开始唤醒": {"next": scan},
                            "测试再次取样": {"next": scan, "post_delay": 400, "max_hit": 18},
                            "游戏唤醒_恢复后轮询": {"next": []}}
            job = tasker.post_task("开始唤醒", override).wait()
            assert job.succeeded == (not repeat) and tasker.stopping == repeat
            if graph:
                recovery = tasker.get_latest_node("游戏唤醒_进程退出恢复")
                assert recovery and recovery.completed
        finally:
            client.disconnect()
            out, _ = child.communicate(timeout=10)
        assert child.returncode == 0 and b"WAKE_PROCESS_CASE_PASSED" in out
    assert controller.starts == [PACKAGE + "/com.unity3d.player.UnityPlayerActivity"], controller.starts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", type=Path)
    parser.add_argument("uu", type=Path)
    parser.add_argument("--agent")
    parser.add_argument("--repeat", action="store_true")
    parser.add_argument("--graph", action="store_true")
    args = parser.parse_args()
    if args.agent:
        serve(args.agent, args.game, args.uu, args.repeat, args.graph)
    else:
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        Tasker.set_log_dir(tempfile.mkdtemp(prefix="mga-exit-wake-"))
        for repeat in (False, True):
            replay(args.game, args.uu, repeat)
        replay(args.game, args.uu, graph=True)
        print("正常调度、恢复一次、二次退出停止、启动宽限及进程和 UU 负例通过。")
