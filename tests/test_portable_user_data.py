import asyncio,os
import pytest,psutil
from ysbrowser_sdk import YSBrowser,ConfigurationError
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser
EXE=os.getenv('YSBROWSER_EXECUTABLE')
pytestmark=pytest.mark.skipif(not EXE,reason='Set YSBROWSER_EXECUTABLE')
@pytest.mark.parametrize('cls',[YSBrowser,SyncBrowser])
@pytest.mark.parametrize('invalid',['true',1,None])
def test_bool_validation(cls,invalid):
 with pytest.raises(ConfigurationError):cls(EXE,portable_user_data=invalid)

@pytest.mark.parametrize('enabled,legacy',[(False,False),(True,False),(True,True),(False,True)])
def test_async_actual_launch_and_context_isolation(enabled,legacy):
 async def run():
  async with YSBrowser(EXE,headless=True,portable_user_data=enabled,args=['--portable-user-data'] if legacy else []) as b:
   info=await b._cdp.send('SystemInfo.getProcessInfo');pid=next(int(x['id']) for x in info['processInfo'] if x['type']=='browser')
   assert psutil.Process(pid).cmdline().count('--portable-user-data')==int(enabled or legacy)
   assert b.diagnostics()['portable_user_data']==(enabled or legacy)
   a,c=await asyncio.gather(b.new_context(),b.new_context())
   await a.raw.add_cookies([{'url':'http://fixture.invalid','name':'session','value':'A'}])
   assert await c.raw.cookies()==[]
 asyncio.run(run())

def test_sync_actual_launch():
 with SyncBrowser(EXE,headless=True,portable_user_data=True) as b:
  info=b._cdp.send('SystemInfo.getProcessInfo');pid=next(int(x['id']) for x in info['processInfo'] if x['type']=='browser')
  assert psutil.Process(pid).cmdline().count('--portable-user-data')==1
  assert b.diagnostics()['portable_user_data'] is True

