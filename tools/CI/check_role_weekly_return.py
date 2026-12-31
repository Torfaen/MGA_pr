"""Replay the delayed weekly milestone popup after a confirmed role request receipt."""
import argparse
from pathlib import Path
import tempfile
import time

from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker
import numpy as np
from PIL import Image


WAIT = "角色要求_收据后等待列表"
POP = "角色要求_列表前关闭每周报酬"
LIST = "角色要求_收据后确认列表"
RESUME = "角色要求_等待角色列表_全检查"
ENTRY = "角色要求_处理强化部队"


def read(path):
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB").resize((1280, 720)))[:, :, ::-1].copy()


class Screens(CustomController):
    def __init__(self, frames):
        super().__init__()
        self.frames = frames
    def connect(self): return True
    def request_uuid(self): return "role-weekly-offline"
    def get_features(self): return 0
    def screencap(self):
        if self.returned or self.mode == "ordinary":
            return self.frames["list"]
        if self.mode == "delayed":
            elapsed = time.monotonic() - self.start
            if elapsed < 0.85:
                return self.frames["list"]
            if elapsed < 1.62:
                return self.frames["fade"]
            return self.frames["early"] if elapsed < 3 else self.frames["weekly"]
        return self.frames.get(self.mode, self.frames["weekly"])
    def click(self, x, y):
        self.clicks.append((x, y))
        if len(self.clicks) != 1 or not (500 <= x <= 780 and 596 <= y <= 681):
            return False
        self.returned = self.mode != "stuck"
        return True


class Receipt(CustomAction):
    def __init__(self, screens):
        super().__init__()
        self.screens = screens
    def run(self, context, argv):
        self.screens.start = time.monotonic()
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("list", "fade", "early", "weekly"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--resource", type=Path, default=Path(__file__).resolve().parents[2] / "assets/resource")
    args = parser.parse_args()
    frames = {name: read(getattr(args, name)) for name in ("list", "fade", "early", "weekly")}
    for name, box in (("no_title", (500,210,790,295)), ("no_tap", (500,596,780,681))):
        x1,y1,x2,y2 = box
        frames[name] = frames["weekly"].copy()
        frames[name][y1:y2,x1:x2] = 0
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_log_dir(tempfile.mkdtemp(prefix="mga-role-weekly-replay-"))
    resource = Resource()
    assert resource.post_bundle(args.resource).wait().succeeded
    c = Screens(frames)
    assert c.post_connection().wait().succeeded
    t = Tasker()
    assert t.bind(resource, c)
    assert resource.register_custom_action("角色要求执行并记录", Receipt(c))
    for mode in ("delayed", "early", "ordinary", "no_title", "no_tap", "stuck", "fade"):
        c.start, c.mode, c.clicks, c.returned = time.monotonic(), mode, [], False
        job = t.post_task(ENTRY, {
            WAIT: {"timeout": 1400}, POP: {"timeout": 1400}, RESUME: {"next": []}
        }).wait()
        d = job.get()
        trace = [t.get_node_detail(i).name for i in d.node_id_list] if d else []
        assert job.succeeded == (mode in ("delayed", "early", "ordinary")), (mode, trace)
        if job.succeeded:
            assert trace[-2:] == [LIST, RESUME], (mode, trace)
        assert len(c.clicks) == int(mode in ("delayed", "early", "stuck")), (mode, c.clicks)
        print(mode, "通过", c.clicks, flush=True)


if __name__ == "__main__":
    main()
