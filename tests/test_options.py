import json
from pathlib import Path
import pytest

from ysbrowser_sdk import ContextConfig, ContextOptions, ConfigurationError


def test_options_roundtrip_redaction_and_required_runtime_values():
    options=ContextOptions(viewport={'width':1100,'height':750},base_url='https://example.test/',
        http_credentials={'username':'private-user','password':'private-pass'},
        extra_http_headers={'Authorization':'private-header'},record_har_path=Path('test.har'),
        default_timeout_ms=2000)
    config=ContextConfig(no_viewport=False,options=options)
    data=config.to_dict()
    assert data['schema_version']==4
    text=json.dumps(data)+repr(options)
    assert all(s not in text for s in ('private-user','private-pass','private-header'))
    with pytest.raises(ConfigurationError):ContextConfig.from_dict(data)
    restored=ContextConfig.from_dict(data,options=ContextOptions(
        http_credentials=options.http_credentials,extra_http_headers=options.extra_http_headers))
    assert restored.options.to_native()==options.to_native()
    assert restored.options.default_timeout_ms==2000
    assert ContextConfig.from_dict(config.to_dict(include_sensitive_options=True)).options.to_native()==options.to_native()
    assert ContextConfig.from_dict(ContextConfig().to_dict())==ContextConfig()
    assert 'default_timeout_ms' not in options.to_native()


@pytest.mark.parametrize('kwargs',[
    {'viewport':{'width':True,'height':100}}, {'viewport':{'width':0,'height':100}},
    {'ignore_https_errors':'yes'}, {'default_timeout_ms':float('inf')},
    {'device_scale_factor':0}, {'service_workers':'invalid'}, {'base_url':'file:///x'},
    {'extra_http_headers':{'User-Agent':'conflict'}}, {'extra_http_headers':{'X-Test':'bad\r\nvalue'}},
    {'http_credentials':{'username':'u'}}, {'record_video_size':{'width':100,'height':100}},
    {'record_har_mode':'minimal'}, {'client_certificates':[{'origin':'https://example.test'}]},
])
def test_invalid_options_fail_before_native_creation(kwargs):
    with pytest.raises(ConfigurationError):ContextOptions(**kwargs)


def test_option_mutation_and_dict_aliasing_are_checked():
    size={'width':100,'height':100}
    options=ContextOptions(viewport=size)
    native=options.to_native();native['viewport']['width']=200
    assert size['width']==100
    size['width']=-1
    with pytest.raises(ConfigurationError):options.to_native()


def test_generated_diagnostics_are_current():
    import runpy
    root=Path(__file__).parents[1]
    generate=runpy.run_path(str(root/'tools/generate_sync.py'))['generate_diagnostics']
    assert generate()==(root/'src/ysbrowser_sdk/sync_diagnostics.py').read_text(encoding='utf-8')
