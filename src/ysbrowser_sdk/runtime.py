"""Explicit version adapter; never edits files installed by Patchright."""
from __future__ import annotations

import json
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from .errors import CompatibilityError, ConfigurationError
from ._version import __version__

PATCHRIGHT_VERSION = "1.64.2"
DRIVER_VERSION = "1.64.1"
ADAPTER_ID = "patchright-python-1.64.2-driver-1.64.1"
DEFAULT_DISABLED = "--disable-features=AvoidUnnecessaryBeforeUnloadCheckSync,DestroyProfileOnBrowserClose,DialMediaRouteProvider,GlobalMediaControls,HttpsUpgrades,LensOverlay,MediaRouter,PaintHolding,ThirdPartyStoragePartitioning,BlockOriginHeaderModificationOnRedirect,AvoidCorsURLLoaderRestartOnRedirect,Translate,AutoDeElevate,OptimizationHints,NetworkTimeServiceQuerying,AimEnabled,msForceBrowserSignIn,msEdgeUpdateLaunchServicesPreferredVersion"


def runtime_info() -> dict[str, Any]:
    import patchright
    version = metadata.version("patchright")
    driver_file = Path(patchright.__file__).parent / "driver/package/package.json"
    try:
        driver = json.loads(driver_file.read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        raise CompatibilityError("UNSUPPORTED_DRIVER", "runtime", "Cannot read bundled Patchright driver version") from None
    if version != PATCHRIGHT_VERSION or driver != DRIVER_VERSION:
        raise CompatibilityError("UNSUPPORTED_RUNTIME", "runtime", "This SDK requires its pinned Patchright Python and driver versions",
                                 details={"expected_python": PATCHRIGHT_VERSION, "actual_python": version,
                                          "expected_driver": DRIVER_VERSION, "actual_driver": driver})
    return {"sdk_version": __version__, "patchright_version": version, "driver_version": driver,
            "adapter_id": ADAPTER_ID, "validated_platform": "Windows" if sys.platform == "win32" else "Linux" if sys.platform.startswith("linux") else sys.platform, "browser_bundled": False}


def launch_policy(media_router: bool) -> dict[str, Any]:
    # Match and replace the pinned driver's full default switch. Keep Chromium's
    # third-party storage partitioning enabled in both Media Router modes.
    features = [s for s in DEFAULT_DISABLED.split("=", 1)[1].split(",")
                if s != "ThirdPartyStoragePartitioning"]
    if media_router:
        features = [s for s in features if s != "MediaRouter"]
    return {"ignore_default_args": [DEFAULT_DISABLED], "args": ["--disable-features=" + ",".join(features)]}


def supported_gpu_backends() -> tuple[str, ...]:
    """Backends supported by the native browser on this host platform."""
    if sys.platform == "win32":
        return ("warp", "swiftshader")
    if sys.platform.startswith("linux"):
        return ("llvmpipe", "native", "software", "swiftshader")
    raise ConfigurationError("YSbrowser supports Windows and Linux runtimes")


def default_gpu_backend() -> str:
    """Preserve WARP on Windows; use Mesa llvmpipe on Linux."""
    return supported_gpu_backends()[0]


def resolve_gpu_backend(value: str | None) -> str:
    allowed = supported_gpu_backends()
    if value is None:
        return allowed[0]
    if not isinstance(value, str) or value not in allowed:
        raise ConfigurationError("server_gpu_backend is unavailable on this platform; choose " + ", ".join(allowed))
    return value
