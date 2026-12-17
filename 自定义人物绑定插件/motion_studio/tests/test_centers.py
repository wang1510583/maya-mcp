"""Regression tests for targets with a skinned center above the pelvis."""

import base64
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_math import inv, reference, world
from standard_motion import normalize, retarget
from standard_rig import humanoid


def skin(parent, hips, weight):
    # Palette deliberately differs from skeleton order. Both bones are
    # registered influences even when only one of them carries any weight.
    vertex = np.zeros((3, 16), "<f4")
    vertex[:, 8:10] = [1, 0]
    vertex[:, 12:14] = [weight, 1 - weight]
    return dict(joints=[hips, parent], vertex=base64.b64encode(vertex.tobytes()))


def character(travel_root=True, separation=0.0):
    model = humanoid()
    local = np.array(model["reference"]).reshape(-1, 10)
    # The parent and child have distinct local axes despite coincident pivots.
    local[0, 1] = 98
    local[0, 3:7] = [-0.5, -0.5, -0.5, 0.5]
    local[1, 3:7] = inv(local[0, 3:7])
    local[1, 1] = separation
    if travel_root:
        model["bones"].insert(0, dict(name="ground", part="root", parent=-1))
        for b in model["bones"][1:]:
            b["parent"] += 1
        for group in (model["chains"].values(), *model["digits"].values()):
            for chain in group:
                chain[:] = [i + 1 for i in chain]
        for foot in model["soles"].values():
            for point in foot:
                point["index"] += 1
        local = np.vstack(([0, 0, 0, 0, 0, 0, 1, 1, 1, 1], local))
    model["base"] = model["reference"] = local.ravel().tolist()
    return model


class Centers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = humanoid()
        times = np.arange(7) / 30
        poses = np.tile(
            np.array(source["reference"]).reshape(-1, 10), (len(times), 1, 1)
        )
        poses[:, 0, 2] = times * 100
        poses[:, 1, 1] += np.sin(20 * times) * 2
        poses[:, 1, 4] = np.sin(times)
        poses[:, 1, 6] = np.cos(times)
        frames = world(poses, [b["parent"] for b in source["bones"]])
        cls.header, cls.tracks = normalize(
            source["chains"],
            source["digits"],
            reference(source),
            frames,
            times,
            poses[:, 0, :3],
            30,
            times,
        )
        cls.header["rig"] = source

    def test_skinned_parent_inherits_one_copy_of_motion(self):
        for top, separation in ((True, 0), (True, 0.001), (False, 0)):
            with self.subTest(travel_root=top, separation=separation):
                model = character(top, separation)
                hips = model["chains"]["body"][0]
                parent = hips - 1
                parents = [b["parent"] for b in model["bones"]]
                initial, _ = retarget(self.header, self.tracks, model)
                model["meshes"] = [skin(parent, hips, 0.8)]
                solved, stats = retarget(self.header, self.tracks, model)
                self.assertEqual(stats["centerChain"], [parent, hips])
                rest = np.array(model["reference"]).reshape(-1, 10)[hips]
                np.testing.assert_array_equal(
                    solved[:, hips], np.tile(rest, (len(solved), 1))
                )
                self.assertGreater(np.ptp(solved[:, parent, 3:7], axis=0).max(), 0.01)
                expected, actual = world(initial, parents), world(solved, parents)
                keep = np.arange(len(parents)) != parent
                np.testing.assert_allclose(
                    actual[:, keep], expected[:, keep], atol=1e-9
                )
                if top:
                    np.testing.assert_allclose(
                        solved[:, 0, :3], self.tracks["root"], atol=1e-9
                    )

    def test_pelvis_driven_or_unweighted_targets_remain_unchanged(self):
        for separation, weight in ((0, 0), (0, 0.5), (0, 0.1), (2, 1)):
            with self.subTest(separation=separation, weight=weight):
                model = character(separation=separation)
                initial, stats = retarget(self.header, self.tracks, model)
                self.assertNotIn("centerChain", stats)
                model["meshes"] = [skin(1, 2, weight)]
                result, stats = retarget(self.header, self.tracks, model)
                self.assertNotIn("centerChain", stats)
                np.testing.assert_array_equal(result, initial)
