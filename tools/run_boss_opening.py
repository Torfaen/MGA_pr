"""从当前 BOSS 难度页实测开荒流程，保存节点、截图和结果。"""

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image
from maa.context import ContextEventSink
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker

ROOT = Path(__file__).resolve().parents[1]


def save_image(controller, path):
    image = controller.cached_image
    if image is not None:
        Image.fromarray(np.asarray(image)[:, :, ::-1]).save(path)


class LiveEvents(ContextEventSink):
    def __init__(self, directory):
        self.directory = directory
        self.actions = []
        self.last_node = None

    def on_raw_notification(self, context, msg, details):
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"time": datetime.now().isoformat(), "event": msg, **details}, ensure_ascii=False) + "\n")
        if msg == "Node.Action.Starting":
            name = details.get("name", "")
            if name != self.last_node:
                print(f"[节点] {name}", flush=True)
            node = context.get_node_data(name) or {}
            action = node.get("action", {})
            action_type = action.get("type") if isinstance(action, dict) else action
            if action_type in ("Click", "Swipe") or name == "BOSS挑战开荒_完成":
                save_image(context.tasker.controller, self.directory / f"{len(self.actions):04d}-{name}.png")
            self.last_node = name
            self.actions.append(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=r"C:\Program Files\Netease\MuMu\nx_main\adb.exe")
    parser.add_argument("--address", default="127.0.0.1:16384")
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--capture-only", action="store_true")
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("--seconds 必须大于 0")
    directory = ROOT / ".tmp" / "boss-opening-live" / datetime.now().strftime("%Y%m%d-%H%M%S")
    directory.mkdir(parents=True)
    print(f"[实测记录] {directory}", flush=True)
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_log_dir(directory / "debug")
    Tasker.set_save_draw(True)
    controller = AdbController(args.adb, args.address, MaaAdbScreencapMethodEnum.Encode, MaaAdbInputMethodEnum.Maatouch)
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("ADB 控制器连接失败")
    controller.set_screenshot_target_short_side(720)
    if not controller.post_screencap().wait().succeeded:
        raise RuntimeError("截图失败")
    save_image(controller, directory / "initial.png")
    if args.capture_only:
        return 0
    resource = Resource()
    resource.use_cpu()
    if not resource.post_bundle(ROOT / "assets/resource").wait().succeeded:
        raise RuntimeError("资源加载失败")
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    events = LiveEvents(directory)
    tasker.add_context_sink(events)
    job = tasker.post_task("BOSS挑战开荒入口")
    started = last_capture = time.monotonic()
    stopped = False
    try:
        while not job.done:
            now = time.monotonic()
            if (directory / "stop").exists() or now - started >= args.seconds:
                stopped = True
                break
            if now - last_capture >= 10:
                save_image(controller, directory / "latest.png")
                last_capture = now
            time.sleep(0.25)
    except KeyboardInterrupt:
        stopped = True
    finally:
        if not job.done:
            tasker.post_stop().wait()
        save_image(controller, directory / "final.png")
    completed = not stopped and job.succeeded and "BOSS挑战开荒_完成" in events.actions
    result = {
        "completed": completed,
        "status": "succeeded" if job.succeeded else "failed",
        "stopped": stopped,
        "actions": events.actions,
        "seconds": round(time.monotonic() - started, 2),
    }
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[结果] {'正常完成' if completed else '未完成'}，记录：{directory}", flush=True)
    return 0 if completed else 1


if __name__ == "__main__":
    raise SystemExit(main())
