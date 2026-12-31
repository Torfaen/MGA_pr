import json

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition


_LIST_TEXT = "强敌来袭：活动列表文字"
_NORMAL_ART = "强敌来袭：普通活动卡标记"
_SPECIAL_DETAIL = "强敌来袭：详情特务文字"
_TITLE = "强敌来袭"
_SIMPLIFIED = str.maketrans("強敵來襲特務", "强敌来袭特务")
# The cyan cursor tapers from about 20 px tall to a point over 30 px.
_arrow_y, _arrow_x = np.ogrid[-12:13, :30]
_ARROW = (np.abs(_arrow_y) <= 10 - _arrow_x / 3).astype(np.float32)
_ARROW_CENTERED = _ARROW - _ARROW.mean()
_ARROW_ENERGY = np.sum(_ARROW_CENTERED ** 2)


def _match(context, image, node, roi):
    override = {node: {"recognition": {"param": {"roi": list(roi)}}}}
    return context.run_recognition(node, image, override)


def _selected_arrow(image, row_top, row_bottom):
    # Only the 44 px gutter to the left of this card can contain its selection arrow.
    gutter = image[row_top:row_bottom, :44]
    cyan = np.all((gutter >= (223, 211, 101)) & (gutter <= (255, 255, 152)), axis=2)
    windows = np.lib.stride_tricks.sliding_window_view(cyan, _ARROW.shape)
    # For a binary window, sum((pixel - mean)**2) = count * (1 - count / area).
    count = windows.sum(axis=(-2, -1), dtype=np.float32)
    energy = count * (1 - count / _ARROW.size)
    covariance = np.einsum("ijhw,hw->ij", windows, _ARROW_CENTERED)
    norm = np.sqrt(energy * _ARROW_ENERGY)
    scores = np.divide(covariance, norm, out=np.zeros_like(covariance), where=norm > 0)
    y, x = np.unravel_index(scores.argmax(), scores.shape)
    if scores[y, x] < 0.80:
        return None
    return [int(x), row_top + int(y), _ARROW.shape[1], _ARROW.shape[0]]


@AgentServer.custom_recognition("OrdinaryStrongEnemyEvent")
class OrdinaryStrongEnemyEvent(CustomRecognition):
    def analyze(self, context, argv):
        image = argv.image
        left, top, width, height = argv.roi
        right, bottom = left + width, top + height
        if not (0 <= left < right <= image.shape[1] and 0 <= top < bottom <= image.shape[0]):
            return self.AnalyzeResult(None, {"reason": "活动列表区域无效"})
        options = json.loads(getattr(argv, "custom_recognition_param", None) or "{}")
        if options is None:  # Maa serializes an omitted Custom parameter as JSON null.
            options = {}
        if not isinstance(options, dict):
            return self.AnalyzeResult(None, {"reason": "选中状态参数无效"})
        selected = options.get("selected", False)
        if type(selected) is not bool or (selected and (left != 0 or right < 44)):
            return self.AnalyzeResult(None, {"reason": "选中状态参数或箭头区域无效"})

        ocr = _match(context, image, _LIST_TEXT, argv.roi)
        if ocr is None or not ocr.hit:
            return self.AnalyzeResult(None, {"reason": "未读到活动列表"})
        titles = []
        special_lines = []
        for line in ocr.all_results:
            text = "".join(line.text.split()).translate(_SIMPLIFIED)
            x, y, w, h = line.box
            if w <= 0 or h <= 0 or not left <= x + w // 2 < right:
                continue
            if "特务" in text or "模式" in text:
                special_lines.append(y + h // 2)
            if text == _TITLE and line.score >= 0.65 and left < x and x + w < right:
                titles.append((x, y, w, h))

        for box in sorted(titles, key=lambda item: item[1]):
            _, y, _, h = box
            # Cards are about 100 px apart on the 720p event list. The special
            # subtitle can overlap the title box or be read as a separate line.
            center = y + h // 2
            row_top, row_bottom = center - 46, center + 46
            if row_top < top or row_bottom > bottom or y < row_top or y + h > row_bottom:
                continue
            if any(row_top <= line_y < row_bottom for line_y in special_lines):
                continue
            evidence = {}
            if selected:
                arrow = _selected_arrow(image, row_top, row_bottom)
                if arrow is None:
                    continue
                evidence["selected_arrow"] = arrow
            row = (left, row_top, width, row_bottom - row_top)
            marker = _match(context, image, _NORMAL_ART, row)
            if marker is not None and marker.hit and marker.box is not None:
                mx, my, mw, mh = marker.box
                if left <= mx < mx + mw <= right and row_top <= my < my + mh <= row_bottom:
                    evidence["ordinary_marker"] = list(marker.box)
                    if selected:
                        detail = context.run_recognition(_SPECIAL_DETAIL, image)
                        if detail is None:
                            return self.AnalyzeResult(None, {"reason": "无法核对活动详情", **evidence})
                        if detail.hit:
                            return self.AnalyzeResult(None, {"reason": "右侧为特务模式详情", **evidence})
                    return self.AnalyzeResult(box, evidence)
        return self.AnalyzeResult(None, {"reason": "当前没有完整且可确认的普通强敌来袭卡片"})
