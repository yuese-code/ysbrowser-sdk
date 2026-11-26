"""Real YSbrowser SDK checks against a local in-memory page, async and sync."""
import asyncio
import json
from pathlib import Path
import sys

import os
import pytest
from ysbrowser_sdk.async_api import YSBrowser as AsyncBrowser, TrajectoryMouse as AsyncMouse
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser, TrajectoryMouse as SyncMouse

BROWSER=os.getenv('YSBROWSER_EXECUTABLE', r'G:\151\src\out\test\chrome.exe')
pytestmark=[pytest.mark.integration, pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'), reason='Set YSBROWSER_EXECUTABLE')]
HTML='''<!doctype html><html><body style="margin:0;background:#fafafa">
<button id="target" style="position:absolute;left:660px;top:360px;width:80px;height:80px">Click</button>
<script>
document.documentElement.dataset.events='[]';document.documentElement.dataset.clicks='0';
for(const type of ['mousemove','mousedown','mouseup'])document.addEventListener(type,e=>{const data=document.documentElement.dataset;const list=JSON.parse(data.events);list.push({type,x:e.clientX,y:e.clientY,buttons:e.buttons,t:performance.now(),trusted:e.isTrusted});data.events=JSON.stringify(list);});
document.querySelector('#target').onclick=()=>{document.documentElement.dataset.clicks=String(Number(document.documentElement.dataset.clicks)+1)};
</script></body></html>'''


def check(events):
    downs=[i for i,e in enumerate(events) if e['type']=='mousedown']
    assert len(downs)==1
    k=downs[0]
    assert k>2
    assert events[k-1]['type']=='mousemove'
    assert (events[k-1]['x'],events[k-1]['y'])==(700,400)
    assert events[-1]['type']=='mouseup'
    assert all(e['trusted'] for e in events)
    assert all(b['t']>=a['t'] for a,b in zip(events,events[1:]))
    return {'events':len(events),'moves':sum(e['type']=='mousemove' for e in events),
            'button_after_endpoint':True,'trusted_browser_events':True}


async def async_check():
    async with AsyncBrowser(executable_path=BROWSER,headless=False,context_gpu=False) as browser:
        ctx=await browser.new_context(name='mouse-model-qa')
        page=await ctx.new_page();await page.set_viewport_size({'width':1100,'height':750})
        await page.set_content(HTML)
        mouse=ctx.mouse(page)
        assert isinstance(mouse, AsyncMouse)
        await mouse.synchronize(50,80)
        await page.evaluate("document.documentElement.dataset.events='[]'")
        result=await mouse.click(700,400,duration_s=.5,seed=21)
        assert await page.evaluate('Number(document.documentElement.dataset.clicks)')==1
        report=check(await page.evaluate('JSON.parse(document.documentElement.dataset.events)'))
        report.update(actual_elapsed_s=result.elapsed_s,scheduled_duration_s=.5,
                      skipped_schedule_points=result.skipped_points,max_lateness_s=result.max_lateness_s,
                      source=result.plan.source)
        await page.evaluate("document.documentElement.dataset.events='[]'")
        task=asyncio.create_task(mouse.click(700,400,hold_ms=3000,seed=22))
        await page.wait_for_function("JSON.parse(document.documentElement.dataset.events).some(e=>e.type==='mousedown')")
        task.cancel()
        try:await task
        except asyncio.CancelledError:pass
        await page.wait_for_function("JSON.parse(document.documentElement.dataset.events).some(e=>e.type==='mouseup')")
        events=await page.evaluate('JSON.parse(document.documentElement.dataset.events)')
        assert events[-1]['type']=='mouseup' and events[-1]['buttons']==0
        report['cancel_releases_button']=True
        assert ctx.mouse(page).position == mouse.position
        other=await browser.new_context(name='other')
        with pytest.raises(ValueError, match='belong'): other.mouse(page)
        await other.close()
        page2=await ctx.new_page();await page2.set_content(HTML)
        mouse2=ctx.mouse(page2)
        try:await mouse2.move(200,200)
        except RuntimeError:report['new_page_position_isolated']=True
        else:raise AssertionError('new page inherited position')
        return report


def sync_check():
    with SyncBrowser(executable_path=BROWSER,headless=False,context_gpu=False) as browser:
        ctx=browser.new_context(name='mouse-model-sync-qa')
        page=ctx.new_page();page.set_viewport_size({'width':1100,'height':750});page.set_content(HTML)
        mouse=ctx.mouse(page)
        assert isinstance(mouse, SyncMouse)
        mouse.synchronize(50,80);page.evaluate("document.documentElement.dataset.events='[]'")
        result=mouse.click(700,400,duration_s=.5,seed=21)
        assert page.evaluate('Number(document.documentElement.dataset.clicks)')==1
        report=check(page.evaluate('JSON.parse(document.documentElement.dataset.events)'))
        report.update(actual_elapsed_s=result.elapsed_s,skipped_schedule_points=result.skipped_points,source=result.plan.source)
        assert ctx.mouse(page).position == mouse.position
        page.close()
        with pytest.raises(ValueError, match='closed'): ctx.mouse(page)
        return report


def test_async_mouse_browser():
    assert asyncio.run(async_check())['button_after_endpoint']


def test_sync_mouse_browser():
    assert sync_check()['button_after_endpoint']
