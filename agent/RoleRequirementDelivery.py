import json
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image
from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from role_delivery_target import (
    bulk_name_matches, open_bulk_point, pick_preview, preview_cancel_point,
    remember_badge, selected_name_matches,
)
from portrait_features import (
    TARGET_ROI,
    MatchLimits,
    choose_unique_match,
    prepare_feature_cache,
    rank_matches,
)


_target_unit_image = None
_target_unit_id = ""
_target_koma_image = None
_target_name = ""
_target_badge = None

_TARGET_IMAGE_ROI = list(TARGET_ROI)
_UNIT_LIBRARY = Path(__file__).resolve().parent.parent / "assets" / "resource" / "units_info"
_KOMA_FEATURE_TEMPLATE = "角色要求/当前目标棋子.png"
_KOMA_FEATURE_NODE = "角色要求_开发路线图目标棋子FeatureMatch"
_SCROLL_ACQUISITION_NODE = "角色要求_上滑查找开发入口"


def _parse_params(raw: str) -> dict:
    if isinstance(raw, dict):
        return raw
    parsed = json.loads(raw or "{}")
    return parsed if isinstance(parsed, dict) else {}


def _screencap(context: Context):
    return context.tasker.controller.post_screencap().wait().get()


def _click_point(context: Context, x: int, y: int) -> None:
    context.tasker.controller.post_click(int(x), int(y)).wait()
    time.sleep(0.8)


@lru_cache(maxsize=1)
def _portrait_library():
    library = _UNIT_LIBRARY.resolve()
    mapping = json.loads((library / "idmap.json").read_text(encoding="utf-8"))
    by_path = {}
    by_id = {}
    for row in mapping["rows"]:
        by_id[row["master_unit_id"]] = row
        for relative_path in row["portrait"]["paths"]:
            by_path.setdefault(relative_path, []).append(row)

    cached, info = prepare_feature_cache(library, by_path)
    print(f"[角色要求] 局部立绘特征库：{info['profile']}，{info['entries']} 张")
    return library, by_path, by_id, cached


def _asset_path(library: Path, relative_path: str) -> Path:
    path = (library / relative_path).resolve()
    if not path.is_relative_to(library):
        raise ValueError(f"资源路径超出机体库：{relative_path}")
    return path


def _match_target_portrait(target_image, min_inliers=12, min_inlier_ratio=0.60):
    library, by_path, _, cached = _portrait_library()
    rgb_image = Image.fromarray(np.ascontiguousarray(target_image[:, :, ::-1]))
    limits = MatchLimits(min_inliers=min_inliers, min_inlier_ratio=min_inlier_ratio)
    ranked = rank_matches(rgb_image, cached, limits)
    winner, unit_id, koma_path = choose_unique_match(ranked, by_path)
    print(
        f"[角色要求] 立绘匹配：{winner.path}，内点={winner.inliers}，"
        f"内点率={winner.inlier_ratio:.1%}，缩放={winner.scale:.4f}，"
        f"误差={winner.error:.2f}px，颜色误差={winner.color_error:.3f}"
    )
    with Image.open(_asset_path(library, koma_path)) as image:
        koma_image = image.convert("RGBA").copy()
    return unit_id, koma_path, koma_image


def _koma_feature_template(koma_image: Image.Image) -> np.ndarray:
    rgba = np.asarray(koma_image.convert("RGBA"), dtype=np.uint8)
    bgr = np.ascontiguousarray(rgba[:, :, [2, 1, 0]])
    bgr[rgba[:, :, 3] < 250] = (0, 255, 0)
    return bgr


@AgentServer.custom_action("角色要求交付机体记录目标")
class RoleRequirementDeliveryRememberTarget(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _target_unit_image, _target_unit_id, _target_koma_image
        global _target_name, _target_badge

        _target_name = ""
        _target_badge = None
        _target_unit_image = None
        _target_unit_id = ""
        _target_koma_image = None
        params = _parse_params(argv.custom_action_param)
        if not context.clear_hit_count(_SCROLL_ACQUISITION_NODE):
            print("MGA_TASK_FAILED: [角色要求] 无法重置开发入口上滑次数")
            return False
        image = _screencap(context)
        x, y, width, height = _TARGET_IMAGE_ROI
        if (
            image is None
            or len(image.shape) < 3
            or image.shape[2] < 3
            or image.shape[1] < x + width
            or image.shape[0] < y + height
        ):
            print(f"MGA_TASK_FAILED: [角色要求] 无法截取交付机体目标图像，ROI={_TARGET_IMAGE_ROI}")
            return False

        _target_unit_image = image[y : y + height, x : x + width, :3].copy()
        print(f"[角色要求] 已记录交付机体目标图像，ROI={_TARGET_IMAGE_ROI}")
        try:
            _target_unit_id, koma_path, _target_koma_image = _match_target_portrait(
                _target_unit_image,
                int(params.get("portrait_min_inliers", 12)),
                float(params.get("portrait_min_inlier_ratio", 0.60)),
            )
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [角色要求] 目标图像匹配 ID/棋子失败：{exc}")
            return False
        name = _portrait_library()[2][_target_unit_id]["name"]
        _target_badge = remember_badge(context, image, name)
        if _target_badge is None:
            print(f"MGA_TASK_FAILED: [角色要求] 获取途径中的机体名称未核实：{name}")
            return False
        _target_name = name
        print(f"[角色要求] 交付机体目标 ID={_target_unit_id}，棋子={koma_path}")
        return True


@AgentServer.custom_action("角色要求交付机体选择目标")
class RoleRequirementDeliverySelectTarget(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        if not _target_name or not _target_unit_id or _target_koma_image is None:
            print("MGA_TASK_FAILED: [角色要求] 尚未记录目标 ID 和棋子图片")
            return False

        image = _screencap(context)
        if image is None or len(image.shape) < 3 or image.shape[2] < 3:
            print("MGA_TASK_FAILED: [角色要求] 无法截取开发路线图")
            return False

        template = _koma_feature_template(_target_koma_image)
        if not context.override_image(_KOMA_FEATURE_TEMPLATE, template):
            print("MGA_TASK_FAILED: [角色要求] 无法设置目标棋子 FeatureMatch 模板")
            return False

        detail = context.run_recognition(_KOMA_FEATURE_NODE, image)
        if not detail or not detail.hit or not detail.box:
            print(f"MGA_TASK_FAILED: [角色要求] 开发路线图未匹配到目标棋子 ID={_target_unit_id}")
            return False

        box = pick_preview(context, image, detail.filtered_results, _target_badge)
        if box is None:
            print(f"MGA_TASK_FAILED: [角色要求] 棋子和类型未能确定唯一候选：{_target_name}")
            return False
        x, y, width, height = box
        point = (x + width // 2, y + height // 2)
        _click_point(context, *point)
        for attempt in range(4):
            preview = _screencap(context)
            if selected_name_matches(context, preview, _target_name):
                button = open_bulk_point(context, preview)
                if button:
                    _click_point(context, *button)
                    break
            if attempt < 3:
                time.sleep(0.3)
        else:
            return self._cancel(context, preview, "开发目标单位信息")

        for attempt in range(5):
            preview = _screencap(context)
            if bulk_name_matches(context, preview, _target_name):
                print(f"[角色要求] 两处名称已核实：{_target_name}，ID={_target_unit_id}，位置={point}")
                return True
            if attempt < 4:
                time.sleep(0.3)
        return self._cancel(context, preview, "全部开发的开发单位")

    @staticmethod
    def _cancel(context, preview, page):
        for _ in range(2):
            cancel = preview_cancel_point(context, preview)
            if not cancel:
                break
            _click_point(context, *cancel)
            preview = _screencap(context)
        print(f"MGA_TASK_FAILED: [角色要求] {page}未确认：{_target_name}，已跳过开发")
        return False
