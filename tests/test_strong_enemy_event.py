"""用活动列表的 OCR 和模板结果回放普通强敌卡片识别。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from StrongEnemyEvent import OrdinaryStrongEnemyEvent


LIST_ROI = (0, 72, 253, 451)
FRAME = np.zeros((720, 1280, 3), dtype=np.uint8)
# 2026-11-26 05:39:17.300，旧流水线误点时读到的两行。
SPECIAL_TITLE = (99, 301, 126, 53)
SPECIAL_SUBTITLE = (122, 342, 64, 21)


def line(text, box, score=0.98):
    return SimpleNamespace(text=text, box=box, score=score)


def contains(outer, inner):
    x, y, w, h = outer
    ix, iy, iw, ih = inner
    return x <= ix and y <= iy and ix + iw <= x + w and iy + ih <= y + h


class EventListFrame:
    def __init__(self, lines, markers, image, special_detail=False):
        self.lines = lines
        self.markers = markers
        self.image = image
        self.special_detail = special_detail

    def run_recognition(self, entry, image, override=None):
        if image is not self.image:
            raise AssertionError("OCR 和模板应使用本轮同一帧")
        if entry == "强敌来袭：详情特务文字":
            return None if self.special_detail is None else SimpleNamespace(hit=self.special_detail)
        roi = override[entry]["recognition"]["param"]["roi"]
        if entry == "强敌来袭：活动列表文字":
            rows = [item for item in self.lines if contains(roi, item.box)]
            return SimpleNamespace(hit=bool(rows), all_results=rows)
        if entry == "强敌来袭：普通活动卡标记":
            box = next((marker for marker in self.markers if contains(roi, marker)), None)
            return SimpleNamespace(hit=box is not None, box=box)
        raise AssertionError(f"意外的识别节点 {entry}")


def recognize(lines, markers=(), *, selected=False, image=FRAME, special_detail=False):
    args = SimpleNamespace(image=image, roi=LIST_ROI)
    if selected:
        args.custom_recognition_param = '{"selected":true}'
    return OrdinaryStrongEnemyEvent().analyze(EventListFrame(lines, markers, image, special_detail), args).box


class OrdinaryStrongEnemyCardTests(unittest.TestCase):
    def test_special_subtitle_vetoes_click_even_with_similar_art(self):
        rows = [
            line("强敌来袭", SPECIAL_TITLE, 0.798842),
            line("特务模式", SPECIAL_SUBTITLE, 0.930324),
        ]
        self.assertIsNone(recognize(rows, [(94, 296, 118, 30)]))

    def test_joined_special_title_is_not_an_ordinary_title(self):
        for text in ("强敌来袭 特务模式", "強敵來襲特務模式"):
            with self.subTest(text=text):
                self.assertIsNone(recognize([line(text, SPECIAL_TITLE)], [(94, 296, 118, 30)]))

    def test_ordinary_title_without_its_own_marker_is_not_enough(self):
        rows = [line("强敌来袭", SPECIAL_TITLE)]
        self.assertIsNone(recognize(rows))
        self.assertIsNone(recognize(rows, [(94, 411, 118, 30)]))

    def test_confirmed_ordinary_card_returns_its_title_as_click_target(self):
        title = (98, 417, 126, 45)
        self.assertEqual(recognize([line("强敌来袭", title)], [(94, 411, 118, 30)]), title)

    def test_native_null_custom_parameter_keeps_unselected_card_eligible(self):
        context = EventListFrame([line("强敌来袭", SPECIAL_TITLE)], [(94, 296, 118, 30)], FRAME)
        args = SimpleNamespace(image=FRAME, roi=LIST_ROI, custom_recognition_param="null")
        self.assertEqual(OrdinaryStrongEnemyEvent().analyze(context, args).box, SPECIAL_TITLE)

    def test_two_cards_return_only_the_confirmed_ordinary_title(self):
        for y in (191, 411):
            with self.subTest(ordinary_title_y=y):
                normal = (99, y, 126, 53)
                rows = [
                    line("强敌来袭", SPECIAL_TITLE, 0.798842),
                    line("特务模式", SPECIAL_SUBTITLE, 0.930324),
                    line("强敌来袭", normal),
                ]
                # 两张卡的图都假设可匹配，必须结合各自的同卡文字判断。
                markers = [(94, 296, 118, 30), (94, y - 5, 118, 30)]
                self.assertEqual(recognize(rows, markers), normal)

    def test_partial_cards_at_either_list_edge_are_skipped(self):
        for y in (76, 486):
            with self.subTest(title_y=y):
                title = (99, y, 126, 35)
                self.assertIsNone(recognize([line("强敌来袭", title)], [(94, y, 118, 30)]))

    def test_selected_arrow_must_belong_to_the_confirmed_card(self):
        upper = (99, 301, 126, 53)
        lower = (99, 407, 126, 53)
        rows = [line("强敌来袭", upper), line("强敌来袭", lower)]
        markers = [(94, 296, 118, 30), (94, 410, 118, 30)]
        canvas = Image.new("RGB", (1280, 720))
        # Silhouette and colour sampled from the selected event at 06:01:44.
        ImageDraw.Draw(canvas).polygon(
            [(0, 452), (6, 446), (39, 457), (6, 468), (0, 462)], fill=(125, 239, 250)
        )
        image = np.array(canvas)[:, :, ::-1].copy()
        self.assertEqual(recognize(rows, markers, selected=True, image=image), lower)
        for detail in (True, None):
            with self.subTest(special_detail=detail):
                self.assertIsNone(recognize(rows, markers, selected=True, image=image, special_detail=detail))
        self.assertIsNone(recognize(rows[:1], markers, selected=True, image=image))
        self.assertIsNone(recognize(rows, markers, selected=True))
        self.assertEqual(recognize(rows, markers), upper)

    def test_cyan_stripe_is_not_a_selection_arrow(self):
        image = FRAME.copy()
        image[347:357, :40] = (250, 239, 125)
        self.assertIsNone(recognize(
            [line("强敌来袭", SPECIAL_TITLE)], [(94, 296, 118, 30)], selected=True, image=image
        ))


if __name__ == "__main__":
    unittest.main()
