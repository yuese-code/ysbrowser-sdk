import os
import pytest
from ysbrowser_sdk.async_api import YSBrowser
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser
from ysbrowser_sdk.errors import ConfigurationError

@pytest.mark.parametrize('factory',[YSBrowser,SyncBrowser])
@pytest.mark.parametrize('port',[True,-1,65536,'9222',1.5])
def test_cdp_port_validation(factory,port,tmp_path):
    executable=tmp_path/'chrome.exe'
    executable.write_bytes(b'not-launched')
    with pytest.raises(ConfigurationError,match='cdp_port'): factory(executable,cdp_port=port)

@pytest.mark.integration
def test_visible_sync_endpoint_and_context_options():
    path=os.environ.get('YSBROWSER_EXECUTABLE')
    if not path: pytest.skip('Set YSBROWSER_EXECUTABLE')
    import urllib.request,json
    from ysbrowser_sdk.sync_api import ContextOptions
    with SyncBrowser(path,headless=False,cdp_port=0) as browser:
        assert browser.cdp_endpoint.startswith('http://127.0.0.1:')
        response=json.loads(urllib.request.urlopen(browser.cdp_endpoint+'/json/version',timeout=5).read())
        assert response['webSocketDebuggerUrl']
        context=browser.new_context(options=ContextOptions(extra_http_headers={'X-Test':'one'}))
        detached=context.options
        detached.extra_http_headers['X-Test']='changed'
        assert context.options.extra_http_headers['X-Test']=='one'
    with SyncBrowser(path,headless=False) as browser:
        assert browser.cdp_endpoint is None
