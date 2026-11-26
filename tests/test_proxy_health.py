"""Owned HTTP fixtures: real browser network checks, races and connection preservation."""
import asyncio
import base64
import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

import pytest
from ysbrowser_sdk import YSBrowser, ProxyConfig, ProxyCheck, ProxyCheckError, Direct, FingerprintProfile, SDKError

pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]

@pytest.fixture
def routes():
    entered={}; release={}; seen=[]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):pass
        def do_GET(self):
            path=urlsplit(self.path);query=parse_qs(path.query);tag=query.get('tag',['default'])[0]
            seen.append({'path':path.path,'cookie':self.headers.get('Cookie'),'auth':self.headers.get('Proxy-Authorization')})
            if self.server.auth and self.headers.get('Proxy-Authorization') != 'Basic '+base64.b64encode(b'user:secret').decode():
                self.send_response(407);self.send_header('Proxy-Authenticate','Basic realm="health"');self.send_header('Content-Length','0');self.end_headers();return
            body=json.dumps({'ip':self.server.exit_ip}).encode();status=200
            if path.path=='/invalid':body=b'{"data":{"ip":"203.0.113.10"}}'
            if path.path=='/empty':body=b'';status=204
            if path.path=='/error':status=503
            if path.path=='/large':body=b' '*70000
            if path.path=='/hold':
                entered.setdefault(tag,threading.Event()).set()
                release.setdefault(tag,threading.Event()).wait(12)
            if path.path=='/html':body=b'<html><title>owned fixture</title></html>'
            if path.path=='/stream':
                body=b'beforeafter'
                self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers()
                try:
                    self.wfile.write(b'before');self.wfile.flush()
                    entered.setdefault(tag,threading.Event()).set();release.setdefault(tag,threading.Event()).wait(12)
                    self.wfile.write(b'after');self.wfile.flush()
                except OSError:pass
                return
            self.send_response(status);self.send_header('Content-Type','application/json' if path.path!='/html' else 'text/html')
            self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)));self.end_headers()
            try:self.wfile.write(body)
            except OSError:pass
    servers=[]
    for auth,exit_ip in [(False,'127.0.0.1'),(True,'203.0.113.10')]:
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
        server.auth=auth;server.exit_ip=exit_ip;servers.append(server)
        threading.Thread(target=server.serve_forever,daemon=True).start()
    origin=f'http://127.0.0.1:{servers[0].server_port}'
    proxy=ProxyConfig(f'http://127.0.0.1:{servers[1].server_port}',username='user',password='secret',bypass_list='<-loopback>')
    yield origin,proxy,entered,release,seen
    for event in release.values():event.set()
    for server in servers:server.shutdown();server.server_close()

def browser():return YSBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False,args=['--disable-optional-font-install'])

async def entered_request(entered,tag):
    for _ in range(500):
        if tag in entered and entered[tag].is_set():return
        await asyncio.sleep(.02)
    raise AssertionError('Fixture request did not arrive')

def test_health_uses_context_auth_omits_cookies_and_preserves_history(routes):
    async def run():
        origin,proxy,_,_,seen=routes
        async with browser() as b:
            assert b.capabilities.supports('proxyCheck')
            assert 'rtx3060' in b.capabilities.gpu_profiles
            assert not b.capabilities.context_gpu_available
            c=await b.new_context(proxy=proxy,check=ProxyCheck(origin+'/ip'))
            before=await c.proxy_status()
            await c.raw.add_cookies([{'name':'private-cookie','value':'cookie-secret','url':origin}])
            for path,expected in [('/ip','success'),('/invalid','invalid_ip'),('/empty','invalid_ip'),('/error','http_error')]:
                r=await c.check_proxy(origin+path+'?signature=private-query')
                assert r.kind==expected,(path,r)
                assert not r.stale and r.generation==before.generation
                assert r.checked_at>0 and r.elapsed_ms>=0
                status=await c.proxy_status()
                assert status.check_state=='success' and status.generation==before.generation
                assert status.health==r and not status.health_check_in_progress
            assert all(not r['cookie'] for r in seen)
            assert any(r['auth'] for r in seen)
            mismatch=await c.check_proxy(origin+'/ip',expected_exit_ip='192.0.2.99')
            assert mismatch.kind=='exit_ip_mismatch'
            output=json.dumps(await c.diagnostics())
            assert 'private-query' not in output and 'cookie-secret' not in output and 'user:secret' not in output
            # Authentication/transport failure is a returned outcome, not a stale historical success.
            bad=await b.new_context(proxy=ProxyConfig(proxy.server,username='bad',password='bad',bypass_list='<-loopback>'))
            r=await bad.check_proxy(origin+'/ip',timeout_ms=1000)
            assert not r.ok and r.kind in ('proxy_auth_error','network_error','timeout')
    asyncio.run(run())

def test_check_does_not_interrupt_existing_fetch(routes):
    async def run():
        origin,_,entered,release,_=routes
        async with browser() as b:
            c=await b.new_context();page=await c.new_page();await page.goto(origin+'/html')
            await page.evaluate("window.download=fetch('/stream?tag=stream').then(r=>r.text()); true")
            await entered_request(entered,'stream')
            before=(await c.proxy_status()).generation
            assert (await c.check_proxy(origin+'/ip')).ok
            assert (await c.proxy_status()).generation==before
            release['stream'].set()
            assert await page.evaluate('window.download')=='beforeafter'
    asyncio.run(run())

def test_out_of_order_checks_and_proxy_switch_are_marked_stale(routes):
    async def run():
        origin,proxy,entered,release,_=routes
        async with browser() as b:
            c=await b.new_context(proxy=proxy)
            old=asyncio.create_task(c.check_proxy(origin+'/hold?tag=old'))
            await entered_request(entered,'old')
            assert (await c.proxy_status()).health_check_in_progress
            latest=await c.check_proxy(origin+'/ip');assert latest.ok
            release['old'].set();outdated=await old
            assert outdated.stale and not outdated.ok and outdated.kind=='superseded'
            assert (await c.proxy_status()).health==latest
            old=asyncio.create_task(c.check_proxy(origin+'/hold?tag=switch'))
            await entered_request(entered,'switch')
            before=(await c.proxy_status()).generation
            changed=await c.set_proxy(Direct(),mode="immediate")
            assert changed.generation!=before and changed.health is None
            release['switch'].set();outdated=await old
            assert not outdated.ok and outdated.generation == before
            if outdated.stale:
                assert outdated.kind == 'superseded'
            else:
                # Immediate mode can cancel the check before the new route commits.
                assert outdated.kind == 'network_error' and outdated.network_error == 'net::ERR_ABORTED'
            assert (await c.proxy_status()).health is None
            latest=await c.check_proxy(origin+'/ip');assert latest.exit_ip=='127.0.0.1'
            assert (await c.proxy_status()).health==latest
            before=latest.generation
            with pytest.raises(ProxyCheckError):
                await c.set_proxy(proxy,check=ProxyCheck(origin+'/ip',expected_exit_ip='192.0.2.99'))
            status=await c.proxy_status()
            assert status.last_rollback and status.generation!=before and status.health is None
            assert (await c.check_proxy(origin+'/ip')).exit_ip=='127.0.0.1'
            with pytest.raises(SDKError) as exc:await c.export_config()
            assert exc.value.code=='CONFIG_CHANGED_EXTERNALLY'
            await c.set_proxy(Direct())
            assert (await c.export_config())['proxy']['mode']=='direct'
    asyncio.run(run())

def test_timeout_limits_disposal_and_session_cancellation(routes):
    async def run():
        origin,_,entered,release,_=routes
        async with browser() as b:
            c=await b.new_context()
            result=await c.check_proxy(origin+'/hold?tag=timeout',timeout_ms=1000)
            assert result.kind=='timeout' and not result.ok
            release['timeout'].set()
            result=await c.check_proxy(origin+'/large')
            assert not result.ok and result.kind=='network_error'
            other=await b.raw.new_browser_cdp_session()
            task=asyncio.create_task(other.send('Browser.checkProxy',{'browserContextId':c.context_id,'checkUrl':origin+'/hold?tag=detach'}))
            await entered_request(entered,'detach');await other.detach()
            with pytest.raises(Exception):await task
            for _ in range(100):
                status=await c.proxy_status()
                if not status.health_check_in_progress:break
                await asyncio.sleep(.02)
            assert status.health.kind=='cancelled' and not status.health_check_in_progress
            release['detach'].set()
            task=asyncio.create_task(c.check_proxy(origin+'/hold?tag=dispose'))
            await entered_request(entered,'dispose');await c.close();release['dispose'].set()
            try:
                result=await task;assert not result.ok
            except SDKError:pass
            assert not b.contexts
    asyncio.run(run())

def test_browser_scope_and_other_context_generation_isolation(routes):
    async def run():
        origin,proxy,entered,release,_=routes
        async with browser() as b:
            a=await b.new_context(proxy=proxy);c=await b.new_context()
            before=(await c.proxy_status()).generation
            await a.set_proxy(Direct())
            assert (await c.proxy_status()).generation==before
            old=asyncio.create_task(c.check_proxy(origin+'/hold?tag=global'))
            await entered_request(entered,'global')
            await b._cdp.send('Browser.setProxy',{'proxyServer':'direct://'})
            release['global'].set();assert (await old).stale
            assert (await c.proxy_status()).generation!=before
            with pytest.raises(SDKError) as exc:await c.export_config()
            assert exc.value.code=='CONFIG_CHANGED_EXTERNALLY'
    asyncio.run(run())


def test_success_response_does_not_cache_a_later_external_proxy_revision(routes):
    async def run():
        origin,proxy,_,_,_=routes
        async with browser() as b:
            c=await b.new_context()
            original=c._send
            async def intervening_client(method,params=None):
                response=await original(method,params)
                if method=='Browser.setProxy':
                    await b._cdp.send('Browser.setProxy',{'browserContextId':c.context_id,**proxy.to_cdp()})
                return response
            c._send=intervening_client
            result=await c.set_proxy(Direct())
            assert result.generation!=(await c.proxy_status()).generation
            assert (await c.check_proxy(origin+'/ip')).exit_ip=='203.0.113.10'
            with pytest.raises(SDKError):await c.export_config()
    asyncio.run(run())
