"""Model boundary: viewport CSS pixels, relative seconds, no browser side effects."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class MotionRequest:
    start: tuple[float, float]
    end: tuple[float, float]
    action: str = "move"
    duration_s: float | None = None
    seed: int | None = None


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_request(request: MotionRequest):
    """Validate input before interpolation, sampling, or browser side effects."""
    if not isinstance(request, MotionRequest):
        raise ValueError("request must be MotionRequest")
    if request.action not in ("move", "click", "drag"):
        raise ValueError("unsupported action")
    for pair in (request.start, request.end):
        if not isinstance(pair, (tuple, list)) or len(pair) != 2 or any(not _finite(x) for x in pair):
            raise ValueError("invalid request coordinates")
    if request.duration_s is not None and (not _finite(request.duration_s) or not 0 < request.duration_s <= 30):
        raise ValueError("invalid duration")
    if request.seed is not None and type(request.seed) is not int:
        raise ValueError("seed must be an integer or None")


def validate_plan(request: MotionRequest, points):
    """Reject malformed model output before a mouse button or cursor is touched."""
    validate_request(request)
    if len(points) < 2 or len(points) > 100000:
        raise ValueError("invalid point count")
    previous = -1.0
    for index, point in enumerate(points):
        if len(point) != 3 or any(not math.isfinite(x) for x in point):
            raise ValueError("invalid trajectory point")
        if point[2] < 0 or (index and point[2] <= previous):
            raise ValueError("time must strictly increase")
        previous = point[2]
    if abs(points[0][2]) > 1e-9:
        raise ValueError("start time must be zero")
    for point, expected in ((points[0], request.start), (points[-1], request.end)):
        if math.hypot(point[0]-expected[0], point[1]-expected[1]) > 1e-4:
            raise ValueError("endpoint mismatch")
    if request.duration_s is not None and abs(points[-1][2]-request.duration_s) > 1e-6:
        raise ValueError("duration mismatch")
    return points
