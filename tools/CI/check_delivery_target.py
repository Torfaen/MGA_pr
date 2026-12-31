"""Replay the Dom/Rick Dom delivery with real Maa recognition and an offline controller."""

import argparse
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
with patch("maa.library.Library.open"), patch(
    "maa.agent.agent_server.AgentServer.custom_action", side_effect=lambda name: lambda cls: cls
):
    import RoleRequirementDelivery as delivery
from role_delivery_target import bulk_name_matches, remember_badge, selected_name_matches


def load_image(path):
    with Image.open(path) as source:
        return np.asarray(source.convert("RGB").resize((1280, 720)))[:, :, ::-1].copy()


class Screens(CustomController):
    def __init__(self, frames):
        super().__init__()
        self.frames = frames
        self.screen = "map"
        self.mode = "correct"
        self.clicks = []

    def connect(self): return True
    def request_uuid(self): return "offline-delivery-target"
    def get_features(self): return 0
    def screencap(self): return self.frames[self.screen]

    def click(self, x, y):
        self.clicks.append((self.screen, x, y))
        if self.screen == "map" and 590 <= x <= 820 and 213 <= y <= 353:
            self.screen = "wrong_selected" if self.mode == "wrong_selected" else "selected"
        elif self.screen == "selected" and 1040 <= x <= 1265 and 610 <= y <= 700:
            self.screen = "wrong_bulk" if self.mode == "wrong_bulk" else "bulk"
        elif self.screen in ("wrong_selected", "wrong_bulk", "selected") and 410 < x < 625 and 634 < y < 700:
            self.screen = "selected" if self.screen == "wrong_bulk" else "map"
        else:
            raise AssertionError(("unexpected click", self.screen, x, y))
        return True


class RunChecks(CustomAction):
    def __init__(self, screens):
        super().__init__()
        self.screens = screens
        self.outcomes = []

    def run(self, context, argv):
        frames = self.screens.frames
        name = "里克·大魔"
        assert remember_badge(context, frames["source"], "大魔") is None
        assert selected_name_matches(context, frames["wrong_selected"], "大魔")
        assert not selected_name_matches(context, frames["selected"], "大魔")
        assert not bulk_name_matches(context, frames["bulk"], "大魔")
        delivery._target_badge = remember_badge(context, frames["source"], name)
        assert delivery._target_badge is not None
        delivery._target_name = name
        delivery._target_unit_id = "1001001400"
        with Image.open(delivery._UNIT_LIBRARY / "koma/ogk_g0010u01400.png") as koma:
            delivery._target_koma_image = koma.convert("RGBA")
        for mode, expected, screens in (
            ("correct", True, ["map", "selected"]),
            ("wrong_selected", False, ["map", "wrong_selected"]),
            ("wrong_bulk", False, ["map", "selected", "wrong_bulk", "selected"]),
        ):
            self.screens.mode, self.screens.screen = mode, "map"
            self.screens.clicks.clear()
            ok = delivery.RoleRequirementDeliverySelectTarget().run(context, argv)
            assert ok is expected, (mode, ok)
            assert [s for s, _, _ in self.screens.clicks] == screens, self.screens.clicks
            self.outcomes.append((mode, self.screens.clicks.copy()))
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "map", "selected", "wrong_selected", "bulk"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--wrong-bulk", type=Path)
    args = parser.parse_args()
    frames = {k: load_image(v) for k, v in vars(args).items() if v}
    if "wrong_bulk" not in frames:
        # Erase the target's name; the page title, material and routes stay visible.
        frames["wrong_bulk"] = frames["bulk"].copy()
        frames["wrong_bulk"][135:177, 203:699] = frames["bulk"][140, 690]

    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_log_dir(tempfile.mkdtemp(prefix="mga-delivery-target-"))
    resource = Resource()
    assert resource.post_bundle(ROOT / "assets/resource").wait().succeeded
    controller = Screens(frames)
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    checks = RunChecks(controller)
    assert resource.register_custom_action("CheckDeliveryTarget", checks)
    job = tasker.post_task("CheckDeliveryTarget", {
        "CheckDeliveryTarget": {"action": {"type": "Custom", "param": {"custom_action": "CheckDeliveryTarget"}}}
    }).wait()
    assert job.succeeded and len(checks.outcomes) == 3
    for mode, clicks in checks.outcomes:
        print(mode, clicks)


if __name__ == "__main__":
    main()
