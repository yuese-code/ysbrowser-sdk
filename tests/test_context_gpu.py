import asyncio
import json
import os
from pathlib import Path

import pytest

from test_integration import servers
from ysbrowser_sdk import FingerprintProfile, YSBrowser
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser

pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]
PROBE=Path(__file__).with_name('gpu_probe.js').read_text()


def assert_gpu(row, architecture, attributes):
    assert row['info']['vendor']=='nvidia'
    assert row['info']['architecture']==architecture
    assert row['maxVertexAttributes']==attributes
    assert row['deviceVertexAttributes']==attributes
    assert row['overLimitRejected']
    assert row['info']['fallback'] is False
    assert row['execution'] and all(n>0 for n in row['execution'])
    if 'subgroups' in row['features']:
        assert all(row['info']['min']<=n<=row['info']['max'] for n in row['execution'])
    else:
        assert row['execution']==[42]
    # Core-defaulting adapters automatically enable this structural feature;
    # it is not an extra, unrequested optional device capability.
    assert 'core-features-and-limits' in row['features']
    assert set(row['deviceFeatures'])==({'shader-f16','subgroups'} & set(row['features'])) | {'core-features-and-limits'}


def save(label, data):
    if os.getenv('YSBROWSER_TEST_REPORT_DIR'):
        target=Path(os.environ['YSBROWSER_TEST_REPORT_DIR']);target.mkdir(parents=True,exist_ok=True)
        (target/(label+'.json')).write_text(json.dumps(data,indent=2),encoding='utf-8')


def test_async_gpu_profiles_remain_isolated_across_pages_workers_and_reloads(servers):
    async def run():
        async with YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True) as browser:
            a,b=await asyncio.gather(
                browser.new_context(fingerprint=FingerprintProfile(fpseed='gpu-a',server_gpu_profile='rtx3060')),
                browser.new_context(fingerprint=FingerprintProfile(fpseed='gpu-b',server_gpu_profile='rtx4070super')))
            assert (await a.fingerprint_status())['profile']['serverGpuProfile']=='rtx3060'
            assert (await b.fingerprint_status())['profile']['serverGpuProfile']=='rtx4070super'
            pa,pb=await asyncio.gather(a.new_page(),b.new_page())
            await asyncio.gather(pa.goto(servers[0]),pb.goto(servers[0]))
            ra,rb=await asyncio.gather(pa.evaluate(PROBE),pb.evaluate(PROBE))
            assert_gpu(ra,'ampere',30);assert_gpu(rb,'lovelace',16)
            assert 'RTX 3060' in ra['renderer'] and 'RTX 4070 SUPER' in rb['renderer']
            await pb.reload()
            again=await pa.evaluate(PROBE)
            assert_gpu(again,'ampere',30)
            frame=pa.frame_locator('#child')
            assert await frame.locator('body').count()==1
            frame_object=pa.frames[1]
            child=await frame_object.evaluate(PROBE)
            assert_gpu(child,'ampere',30)
            cross_url=servers[0].replace('127.0.0.1','localhost')+'/frame'
            async with pa.expect_event('framenavigated',predicate=lambda f:f.url==cross_url):
                await pa.locator('#child').evaluate('(frame,url)=>{frame.allow="webgpu";frame.src=url}',cross_url)
            cross_frame=next(f for f in pa.frames if f.url==cross_url)
            cross=await cross_frame.evaluate(PROBE)
            assert_gpu(cross,'ampere',30)
            worker_code='('+PROBE+')().then(r=>postMessage({result:r})).catch(e=>postMessage({error:String(e)}));'
            worker=await pa.evaluate('''code => new Promise((resolve,reject)=>{
              const url=URL.createObjectURL(new Blob([code],{type:'text/javascript'}));const w=new Worker(url);
              const t=setTimeout(()=>{w.terminate();URL.revokeObjectURL(url);reject(new Error('worker timeout'))},20000);
              w.onmessage=e=>{clearTimeout(t);w.terminate();URL.revokeObjectURL(url);resolve(e.data)};
              w.onerror=e=>{clearTimeout(t);w.terminate();URL.revokeObjectURL(url);reject(new Error(e.message))};
            })''',worker_code)
            assert 'error' not in worker
            assert_gpu(worker['result'],'ampere',30)
            intel=await browser.new_context(fingerprint=FingerprintProfile(server_gpu_profile='uhdgraphics630'))
            pi=await intel.new_page();await pi.goto(servers[0]);ri=await pi.evaluate(PROBE)
            assert ri['info']['vendor']=='intel'
            assert 'subgroups' not in ri['features']
            assert ri['overLimitRejected']
            assert_gpu(await pb.evaluate(PROBE),'lovelace',16)
            processes=await browser._cdp.send('SystemInfo.getProcessInfo')
            save('async-gpu',{'a':ra,'b':rb,'iframe':child,'cross_origin_iframe':cross,'worker':worker['result'],'intel':ri,
                              'processes':processes,'diagnostics':browser.diagnostics()})
    asyncio.run(run())


def test_sync_api_uses_native_pages_and_isolated_gpu_profiles(servers):
    from patchright.sync_api import Page
    from ysbrowser_sdk import FingerprintLockedError, Direct, ProxyConfig, ProxyCheck, ProxyCheckError
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True) as browser:
        a=browser.new_context(fingerprint=FingerprintProfile(fpseed='sync-a',server_gpu_profile='rtx3060',cpu_cores=4))
        b=browser.new_context(fingerprint=FingerprintProfile(fpseed='sync-b',server_gpu_profile='rtx4070super',cpu_cores=8))
        pa=a.new_page();pb=b.new_page()
        assert isinstance(pa,Page)
        pa.goto(servers[0]);pb.goto(servers[0])
        ra=pa.evaluate(PROBE);rb=pb.evaluate(PROBE)
        assert_gpu(ra,'ampere',30);assert_gpu(rb,'lovelace',16)
        assert pa.evaluate('navigator.hardwareConcurrency')==4
        assert pb.evaluate('navigator.hardwareConcurrency')==8
        for selector in ['#open-host #open-button','#closed-host #closed-button','#nested-host #nested-button']:
            pa.locator(selector).click()
        pa.frame_locator('#child').get_by_role('button',name='Closed button',exact=True).click()
        with pytest.raises(FingerprintLockedError):
            a.set_fingerprint(FingerprintProfile(server_gpu_profile='rtx4090'))
        good=ProxyConfig(servers[1],username='fixture-user',password='fixture-password',bypass_list='<-loopback>')
        status=a.set_proxy(good,check=ProxyCheck(servers[0]+'/ip',expected_exit_ip='203.0.113.77'))
        assert status.check_state=='success'
        with pytest.raises(ProxyCheckError):
            a.set_proxy(Direct(),check=ProxyCheck(servers[0]+'/ip',expected_exit_ip='203.0.113.77'))
        assert a.proxy_status().check_state=='failed_rolled_back'
        pa.goto(servers[0]+'/ip');assert 'authenticated-proxy' in pa.locator('body').inner_text()
        pb.goto(servers[0]+'/ip');assert 'direct' in pb.locator('body').inner_text()
        before=len(browser.raw.contexts)
        with pytest.raises(ProxyCheckError):
            browser.new_context(check=ProxyCheck(servers[0]+'/ip',expected_exit_ip='203.0.113.77'))
        assert len(browser.raw.contexts)==before
        save('sync-gpu',{'a':ra,'b':rb,'diagnostics':browser.diagnostics()})


def test_startup_default_override_and_disabled_context_mode(servers):
    from ysbrowser_sdk import ConfigurationError, SDKError
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,server_gpu_profile='rtx4070super') as browser:
        inherited=browser.new_context()
        override=browser.new_context(fingerprint=FingerprintProfile(server_gpu_profile='rtx3060'))
        p=inherited.new_page();p.goto(servers[0]);assert_gpu(p.evaluate(PROBE),'lovelace',16)
        p=override.new_page();p.goto(servers[0]);assert_gpu(p.evaluate(PROBE),'ampere',30)
        before=len(browser.raw.contexts)
        with pytest.raises(SDKError):
            browser.new_context(fingerprint=FingerprintProfile(server_gpu_profile='this-is-unknown'))
        assert len(browser.raw.contexts)==before
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as browser:
        with pytest.raises(ConfigurationError):
            browser.new_context(fingerprint=FingerprintProfile(server_gpu_profile='rtx3060'))
        assert not browser.contexts
