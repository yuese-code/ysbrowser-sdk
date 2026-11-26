"""Visible browser tests against an in-memory page, with no external website."""
import ast
import asyncio
import inspect
import json
import os
from pathlib import Path

import pytest
from ysbrowser_sdk.async_api import YSBrowser as AsyncBrowser
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser

pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]
HTML='''<!doctype html><style>body{margin:0;height:1200px}#handle{position:absolute;left:100px;top:300px;width:40px;height:40px;background:#47a}#drop{position:absolute;left:500px;top:300px;width:40px;height:40px;background:#aaa}#target{position:absolute;left:700px;top:200px;width:80px;height:40px}#host{position:absolute;left:650px;top:400px}iframe{position:absolute;left:20px;top:460px;width:500px;height:220px;border:0}</style>
<button id="target">Target</button><div id="handle"></div><div id="drop"></div><div id="host"></div><iframe></iframe>
<script>
const d=document.documentElement.dataset;d.clicks=0;d.doubles=0;d.closed=0;d.wheels=0;d.buttons=0;
document.addEventListener('pointermove',e=>d.buttons=e.buttons);document.addEventListener('pointerup',e=>d.buttons=e.buttons);
document.addEventListener('wheel',e=>d.wheels=Number(d.wheels)+1);
document.querySelector('#target').onclick=()=>d.clicks=Number(d.clicks)+1;
document.querySelector('#target').ondblclick=()=>d.doubles=Number(d.doubles)+1;
const shadow=document.querySelector('#host').attachShadow({mode:'closed'});shadow.innerHTML='<button style="width:100px;height:40px">Closed</button>';shadow.querySelector('button').onclick=()=>d.closed=Number(d.closed)+1;
const h=document.querySelector('#handle');let held=false,ox=0,oy=0;
h.onpointerdown=e=>{held=true;ox=e.clientX-h.offsetLeft;oy=e.clientY-h.offsetTop;h.setPointerCapture(e.pointerId)};
h.onpointermove=e=>{if(held){h.style.left=(e.clientX-ox)+'px';h.style.top=(e.clientY-oy)+'px'}};
h.onpointerup=()=>held=false;
</script>'''

async def exercise(browser):
    context=await browser.new_context()
    page=await context.new_page()
    await page.set_viewport_size({'width':1100,'height':750})
    await page.set_content(HTML)
    frame=page.frames[1]
    await frame.set_content('<button style="position:absolute;left:100px;top:60px;width:80px;height:40px" onclick="document.body.dataset.clicked=1">Frame</button>')
    mouse=context.mouse(page)
    plans=[]
    plans.append(await mouse.move_between(100,100,400,150,duration_s=.12,seed=42))
    plans.append(await mouse.move_by(100,50,duration_s=.12,seed=42))
    plans.append(await mouse.move_to(600,220,duration_s=.12,seed=42))
    plans.append(await mouse.hover_element(page.locator('#target'),duration_s=.12,seed=42))
    plans.append(await mouse.click_element(page.locator('#target'),seed=42))
    assert await page.evaluate('Number(document.documentElement.dataset.clicks)')==1
    await mouse.dblclick(740,220,seed=42,hold_ms=10,interval_ms=30)
    assert await page.evaluate('Number(document.documentElement.dataset.doubles)')==1
    await mouse.down()
    manual=await mouse.move_by(136,0,duration_s=.12,seed=42)
    assert manual.plan.task=='drag'
    await mouse.up()
    assert not mouse.pressed_buttons
    plans.append(await mouse.drag_between(200,100,336,100,duration_s=.12,seed=42))
    drag=await mouse.drag_element(page.locator('#handle'),136,seed=42,duration_s=.12)
    assert drag.plan.data_source=='user_mousedata'
    assert abs((await page.locator('#handle').bounding_box())['x']-236)<1
    plans.append(drag)
    dropped=await mouse.drag_element_to(page.locator('#handle'),page.locator('#drop'),seed=42,duration_s=.12)
    assert dropped.plan.data_source=='bogazici'
    assert abs((await page.locator('#handle').bounding_box())['x']-500)<1
    plans.append(dropped)
    plans.append(await mouse.click_element(page.frame_locator('iframe').get_by_role('button',name='Frame'),seed=42,duration_s=.12))
    assert await frame.evaluate('document.body.dataset.clicked')=='1'
    plans.append(await mouse.click_element(page.locator('#host').get_by_role('button',name='Closed'),seed=42,duration_s=.12))
    assert await page.evaluate('Number(document.documentElement.dataset.closed)')==1
    await mouse.wheel(0,80)
    await page.wait_for_function('Number(document.documentElement.dataset.wheels)>0')
    assert await page.evaluate('Number(document.documentElement.dataset.buttons)')==0
    assert all(p.plan.source in ('conditional_flow_matching_transformer','stationary') for p in plans)
    return {'headless':False,'external_sites':False,'iframe_click':True,'closed_shadow_click':True,
            'native_double_click':True,'wheel_event':True,'source_routing':True,
            'results':[{'engine':p.plan.source,'task':p.plan.task,'data_source':p.plan.data_source,
                        'dispatched':p.dispatched_points,'skipped':p.skipped_points} for p in plans]}

class Syncify(ast.NodeTransformer):
    def visit_Await(self,node):return self.visit(node.value)
    def visit_AsyncFunctionDef(self,node):
        node=self.generic_visit(node)
        return ast.copy_location(ast.FunctionDef(name='exercise_sync',args=node.args,body=node.body,decorator_list=[],returns=None,type_comment=None),node)

exec(compile(ast.fix_missing_locations(Syncify().visit(ast.parse(inspect.getsource(exercise)))),__file__,'exec'))

@pytest.mark.parametrize('async_mode',[False,True])
def test_unified_visible_api(async_mode):
    if async_mode:
        async def run():
            async with AsyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=False,context_gpu=False) as browser:
                return await exercise(browser)
        report=asyncio.run(run())
    else:
        with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=False,context_gpu=False) as browser:
            report=exercise_sync(browser)
    if os.getenv('YSBROWSER_TEST_REPORT_DIR'):
        folder=Path(os.environ['YSBROWSER_TEST_REPORT_DIR']);folder.mkdir(exist_ok=True,parents=True)
        (folder/('unified-async.json' if async_mode else 'unified-sync.json')).write_text(json.dumps(report,indent=2))
