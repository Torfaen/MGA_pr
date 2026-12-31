import re
import time
from collections import Counter
from dataclasses import dataclass
from statistics import median

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction


_PICK = "强敌来袭：选择强敌来袭"
_ABSENT = "强敌来袭：普通活动未找到"
_HEADER = "强敌来袭：事件列表标题"
_TEXT = "强敌来袭：活动列表文字"
_ROI = [0, 72, 253, 451]  # The history-stage banner below the divider never scrolls.
_SIMPLE = str.maketrans("強敵來襲特務", "强敌来袭特务")


@dataclass
class ListPage:
    found: bool
    anchors: dict
    short: bool = False
    ambiguous: bool = False


def _has_empty_tail(image, last_line):
    # A non-scrolling short list must show a complete card boundary followed
    # by clear space. Plain-looking art alone does not establish the bottom.
    if last_line > 418:
        return False
    area = image[72:523, 40:219, :3].astype(np.float32)
    gray = area @ np.array([0.114, 0.587, 0.299], dtype=np.float32)
    across = np.abs(np.diff(gray, axis=1, prepend=gray[:, :1]))
    down = np.abs(np.diff(gray, axis=0, prepend=gray[:1]))
    edges = np.maximum(across, down) >= 28
    window = np.lib.stride_tricks.sliding_window_view(np.pad(down >= 28, ((3, 3), (0, 0))), 7, axis=0)
    lines = window.any(axis=2).mean(axis=1)
    nearby = np.flatnonzero(lines[max(0, last_line - 72 - 28):last_line - 72 + 49] >= 0.65)
    if not nearby.size:
        return False
    last_edge = max(0, last_line - 72 - 28) + int(nearby[-1])
    tail = edges[last_edge + 9:-5]
    return len(tail) >= 72 and np.count_nonzero(tail) < tail.size * 0.025


def _read_page(context):
    if context.tasker.stopping:
        raise RuntimeError("任务已停止")
    capture = context.tasker.controller.post_screencap().wait()
    if not capture.succeeded:
        raise RuntimeError("事件列表截图失败")
    image = capture.get()
    if image is None or image.shape[:2] != (720, 1280):
        raise RuntimeError("事件列表截图尺寸无效")
    header = context.run_recognition(_HEADER, image)
    if not header or not header.hit:
        raise RuntimeError("画面未识别到事件页标题")
    ordinary = context.run_recognition(_PICK, image)
    if ordinary and ordinary.hit:
        return ListPage(True, {})
    override = {_TEXT: {"recognition": {"param": {"roi": _ROI}}}}
    ocr = context.run_recognition(_TEXT, image, override)
    if not ocr or not ocr.hit:
        raise RuntimeError("活动列表没有可用于定位的文字")
    labels = []
    rows = []
    for line in ocr.all_results:
        text = "".join(line.text.split()).translate(_SIMPLE).casefold()
        x, y, width, height = line.box
        center = y + height // 2
        if len(text) < 2 or line.score < 0.65 or not 80 <= center <= 515:
            continue
        rows.append((text, center))
        if line.score >= 0.82 and 30 <= x + width // 2 <= 232:
            labels.append((text, x + width // 2, center))
    counts = Counter(text for text, _, _ in labels)
    anchors = {text: (x, y) for text, x, y in labels if counts[text] == 1}
    if not anchors:
        raise RuntimeError("活动列表缺少可区分的文字位置")
    special = [y for text, y in rows if "特务" in text or "模式" in text]
    ambiguous = any(re.fullmatch("强.{0,2}来袭", text) and 118 <= y <= 477
                    and not any(abs(y - other) <= 46 for other in special) for text, y in rows)
    return ListPage(False, anchors, _has_empty_tail(image, max(y for _, y in rows)), ambiguous)


def _offset(before, after):
    shifts = [(y, after.anchors[text][1] - y) for text, (x, y) in before.anchors.items()
              if text in after.anchors and abs(after.anchors[text][0] - x) <= 8]
    if not shifts:
        raise RuntimeError("滑动前后的活动卡片无法对应")
    shift = median(d for _, d in shifts)
    stable_y = [y for y, d in shifts if abs(d - shift) <= 5]
    if len(stable_y) >= 2 and max(stable_y) - min(stable_y) >= 48 and len(stable_y) * 3 >= len(shifts) * 2:
        return shift
    if before.short and after.short and len(stable_y) == len(shifts) and abs(shift) <= 3:
        return shift
    raise RuntimeError("滑动前后的文字位置证据不足")


def _settled_page(context):
    first = _read_page(context)
    for _ in range(3):
        if first.found:
            return first
        time.sleep(0.22)
        second = _read_page(context)
        if second.found:
            return second
        if abs(_offset(first, second)) <= 3:
            if first.ambiguous or second.ambiguous:
                raise RuntimeError("有疑似普通强敌标题，但无法确认其卡片标记")
            second.short = first.short and second.short
            return second
        first = second
    raise RuntimeError("事件列表在等待后仍在移动")


def _find(context):
    page = _settled_page(context)
    if page.found:
        return _PICK
    # Sweep towards the top first. Scan downwards from that confirmed anchor;
    # successive views must overlap enough to contain a full 92 px card.
    for top in (True, False):
        same = 0
        moved = False
        for _ in range(14):
            if context.tasker.stopping:
                raise RuntimeError("任务已停止")
            start, end = (198, 454) if top else (454, 198)
            if not context.tasker.controller.post_swipe(128, start, 128, end, 550).wait().succeeded:
                raise RuntimeError("事件列表滑动失败")
            time.sleep(0.7)
            after = _settled_page(context)
            if after.found:
                return _PICK
            delta = _offset(page, after)
            page = after
            if abs(delta) <= 3:
                same += 1
                if same == 2:
                    break
            else:
                if (top and delta < 0) or (not top and (delta > 0 or abs(delta) > 338)):
                    raise RuntimeError("滑动方向异常或活动列表的相邻画面覆盖不足")
                moved, same = True, 0
        else:
            raise RuntimeError("达到事件列表滑动上限，仍未确认边界")
        if not top and not moved and not page.short:
            raise RuntimeError("未验证列表位移，也看不到最后一张卡下方的空白")
    return _ABSENT


@AgentServer.custom_action("FindOrdinaryStrongEnemy")
class FindOrdinaryStrongEnemy(CustomAction):
    def run(self, context, argv):
        try:
            target = _find(context)
            if not context.override_next(argv.node_name, [target]):
                raise RuntimeError("无法设置事件列表的后继节点")
            print(f"[强敌来袭] 列表检查完成，下一节点：{target}", flush=True)
            return True
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [强敌来袭] {exc}", flush=True)
            return False
