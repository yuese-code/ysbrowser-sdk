"""Owned local fixtures; set YSBROWSER_EXECUTABLE to run against custom Chromium."""
import asyncio
import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ysbrowser_sdk import Direct, FingerprintLockedError, FingerprintProfile, ProxyCheck, ProxyCheckError, ProxyConfig, YSBrowser

pytestmark = [pytest.mark.integration, pytest.mark.skipif(not os.getenv("YSBROWSER_EXECUTABLE"), reason="Set YSBROWSER_EXECUTABLE")]

HTML = '''<!doctype html><meta charset="utf-8"><title>SDK fixture</title>
<div id="open-host"></div><div id="closed-host"></div><div id="nested-host"></div>
<script>
function button(root,id,label){root.innerHTML=`<button id="${id}">${label}</button>`;
root.querySelector('button').onclick=()=>{document.body.dataset.clicked=id;};}
button(document.querySelector('#open-host').attachShadow({mode:'open'}),'open-button','Open button');
button(document.querySelector('#closed-host').attachShadow({mode:'closed'}),'closed-button','Closed button');
const outer=document.querySelector('#nested-host').attachShadow({mode:'open'});
const inner=document.createElement('div');outer.append(inner);
button(inner.attachShadow({mode:'closed'}),'nested-button','Nested closed button');
</script>'''


@pytest.fixture(scope="module")
def servers():
    class Origin(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path.startswith("/ip"):
                body, mime = b'{"ip":"127.0.0.1","route":"direct"}', "application/json"
            else:
                body = (HTML + ('' if self.path == '/frame' else '<iframe id="child" src="/frame"></iframe>')).encode()
                mime = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Proxy(BaseHTTPRequestHandler):
        requests = 0

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Proxy-Authorization") != "Basic " + base64.b64encode(b"fixture-user:fixture-password").decode():
                self.send_response(407)
                self.send_header("Proxy-Authenticate", 'Basic realm="sdk-fixture"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            Proxy.requests += 1
            body = b'{"ip":"203.0.113.77","route":"authenticated-proxy"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    origin = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (origin, proxy)]
    for thread in threads:
        thread.start()
    yield f"http://127.0.0.1:{origin.server_port}", f"http://127.0.0.1:{proxy.server_port}"
    for server in (origin, proxy):
        server.shutdown()
        server.server_close()
    for thread in threads:
        thread.join(timeout=3)


def make_browser(**kwargs):
    return YSBrowser(os.environ["YSBROWSER_EXECUTABLE"], headless=True, args=["--disable-optional-font-install"], **kwargs)


def test_context_identity_isolation_locking_and_shadow_dom(servers):
    async def run():
        async with make_browser() as browser:
            a, b = await asyncio.gather(
                browser.new_context(name="A", fingerprint=FingerprintProfile(fpseed="sdk-a", cpu_cores=4, device_memory=4, timezone="Asia/Tokyo")),
                browser.new_context(name="B", fingerprint=FingerprintProfile(fpseed="sdk-b", cpu_cores=8, device_memory=8, timezone="Europe/Berlin")),
            )
            assert a.context_id != b.context_id
            assert not (await a.fingerprint_status())["locked"]
            page_a, page_b = await asyncio.gather(a.new_page(), b.new_page())
            await asyncio.gather(page_a.goto(servers[0]), page_b.goto(servers[0]))
            js = "({cpu:navigator.hardwareConcurrency,memory:navigator.deviceMemory,tz:Intl.DateTimeFormat().resolvedOptions().timeZone})"
            assert await page_a.evaluate(js) == {"cpu": 4, "memory": 4, "tz": "Asia/Tokyo"}
            assert await page_b.evaluate(js) == {"cpu": 8, "memory": 8, "tz": "Europe/Berlin"}
            await a.raw.add_cookies([{"name": "sdk-cookie", "value": "a-only", "url": servers[0]}])
            assert not await b.raw.cookies()
            await page_a.evaluate("localStorage.setItem('sdk','a-only')")
            assert await page_b.evaluate("localStorage.getItem('sdk')") is None
            with pytest.raises(FingerprintLockedError):
                await a.set_fingerprint(FingerprintProfile(fpseed="too-late"))
            for locator, clicked in [
                (page_a.locator("#open-host #open-button"), "open-button"),
                (page_a.locator("#closed-host #closed-button"), "closed-button"),
                (page_a.get_by_role("button", name="Closed button", exact=True), "closed-button"),
                (page_a.locator("#nested-host #nested-button"), "nested-button"),
                (page_a.locator('xpath=//button[@id="closed-button"]'), "closed-button"),
            ]:
                await locator.click(timeout=5000)
                assert await page_a.locator("body").get_attribute("data-clicked") == clicked
            await page_a.frame_locator("#child").get_by_role("button", name="Closed button", exact=True).click(timeout=5000)
            assert await page_a.frame_locator("#child").locator("body").get_attribute("data-clicked") == "closed-button"
            assert await page_a.evaluate("document.querySelector('#closed-host').shadowRoot===null", isolated_context=False)
            assert (await a.proxy_status()).mode == "direct"
            import psutil
            process_info = await browser._cdp.send("SystemInfo.getProcessInfo")
            pid = next(int(p["id"]) for p in process_info["processInfo"] if p["type"] == "browser")
            switches = [arg for arg in psutil.Process(pid).cmdline() if arg.startswith("--disable-features=")]
            assert len(switches) == 1
            from ysbrowser_sdk.runtime import DEFAULT_DISABLED
            expected = set(DEFAULT_DISABLED.split("=", 1)[1].split(",")) - {"MediaRouter", "ThirdPartyStoragePartitioning"}
            assert set(switches[0].split("=", 1)[1].split(",")) == expected
            first_profile = (await a.fingerprint_status())["profile"]
            await a.close()
            repeated = await browser.new_context(fingerprint=FingerprintProfile(fpseed="sdk-a", cpu_cores=4, device_memory=4, timezone="Asia/Tokyo"))
            assert (await repeated.fingerprint_status())["profile"] == first_profile
            diagnostics = json.dumps(browser.diagnostics())
            assert "sdk-a" not in diagnostics and "sdk-b" not in diagnostics
    asyncio.run(run())


def test_authenticated_proxy_routing_rollback_and_atomic_creation(servers):
    async def run():
        async with make_browser() as browser:
            good = ProxyConfig(servers[1], username="fixture-user", password="fixture-password", bypass_list="<-loopback>")
            proxied, direct = await asyncio.gather(browser.new_context(proxy=good), browser.new_context(proxy=Direct()))
            page = await proxied.new_page()
            result = await page.goto(servers[0] + "/ip")
            assert result.ok
            assert json.loads(await page.locator("body").inner_text())["route"] == "authenticated-proxy"
            direct_page = await direct.new_page()
            await direct_page.goto(servers[0] + "/ip")
            assert json.loads(await direct_page.locator("body").inner_text())["route"] == "direct"
            assert (await proxied.proxy_status()).check_state == "unchecked"
            status = await proxied.set_proxy(good, check=ProxyCheck(servers[0] + "/ip", expected_exit_ip="203.0.113.77"))
            assert status.check_state == "success"
            with pytest.raises(ProxyCheckError) as error:
                await proxied.set_proxy(Direct(), check=ProxyCheck(servers[0] + "/ip", expected_exit_ip="203.0.113.77", timeout_ms=1500))
            assert error.value.details["proxy_status"]["check_state"] == "failed_rolled_back"
            assert (await proxied.proxy_status()).mode == "fixed_servers"
            await page.goto(servers[0] + "/ip?after=rollback")
            assert json.loads(await page.locator("body").inner_text())["route"] == "authenticated-proxy"
            before = set((await browser._cdp.send("Target.getBrowserContexts"))["browserContextIds"])
            bad = ProxyConfig(servers[1], username="wrong-user", password="wrong-secret", bypass_list="<-loopback>")
            with pytest.raises(ProxyCheckError) as failed:
                await browser.new_context(proxy=bad, check=ProxyCheck(servers[0] + "/ip?signature=private-signature", timeout_ms=1500))
            after = set((await browser._cdp.send("Target.getBrowserContexts"))["browserContextIds"])
            assert after == before
            assert len(browser.contexts) == 2
            output = str(failed.value) + json.dumps(failed.value.to_dict()) + json.dumps(browser.diagnostics())
            assert "wrong-secret" not in output and "private-signature" not in output
            # Failed proxy route without exit-check must not silently turn direct.
            rejected = await browser.new_context(proxy=bad)
            rejected_page = await rejected.new_page()
            try:
                await rejected_page.goto(servers[0] + "/ip", timeout=3500)
                body = await rejected_page.locator("body").inner_text()
            except Exception:
                body = ""
            assert '"route":"direct"' not in body
            assert '"route":"authenticated-proxy"' not in body
    asyncio.run(run())
