import asyncio
import json
import os
from pathlib import Path

import pytest
from test_integration import servers
from ysbrowser_sdk import YSBrowser, ContextConfig, FingerprintProfile, SDKError
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser

pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]

STORE="""async () => {
  localStorage.setItem('login','local-token'); sessionStorage.setItem('transient','not-saved');
  const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('login-db',1);
    r.onupgradeneeded=()=>r.result.createObjectStore('tokens');r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error)});
  await new Promise((resolve,reject)=>{const t=db.transaction('tokens','readwrite');t.objectStore('tokens').put('idb-token','key');t.oncomplete=resolve;t.onerror=()=>reject(t.error)});
  db.close();
}"""
READ="""async () => {
  const db=await new Promise((resolve,reject)=>{const r=indexedDB.open('login-db',1);r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error)});
  const token=await new Promise((resolve,reject)=>{const r=db.transaction('tokens').objectStore('tokens').get('key');r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error)});
  db.close();return {token,local:localStorage.getItem('login'),session:sessionStorage.getItem('transient'),cpu:navigator.hardwareConcurrency};
}"""

def test_sync_configuration_storage_and_single_context_cleanup(servers,tmp_path):
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
        original=b.new_context(name='A',fingerprint=FingerprintProfile(fpseed='storage-private-seed',cpu_cores=4))
        other=b.new_context(name='B',fingerprint=FingerprintProfile(cpu_cores=8))
        assert b.get_context('A') is original
        page=original.new_page();page.goto(servers[0]);page.evaluate(STORE)
        original.raw.add_cookies([{'name':'login','value':'cookie-token','url':servers[0]}])
        config_path=tmp_path/'config.json';storage_path=tmp_path/'state.json'
        original.export_config(config_path)
        original.save_storage_state(storage_path)
        assert json.loads(storage_path.read_text())['origins'][0].get('indexedDB')
        with pytest.raises(SDKError) as e:original.restore_storage_state(storage_path)
        assert e.value.code=='STORAGE_RESTORE_REQUIRES_EMPTY_CONTEXT'
        b.close_context('A');assert b.get_context('B') is other and len(b.contexts)==1
        restored=b.new_context(name='A',config=ContextConfig.load(config_path),storage_state=storage_path)
        page=restored.new_page();page.goto(servers[0])
        assert page.evaluate(READ)=={'token':'idb-token','local':'local-token','session':None,'cpu':4}
        assert any(c['name']=='login' and c['value']=='cookie-token' for c in restored.raw.cookies())
        assert not other.raw.cookies()
        assert restored.check_proxy(servers[0]+'/ip').ok
        diagnostics=restored.diagnostics()
        assert diagnostics['fingerprint']['locked']
        text=json.dumps(diagnostics)
        for secret in ['storage-private-seed','cookie-token','local-token','idb-token']:assert secret not in text
        restored.raw.close();assert len(b.contexts)==1
        before=len(b.raw.contexts)
        with pytest.raises(SDKError) as e:b.new_context(storage_state=tmp_path/'missing-state.json')
        assert e.value.code=='STORAGE_RESTORE_FAILED' and len(b.raw.contexts)==before

def test_async_configuration_storage_and_diagnostics(servers,tmp_path):
    async def run():
        async with YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
            events=[];b.on_disconnected(events.append)
            c=await b.new_context(fingerprint=FingerprintProfile(cpu_cores=4))
            page=await c.new_page();await page.goto(servers[0]);await page.evaluate(STORE)
            state=await c.save_storage_state();config=ContextConfig.from_dict(await c.export_config())
            await c.close()
            restored=await b.new_context(config=config,storage_state=state)
            page=await restored.new_page();await page.goto(servers[0]);assert (await page.evaluate(READ))['token']=='idb-token'
            # Native failures should be present, with signed query/path omitted.
            try:await page.goto('http://127.0.0.1:1/private-path?signature=private-query',timeout=2000)
            except Exception:pass
            diagnostics=await restored.diagnostics()
            assert diagnostics['recent_network_errors']
            text=json.dumps(diagnostics);assert 'private-query' not in text and 'private-path' not in text
        assert events and events[-1]['unexpected'] is False
    asyncio.run(run())

def test_unexpected_disconnect_notification_and_clear_error(servers):
    async def run():
        import psutil
        async with YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
            events=[];b.on_disconnected(events.append)
            c=await b.new_context();await c.new_page()
            info=await b._cdp.send('SystemInfo.getProcessInfo')
            pid=next(int(p['id']) for p in info['processInfo'] if p['type']=='browser')
            # Terminate only this test's owned browser, never unrelated sessions.
            psutil.Process(pid).terminate()
            for _ in range(250):
                if events:break
                await asyncio.sleep(.02)
            assert events and events[-1]['unexpected'] is True
            with pytest.raises(SDKError) as exc:await c.new_page()
            assert exc.value.code=='BROWSER_DISCONNECTED'
            assert not (await c.diagnostics())['browser_connected']
    asyncio.run(run())
