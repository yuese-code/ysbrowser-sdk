"""One task/source-conditioned Transformer for every learned mouse operation."""
from __future__ import annotations

import copy
from dataclasses import dataclass
import math
from pathlib import Path

from .contract import MotionRequest, validate_request, validate_plan
from .predictor import MultitaskMouseModel, TrajectoryPrediction


@dataclass
class MotionPlan:
    points: list[list[float]]
    source: str
    attempts: int
    model_id: str
    warnings: list[str]
    data_source: str = ''
    task: str = ''
    predicted_cadence_s: float | None = None


class TrajectoryModel:
    supports_drag = True

    def __init__(self, path: str | Path | None = None, *, steps: int = 24,
                 threads: int = 2, drag_source: str = 'auto',
                 move_source: str = 'bogazici', click_source: str = 'bogazici',
                 allow_extrapolation: bool = False):
        if type(allow_extrapolation) is not bool:
            raise ValueError('allow_extrapolation must be bool')
        self.core = MultitaskMouseModel(path, steps=steps, threads=threads)
        self.routes = {'drag': drag_source, 'move': move_source, 'click': click_source}
        for action, source in self.routes.items():
            task = 'approach_click' if action == 'click' else action
            if source == 'auto' and action == 'drag':
                continue
            if not isinstance(source, str) or source + '__' + task not in self.core.info['groups']:
                raise ValueError(f'No trained source for {action}: {source}')
        self.allow_extrapolation = allow_extrapolation

    @property
    def model_id(self) -> str:
        return self.core.model_id

    @property
    def domain(self) -> dict:
        return copy.deepcopy({key: group['domain'] for key, group in self.core.info['groups'].items()})

    def _in_domain(self, source, task, dx, dy):
        group = self.core.info['groups'].get(source + '__' + task)
        if group is None:
            return False
        distance = math.hypot(dx, dy)
        if distance == 0:
            return True
        domain = group['domain']
        low, high = domain['distance']
        return low - 1e-4 <= distance <= high + 1e-4 and all(
            lo - .02 <= direction <= hi + .02
            for direction, lo, hi in zip((dx/distance, dy/distance), domain['direction_low'], domain['direction_high'])
        )

    def _source(self, action, dx, dy):
        source = self.routes[action]
        if source != 'auto':
            return source
        for candidate in ('user_mousedata', 'bogazici', 'sapimouse'):
            if self._in_domain(candidate, 'drag', dx, dy):
                return candidate
        if self.allow_extrapolation:
            return 'bogazici'
        raise ValueError('Drag is outside all trained source domains; choose a source and explicitly enable extrapolation if needed')

    def generate_single_trajectory(self, end_x, **kwargs) -> dict:
        """Relative [x,y,cumulative_seconds] trajectory; no browser interaction."""
        task = kwargs.get('task', 'drag')
        action = {'approach_click': 'click', 'hover': 'move'}.get(task, task)
        # Validate before selecting a source so invalid calls never fail with an opaque math error.
        validate_request(MotionRequest((0, 0), (end_x, kwargs.get('dy', 0)), action,
                                       kwargs.get('duration_s'), seed=kwargs.get('seed')))
        if 'source' not in kwargs:
            kwargs['source'] = self._source(action, end_x, kwargs.get('dy', 0))
        kwargs.setdefault('allow_extrapolation', self.allow_extrapolation)
        return self.core.generate_single_trajectory(end_x, **kwargs)

    def sample_click_hold(self, *, button='left', seed=None):
        return self.core.sample_click_hold(button=button, source=self.routes['click'], seed=seed)

    def generate(self, request: MotionRequest, *, viewport=None) -> MotionPlan:
        validate_request(request)
        if viewport is not None:
            if not isinstance(viewport, (list, tuple)) or len(viewport) != 2 or any(
                not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or v <= 0 for v in viewport
            ):
                raise ValueError('Invalid viewport')
            if any(not (0 <= p[0] < viewport[0] and 0 <= p[1] < viewport[1]) for p in (request.start, request.end)):
                raise ValueError('Endpoint outside viewport')
        sx, sy = request.start
        dx, dy = request.end[0] - sx, request.end[1] - sy
        source = self._source(request.action, dx, dy)
        attempts = 0
        for retry in range(4):
            seed = None if request.seed is None else request.seed + retry
            prediction = self.core.generate(dx, dy, task=request.action, source=source,
                seed=seed, duration_s=request.duration_s, allow_extrapolation=self.allow_extrapolation)
            attempts += prediction.attempts
            points = [[sx+x, sy+y, t] for x, y, t in prediction.trajectory]
            points[0] = [sx, sy, 0]
            points[-1] = [*request.end, prediction.duration_s]
            if viewport is not None and any(not (0 <= x < viewport[0] and 0 <= y < viewport[1]) for x, y, _ in points):
                continue
            warnings = list(prediction.warnings)
            return MotionPlan(validate_plan(request, points), prediction.engine, attempts, self.model_id,
                              warnings, prediction.source, prediction.task, prediction.predicted_cadence_s)
        raise ValueError('Model paths leave the viewport after bounded sampling')
