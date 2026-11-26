import asyncio
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from ysbrowser_sdk.sync_api import YSBrowser

spec=importlib.util.spec_from_file_location('drag_demo',Path(__file__).parents[1]/'examples/mouse_drag.py')
demo=importlib.util.module_from_spec(spec);spec.loader.exec_module(demo)
pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]


@pytest.mark.parametrize('async_mode',[False,True])
def test_element_drag_model_and_real_displacement(async_mode):
    args=SimpleNamespace(executable=os.environ['YSBROWSER_EXECUTABLE'],headless=False,keep_open=0)
    if async_mode:asyncio.run(demo.run_async(args))
    else:demo.run_sync(args)


def test_element_offset_scrolling_iframe_and_invalid_inputs():
    with YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=False,context_gpu=False) as browser:
        ctx=browser.new_context();page=ctx.new_page();page.set_viewport_size({'width':1100,'height':750})
        page.set_content('<body style="margin:0"><div style="height:1100px"></div><iframe style="border:0;width:1000px;height:650px"></iframe></body>')
        frame=page.frames[1];frame.set_content(demo.HTML)
        locator=frame.locator('#box');mouse=ctx.mouse(page)
        result=mouse.drag_element(locator,300,60,start_offset=(20,25),duration_s=.2,seed=21)
        demo.check_events(frame.evaluate('JSON.parse(document.documentElement.dataset.events)'))
        events=frame.evaluate('JSON.parse(document.documentElement.dataset.events)')
        down=next(e for e in events if e['type']=='pointerdown')
        assert abs(down['x']-120)<=1 and abs(down['y']-225)<=1
        assert page.evaluate('scrollY')>0
        position=mouse.position
        mouse.drag_by(-120,-40,duration_s=.15,seed=22)
        assert mouse.position==(position[0]-120,position[1]-40)
        mouse.drag_to(*position,duration_s=.15,seed=23)
        assert mouse.position==position
        assert frame.evaluate('Number(document.documentElement.dataset.releases)')==3
        for kwargs in ({'start_offset':(1000,0)}, {'duration_s':-1}):
            with pytest.raises(ValueError):mouse.drag_element(locator,300,**kwargs)
        other=ctx.new_page();other.set_content(demo.HTML)
        with pytest.raises(ValueError,match='belong'):mouse.drag_element(other.locator('#box'),300)
        assert frame.evaluate('Number(document.documentElement.dataset.releases)')==3
        assert result.plan.source=='conditional_flow_matching_transformer'
        assert not any('Move trajectory reused' in warning for warning in result.plan.warnings)
