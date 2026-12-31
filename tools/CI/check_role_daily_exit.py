"""用实际基地、主页截图回放角色要求结束后的日常调度。"""
import argparse
from pathlib import Path
import tempfile

import numpy as np
from PIL import Image
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROLE = "日常_角色要求"
BASE = "日常_角色要求后从基地返回"
HOME = "日常_角色要求后确认主页"
END = "结束出口"


def read(path):
    with Image.open(path) as source:
        return np.asarray(source.convert("RGB").resize((1280, 720)))[:, :, ::-1].copy()


class Replay(CustomController):
    def __init__(self, base, home):
        super().__init__()
        self.base, self.home = base, home

    def connect(self): return True
    def request_uuid(self): return "offline-role-daily-exit"
    def get_features(self): return 0
    def screencap(self): return self.frame
    def click(self, x, y):
        self.clicks.append((x, y))
        if len(self.clicks) != 1 or not (75 <= x <= 187 and 653 <= y <= 713):
            return False
        if self.mode != "button_stuck":
            self.frame = self.home
        return True


class FinishRole(CustomAction):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def run(self, context, argv):
        c = self.controller
        c.visits += 1
        if c.mode == "role_failed":
            return False
        if c.mode == "already_home":
            return True
        if c.mode in ("only_rank", "only_menu"):
            c.frame = c.home.copy()
            if c.mode == "only_rank":
                c.frame[646:715, 610:718] = 0
            else:
                c.frame[5:70, 12:144] = 0
            return True
        c.frame = c.base.copy()
        if c.mode == "missing_title":
            c.frame[0:66, 6:230] = 0
        if c.mode == "missing_button":
            c.frame[650:720, 74:190] = 0
        if c.mode == "more_daily":
            # A pending selected task must still be reached by the original dispatcher.
            return context.override_pipeline({"进入商店": {"enabled": True, "action": "DoNothing", "next": [END]}})
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("home", type=Path)
    parser.add_argument("--resource", type=Path, default=Path(__file__).resolve().parents[2] / "assets/resource")
    args = parser.parse_args()
    Tasker.set_log_dir(tempfile.mkdtemp(prefix="mga-role-daily-exit-"))
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    resource = Resource()
    assert resource.post_bundle(args.resource).wait().succeeded
    c = Replay(read(args.base), read(args.home))
    assert c.post_connection().wait().succeeded
    tasks = Tasker()
    assert tasks.bind(resource, c)
    assert resource.register_custom_action("运行子任务", FinishRole(c))
    for mode in ("base", "already_home", "more_daily", "missing_title", "missing_button",
                 "only_rank", "only_menu", "button_stuck", "role_failed"):
        c.mode, c.visits, c.clicks, c.frame = mode, 0, [], c.home
        job = tasks.post_task("日常任务入口", {
            ROLE: {"enabled": True, "timeout": 1900}, BASE: {"timeout": 1900},
        }).wait()
        d = job.get()
        names = [tasks.get_node_detail(i).name for i in d.node_id_list] if d else []
        if mode in ("base", "already_home", "more_daily"):
            assert job.succeeded and HOME in names and END in names, (mode, names)
            assert names.index(HOME) < len(names)-1 and names[names.index(HOME)+1] == "主画面检测", names
            assert ("进入商店" in names) == (mode == "more_daily"), names
        else:
            assert not job.succeeded and END not in names, (mode, names)
        assert c.visits == 1, (mode, c.visits)
        assert len(c.clicks) == int(mode in ("base", "more_daily", "button_stuck")), (mode, c.clicks)
        print(mode, "通过", c.clicks, flush=True)


if __name__ == "__main__":
    main()
