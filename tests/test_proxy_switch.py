"""Native proxy barriers tested with two owned authenticated proxy endpoints."""
import asyncio
import base64
import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from ysbrowser_sdk import YSBrowser, ProxyConfig, ProxyCheck, SDKError, ProxyCheckError
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser

pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.getenv('YSBROWSER_EXECUTABLE'), reason='Set YSBROWSER_EXECUTABLE')]


@pytest.fixture
def switch_routes():
    entered, release, seen = {}, {}, []
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args): pass
        def do_CONNECT(self):
            auth = 'Basic ' + base64.b64encode(b'user:secret').decode()
            if self.headers.get('Proxy-Authorization') != auth:
                self.send_response(407)
                self.send_header('Proxy-Authenticate', 'Basic realm="switch"')
                self.send_header('Content-Length', '0'); self.end_headers(); return
            if self.path != '127.0.0.1:19404':
                self.send_error(403); return
            # Chromium sends ws:// through an authenticated CONNECT tunnel.
            # This owned fixture also serves the origin inside that tunnel.
            self.send_response(200); self.end_headers(); self.wfile.flush()
            self.tunneled = True
            self.handle_one_request()
            self.close_connection = True
        def do_POST(self): self.do_GET()
        def do_GET(self):
            auth = 'Basic ' + base64.b64encode(b'user:secret').decode()
            if not getattr(self, 'tunneled', False) and self.headers.get('Proxy-Authorization') != auth:
                self.send_response(407)
                self.send_header('Proxy-Authenticate', 'Basic realm="switch"')
                self.send_header('Content-Length', '0'); self.end_headers(); return
            url = urlsplit(self.path); q = parse_qs(url.query)
            tag = q.get('tag', [''])[0]
            seen.append((self.server.label, url.path, tag, self.command))
            if self.headers.get('Content-Length'):
                self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Upgrade', '').lower() == 'websocket':
                key = self.headers['Sec-WebSocket-Key']
                accept = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
                self.send_response(101); self.send_header('Upgrade','websocket')
                self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept)
                self.end_headers(); self.wfile.flush()
                entered.setdefault(tag,threading.Event()).set()
                self.connection.settimeout(15)
                try:
                    while self.rfile.read(1): pass
                except OSError: pass
                self.close_connection = True; return
            body = json.dumps({'ip':self.server.exit_ip,'via':self.server.label}).encode()
            content = 'application/json'
            if url.path == '/page':
                body = b'<html><title>Proxy barrier fixture</title></html>'; content='text/html'
            if url.path == '/worker.js':
                body = b'onmessage=async e=>{try{postMessage(await (await fetch(e.data)).json())}catch(e){postMessage({error:String(e)})}}';content='application/javascript'
            if url.path == '/sw.js':
                body = b'self.addEventListener("install",e=>self.skipWaiting());self.addEventListener("activate",e=>e.waitUntil(clients.claim()));self.addEventListener("message",e=>e.waitUntil(fetch(e.data.url).then(r=>r.json()).then(r=>e.ports[0].postMessage(r))));';content='application/javascript'
            if url.path == '/redirect':
                self.send_response(302); self.send_header('Location','/slow?tag='+tag)
                self.send_header('Content-Length','0'); self.end_headers(); return
            if url.path == '/slow':
                entered.setdefault(tag,threading.Event()).set()
                release.setdefault(tag,threading.Event()).wait(15)
            self.send_response(200); self.send_header('Content-Type',content)
            self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            try: self.wfile.write(body); self.wfile.flush()
            except OSError: pass
    servers=[]
    for label, ip in [('A','203.0.113.10'),('B','203.0.113.20')]:
        srv=ThreadingHTTPServer(('127.0.0.1',0),Handler);srv.daemon_threads=True
        srv.label=label;srv.exit_ip=ip;servers.append(srv)
        threading.Thread(target=srv.serve_forever,daemon=True).start()
    proxies=[ProxyConfig(f'http://127.0.0.1:{s.server_port}',username='user',password='secret',bypass_list='<-loopback>') for s in servers]
    # The proxy responds to this loopback origin; no real service is required.
    yield 'http://127.0.0.1:19404',proxies,entered,release,seen
    for event in release.values(): event.set()
    for s in servers:s.shutdown();s.server_close()


def browser():
    return YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False,args=['--disable-optional-font-install'])


async def wait_entered(entered, tag):
    for _ in range(400):
        if tag in entered and entered[tag].is_set():return
        await asyncio.sleep(.01)
    raise AssertionError('Request did not arrive: '+tag)


async def wait_gate(c):
    for _ in range(400):
        if (await c.proxy_status()).switch_in_progress:return
        await asyncio.sleep(.01)
    raise AssertionError('Native switch did not start')


async def start_fetch(page, name, url, method='GET'):
    await page.evaluate('''({name,url,method})=>{window[name]=fetch(url,{method}).then(r=>r.json()).catch(e=>({error:String(e)}));return true}''',dict(name=name,url=url,method=method))


def test_drain_preserves_old_requests_queues_new_and_isolates_other_context(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            assert owner.capabilities.supports('proxySwitchBarrier')
            c=await owner.new_context(proxy=a);other=await owner.new_context(proxy=a)
            p=await c.new_page();await p.goto(origin+'/page')
            await start_fetch(p,'old','/redirect?tag=old');await wait_entered(entered,'old')
            task=asyncio.create_task(c.set_proxy(b,check=ProxyCheck(origin+'/ip')))
            await wait_gate(c)
            await start_fetch(p,'next','/ip?tag=queued')
            await asyncio.sleep(.15)
            assert not any(x[2]=='queued' for x in seen)
            assert (await other.check_proxy(origin+'/ip')).exit_ip=='203.0.113.10'
            release['old'].set();status=await task
            assert status.check_state=='success' and not status.switch_in_progress
            assert (await p.evaluate('window.old'))['via']=='A'
            assert (await p.evaluate('window.next'))['via']=='B'
            assert not (await c.proxy_status()).switch_in_progress
    asyncio.run(run())


def test_drain_timeout_keeps_proxy_and_resumes_queued_requests(switch_routes):
    async def run():
        origin,(a,b),entered,release,_=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            before=(await c.proxy_status()).generation
            await start_fetch(p,'old','/slow?tag=timeout');await wait_entered(entered,'timeout')
            task=asyncio.create_task(c.set_proxy(b,mode='drain',drain_timeout_ms=300))
            await wait_gate(c);await start_fetch(p,'next','/ip?tag=queued')
            with pytest.raises(SDKError) as exc:await task
            assert exc.value.code=='PROXY_DRAIN_TIMEOUT'
            assert (await c.proxy_status()).generation==before
            assert (await p.evaluate('window.next'))['via']=='A'
            release['timeout'].set();assert (await p.evaluate('window.old'))['via']=='A'
            assert (await c.export_config())['proxy']['server']==a.server
    asyncio.run(run())


def test_immediate_aborts_post_without_replay_and_waits_for_validation(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            await start_fetch(p,'old','/slow?tag=post','POST');await wait_entered(entered,'post')
            task=asyncio.create_task(c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/slow?tag=probe')))
            await wait_entered(entered,'probe')
            assert 'error' in await p.evaluate('window.old')
            await start_fetch(p,'next','/ip?tag=queued');await asyncio.sleep(.15)
            assert not any(x[2]=='queued' for x in seen)
            release['probe'].set();await task
            assert (await p.evaluate('window.next'))['via']=='B'
            assert sum(x[2]=='post' for x in seen)==1
            release['post'].set()
    asyncio.run(run())


def test_failed_probe_rolls_back_before_releasing_queue(switch_routes):
    async def run():
        origin,(a,b),entered,release,_=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            task=asyncio.create_task(c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/slow?tag=probe',expected_exit_ip='192.0.2.90')))
            await wait_entered(entered,'probe');await start_fetch(p,'next','/ip')
            release['probe'].set()
            with pytest.raises(ProxyCheckError):await task
            assert (await c.proxy_status()).last_rollback
            assert not (await c.proxy_status()).switch_in_progress
            assert (await p.evaluate('window.next'))['via']=='A'
    asyncio.run(run())


def test_other_cdp_client_cannot_mutate_or_probe_during_switch(switch_routes):
    async def run():
        origin,(a,b),entered,release,_=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            await start_fetch(p,'old','/slow?tag=hold');await wait_entered(entered,'hold')
            task=asyncio.create_task(c.set_proxy(b,mode='drain'))
            await wait_gate(c);cdp=await owner.raw.new_browser_cdp_session()
            for method,params in [('Browser.setProxy',{'proxyServer':'direct://'}),('Browser.checkProxy',{'checkUrl':origin+'/ip'})]:
                with pytest.raises(Exception,match='PROXY_SWITCH_IN_PROGRESS'):
                    await cdp.send(method,{'browserContextId':c.context_id,**params})
            with pytest.raises(Exception,match='PROXY_SWITCH_IN_PROGRESS'):
                await cdp.send('Browser.setProxy',{'proxyServer':'direct://'})
            release['hold'].set();await task;await cdp.detach()
    asyncio.run(run())


def test_worker_and_service_worker_requests_wait_for_new_proxy(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            # Patchright evaluates in an isolated world; ServiceWorkerContainer.ready
            # is main-world-only. Wait on the actual registration's activation instead.
            await p.evaluate('''async()=>{
              window.worker=new Worker('/worker.js');
              window.swRegistration=await navigator.serviceWorker.register('/sw.js');
              const sw=swRegistration.installing||swRegistration.waiting||swRegistration.active;
              if(sw.state!=='activated')await new Promise((resolve,reject)=>{
                const timeout=setTimeout(()=>reject(new Error('Service Worker activation timeout')),5000);
                sw.addEventListener('statechange',()=>{
                  if(sw.state==='activated'){clearTimeout(timeout);resolve()}
                  else if(sw.state==='redundant'){clearTimeout(timeout);reject(new Error('Service Worker became redundant'))}
                });
              });
            }''')
            assert (await p.evaluate('''()=>new Promise(r=>{worker.onmessage=e=>r(e.data);worker.postMessage('/ip?tag=worker-ready')})'''))['via']=='A'
            task=asyncio.create_task(c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/slow?tag=probe')))
            await wait_entered(entered,'probe')
            await p.evaluate('''()=>{window.w=new Promise(r=>{worker.onmessage=e=>r(e.data);worker.postMessage('/ip?tag=worker')});window.sw=new Promise(r=>{let ch=new MessageChannel();ch.port1.onmessage=e=>r(e.data);swRegistration.active.postMessage({url:'/ip?tag=sw'},[ch.port2])});return true}''')
            await asyncio.sleep(.15);assert not any(x[2] in ('worker','sw') for x in seen)
            release['probe'].set();await task
            assert (await p.evaluate('window.w'))['via']=='B'
            assert (await p.evaluate('window.sw'))['via']=='B'
    asyncio.run(run())


def test_websocket_drain_times_out_and_immediate_closes_old_socket(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            await p.evaluate('''url=>new Promise((r,j)=>{window.ws=new WebSocket(url);ws.onopen=r;ws.onerror=j})''',origin.replace('http:','ws:')+'/socket?tag=ws')
            with pytest.raises(SDKError) as exc:await c.set_proxy(b,mode='drain',drain_timeout_ms=150)
            assert exc.value.code=='PROXY_DRAIN_TIMEOUT'
            assert await p.evaluate('ws.readyState')==1
            task=asyncio.create_task(c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/slow?tag=probe')))
            await wait_entered(entered,'probe')
            await p.evaluate('''url=>{window.ws2done=new Promise((r,j)=>{window.ws2=new WebSocket(url);ws2.onopen=()=>r(true);ws2.onerror=j});return true}''',origin.replace('http:','ws:')+'/socket?tag=queuedws')
            await asyncio.sleep(.15);assert not any(x[2]=='queuedws' for x in seen)
            assert await p.evaluate('ws.readyState')==3
            release['probe'].set();await task;assert await p.evaluate('window.ws2done')
            assert any(x[0]=='B' and x[2]=='queuedws' for x in seen)
    asyncio.run(run())


def test_detach_and_context_close_do_not_leave_gate_stuck(switch_routes):
    async def run():
        origin,(a,b),entered,release,_=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            await start_fetch(p,'old','/slow?tag=detach');await wait_entered(entered,'detach')
            cdp=await owner.raw.new_browser_cdp_session()
            task=asyncio.create_task(cdp.send('Browser.setProxy',{'browserContextId':c.context_id,**b.to_cdp(),'switchMode':'drain'}))
            await wait_gate(c);await cdp.detach()
            with pytest.raises(Exception):await task
            for _ in range(100):
                if not (await c.proxy_status()).switch_in_progress:break
                await asyncio.sleep(.02)
            assert not (await c.proxy_status()).switch_in_progress
            assert (await c.check_proxy(origin+'/ip')).exit_ip=='203.0.113.10'
            release['detach'].set()
            await start_fetch(p,'old2','/slow?tag=close');await wait_entered(entered,'close')
            task=asyncio.create_task(c.set_proxy(b,mode='drain',drain_timeout_ms=60000))
            await wait_gate(c);await asyncio.wait_for(c.close(),5)
            with pytest.raises(SDKError):await asyncio.wait_for(task,5)
            release['close'].set()
    asyncio.run(run())


def test_sync_switch_and_validation(switch_routes):
    origin,(a,b),entered,release,_=switch_routes
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False,args=['--disable-optional-font-install']) as owner:
        c=owner.new_context(proxy=a);p=c.new_page();p.goto(origin+'/page')
        p.evaluate("window.old=fetch('/slow?tag=sync-drain').then(r=>r.json()).catch(e=>({error:String(e)}));true")
        for _ in range(200):
            if 'sync-drain' in entered and entered['sync-drain'].is_set():break
            p.wait_for_timeout(10)
        assert entered['sync-drain'].is_set()
        with pytest.raises(SDKError) as error:c.set_proxy(b,mode='drain',drain_timeout_ms=150)
        assert error.value.code=='PROXY_DRAIN_TIMEOUT'
        release['sync-drain'].set();assert p.evaluate('window.old')['via']=='A'
        for mode,proxy,ip in [('drain',b,'203.0.113.20'),('immediate',a,'203.0.113.10')]:
            result=c.set_proxy(proxy,mode=mode,check=ProxyCheck(origin+'/ip',expected_exit_ip=ip))
            assert not result.switch_in_progress and result.check_state=='success'
        before=c.proxy_status().generation
        for opts in [dict(mode='bad'),dict(mode='drain',drain_timeout_ms=0),dict(mode='immediate',drain_timeout_ms=20),dict(mode=None),dict(mode='drain',drain_timeout_ms=True)]:
            with pytest.raises(SDKError) as exc:c.set_proxy(b,**opts)
            assert exc.value.code=='INVALID_CONFIG'
        assert c.proxy_status().generation==before
        p.evaluate("window.old=fetch('/slow?tag=sync-cancel').then(r=>r.json()).catch(e=>({error:String(e)}));true")
        for _ in range(200):
            if 'sync-cancel' in entered and entered['sync-cancel'].is_set():break
            p.wait_for_timeout(10)
        assert entered['sync-cancel'].is_set()
        c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/ip'))
        assert 'error' in p.evaluate('window.old')
        release['sync-cancel'].set()


def test_cancelled_queued_fetch_is_not_sent_after_release(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            task=asyncio.create_task(c.set_proxy(b,mode='immediate',check=ProxyCheck(origin+'/slow?tag=probe')))
            await wait_entered(entered,'probe')
            await p.evaluate('''()=>{window.ac=new AbortController();window.cancelled=fetch('/ip?tag=cancelled',{signal:ac.signal}).catch(e=>String(e));return true}''')
            await asyncio.sleep(.1);await p.evaluate('ac.abort()')
            assert 'AbortError' in await p.evaluate('window.cancelled')
            release['probe'].set();await task
            assert not any(x[2]=='cancelled' for x in seen)
            assert (await c.check_proxy(origin+'/ip')).exit_ip=='203.0.113.20'
    asyncio.run(run())


def test_detach_during_probe_aborts_queue_and_records_unknown_validation(switch_routes):
    async def run():
        origin,(a,b),entered,release,seen=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            cdp=await owner.raw.new_browser_cdp_session()
            task=asyncio.create_task(cdp.send('Browser.setProxy',{'browserContextId':c.context_id,**b.to_cdp(),'switchMode':'immediate','checkUrl':origin+'/slow?tag=detach-probe'}))
            await wait_entered(entered,'detach-probe');await start_fetch(p,'queued','/ip?tag=cancel-on-detach')
            await asyncio.sleep(.1);await cdp.detach()
            with pytest.raises(Exception):await task
            for _ in range(100):
                status=await c.proxy_status()
                if not status.switch_in_progress:break
                await asyncio.sleep(.02)
            assert not status.switch_in_progress and status.check_state=='failed_no_rollback'
            assert 'error' in await p.evaluate('window.queued')
            assert not any(x[2]=='cancel-on-detach' for x in seen)
            release['detach-probe'].set()
            assert (await c.check_proxy(origin+'/ip')).exit_ip=='203.0.113.20'
    asyncio.run(run())


def test_invalid_cdp_options_do_not_cancel_business_request(switch_routes):
    async def run():
        origin,(a,b),entered,release,_=switch_routes
        async with browser() as owner:
            c=await owner.new_context(proxy=a);p=await c.new_page();await p.goto(origin+'/page')
            await start_fetch(p,'old','/slow?tag=invalid');await wait_entered(entered,'invalid')
            before=(await c.proxy_status()).generation
            with pytest.raises(Exception,match='Invalid guarded proxy switch parameters'):
                await owner._cdp.send('Browser.setProxy',{'browserContextId':c.context_id,**b.to_cdp(),'switchMode':'immediate','drainTimeoutMs':0})
            assert (await c.proxy_status()).generation==before
            release['invalid'].set();assert (await p.evaluate('window.old'))['via']=='A'
    asyncio.run(run())
