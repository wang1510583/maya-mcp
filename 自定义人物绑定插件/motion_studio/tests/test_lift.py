"""Regression checks for generated lift corrections, independent of artist files."""

import sys
import unittest
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fbx_retarget import stabilize_lift


class Lift(unittest.TestCase):
    def test_stride_removes_a_second_apex_without_flattening_the_authored_arc(self):
        times = np.arange(31) / 60
        authored = 94 + 6 * np.sin(np.pi * times / 0.5)
        offset = np.full_like(times, 1.0)
        offset[9:13] = [1.7, 4.2, 3.4, 0.5]
        high = np.full_like(times, 6.0)
        high[9] = 1.5
        flight = (times >= 0.16) & (times <= 0.35)

        def peaks(y):
            return int(np.sum(np.diff(np.sign(np.diff(y))) < 0))

        self.assertGreater(peaks(authored + offset), 1)
        fixed, weight = stabilize_lift(times, offset, high, flight, 100.0)
        self.assertEqual(peaks(authored + fixed), 1)
        self.assertLess(np.max(np.abs(np.diff(fixed, 2))), 0.6)
        self.assertLessEqual(fixed[9], high[9])
        self.assertEqual(weight[10], 1.0)
        self.assertEqual(offset[10], 4.2)
        self.assertGreater(np.ptp(authored + fixed), 5.0)

    def test_unchanged_small_or_supported_offsets(self):
        t = np.arange(60) / 60
        for scale in (0.1, 1.0, 12.0):
            lift = np.zeros_like(t)
            lift[12] = 1.75 * scale
            lift[43] = 3.8 * scale
            free = t < 0.5
            y, w = stabilize_lift(
                t, lift, np.full_like(t, 6 * scale), free, 100 * scale
            )
            np.testing.assert_array_equal(y, lift)
            self.assertFalse(np.any(w))

    def test_in_place_loop_and_repeated_tail_match_across_the_seam(self):
        t = np.arange(33) / 60
        lift = np.ones_like(t)
        lift[1] = 4.0
        lift[31] = 1.4
        ceiling = np.full_like(t, 6.0)
        y, w = stabilize_lift(t, lift, ceiling, np.ones_like(t, dtype=bool), 100, 0.5)
        self.assertGreater(y[29], 1.0)
        self.assertAlmostEqual(y[0], y[30])
        self.assertAlmostEqual(y[0], y[-1])
        self.assertEqual(w[29], 1.0)
        # A changed FBX hold tangent must not feed back into the previous stride.
        lift[31] = 4.5
        other, _ = stabilize_lift(
            t, lift, ceiling, np.ones_like(t, dtype=bool), 100, 0.5
        )
        np.testing.assert_array_equal(y[:31], other[:31])

    def test_no_leakage_across_stepped_keys_or_into_distant_holds(self):
        t = np.r_[np.arange(12) / 60, 0.2 - 1e-6, 0.2 + np.arange(70) / 60]
        y = np.ones_like(t)
        y[11] = 4
        y[13:] = -0.75
        y[50] = -1.25
        ceiling = np.full_like(t, 5.0)
        fixed, w = stabilize_lift(t, y, ceiling, np.ones_like(t, dtype=bool), 100)
        np.testing.assert_array_equal(fixed[13:], y[13:])
        self.assertTrue(np.all(w[13:] == 0))
        self.assertLess(fixed[11], y[11])
        t[12] = 0.19
        fixed, w = stabilize_lift(t, y, ceiling, np.ones_like(t, dtype=bool), 100)
        np.testing.assert_array_equal(fixed[35:], y[35:])

    def test_extra_sample_times_do_not_reweight_the_filter(self):
        t = np.arange(61) / 60
        y = np.ones_like(t)
        y[25:28] = [2, 4, 2]
        dense = np.sort(np.r_[t, (t[10:30] + t[11:31]) / 2])

        def sample(ts):
            return stabilize_lift(
                ts,
                np.interp(ts, t, y),
                np.full_like(ts, 6.0),
                np.ones_like(ts, dtype=bool),
                100,
            )[0]

        np.testing.assert_allclose(
            sample(dense)[np.searchsorted(dense, t)], sample(t), atol=0.00001
        )


if __name__ == "__main__":
    unittest.main()
