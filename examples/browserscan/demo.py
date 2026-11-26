import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

from ysbrowser_sdk.sync_api import (
    ContextOptions, FingerprintProfile, ProxyConfig, YSBrowser,
)

URL = "https://www.browserscan.net/zh/"
GPU = "rtx2060super"
ENVIRONMENTS = [
    ("JP", 8, 8, "ja-JP", "Asia/Tokyo"),
    ("SG", 12, 32, "en-SG", "Asia/Singapore"),
]


def launch(stack, region, cores, memory, language, timezone):
    proxy = ProxyConfig(os.environ[f"DEMO_PROXY_{region}"])
    profile = FingerprintProfile(
        fpseed=os.getenv(f"DEMO_SEED_{region}") or secrets.token_hex(12),
        cpu_cores=cores, device_memory=memory,
        language=language, accept_language=language,
        timezone=timezone, web_rtc_ip_policy="proxy",
        server_gpu_profile=GPU,
    )
    browser = stack.enter_context(YSBrowser(
        os.getenv("YSBROWSER_EXECUTABLE"), default_proxy=proxy,
        server_gpu_profile=GPU, args=[f"--fpseed={profile.fpseed}"],
    ))
    context = browser.new_context(
        name=region, fingerprint=profile,
        options=ContextOptions(viewport={"width": 1600, "height": 900}),
    )
    return context.new_page(), profile


def show(environment, stop):
    with ExitStack() as stack:
        page, _ = launch(stack, *environment)
        page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
        stop.wait()


if __name__ == "__main__":
    stop = Event()
    with ThreadPoolExecutor(max_workers=2) as workers:
        runs = [workers.submit(show, env, stop) for env in ENVIRONMENTS]
        try:
            input("Press Enter to close both browsers. ")
        finally:
            stop.set()
        for run in runs:
            run.result()
