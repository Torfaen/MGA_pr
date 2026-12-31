"""用独立 Maa Agent 和离线控制器验证登录失败时不会继续投递日常任务。"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from maa.agent_client import AgentClient
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import Tasker


ROOT = Path(__file__).resolve().parents[2]


class OfflineController(CustomController):
    def connect(self):
        return True

    def request_uuid(self):
        return "wake-failure-test"

    def screencap(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)


def serve(identifier):
    from maa.agent.agent_server import AgentServer

    sys.path.insert(0, str(ROOT / "agent"))
    import GameWakeRecovery  # Registers the production actions in this process.

    assert AgentServer.start_up(identifier)
    AgentServer.join()
    AgentServer.shut_down()


def run_queue(failure):
    resource = Resource()
    assert resource.post_bundle(ROOT / "assets/resource").wait().succeeded
    controller = OfflineController()
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    client = AgentClient.create_tcp()
    assert client.bind(resource)
    assert client.set_timeout(5000)

    # The sentinel runs even when the first job fails normally. AUTO-MAS
    # skips it only if the host observes the explicit tasker stop.
    leaf = {"recognition": "DirectHit", "action": "DoNothing", "next": []}
    if failure == "游戏唤醒_331处理失败":
        wake = {
            "游戏唤醒_331弹窗": {"recognition": "DirectHit"},
            "游戏唤醒_331返回标题": {"action": "DoNothing", "next": ["游戏唤醒_331弹窗"]},
        }
    elif failure == "游戏唤醒_数据恢复失败":
        # Keep the original max_hit and fallback. Replay the same popup after
        # each simulated repair so that the third recognition reaches the guard.
        wake = {
            "游戏唤醒_数据读取错误": {"recognition": "DirectHit"},
            "游戏唤醒_修复缓存": {"action": "DoNothing", "next": ["游戏唤醒_数据读取错误"]},
        }
    elif failure == "唤醒失败":
        wake = {"游戏唤醒_数据读取错误": {"enabled": False}, "唤醒失败": {"recognition": "DirectHit"}}
    else:
        wake = {"开始唤醒": leaf}

    queue = [("开始唤醒", wake), ("日常任务入口", {"日常任务入口": leaf})]
    submitted = []
    with subprocess.Popen([sys.executable, "-B", __file__, "--agent", client.identifier]) as child:
        try:
            assert client.connect()
            assert "停止未登录的任务队列" in client.custom_action_list
            for name, override in queue:
                submitted.append(name)
                job = tasker.post_task(name, override).wait()
                if tasker.stopping:
                    assert not job.succeeded
                    break
                assert job.succeeded or failure, name
            assert submitted == (["开始唤醒"] if failure else ["开始唤醒", "日常任务入口"]), submitted
        finally:
            client.disconnect()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=5)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--agent":
        serve(sys.argv[2])
    else:
        # Native log files belong to this run, not the checkout.
        with tempfile.TemporaryDirectory(prefix="mga-wake-queue-") as temporary:
            previous = Path.cwd()
            os.chdir(temporary)
            try:
                for failure in (None, "游戏唤醒_数据恢复失败", "唤醒失败", "游戏唤醒_331处理失败"):
                    run_queue(failure)
            finally:
                os.chdir(previous)
        print("登录成功后日常可执行。重启恢复耗尽、通用唤醒失败和 331 复发均停止队列。")
