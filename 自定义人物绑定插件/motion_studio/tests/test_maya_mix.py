"""Browser timeline delivery to an independently ordered Maya profile."""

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
import library as lib
import maya_mix
from fbx_math import dot, length, reference, to_local, unit, world
from standard_rig import humanoid


def packed(data):
    return base64.b64encode(data.astype("<f4").tobytes()).decode("ascii")


def unpack(clip, target):
    local = np.frombuffer(base64.b64decode(clip["values"]), "<f4")
    local = local.reshape(len(clip["times"]), clip["boneCount"], 10).astype(float)
    local[..., 3:7] = unit(local[..., 3:7])
    return world(local, [b["parent"] for b in target["bones"]])


class MayaMix(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        ctx = patch.multiple(lib, DB=path / "library.json", ACTORS=path / "actors")
        ctx.start()
        self.addCleanup(ctx.stop)
        self.actor = dict(id="abcd" * 5, revision=2)
        lib.DB.write_text(json.dumps(dict(characters={self.actor["id"]: self.actor})))
        lib.actor_dir(self.actor).mkdir(parents=True)
        self.model = humanoid()
        self.times = [0, 0.05, 0.1, 0.15, 0.2]
        self.frames = np.tile(
            np.asarray(self.model["reference"]).reshape(-1, 10), (len(self.times), 1, 1)
        )
        self.frames[:, 0, 2] = np.arange(5) * 6
        self.frames[:, 1, 1] += [0, 2, 4, 1, 0]
        thumb = self.model["digits"]["hand_R"][0][0]
        self.frames[:, thumb, 3] = np.sin(self.times)
        self.frames[:, thumb, 6] = np.cos(self.times)
        self.obj = dict(
            name="混合", actor=self.actor["id"], revision=2, times=self.times,
            keys=[0, 2, 4], values=packed(self.frames),
        )
        self.cache()

    def cache(self):
        with gzip.open(lib.actor_dir(self.actor) / "model.json.gz", "wt") as f:
            json.dump(self.model, f)

    def test_same_rig_preserves_world_pose_and_key_selection(self):
        # A root scale in the original scene must survive the conversion
        # to Maya's rigid, unit-scale hierarchy as positions, not extra scale.
        self.model["reference"][7:10] = [1.2, 1.2, 1.2]
        self.frames[:, 0, 7:] = 1.2
        self.obj["values"] = packed(self.frames)
        target = copy.deepcopy(self.model)
        posed = reference(target)
        posed[:, 7:] = 1
        parents = [b["parent"] for b in target["bones"]]
        target["reference"] = to_local(posed, parents).ravel().tolist()
        for b in target["bones"]:
            b["name"] = "newRig:" + b["name"]
        self.model["chains"]["head"].pop(0)  # legacy lower neck
        self.model["chains"]["hand_R"].reverse()  # creation order is arbitrary
        self.cache()
        prepared = maya_mix.prepare(self.obj)
        self.assertEqual(prepared["times"], [0, 0.1, 0.2])
        self.assertEqual(prepared["layout"]["active"]["head"], 3)
        self.assertEqual(prepared["layout"]["fingers"]["hand_R"], [3] * 5)
        clip = maya_mix.solve(prepared, target)
        self.assertEqual(clip["times"], self.times)
        actual = unpack(clip, target)
        expected = world(self.frames, parents)
        np.testing.assert_allclose(actual[..., :3], expected[..., :3], atol=0.00005)
        np.testing.assert_allclose(abs(dot(actual[..., 3:7], expected[..., 3:7])), 1)

    def test_different_build_preserves_bone_lengths_and_scales_travel_once(self):
        target = copy.deepcopy(self.model)
        pose = np.asarray(target["reference"]).reshape(-1, 10)
        pose[:, :3] *= 0.8
        target["reference"] = pose.ravel().tolist()
        for sole in target["soles"].values():
            for item in sole:
                item["point"] = (np.asarray(item["point"]) * 0.8).tolist()
        out = unpack(maya_mix.solve(maya_mix.prepare(self.obj), target), target)
        base = reference(target)
        np.testing.assert_allclose(out[:, 0, 2], self.frames[:, 0, 2] * 0.8)
        np.testing.assert_allclose(out[:, 1, 2], self.frames[:, 0, 2] * 0.8)
        for part in ("arm_L", "arm_R", "leg_L", "leg_R"):
            ids = target["chains"][part]
            actual = length(np.diff(out[:, ids, :3], axis=1))
            expected = length(np.diff(base[ids, :3], axis=0))
            self.assertLess(np.max(abs(actual - expected)), 1e-5)

    def test_incomplete_tracks_rejected_before_queueing(self):
        invalid = self.frames.copy()
        invalid[-1, 0, 2] = np.nan
        for attrs in (
            dict(revision=1), dict(revision=True), dict(actor="../../example"),
            dict(times=[0], keys=[0]), dict(times=[0, 0.000001], keys=[0, 1]),
            dict(keys=[0, 4]), dict(keys=[0, 2, 2, 4]), dict(keys=[0, 2, True, 4]),
            dict(keys=[0, 2, 4, 5, 4]),
            dict(times=[0.1, 0.2]), dict(times=[0, 0.1, 0.1, 0.2, 0.3]),
            dict(values=""), dict(values="!" * len(self.obj["values"])),
            dict(values=packed(invalid)), dict(values=packed(self.frames * 0)),
        ):
            with self.subTest(fields=list(attrs)), self.assertRaises(ValueError):
                maya_mix.prepare(dict(self.obj, **attrs))


if __name__ == "__main__":
    unittest.main()
