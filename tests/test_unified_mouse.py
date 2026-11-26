import asyncio
import inspect
from pathlib import Path
import time
import unittest

from ysbrowser_sdk.motion import TrajectoryModel, MotionRequest
from ysbrowser_sdk.mouse import SyncTrajectoryMouse, AsyncTrajectoryMouse
from test_motion import FakePage

ENGINE='conditional_flow_matching_transformer'

class SyncPage:
    viewport_size={'width':1200,'height':900}
    def __init__(self):self.mouse=self;self.events=[]
    def is_closed(self):return False
    def move(self,x,y,steps=1):self.events.append(('move',x,y))
    def down(self,button='left',click_count=1):self.events.append(('down',button,click_count))
    def up(self,button='left',click_count=1):self.events.append(('up',button,click_count))
    def wheel(self,x,y):self.events.append(('wheel',x,y))
    def locator(self,selector):return Locator(self)

class Locator:
    def __init__(self,page,x=250,y=200):self.page=page;self.x=x;self.y=y
    def hover(self,trial=False,timeout=None):assert trial
    def bounding_box(self,timeout=None):return dict(x=self.x,y=self.y,width=40,height=40)

class AsyncLocator(Locator):
    async def hover(self,**kwargs):return super().hover(**kwargs)
    async def bounding_box(self,**kwargs):return super().bounding_box(**kwargs)

class UnifiedModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=TrajectoryModel(steps=8)
    def test_source_routing_is_task_aware(self):
        for dx,dy,source in [(136,0,'user_mousedata'),(400,80,'bogazici'),(-200,0,'bogazici')]:
            p=self.model.generate(MotionRequest((500,400),(500+dx,400+dy),'drag',.1,seed=42))
            self.assertEqual(p.source,ENGINE);self.assertEqual(p.data_source,source);self.assertEqual(p.task,'drag')
        strict=TrajectoryModel(steps=8,drag_source='user_mousedata')
        with self.assertRaises(ValueError):strict.generate(MotionRequest((0,0),(50,0),'drag'))
    def test_invalid_source_and_options(self):
        for kw in ({'drag_source':'missing'},{'click_source':'user_mousedata'},{'allow_extrapolation':1}):
            with self.assertRaises(ValueError):TrajectoryModel(**kw)
    def test_single_trajectory_and_click_time(self):
        r=self.model.generate_single_trajectory(136,seed=42)
        self.assertEqual(r['trajectory'][-1],[136,0,r['duration_s']])
        self.assertEqual(r['engine'],ENGINE)
        self.assertGreater(self.model.sample_click_hold(seed=42)['hold_ms'],0)
    def test_removed_assets_and_exports(self):
        import ysbrowser_sdk.motion as module
        folder=Path(module.__file__).parent
        self.assertFalse(hasattr(module,'DragTrajectoryModel'))
        self.assertFalse((folder/'drag.py').exists());self.assertFalse((folder/'_drag_runtime.py').exists())
        self.assertFalse((folder/'assets/drag_model.json').exists())

class SyncMouseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.model=TrajectoryModel(steps=8)
    def setUp(self):self.page=SyncPage();self.mouse=SyncTrajectoryMouse(self.page,self.model)
    def test_between_absolute_relative_and_hover(self):
        p=self.mouse.move_between(100,100,400,200,duration_s=.01,seed=42)
        self.assertEqual(self.page.events[0],('move',100,100));self.assertEqual(p.plan.points[0],[100,100,0])
        for fn,args,end in [(self.mouse.move_to,(500,250),(500,250)),(self.mouse.move_by,(-100,30),(400,280)),(self.mouse.hover,(200,150),(200,150))]:
            r=fn(*args,duration_s=.01,seed=42)
            self.assertEqual(self.mouse.position,end);self.assertEqual(r.plan.source,ENGINE)
    def test_between_validates_before_initial_jump(self):
        for args,kw in [((100,100,400,200),{'duration_s':-1}),((100,100,2000,20),{}),((100,100,400,200),{'seed':True})]:
            with self.assertRaises(ValueError):self.mouse.move_between(*args,**kw)
            self.assertEqual(self.page.events,[])
    def test_drag_between_element_and_target(self):
        for fn,args,kwargs,end in [
            (self.mouse.drag_between,(100,100,236,100),{},(236,100)),
            (self.mouse.drag_element,(Locator(self.page),136),{'start_offset':(10,12)},(396,212)),
            (self.mouse.drag_element_to,(Locator(self.page),Locator(self.page,600,300)),{},(620,320))]:
            result=fn(*args,duration_s=.01,seed=42,press_delay_ms=0,release_delay_ms=0,**kwargs)
            self.assertEqual(result.plan.task,'drag');self.assertEqual(self.mouse.position,end)
            self.assertEqual(self.page.events[-1],('up','left',1));self.assertFalse(self.mouse.pressed_buttons)
    def test_element_hover_click_and_double_click(self):
        self.mouse.synchronize(100,100)
        self.mouse.move_to_element(Locator(self.page),duration_s=.01,seed=42)
        result=self.mouse.click_element(Locator(self.page,500),duration_s=.01,seed=42,hold_ms=0)
        self.assertEqual(result.plan.task,'approach_click')
        self.mouse.dblclick(700,220,duration_s=.01,seed=42,hold_ms=0,interval_ms=0)
        self.assertEqual(self.page.events[-4:],[('down','left',1),('up','left',1),('down','left',2),('up','left',2)])
    def test_manual_press_moves_use_drag_branch_and_wheel(self):
        self.mouse.synchronize(100,100);self.mouse.down()
        other=SyncTrajectoryMouse(self.page,self.model)
        self.assertEqual(other.pressed_buttons,frozenset(['left']))
        with self.assertRaises(RuntimeError):other.click(200,200)
        r=other.move_by(136,0,duration_s=.01,seed=42)
        self.assertEqual(r.plan.task,'drag')
        other.up();self.assertFalse(self.mouse.pressed_buttons)
        self.mouse.wheel(0,120);self.assertEqual(self.page.events[-1],('wheel',0,120))
    def test_press_failure_attempts_release(self):
        self.mouse.synchronize(100,100)
        def fail(**kwargs):raise RuntimeError('down failure')
        self.page.down=fail
        with self.assertRaisesRegex(RuntimeError,'down failure'):self.mouse.down()
        self.assertEqual(self.page.events[-1],('up','left',1));self.assertFalse(self.mouse.pressed_buttons)
    def test_removed_algorithm_options_rejected(self):
        with self.assertRaises(ValueError):SyncTrajectoryMouse(self.page,self.model,fallback='minimum_jerk')
        with self.assertRaises(TypeError):self.mouse.drag_between(100,100,236,100,trajectory='minimum_jerk')
        self.assertEqual(self.page.events,[])

class AsyncMouseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page=FakePage();self.page.viewport_size={'width':1200,'height':900}
        self.model=TrajectoryModel(steps=8);self.mouse=AsyncTrajectoryMouse(self.page,self.model)
    async def test_between_element_and_manual_drag(self):
        result=await self.mouse.move_between(100,100,400,250,duration_s=.01,seed=42)
        self.assertEqual(result.plan.source,ENGINE)
        await self.mouse.move_to_element(AsyncLocator(self.page),duration_s=.01,seed=42)
        await self.mouse.down()
        result=await self.mouse.move_by(136,0,duration_s=.01,seed=42)
        self.assertEqual(result.plan.task,'drag')
        await self.mouse.up();self.assertFalse(self.mouse.pressed_buttons)
        result=await self.mouse.drag_element_to(AsyncLocator(self.page),AsyncLocator(self.page,600),duration_s=.01,seed=42,press_delay_ms=0,release_delay_ms=0)
        self.assertEqual(self.mouse.position,(620,220));self.assertEqual(result.plan.task,'drag')
    async def test_cancel_inference_has_no_browser_side_effects(self):
        entered=asyncio.Event();loop=asyncio.get_running_loop();original=self.model.generate
        def slow(*args,**kwargs):
            loop.call_soon_threadsafe(entered.set);time.sleep(.15);return original(*args,**kwargs)
        self.model.generate=slow
        task=asyncio.create_task(self.mouse.move_between(100,100,400,200,duration_s=.01,seed=42))
        await asyncio.wait_for(entered.wait(),1);task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(self.page.events,[]);self.assertIsNone(self.mouse.position)
    async def test_sync_async_public_signatures_match(self):
        for name,method in inspect.getmembers(SyncTrajectoryMouse,inspect.isfunction):
            if not name.startswith('_'):
                self.assertEqual(inspect.signature(method),inspect.signature(getattr(AsyncTrajectoryMouse,name)),name)
