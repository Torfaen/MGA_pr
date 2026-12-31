"""Replay a 331 screenshot and the restart-app dialog with Maa's offline controller."""

import argparse
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
POPUP = "游戏唤醒_331弹窗"
CLICK = "游戏唤醒_331返回标题"
FAIL = "游戏唤醒_331处理失败"
START = "游戏唤醒_点击START"
HOME = "主画面检测"
RESTART = "游戏唤醒_数据读取错误"


def read_frame(path):
    with Image.open(path) as source:
        return np.asarray(source.convert("RGB").resize((1280, 720)))[:, :, ::-1].copy()


class ReplayController(CustomController):
    def __init__(self, popup, mode):
        super().__init__()
        self.popup = popup
        self.blank = np.zeros_like(popup)
        self.mode = mode
        self.screen = "331"
        self.dismiss_frames = 0
        self.clicks = []

    def connect(self): return True
    def request_uuid(self): return "wake-331-offline"
    def get_features(self): return 0

    def screencap(self):
        if self.screen == "dismissing":
            if self.dismiss_frames:
                self.dismiss_frames -= 1
                return self.popup
            self.screen = "title"
        return self.popup if self.screen == "331" else self.blank

    def click(self, x, y):
        self.clicks.append((self.screen, x, y))
        if self.screen == "331":
            if self.mode != "stuck":
                self.screen = "dismissing"
                self.dismiss_frames = 2
            return True
        if self.screen == "title":
            self.screen = "331" if self.mode == "recur" else "home"
            return True
        return False


class Progress(CustomRecognition):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def analyze(self, context, argv):
        expected = {START: "title", HOME: "home"}
        if self.controller.screen == expected.get(argv.node_name):
            return (530, 550, 210, 68)
        return None


class RecordFailure(CustomAction):
    def run(self, context, argv):
        self.node = argv.node_name
        return False


class CheckFrames(CustomAction):
    def __init__(self, popup, restart):
        super().__init__()
        masked_code = popup.copy()
        masked_code[248:318, 490:790] = popup[250, 500]
        masked_button = popup.copy()
        masked_button[525:603, 515:765] = popup[530, 505]
        self.frames = (popup, restart, masked_code, masked_button)
        self.results = []

    def run(self, context, argv):
        for frame in self.frames:
            code = context.run_recognition(POPUP, frame)
            restart = context.run_recognition(RESTART, frame)
            self.results.append((code.box if code and code.hit else None, bool(restart and restart.hit)))
        return True


def run(popup, restart, mode):
    resource = Resource()
    assert resource.post_bundle(ROOT / "assets/resource").wait().succeeded
    controller = ReplayController(popup, mode)
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    assert resource.register_custom_recognition("331TestProgress", Progress(controller))

    if mode == "recover":
        probe = CheckFrames(popup, restart)
        assert resource.register_custom_action("331TestFrames", probe)
        job = tasker.post_task("331TestFrames", {"331TestFrames": {"action": {
            "type": "Custom", "param": {"custom_action": "331TestFrames"}}}}).wait()
        assert job.succeeded
        assert [(box is not None, other) for box, other in probe.results] == [
            (True, False), (False, True), (False, False), (False, False)], probe.results
        box = probe.results[0][0]
        assert 515 <= box.x < box.x + box.w <= 765 and 525 <= box.y < box.y + box.h <= 603

    # The game screens after dismissal are simulated. The OCR gates, click
    # target, max_hit and failure routing use the production graph. The queue
    # test executes the stop action across a real external Agent connection.
    stop = RecordFailure()
    stop.node = None
    assert resource.register_custom_action("停止未登录的任务队列", stop)
    progress = {"type": "Custom", "param": {"custom_recognition": "331TestProgress"}}
    override = {START: {"recognition": progress}, HOME: {"recognition": progress, "next": []},
                CLICK: {"rate_limit": 40, "timeout": 800 if mode == "stuck" else 8000}}
    job = tasker.post_task("开始唤醒", override).wait()
    assert [name for name, _, _ in controller.clicks] == (["331"] if mode == "stuck" else ["331", "title"])
    _, x, y = controller.clicks[0]
    assert 515 <= x <= 765 and 525 <= y <= 603, (x, y)
    assert tasker.get_latest_node("游戏唤醒_修复缓存") is None
    if mode == "recover":
        assert job.succeeded and tasker.get_latest_node(HOME).completed
    else:
        assert not job.succeeded and stop.node == FAIL, (mode, stop.node)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("popup331", type=Path)
    parser.add_argument("restart_dialog", type=Path)
    args = parser.parse_args()
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_log_dir(tempfile.mkdtemp(prefix="mga-331-replay-"))
    frames = read_frame(args.popup331), read_frame(args.restart_dialog)
    for mode in ("recover", "recur", "stuck"):
        run(*frames, mode)
        print(f"{mode} 通过", flush=True)
