from __future__ import annotations

import argparse
import asyncio
import json

from .browser import YSBrowser
from .errors import SDKError
from .runtime import runtime_info
from .models import FingerprintProfile
from .installer import install_browser
from .adblock import AdblockConfig, filter_catalog, prepare_adblock, _atomic
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(prog="ysbrowser-sdk")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("info", help="Print pinned runtime information without opening a browser")
    install = commands.add_parser("install", help="Download and install a YSbrowser .7z/.zip or Linux AppImage release")
    install.add_argument("--url", default=None,
                         help="Override the platform archive URL in the latest release manifest. Linux also supports YSBROWSER_LINUX_BROWSER_URL.")
    install.add_argument("--directory", default=None, help="Destination (default: YSBROWSER_BROWSERS_PATH or ./browsers)")
    install.add_argument("--sha256", default=None)
    install.add_argument("--timeout", type=float, default=60, help="Network socket timeout in seconds")
    install.add_argument("--quiet", action="store_true", help="Hide download progress on stderr")
    doctor = commands.add_parser("doctor", help="Launch YSbrowser and verify its custom CDP APIs")
    doctor.add_argument("--executable", default=None)
    doctor.add_argument("--headless", action="store_true")
    commands.add_parser("adblock-lists", help="List available subscription IDs without downloading rules")
    rules = commands.add_parser("adblock-prepare", help="Cache selected subscriptions and export a native browser snapshot")
    rules.add_argument("--mode", choices=("standard", "aggressive", "disabled"), default="disabled")
    rules.add_argument("--rule-scope", choices=("all", "network"), default="all")
    rules.add_argument("--no-cosmetic", action="store_true")
    rules.add_argument("--no-scriptlets", action="store_true")
    rules.add_argument("--list", action="append", dest="lists", help="Subscription ID; repeat to select multiple lists")
    rules.add_argument("--custom-url", action="append", default=[])
    rules.add_argument("--cache-dir")
    rules.add_argument("--offline", action="store_true")
    rules.add_argument("--output", required=True, help="Snapshot path for --adblock-rules")
    args = parser.parse_args()

    async def check() -> dict:
        async with YSBrowser(args.executable, headless=args.headless) as browser:
            context = await browser.new_context(fingerprint=FingerprintProfile(server_gpu_profile="rtx3060"))
            profile = await context.fingerprint_status()
            status = await context.proxy_status()
            return {**browser.diagnostics(), "custom_cdp": True, "fingerprint_locked": profile["locked"],
                    "proxy_status": status.to_dict()}

    try:
        if args.command == "install":
            path = install_browser(args.url, directory=args.directory, sha256=args.sha256,
                                   timeout_s=args.timeout, progress=not args.quiet)
            result = {"executable_path": str(path)}
        elif args.command == "info":
            result = runtime_info()
        elif args.command == "adblock-lists":
            result = {"lists": filter_catalog()}
        elif args.command == "adblock-prepare":
            snapshot = prepare_adblock(AdblockConfig(mode=args.mode,
                rule_scope=args.rule_scope, cosmetic=not args.no_cosmetic, scriptlets=not args.no_scriptlets,
                lists=tuple(args.lists) if args.lists is not None else ('easylist', 'easyprivacy'),
                custom_urls=tuple(args.custom_url), cache_dir=args.cache_dir, offline=args.offline))
            output = Path(args.output).resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            _atomic(output, json.dumps(snapshot, ensure_ascii=False).encode('utf-8'))
            result = {"output": str(output), "mode": snapshot['mode'], "snapshot": snapshot['snapshot'],
                      "lists": [item['id'] for item in snapshot['lists']], "ruleScope": snapshot["ruleScope"]}
        else:
            result = asyncio.run(check())
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except SDKError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
