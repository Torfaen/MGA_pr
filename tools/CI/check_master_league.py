"""用真实 MaaFramework 离线验证大师联盟资源、OCR、选项合并和停止。

不连接 ADB；控制器拒绝任何实际点击。运行：python tools/CI/check_master_league.py
"""

import hashlib
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from maa.controller import CustomController
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker
from maa.library import Library

# 先初始化本地 Framework；导入生产 Agent 模块时不可切换为远程代理库。
Tasker.set_stdout_level(LoggingLevelEnum.Off)
Library.version()
from maa.agent.agent_server import AgentServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
with patch.object(AgentServer, "custom_action", lambda name: lambda cls: cls), patch.object(AgentServer, "custom_recognition", lambda name: lambda cls: cls):
    import MasterLeague as league


class OfflineController(CustomController):
    def connect(self):
        return True

    def request_uuid(self):
        return "master-league-offline"

    def get_features(self):
        return 0

    def screencap(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def click(self, x, y):
        raise AssertionError("离线检查不允许点击")


class PipelineController(OfflineController):
    """点击只改变内存中的页面，用于验证原生节点连接。"""

    def __init__(self, refresh=False, lose_ack=False, exhaust_before_click=False, download=False, lose_download_ack=False, start_prepared=False, start_battle=False, lose_skip_click=False):
        super().__init__()
        self.scene = "battle" if start_battle else "preparation" if start_prepared else "opponents"
        self.selected = 2 if start_battle else -1
        self.points = [10 if refresh else 0] * 5
        self.results = ["defeat" if refresh else ""] * 5
        self.remaining = 5
        self.lose_ack = lose_ack
        self.exhaust_before_click = exhaust_before_click
        self.challenge_reads = 0
        self.clicks = []
        self.download = download
        self.lose_download_ack = lose_download_ack
        self.download_frames = 0
        self.lose_skip_click = lose_skip_click

    def screencap(self):
        if self.scene == "downloading":
            self.download_frames += 1
            if self.download_frames >= 8:
                self.scene = "battle"
        return super().screencap()

    def click(self, x, y):
        if self.scene == "opponents" and 240 <= y <= 300:
            self.selected = min(range(5), key=lambda i: abs(x - round((143 + 286 * i) * 2 / 3)))
            action = "select"
        # 第五个刷新框从 x=883 起，宽 58，覆盖到 940。对战框从 970 起。
        elif self.scene == "opponents" and y >= 580 and x < 970:
            self.selected = min(range(5), key=lambda i: abs(x - (round((180 + 286 * i) * 2 / 3) + 29)))
            self.scene, action = "refresh_dialog", "refresh"
        elif self.scene == "opponents":
            self.scene, action = "preparation", "battle"
        elif self.scene == "preparation" and x < 200 and y < 100:
            self.scene, action = "opponents", "back_to_opponents"
        elif self.scene == "preparation":
            self.scene, action = "download" if self.download else "battle", "challenge"
        elif self.scene == "download":
            self.scene, action = "downloading", "download"
            self.download_frames = 0
        elif self.scene == "battle":
            if self.lose_skip_click:
                self.lose_skip_click = False
                self.clicks.append(("skip_ignored", self.selected))
                return True
            self.results[self.selected] = "victory"
            self.points[self.selected] = 100
            self.scene, action = "result", "skip"
        elif self.scene == "result":
            self.scene, action = "opponents", "return"
        elif self.scene == "refresh_dialog":
            self.points[self.selected], self.results[self.selected] = 0, ""
            self.remaining -= 1
            self.scene, action = "opponents", "confirm_refresh"
        else:
            raise AssertionError((self.scene, x, y))
        self.clicks.append((action, self.selected))
        if self.lose_download_ack and action == "download":
            self.lose_download_ack = False
            return False
        if self.lose_ack and action in ("challenge", "confirm_refresh"):
            self.lose_ack = False
            return False
        return True


class FixtureRecognition(CustomRecognition):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def analyze(self, context, argv):
        name = json.loads(argv.custom_recognition_param)["name"]
        controller = self.controller
        scene = controller.scene
        page_nodes = {
            "对手页标题": "opponents", "结算标题": "result", "准备标题": "preparation",
            "变更标题": "refresh_dialog", "跳过": "battle", "对战": "opponents",
            "挑战": "preparation", "结算返回": "result", "返回": "opponents", "变更确认": "refresh_dialog",
        }
        boxes = {"对战": (970, 550, 240, 80), "挑战": (1040, 640, 80, 45), "跳过": (970, 20, 120, 55), "结算返回": (1000, 620, 240, 80), "变更确认": (700, 630, 240, 80), "下载按钮": (740, 550, 60, 35), "返回": (30, 10, 70, 40)}
        detail = {}
        box = boxes.get(name, (140, 5, 180, 40))
        hit = name in page_nodes and scene == page_nodes[name]
        if name == "返回":
            hit = scene in ("opponents", "preparation")
        if name in ("下载标题", "下载提示", "下载按钮"):
            hit = scene in ("download", "downloading")
        if name in ("列表变更次数", "弹窗变更次数", "舍弃积分", "挑战次数"):
            value = controller.points[controller.selected] if name == "舍弃积分" else controller.remaining
            if name == "挑战次数":
                controller.challenge_reads += 1
                value = 0 if controller.exhaust_before_click and controller.challenge_reads > 1 else 5
            detail, hit = {"value": value}, True
        for i in range(5):
            if name == f"对手{i + 1}积分":
                detail, hit = {"value": controller.points[i]}, scene == "opponents"
            elif name == f"对手{i + 1}胜利":
                hit = scene == "opponents" and controller.results[i] == "victory"
            elif name == f"对手{i + 1}败北":
                hit = scene == "opponents" and controller.results[i] == "defeat"
            elif name == f"对手{i + 1}刷新":
                hit = scene == "opponents"
                box = (round((180 + i * 286) * 2 / 3), 580, 58, 58)
        return self.AnalyzeResult(box if hit else None, detail)


class NodeEvents(ContextEventSink):
    def __init__(self):
        self.events = []

    def on_raw_notification(self, context, msg, details):
        self.events.append((msg, details.get("name")))


def check_pipeline(resource, refresh=False, lose_ack=False, exhaust_before_click=False, download=False, lose_download_ack=False, start_prepared=False, start_battle=False, lose_skip_click=False):
    controller = PipelineController(refresh, lose_ack, exhaust_before_click, download, lose_download_ack, start_prepared, start_battle, lose_skip_click)
    assert controller.post_connection().wait().status.succeeded
    tasker, events = Tasker(), NodeEvents()
    assert tasker.bind(resource, controller)
    tasker.add_context_sink(events)
    fixture = FixtureRecognition(controller)
    assert resource.register_custom_recognition("MasterLeagueFixture", fixture)
    nodes = json.loads((ROOT / "assets/resource/pipeline/大师联盟.json").read_text("utf-8"))
    overrides = {}
    for name, node in nodes.items():
        overrides[name] = {"pre_delay": 0, "post_delay": 0, "rate_limit": 1, "timeout": 100}
        params = node.get("recognition", {}).get("param", {})
        if node.get("recognition", {}).get("type") in ("TemplateMatch", "OCR") or params.get("custom_recognition") == "MasterLeagueNumber" or name == "大师联盟_对手页标题":
            overrides[name]["recognition"] = {"type": "Custom", "param": {"custom_recognition": "MasterLeagueFixture", "custom_recognition_param": {"name": name.removeprefix(league.PREFIX)}}}
    overrides["大师联盟_自动编制配置"]["enabled"] = False
    overrides["大师联盟_刷新配置"]["enabled"] = refresh
    job = tasker.post_task("大师联盟入口", overrides)
    deadline = time.monotonic() + 20
    while not job.done and time.monotonic() < deadline:
        time.sleep(0.01)
    if not job.done:
        tasker.post_stop().wait()
        raise AssertionError(("节点流程未结束", controller.clicks, events.events[-12:]))
    assert job.status.succeeded, events.events[-12:]
    starts = [name for event, name in events.events if event == "Node.Action.Starting"]
    assert "大师联盟_读取对手列表" in starts
    assert "大师联盟_完成" in starts
    if exhaust_before_click:
        assert not any(action == "challenge" for action, _ in controller.clicks), controller.clicks
        assert "大师联盟_未发送重试" in starts, starts
    else:
        expected = [1, 3, 0, 4] if start_battle else [2, 1, 3, 0, 4]
        assert [target for action, target in controller.clicks if action == "challenge"] == expected, controller.clicks
        assert starts.count("大师联盟_点击挑战") == len(expected)
        if start_battle:
            assert controller.clicks[0] == ("skip_ignored" if lose_skip_click else "skip", 2), controller.clicks
            assert starts.count("大师联盟_点击SKIP") == 5 + int(lose_skip_click), starts
        if refresh:
            assert sum(action == "confirm_refresh" for action, _ in controller.clicks) == 5
            assert "大师联盟_点击确认变更" in starts
        if lose_ack:
            assert "大师联盟_记录动作结果不明" in starts
        if download:
            assert sum(action == "download" for action, _ in controller.clicks) == 5, controller.clicks
            assert starts.count("大师联盟_点击下载") == 5, starts
            assert starts.count("大师联盟_观察下载") > 5, "未验证下载弹窗持续显示时的去重"
            if lose_download_ack:
                assert "大师联盟_记录动作结果不明" in starts
        if start_prepared:
            assert controller.clicks[0][0] == "back_to_opponents", controller.clicks
            assert starts.index("大师联盟_点击准备页返回") < starts.index("大师联盟_点击挑战"), starts
    print(f"原生节点链通过：刷新={refresh}，点击回执丢失={lose_ack}，点击前次数归零={exhaust_before_click}，下载={download}，下载回执丢失={lose_download_ack}，准备页启动={start_prepared}，战斗中启动={start_battle}，首次SKIP被忽略={lose_skip_click}")


class RecognitionChecks(CustomAction):
    def __init__(self):
        super().__init__()
        self.failure = None
        self.checked = 0

    def run(self, context, argv):
        try:
            nodes = json.loads((ROOT / "assets/resource/pipeline/大师联盟.json").read_text("utf-8"))
            for name, node in nodes.items():
                params = node.get("recognition", {}).get("param", {})
                templates = params.get("template", [])
                if isinstance(templates, str):
                    templates = [templates]
                for template in templates:
                    rgb = np.array(Image.open(ROOT / "assets/resource/image" / template).convert("RGB"))
                    h, w = rgb.shape[:2]
                    roi = params.get("roi", [100, 100, w + 4, h + 4])
                    assert w <= roi[2] and h <= roi[3], (name, (w, h), roi)
                    x, y = roi[0] + 1, roi[1] + 1
                    image = np.zeros((720, 1280, 3), dtype=np.uint8)
                    image[y:y + h, x:x + w] = rgb[:, :, ::-1]
                    result = context.run_recognition(name, image, {name: {"recognition": {"param": {"roi": roi}}}})
                    assert result is not None and result.hit, name
                    blank = context.run_recognition(name, np.zeros_like(image), {name: {"recognition": {"param": {"roi": roi}}}})
                    assert blank is not None and not blank.hit, f"空白画面误识别：{name}"
                    self.checked += 1
            vision = league.MaaLeagueVision(context)
            assert vision.number(np.zeros((44, 160, 3), dtype=np.uint8), [0, 0, 160, 44]) is None
            font = ImageFont.truetype("arial.ttf", 25)
            for text in ("0", "5", "12345"):
                image = Image.new("RGB", (160, 44))
                ImageDraw.Draw(image).text((6, 2), text, font=font, fill="white")
                value = vision.number(np.asarray(image), [0, 0, 160, 44])
                assert value == int(text), (text, value)
                self.checked += 1
            # 通过实际 CustomRecognition 验证 JSON 中的绝对 ROI、暗色字和上限。
            for name, text, dark, expected in (
                ("挑战次数", "0", False, 0), ("挑战次数", "5", False, 5),
                ("挑战次数", "9", False, None), ("弹窗变更次数", "5", True, 5),
                ("对手3积分", "12345", False, 12345),
            ):
                x, y, w, h = nodes[league.PREFIX + name]["recognition"]["param"]["roi"]
                image = Image.new("RGB", (1280, 720))
                draw = ImageDraw.Draw(image)
                if dark:
                    draw.rectangle((x, y, x + w - 1, y + h - 1), fill="white")
                draw.text((x + 3, y - 2), text, font=ImageFont.truetype("arial.ttf", 22), fill="black" if dark else "white")
                value = vision.value(name, np.asarray(image))
                assert value == expected, (name, text, value)
                self.checked += 1
            assert league.normalize_image(np.zeros((1080, 1920, 3), dtype=np.uint8)).shape == (720, 1280, 3)
            assert league.normalize_image(np.zeros((720, 1200, 3), dtype=np.uint8)) is None
            league._runtimes[argv.task_detail.task_id] = league.LeagueRuntime(league.LeagueSession())
            gate = context.run_recognition("大师联盟_允许点击挑战", np.zeros((720, 1280, 3), dtype=np.uint8))
            assert gate is not None and not gate.hit
            rejected = gate.raw_detail["all"][0]["detail"]
            assert rejected["phase"] == "reading" and rejected["pending_action"] is None and rejected["reason"]
            league._runtimes.pop(argv.task_detail.task_id)
            assert league.parse_options('{"retry_defeated":false}')["retry_defeated"] is False
            try:
                league.parse_options('{"retry_defeated":"false"}')
                raise AssertionError("字符串布尔值不应被接受")
            except ValueError:
                pass
            return True
        except Exception as exc:
            self.failure = exc
            return False


def main():
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    resource = Resource()
    resource.use_cpu()
    assert resource.post_bundle(ROOT / "assets/resource").wait().status.succeeded
    assert resource.register_custom_action("MasterLeague", league.MasterLeague())
    assert resource.register_custom_recognition("MasterLeagueNumber", league.MasterLeagueNumber())
    assert resource.register_custom_recognition("MasterLeaguePending", league.MasterLeaguePending())
    interface = json.loads((ROOT / "interface.json").read_text("utf-8"))
    for option in ("大师联盟自动编制", "大师联盟刷新败北对手"):
        enabled = next(c for c in interface["option"][option]["cases"] if c["name"] == "开启")
        assert resource.override_pipeline(enabled["pipeline_override"])
    assert resource.get_node_data("大师联盟_自动编制配置")["enabled"]
    assert resource.get_node_data("大师联盟_刷新配置")["enabled"]
    folder = ROOT / "assets/resource/image/大师联盟"
    manifest = json.loads((folder / "sources.json").read_text("utf-8"))
    for name, identity in manifest["files"].items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == identity["sha256"]
    controller = OfflineController()
    assert controller.post_connection().wait().status.succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    checks = RecognitionChecks()
    assert resource.register_custom_action("MasterLeagueOfflineChecks", checks)
    result = tasker.post_task("大师联盟离线检查", {
        "大师联盟离线检查": {"action": {"type": "Custom", "param": {"custom_action": "MasterLeagueOfflineChecks"}}}
    }).wait()
    if checks.failure is not None:
        raise checks.failure
    assert result.status.succeeded
    # 轮询由 Pipeline 执行；入口回调必须已经返回，停止不依赖 Python 长循环。
    events = NodeEvents()
    tasker.add_context_sink(events)
    job = tasker.post_task("大师联盟入口")
    deadline = time.monotonic() + 5
    while ("Node.Action.Succeeded", "大师联盟入口") not in events.events and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ("Node.Action.Succeeded", "大师联盟入口") in events.events, "初始化回调未返回"
    started = time.monotonic()
    tasker.post_stop().wait()
    job.wait()
    assert time.monotonic() - started < 3, "Pipeline 未及时响应中止"
    check_pipeline(resource)
    check_pipeline(resource, lose_ack=True)
    check_pipeline(resource, refresh=True, lose_ack=True)
    check_pipeline(resource, exhaust_before_click=True)
    check_pipeline(resource, download=True)
    check_pipeline(resource, download=True, lose_download_ack=True)
    check_pipeline(resource, start_prepared=True)
    check_pipeline(resource, start_battle=True)
    check_pipeline(resource, start_battle=True, lose_skip_click=True)
    print(f"大师联盟离线检查通过：{checks.checked} 项模板/OCR、空白画面负例、23 个素材校验、选项组合及原生节点执行。")


if __name__ == "__main__":
    main()
