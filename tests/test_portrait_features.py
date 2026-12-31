"""Regression checks for cropped portraits, impostors and ambiguous deliveries."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import portrait_features as portraits


class LocalPortraitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import cv2
        cls.cv2 = cv2
        rng = np.random.default_rng(1021)
        gray = Image.fromarray(rng.integers(20, 230, (175, 180), dtype=np.uint8))
        gray = np.asarray(gray.resize((720, 700), Image.Resampling.NEAREST), dtype=np.float32)
        cls.rgb = np.uint8(np.stack([100 + .60 * gray, 20 + .30 * gray, .10 * gray], axis=2))
        cls.image = Image.fromarray(cls.rgb)
        cls.features = portraits.extract_features(cls.image, portrait=True)
        cls.query = cls.render()

    @classmethod
    def render(cls, *, scale=2 / 3, rotation=0, rgb=None):
        transform = cls.cv2.getRotationMatrix2D((360, 350), rotation, scale)
        transform[:, 2] += [-160, -147]
        return Image.fromarray(cls.cv2.warpAffine(cls.rgb if rgb is None else rgb, transform, (409, 429),
                                                 borderValue=(170, 180, 190)))

    def test_partial_crop_retains_identity_and_native_coordinates(self):
        matches = portraits.rank_matches(self.query, {"correct.png": self.features})
        self.assertEqual(len(matches), 1)
        self.assertGreater(matches[0].inliers, 30)
        self.assertAlmostEqual(matches[0].scale, 2 / 3, places=2)

    def test_wrong_scale_and_rotation_are_rejected(self):
        for image in (self.render(scale=.85), self.render(rotation=9)):
            with self.subTest(size=image.size):
                self.assertEqual(portraits.rank_matches(image, {"wrong.png": self.features}), [])

    def test_blank_and_unrelated_content_are_rejected(self):
        for image in (Image.new("RGB", (409, 429), "gray"),
                      Image.fromarray(np.random.default_rng(85).integers(0, 255, (429, 409, 3), dtype=np.uint8))):
            self.assertEqual(portraits.rank_matches(image, {"wrong.png": self.features}), [])

    def test_same_geometry_with_different_colors_is_rejected(self):
        recolored = self.render(rgb=np.ascontiguousarray(self.rgb[:, :, ::-1]))
        self.assertEqual(portraits.rank_matches(recolored, {"wrong-color.png": self.features}), [])

    def test_different_koma_targets_remain_ambiguous(self):
        matches = portraits.rank_matches(self.query, {"a.png": self.features, "b.png": self.features})
        self.assertEqual(len(matches), 2)
        mapping = {path: [{"master_unit_id": path, "koma": {"paths": [path + ".koma"]}}]
                   for path in ("a.png", "b.png")}
        with self.assertRaisesRegex(ValueError, "目标不唯一"):
            portraits.choose_unique_match(matches, mapping)
        # Multiple portraits for one identical destination are one target.
        mapping["b.png"][0]["koma"]["paths"] = ["a.png.koma"]
        _, _, koma = portraits.choose_unique_match(matches, mapping)
        self.assertEqual(koma, "a.png.koma")


class FeatureCacheTests(unittest.TestCase):
    def test_cache_roundtrip_and_corruption_do_not_drop_candidates(self):
        with tempfile.TemporaryDirectory() as folder:
            library = Path(folder)
            Image.new("RGBA", (80, 80), "red").save(library / "a.png")
            paths = {"a.png"}
            features, info = portraits.prepare_feature_cache(library, paths)
            loaded, reason = portraits.load_feature_cache(info["path"], info["signature"], paths)
            self.assertIsNone(reason)
            self.assertEqual(set(loaded), set(features))
            self.assertFalse(portraits.prepare_feature_cache(library, paths)[1]["rebuilt"])
            self.assertIsNone(portraits.load_feature_cache(info["path"], info["signature"], paths | {"missing.png"})[0])
            with np.load(info["path"], allow_pickle=False) as cache:
                data = {key: cache[key].copy() for key in cache.files}
            data["counts"][0] += 1
            np.savez_compressed(info["path"], **data)
            self.assertIsNone(portraits.load_feature_cache(info["path"], info["signature"], paths)[0])
            Path(info["path"]).write_bytes(Path(info["path"]).read_bytes()[:100])
            self.assertIsNone(portraits.load_feature_cache(info["path"], info["signature"], paths)[0])
            Image.new("RGBA", (80, 80), "blue").save(library / "a.png")
            self.assertNotEqual(portraits.source_signature(library, paths), info["signature"])

    def test_incomplete_build_aborts_and_paths_stay_in_library(self):
        with tempfile.TemporaryDirectory() as folder:
            library = Path(folder)
            (library / "bad.png").write_bytes(b"broken image")
            with self.assertRaises(OSError):
                portraits.prepare_feature_cache(library, {"bad.png"})
            self.assertFalse(list(library.glob("cache/*.npz")))
            with self.assertRaisesRegex(ValueError, "超出机体库"):
                portraits.source_signature(library, {"../escape.png"})


class HistoricalPortraitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        library = ROOT / "assets/resource/units_info"
        cls.mapping = {}
        for row in json.loads((library / "idmap.json").read_text(encoding="utf-8"))["rows"]:
            for path in row["portrait"]["paths"]:
                cls.mapping.setdefault(path, []).append(row)
        cls.cache, _ = portraits.prepare_feature_cache(library, cls.mapping)

    def test_failed_jabaco_and_zolidia_screenshots_match_full_library(self):
        for filename, expected in (("jabaco.png", "1175005200"), ("zolidia.png", "1175004400")):
            with self.subTest(unit=expected), Image.open(Path(__file__).parent / "fixtures/delivery_portraits" / filename) as image:
                matches = portraits.rank_matches(image, self.cache)
                winner, unit_id, _ = portraits.choose_unique_match(matches, self.mapping)
                self.assertEqual(unit_id, expected)
                self.assertGreaterEqual(winner.inliers, 40)


class DeliveryActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch("maa.library.Library.open"), patch(
            "maa.agent.agent_server.AgentServer.custom_action", side_effect=lambda name: lambda action: action
        ):
            import RoleRequirementDelivery
        cls.delivery = RoleRequirementDelivery

    def test_real_action_records_match_and_clears_it_after_failure(self):
        delivery = self.delivery
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with Image.open(Path(__file__).parent / "fixtures/delivery_portraits/jabaco.png") as image:
            frame[128:557, 60:469] = np.asarray(image.convert("RGB"))[:, :, ::-1]
        # 截图只包含立绘，资料库中的该机体也缺少名称。单独提供名称核验输入。
        row = delivery._portrait_library()[2]["1175005200"]
        ocr = SimpleNamespace(hit=True, filtered_results=[SimpleNamespace(text="测试机体")])
        context = SimpleNamespace(clear_hit_count=lambda name: True, run_recognition=lambda *_: ocr)
        args = SimpleNamespace(custom_action_param="null")
        action = delivery.RoleRequirementDeliveryRememberTarget()
        with contextlib.redirect_stdout(io.StringIO()), patch.object(delivery, "_screencap", return_value=frame), patch.dict(row, name="测试机体"):
            self.assertTrue(action.run(context, args))
        self.assertEqual(delivery._target_name, "测试机体")
        self.assertEqual(delivery._target_unit_id, "1175005200")
        self.assertIsNotNone(delivery._target_koma_image)
        with contextlib.redirect_stdout(io.StringIO()), patch.object(delivery, "_screencap", return_value=np.zeros_like(frame)):
            self.assertFalse(action.run(context, args))
        self.assertEqual(delivery._target_unit_id, "")
        self.assertIsNone(delivery._target_koma_image)

    def test_early_counter_failure_also_invalidates_the_previous_target(self):
        delivery = self.delivery
        delivery._target_unit_id = "stale-target"
        delivery._target_koma_image = object()
        context = SimpleNamespace(clear_hit_count=lambda name: False)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(delivery.RoleRequirementDeliveryRememberTarget().run(
                context, SimpleNamespace(custom_action_param="{}")
            ))
        self.assertEqual(delivery._target_unit_id, "")
        self.assertIsNone(delivery._target_koma_image)


if __name__ == "__main__":
    unittest.main()
