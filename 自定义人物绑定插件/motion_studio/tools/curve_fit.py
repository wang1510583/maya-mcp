"""Euler order and cubic slopes for newly generated skeleton curves."""


def fitted_order(values, frames, count, index):
    # Sines of the middle Euler angle for each of Maya's six orders.
    # Keep XYZ unless the new export would approach gimbal lock.
    worst = [0.0] * 6
    for f in range(frames):
        k = (f * count + index) * 10 + 3
        x, y, z, w = values[k : k + 4]
        for i, sine in enumerate(
            (
                w * y - x * z,
                w * z - y * x,
                w * x - z * y,
                w * z + x * y,
                w * x + y * z,
                w * y + z * x,
            )
        ):
            worst[i] = max(worst[i], 2 * abs(sine))
    return min(range(6), key=worst.__getitem__) if worst[0] > 0.97 else 0


def slopes(a, b, x, y, angle, p, q):
    """Return outgoing and incoming derivatives in values per frame.

    Solve the 2x2 cubic Hermite system at the guide times p and q. Near
    discontinuities prefer the secant to extrapolating a large correction.
    """
    delta = b - a
    u = x - a - delta * p
    v = y - a - delta * q
    deviation = max(abs(u), abs(v))
    if angle and deviation > 0.3:
        return delta, delta
    u /= p * (1 - p)
    v /= q * (1 - q)
    start = (q * u - p * v) / (q - p)
    end = ((1 - q) * u - (1 - p) * v) / (q - p)
    # Biased probes at contact boundaries should not magnify noise or
    # introduce a new turn on the other side of the segment.
    # Limit angular excursions in absolute radians, not by the ratio of
    # slopes to residuals, which is ill-conditioned near a stationary toe.
    if angle and max(abs(start), abs(end)) > 1.5:
        return delta, delta
    return delta + start, delta + end
