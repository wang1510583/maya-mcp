"""Body compensation and A-stance regressions, independent of user files."""
import base64
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from actor_import import sole_points
from actor_stance import standard_pose
from fbx_math import reference, world, unit
from fbx_retarget import stabilize_lift
from standard_rig import humanoid


def pose(m):
    local = np.array(standard_pose(m)).reshape(-1, 10)
    return world(local, [b["parent"] for b in m["bones"]])


class Compensation(unittest.TestCase):
    def test_toe_off_does_not_make_a_second_bounce(self):
        t = np.arange(61) / 60
        # The foot can still be dragging the hip down after takeoff.
        arc = .04 * np.cos(2 * np.pi * (t - .55))
        for leg in (18., 90., 250.):
            y = np.zeros_like(t)
            y[13:19] = [-.008, -.025, -.057, -.083, -.079, -.01]
            ceiling = np.full_like(t, .06)
            ceiling[14:18] = [-.01, -.05, -.076, -.051]
            flight = (t >= t[16]) & (t < t[33])
            solved, blend = stabilize_lift(t, y * leg, ceiling * leg, flight, leg)
            self.assertEqual(blend[16], 1.)
            self.assertTrue(np.all(solved <= ceiling * leg + 1.e-9))
            self.assertLess(np.max(np.abs(np.diff(solved/leg, 2))), .014)
            self.assertTrue(np.all(solved[43:] == 0))
            self.assertGreater(np.ptp(arc + solved/leg), .065)

    def test_last_contact_sample_and_step_boundaries(self):
        t = np.arange(61)/60
        y = np.zeros_like(t)
        y[10] = -3
        high = np.full_like(t, 6.)
        free = t > t[10]
        self.assertLess(abs(stabilize_lift(t, y, high, free, 100)[0][10]), 2.)
        # The next sample is across an intentional step.
        t[11:] -= 1/60 - 1e-6
        np.testing.assert_array_equal(stabilize_lift(t, y, high, free, 100)[0], y)
        np.testing.assert_array_equal(stabilize_lift(t, y, high, ~np.ones_like(free), 100)[0], y)

    def test_swing_does_not_change_a_distant_positive_solution(self):
        t = np.arange(181)/60
        y = np.zeros_like(t)
        y[15] = 4.
        high = np.full_like(t, 6.)
        free = np.ones_like(t, dtype=bool)
        positive = stabilize_lift(t, y, high, free, 100)[0]
        y[136] = -5.
        result = stabilize_lift(t, y, high, free, 100)[0]
        np.testing.assert_array_equal(positive[:75], result[:75])
        self.assertGreater(result[136], -3.)

    def test_rigid_foot_uses_the_weighted_joint(self):
        m = humanoid()
        ankle, toe = m["chains"]["leg_L"][2:4]
        v = np.zeros((5,16), dtype="<f4")
        v[:,0] = [0, 1, -1, 1, -1]
        v[:,2] = [0, 3, 3, -2, -2]
        v[:,12] = 1.
        for weight in [0,1]:
            v[1:3,8] = weight
            m["meshes"] = [dict(visible=True,joints=[ankle,toe],vertex=base64.b64encode(v).decode())]
            points = sole_points(m,reference(m))["leg_L"]
            pivot = next(p for p in points if p["role"] == "toe_end")
            self.assertEqual(pivot["index"], [ankle, toe][weight])
            self.assertLessEqual(len(points),8)
            if not weight:
                self.assertGreaterEqual(len(points),4)
                self.assertTrue(all(p["index"]==ankle for p in points))

    def test_auto_pose_reports_only_unresolved_directions(self):
        from actor_stance import stance_issues
        from actor_import import set_reference

        m = humanoid()
        m["version"] = "FBX"
        set_reference(m, "standard")
        self.assertEqual(stance_issues(m), [])
        m["chains"]["head"] = []
        set_reference(m, "standard")
        self.assertEqual(stance_issues(m), ["头颈未映射"])
        self.assertIn("头颈未映射", m["warnings"][0])
        arm = m["chains"]["arm_L"][0]
        local = np.asarray(m["reference"]).reshape(-1, 10)
        local[arm, 3:7] = [0., 0., 1., 0.]
        m["reference"] = local.ravel().tolist()
        self.assertIn("左臂", stance_issues(m))

    def test_neck_pitch_is_fitted_while_head_keeps_its_gaze(self):
        for scale in (.23, 1., 2.54):
            m = humanoid()
            m["version"] = "FBX"
            chest = m["chains"]["body"][-1]
            neck, _, head = m["chains"]["head"]
            raw = np.array(m["base"], dtype=float).reshape(-1,10)
            raw[0,7:] = scale
            raw[0,3:7] = [0,1,0,0]
            raw[neck,:3] = [0,15,-6]
            m["base"] = raw.ravel().tolist()
            after = pose(m)
            direction = after[head,:3] - after[chest,:3]
            self.assertAlmostEqual(np.rad2deg(np.arctan2(direction[2],direction[1])), -4.7)
            np.testing.assert_allclose(after[head,3:6],0,atol=1e-8)
            np.testing.assert_allclose(unit(after[neck,:3]-after[chest,:3])[0],0,atol=1e-8)
            np.testing.assert_allclose(np.array(standard_pose(m)).reshape(-1,10)[1:,:3],raw[1:,:3])
            # Also calibrate upright imports and a direct chest-to-head link.
            raw[neck,2] = 0.
            m["base"] = raw.ravel().tolist()
            neutral = pose(m)
            delta = neutral[head,:3]-neutral[chest,:3]
            self.assertAlmostEqual(np.degrees(np.arctan2(delta[2], delta[1])), -4.7)
            m["chains"]["head"] = [head]
            delta = pose(m)[head,:3] - pose(m)[chest,:3]
            self.assertAlmostEqual(np.degrees(np.arctan2(delta[2], delta[1])), -4.7)
            m["chains"]["head"] = []
            untracked = pose(m)
            self.assertAlmostEqual(untracked[head,2],untracked[chest,2])


if __name__ == "__main__":
    unittest.main()
