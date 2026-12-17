"""Reference stance regressions independent of production assets or Maya."""
from copy import deepcopy
import base64
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from actor_stance import standard_pose, UP
from fbx_math import length, reference, rotate, unit, world
from standard_rig import humanoid


def solve(model):
    pose = np.array(standard_pose(model)).reshape(-1, 10)
    return pose, world(pose, [bone["parent"] for bone in model["bones"]])


class StanceTest(unittest.TestCase):
    def check_stance(self, model):
        base = np.array(model["base"]).reshape(-1, 10)
        before = reference(model, "base")
        local, after = solve(model)
        # Children including auxiliary or twist joints retain their exact
        # translations. The only permitted position change is at the root.
        parents = np.asarray([b["parent"] for b in model["bones"]])
        idx = np.flatnonzero(parents >= 0)
        np.testing.assert_array_equal(local[idx, :3], base[idx, :3])
        np.testing.assert_array_equal(local[:, 7:], base[:, 7:])
        np.testing.assert_array_equal(np.asarray(model["base"]).reshape(-1, 10), base)
        np.testing.assert_allclose(length(after[idx, :3]-after[parents[idx], :3]),
                                   length(before[idx, :3]-before[parents[idx], :3]), atol=1e-8)
        np.testing.assert_allclose(solve(model)[0], local, atol=1e-8)
        p = after[:, :3]
        chains = model["chains"]
        spine = chains["body"]
        np.testing.assert_allclose(unit(p[spine[-1]]-p[spine[0]]), UP, atol=1e-7)
        for side, sign in (("L", 1), ("R", -1)):
            out, forward = np.array([sign, 0., 0.]), np.array([0., 0., 1.])
            arm = chains["arm_" + side]
            clavicle = chains["shoulder_" + side][0]
            thigh, knee, ankle, toe = chains["leg_" + side]
            down = unit(out - UP)
            np.testing.assert_allclose(
                unit(np.diff(p[[clavicle, *arm]], axis=0)),
                [unit(out - UP * .1), unit(down - forward * .09), unit(down + forward * .18)],
                atol=1e-7,
            )
            reach = length(p[knee]-p[thigh]) + length(p[ankle]-p[knee])
            np.testing.assert_allclose((p[ankle]-p[thigh])[[0,2]], [sign*.045*reach, 0], atol=1e-7)
            self.assertGreater(p[knee, 2], p[thigh, 2])
            np.testing.assert_allclose(unit((p[toe]-p[ankle])[[0,2]]),
                                       unit(np.array([sign*.10, 1.])), atol=1e-7)
            for sample in model["soles"]["leg_" + side]:
                j = sample["index"]
                contact = p[j] + rotate(after[j, 3:7], after[j, 7:] * sample["point"])
                self.assertAlmostEqual(float(contact[1]), sample["floor"], places=6)

    def test_opposite_heading_small_and_tall(self):
        for scale in (.23, 1., 1.8):
            m = humanoid()
            m["version"] = "FBX"
            base = np.array(m["base"], dtype=float).reshape(-1, 10)
            base[0, 7:] = scale
            base[0, 3:7] = [0, 1, 0, 0]
            # Tilt the torso and deviate both arms from the canonical axes.
            for j in (m["chains"]["body"][0], m["chains"]["arm_L"][0], m["chains"]["arm_R"][0]):
                base[j, 3:7] = [np.sin(.15), 0., 0., np.cos(.15)]
            m["base"] = base.ravel().tolist()
            self.check_stance(m)

    def test_split_center(self):
        m = humanoid()
        m["version"] = "FBX"
        hips, spine = m["chains"]["body"][:2]
        m["bones"][spine]["parent"] = 0
        m["base"][10*spine+1] += m["base"][10*hips+1]
        m["base"][10*spine+2] -= 8.
        self.check_stance(m)

    def test_fitted_reference_does_not_mutate_native_pivots(self):
        m = humanoid()
        original = deepcopy(m)
        self.check_stance(m)
        self.assertEqual(original, m)

    def test_weighted_sole_beats_unrelated_floor_mesh(self):
        m = humanoid()
        m["version"] = "FBX"
        points = np.zeros((3, 16), dtype="<f4")
        points[:, 1] = [2.5, 2.5, -100.]
        points[:, 8] = [0, 1, 2]
        points[:, 12] = 1.
        m["meshes"].append(dict(vertex=base64.b64encode(points).decode(),
                                joints=[m["chains"]["leg_"+s][2] for s in "LR"] + [0]))
        self.check_stance(m)
        _, after = solve(m)
        ankle = m["chains"]["leg_L"][2]
        self.assertAlmostEqual(after[ankle, 1], reference(m, "base")[ankle, 1]-2.5)

    def test_straight_bound_knees_can_reach_without_stretch(self):
        m = humanoid()
        m["version"] = "FBX"
        base = np.array(m["base"]).reshape(-1, 10)
        for side in "LR":
            _, knee, ankle, _ = m["chains"]["leg_" + side]
            base[knee, :3] = [0., -45., 0.]
            base[ankle, :3] = [0., -44.5, 0.]
        m["base"] = base.ravel().tolist()
        self.check_stance(m)


if __name__ == "__main__":
    unittest.main()
