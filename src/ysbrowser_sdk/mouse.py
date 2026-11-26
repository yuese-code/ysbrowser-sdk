"""Model-backed browser mouse APIs. Coordinates are main-frame viewport CSS pixels."""
from __future__ import annotations

import asyncio
import bisect
from dataclasses import dataclass
import math
from pathlib import Path
import threading
import time
from typing import Any
import weakref

from .motion import MotionPlan, MotionRequest, TrajectoryModel
from .motion.contract import validate_request


@dataclass(frozen=True)
class MotionExecution:
    """Movement execution only; button holds and surrounding delays are excluded."""
    plan: MotionPlan
    dispatched_points: int
    skipped_points: int
    elapsed_s: float
    max_lateness_s: float


class _State:
    def __init__(self, async_mode):
        self.position = None
        self.buttons = set()
        self.lock = asyncio.Lock() if async_mode else threading.RLock()


_async_states = weakref.WeakKeyDictionary()
_sync_states = weakref.WeakKeyDictionary()


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_button(button):
    if button not in ('left', 'right', 'middle'):
        raise ValueError('button must be left, right or middle')


def _check_click(button, hold_ms):
    _check_button(button)
    if not _finite(hold_ms) or not 0 <= hold_ms <= 5000:
        raise ValueError('hold_ms must be a finite number in 0..5000')


class _MouseBase:
    def _initialize(self, page, model, viewport, *, async_mode, model_options):
        if viewport is not None:
            if not isinstance(viewport, (tuple, list)) or len(viewport) != 2 or any(not _finite(v) or v <= 0 for v in viewport):
                raise ValueError('viewport must contain two positive finite dimensions')
            viewport = tuple(viewport)
        if isinstance(model, TrajectoryModel):
            if model_options:
                raise ValueError('Configure model options on the supplied TrajectoryModel')
            self.model = model
        else:
            self.model = TrajectoryModel(model, **model_options)
        self.page, self.viewport = page, viewport
        self.last_click_hold = None
        table = _async_states if async_mode else _sync_states
        if page not in table:
            table[page] = _State(async_mode)
        self._state = table[page]

    @property
    def position(self):
        return self._state.position

    @property
    def pressed_buttons(self):
        return frozenset(self._state.buttons)

    def _viewport(self):
        size = getattr(self.page, 'viewport_size', None)
        return self.viewport if self.viewport is not None else ((size['width'], size['height']) if size else None)

    def _check_position(self, x, y):
        if self.page.is_closed():
            raise RuntimeError('Page is closed')
        if not all(_finite(v) for v in (x, y)):
            raise ValueError('Coordinates must be finite numbers')
        viewport = self._viewport()
        if viewport is not None and not (0 <= x < viewport[0] and 0 <= y < viewport[1]):
            raise ValueError('Position outside viewport')

    def _known_position(self):
        if self.position is None:
            raise RuntimeError('Call synchronize(x,y) or move_between(x1,y1,x2,y2) first')
        return self.position

    def _offset(self, dx, dy):
        if not all(_finite(v) for v in (dx, dy)):
            raise ValueError('Offsets must be finite numbers')
        x, y = self._known_position()
        return x + dx, y + dy

    def _free_buttons(self):
        if self._state.buttons:
            raise RuntimeError('Release explicitly held mouse buttons before starting a click or drag')

    def _locator(self, locator, offset, timeout_ms):
        if not _finite(timeout_ms) or timeout_ms < 0:
            raise ValueError('timeout_ms must be nonnegative and finite')
        if offset is not None and (not isinstance(offset, (list, tuple)) or len(offset) != 2 or any(not _finite(v) or v < 0 for v in offset)):
            raise ValueError('offset must contain two nonnegative finite numbers')
        if isinstance(locator, str):
            locator = self.page.locator(locator)
        if getattr(locator, 'page', None) is not self.page:
            raise ValueError('locator must belong to this mouse Page')
        return locator

    def _element_point(self, box, offset):
        if box is None or box['width'] <= 0 or box['height'] <= 0:
            raise ValueError('Element has no visible bounding box')
        ox, oy = offset if offset is not None else (box['width']/2, box['height']/2)
        if not (0 <= ox < box['width'] and 0 <= oy < box['height']):
            raise ValueError('offset must be inside the element bounding box')
        return box['x'] + ox, box['y'] + oy


class AsyncTrajectoryMouse(_MouseBase):
    def __init__(self, page, model: TrajectoryModel | str | Path | None = None, *,
                 viewport=None, **model_options):
        self._initialize(page, model, viewport, async_mode=True, model_options=model_options)

    async def _infer(self, function, *args, **kwargs):
        # Only pure model work runs in the worker. Page/Locator calls stay on their owner loop.
        return await asyncio.to_thread(function, *args, **kwargs)

    async def _plan(self, end, action, seed, duration_s, *, start=None):
        start = self._known_position() if start is None else start
        self._check_position(*start)
        self._check_position(*end)
        request = MotionRequest(start, end, action, duration_s, seed=seed)
        validate_request(request)
        if action == 'drag' and tuple(start) == tuple(end):
            raise ValueError('Drag displacement must be nonzero')
        return await self._infer(self.model.generate, request, viewport=self._viewport())

    async def _position_at(self, x, y):
        self._check_position(x, y)
        self._state.position = None
        await self.page.mouse.move(x, y, steps=1)
        self._state.position = (x, y)

    async def synchronize(self, x, y):
        """Immediate positioning and state synchronization; no model movement."""
        async with self._state.lock:
            await self._position_at(x, y)

    async def _dispatch(self, plan):
        points = plan.points
        times = [p[2] for p in points]
        start = time.perf_counter()
        index, sent, skipped, late = 1, 0, 0, 0.0
        while index < len(points):
            await asyncio.sleep(max(0, start + times[index] - time.perf_counter()))
            elapsed = time.perf_counter() - start
            current = min(len(points)-1, max(index, bisect.bisect_right(times, elapsed)-1))
            skipped += current - index
            index = current
            px, py, t = points[index]
            late = max(late, elapsed-t)
            try:
                await self.page.mouse.move(px, py, steps=1)
            except BaseException:
                self._state.position = None
                raise
            self._state.position = (px, py)
            sent += 1
            index += 1
        return MotionExecution(plan, sent, skipped, time.perf_counter()-start, late)

    async def move(self, x, y, *, seed=None, duration_s=None):
        """Move to absolute CSS coordinates; held-button movement uses the drag task."""
        async with self._state.lock:
            action = 'drag' if self._state.buttons else 'move'
            plan = await self._plan((x, y), action, seed, duration_s)
            return await self._dispatch(plan)

    async def move_to(self, x, y, **kwargs):
        return await self.move(x, y, **kwargs)

    async def hover(self, x, y, **kwargs):
        return await self.move(x, y, **kwargs)

    async def move_by(self, dx, dy=0, *, seed=None, duration_s=None):
        async with self._state.lock:
            end = self._offset(dx, dy)
            plan = await self._plan(end, 'drag' if self._state.buttons else 'move', seed, duration_s)
            return await self._dispatch(plan)

    async def move_between(self, x1, y1, x2, y2, *, seed=None, duration_s=None):
        """Validate the whole path, position immediately at A, then move A to B using the model."""
        async with self._state.lock:
            self._free_buttons()
            plan = await self._plan((x2, y2), 'move', seed, duration_s, start=(x1, y1))
            await self._position_at(x1, y1)
            return await self._dispatch(plan)

    async def _element_box(self, locator, offset, timeout_ms):
        locator = self._locator(locator, offset, timeout_ms)
        await locator.hover(trial=True, timeout=timeout_ms)
        box = await locator.bounding_box(timeout=timeout_ms)
        return self._element_point(box, offset)

    async def move_to_element(self, locator, *, offset=None, seed=None, duration_s=None, timeout_ms=30000):
        async with self._state.lock:
            self._known_position()
            end = await self._element_box(locator, offset, timeout_ms)
            plan = await self._plan(end, 'drag' if self._state.buttons else 'move', seed, duration_s)
            return await self._dispatch(plan)

    async def hover_element(self, locator, **kwargs):
        return await self.move_to_element(locator, **kwargs)

    async def _hold(self, button, hold_ms, seed):
        _check_button(button)
        self.last_click_hold = None
        if hold_ms is None:
            self.last_click_hold = await self._infer(self.model.sample_click_hold, button=button, seed=seed)
            hold_ms = self.last_click_hold['hold_ms']
        _check_click(button, hold_ms)
        return hold_ms

    async def _release_button(self, button, click_count=1):
        if self.page.is_closed():
            self._state.buttons.discard(button)
            return
        release = asyncio.create_task(self.page.mouse.up(button=button) if click_count == 1
                                      else self.page.mouse.up(button=button, click_count=click_count))
        cancelled = False
        while not release.done():
            try:
                await asyncio.shield(release)
            except asyncio.CancelledError:
                cancelled = True
        release.result()
        self._state.buttons.discard(button)
        if cancelled:
            raise asyncio.CancelledError()

    async def _click_at_end(self, plan, button, hold_ms, count=1, interval_ms=0):
        result = await self._dispatch(plan)
        for i in range(count):
            try:
                self._state.buttons.add(button)
                if count == 1:
                    await self.page.mouse.down(button=button)
                else:
                    await self.page.mouse.down(button=button, click_count=i+1)
                await asyncio.sleep(hold_ms/1000)
            finally:
                await self._release_button(button, click_count=i+1)
            if i+1 < count:
                await asyncio.sleep(interval_ms/1000)
        return result

    async def click(self, x, y, *, seed=None, duration_s=None, button='left', hold_ms=None):
        async with self._state.lock:
            self._free_buttons()
            hold_ms = await self._hold(button, hold_ms, seed)
            plan = await self._plan((x, y), 'click', seed, duration_s)
            return await self._click_at_end(plan, button, hold_ms)

    async def click_element(self, locator, *, offset=None, seed=None, duration_s=None,
                            button='left', hold_ms=None, timeout_ms=30000):
        async with self._state.lock:
            self._free_buttons()
            self._known_position()
            hold_ms = await self._hold(button, hold_ms, seed)
            end = await self._element_box(locator, offset, timeout_ms)
            plan = await self._plan(end, 'click', seed, duration_s)
            return await self._click_at_end(plan, button, hold_ms)

    async def dblclick(self, x, y, *, seed=None, duration_s=None,
                       button='left', hold_ms=None, interval_ms=80):
        _check_click(button, interval_ms)
        async with self._state.lock:
            self._free_buttons()
            hold_ms = await self._hold(button, hold_ms, seed)
            plan = await self._plan((x, y), 'click', seed, duration_s)
            return await self._click_at_end(plan, button, hold_ms, 2, interval_ms)

    async def down(self, *, button='left'):
        _check_button(button)
        async with self._state.lock:
            self._check_position(*self._known_position())
            if button in self._state.buttons:
                raise RuntimeError('Button is already held')
            try:
                self._state.buttons.add(button)
                await self.page.mouse.down(button=button)
            except BaseException:
                await self._release_button(button)
                raise

    async def up(self, *, button='left'):
        _check_button(button)
        async with self._state.lock:
            await self._release_button(button)

    async def wheel(self, delta_x=0, delta_y=0):
        """Native wheel event; no trained scrolling trajectory is available."""
        if not all(_finite(v) for v in (delta_x, delta_y)):
            raise ValueError('Wheel deltas must be finite numbers')
        async with self._state.lock:
            if self.page.is_closed():
                raise RuntimeError('Page is closed')
            await self.page.mouse.wheel(delta_x, delta_y)

    async def _drag(self, plan, button, press_delay_ms, release_delay_ms):
        try:
            self._state.buttons.add(button)
            await self.page.mouse.down(button=button)
            await asyncio.sleep(press_delay_ms/1000)
            result = await self._dispatch(plan)
            await asyncio.sleep(release_delay_ms/1000)
        finally:
            await self._release_button(button)
        return result

    async def drag_by(self, dx, dy=0, *, duration_s=None, seed=None,
                      button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        async with self._state.lock:
            self._free_buttons()
            plan = await self._plan(self._offset(dx, dy), 'drag', seed, duration_s)
            return await self._drag(plan, button, press_delay_ms, release_delay_ms)

    async def drag_to(self, x, y, *, duration_s=None, seed=None,
                      button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        async with self._state.lock:
            self._free_buttons()
            plan = await self._plan((x, y), 'drag', seed, duration_s)
            return await self._drag(plan, button, press_delay_ms, release_delay_ms)

    async def drag_between(self, x1, y1, x2, y2, *, duration_s=None, seed=None,
                           button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        async with self._state.lock:
            self._free_buttons()
            plan = await self._plan((x2, y2), 'drag', seed, duration_s, start=(x1, y1))
            await self._position_at(x1, y1)
            return await self._drag(plan, button, press_delay_ms, release_delay_ms)

    async def drag_element(self, locator, dx, dy=0, *, start_offset=None, duration_s=None, seed=None,
                           button='left', press_delay_ms=40,
                           release_delay_ms=40, timeout_ms=30000):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        if not all(_finite(v) for v in (dx, dy)) or (dx == 0 and dy == 0):
            raise ValueError('Drag offsets must be finite and nonzero together')
        async with self._state.lock:
            self._free_buttons()
            start = await self._element_box(locator, start_offset, timeout_ms)
            plan = await self._plan((start[0]+dx, start[1]+dy), 'drag', seed, duration_s, start=start)
            await self._position_at(*start)
            return await self._drag(plan, button, press_delay_ms, release_delay_ms)

    async def drag_element_to(self, locator, target, *, start_offset=None, target_offset=None, duration_s=None,
                              seed=None, button='left', press_delay_ms=40,
                              release_delay_ms=40, timeout_ms=30000):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        locator = self._locator(locator, start_offset, timeout_ms)
        target = self._locator(target, target_offset, timeout_ms)
        async with self._state.lock:
            self._free_buttons()
            await locator.hover(trial=True, timeout=timeout_ms)
            await target.hover(trial=True, timeout=timeout_ms)
            # Read both boxes after scrolling; require both points to remain in the viewport.
            start = self._element_point(await locator.bounding_box(timeout=timeout_ms), start_offset)
            box = await target.bounding_box(timeout=timeout_ms)
            end = self._element_point(box, target_offset)
            plan = await self._plan(end, 'drag', seed, duration_s, start=start)
            await self._position_at(*start)
            return await self._drag(plan, button, press_delay_ms, release_delay_ms)


# Synchronous counterpart generated from the same operation definitions.
class SyncTrajectoryMouse(_MouseBase):

    def __init__(self, page, model: TrajectoryModel | str | Path | None=None, *, viewport=None, **model_options):
        self._initialize(page, model, viewport, async_mode=False, model_options=model_options)

    def _infer(self, function, *args, **kwargs):
        return function(*args, **kwargs)

    def _plan(self, end, action, seed, duration_s, *, start=None):
        start = self._known_position() if start is None else start
        self._check_position(*start)
        self._check_position(*end)
        request = MotionRequest(start, end, action, duration_s, seed=seed)
        validate_request(request)
        if action == 'drag' and tuple(start) == tuple(end):
            raise ValueError('Drag displacement must be nonzero')
        return self._infer(self.model.generate, request, viewport=self._viewport())

    def _position_at(self, x, y):
        self._check_position(x, y)
        self._state.position = None
        self.page.mouse.move(x, y, steps=1)
        self._state.position = (x, y)

    def synchronize(self, x, y):
        """Immediate positioning and state synchronization; no model movement."""
        with self._state.lock:
            self._position_at(x, y)

    def _dispatch(self, plan):
        points = plan.points
        times = [p[2] for p in points]
        start = time.perf_counter()
        index, sent, skipped, late = (1, 0, 0, 0.0)
        while index < len(points):
            time.sleep(max(0, start + times[index] - time.perf_counter()))
            elapsed = time.perf_counter() - start
            current = min(len(points) - 1, max(index, bisect.bisect_right(times, elapsed) - 1))
            skipped += current - index
            index = current
            px, py, t = points[index]
            late = max(late, elapsed - t)
            try:
                self.page.mouse.move(px, py, steps=1)
            except BaseException:
                self._state.position = None
                raise
            self._state.position = (px, py)
            sent += 1
            index += 1
        return MotionExecution(plan, sent, skipped, time.perf_counter() - start, late)

    def move(self, x, y, *, seed=None, duration_s=None):
        """Move to absolute CSS coordinates; held-button movement uses the drag task."""
        with self._state.lock:
            action = 'drag' if self._state.buttons else 'move'
            plan = self._plan((x, y), action, seed, duration_s)
            return self._dispatch(plan)

    def move_to(self, x, y, **kwargs):
        return self.move(x, y, **kwargs)

    def hover(self, x, y, **kwargs):
        return self.move(x, y, **kwargs)

    def move_by(self, dx, dy=0, *, seed=None, duration_s=None):
        with self._state.lock:
            end = self._offset(dx, dy)
            plan = self._plan(end, 'drag' if self._state.buttons else 'move', seed, duration_s)
            return self._dispatch(plan)

    def move_between(self, x1, y1, x2, y2, *, seed=None, duration_s=None):
        """Validate the whole path, position immediately at A, then move A to B using the model."""
        with self._state.lock:
            self._free_buttons()
            plan = self._plan((x2, y2), 'move', seed, duration_s, start=(x1, y1))
            self._position_at(x1, y1)
            return self._dispatch(plan)

    def _element_box(self, locator, offset, timeout_ms):
        locator = self._locator(locator, offset, timeout_ms)
        locator.hover(trial=True, timeout=timeout_ms)
        box = locator.bounding_box(timeout=timeout_ms)
        return self._element_point(box, offset)

    def move_to_element(self, locator, *, offset=None, seed=None, duration_s=None, timeout_ms=30000):
        with self._state.lock:
            self._known_position()
            end = self._element_box(locator, offset, timeout_ms)
            plan = self._plan(end, 'drag' if self._state.buttons else 'move', seed, duration_s)
            return self._dispatch(plan)

    def hover_element(self, locator, **kwargs):
        return self.move_to_element(locator, **kwargs)

    def _hold(self, button, hold_ms, seed):
        _check_button(button)
        self.last_click_hold = None
        if hold_ms is None:
            self.last_click_hold = self._infer(self.model.sample_click_hold, button=button, seed=seed)
            hold_ms = self.last_click_hold['hold_ms']
        _check_click(button, hold_ms)
        return hold_ms

    def _release_button(self, button, click_count=1):
        if not self.page.is_closed():
            if click_count == 1:
                self.page.mouse.up(button=button)
            else:
                self.page.mouse.up(button=button, click_count=click_count)
        self._state.buttons.discard(button)

    def _click_at_end(self, plan, button, hold_ms, count=1, interval_ms=0):
        result = self._dispatch(plan)
        for i in range(count):
            try:
                self._state.buttons.add(button)
                if count == 1:
                    self.page.mouse.down(button=button)
                else:
                    self.page.mouse.down(button=button, click_count=i + 1)
                time.sleep(hold_ms / 1000)
            finally:
                self._release_button(button, click_count=i + 1)
            if i + 1 < count:
                time.sleep(interval_ms / 1000)
        return result

    def click(self, x, y, *, seed=None, duration_s=None, button='left', hold_ms=None):
        with self._state.lock:
            self._free_buttons()
            hold_ms = self._hold(button, hold_ms, seed)
            plan = self._plan((x, y), 'click', seed, duration_s)
            return self._click_at_end(plan, button, hold_ms)

    def click_element(self, locator, *, offset=None, seed=None, duration_s=None, button='left', hold_ms=None, timeout_ms=30000):
        with self._state.lock:
            self._free_buttons()
            self._known_position()
            hold_ms = self._hold(button, hold_ms, seed)
            end = self._element_box(locator, offset, timeout_ms)
            plan = self._plan(end, 'click', seed, duration_s)
            return self._click_at_end(plan, button, hold_ms)

    def dblclick(self, x, y, *, seed=None, duration_s=None, button='left', hold_ms=None, interval_ms=80):
        _check_click(button, interval_ms)
        with self._state.lock:
            self._free_buttons()
            hold_ms = self._hold(button, hold_ms, seed)
            plan = self._plan((x, y), 'click', seed, duration_s)
            return self._click_at_end(plan, button, hold_ms, 2, interval_ms)

    def down(self, *, button='left'):
        _check_button(button)
        with self._state.lock:
            self._check_position(*self._known_position())
            if button in self._state.buttons:
                raise RuntimeError('Button is already held')
            try:
                self._state.buttons.add(button)
                self.page.mouse.down(button=button)
            except BaseException:
                self._release_button(button)
                raise

    def up(self, *, button='left'):
        _check_button(button)
        with self._state.lock:
            self._release_button(button)

    def wheel(self, delta_x=0, delta_y=0):
        """Native wheel event; no trained scrolling trajectory is available."""
        if not all((_finite(v) for v in (delta_x, delta_y))):
            raise ValueError('Wheel deltas must be finite numbers')
        with self._state.lock:
            if self.page.is_closed():
                raise RuntimeError('Page is closed')
            self.page.mouse.wheel(delta_x, delta_y)

    def _drag(self, plan, button, press_delay_ms, release_delay_ms):
        try:
            self._state.buttons.add(button)
            self.page.mouse.down(button=button)
            time.sleep(press_delay_ms / 1000)
            result = self._dispatch(plan)
            time.sleep(release_delay_ms / 1000)
        finally:
            self._release_button(button)
        return result

    def drag_by(self, dx, dy=0, *, duration_s=None, seed=None, button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        with self._state.lock:
            self._free_buttons()
            plan = self._plan(self._offset(dx, dy), 'drag', seed, duration_s)
            return self._drag(plan, button, press_delay_ms, release_delay_ms)

    def drag_to(self, x, y, *, duration_s=None, seed=None, button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        with self._state.lock:
            self._free_buttons()
            plan = self._plan((x, y), 'drag', seed, duration_s)
            return self._drag(plan, button, press_delay_ms, release_delay_ms)

    def drag_between(self, x1, y1, x2, y2, *, duration_s=None, seed=None, button='left', press_delay_ms=40, release_delay_ms=40):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        with self._state.lock:
            self._free_buttons()
            plan = self._plan((x2, y2), 'drag', seed, duration_s, start=(x1, y1))
            self._position_at(x1, y1)
            return self._drag(plan, button, press_delay_ms, release_delay_ms)

    def drag_element(self, locator, dx, dy=0, *, start_offset=None, duration_s=None, seed=None, button='left', press_delay_ms=40, release_delay_ms=40, timeout_ms=30000):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        if not all((_finite(v) for v in (dx, dy))) or (dx == 0 and dy == 0):
            raise ValueError('Drag offsets must be finite and nonzero together')
        with self._state.lock:
            self._free_buttons()
            start = self._element_box(locator, start_offset, timeout_ms)
            plan = self._plan((start[0] + dx, start[1] + dy), 'drag', seed, duration_s, start=start)
            self._position_at(*start)
            return self._drag(plan, button, press_delay_ms, release_delay_ms)

    def drag_element_to(self, locator, target, *, start_offset=None, target_offset=None, duration_s=None, seed=None, button='left', press_delay_ms=40, release_delay_ms=40, timeout_ms=30000):
        _check_click(button, press_delay_ms)
        _check_click(button, release_delay_ms)
        locator = self._locator(locator, start_offset, timeout_ms)
        target = self._locator(target, target_offset, timeout_ms)
        with self._state.lock:
            self._free_buttons()
            locator.hover(trial=True, timeout=timeout_ms)
            target.hover(trial=True, timeout=timeout_ms)
            start = self._element_point(locator.bounding_box(timeout=timeout_ms), start_offset)
            box = target.bounding_box(timeout=timeout_ms)
            end = self._element_point(box, target_offset)
            plan = self._plan(end, 'drag', seed, duration_s, start=start)
            self._position_at(*start)
            return self._drag(plan, button, press_delay_ms, release_delay_ms)
