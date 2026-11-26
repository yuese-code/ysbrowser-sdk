import asyncio
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import shutil
import ssl
import subprocess
from unittest.mock import patch
import zipfile

import pytest
from ysbrowser_sdk.async_api import YSBrowser as AsyncBrowser, ContextOptions, ContextConfig, SDKError
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser, ProxyConfig, ConfigurationError

pytestmark=[pytest.mark.integration,pytest.mark.skipif(not os.getenv('YSBROWSER_EXECUTABLE'),reason='Set YSBROWSER_EXECUTABLE')]


@pytest.fixture
def origin():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path.startswith('/auth') and self.headers.get('Authorization')!='Basic '+base64.b64encode(b'test-user:test-password').decode():
                self.send_response(401);self.send_header('WWW-Authenticate','Basic realm="local-test"');self.end_headers();return
            body=('<html><body>OK '+self.headers.get('X-SDK-Test','')+'</body></html>').encode()
            self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield f'http://127.0.0.1:{server.server_port}'
    finally:server.shutdown();server.server_close();thread.join()


def test_sync_options_auth_har_and_redacted_export(origin,tmp_path):
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
        options=ContextOptions(viewport={'width':900,'height':650},base_url=origin,
            http_credentials={'username':'test-user','password':'test-password'},
            extra_http_headers={'X-SDK-Test':'header-value'},record_har_path=tmp_path/'network.har',
            default_timeout_ms=1500,navigation_timeout_ms=5000,color_scheme='dark')
        c=b.new_context(options=options);page=c.new_page();response=page.goto('/auth')
        assert response.status==200 and 'header-value' in page.inner_text('body')
        assert page.viewport_size=={'width':900,'height':650}
        assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches")
        config=c.export_config();text=json.dumps(config)
        assert 'test-password' not in text and 'header-value' not in text
        assert ContextConfig.from_dict(config,options=ContextOptions(http_credentials=options.http_credentials,
            extra_http_headers=options.extra_http_headers)).options.to_native()==options.to_native()
        c.close()
    har=json.loads((tmp_path/'network.har').read_text(encoding='utf-8'))
    assert any(e['response']['status']==200 and '/auth' in e['request']['url'] for e in har['log']['entries'])


def test_sync_diagnostics_trace_messages_and_partial_failure(origin,tmp_path):
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
        c=b.new_context();page=c.new_page()
        c.start_diagnostics(include_messages=True,trace=True,max_events=5)
        page.goto(origin+'/page?private-query=hidden')
        page.evaluate("console.log('explicit-message');setTimeout(()=>{throw new Error('test-page-error')},0)",isolated_context=False)
        page.wait_for_timeout(200)
        public=json.dumps(c.diagnostics())
        assert 'explicit-message' not in public and 'private-query' not in public
        result=c.capture_diagnostics(tmp_path,page=page)
        kinds={e['kind'] for e in result['page_events']}
        assert {'console','page_error'}<=kinds
        assert any('explicit-message' in e.get('message','') for e in result['page_events'])
        directory=Path(result['directory'])
        assert (directory/'page-1.png').read_bytes().startswith(b'\x89PNG')
        assert result['trace']=='trace.zip'
        with zipfile.ZipFile(directory/'trace.zip') as archive:assert archive.namelist()
        page.close()
        partial=c.capture_diagnostics(tmp_path,page=page)
        assert partial['pages'][0]['screenshot_error']=='PageClosed'
        assert partial['directory']!=result['directory']
        c.stop_diagnostics()
        assert not c._diagnostic_sessions and not c._diagnostic_pages
        c.start_diagnostics(runtime_events=False)
        assert not c._diagnostic_sessions
        c.stop_diagnostics()


def test_async_cancel_creation_and_diagnostics(origin,tmp_path):
    async def run():
        async with AsyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
            native=b.raw;original=native.new_context;created=asyncio.Event();deliver=asyncio.Event()
            async def delayed(**kwargs):
                raw=await original(**kwargs);created.set();await deliver.wait();return raw
            with patch.object(native,'new_context',delayed):
                task=asyncio.create_task(b.new_context());await asyncio.wait_for(created.wait(),10)
                task.cancel();await asyncio.sleep(0);task.cancel();deliver.set()
                with pytest.raises(asyncio.CancelledError):await task
            assert len(native.contexts)==len(b.contexts)==0
            assert (await b._cdp.send('Target.getBrowserContexts'))['browserContextIds']==[]
            c=await b.new_context(options=ContextOptions(viewport={'width':800,'height':600},base_url=origin))
            await c.start_diagnostics(max_events=2)
            page=await c.new_page();await page.goto('/page')
            await page.evaluate("console.log('secret1');console.warn('secret2');console.error('secret3')",isolated_context=False)
            await page.wait_for_timeout(100)
            result=await c.capture_diagnostics(tmp_path,page=page,screenshot=False)
            assert len(result['page_events'])==2
            assert all('message' not in e for e in result['page_events'])
            assert result['trace'] is None
            with pytest.raises(SDKError):await c.start_diagnostics()
            await c.stop_diagnostics()
            other=await b.new_context();otherpage=await other.new_page()
            with pytest.raises(SDKError):await c.capture_diagnostics(tmp_path,page=otherpage)
    asyncio.run(run())


def test_video_option_creates_nonempty_file(tmp_path):
    with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
        c=b.new_context(options=ContextOptions(viewport={'width':640,'height':480},
            record_video_dir=tmp_path/'video',record_video_size={'width':320,'height':240}))
        page=c.new_page();page.set_content('<h1>Local recording test</h1>');page.wait_for_timeout(350)
        video=page.video;c.close()
        assert Path(video.path()).stat().st_size>0


def test_client_certificate_mtls_and_proxy_guard(tmp_path):
    openssl=shutil.which('openssl')
    if not openssl:pytest.skip('OpenSSL required to generate ephemeral test certificates')
    cert=tmp_path/'test-cert.pem';key=tmp_path/'test-key.pem'
    subprocess.run([openssl,'req','-x509','-newkey','rsa:2048','-nodes','-days','2',
        '-keyout',str(key),'-out',str(cert),'-subj','/CN=127.0.0.1',
        '-addext','subjectAltName=IP:127.0.0.1'],check=True,capture_output=True)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):self.send_response(200);self.end_headers();self.wfile.write(b'mtls-ok')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(cert,key)
    tls.verify_mode=ssl.CERT_REQUIRED;tls.load_verify_locations(cert)
    server.socket=tls.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    origin=f'https://127.0.0.1:{server.server_port}'
    options=ContextOptions(ignore_https_errors=True,client_certificates=[
        {'origin':origin,'certPath':cert,'keyPath':key}])
    try:
        with SyncBrowser(os.environ['YSBROWSER_EXECUTABLE'],headless=True,context_gpu=False) as b:
            proxy=ProxyConfig('http://127.0.0.1:1',bypass_list='<-loopback>')
            with pytest.raises(ConfigurationError):b.new_context(options=options,proxy=proxy)
            assert len(b.raw.contexts)==0
            c=b.new_context(options=options);page=c.new_page()
            assert page.goto(origin,timeout=5000).status==200
            assert page.inner_text('body')=='mtls-ok'
            with pytest.raises(ConfigurationError):c.set_proxy(proxy)
            config=c.export_config()
            assert config['options']['requires']==['client_certificates']
            assert str(key) not in json.dumps(config)
    finally:server.shutdown();server.server_close();thread.join()
