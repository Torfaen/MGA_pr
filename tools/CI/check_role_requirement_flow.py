"""Validate shared role dispatch with a local, simulated Maa controller."""
import contextlib
import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from maa.controller import CustomController
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
# Register these same classes on the local Resource below, without opening an
# AgentServer transport in this standalone native-framework test process.
with patch("maa.library.Library.open"), patch(
    "maa.agent.agent_server.AgentServer.custom_action", side_effect=lambda name: lambda cls: cls
):
    import RoleRequirementTracker as tracker


def arg(params):
    return SimpleNamespace(custom_action_param=json.dumps(params))


nodes = {}
for path in (ROOT / "assets/resource/pipeline").glob("*.json"):
    for name, node in json.loads(path.read_text(encoding="utf-8")).items():
        if not name.startswith("$__"):
            assert name not in nodes, name
            nodes[name] = node

role_nodes = {name: node for name, node in nodes.items() if name.startswith("角色要求")}
for name, node in role_nodes.items():
    assert not any(f"检测{slot}角色" in name or f"处理{slot}角色" in name for slot in "左中右")
    for target in node.get("anchor", {}).values():
        assert target in nodes, (name, "anchor", target)
    for field in ("next", "on_error"):
        for child in node.get(field, []):
            if isinstance(child, dict):
                if child.get("anchor"):
                    assert any(child["name"] in parent.get("anchor", {}) for parent in role_nodes.values())
                    continue
                child = child["name"]
            assert child in nodes, (name, field, child)

record = tracker.RoleRequirementRecord()
run = tracker.RoleRequirementRunAndRecord()
with contextlib.redirect_stdout(io.StringIO()):
    ctx = Mock()
    assert record.run(ctx, arg({"op": "reset"}))
    assert not run.run(ctx, arg({"slot": "当前", "type": "交付机体", "entry": "test"}))
    assert not record.run(ctx, arg({"op": "skip", "slot": "当前"}))
    ctx.run_task.assert_not_called()
    assert tracker._records == {}
    for slot in "左中右":
        params = nodes[f"角色要求_点击{slot}角色_全检查"]["action"]["param"]["custom_action_param"]
        assert record.run(ctx, arg(params))
        overrides = ctx.override_pipeline.call_args.args[0]
        assert overrides["角色要求_点击当前角色_全检查"]["action"]["param"]["target"] == params["target"]
        assert overrides["角色要求_当前角色返回列表_全检查"]["next"] == [tracker._SLOT_NEXT[slot]]
    ctx.override_pipeline.return_value = False
    assert not record.run(ctx, arg(params))
    assert tracker._current_slot is None
    assert not record.run(ctx, arg({"op": "select_slot", "slot": "错", "target": [0, 0, 1, 1]}))
    tracker._current_slot = "右"
    tracker._current_run_skip_reason = "old"
    assert record.run(ctx, arg({"op": "reset"}))
    assert tracker._current_slot is tracker._current_run_skip_reason is None
print("位置未设置、配置失败、非法位置和重置检查通过。")


class LocalController(CustomController):
    def __init__(self):
        super().__init__()
        self.clicks = []

    def connect(self): return True
    def request_uuid(self): return "role-flow-local-test"
    def get_features(self): return 0
    def screencap(self): return np.zeros((720, 1280, 3), dtype=np.uint8)
    def click(self, x, y):
        self.clicks.append((x, y))
        return True
    def start_app(self, *args): raise AssertionError("unexpected operation")
    stop_app = swipe = touch_down = touch_move = touch_up = start_app
    click_key = input_text = key_down = key_up = start_app


class Outcome(CustomAction):
    current = "done"

    def run(self, context, argv):
        if self.current == "skip":
            return tracker.RoleRequirementMarkCurrentRunSkipped().run(context, arg({"reason": "条件不满足"}))
        return self.current == "done"


Tasker.set_stdout_level(LoggingLevelEnum.Off)
resource = Resource()
assert resource.post_bundle(ROOT / "assets/resource").wait().status.succeeded
assert resource.register_custom_action("角色要求记录", record)
assert resource.register_custom_action("角色要求执行并记录", run)
outcome = Outcome()
assert resource.register_custom_action("RoleFlowTestOutcome", outcome)
controller = LocalController()
assert controller.post_connection().wait().status.succeeded
tasker = Tasker()
assert tasker.bind(resource, controller)

base = {name: {"pre_delay": 0, "post_delay": 0, "post_wait_freezes": 0, "timeout": 100, "rate_limit": 10}
        for name in role_nodes}
leaf = {"recognition": {"type": "DirectHit", "param": {}},
        "action": {"type": "DoNothing", "param": {}}, "next": [], "on_error": []}
for name in [*tracker._SLOT_NEXT.values(), "角色要求_等待角色列表_全检查", "角色要求_查找失败"]:
    base[name] = {**base[name], **leaf}
# 分派测试的空白帧模拟已回到列表，保留收据后的实际跳转链。
base["角色要求_列表前关闭每周报酬"]["enabled"] = False
base["角色要求_收据后确认列表"]["recognition"] = leaf["recognition"]
base["角色要求_当前角色返回列表_全检查"] = {
    **base["角色要求_当前角色返回列表_全检查"],
    "recognition": {"type": "DirectHit", "param": {}},
    "action": {"type": "DoNothing", "param": {}},
}
detectors = nodes["角色要求_点击当前角色_全检查"]["next"]
types = ["强化部队", "调度资金", "交付机体", "委托开发", "请求出击"]
cases = 0
with contextlib.redirect_stdout(io.StringIO()):
    for slot in "左中右":
        for kind in types:
            for status in ("done", "failed", "skip"):
                tracker._records.clear()
                tracker._current_slot = None
                controller.clicks.clear()
                outcome.current = status
                overrides = json.loads(json.dumps(base))
                for name in detectors:
                    overrides[name] = {**overrides[name], "enabled": False}
                detector = f"角色要求_检测{kind}_全检查"
                overrides[detector] = {**overrides[detector], "enabled": True,
                                       "recognition": {"type": "DirectHit", "param": {}}}
                child = nodes[f"角色要求_处理{kind}"]["action"]["param"]["custom_action_param"]["entry"]
                overrides[child] = {**base[child], **leaf,
                                    "action": {"type": "Custom", "param": {"custom_action": "RoleFlowTestOutcome"}}}
                if status == "done":
                    receipt = "角色要求_报酬后返回界面"
                    overrides[child]["next"] = [receipt]
                    overrides[receipt] = {**base[receipt], **leaf}
                job = tasker.post_task(f"角色要求_点击{slot}角色_全检查", overrides).wait()
                assert job.status.succeeded, (slot, kind, status)
                assert tracker._records == {slot: ({"status": status, "type": kind} if status != "skip"
                                                  else {"status": "skip", "reason": "条件不满足"})}, (slot, kind, status, tracker._records)
                target = nodes[f"角色要求_点击{slot}角色_全检查"]["action"]["param"]["custom_action_param"]["target"]
                assert len(controller.clicks) == 1, controller.clicks
                x, y = controller.clicks[0]
                assert target[0] <= x <= target[0] + target[2] and target[1] <= y <= target[1] + target[3]
                last = tasker.get_node_detail(job.get().node_id_list[-1]).name
                expected = ("角色要求_等待角色列表_全检查" if status == "done" else
                            "角色要求_查找失败" if kind in ("强化部队", "调度资金") else tracker._SLOT_NEXT[slot])
                assert last == expected, (slot, kind, status, last, expected)
                cases += 1
        # A nested recovery that returns home is itself a successful task.
        # Verify its receipt is scoped to this attempt, even immediately after
        # a successful weekly-reward terminal from the packaged role resource.
        child = nodes["角色要求_处理交付机体"]["action"]["param"]["custom_action_param"]["entry"]
        for receipt, expected in (("角色要求_点击每周报酬继续", "done"), ("角色要求_查找失败", "failed"),
                                  ("角色要求_报酬弹窗已结束", "failed")):
            tracker._records.clear()
            overrides = json.loads(json.dumps(base))
            overrides[child] = {**leaf, "next": [receipt]}
            if expected == "failed":
                unavailable = "角色要求_点击移动交付机体"
                overrides[unavailable] = {"enabled": False}
                overrides[child].update(next=[unavailable], timeout=100, on_error=[receipt])
            overrides[receipt] = {**base[receipt], **leaf, "inverse": False}
            previous = tasker.get_latest_node(receipt)
            job = tasker.post_task("角色要求_处理交付机体", overrides).wait()
            assert job.status.succeeded, (slot, receipt)
            current = tasker.get_latest_node(receipt)
            assert current and current.completed and (not previous or previous.node_id != current.node_id), receipt
            assert tracker._records[slot] == {"status": expected, "type": "交付机体"}, (slot, receipt, tracker._records)
        # Unknown type must return according to the selected slot after timeout.
        tracker._records.clear()
        overrides = json.loads(json.dumps(base))
        for name in detectors:
            overrides[name] = {**overrides[name], "enabled": False}
        job = tasker.post_task(f"角色要求_点击{slot}角色_全检查", overrides).wait()
        assert job.status.succeeded
        assert tracker._records == {slot: {"status": "skip", "reason": "类别不明"}}
        assert tasker.get_node_detail(job.get().node_id_list[-1]).name == tracker._SLOT_NEXT[slot]
        # Special commission skip paths use the same current-slot record and return.
        special = "角色要求_检测特殊委托_全检查"
        unsupported = ["HARD主要关卡", "事件关卡", "击破单位", "获得单位", "内容不明"]
        for kind in unsupported:
            tracker._records.clear()
            overrides = json.loads(json.dumps(base))
            for name in detectors:
                overrides[name] = {**overrides[name], "enabled": False}
            overrides[special] = {**overrides[special], "enabled": True,
                                  "recognition": {"type": "DirectHit", "param": {}}}
            for name in nodes[special]["next"]:
                overrides[name] = {**overrides[name], "enabled": False}
            reason = "特殊委托内容无法判定"
            if kind != "内容不明":
                name = f"角色要求_特殊委托{kind}"
                overrides[name] = {**overrides[name], "enabled": True,
                                   "recognition": {"type": "DirectHit", "param": {}}}
                reason = f"特殊委托：{kind}尚未支持"
            job = tasker.post_task(f"角色要求_点击{slot}角色_全检查", overrides).wait()
            assert job.status.succeeded, (slot, kind)
            assert tracker._records == {slot: {"status": "skip", "reason": reason}}, (slot, kind, tracker._records)
            assert tasker.get_node_detail(job.get().node_id_list[-1]).name == tracker._SLOT_NEXT[slot]
print(f"原生流水线 {cases} 个完成/失败/软跳过场景及 3 个类别不明返回场景通过。")
print("三个角色位置的每周报酬收据、超时回主页及无收据结束检查通过。")
print("原生流水线 15 个特殊委托跳过/内容不明返回场景通过。")


# After receiving the reward the game can reopen the same slot on the role list.
assert record.run(ctx, arg({"op": "reset"}))
slot = "中"
select = "角色要求_点击中角色_全检查"
kind = "交付机体"
open_delivery = "角色要求_检测交付机体_全检查"
receipt = "角色要求_报酬后返回界面"
unknown = json.loads(json.dumps(base))
for name in detectors:
    unknown[name] = {**unknown[name], "enabled": False}
complete = json.loads(json.dumps(unknown))
complete[open_delivery].update(enabled=True, recognition=leaf["recognition"])
complete[child] = {**leaf, "next": [receipt]}
complete[receipt] = {**base[receipt], **leaf}
assert tasker.post_task(select, complete).wait().succeeded
confirmed = {"status": "done", "type": kind}
assert tracker._records[slot] == confirmed
assert tasker.post_task(select, unknown).wait().succeeded
assert tracker._records[slot] == confirmed
unconfirmed = {**complete, child: leaf}
assert tasker.post_task(select, unconfirmed).wait().succeeded
assert tracker._records[slot] == confirmed
summary = io.StringIO()
with contextlib.redirect_stdout(summary):
    assert record.run(ctx, arg({"op": "summary"}))
assert "中=交付机体完成" in summary.getvalue()
assert record.run(ctx, arg({"op": "reset"}))
assert tasker.post_task(select, unknown).wait().succeeded
assert tracker._records == {slot: {"status": "skip", "reason": "类别不明"}}
print("中角色领取报酬后重访、未确认和下一轮重置检查通过。")


class RoleScreenSequence(CustomRecognition):
    """Simulate visible controls while retaining the production next/on_error graph."""

    def analyze(self, context, argv):
        if self.remaining and argv.node_name == self.remaining[0]:
            self.remaining.pop(0)
            return (1053, 551, 55, 38)
        return None


screens = RoleScreenSequence()
assert resource.register_custom_recognition("RoleScreenSequence", screens)
for state, sequence in {
    "未承接": ["角色要求_承接强化部队", "角色要求_剧情略过", "角色要求_挑战强化部队"],
    "已承接未完成": ["角色要求_挑战强化部队"],
    "可报告": ["角色要求_点击报告提交", "角色要求_报告剧情略过",
               "角色要求_点击回报完成", "角色要求_点击OK确认", "角色要求_点击每周报酬继续"],
}.items():
    overrides = json.loads(json.dumps(base))
    for name, node in role_nodes.items():
        if node.get("recognition", {}).get("type") in ("OCR", "TemplateMatch"):
            overrides[name]["recognition"] = {
                "type": "Custom", "param": {"custom_recognition": "RoleScreenSequence"}
            }
    # Stop the unfinished scenarios at the recognized challenge control; the
    # report scenario runs through the shared completion/confirmation/reward path.
    overrides[sequence[-1]]["next"] = []
    screens.remaining = list(sequence)
    controller.clicks.clear()
    job = tasker.post_task("角色要求_强化部队操作轮询", overrides).wait()
    assert job.status.succeeded, state
    visited = [tasker.get_node_detail(node_id).name for node_id in job.get().node_id_list]
    assert not screens.remaining, (state, screens.remaining, visited)
    assert [name for name in visited if name in sequence] == sequence, (state, visited)
    assert len(controller.clicks) == len(sequence), (state, controller.clicks)
    assert "角色要求_查找失败" not in visited, (state, visited)
print("强化部队未承接、已承接未完成、可报告（含确认和奖励）3 个状态分支检查通过。")


class RewardController(LocalController):
    def reset(self, frames, click_ok=True):
        self.frames = list(frames)
        self.click_ok = click_ok
        self.clicks.clear()

    def click(self, x, y):
        self.clicks.append((x, y))
        if not self.click_ok and self.frames[0] != "OK":
            return False
        if self.frames[0] == "TAP":
            assert 560 <= x <= 720 and 620 <= y <= 650, (x, y)
        self.frames.pop(0)
        return True


class RewardRecognition(CustomRecognition):
    def analyze(self, context, argv):
        frame = reward_controller.frames[0]
        if argv.node_name == "角色要求_点击OK确认" and frame == "OK":
            return (550, 640, 100, 40)
        if argv.node_name == "角色要求_点击TAP_TO_NEXT" and frame == "TAP":
            return (560, 620, 160, 30)
        if argv.node_name == "角色要求_点击回报完成" and frame == "回报完成":
            return (520, 215, 260, 90)
        if argv.node_name == "角色要求_点击每周报酬继续" and frame == "每周报酬":
            return (500, 210, 290, 85)
        # The background back button may match throughout the reward popup.
        if argv.node_name == "角色要求_报酬后返回界面" and frame != "未知":
            return (15, 15, 100, 40)
        return None


class RewardEvents(ContextEventSink):
    def on_raw_notification(self, context, msg, details):
        if (msg == "Node.Action.Succeeded" and details.get("name") == "角色要求_报酬弹窗已结束"
                and reward_controller.frames[0] == "弹窗间隔"):
            # A second reward appears after the empty screen was recognized.
            reward_controller.frames.pop(0)


reward_controller = RewardController()
assert reward_controller.post_connection().wait().status.succeeded
reward_tasker = Tasker()
assert reward_tasker.bind(resource, reward_controller)
reward_tasker.add_context_sink(RewardEvents())
assert resource.register_custom_recognition("RewardRecognition", RewardRecognition())
for state, frames, click_ok, expected_last in [
    ("每周标题未识别", ["OK", "TAP", "返回"], True, "角色要求_报酬后返回界面"),
    ("首次点击未关闭", ["OK", "TAP", "TAP", "返回"], True, "角色要求_报酬后返回界面"),
    ("仅识别每周标题", ["OK", "每周报酬", "返回"], True, "角色要求_报酬后返回界面"),
    ("连续报酬弹窗", ["OK", "TAP", "每周报酬", "返回"], True, "角色要求_报酬后返回界面"),
    ("没有报酬弹窗", ["OK", "返回"], True, "角色要求_报酬后返回界面"),
    ("点击报酬失败", ["OK", "TAP", "返回"], False, "角色要求_查找失败"),
    ("未识别到返回界面", ["OK", "未知"], True, "角色要求_查找失败"),
    ("回报与报酬共用TAP", ["TAP", "回报完成", "OK", "TAP", "返回"], True, "角色要求_报酬后返回界面"),
    ("回报连续TAP", ["TAP", "TAP", "OK", "返回"], True, "角色要求_报酬后返回界面"),
    ("回报点击失败", ["TAP", "OK", "返回"], False, "角色要求_查找失败"),
    ("结束检查后又出现报酬", ["OK", "弹窗间隔", "TAP", "返回"], True, "角色要求_报酬后返回界面"),
]:
    overrides = json.loads(json.dumps(base))
    for name, node in role_nodes.items():
        if node.get("recognition", {}).get("type") in ("OCR", "TemplateMatch"):
            overrides[name]["recognition"] = {
                "type": "Custom", "param": {"custom_recognition": "RewardRecognition"}
            }
    # Keep the production caller polling, shared TAP return anchor and inverse guard.
    reward_controller.reset(frames, click_ok)
    job = reward_tasker.post_task("角色要求_回报后状态轮询", overrides)
    deadline = time.monotonic() + 5
    while not job.status.done:
        if time.monotonic() >= deadline:
            reward_tasker.post_stop().wait()
            raise AssertionError((state, "状态轮询超过 5 秒", reward_controller.frames))
        time.sleep(0.01)
    assert job.status.succeeded, state
    visited = [reward_tasker.get_node_detail(node_id).name for node_id in job.get().node_id_list]
    assert visited[-1] == expected_last, (state, visited)
    if expected_last == "角色要求_报酬后返回界面":
        assert reward_controller.frames == ["返回"], (state, reward_controller.frames, visited)
        expected_clicks = sum(frame not in ("返回", "弹窗间隔") for frame in frames)
        assert len(reward_controller.clicks) == expected_clicks, (state, reward_controller.clicks)
        assert visited.count("角色要求_点击TAP_TO_NEXT") == frames.count("TAP"), (state, visited)
    else:
        assert "角色要求_报酬后返回界面" not in visited, (state, visited)
print("回报与报酬共用 TAP TO NEXT、点击重试、背景返回按钮、无弹窗及失败处理 11 个场景通过。")
