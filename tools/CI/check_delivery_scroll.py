"""Exercise acquisition-list scrolling with the native Maa pipeline engine."""

import contextlib
import io
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
with patch("maa.library.Library.open"), patch(
    "maa.agent.agent_server.AgentServer.custom_action", side_effect=lambda name: lambda cls: cls
):
    import RoleRequirementDelivery as delivery

nodes = json.loads((ROOT / "assets/resource/pipeline/角色要求交付机体.json").read_text(encoding="utf-8"))
ENTRY = "角色要求_记录交付机体目标信息"
POLL = "角色要求_查找开发移动入口"
CLICK = "角色要求_点击移动交付机体"
SWIPE = "角色要求_上滑查找开发入口"
DESTINATION = "角色要求_等待开发路线图"
FAILURE = "角色要求_查找失败"
LIMIT = nodes[SWIPE]["max_hit"]


class AcquisitionController(CustomController):
    def __init__(self):
        super().__init__()
        self.reset(0)

    def reset(self, needed, modal=True, swipe_ok=True):
        self.needed = needed
        self.modal = modal
        self.swipe_ok = swipe_ok
        self.swipes = []
        self.clicks = []

    def connect(self): return True
    def request_uuid(self): return "delivery-scroll-regression"
    def get_features(self): return 0
    def screencap(self): return np.zeros((720, 1280, 3), dtype=np.uint8)

    def click(self, x, y):
        assert self.modal and self.needed is not None and len(self.swipes) >= self.needed
        # Production OCR offset must click the matching row near the list bottom.
        assert 1085 <= x <= 1145 and 575 <= y <= 603, (x, y)
        self.clicks.append((x, y))
        return True

    def swipe(self, x1, y1, x2, y2, duration):
        assert self.modal and not self.clicks
        assert (x1, y1, x2, y2, duration) == (640, 360, 640, 150, 400), (x1, y1, x2, y2, duration)
        self.swipes.append((x1, y1, x2, y2, duration))
        return self.swipe_ok

    def start_app(self, *args): raise AssertionError("unexpected operation")
    stop_app = touch_down = touch_move = touch_up = start_app
    click_key = input_text = key_down = key_up = start_app


class AcquisitionRecognition(CustomRecognition):
    def analyze(self, context, argv):
        if argv.node_name == SWIPE and controller.modal:
            return (550, 45, 170, 30)
        if argv.node_name == CLICK:
            assert tuple(argv.roi) == (500, 100, 210, 505), argv.roi
            if controller.modal and controller.needed is not None and len(controller.swipes) >= controller.needed:
                return (515, 545, 60, 28)
        return None


Tasker.set_stdout_level(LoggingLevelEnum.Off)
resource = Resource()
assert resource.post_bundle(ROOT / "assets/resource").wait().status.succeeded
assert resource.register_custom_action("角色要求交付机体记录目标", delivery.RoleRequirementDeliveryRememberTarget())
assert resource.register_custom_recognition("AcquisitionRecognition", AcquisitionRecognition())
controller = AcquisitionController()
assert controller.post_connection().wait().status.succeeded
tasker = Tasker()
assert tasker.bind(resource, controller)

overrides = {
    name: {"pre_delay": 0, "post_delay": 0, "post_wait_freezes": 0, "timeout": 60, "rate_limit": 10}
    for name in (ENTRY, POLL, CLICK, SWIPE)
}
for name in (CLICK, SWIPE):
    overrides[name]["recognition"] = {
        "type": "Custom",
        "param": {"custom_recognition": "AcquisitionRecognition", "roi": nodes[name]["recognition"]["param"]["roi"]},
    }
leaf = {"recognition": {"type": "DirectHit", "param": {}},
        "action": {"type": "DoNothing", "param": {}}, "next": [], "on_error": []}
overrides[DESTINATION] = leaf
overrides[FAILURE] = leaf


def check_case(needed, modal=True, swipe_ok=True):
    controller.reset(needed, modal, swipe_ok)
    job = tasker.post_task(ENTRY, overrides).wait()
    assert job.status.succeeded
    visited = [tasker.get_node_detail(node_id).name for node_id in job.get().node_id_list]
    found = modal and needed is not None and needed <= LIMIT and (needed == 0 or swipe_ok)
    assert visited[-1] == (DESTINATION if found else FAILURE), (needed, visited)
    expected_swipes = 0 if not modal else min(needed if needed is not None else LIMIT, LIMIT)
    if not swipe_ok:
        expected_swipes = min(expected_swipes, 1)
    assert len(controller.swipes) == expected_swipes, (needed, controller.swipes)
    assert len(controller.clicks) == int(found), (needed, controller.clicks)
    return job


class RepeatedLookup(CustomAction):
    def run(self, context, argv):
        # Both searches share one parent task, so hit counters must be reset
        # by the real RememberTarget action before each new target.
        for _ in range(2):
            controller.reset(LIMIT)
            detail = context.run_task(ENTRY)
            assert detail is not None
            assert len(controller.swipes) == LIMIT
            assert len(controller.clicks) == 1
        return True


assert resource.register_custom_action("RepeatedLookup", RepeatedLookup())
with contextlib.redirect_stdout(io.StringIO()), patch.object(delivery, "_screencap", return_value=controller.screencap()), patch.object(
    delivery, "_match_target_portrait", return_value=("test-unit", "test-koma.png", None)
), patch.object(
    delivery, "_portrait_library", return_value=(None, None, {"test-unit": {"name": "测试机体"}}, None)
), patch.object(
    delivery, "remember_badge", return_value=object()
):
    for needed in (0, 1, 3, LIMIT, LIMIT + 1, None):
        check_case(needed)
    check_case(None, modal=False)
    check_case(1, swipe_ok=False)
    repeated = {**overrides, "RepeatedLookup": {
        **leaf, "action": {"type": "Custom", "param": {"custom_action": "RepeatedLookup"}}
    }}
    assert tasker.post_task("RepeatedLookup", repeated).wait().status.succeeded

print("交付机体开发入口：首屏、1/3/8 次上滑、超限、缺失、错误页面、滑动失败及同任务重复查找检查通过。")
