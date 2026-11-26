import json
from unittest.mock import patch
from ysbrowser_sdk.adblock import AdblockConfig, prepare_adblock
from ysbrowser_sdk.cli import main
from ysbrowser_sdk.configuration import ContextConfig

def test_implicit_default_does_not_fetch_or_make_cache(tmp_path):
    cache=tmp_path/'not-created'
    with patch('ysbrowser_sdk.adblock.urlopen',side_effect=AssertionError('unexpected download')):
        value=prepare_adblock(AdblockConfig(cache_dir=str(cache)))
    assert value['mode']=='disabled' and value['lists']==[]
    assert not cache.exists()

def test_serialized_missing_mode_defaults_disabled():
    value=ContextConfig(adblock=AdblockConfig()).to_dict()
    value['adblock'].pop('mode')
    assert ContextConfig.from_dict(value).adblock.mode=='disabled'

def test_cli_default_is_disabled_without_download(tmp_path,capsys):
    output=tmp_path/'rules.json';cache=tmp_path/'cache'
    with patch('sys.argv',['ysbrowser-sdk','adblock-prepare','--output',str(output),'--cache-dir',str(cache)]), patch('ysbrowser_sdk.adblock.urlopen',side_effect=AssertionError('unexpected download')):
        main()
    assert json.loads(capsys.readouterr().out)['mode']=='disabled'
    assert json.loads(output.read_text())['lists']==[]
    assert not cache.exists()
