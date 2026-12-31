"""大师联盟短回调：节点负责轮询与点击，Python 只负责数字、决策及记录。"""

import json
import math
import re
import time
from copy import deepcopy
from dataclasses import dataclass

import numpy as np
from PIL import Image
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

from master_league_state import Command, LeagueSession, Opponent, Page, View


PREFIX = "大师联盟_"


def parse_options(raw):
    params = json.loads(raw or "{}")
    if not isinstance(params, dict):
        raise ValueError("大师联盟参数必须为 JSON 对象")
    result = {}
    for name in ("auto_formation", "retry_defeated"):
        value = params.get(name, False)
        if not isinstance(value, bool):
            raise ValueError(f"{name} 必须为布尔值")
        result[name] = value
    return result


def normalize_image(image):
    if image is None or image.ndim != 3 or image.shape[2] not in (3, 4):
        return None
    height, width = image.shape[:2]
    if height < 1 or abs(width / height - 16 / 9) > 0.01:
        return None
    image = image[:, :, :3]
    if (width, height) == (1280, 720):
        return np.ascontiguousarray(image)
    # 仅缩放通道，保持 Maa 的 BGR 顺序。控制器点击仍使用其截图坐标。
    return np.asarray(Image.fromarray(image).resize((1280, 720), Image.Resampling.LANCZOS)).copy()


def digit_image(crop, dark=False):
    """保留白色/金色数字，去掉小碎片；无法确定字形边界时返回未知。"""
    low, high = crop.min(axis=2), crop.max(axis=2)
    if dark:
        mask = (low < 160) & (high < 245)
    else:
        b, g, r = crop[:, :, 0], crop[:, :, 1], crop[:, :, 2]
        mask = ((low >= 180) & (high.astype(int) - low <= 50)) | ((r >= 210) & (g >= 160) & (b <= 160))
    height, width = mask.shape
    visited = np.zeros_like(mask)
    components = []
    for y, x in zip(*np.nonzero(mask)):
        if visited[y, x]:
            continue
        visited[y, x] = True
        stack, pixels = [(int(y), int(x))], []
        while stack:
            cy, cx = stack.pop()
            pixels.append((cy, cx))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
        ys, xs = zip(*pixels)
        if len(pixels) >= 8 and max(ys) - min(ys) >= 8:
            components.append((min(xs), min(ys), max(xs) + 1, max(ys) + 1, pixels))
    if not components:
        return None
    tallest = max(c[3] - c[1] for c in components)
    components = [c for c in components if c[3] - c[1] >= tallest * 0.85]
    if any(x == 0 or y == 0 or right >= width or bottom >= height or right - x > bottom - y for x, y, right, bottom, _ in components):
        return None
    binary = np.zeros((height, width), dtype=np.uint8)
    for *_, pixels in components:
        for y, x in pixels:
            binary[y, x] = 255
    left, top = min(c[0] for c in components), min(c[1] for c in components)
    right, bottom = max(c[2] for c in components), max(c[3] for c in components)
    return np.repeat(np.pad(binary[top:bottom, left:right], 4)[:, :, None], 3, axis=2)


class MaaLeagueVision:
    def __init__(self, context):
        self.context = context
        self.boxes = {}

    def match(self, name, image, roi=None):
        entry = PREFIX + name
        override = {entry: {"recognition": {"param": {"roi": roi}}}} if roi is not None else None
        result = self.context.run_recognition(entry, image, override)
        if result is None:
            raise RuntimeError(f"无法运行识别节点：{entry}")
        return result if result.hit else None

    def control(self, action, name, image, roi=None):
        result = self.match(name, image, roi)
        if result is not None and result.box is not None:
            self.boxes[action] = tuple(result.box)
            return True
        return False

    def number(self, image, roi, dark=False, max_value=None):
        x, y, w, h = roi
        crop = digit_image(image[y:y + h, x:x + w], dark)
        if crop is None:
            return None
        result = self.match("数字", crop, [0, 0, crop.shape[1], crop.shape[0]])
        best = result.best_result if result is not None else None
        text = re.sub(r"\s+", "", getattr(best, "text", ""))
        score = getattr(best, "score", 0)
        if not math.isfinite(score) or score < 0.9 or not re.fullmatch(r"[0-9]{1,7}", text):
            return None
        value = int(text)
        return value if max_value is None or value <= max_value else None

    def value(self, name, image):
        result = self.match(name, image)
        detail = getattr(result.best_result, "detail", {}) if result is not None else {}
        if isinstance(detail, str):
            detail = json.loads(detail)
        value = detail.get("value")
        return value if type(value) is int and value >= 0 else None

    def view(self, image, session, kind):
        self.boxes = {}
        if kind == "download":
            self.control("download", "下载按钮", image)
            return View("download", frozenset(self.boxes))
        if kind == "boost":
            self.control("dismiss_boost", "关卡情报", image)
            return View("boost", frozenset(self.boxes))
        if kind == "result":
            self.control("return", "结算返回", image)
            return View("result", frozenset(self.boxes))
        if kind == "continue":
            self.control("continue", "继续提示", image)
            return View("continue", frozenset(self.boxes))
        if kind == "refresh_dialog":
            self.control("confirm_refresh", "变更确认", image)
            return View(
                "refresh_dialog", frozenset(self.boxes),
                remaining=self.value("弹窗变更次数", image),
                discard_points=self.value("舍弃积分", image),
            )
        if kind == "preparation":
            self.control("challenge", "挑战", image)
            self.control("back", "返回", image)
            return View("preparation", frozenset(self.boxes), remaining=self.value("挑战次数", image))
        if kind == "opponents":
            opponents = []
            for index in range(5):
                victory = self.match(f"对手{index + 1}胜利", image) is not None
                defeat = self.match(f"对手{index + 1}败北", image) is not None
                points = None if victory else self.value(f"对手{index + 1}积分", image)
                opponents.append(Opponent(points, victory, defeat))
            page = Page(tuple(opponents), self.value("列表变更次数", image))
            self.control("battle", "对战", image)
            self.control("back", "返回", image)
            for index in range(5):
                self.control(f"refresh_{index}", f"对手{index + 1}刷新", image)
            if page.consistent and ("battle" in self.boxes or all(o.victory for o in opponents)):
                return View("opponents", frozenset(self.boxes), page)
            return View()
        if kind == "empty_formation":
            self.control("confirm_empty", "空位确认", image)
            return View("empty_formation", frozenset(self.boxes))
        if kind == "auto_dialog":
            self.control("confirm_auto", "自动编制确认", image)
            return View("auto_dialog", frozenset(self.boxes))
        if kind == "formation":
            self.control("auto_form", "自动编制按钮", image)
            self.control("confirm_formation", "编制确认", image)
            return View("formation", frozenset(self.boxes))
        if kind == "league":
            self.control("opponents", "选择对手", image)
            self.control("open_formation", "编制按钮", image)
            return View("league", frozenset(self.boxes))
        if kind == "battle":
            self.control("skip", "跳过", image)
            return View("battle", frozenset(self.boxes))
        if kind == "stage":
            self.control("league_entry", "联盟入口", image)
            return View("stage", frozenset(self.boxes))
        if kind == "home":
            self.control("stage", "关卡入口", image)
            return View("home", frozenset(self.boxes))
        return View()

@dataclass
class LeagueRuntime:
    state: LeagueSession
    pending: Command | None = None
    candidate: LeagueSession | None = None
    last_status: str = ""
    last_report: float = 0


_runtimes: dict[int, LeagueRuntime] = {}


def runtime_for(argv):
    runtime = _runtimes.get(argv.task_detail.task_id)
    if runtime is None:
        raise RuntimeError("大师联盟会话未初始化，请从“大师联盟入口”启动完整流程")
    return runtime


@AgentServer.custom_recognition("MasterLeagueNumber")
class MasterLeagueNumber(CustomRecognition):
    def analyze(self, context, argv):
        params = json.loads(argv.custom_recognition_param or "{}")
        x, y, w, h = argv.roi
        image = argv.image
        if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > image.shape[1] or y + h > image.shape[0]:
            return self.AnalyzeResult(None, {"value": None, "reason": "数字 ROI 超出截图"})
        value = MaaLeagueVision(context).number(image, (x, y, w, h), dark=params.get("dark_ink", False), max_value=params.get("max_value"))
        return self.AnalyzeResult(tuple(argv.roi) if value is not None else None, {"value": value, "roi": list(argv.roi)})


@AgentServer.custom_recognition("MasterLeaguePending")
class MasterLeaguePending(CustomRecognition):
    def analyze(self, context, argv):
        params = json.loads(argv.custom_recognition_param or "{}")
        action = params.get("action")
        runtime = _runtimes.get(argv.task_detail.task_id)
        if runtime is None:
            return self.AnalyzeResult(None, {"reason": "会话未初始化，请从大师联盟入口启动", "requested_action": action})
        command = runtime.pending

        def reject(reason, **evidence):
            return self.AnalyzeResult(None, {
                "reason": reason,
                "requested_action": action,
                "pending_action": command.action if command is not None else None,
                "phase": runtime.state.phase,
                "target": runtime.state.target + 1 if runtime.state.target >= 0 else None,
                "attempted": sorted(i + 1 for i in runtime.state.attempted),
                **evidence,
            })

        if action == "wait":
            accepted = command is None
        else:
            accepted = command is not None and command.action == action
            if accepted and "target" in params:
                accepted = command.target == params["target"]
        if not accepted:
            return reject("当前没有待执行动作" if command is None else "待执行动作或目标与当前节点不一致")
        if action not in ("wait", "done") and argv.image.shape[:2] != (720, 1280):
            return reject("截图尺寸不是 1280×720", image_shape=list(argv.image.shape))
        # 决策与点击是不同节点；点击前用新帧再次确认数字与结果。
        vision = MaaLeagueVision(context)
        if action == "challenge":
            remaining = vision.value("挑战次数", argv.image)
            if remaining is None or not 1 <= remaining <= 5:
                return reject("挑战次数未知或不足，未允许点击挑战", remaining=remaining)
        elif action == "confirm_refresh":
            remaining = vision.value("弹窗变更次数", argv.image)
            if remaining is None or not 1 <= remaining <= 5 or vision.value("舍弃积分", argv.image) is None:
                return reject("变更次数或舍弃积分未可靠确认", remaining=remaining)
        elif action == "select":
            number = command.target + 1
            if vision.value(f"对手{number}积分", argv.image) != 0 or vision.match(f"对手{number}胜利", argv.image) is not None or vision.match(f"对手{number}败北", argv.image) is not None:
                return reject("目标未可靠确认为零分且尚未挑战", selected_target=number)
        elif action == "refresh":
            if vision.match(f"对手{command.target + 1}败北", argv.image) is None:
                return reject("目标没有明确的败北标记")
        elif action == "skip" and vision.match("结算标题", argv.image) is not None:
            return reject("已出现结算，不再点击 SKIP")
        return self.AnalyzeResult((0, 0, 1, 1), {
            "action": action, "phase": runtime.state.phase,
            "target": runtime.state.target + 1 if runtime.state.target >= 0 else None,
            "attempted": sorted(i + 1 for i in runtime.state.attempted),
        })


@AgentServer.custom_action("MasterLeague")
class MasterLeague(CustomAction):
    def run(self, context, argv):
        try:
            params = json.loads(argv.custom_action_param or "{}")
            operation = params.get("op", "init")
            if operation == "init":
                options = parse_options(argv.custom_action_param)
                for name, node in (("auto_formation", "自动编制配置"), ("retry_defeated", "刷新配置")):
                    config = context.get_node_data(PREFIX + node)
                    if config is None:
                        raise RuntimeError(f"缺少选项配置节点：{PREFIX + node}")
                    options[name] = options[name] or config.get("enabled", False)
                _runtimes[argv.task_detail.task_id] = LeagueRuntime(LeagueSession(**options))
                print("[大师联盟] 会话已初始化，交由 Pipeline 逐节点执行", flush=True)
                return True
            runtime = runtime_for(argv)
            if operation == "observe":
                image = normalize_image(context.tasker.controller.cached_image)
                candidate = deepcopy(runtime.state)
                view = MaaLeagueVision(context).view(image, candidate, params["kind"]) if image is not None else View()
                command = candidate.step(view)
                if command is None:
                    runtime.state = candidate
                runtime.pending, runtime.candidate = command, candidate if command is not None else None
                status = command.message if command is not None else candidate.last_message
                if status != runtime.last_status or time.monotonic() - runtime.last_report >= 120:
                    print(f"[大师联盟] {status}；阶段 {runtime.state.phase}", flush=True)
                    runtime.last_status, runtime.last_report = status, time.monotonic()
            elif operation in ("commit", "uncertain"):
                if runtime.pending is None or runtime.candidate is None:
                    raise RuntimeError("没有待记录的节点动作")
                runtime.state = runtime.candidate
                message = runtime.pending.message
                runtime.pending = runtime.candidate = None
                if operation == "uncertain":
                    message += "；点击结果不明，保留消费记录，不重发"
                print(f"[大师联盟] {message}", flush=True)
            elif operation == "retry":
                runtime.pending = runtime.candidate = None
                runtime.state.previous = None
                if time.monotonic() - runtime.last_report >= 120:
                    print(f"[大师联盟] 保留阶段 {runtime.state.phase}，继续轮询已知页面", flush=True)
                    runtime.last_report = time.monotonic()
            elif operation == "finish":
                print(f"[大师联盟] {runtime.pending.message if runtime.pending else runtime.state.last_message}", flush=True)
                _runtimes.pop(argv.task_detail.task_id, None)
            else:
                raise ValueError(f"未知大师联盟操作：{operation}")
            return True
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [大师联盟] {exc}", flush=True)
            return False
