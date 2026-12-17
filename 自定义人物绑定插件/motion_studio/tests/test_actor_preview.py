"""Maya-free native motion previews for imported actors."""

import base64
import copy
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import actor_preview as preview
from fbx_math import length, reference, unit, world
import library as lib
from standard_rig import humanoid


def write(path, value):
    lib.atomic(path, gzip.compress(json.dumps(value).encode()))


def read(path):
    with gzip.open(path) as stream:
        return json.load(stream)


class NativePreviews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        context = patch.multiple(lib, DB=self.base / "db.json", ACTORS=self.base / "actors")
        context.start()
        self.addCleanup(context.stop)
        self.actor = dict(id="a" * 20, name="Source", revision=1)
        self.record = dict(id="b" * 24, duration=0.1, times=[0, 0.05, 0.1])
        self.catalog()
        self.model = humanoid()
        folder = lib.actor_dir(self.actor)
        write(folder / "model.json.gz", self.model)
        self.path = folder / (self.record["id"] + ".gz")
        self.destination = self.base / "derived.gz"
        times = [0, 0.025, 0.05, 0.075, 0.1]
        local = np.tile(np.array(self.model["reference"]).reshape(-1, 10), (len(times), 1, 1))
        local[:, 0, 2] += np.arange(len(times)) * 3
        local[:, 1, 0] += np.arange(len(times))
        self.clip = dict(
            format=preview.FORMAT, times=times, boneCount=len(self.model["bones"]),
            values=base64.b64encode(local.astype("<f4").tobytes()).decode(),
            solved=dict(curves=32, ratios={"leg_L": 1.0}), handPins=[],
        )

    def catalog(self):
        lib.atomic(lib.DB, dict(
            characters={self.actor["id"]: self.actor},
            motions={self.record["id"]: self.record},
        ))

    def test_exact_skeleton_keeps_every_sample_and_source_file(self):
        write(self.path, self.clip)
        original = self.path.read_bytes()
        self.assertEqual(preview.available(), {self.record["id"]})
        preview.write_preview(self.record, self.model, self.destination)
        data = read(self.destination)
        self.assertEqual(data["times"], self.clip["times"])
        self.assertEqual(data["values"], self.clip["values"])
        self.assertEqual(data["solved"]["source"], "native-preview")
        with self.assertRaises(ValueError):
            preview.write_preview(self.record, self.model, self.path)
        self.assertEqual(self.path.read_bytes(), original)
        # A derived file cannot become an input to a second fit.
        self.path.write_bytes(self.destination.read_bytes())
        self.assertEqual(preview.available(), set())
        with self.assertRaises(preview.MissingSource):
            preview.write_preview(self.record, self.model, self.base / "second.gz")

    def test_missing_or_invalid_cache_skips_and_new_source_is_detected(self):
        self.assertEqual(preview.available(), set())
        with self.assertRaises(preview.MissingSource):
            preview.write_preview(self.record, self.model, self.destination)
        self.assertFalse(self.destination.exists())
        for broken in (dict(values="bad"), dict(solved={}), dict(times=[0, 1])):
            write(self.path, dict(self.clip, **broken))
            self.assertEqual(preview.available(), set())
        write(self.path, self.clip)
        self.actor.update(sourceFormat="cache")
        self.catalog()
        self.assertEqual(preview.available(), set())
        self.actor["nativeSources"] = [self.record["id"]]
        self.catalog()
        self.assertEqual(preview.available(), {self.record["id"]})

    def test_cross_body_fit_scales_travel_once_and_preserves_target_offsets(self):
        write(self.path, self.clip)
        small = copy.deepcopy(self.model)
        pose = np.array(small["reference"]).reshape(-1, 10)
        pose[:, :3] *= 0.7
        small["reference"] = pose.ravel().tolist()
        for sole in small["soles"].values():
            for item in sole:
                item["point"] = (np.array(item["point"]) * 0.7).tolist()
        preview.write_preview(self.record, small, self.destination)
        data = read(self.destination)
        self.assertEqual(data["solved"]["method"], "human")
        local = np.frombuffer(base64.b64decode(data["values"]), "<f4")
        local = local.reshape(len(data["times"]), data["boneCount"], 10).astype(float)
        local[..., 3:7] = unit(local[..., 3:7])
        frames = world(local, [b["parent"] for b in small["bones"]])
        self.assertTrue(np.isfinite(frames).all())
        np.testing.assert_allclose(frames[:, 0, 2], np.arange(5) * 3 * 0.7, atol=1e-5)
        np.testing.assert_allclose(frames[:, 1, 2], frames[:, 0, 2], atol=1e-5)
        rest = reference(small)
        for part in ("arm_R", "arm_L", "leg_R", "leg_L"):
            ids = small["chains"][part]
            measured = length(np.diff(frames[:, ids, :3], axis=1))
            expected = length(np.diff(rest[ids, :3], axis=0))
            self.assertLess(np.max(abs(measured - expected)), 1e-5)


if __name__ == "__main__":
    unittest.main()
