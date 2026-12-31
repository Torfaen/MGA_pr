"""用实际 UU 列表和游戏主页截图验证已就绪分支，全程使用离线控制器。"""
import argparse
import json
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import LoggingLevelEnum, Tasker


ROOT = Path(__file__).resolve().parents[2]
ANCHOR = "加速器原生_锚点图标"
BOOST = "加速器原生_点加速"
UU_READY = "加速器原生_目标游戏已在加速"
WAKE = "开始唤醒"
HOME = "游戏唤醒_已在主页"
MISS = "就绪测试_未命中"


class Replay(CustomController):
    def __init__(self):
        super().__init__()
        self.frame = None
        self.clicks = []

    def connect(self): return True
    def request_uuid(self): return "offline-ready-test"
    def get_features(self): return 0
    def screencap(self): return self.frame
    def click(self, x, y):
        self.clicks.append((x, y))
        return False


def read(path):
    with Image.open(path) as source:
        assert source.size == (1280, 720), path
        return np.asarray(source.convert("RGB"))[:, :, ::-1].copy()


def mask(frame, left, top, right, bottom):
    copy = frame.copy()
    copy[top:bottom, left:right] = frame[top, left]
    return copy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uu", type=Path)
    parser.add_argument("home", type=Path)
    parser.add_argument("--resource", type=Path, default=ROOT / "assets/resource")
    args = parser.parse_args()
    uu, home = read(args.uu), read(args.home)
    Tasker.set_log_dir(Path(tempfile.mkdtemp(prefix="mga-already-ready-")))
    Tasker.set_stdout_level(LoggingLevelEnum.Off)
    resource = Resource()
    resource.use_cpu()
    assert resource.post_bundle(args.resource).wait().succeeded
    controller = Replay()
    assert controller.post_connection().wait().succeeded
    tasker = Tasker()
    assert tasker.bind(resource, controller)
    def next_list(file, node):
        return json.loads((args.resource / "pipeline" / file).read_bytes())[node]["next"]

    interface = json.loads((ROOT / "interface.json").read_bytes())
    uu_case = next(c for c in interface["option"]["加速器类型"]["cases"] if c["name"] == "网易UU")
    # 实际入口及其完整候选照常识别。未命中时用无动作叶子结束本轮离线测试。
    overrides = {
        MISS: {"action": "DoNothing"},
        BOOST: uu_case["pipeline_override"][BOOST],
        "启动加速器执行": {"action": "DoNothing", "post_delay": 0, "next": [ANCHOR, MISS]},
        ANCHOR: {"pre_delay": 0, "next": next_list("启动加速器.json", ANCHOR) + [MISS]},
        WAKE: {"next": next_list("每日任务.json", WAKE) + [MISS]},
    }
    unrelated = mask(uu, 337, 182, 554, 223)
    unrelated[188:221, 344:440] = uu[317:350, 484:580]
    off_row = mask(uu, 921, 188, 1055, 253)
    off_row[390:455, 921:1055] = uu[188:253, 921:1055]
    zero = uu.copy()
    for x in (975, 988, 1008, 1022):
        zero[205:237, x:x+14] = uu[205:237, 940:954]
    for label, entry, frame, expected in (
        ("UU 已加速", "启动加速器入口", uu, UU_READY),
        ("UU 其他游戏", "启动加速器入口", unrelated, MISS),
        ("UU 无正在加速", "启动加速器入口", mask(uu, 415, 225, 525, 261), MISS),
        ("UU 计时出现在别行", "启动加速器入口", off_row, MISS),
        ("UU 尚未开始计时", "启动加速器入口", zero, MISS),
        ("游戏不在 UU", "启动加速器入口", home, MISS),
        ("游戏已在主页", WAKE, home, HOME),
        ("仅关卡菜单", WAKE, mask(home, 30, 13, 117, 56), MISS),
        ("仅主页等级", WAKE, mask(home, 635, 658, 705, 701), MISS),
        ("UU 不是游戏主页", WAKE, uu, MISS),
    ):
        controller.frame = frame
        controller.clicks.clear()
        job = tasker.post_task(entry, overrides).wait()
        result = job.get()
        terminal = tasker.get_node_detail(result.node_id_list[-1]).name if result and result.node_id_list else None
        assert job.succeeded and terminal == expected and not controller.clicks, (label, terminal, controller.clicks)
        print(label, "通过", flush=True)

    inactive = mask(mask(uu, 415, 225, 525, 261), 921, 188, 1055, 253)
    template = uu_case["pipeline_override"][BOOST]["recognition"]["param"]["template"]
    with Image.open(args.resource / "image" / template) as src:
        button = np.asarray(src.convert("RGB"))[:, :, ::-1]
    h, w = button.shape[:2]
    inactive[205:205+h, 942:942+w] = button
    controller.frame = inactive
    controller.clicks.clear()
    job = tasker.post_task("启动加速器入口", overrides).wait()
    assert not job.succeeded and len(controller.clicks) == 1, controller.clicks
    x, y = controller.clicks[0]
    assert 942 <= x < 942+w and 205 <= y < 205+h, (x, y)
    print("实际加速按钮点击失败仍报失败", flush=True)


if __name__ == "__main__":
    main()
