"""Async context configuration for YSbrowser; Page and Locator remain native."""

from .browser import YSBrowser, YSContext
from .errors import SDKError, ConfigurationError, CompatibilityError, FingerprintLockedError, ProxyCheckError
from .configuration import ContextConfig
from .adblock import AdblockConfig, filter_catalog
from .models import BrowserCapabilities, ProxyHealthResult, Direct, FingerprintProfile, ProxyCheck, ProxyConfig, ProxyStatus

from ._version import __version__
__all__ = [
    "AdblockConfig", "filter_catalog",
    "YSBrowser", "YSContext", "ContextConfig", "BrowserCapabilities", "ProxyHealthResult", "Direct", "FingerprintProfile", "ProxyCheck", "ProxyConfig",
    "ProxyStatus", "SDKError", "ConfigurationError", "CompatibilityError",
    "FingerprintLockedError", "ProxyCheckError", "__version__",
]

from .mouse import AsyncTrajectoryMouse as TrajectoryMouse, MotionExecution
from .motion import TrajectoryModel, MotionPlan, MotionRequest
__all__ += ["TrajectoryMouse", "TrajectoryModel", "MotionPlan", "MotionRequest", "MotionExecution"]

from .options import ContextOptions
__all__ += ["ContextOptions"]
