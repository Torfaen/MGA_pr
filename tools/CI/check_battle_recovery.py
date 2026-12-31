"""离线验证战斗与奖励异常回退；不连接设备，不执行游戏点击。"""

import json
import time
from pathlib import Path

import numpy as np

from maa.controller import CustomController
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
FLOWS = (
    ("故事开荒.json", "故事开荒独立_"),
    ("开荒.json", "BOSS挑战开荒_"),
)


class OfflineController(CustomController):
    def connect(self):
        return True

    def request_uuid(self):
        return "battle-recovery-offline"

    def get_features(self):
        return 0

    def screencap(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def click(self, x, y):
        raise AssertionError("离线检查不允许执行点击")


class DelayedState(CustomRecognition):
    def __init__(self):
        super().__init__()
        self.attempts = 0

    def analyze(self, context, argv):
        self.attempts += 1
        # 模拟前三帧为无可识别文字的过场动画。
        return [10, 10, 20, 20] if self.attempts >= 4 else None


class ProbeAction(CustomAction):
    def __init__(self):
        super().__init__()
        self.reached = []

    def run(self, context, argv):
        if argv.custom_action_name == "RecoveryFail":
            return False
        self.reached.append(argv.node_name)
        return True


class ProbeEvents(ContextEventSink):
    def __init__(self):
        self.events = []

    def on_raw_notification(self, context, msg, details):
        self.events.append((msg, details.get("name")))


def action(name):
    return {"type": "Custom", "param": {"custom_action": name}}


def check():
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    resource = Resource()
    assert resource.post_bundle(ROOT / "assets/resource").wait().status.succeeded
    controller = OfflineController()
    assert controller.post_connection().wait().status.succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    events = ProbeEvents()
    assert tasker.add_context_sink(events) is not None
    state, probe = DelayedState(), ProbeAction()
    assert resource.register_custom_recognition("RecoveryDelayedState", state)
    for name in ("RecoveryFail", "RecoveryReached"):
        assert resource.register_custom_action(name, probe)

    cases = 0
    for filename, prefix in FLOWS:
        nodes = json.loads((ROOT / "assets/resource/pipeline" / filename).read_text("utf-8"))
        battle = prefix + "战斗中状态轮询"
        reward = prefix + "结算后状态轮询"
        for suffix, phase, failure in (
            ("点击战斗说明", battle, "action"),
            ("剧情Skip", battle, "action"),
            ("点击倍速", battle, "timeout"),
            ("战斗中状态轮询", battle, "timeout"),
            ("关卡结算", reward, "action"),
            ("奖励回故事", reward, "timeout"),
            ("奖励后剧情Skip", reward, "timeout"),
            ("BOSS等待", reward, "action"),
            ("奖励后战斗说明", reward, "action"),
            ("结算后状态轮询", reward, "timeout"),
            ("倍速检查", battle, "animation"),
            ("auto检查", battle, "animation"),
            ("战斗中状态轮询入口", battle, "entry-retry"),
            ("结算后状态轮询入口", reward, "entry-retry"),
        ):
            name = prefix + suffix
            state.attempts = 0
            probe.reached.clear()
            events.events.clear()
            overrides = {}
            for poll in (battle, reward):
                entry = poll + "入口"
                overrides[entry] = dict(nodes[entry], timeout=5000, rate_limit=10)
                overrides[poll] = dict(
                    nodes[poll],
                    recognition={"type": "Custom", "param": {"custom_recognition": "RecoveryDelayedState"}},
                    action=action("RecoveryReached"),
                    pre_delay=0,
                    post_delay=0,
                    next=[],
                    on_error=[],
                )
            source = dict(
                nodes[name], recognition="DirectHit", pre_delay=0, post_delay=0,
                pre_wait_freezes=0, post_wait_freezes=0,
            )
            if failure in ("action", "entry-retry"):
                source["action"] = action("RecoveryFail")
                if failure == "entry-retry":
                    overrides[phase + "入口"].update(timeout=5, rate_limit=10)
            elif failure == "timeout":
                source.update(action="DoNothing", timeout=30, rate_limit=10, next=["RecoveryNeverMatches"])
                overrides["RecoveryNeverMatches"] = {"recognition": "DirectHit", "inverse": True}
            else:
                # 动画持续超过原检查节点的 1 秒超时，入口仍应等待并成功恢复。
                overrides[phase + "入口"]["rate_limit"] = 500
                source["action"] = "DoNothing"
            overrides["RecoverySource"] = source
            job = tasker.post_task("RecoverySource", overrides)
            deadline = time.monotonic() + 10
            while not job.status.done:
                if time.monotonic() >= deadline:
                    tasker.post_stop().wait()
                    raise AssertionError((name, failure, "离线检查超过 10 秒", state.attempts, events.events[-10:]))
                time.sleep(0.01)
            assert job.status.succeeded, (name, failure, "回退任务失败")
            assert probe.reached == [phase], (name, failure, probe.reached)
            assert state.attempts == 4, (name, failure, state.attempts)
            if failure == "entry-retry":
                assert any(
                    msg == "Node.PipelineNode.Failed" and node == phase + "入口"
                    for msg, node in events.events
                ), (name, "未覆盖入口超时重试")
            cases += 1
        print(f"PASS {prefix}：动作失败、超时、长动画及入口重试均回到正确阶段", flush=True)
    print(f"PASS {cases} 项离线回退检查", flush=True)


if __name__ == "__main__":
    check()
