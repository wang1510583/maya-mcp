"""Human-to-human fit. Preserve target bone offsets; constrain the feet without stretching."""

import base64

import numpy as np

from fbx_contacts import (
    hand_vertices,
    lowest_hand,
    planted,
    plant_toe,
    ramp,
    reachable_anchor,
    stationary,
    steady_rotation,
    toe_rolls,
)
from fbx_math import (
    blend,
    dot,
    frame_rotation,
    inv,
    length,
    mul,
    reference,
    rotate,
    swing,
    unit,
    world,
)
from fbx_skeleton import SIDES


UP = np.array([0.0, 1.0, 0.0])
IDENTITY = np.array([0.0, 0.0, 0.0, 1.0])


def smooth(minimum, maximum, x):
    t = np.clip((x - minimum) / (maximum - minimum), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def stabilize_lift(times, lift, ceiling, flight, leg, loop_end=None):
    """Smooth isolated upward and downward IK corrections, not the hip animation."""
    influence = np.zeros_like(lift)
    if not np.any(flight) or not np.any(np.abs(lift) > 0.02 * leg):
        return lift, influence
    result = lift.copy()
    # Split at stepped keys or gaps before finding nearby support transitions.
    dt = np.diff(times)
    breaks = np.flatnonzero((dt < 2e-6) | (dt > 0.08)) + 1
    for idx in np.split(np.arange(len(times)), breaks):
        if len(idx) < 4 or not np.any(flight[idx]):
            continue
        t, y, high = times[idx], lift[idx], ceiling[idx]
        cycle = loop_end if not len(breaks) else None
        if cycle is not None:
            last = int(np.argmin(abs(t - cycle)))
            if last < 3 or abs(t[last] - cycle) > 1e-6:
                cycle = None
        if cycle is not None:
            # Exclude a duplicate end pose and any held tail from filter support.
            axis = t[:last]
            query = np.minimum(t, cycle)
        else:
            axis = query = t
        free = flight[idx][:len(axis)]
        if not np.any(free):
            continue
        # On short legs or tall heels the reach constraint can pull the
        # pelvis down just BEFORE toe-off. Include the last 25 ms leading
        # into flight, without treating a sustained planted pose as a dip.
        air = axis[free]
        next_air = np.r_[air, air[0] + cycle if cycle is not None else np.inf]
        releasing = next_air[np.searchsorted(air, axis)] - axis <= 0.025
        for direction, enabled, width, radius in (
            (1, free, 0.040, 15),
            (-1, releasing, 0.060, 22),
        ):
            candidates = enabled & (direction * y[:len(axis)] > 0.02 * leg)
            if not np.any(candidates):
                continue
            # Downward impulses need a wider approach to the knee reach
            # limit. Evaluate both kernels in seconds, independent of FPS.
            offsets = np.arange(-radius, radius + 1) / 120.0
            weights = np.exp(-0.5 * (offsets / width) ** 2)

            def neighbors(values):
                samples = values[:len(axis)]
                for offset, weight in zip(offsets, weights):
                    yield weight * np.interp(query + offset, axis, samples, period=cycle)

            filtered = sum(neighbors(y)) / weights.sum()
            residual = direction * (y - filtered)
            spikes = axis[candidates & (residual[:len(axis)] > 0.004 * leg)]
            if not len(spikes):
                continue
            # Spread a restrictive ceiling over its neighborhood so the
            # knee never has to pop straight for a single sample.
            excess = np.maximum(filtered - high, 0.0)
            downward = np.zeros_like(y)
            for shift in neighbors(excess):
                np.maximum(downward, shift, out=downward)
            filtered = np.maximum(-0.12 * leg, np.minimum(filtered - downward, high))
            if cycle is not None:
                spikes = np.r_[spikes[-1] - cycle, spikes, spikes[0] + cycle]
            near = np.searchsorted(spikes, query)
            distance = np.minimum(
                abs(query - spikes[np.maximum(near - 1, 0)]),
                abs(query - spikes[np.minimum(near, len(spikes) - 1)]),
            )
            mask = 1 - smooth(0.20, 0.34, distance)
            influence[idx] = np.maximum(influence[idx], mask)
            result[idx] += mask * (filtered - result[idx])
    return result, influence


def chain_length(positions, chain):
    return sum(
        length(positions[j] - positions[i]) for i, j in zip(chain[:2], chain[1:3])
    )


def facing(chains, points):
    left = points[chains["leg_L"][0]] - points[chains["leg_R"][0]]
    if length(left * [1, 0, 1]) < 1e-6:
        left = points[chains["arm_L"][0]] - points[chains["arm_R"][0]]
    return unit(left * [1, 0, 1])


def palm(points, wrist, digits):
    if len(digits) != 5 or not all(digits[1:]):
        return None
    knuckles = points[[row[0] for row in digits[1:]]]
    axis = knuckles.mean(axis=0) - points[wrist]
    width = knuckles[0] - knuckles[-1]
    if length(np.cross(axis, width)) < 1e-7:
        return None
    return axis, width


def sole_probes(model, part, dst, rotations):
    """Lowest sole point relative to the ankle, including animated toe roll."""
    chain = model["chains"][part]
    ankle = chain[2]
    offsets = []
    toe = None
    for sample in model.get("soles", {}).get(part, []):
        i = sample["index"]
        if i not in chain[2:]:
            continue
        rel = rotate(
            mul(rotations[ankle], inv(dst[ankle, 3:7])), dst[i, :3] - dst[ankle, :3]
        )
        offset = rotate(
            rotations.get(i, rotations[ankle]), np.array(sample["point"]) * dst[i, 7:]
        )
        point = rel + offset
        point[:, 1] -= sample.get("floor", 0.0)
        if sample.get("role") == "toe_end":
            toe = point
        offsets.append(point[:, 1])
    return (np.min(offsets, axis=0) if offsets else -dst[ankle, 1]), toe


def clearance(frames, neutral, chain, leg_len, floor):
    ankle = chain[2]
    q = mul(frames[:, ankle, 3:7], inv(neutral[ankle, 3:7]))
    radius = np.clip(neutral[ankle, 1] - floor, 0.035 * leg_len, 0.18 * leg_len)
    heel = frames[:, ankle, 1] + rotate(q, -UP * radius)[:, 1] - floor
    if len(chain) > 3:
        ball = chain[3]
        pad = np.clip(neutral[ball, 1] - floor, 0, 0.08 * leg_len)
        heel = np.minimum(heel, frames[:, ball, 1] - pad - floor)
    return heel


def fit_knee(start, goal, upper, lower, bend, first, second, floor=None):
    """Solve two spheres, transporting the measured knee plane to the new aim."""
    direction = goal - start
    old = upper + lower
    if floor is not None:
        # A deeply flexed leg has an inner reach limit too. Project into
        # the horizontal annulus at the desired sole height, not below it.
        height = np.maximum(goal[:, 1], floor) - start[:, 1]
        outer = first + second - 1e-5
        inner = abs(first - second) + 1e-5
        direction[:, 1] = np.clip(height, -outer, outer)
        vertical = direction[:, 1] ** 2
        minimum = np.sqrt(np.maximum(0.0, inner**2 - vertical))
        maximum = np.sqrt(np.maximum(0.0, outer**2 - vertical))
        flat = direction[:, [0, 2]]
        radius = length(flat)
        flat[radius < 1e-8] = [0.0, 1.0]
        direction[:, [0, 2]] = unit(flat) * np.clip(radius, minimum, maximum)[:, None]
    axis = unit(direction)
    dist = np.clip(length(direction), abs(first - second) + 1e-6, first + second - 1e-6)
    axis = np.where((length(direction) < 1e-6)[:, None], unit(old), axis)
    aim = (first * first - second * second + dist * dist) / (2 * dist)
    radius = np.sqrt(np.maximum(0.0, first**2 - aim**2))
    candidate = rotate(swing(old, axis), upper)
    plane = candidate - dot(candidate, axis)[:, None] * axis
    fallback = bend - dot(bend, axis)[:, None] * axis
    singular = length(fallback) < 1e-6
    if np.any(singular):
        fallback[singular] = np.cross(
            axis[singular], np.eye(3)[np.argmin(abs(axis[singular]), axis=1)]
        )
    plane = np.where((length(plane) < first * 0.001)[:, None], fallback, plane)
    new_upper = axis * aim[:, None] + unit(plane) * radius[:, None]
    new_lower = axis * dist[:, None] - new_upper
    return swing(upper, new_upper), swing(lower, new_lower)


class Fit:
    def __init__(self, model, chains, digits, neutral, frames, times, axes=None):
        self.model = model
        self.src, self.dst = chains, model["chains"]
        self.digits, self.neutral = digits, neutral
        self.frames, self.times = frames, times
        # Static offsets from the standard A stance to the source rest axes.
        # On import we record them separately. On playback we use them to
        # fit the target. Chaining two shortest arcs would add false twist.
        self.axes = axes
        self.offsets = np.tile(IDENTITY, (len(model["bones"]), 1))
        self.base = reference(model)
        self.dp, self.sp = self.base[:, :3], neutral[:, :3]
        self.dq, self.sq = self.base[:, 3:7], neutral[:, 3:7]
        self.p = frames[..., :3]
        left_s, left_d = facing(chains, self.sp), facing(self.dst, self.dp)
        self.yaw = (
            frame_rotation(left_s, UP, left_d, UP)
            if min(length(left_s), length(left_d)) > 0.5
            else IDENTITY
        )
        self.src_leg, self.dst_leg = (
            np.mean([chain_length(points, table["leg_" + s]) for s in SIDES])
            for points, table in ((self.sp, chains), (self.dp, self.dst))
        )
        for side in SIDES:
            for part in ("leg_" + side, "arm_" + side):
                for table, pts in ((chains, self.sp), (self.dst, self.dp)):
                    if (
                        len(table.get(part, [])) < 3
                        or np.min(length(np.diff(pts[table[part][:3]], axis=0))) < 1e-5
                    ):
                        raise ValueError(
                            "源或目标四肢关节重叠，无法确定骨长，请核对映射和参考姿势"
                        )
        self.scale = self.dst_leg / self.src_leg
        self.sh, self.dh = chains["body"][0], self.dst["body"][0]
        self.hip = self.dp[self.dh] + self.scale * rotate(
            self.yaw, self.p[:, self.sh] - self.sp[self.sh]
        )
        self.q, self.deltas = {}, {}
        self.stats = dict(
            method="human", scale=float(self.scale), contacts={}, digits=0
        )

    def delta(self, i):
        if i not in self.deltas:
            q = mul(self.frames[:, i, 3:7], inv(self.sq[i]))
            self.deltas[i] = mul(self.yaw, mul(q, inv(self.yaw)))
        return self.deltas[i]

    def rest_axis(self, i, v):
        if self.axes is not None:
            v = rotate(self.axes[i], v)
        return rotate(self.yaw, v)

    def orient(self, i, j, align=IDENTITY):
        self.offsets[j] = align
        self.q[j] = mul(self.delta(i), mul(align, self.dq[j]))

    def aim(self, i, j, src_end, dst_end, align=IDENTITY):
        """Two different bind poses can point at different angles (T and A).

        Match the axis in reference space, keep source twist, then correct for
        helper joints or an animated child translation without copying its length.
        """
        a = self.dp[dst_end] - self.dp[j]
        b = self.rest_axis(i, self.sp[src_end] - self.sp[i])
        align = mul(swing(rotate(align, a), b), align)
        self.offsets[j] = align
        motion = mul(self.delta(i), align)
        if self.axes is None:
            # Capture animated joint offsets and collapsed twist helpers
            # only when normalizing. The resulting correction is in the
            # standard rotation track, so applying it again would skew limbs.
            target = rotate(self.yaw, self.p[:, src_end] - self.p[:, i])
            motion = mul(swing(rotate(motion, a), target), motion)
        self.q[j] = mul(motion, self.dq[j])
        return align

    def trunk(self):
        for part in ("body", "head"):
            source, target = self.src[part], self.dst.get(part, [])
            if not source:
                continue
            if part == "head" and len(source) == 1:
                target = target[-1:]
            for index, j in enumerate(target):
                at = index * (len(source) - 1) / max(1, len(target) - 1)
                a, b = int(np.floor(at)), int(np.ceil(at))
                spin = self.delta(source[a])
                if b != a:
                    spin = blend(spin, self.delta(source[b]), at - a)
                self.q[j] = mul(spin, self.dq[j])

    def hand(self, side, align):
        hand = "hand_" + side
        i, j = self.src["arm_" + side][2], self.dst["arm_" + side][2]
        src, dst = self.digits[hand], self.model.get("digits", {}).get(hand, [])
        a, b = palm(self.dp, j, dst), palm(self.sp, i, src)
        if a is not None and b is not None:
            align = frame_rotation(*a, self.rest_axis(i, b[0]), self.rest_axis(i, b[1]))
        self.orient(i, j, align)
        for row, other in zip(src, dst):
            if not row or not other:
                continue
            self.stats["digits"] += 1
            basis = align
            for k, (u, v) in enumerate(zip(row, other)):
                if k + 1 < min(len(row), len(other)):
                    basis = self.aim(u, v, row[k + 1], other[k + 1], align)
                else:
                    self.orient(u, v, basis)

    def limbs(self):
        for side in SIDES:
            for kind in ("arm", "leg"):
                part = kind + "_" + side
                src, dst = self.src[part], self.dst[part]
                self.aim(src[0], dst[0], src[1], dst[1])
                align = self.aim(src[1], dst[1], src[2], dst[2])
                if kind == "arm":
                    shoulder = "shoulder_" + side
                    if self.src.get(shoulder) and self.dst.get(shoulder):
                        self.aim(
                            self.src[shoulder][0], self.dst[shoulder][0], src[0], dst[0]
                        )
                    self.hand(side, align)
                else:
                    self.orient(src[2], dst[2])
                    if len(dst) >= 4:
                        self.orient(src[3] if len(src) >= 4 else src[2], dst[3])

    def contact_tracks(self, authored):
        """Record effector intent before solving for any character's reach.

        XZ is relative to the reference pelvis. Y is sole clearance. All
        three share the standard centimetre scale and canonical heading.
        """
        length_s = self.src_leg
        floor = np.mean(
            [
                self.sp[c[3], 1] if len(c) >= 4 else self.sp[c[2], 1] - 0.1 * length_s
                for c in (self.src["leg_L"], self.src["leg_R"])
            ]
        )
        if abs(floor) < 0.05 * length_s:
            floor = 0.0
        feet, spans = [], {}
        key_ids = np.searchsorted(self.times, authored)
        for side in SIDES:
            leg, arm = "leg_" + side, "arm_" + side
            s, a = self.src[leg], self.src[arm]
            foot = rotate(self.yaw, self.p[:, s[2]] - self.sp[self.sh])
            foot[:, 1] = clearance(self.frames, self.neutral, s, length_s, floor)
            spans[leg] = planted(
                self.times, key_ids, self.p[:, s[2]], self.p[:, s[0]], length_s
            )
            spans["toe_" + side] = (
                toe_rolls(
                    self.times,
                    self.p[:, s[2]],
                    self.p[:, s[3]],
                    foot[:, 1],
                    length_s,
                    spans[leg],
                )
                if len(s) > 3
                else []
            )
            for first, last in spans[leg]:
                still = [
                    steady_rotation(self.times, key_ids, self.q[index], first, last)
                    for index in self.dst[leg][2:]
                ]
                if all(still):
                    span = slice(first, last + 1)
                    foot[span, 1] = np.median(foot[span, 1])
            feet.append(self.scale * foot)
            spans[arm] = [
                (i, j, float(self.scale * (self.p[i, a[2], 1] - floor)))
                for i, j in stationary(
                    self.times,
                    self.p[:, a[2]],
                    self.p[:, a[0]],
                    chain_length(self.sp, a),
                )
            ]
        return np.stack(feet, axis=1), spans

    def legs(self, feet, spans, loop_end=None):
        # A stable world anchor stays stable despite differing pelvis widths.
        plan = []
        hips_delta = mul(self.q[self.dh], inv(self.dq[self.dh]))
        bend = rotate(hips_delta, np.cross(facing(self.dst, self.dp), UP))
        length_s, length_d = self.src_leg, self.dst_leg
        self.leg_weights = {}
        self.sole_heights = {}
        for index, side in enumerate(SIDES):
            part = "leg_" + side
            d = self.dst[part]
            start = self.hip + rotate(hips_delta, self.dp[d[0]] - self.dp[self.dh])
            upper, lower = (
                rotate(mul(self.q[i], inv(self.dq[i])), self.dp[j] - self.dp[i])
                for i, j in zip(d[:2], d[1:3])
            )
            a, b = (
                length(self.dp[d[1]] - self.dp[d[0]]),
                length(self.dp[d[2]] - self.dp[d[1]]),
            )
            fk = start + upper + lower
            gap = feet[:, index, 1]
            weight = 1 - smooth(0.013 * length_s, 0.22 * length_s, gap)
            release = smooth(0.013 * length_s, 0.05 * length_s, gap)
            self.stats["contacts"][part] = int(np.sum(gap < 0.008 * length_s))
            target = self.dp[self.dh] + self.scale * rotate(self.yaw, feet[:, index])
            offset, toe = sole_probes(self.model, part, self.base, self.q)
            self.sole_heights[d[2]] = -offset
            target[:, 1] = (
                self.scale
                * np.maximum(gap, 0)
                * smooth(0.004 * length_s, 0.018 * length_s, gap)
                + self.sole_heights[d[2]]
            )
            if toe is not None:
                for first, last in plant_toe(
                    self.times, target, toe, -offset, spans["toe_" + side], length_d
                ):
                    self.stats.setdefault("toePins", []).append(
                        dict(
                            part=part,
                            start=float(self.times[first]),
                            end=float(self.times[last]),
                        )
                    )
            # A foot may be planted on a step or prop above the ground plane.
            for first, last in spans[part]:
                window, hold = ramp(self.times, first, last)
                weight[window] = np.maximum(weight[window], hold)
                release[window] *= 1 - hold
                span = slice(first, last + 1)
                target[span, 0] = np.median(target[span, 0])
                target[span, 2] = np.median(target[span, 2])
            self.leg_weights[part] = weight
            plan.append((d, start, upper, lower, a, b, fk, target, weight, release))
        # Slightly adjust the body's height on support. Avoid locking an air
        # pose or straightening a knee just because one actor has longer shins.
        lift, mass = np.zeros(len(self.times)), np.zeros(len(self.times))
        limit = np.full(len(self.times), 0.06 * length_d)
        natural_limit = limit.copy()
        flight = np.min(feet[:, :, 1], axis=1) > 0.013 * length_s
        for part, holds in spans.items():
            if part.startswith(("leg_", "arm_", "toe_")):
                for first, last, *_ in holds:
                    flight[first : last + 1] = False
        for d, start, upper, lower, a, b, fk, target, weight, _ in plan:
            # The body follows a supporting leg, less so a swinging foot.
            lift += weight**2 * (target[:, 1] - fk[:, 1])
            mass += weight
            h2 = np.sum((target[:, [0, 2]] - start[:, [0, 2]]) ** 2, axis=1)
            # Leave room for the authored knee flexion. Merely staying a
            # fraction below full extension can still straighten a walking
            # knee in mid-stance, particularly on a long-legged character.
            # By the cosine rule this retains about 77% of a small bend.
            # Limit it to 18 degrees so deep squats don't drag the hips down.
            reserve = np.minimum(
                0.60 * 2 * (a * b - dot(upper, lower)),
                2 * a * b * (1 - np.cos(np.deg2rad(18.0))),
            )
            reach2 = np.minimum(((a + b) * 0.9999) ** 2, (a + b) ** 2 - reserve)
            ceiling = target[:, 1] + np.sqrt(np.maximum(0.0, reach2 - h2)) - start[:, 1]
            # Also measure the height that keeps the original knee bend
            # at this horizontal foot position. Use this only when the
            # airborne compensation needs stabilizing.
            free = 0.35 * length_d * (1 - weight)
            rise = np.sqrt(np.maximum(0.0, dot(upper + lower, upper + lower) - h2))
            natural_limit = np.minimum(
                natural_limit,
                np.where(weight > 0, target[:, 1] + rise - start[:, 1] + free, np.inf),
            )
            limit = np.minimum(
                limit,
                np.where(weight > 0, ceiling + free, np.inf),
            )
        lift = np.clip(
            np.minimum(limit, lift / np.maximum(mass, 1)),
            -0.12 * length_d,
            0.06 * length_d,
        )
        # Bound the secondary knee adjustment for very different proportions.
        high = np.minimum(
            limit, np.maximum(lift - 0.018 * length_d, natural_limit + 0.003 * length_d)
        )
        lift, mix = stabilize_lift(self.times, lift, high, flight, length_d, loop_end)
        self.hip[:, 1] += lift
        for index, (
            d,
            start,
            upper,
            lower,
            a,
            b,
            fk,
            target,
            weight,
            release,
        ) in enumerate(plan):
            if np.any(mix):
                # An airborne leg can resume the source bend sooner as the
                # hip correction settles. Keep toe pushes and step holds.
                early = smooth(0.001 * length_s, 0.018 * length_s, feet[:, index, 1])
                side = SIDES[index]
                for first, last in spans["leg_" + side]:
                    window, hold = ramp(self.times, first, last)
                    early[window] *= 1 - hold
                for first, last in spans["toe_" + side]:
                    early[first : last + 1] = 0.0
                release += mix * (early - release)
            start[:, 1] += lift
            fk[:, 1] += lift
            goal = fk + weight[:, None] * (target - fk)
            # The ankle can keep following the swing direction after push-off.
            # Restore the authored hip-to-ankle distance sooner, so that a
            # floating target cannot briefly straighten the knee. Planted
            # ankles on higher steps keep their hold until their own release.
            aim = goal - start
            extension = length(upper + lower) - length(aim)
            goal += unit(aim) * (release * extension)[:, None]
            changes = fit_knee(
                start, goal, upper, lower, bend, a, b, self.sole_heights[d[2]]
            )
            for j, correction in zip(d[:2], changes):
                self.q[j] = mul(correction, self.q[j])

    def support(self, holds):
        """Fit the recorded wrist holds to this character's reach and skin."""
        plans = []
        for side in SIDES:
            part = "arm_" + side
            spans = holds[part]
            if spans:
                plans.append((part, side, spans))
        if not plans:
            return
        parents = [b["parent"] for b in self.model["bones"]]
        fk = world(self.local(), parents)
        adjustment = np.zeros(len(self.times))
        grips = []
        for part, side, spans in plans:
            dst = self.dst[part]
            arm = chain_length(self.dp, dst)
            palm = None
            for first, last, height in spans:
                interval = slice(first, last + 1)
                wrist = fk[interval, dst[2], :3]
                start = fk[interval, dst[0], :3]
                goal = np.median(wrist, axis=0)
                ground = height < 0.13 * self.src_leg
                if ground:
                    if palm is None:
                        palm = hand_vertices(self.model, side)
                    if palm:
                        probes = np.unique(
                            np.linspace(first, last, min(last - first + 1, 9))
                            .round()
                            .astype(int)
                        )
                        goal[1] = max(
                            fk[i, dst[2], 1] - lowest_hand(palm, fk[i]) for i in probes
                        )
                    else:
                        goal[1] = max(0.0, height) * self.scale
                    # Lower the body before the arm approaches full extension.
                    reach = np.sqrt(
                        np.maximum(
                            0.0,
                            (arm * 0.997) ** 2
                            - np.sum((start[:, [0, 2]] - goal[[0, 2]]) ** 2, axis=1),
                        )
                    )
                    shift = min(
                        0.0,
                        goal[1] - np.median(wrist[:, 1]),
                        np.min(goal[1] + reach - start[:, 1]),
                    )
                    window, weight = ramp(self.times, first, last)
                    room = np.clip(
                        np.min(self.hip[interval, 1]) - 0.16 * self.dst_leg,
                        0.0,
                        0.28 * self.dst_leg,
                    )
                    adjustment[window] = np.minimum(
                        adjustment[window], max(shift, -room) * weight
                    )
                grips.append((part, first, last, goal, bool(ground), arm, palm))

        def refit(part, goal):
            a, b, c = self.dst[part][:3]
            start = fk[:, a, :3] + adjustment[:, None] * UP
            upper = fk[:, b, :3] - fk[:, a, :3]
            lower = fk[:, c, :3] - fk[:, b, :3]
            hint = rotate(
                self.delta(self.sh),
                np.array([0.0, 0.0, 1.0 if part.startswith("leg") else -1.0]),
            )
            changes = fit_knee(
                start,
                goal,
                upper,
                lower,
                hint,
                length(self.dp[b] - self.dp[a]),
                length(self.dp[c] - self.dp[b]),
                self.sole_heights.get(c),
            )
            mask = length(goal - fk[:, c, :3] - adjustment[:, None] * UP) > 1e-6
            for j, correction in zip((a, b), changes):
                self.q[j][mask] = mul(correction[mask], self.q[j][mask])

        if np.any(adjustment):
            self.hip[:, 1] += adjustment
            for side in SIDES:
                part = "leg_" + side
                goal = fk[:, self.dst[part][2], :3].copy()
                goal[:, 1] += adjustment * (1 - self.leg_weights[part])
                refit(part, goal)

        for part, _, _ in plans:
            chain = self.dst[part]
            original = fk[:, chain[2], :3]
            target = original + adjustment[:, None] * UP
            mix = np.zeros(len(self.times))
            for name, first, last, goal, ground, arm, palm in grips:
                if name != part:
                    continue
                interval = slice(first, last + 1)
                starts = fk[interval, chain[0], :3] + adjustment[interval, None] * UP
                goal = reachable_anchor(starts, goal, arm * 0.999, ground)
                # Fade the *offset* just outside the hold, not the motion.
                window, weight = ramp(self.times, first, last)
                indices = np.arange(window.start, window.stop)
                offset = goal - original[np.clip(indices, first, last)]
                candidate = original[window] + weight[:, None] * offset
                if ground and palm:
                    for i in indices[(indices < first) | (indices > last)]:
                        y = original[i, 1] - lowest_hand(palm, fk[i])
                        candidate[i - window.start, 1] = max(
                            candidate[i - window.start, 1], y
                        )
                active = weight > mix[window]
                target[indices[active]] = candidate[active]
                mix[window] = np.maximum(mix[window], weight)
                if np.max(length(starts - goal)) <= arm + 1e-5:
                    self.stats.setdefault("pins", []).append(
                        dict(
                            part=part,
                            start=float(self.times[first]),
                            end=float(self.times[last]),
                            ground=ground,
                        )
                    )
                else:
                    self.stats["unreachable"] = self.stats.get("unreachable", 0) + 1
            refit(part, target)

    def local(self):
        template = np.asarray(self.model["reference"], dtype=float).reshape(-1, 10)
        local = np.broadcast_to(template, (len(self.times), *template.shape)).copy()
        world_q = {}
        for i, bone in enumerate(self.model["bones"]):
            parent = bone["parent"]
            parent_q = world_q.get(parent, IDENTITY)
            if i == self.dh:
                if parent < 0:
                    local[:, i, :3] = self.hip
                else:
                    local[:, i, :3] = (
                        rotate(inv(parent_q), self.hip - self.dp[parent])
                        / self.base[parent, 7:]
                    )
            if i in self.q:
                world_q[i] = unit(self.q[i])
                local[:, i, 3:7] = mul(inv(parent_q), world_q[i])
            else:
                world_q[i] = mul(parent_q, template[i, 3:7])
        return local


def _parent_drives_skin(model, parent, hips):
    """Compare the actual skin weights, not just membership in a skin cluster."""
    totals = np.zeros(2)
    for mesh in model.get("meshes", []):
        palette = mesh["joints"]
        if not mesh.get("visible", True) or not (parent in palette or hips in palette):
            continue
        vertices = np.frombuffer(base64.b64decode(mesh["vertex"]), "<f4").reshape(
            -1, 16
        )
        ids = np.asarray(palette)[vertices[:, 8:12].astype(int)]
        for k, bone in enumerate((parent, hips)):
            totals[k] += vertices[:, 12:][ids == bone].sum(dtype=float)
    return totals[0] > totals[1]


def _fit_center(fit, result, parents):
    """Put pelvis motion on a coincident, skin-driving center of mass."""
    hips = fit.dh
    parent = parents[hips]
    if parent < 0 or length(fit.dp[parent] - fit.dp[hips]) > fit.dst_leg * 1e-4:
        return
    if not _parent_drives_skin(fit.model, parent, hips):
        return

    # Factor the solved child transform into a moving parent and the child's
    # constant bind offset. Work below any travel root, so the world transform
    # of the pelvis and every downstream joint remains exactly as solved.
    rest = np.asarray(fit.model["reference"]).reshape(-1, 10)[hips]
    center, pelvis = result[:, parent], result[:, hips]
    old = center[:, 3:7]
    rotation = unit(mul(mul(old, pelvis[:, 3:7]), inv(rest[3:7])))
    scale = fit.base[parent, 7:]
    above = parents[parent]
    delta = rotate(old, pelvis[:, :3] * scale) - rotate(rotation, rest[:3] * scale)
    center[:, :3] += delta / (fit.base[above, 7:] if above >= 0 else 1.0)
    center[:, 3:7] = rotation
    pelvis[:] = rest
    fit.stats["centerChain"] = [parent, hips]


def solve(
    model,
    chains,
    digits,
    neutral,
    frames,
    times,
    *,
    axes,
    feet,
    spans,
    root,
    loop_end=None,
):
    target = model.get("chains", {})
    if not target.get("body") or not all(
        len(target.get(k + "_" + s, [])) >= 3 for s in SIDES for k in ("arm", "leg")
    ):
        raise ValueError("目标角色未登记完整的人形骨架，请重新载入自定义绑定场景")
    fit = Fit(model, chains, digits, neutral, frames, times, axes)
    fit.trunk()
    fit.limbs()
    fit.legs(feet, spans, loop_end)
    fit.support(spans)
    result = fit.local()
    # Keep authored horizontal root motion on the top joint. Subtract its
    # contribution from the pelvis in parent space to avoid moving twice.
    parents = [b["parent"] for b in model["bones"]]
    parent = parents[fit.dh]
    if parent >= 0 and np.any(root):
        top = parent
        while parents[top] >= 0:
            top = parents[top]
        shift = fit.scale * rotate(fit.yaw, root)
        result[:, top, :3] += shift
        result[:, fit.dh, :3] -= (
            rotate(inv(fit.dq[parent]), shift) / fit.base[parent, 7:]
        )
    _fit_center(fit, result, parents)
    return result, fit.stats
