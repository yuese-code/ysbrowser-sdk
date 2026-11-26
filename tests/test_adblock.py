from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import pytest
from ysbrowser_sdk.adblock import AdblockConfig, prepare_adblock, filter_catalog
from ysbrowser_sdk.configuration import ContextConfig
from ysbrowser_sdk.errors import ConfigurationError

URL = 'https://filters.example.test/list.txt'
BODY = b'[Adblock Plus 2.0]\n||ads.example^\n@@||ads.example/allow.js\n'

class Response:
    url = URL
    headers = {'ETag':'"version-1"'}
    def __init__(self, body=BODY): self.body=body
    def read(self, size): return self.body[:size]
    def __enter__(self): return self
    def __exit__(self,*_): pass

def config(tmp_path, **kwargs):
    kwargs.setdefault("mode", "standard")
    return AdblockConfig(lists=(), custom_urls=(URL,), cache_dir=str(tmp_path), **kwargs)

def test_three_modes_and_configuration_roundtrip():
    for mode in ('standard','aggressive','disabled'):
        source=ContextConfig(adblock=AdblockConfig(mode=mode))
        assert ContextConfig.from_dict(source.to_dict()) == source
    with pytest.raises(ConfigurationError): AdblockConfig(mode='foo')
    with pytest.raises(ConfigurationError): AdblockConfig(lists=('unknown',))

def test_disabled_does_not_download_or_create_cache(tmp_path):
    with patch('ysbrowser_sdk.adblock.urlopen', side_effect=AssertionError('unexpected network')):
        assert prepare_adblock(config(tmp_path/'missing', mode='disabled'))['lists']==[]
    assert not (tmp_path/'missing').exists()

def test_cache_reuse_and_integrity(tmp_path):
    with patch('ysbrowser_sdk.adblock.urlopen', return_value=Response()) as network:
        first=prepare_adblock(config(tmp_path))
        second=prepare_adblock(config(tmp_path))
        assert network.call_count==1
        assert first['snapshot']==second['snapshot']
        assert first['lists'][0]['text'].encode()==BODY
    digest=hashlib.sha256(BODY).hexdigest()
    (tmp_path/(digest+'.txt')).write_bytes(b'corrupted')
    with pytest.raises(ConfigurationError): prepare_adblock(config(tmp_path,offline=True))

def test_conditional_update_and_stale_fallback(tmp_path):
    with patch('ysbrowser_sdk.adblock.urlopen', return_value=Response()): prepare_adblock(config(tmp_path))
    def not_modified(request, **kwargs):
        assert request.get_header('If-none-match')=='"version-1"'
        raise HTTPError(URL,304,'Not Modified',{},None)
    with patch('ysbrowser_sdk.adblock.urlopen',side_effect=not_modified):
        assert not prepare_adblock(config(tmp_path,max_age_hours=0))['lists'][0]['stale']
    with patch('ysbrowser_sdk.adblock.urlopen',side_effect=URLError('offline')):
        assert prepare_adblock(config(tmp_path,max_age_hours=0))['lists'][0]['stale']
        with pytest.raises(ConfigurationError): prepare_adblock(config(tmp_path,max_age_hours=0,allow_stale=False))

def test_parallel_contexts_download_once(tmp_path):
    calls=[]
    def fetch(*a,**kw):
        calls.append(1); time.sleep(.1); return Response()
    with patch('ysbrowser_sdk.adblock.urlopen',side_effect=fetch), ThreadPoolExecutor(max_workers=6) as pool:
        snapshots=list(pool.map(lambda _:prepare_adblock(config(tmp_path)),range(6)))
    assert len(calls)==1
    assert len({s['snapshot'] for s in snapshots})==1
    snapshots[0]['lists'][0]['text']='mutated'
    assert snapshots[1]['lists'][0]['text']!='mutated'

@pytest.mark.parametrize('body',[b'',b'<html>Access denied</html>',b'{"error":"denied"}',b'\0binary',b'\xff'])
def test_error_documents_not_cached(tmp_path,body):
    with patch('ysbrowser_sdk.adblock.urlopen',return_value=Response(body)):
        with pytest.raises(ConfigurationError): prepare_adblock(config(tmp_path))
    assert not list(tmp_path.glob('*.txt'))

def test_catalog_has_unique_ids_and_no_rule_payloads():
    catalog=filter_catalog()
    assert len(catalog)==len({x['id'] for x in catalog})
    assert len(catalog)>30
    assert all('text' not in x and all(s.startswith('https://') for s in x['sources']) for x in catalog)

@pytest.mark.parametrize('url',['http://example.test/list','file:///etc/passwd','https://user:pass@example.test/rules'])
def test_invalid_subscription_urls_rejected(url):
    with pytest.raises(ConfigurationError): AdblockConfig(custom_urls=(url,))


def test_corrupt_cache_timestamp_cannot_bypass_refresh(tmp_path):
    import json
    with patch('ysbrowser_sdk.adblock.urlopen',return_value=Response()):prepare_adblock(config(tmp_path))
    file=tmp_path/(hashlib.sha256(URL.encode()).hexdigest()+'.json')
    metadata=json.loads(file.read_text());metadata['checked_at']='not-a-timestamp'
    file.write_text(json.dumps(metadata))
    with pytest.raises(ConfigurationError):prepare_adblock(config(tmp_path,offline=True))


def test_https_redirect_downgrade_rejected_before_request():
    from urllib.request import Request
    from ysbrowser_sdk.adblock import _HTTPSRedirects
    with pytest.raises(ValueError):
        _HTTPSRedirects().redirect_request(Request(URL),None,302,'Found',{},'http://other.test/list.txt')


def test_enabled_without_lists_is_not_a_silent_noop(tmp_path):
    with pytest.raises(ConfigurationError):prepare_adblock(AdblockConfig(mode='standard',lists=(),cache_dir=str(tmp_path)))
