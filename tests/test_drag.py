import asyncio
import math
import unittest

from test_motion import FakePage
from ysbrowser_sdk.async_api import TrajectoryMouse, MotionRequest, TrajectoryModel


class DragTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page=FakePage()
        self.page.viewport_size={'width':1100,'height':750}
        self.mouse=TrajectoryMouse(self.page)
        await self.mouse.synchronize(100,100)
        self.page.events.clear()

    async def test_explicit_transformer_uses_drag_task_with_button_held(self):
        model=TrajectoryModel()
        mouse=TrajectoryMouse(self.page,model=model)
        expected=model.generate(MotionRequest((100,100),(400,160),'drag',.08,seed=21))
        result=await mouse.drag_by(300,60,duration_s=.08,seed=21)
        self.assertIs(mouse.model,model)
        self.assertEqual(result.plan.points,expected.points)
        self.assertEqual(result.plan.source,'conditional_flow_matching_transformer')
        self.assertEqual(self.page.events[0],('down','left'))
        self.assertEqual(self.page.events[-2],('move',400,160))
        self.assertEqual(self.page.events[-1],('up','left'))
        self.assertTrue(all(e[0]=='move' for e in self.page.events[1:-1]))
        self.assertEqual(result.dispatched_points+result.skipped_points,len(result.plan.points)-1)

    async def test_default_uses_one_transformer_for_drag_move_click(self):
        result=await self.mouse.drag_by(140,0,duration_s=.08,seed=42,press_delay_ms=0,release_delay_ms=0)
        self.assertEqual(result.plan.source,'conditional_flow_matching_transformer')
        self.assertEqual(result.plan.points[0],[100,100,0.])
        self.assertEqual(result.plan.points[-1],[240,100,.08])
        self.assertFalse(any('Move trajectory reused' in w for w in result.plan.warnings))
        self.assertEqual(self.page.events[0],('down','left'))
        self.assertEqual(self.page.events[-1],('up','left'))
        move=await self.mouse.move(380,100,duration_s=.04,seed=43)
        click=await self.mouse.click(520,100,duration_s=.04,hold_ms=0,seed=44)
        self.assertEqual(move.plan.source,'conditional_flow_matching_transformer')
        self.assertEqual(click.plan.source,'conditional_flow_matching_transformer')

    async def test_removed_algorithm_rejected_without_events(self):
        with self.assertRaises(TypeError):
            await self.mouse.drag_to(20,40,duration_s=.04,trajectory='minimum_jerk')
        self.assertEqual(self.page.events,[])

    async def test_invalid_requests_do_not_press_button(self):
        for dx,dy,kwargs in [(0,0,{}),(math.nan,0,{}),(300,0,{'duration_s':0}),
                             (300,0,{'button':'bad'}),
                             (300,0,{'release_delay_ms':-1}),(3000,0,{})]:
            with self.assertRaises(ValueError):await self.mouse.drag_by(dx,dy,**kwargs)
            self.assertEqual(self.page.events,[])

    async def test_cancel_during_drag_releases_and_invalidates_position(self):
        self.page.delay=.5;self.page.moving.clear()
        task=asyncio.create_task(self.mouse.drag_by(300,60,duration_s=.1,seed=21))
        await asyncio.wait_for(self.page.moving.wait(),2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(self.page.events[-1],('up','left'))
        self.assertIsNone(self.mouse.position)

    async def test_cancel_before_movement_releases_and_keeps_position(self):
        task=asyncio.create_task(self.mouse.drag_by(300,60,press_delay_ms=3000,seed=21))
        await asyncio.wait_for(self.page.pressed.wait(),2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(self.page.events,[('down','left'),('up','left')])
        self.assertEqual(self.mouse.position,(100,100))

    async def test_drag_serializes_following_move(self):
        other=TrajectoryMouse(self.page)
        drag=asyncio.create_task(self.mouse.drag_by(300,60,duration_s=.08,seed=21))
        await asyncio.wait_for(self.page.pressed.wait(),2)
        following=asyncio.create_task(other.move(200,200,duration_s=.04,seed=22))
        await drag
        result=await following
        self.assertEqual(result.plan.points[0][:2],[400,160])
        up=next(i for i,e in enumerate(self.page.events) if e[0]=='up')
        self.assertTrue(all(e[0]=='move' for e in self.page.events[up+1:]))

    async def test_repeated_cancel_during_drag_release_keeps_page_lock(self):
        entered=asyncio.Event();finish=asyncio.Event()
        original_up=self.page.up
        async def blocked_up(button='left'):
            entered.set()
            await finish.wait()
            await original_up(button)
        self.page.up=blocked_up
        task=asyncio.create_task(self.mouse.drag_by(140,0,duration_s=1.3,press_delay_ms=3000,seed=42))
        await asyncio.wait_for(self.page.pressed.wait(),2)
        task.cancel()
        await asyncio.wait_for(entered.wait(),2)
        other=TrajectoryMouse(self.page)
        following=asyncio.create_task(other.move(240,100,duration_s=.04,seed=3))
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.assertFalse(following.done())
        self.assertEqual(self.page.events,[('down','left')])
        finish.set()
        with self.assertRaises(asyncio.CancelledError):await task
        await following
        self.assertEqual(self.page.events[:2],[('down','left'),('up','left')])
        self.assertEqual(sum(e[0]=='up' for e in self.page.events),1)
        self.assertTrue(all(e[0]=='move' for e in self.page.events[2:]))
