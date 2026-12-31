"""直接用本地 MaaFramework 实测大师联盟；不要与调试器任务同时运行。"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from maa.context import ContextEventSink
from maa.controller import AdbController
from maa.library import Library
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
            if name != self.last_node or "点击" in name:
                print(f"[节点] {name}", flush=True)
            self.last_node = name
            self.actions.append(name)
            if "点击" in name or name == "大师联盟_完成":
                save_image(context.tasker.controller, self.directory / f"{len(self.actions):04d}-{name}.png")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=r"C:\Program Files\Netease\MuMu\nx_main\adb.exe")
    parser.add_argument("--address", default="127.0.0.1:16384")
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--input-method", choices=("maatouch", "adb"), default="maatouch")
    parser.add_argument("--capture-only", action="store_true")
    parser.add_argument("--auto-formation", action="store_true")
    args = parser.parse_args()
    directory = ROOT / ".tmp" / "master-league-live" / datetime.now().strftime("%Y%m%d-%H%M%S")
    directory.mkdir(parents=True)
    print(f"[实测记录] {directory}", flush=True)
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    Tasker.set_log_dir(directory / "debug")
    Tasker.set_save_draw(True)
    Library.version()
    from maa.agent.agent_server import AgentServer

    sys.path.insert(0, str(ROOT / "agent"))
    with patch.object(AgentServer, "custom_action", lambda name: lambda cls: cls), patch.object(AgentServer, "custom_recognition", lambda name: lambda cls: cls):
        import MasterLeague as league

    from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum

    input_method = MaaAdbInputMethodEnum.Maatouch if args.input_method == "maatouch" else MaaAdbInputMethodEnum.AdbShell
    controller = AdbController(args.adb, args.address, MaaAdbScreencapMethodEnum.Encode, input_method)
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
    for name, callback in (("MasterLeague", league.MasterLeague()),):
        assert resource.register_custom_action(name, callback)
    for name, callback in (("MasterLeagueNumber", league.MasterLeagueNumber()), ("MasterLeaguePending", league.MasterLeaguePending())):
        assert resource.register_custom_recognition(name, callback)
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    events = LiveEvents(directory)
    tasker.add_context_sink(events)
    overrides = {
        "大师联盟_自动编制配置": {"enabled": args.auto_formation},
        "大师联盟_刷新配置": {"enabled": False},
    }
    job = tasker.post_task("大师联盟入口", overrides)
    started = time.monotonic()
    stopped = False
    last_capture = started
    try:
        while not job.done:
            now = time.monotonic()
            if (directory / "stop").exists() or now - started >= args.seconds:
                stopped = True
                print("[实测] 收到停止标记或达到本次时限，保留日志", flush=True)
                break
            if now - last_capture >= 15:
                save_image(controller, directory / "latest.png")
                runtime = league._runtimes.get(job.job_id)
                if runtime:
                    print(f"[状态] {runtime.state.phase}；{runtime.state.last_message}；已挑战 {[i + 1 for i in sorted(runtime.state.attempted)]}", flush=True)
                last_capture = now
            time.sleep(0.25)
    except KeyboardInterrupt:
        stopped = True
    finally:
        if not job.done:
            tasker.post_stop().wait()
        save_image(controller, directory / "final.png")
    completed = not stopped and job.succeeded and "大师联盟_完成" in events.actions
    result = {"completed": completed, "status": "succeeded" if job.succeeded else "failed", "stopped": stopped, "actions": events.actions, "seconds": round(time.monotonic() - started, 2)}
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[结果] {'正常完成' if completed else '未完成'}，记录：{directory}", flush=True)
    return 0 if completed else 1


if __name__ == "__main__":
    raise SystemExit(main())
