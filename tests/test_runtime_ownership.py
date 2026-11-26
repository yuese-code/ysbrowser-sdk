import asyncio
import unittest
from unittest.mock import patch

from ysbrowser_sdk._async_runtime import acquire, complete
from ysbrowser_sdk.async_api import YSBrowser
import ysbrowser_sdk.browser as module


class OwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_acquire_waits_and_cleans_once_despite_repeated_cancel(self):
        created=asyncio.Event();deliver=asyncio.Event();cleaning=asyncio.Event();finish=asyncio.Event();calls=[]
        resource=object()
        async def create():created.set();await deliver.wait();return resource
        async def cleanup(value):calls.append(value);cleaning.set();await finish.wait()
        task=asyncio.create_task(acquire(create(),cleanup))
        await created.wait();task.cancel();await asyncio.sleep(0)
        self.assertFalse(task.done())
        deliver.set();await cleaning.wait();task.cancel();await asyncio.sleep(0)
        self.assertFalse(task.done())
        finish.set()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(calls,[resource])

    async def test_cancelled_cleanup_finishes_before_propagating(self):
        started=asyncio.Event();finish=asyncio.Event();closed=[]
        async def cleanup():started.set();await finish.wait();closed.append(True)
        task=asyncio.create_task(complete(cleanup()))
        await started.wait();task.cancel();await asyncio.sleep(0);task.cancel();finish.set()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(closed,[True])

    async def test_concurrent_start_owns_one_driver_and_browser(self):
        launched=asyncio.Event();finish=asyncio.Event();handles=[];drivers=[]
        from dataclasses import fields
        from ysbrowser_sdk.models import FingerprintProfile, _fingerprint_field_name
        caps={'protocolVersion':'1.0','features':['contextFingerprint','contextProxy','proxyCheck','proxyGeneration','contextGpuProfile','proxySwitchBarrier','contextAdblockNetwork','contextAdblockCosmetic','contextAdblockScriptlets'],
              'gpuProfiles':[],'fingerprintFields':[_fingerprint_field_name(f.name) for f in fields(FingerprintProfile)],'contextGpuAvailable':False,
              'checkTimeoutMinMs':1000,'checkTimeoutMaxMs':60000,'checkBodyMaxBytes':65536}
        class CDP:
            async def send(self,method):return {'capabilities':caps} if method=='Browser.getCapabilities' else {'product':'mock'}
        class Browser:
            def __init__(self):self.closed=False;handles.append(self)
            def is_connected(self):return not self.closed
            def on(self,*args):pass
            async def new_browser_cdp_session(self):return CDP()
            async def close(self):self.closed=True
        class Driver:
            def __init__(self):self.chromium=self;self.stopped=False;drivers.append(self)
            async def launch(self,**kwargs):launched.set();await finish.wait();return Browser()
            async def stop(self):self.stopped=True
        class Factory:
            async def start(self):return Driver()
        with patch.object(module,'async_playwright',Factory):
            b=YSBrowser(__file__,context_gpu=False)
            first=asyncio.create_task(b.start());await launched.wait()
            second=asyncio.create_task(b.start());await asyncio.sleep(0)
            self.assertEqual(len(drivers),1)
            finish.set();a,c=await asyncio.gather(first,second)
            self.assertIs(a,c);await b.close()
        self.assertEqual(len(handles),1)
        self.assertTrue(handles[0].closed and drivers[0].stopped)
        self.assertIsNone(b._capabilities)

    async def test_cancelled_start_reclaims_driver_and_returned_browser(self):
        entered=asyncio.Event();finish=asyncio.Event();closed=[]
        class Browser:
            async def close(self):closed.append('browser')
        class Driver:
            def __init__(self):self.chromium=self
            async def launch(self,**kwargs):entered.set();await finish.wait();return Browser()
            async def stop(self):closed.append('driver')
        class Factory:
            async def start(self):return Driver()
        with patch.object(module,'async_playwright',Factory):
            b=YSBrowser(__file__,context_gpu=False)
            task=asyncio.create_task(b.start());await entered.wait();task.cancel();finish.set()
            with self.assertRaises(asyncio.CancelledError):await task
            await b.close()
        self.assertEqual(closed,['browser','driver'])
        self.assertIsNone(b._browser);self.assertIsNone(b._pw)
