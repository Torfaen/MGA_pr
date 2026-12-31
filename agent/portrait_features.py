"""Match cropped HowToGet portraits using local features and a similarity transform."""

import hashlib
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile

import numpy as np
from PIL import Image


CACHE_VERSION = 1
PROFILE = "how-to-get-sift-v1"
FEATURE_LIMIT = 1200
QUERY_BORDER = 12
# Maa's standard 1280x720 screenshot renders the native UI/assets at 2/3 scale.
TARGET_ROI = (60, 128, 409, 429)


@lru_cache(maxsize=1)
def _opencv():
    try:
        import cv2
        cv2.SIFT_create(nfeatures=FEATURE_LIMIT)
    except (ImportError, AttributeError) as exc:
        raise RuntimeError("立绘匹配需要完整的 OpenCV，请安装 requirements.txt 中的 opencv-python-headless") from exc
    # Cache builds use a small worker pool rather than nesting OpenCV worker pools.
    cv2.setNumThreads(1)
    return cv2


@dataclass(frozen=True)
class PortraitFeatures:
    xy: np.ndarray
    descriptors: np.ndarray
    colors: np.ndarray
    size: tuple


@dataclass(frozen=True)
class MatchLimits:
    min_inliers: int = 12
    min_inlier_ratio: float = 0.60
    min_grid_cells: int = 4
    min_coverage: float = 0.04
    min_scale: float = 0.63
    max_scale: float = 0.70
    max_rotation: float = 2.0
    max_error: float = 2.0
    ratio: float = 0.75
    max_color_error: float = 0.18
    min_color_fraction: float = 0.75

    def __post_init__(self):
        values = asdict(self)
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError("立绘匹配参数必须为有限数值")
        if self.min_inliers < 3 or not 0 < self.min_inlier_ratio <= 1:
            raise ValueError("立绘匹配内点数或内点率无效")
        if not 1 <= self.min_grid_cells <= 16 or not 0 < self.min_coverage <= 1:
            raise ValueError("立绘匹配覆盖范围无效")
        if not 0 < self.min_scale <= self.max_scale or self.max_rotation < 0 or self.max_error <= 0:
            raise ValueError("立绘匹配几何范围无效")
        if not 0 < self.ratio < 1 or not 0 < self.max_color_error <= 1 or not 0 < self.min_color_fraction <= 1:
            raise ValueError("立绘匹配描述子或颜色范围无效")


@dataclass(frozen=True)
class PortraitMatch:
    path: str
    inliers: int
    inlier_ratio: float
    scale: float
    rotation: float
    error: float
    grid_cells: int
    coverage: float
    color_error: float


def _colors(rgb, xy):
    blurred = _opencv().blur(rgb.astype(np.float32) / 255, (3, 3))
    points = np.rint(xy).astype(np.int32)
    points[:, 0] = np.clip(points[:, 0], 0, rgb.shape[1] - 1)
    points[:, 1] = np.clip(points[:, 1], 0, rgb.shape[0] - 1)
    return np.ascontiguousarray(blurred[points[:, 1], points[:, 0]])


def extract_features(image, *, portrait=False):
    cv2 = _opencv()
    rgba = np.asarray(image.convert("RGBA"))
    rgb = np.ascontiguousarray(rgba[:, :, :3])
    if portrait:
        mask = np.uint8(rgba[:, :, 3] > 250) * 255
        mask = cv2.erode(mask, np.ones((3, 3), np.uint8))
    else:
        mask = np.zeros(rgb.shape[:2], dtype=np.uint8)
        mask[QUERY_BORDER:-QUERY_BORDER, QUERY_BORDER:-QUERY_BORDER] = 255
    keypoints, descriptors = cv2.SIFT_create(nfeatures=FEATURE_LIMIT).detectAndCompute(
        cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), mask
    )
    xy = np.float32([point.pt for point in keypoints]).reshape(-1, 2)
    if descriptors is None:
        descriptors = np.empty((0, 128), dtype=np.float32)
    return PortraitFeatures(xy, descriptors, _colors(rgb, xy), image.size)


def _profile_config():
    return json.dumps({"profile": PROFILE, "version": CACHE_VERSION, "opencv": _opencv().__version__,
                       "features": FEATURE_LIMIT, "alpha_threshold": 250, "alpha_erode": 3,
                       "color_blur": 3}, sort_keys=True)


def asset_path(library, relative_path):
    library = Path(library).resolve()
    path = (library / relative_path).resolve()
    if not path.is_relative_to(library):
        raise ValueError(f"资源路径超出机体库：{relative_path}")
    return path


def source_signature(library, paths):
    digest = hashlib.sha256(_profile_config().encode())
    for relative in sorted(paths):
        digest.update(relative.replace("\\", "/").encode() + b"\0")
        with asset_path(library, relative).open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
    return digest.hexdigest()


def load_feature_cache(path, signature, expected_paths):
    try:
        with Path(path).open("rb") as source, np.load(source, allow_pickle=False) as cache:
            if int(cache["version"].item()) != CACHE_VERSION or str(cache["profile"].item()) != _profile_config():
                return None, "algorithm version changed"
            if str(cache["signature"].item()) != signature:
                return None, "portrait content changed"
            paths = cache["paths"].tolist()
            counts = cache["counts"].copy()
            sizes = cache["sizes"].copy()
            xy = cache["xy"].copy()
            descriptors = cache["descriptors"].copy()
            colors = cache["colors"].copy()
        if len(paths) != len(set(paths)) or set(paths) != set(expected_paths):
            return None, "portrait list changed or incomplete"
        if counts.shape != (len(paths),) or counts.dtype.kind not in "iu" or np.any(counts < 0):
            return None, "invalid feature counts"
        total = int(counts.sum())
        if sizes.shape != (len(paths), 2) or np.any(sizes <= 0):
            return None, "invalid portrait sizes"
        if xy.shape != (total, 2) or descriptors.shape != (total, 128) or colors.shape != (total, 3):
            return None, "invalid feature shapes"
        if any(a.dtype != np.float32 or not np.isfinite(a).all() for a in (xy, descriptors, colors)):
            return None, "invalid feature values"
        if np.any(descriptors < 0) or np.any(colors < 0) or np.any(colors > 1):
            return None, "invalid descriptor/color range"
        result = {}
        offset = 0
        for relative, count, size in zip(paths, counts, sizes):
            end = offset + int(count)
            positions = xy[offset:end]
            if np.any(positions < 0) or np.any(positions >= size):
                return None, "feature coordinates outside portrait"
            result[relative] = PortraitFeatures(positions, descriptors[offset:end], colors[offset:end], tuple(size))
            offset = end
        return result, None
    except (OSError, ValueError, KeyError, TypeError, EOFError, BadZipFile) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def build_feature_cache(library, paths, path, signature):
    ordered = sorted(paths)
    if not ordered:
        raise ValueError("机体库没有立绘资源")

    def extract(relative):
        with Image.open(asset_path(library, relative)) as image:
            return extract_features(image, portrait=True)

    _opencv()
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        features = list(pool.map(extract, ordered))
    # A missing/corrupt image aborts the whole build: an incomplete library can
    # make two genuinely ambiguous targets appear to have a unique winner.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with temporary.open("wb") as destination:
            np.savez_compressed(destination, version=np.asarray(CACHE_VERSION), profile=np.asarray(_profile_config()),
                                signature=np.asarray(signature), paths=np.asarray(ordered),
                                counts=np.asarray([len(f.xy) for f in features], dtype=np.int64),
                                sizes=np.asarray([f.size for f in features], dtype=np.int32),
                                xy=np.concatenate([f.xy for f in features]),
                                descriptors=np.concatenate([f.descriptors for f in features]),
                                colors=np.concatenate([f.colors for f in features]))
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return dict(zip(ordered, features))


def prepare_feature_cache(library, paths, *, cache_dir=None, force=False):
    signature = source_signature(library, paths)
    directory = Path(cache_dir) if cache_dir is not None else Path(library) / "cache"
    path = directory / f"{PROFILE}-{signature}.npz"
    features, reason = (None, "forced rebuild") if force else load_feature_cache(path, signature, paths)
    rebuilt = features is None
    if rebuilt:
        print(f"[角色要求] 正在生成局部立绘特征库（{len(paths)} 张，仅首次或素材变化时生成）", flush=True)
        features = build_feature_cache(library, paths, path, signature)
    return features, {"profile": PROFILE, "signature": signature, "path": str(path), "entries": len(features),
                      "rebuilt": rebuilt, "reason": reason}


def rank_matches(image, cache, limits=None):
    limits = limits or MatchLimits()
    cv2 = _opencv()
    query = extract_features(image)
    if len(query.xy) < limits.min_inliers:
        return []
    width, height = query.size
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    ranked = []
    for path, source in cache.items():
        if len(source.xy) < limits.min_inliers:
            continue
        forward = matcher.knnMatch(source.descriptors, query.descriptors, k=2)
        reverse = matcher.knnMatch(query.descriptors, source.descriptors, k=2)
        backwards = {a.queryIdx: a.trainIdx for a, b in reverse if a.distance < limits.ratio * b.distance}
        good = [a for a, b in forward if a.distance < limits.ratio * b.distance and backwards.get(a.trainIdx) == a.queryIdx]
        if len(good) < limits.min_inliers:
            continue
        source_indices = np.asarray([m.queryIdx for m in good])
        query_indices = np.asarray([m.trainIdx for m in good])
        src, dst = source.xy[source_indices], query.xy[query_indices]
        transform, inlier_mask = cv2.estimateAffinePartial2D(
            src, dst, method=cv2.RANSAC, ransacReprojThreshold=limits.max_error, maxIters=2000, confidence=.995
        )
        if transform is None or inlier_mask is None or not np.isfinite(transform).all():
            continue
        scale = float(np.linalg.norm(transform[:, 0]))
        rotation = math.degrees(math.atan2(transform[1, 0], transform[0, 0]))
        if not limits.min_scale <= scale <= limits.max_scale or abs(rotation) > limits.max_rotation:
            continue
        selected = inlier_mask[:, 0].astype(bool)
        inliers = int(selected.sum())
        ratio = inliers / len(good)
        if inliers < limits.min_inliers or ratio < limits.min_inlier_ratio:
            continue
        cells = set(map(tuple, np.minimum((dst[selected] / [width / 4, height / 4]).astype(int), 3)))
        coverage = cv2.contourArea(cv2.convexHull(dst[selected])) / (width * height)
        if len(cells) < limits.min_grid_cells or coverage < limits.min_coverage:
            continue
        predicted = cv2.transform(src[:, None, :], transform)[:, 0, :]
        error = float(np.median(np.linalg.norm(predicted[selected] - dst[selected], axis=1)))
        if error > limits.max_error:
            continue
        # Color only rejects geometrically valid impostors, e.g. recolored suits.
        color_errors = np.mean(np.abs(source.colors[source_indices[selected]] - query.colors[query_indices[selected]]), axis=1)
        color_error = float(np.median(color_errors))
        if color_error > limits.max_color_error or np.mean(color_errors <= .30) < limits.min_color_fraction:
            continue
        ranked.append(PortraitMatch(path, inliers, ratio, scale, rotation, error, len(cells), coverage, color_error))
    ranked.sort(key=lambda item: (item.inliers, item.grid_cells, item.coverage), reverse=True)
    return ranked


def choose_unique_match(matches, by_path):
    if not matches:
        raise ValueError("没有立绘同时满足局部特征、几何位置及颜色检查")
    groups = {}
    for match in matches:
        rows = by_path[match.path]
        koma_paths = {p for row in rows for p in row["koma"]["paths"]}
        if len(koma_paths) != 1:
            raise ValueError(f"立绘 {match.path} 无法唯一对应棋子图片")
        groups.setdefault(next(iter(koma_paths)), []).append(match)
    if len(groups) != 1:
        detail = "，".join(f"{m.path}（{m.inliers} 内点）" for m in matches[:4])
        raise ValueError(f"立绘匹配目标不唯一：{detail}")
    winner = matches[0]
    koma_path = next(iter(groups))
    row = next(row for row in by_path[winner.path] if koma_path in row["koma"]["paths"])
    return winner, row["master_unit_id"], koma_path
