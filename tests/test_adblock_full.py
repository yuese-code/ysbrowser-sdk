import asyncio
from unittest.mock import patch,AsyncMock
from types import SimpleNamespace as NS
import pytest
from ysbrowser_sdk.adblock import AdblockConfig,prepare_adblock
from ysbrowser_sdk.errors import ConfigurationError,CompatibilityError
from ysbrowser_sdk.browser import YSContext

@pytest.mark.parametrize('scope,cosmetic,scriptlets', [('all',True,True),('all',False,True),('all',True,False),('network',True,True)])
def test_scope_independent_flags(scope,cosmetic,scriptlets):
 value=prepare_adblock(AdblockConfig(mode='disabled',rule_scope=scope,cosmetic=cosmetic,scriptlets=scriptlets))
 assert value['cosmetic']==(scope=='all' and cosmetic)
 assert value['scriptlets']==(scope=='all' and scriptlets)

@pytest.mark.parametrize('params',[{'rule_scope':'unknown'},{'cosmetic':1},{'scriptlets':'false'}])
def test_reject_bad_flags(params):
 with pytest.raises(ConfigurationError):AdblockConfig(**params)

def test_explicit_full_scope_does_not_silently_downgrade_old_browser():
 context=object.__new__(YSContext)
 context._owner=NS(capabilities=NS(supports=lambda feature:feature=='contextAdblockNetwork'))
 with patch('ysbrowser_sdk.browser.prepare_adblock_async',new_callable=AsyncMock) as prepare:
  with pytest.raises(CompatibilityError):asyncio.run(context.set_adblock(AdblockConfig(mode='standard')))
  prepare.assert_not_called()

@pytest.mark.parametrize('flags,expected',[
 (['--rule-scope','network'],(False,False)),
 (['--no-cosmetic'],(False,True)),
 (['--no-scriptlets'],(True,False)),
])
def test_cli_snapshot_preserves_scope_and_independent_flags(tmp_path,monkeypatch,capsys,flags,expected):
 import json
 from ysbrowser_sdk.cli import main
 output=tmp_path/'snapshot.json'
 monkeypatch.setattr('sys.argv',['ysbrowser-sdk','adblock-prepare','--mode','disabled','--output',str(output),*flags])
 main()
 data=json.loads(output.read_text(encoding='utf8'))
 assert (data['cosmetic'],data['scriptlets'])==expected
 assert not data['lists']
