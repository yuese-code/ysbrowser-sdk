import asyncio
import math
from pathlib import Path
import unittest

from ysbrowser_sdk.motion.contract import MotionRequest,validate_plan
from ysbrowser_sdk.motion import TrajectoryModel
from ysbrowser_sdk.async_api import TrajectoryMouse as AsyncTrajectoryMouse

MODEL=None


class ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=TrajectoryModel(MODEL)

    def test_endpoint_time_seed_and_variation(self):
        request=MotionRequest((20,30),(410,210),'click',.4,seed=9)
        a=self.model.generate(request);b=self.model.generate(request)
        self.assertEqual(a.points,b.points)
        self.assertEqual(a.points[0],[20,30,0])
        self.assertEqual(a.points[-1],[410,210,.4])
        self.assertTrue(all(y[2]>x[2] for x,y in zip(a.points,a.points[1:])))
        c=self.model.generate(MotionRequest((20,30),(410,210),'click',.4,seed=10))
        self.assertNotEqual(a.points,c.points)

    def test_removed_request_size_is_rejected(self):
        with self.assertRaises(TypeError):
            MotionRequest((0, 0), (20, 10), target_size=(30, 40))

    def test_all_directions_are_valid(self):
        for i in range(8):
            angle=i*math.pi/4
            r=MotionRequest((500,500),(500+300*math.cos(angle),500+300*math.sin(angle)),seed=i)
            p=self.model.generate(r,viewport=(1000,1000))
            validate_plan(r,p.points)
            self.assertTrue(all(0<=x<1000 and 0<=y<1000 for x,y,_ in p.points))

    def test_out_of_domain_and_removed_fallback(self):
        r=MotionRequest((0,0),(10000,0),seed=1)
        with self.assertRaises(ValueError):self.model.generate(r)
        with self.assertRaises(TypeError):self.model.generate(r,fallback='minimum_jerk')

    def test_unsupported_and_invalid_input(self):
        self.assertEqual(self.model.generate(MotionRequest((0,0),(200,0),'drag',seed=42)).task, 'drag')
        for r in [MotionRequest((0,0),(math.nan,10)),MotionRequest((0,0),(200,10),duration_s=-1)]:
            with self.assertRaises(ValueError):self.model.generate(r)
        with self.assertRaises(ValueError):self.model.generate(MotionRequest((0,0),(200,10)),viewport=(100,100))

    def test_stationary_is_explicit(self):
        p=self.model.generate(MotionRequest((50,50),(50,50)))
        self.assertEqual(p.source,'stationary')
        self.assertEqual(p.points,[[50,50,0.],[50,50,.016]])


class FakePage:
    def __init__(self):self.mouse=self;self.events=[];self.pressed=asyncio.Event();self.moving=asyncio.Event();self.delay=0
    def is_closed(self):return False
    async def move(self,x,y,steps=1):
        self.events.append(('move',x,y))
        self.moving.set()
        await asyncio.sleep(self.delay)
    async def down(self,button='left'):
        self.events.append(('down',button));self.pressed.set()
    async def up(self,button='left'):self.events.append(('up',button))


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page=FakePage();self.model=TrajectoryModel(MODEL)
        self.mouse=AsyncTrajectoryMouse(self.page,self.model)

    async def test_requires_known_position(self):
        with self.assertRaises(RuntimeError):await self.mouse.move(200,200)
        self.assertEqual(self.page.events,[])

    async def test_click_waits_for_endpoint(self):
        await self.mouse.synchronize(50,50)
        await self.mouse.click(300,200,duration_s=.04,seed=2)
        down=next(i for i,e in enumerate(self.page.events) if e[0]=='down')
        self.assertEqual(self.page.events[down-1],('move',300,200))
        self.assertEqual(self.page.events[-1],('up','left'))

    async def test_cancellation_releases_owned_button(self):
        await self.mouse.synchronize(50,50)
        task=asyncio.create_task(self.mouse.click(300,200,duration_s=.04,hold_ms=3000,seed=2))
        await asyncio.wait_for(self.page.pressed.wait(),1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(self.page.events[-1],('up','left'))

    async def test_interrupted_dispatch_invalidates_position(self):
        await self.mouse.synchronize(50,50);self.page.delay=.5;self.page.moving.clear()
        task=asyncio.create_task(self.mouse.move(300,200,duration_s=.1,seed=2))
        await asyncio.wait_for(self.page.moving.wait(),2);task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertIsNone(self.mouse.position)
        with self.assertRaises(RuntimeError):await self.mouse.move(400,300)

    async def test_two_adapters_share_serialized_state(self):
        other=AsyncTrajectoryMouse(self.page,self.model)
        await self.mouse.synchronize(50,50)
        first,second=await asyncio.gather(self.mouse.move(300,200,duration_s=.04,seed=2),
                                         other.move(100,100,duration_s=.04,seed=3))
        self.assertEqual(second.plan.points[0][:2],[300,200])
        self.assertEqual(self.mouse.position,(100,100))

    async def test_invalid_arguments_have_no_browser_side_effects(self):
        await self.mouse.synchronize(50,50)
        before=list(self.page.events)
        for args in ({'hold_ms':True}, {'hold_ms':'40'}, {'button':'bad'},
                     {'duration_s':True}, {'seed':'seed'}):
            with self.assertRaises(ValueError):
                await self.mouse.click(300,200,**args)
            self.assertEqual(self.page.events,before)
        self.page.viewport_size={'width':100,'height':100}
        with self.assertRaises(ValueError):await self.mouse.move(300,200)
        self.assertEqual(self.page.events,before)

    async def test_repeated_cancellation_waits_for_release_before_next_move(self):
        release_entered=asyncio.Event();allow_release=asyncio.Event()
        original_up=self.page.up
        async def blocked_up(button='left'):
            release_entered.set()
            await allow_release.wait()
            await original_up(button)
        self.page.up=blocked_up
        await self.mouse.synchronize(50,50)
        task=asyncio.create_task(self.mouse.click(300,200,duration_s=.04,hold_ms=3000,seed=2))
        await asyncio.wait_for(self.page.pressed.wait(),2)
        task.cancel()
        await asyncio.wait_for(release_entered.wait(),2)
        other=AsyncTrajectoryMouse(self.page,self.model)
        following=asyncio.create_task(other.move(200,150,duration_s=.04,seed=3))
        task.cancel()
        await asyncio.sleep(0)
        self.assertFalse(following.done())
        self.assertFalse(task.done())
        allow_release.set()
        with self.assertRaises(asyncio.CancelledError):await task
        result=await following
        up=next(i for i,e in enumerate(self.page.events) if e[0]=='up')
        self.assertEqual(self.page.events[up-1][0],'down')
        self.assertTrue(all(e[0]=='move' for e in self.page.events[up+1:]))
        self.assertEqual(result.dispatched_points+result.skipped_points,len(result.plan.points)-1)


if __name__=='__main__':unittest.main()
