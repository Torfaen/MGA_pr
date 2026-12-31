import unicodedata

import numpy as np
from PIL import Image


_SOURCE_NAME_ROI = [127, 83, 342, 39]
_SELECTED_NAME_ROI = [181, 392, 365, 57]
_PREVIEW_TITLE_ROI = [8, 4, 405, 57]
_BADGE_TEMPLATE = "角色要求/当前交付机体类型.png"


def _normalized_name(text):
    text = unicodedata.normalize("NFKC", text).replace("・", "·")
    return "".join(text.split())


def _recognize(context, image, name, kind, params):
    return context.run_recognition(
        name, image, {name: {"recognition": {"type": kind, "param": params}}}
    )


def _reads_name(context, image, expected, roi):
    if image is None or not expected:
        return False
    result = _recognize(
        context, image, "角色要求_核对交付机体文字", "OCR", {"roi": roi, "threshold": 0.8}
    )
    matches = result.filtered_results if result and result.hit else []
    return len(matches) == 1 and _normalized_name(matches[0].text) == _normalized_name(expected)


def remember_badge(context, image, expected):
    if not _reads_name(context, image, expected, _SOURCE_NAME_ROI):
        return None
    # The source panel and map show the same role icon at different sizes.
    badge = Image.fromarray(image[95:114, 99:119]).resize((25, 24), Image.Resampling.BILINEAR)
    return np.asarray(badge).copy()


def pick_preview(context, image, matches, badge):
    boxes = [r.box for r in matches if r.box and r.box[2] > 0 and r.box[3] > 0]
    if len(boxes) == 1:
        return boxes[0]
    if not boxes or badge is None or not context.override_image(_BADGE_TEMPLATE, badge):
        return None
    rows, cols = image.shape[:2]
    matching = []
    for x, y, w, h in boxes:
        cx = x + w // 2
        left, right = max(0, cx - 55), min(cols, cx + 55)
        top, bottom = y + h, min(rows, y + h + 140)
        if right - left < 25 or bottom - top < 24:
            continue
        result = _recognize(context, image, "角色要求_核对棋子类型", "TemplateMatch", {
            "roi": [left, top, right - left, bottom - top],
            "template": [_BADGE_TEMPLATE], "threshold": 0.75,
        })
        if result and result.hit:
            matching.append((x, y, w, h))
    return matching[0] if len(matching) == 1 else None


def selected_name_matches(context, image, expected):
    return _reads_name(context, image, "开发目标单位信息", _PREVIEW_TITLE_ROI) and _reads_name(
        context, image, expected, _SELECTED_NAME_ROI
    )


def bulk_name_matches(context, image, expected):
    return _reads_name(context, image, "全部开发", [520, 40, 240, 44]) and _reads_name(
        context, image, expected, [203, 135, 496, 42]
    )


def _button_point(context, image, label, roi):
    button = _recognize(context, image, "角色要求_交付开发预览按钮", "OCR", {
        "roi": roi, "expected": [f"^{label}$"], "threshold": 0.8
    })
    if not button or not button.hit or not button.box:
        return None
    x, y, width, height = button.box
    return x + width // 2, y + height // 2


def open_bulk_point(context, image):
    return _button_point(context, image, "全部开发", [1040, 610, 225, 89])


def preview_cancel_point(context, image):
    if _reads_name(context, image, "开发目标单位信息", _PREVIEW_TITLE_ROI) or _reads_name(
        context, image, "全部开发", [520, 40, 240, 44]
    ):
        return _button_point(context, image, "取消", [411, 635, 211, 64])
    return None
