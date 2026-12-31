"""将本地 GGEA 的游戏截图模板转为 Maa 720p 素材；不修改原发布目录。"""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter


def prepare(source, destination):
    root = source / "resources" / "zh-CN" / "templates"
    pvp = root / "stage" / "pvp"
    files = [p for p in pvp.glob("*.png") if p.name not in ("button_skip_battle.png", "title_battle_score.png")]
    for relative in (
        "dialog/empty_unit_slot_hint.png", "common/back.png", "common/button_confirm.png",
        "stage/sortie/auto-form.png", "stage/sortie/button_auto-form.png",
    ):
        candidate = root / relative
        if not candidate.is_file():
            candidate = source / "resources/common/templates" / relative
        files.append(candidate)
    if not files or any(not p.is_file() for p in files):
        raise ValueError("缺少大师联盟素材，请指定包含 resources 的 GGEA 发布目录")
    destination.mkdir(parents=True, exist_ok=True)
    manifest = {"source_version": "GGEA 1.3.1.1", "scale": "2/3", "files": {}}
    for path in files:
        original = Image.open(path).convert("RGB")
        rgb = np.asarray(original)
        mask = None
        radius = 1
        if path.name in ("title_select_opponent.png", "title_battle_preparation.png"):
            mask = (rgb.min(axis=2) >= 225) & (rgb.max(axis=2).astype(int) - rgb.min(axis=2) <= 30)
        elif path.name == "result_victory.png":
            mask = (rgb[:, :, 0] >= 200) & (rgb[:, :, 1] >= 180) & (rgb[:, :, 2] >= 100)
        elif path.name == "button_skip.png":
            mask = np.zeros(rgb.shape[:2], dtype=bool)
            mask[18:65, 48:137] = rgb[18:65, 48:137].min(axis=2) >= 225
            radius = 2
        size = tuple(round(n * 2 / 3) for n in original.size)
        converted = np.array(original.resize(size, Image.Resampling.LANCZOS))
        if mask is not None:
            expanded = Image.fromarray(mask.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(radius * 2 + 1))
            keep = np.asarray(expanded.resize(size, Image.Resampling.NEAREST)) > 0
            converted[~keep] = (0, 255, 0)
        output = destination / path.name
        Image.fromarray(converted).save(output)
        manifest["files"][path.name] = {
            "source": path.relative_to(source).as_posix(),
            "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "green_mask": mask is not None,
        }
    (destination / "sources.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
    print(f"已转换 {len(files)} 个游戏截图模板")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--destination", type=Path, default=Path(__file__).resolve().parents[1] / "assets/resource/image/大师联盟")
    args = parser.parse_args()
    prepare(args.source, args.destination)
