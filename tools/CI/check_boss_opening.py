"""用保存的截图离线验证 BOSS 开荒节点识别；不连接设备，不执行点击。

示例：
    python tools/CI/check_boss_opening.py --image screenshot.png --expected NORMAL
    python tools/CI/check_boss_opening.py --image cleared.png --expected NONE
    python tools/CI/check_boss_opening.py --image win.png --match-node BOSS挑战开荒_战报继续 --miss-node BOSS挑战开荒_关卡结算
    python tools/CI/check_boss_opening.py --image battle.png --check-menu
"""

import argparse
import json
import tempfile
import time
from pathlib import Path

import numpy as np
from PIL import Image

from maa.context import ContextEventSink
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
DIFFICULTIES = ("EXPERT", "HARD", "NORMAL")
ENTRY = "BOSS挑战开荒入口"
PROBE_ENTRY = "BossOpeningOfflineEntry"
PROBE_MISS = "BossOpeningOfflineMiss"


class OfflineController(CustomController):
    """控制器只返回同一张本地截图，任何输入请求都会令检查失败。"""

    def __init__(self, image):
        self.image = image
        self.inputs = []
        super().__init__()

    def connect(self):
        return True

    def request_uuid(self):
        return "boss-opening-offline"

    def get_features(self):
        return 0

    def screencap(self):
        return self.image.copy()

    def _reject_input(self, *args):
        self.inputs.append(args)
        raise AssertionError("BOSS 离线检查不允许任何设备输入")

    click = swipe = touch_down = touch_move = touch_up = _reject_input
    click_key = key_down = key_up = input_text = _reject_input
    start_app = stop_app = scroll = relative_move = shell = _reject_input


class ProbeEvents(ContextEventSink):
    def __init__(self):
        self.actions = []

    def on_raw_notification(self, context, msg, details):
        if msg == "Node.Action.Starting":
            self.actions.append(details.get("name"))


def check_interface(resource):
    interface = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
    entries = [task for task in interface["task"] if task.get("entry") == ENTRY]
    assert len(entries) == 1, "interface.json 应且仅应挂出一个 BOSS 开荒入口"
    assert resource.get_node_data(ENTRY) is not None, "BOSS 开荒入口未加载"
    print("PASS BOSS 开荒任务入口", flush=True)


def check_targets(width, height):
    nodes = json.loads((ROOT / "assets/resource/pipeline/开荒.json").read_text(encoding="utf-8"))
    for name, node in nodes.items():
        action = node.get("action", {})
        if not isinstance(action, dict) or action.get("type") != "Click":
            continue
        target = action.get("param", {}).get("target")
        if not isinstance(target, list) or len(target) != 4:
            continue
        x, y, w, h = target
        assert 0 <= x < width and 0 <= y < height and w >= 0 and h >= 0, (name, target)
        assert x + w <= width and y + h <= height, (name, "点击目标越界", target, width, height)
    print("PASS BOSS 开荒固定点击区域未越界", flush=True)


def match_node(resource, tasker, controller, events, source):
    node = resource.get_node_data(source)
    assert node is not None, (source, "节点未加载")
    # 保留实际节点及其引用节点的识别规则，只取消动作和后续流程。
    # get_node_data 的 And 内联识别是展开格式，不能原样写回 Pipeline；
    # 局部覆盖动作即可保留已加载的实际识别规则及相对 ROI 引用。
    candidate = dict(
        action={"type": "DoNothing"},
        next=[],
        on_error=[],
        pre_delay=0,
        post_delay=0,
        pre_wait_freezes=0,
        post_wait_freezes=0,
        repeat_wait_freezes=0,
        repeat=1,
        repeat_delay=0,
        focus={},
    )
    no_action = {
        "recognition": {"type": "DirectHit"},
        "action": {"type": "DoNothing"},
        "pre_delay": 0,
        "post_delay": 0,
        "timeout": 3000,
        "rate_limit": 10,
        "on_error": [],
    }
    overrides = {
        source: candidate,
        PROBE_ENTRY: dict(no_action, next=[source, PROBE_MISS]),
        PROBE_MISS: dict(no_action, next=[]),
    }
    events.actions.clear()
    job = tasker.post_task(PROBE_ENTRY, overrides)
    deadline = time.monotonic() + 20
    while not job.status.done:
        if time.monotonic() >= deadline:
            tasker.post_stop().wait()
            raise AssertionError((source, "离线识别超过 20 秒", events.actions))
        time.sleep(0.01)
    assert job.status.succeeded, (source, "离线识别任务失败", events.actions)
    assert not controller.inputs, ("离线识别意外请求设备输入", controller.inputs)
    outcomes = [name for name in events.actions if name in (source, PROBE_MISS)]
    assert len(outcomes) == 1, (source, "离线识别结果不唯一", events.actions)
    return outcomes[0] == source


def check_menu_paths(resource, tasker, controller, events):
    """保留两个菜单检测门的实际分支和 Click 动作，确保战斗时先走 AUTO。"""
    auto = "BOSS挑战开荒_进入auto检查"
    assert resource.get_node_data(auto) is not None, (auto, "节点未加载")
    for gate, click in (
        ("BOSS挑战开荒_寻找点击Menu", "BOSS挑战开荒_点击剧情Menu"),
        ("BOSS挑战开荒_奖励后剧情Menu", "BOSS挑战开荒_奖励后点击剧情Menu"),
    ):
        gate_data = resource.get_node_data(gate)
        click_data = resource.get_node_data(click)
        assert gate_data is not None and gate_data["action"]["type"] == "DoNothing", (gate, "菜单门应为无动作检测")
        assert click_data is not None and click_data["action"]["type"] == "Click", (click, "应保留真实点击节点")
        overrides = {
            # 只截断 AUTO 分支，不覆盖其 OCR，也不覆盖菜单门的实际 next。
            auto: {
                "action": {"type": "DoNothing"},
                "next": [],
                "on_error": [],
                "pre_delay": 0,
                "post_delay": 0,
            },
            PROBE_ENTRY: {
                "recognition": {"type": "DirectHit"},
                "action": {"type": "DoNothing"},
                "pre_delay": 0,
                "post_delay": 0,
                "timeout": 3000,
                "next": [gate, PROBE_MISS],
                "on_error": [],
            },
            PROBE_MISS: {
                "recognition": {"type": "DirectHit"},
                "action": {"type": "DoNothing"},
                "next": [],
                "on_error": [],
                "pre_delay": 0,
                "post_delay": 0,
            },
        }
        events.actions.clear()
        job = tasker.post_task(PROBE_ENTRY, overrides)
        deadline = time.monotonic() + 20
        while not job.status.done:
            if controller.inputs or time.monotonic() >= deadline:
                tasker.post_stop().wait()
                raise AssertionError((gate, "菜单门未安全到达 AUTO 分支", controller.inputs, events.actions))
            time.sleep(0.01)
        assert job.status.succeeded, (gate, "菜单分支检查失败", events.actions)
        assert not controller.inputs, (gate, "战斗菜单误触发设备输入", controller.inputs)
        assert events.actions == [PROBE_ENTRY, gate, auto], (gate, "应识别菜单门后直接进入 AUTO 分支", events.actions)
        print(f"PASS {gate}：实际 next 进入 AUTO 分支，未执行菜单点击", flush=True)


def check(image_path, expected=None, verify_targets=False, match_nodes=(), miss_nodes=(), verify_menu=False):
    with Image.open(image_path) as screenshot:
        rgb = np.asarray(screenshot.convert("RGB"))
    image = np.ascontiguousarray(rgb[:, :, ::-1])
    height, width = image.shape[:2]
    assert (width, height) == (1280, 720), ("请使用 1280×720 的 MaaFramework 截图", width, height)
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_save_draw(False)
    # 每次检查使用独立临时日志目录，避免覆盖并行实机运行的日志。
    with tempfile.TemporaryDirectory(prefix="boss-opening-offline-", ignore_cleanup_errors=True) as log_dir:
        Tasker.set_log_dir(log_dir)
        resource = Resource()
        resource.use_cpu()
        assert resource.post_bundle(ROOT / "assets/resource").wait().succeeded, "资源加载失败"
        check_interface(resource)
        if verify_targets:
            check_targets(width, height)
        controller = OfflineController(image)
        assert controller.post_connection().wait().succeeded, "离线截图控制器初始化失败"
        tasker = Tasker()
        assert tasker.bind(resource, controller)
        events = ProbeEvents()
        assert tasker.add_context_sink(events) is not None
        if expected is not None:
            matches = set()
            for difficulty in DIFFICULTIES:
                matched = match_node(resource, tasker, controller, events, f"BOSS挑战开荒_挑战{difficulty}")
                if matched:
                    matches.add(difficulty)
                print(f"{'PASS' if matched == (difficulty in expected) else 'FAIL'} {difficulty}：{'匹配' if matched else '不匹配'}", flush=True)
            assert matches == expected, ("可挑战的未首通难度不符", sorted(matches), "期望", sorted(expected))
            print(f"PASS 可挑战难度：{', '.join(sorted(matches)) or '无'}", flush=True)
        for source, should_match in [(name, True) for name in match_nodes] + [(name, False) for name in miss_nodes]:
            matched = match_node(resource, tasker, controller, events, source)
            assert matched == should_match, (source, "节点匹配结果不符", matched, "期望", should_match)
            print(f"PASS {source}：{'匹配' if matched else '不匹配'}", flush=True)
        if verify_menu:
            check_menu_paths(resource, tasker, controller, events)
        assert not controller.inputs, "离线检查不得产生设备输入"
        print(f"PASS 截图 {image_path}；未执行任何设备输入", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--image", type=Path, required=True, help="保存的 1280×720 BOSS 开荒截图")
    parser.add_argument("--expected", nargs="*", choices=(*DIFFICULTIES, "NONE"), default=None, help="应匹配的未首通难度；NONE 表示没有可挑战难度；省略时不检查难度")
    parser.add_argument("--match-node", action="extend", nargs="+", default=[], help="应匹配的实际流水线节点，可重复或指定多个")
    parser.add_argument("--miss-node", action="extend", nargs="+", default=[], help="应不匹配的实际流水线节点，可重复或指定多个")
    parser.add_argument("--check-targets", action="store_true", help="额外检查 BOSS 流水线的固定点击区域是否越界")
    parser.add_argument("--check-menu", action="store_true", help="用战斗截图验证两个菜单检测门均先走 AUTO 分支，禁止菜单点击")
    args = parser.parse_args()
    if args.expected is not None and "NONE" in args.expected and len(args.expected) != 1:
        parser.error("NONE 不能与具体难度混用")
    if set(args.match_node) & set(args.miss_node):
        parser.error("同一节点不能同时要求匹配和不匹配")
    expected = None if args.expected is None else set(args.expected) - {"NONE"}
    check(args.image.resolve(), expected, args.check_targets, args.match_node, args.miss_node, args.check_menu)


if __name__ == "__main__":
    main()
