from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, fields
from typing import Any
from urllib.parse import urlsplit

from .errors import CompatibilityError, ConfigurationError


def _http_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.fragment:
            raise ValueError()
        _ = parsed.port
    except (ValueError, TypeError):
        raise ConfigurationError("check_url must be an HTTP(S) URL without inline credentials or fragment") from None


def safe_url(value: str) -> str:
    """Do not expose credentials, paths, query signatures or fragments in reports."""
    if value in ("", "direct://"):
        return value
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or "redacted"
        if ":" in host:
            host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}"
    except (ValueError, TypeError):
        return "[redacted]"


def _fingerprint_field_name(name: str) -> str:
    return re.sub(r"_([a-z])", lambda match: match[1].upper(), name)


@dataclass(frozen=True)
class FingerprintProfile:
    fpseed: str | None = None
    audio_seed: str | None = None
    canvas_seed: str | None = None
    webgl_seed: str | None = None
    webgl_profile: str | None = None
    server_gpu_profile: str | None = None
    font_seed: str | None = None
    speech_seed: str | None = None
    screen_seed: str | None = None
    cpu_cores: int | None = None
    device_memory: float | None = None
    timezone: str | None = None
    language: str | None = None
    accept_language: str | None = None
    platform_version: str | None = None
    chrome_version: str | None = None
    geolocation: str | None = None
    web_rtc_ip_policy: str | None = None

    def to_cdp(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if value is None:
                continue
            if item.name == "web_rtc_ip_policy" and value not in ("proxy", "disabled"):
                raise ConfigurationError("web_rtc_ip_policy must be 'proxy', 'disabled', or omitted")
            if item.name == "cpu_cores":
                if type(value) is not int or not 1 <= value <= 256:
                    raise ConfigurationError("cpu_cores must be an integer in 1..256")
            elif item.name == "device_memory":
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= 1024:
                    raise ConfigurationError("device_memory must be finite and in (0, 1024]")
            elif item.name.endswith("_seed") and value == "":
                pass  # Preserve explicit launch overrides, including empty values.
            elif not isinstance(value, str) or not value.strip():
                raise ConfigurationError(f"{item.name} must be a non-empty string")
            # web_rtc -> webRtc follows the custom protocol spelling.
            name = _fingerprint_field_name(item.name)
            result[name] = value
        return result


def _resolved_fingerprint_profile(data: dict[str, Any]) -> FingerprintProfile:
    """Decode the browser acknowledgement, including inherited launch values."""
    if not isinstance(data, dict):
        raise ConfigurationError("Browser fingerprint acknowledgement must be an object")
    names = {_fingerprint_field_name(f.name): f.name
             for f in fields(FingerprintProfile)}
    if set(data) - set(names):
        raise ConfigurationError("Browser returned unsupported fingerprint fields")
    result = FingerprintProfile(**{names[k]: v for k, v in data.items()})
    result.to_cdp()
    return result


@dataclass(frozen=True)
class Direct:
    def to_cdp(self) -> dict[str, Any]:
        return {"proxyServer": "direct://"}


@dataclass(frozen=True)
class ProxyConfig:
    server: str
    username: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    bypass_list: str | None = None

    def __post_init__(self) -> None:
        try:
            parsed = urlsplit(self.server)
            if parsed.scheme not in ("http", "https", "socks5") or not parsed.hostname or parsed.port is None or not 1 <= parsed.port <= 65535:
                raise ValueError()
            if parsed.username is not None or parsed.password is not None or parsed.path or parsed.query or parsed.fragment or any(c.isspace() for c in self.server):
                raise ValueError()
        except (ValueError, TypeError):
            raise ConfigurationError("proxy server must be http(s)://host:port or socks5://host:port; put credentials in separate fields") from None
        if (self.username is None) != (self.password is None):
            raise ConfigurationError("proxy username and password must be provided together")
        if self.username is not None and (not isinstance(self.username, str) or not isinstance(self.password, str)):
            raise ConfigurationError("proxy credentials must be strings")
        if self.bypass_list is not None and not isinstance(self.bypass_list, str):
            raise ConfigurationError("bypass_list must be a string")

    def to_cdp(self) -> dict[str, Any]:
        result: dict[str, Any] = {"proxyServer": self.server}
        if self.username is not None:
            result.update(username=self.username, password=self.password)
        if self.bypass_list is not None:
            result["bypassList"] = self.bypass_list
        return result


@dataclass(frozen=True)
class ProxyCheck:
    check_url: str = field(repr=False)
    expected_exit_ip: str | None = None
    timeout_ms: int = 10000
    rollback_on_failure: bool = True

    def __post_init__(self) -> None:
        _http_url(self.check_url)
        if type(self.timeout_ms) is not int or not 1000 <= self.timeout_ms <= 60000:
            raise ConfigurationError("proxy check timeout_ms must be an integer in 1000..60000")
        if type(self.rollback_on_failure) is not bool:
            raise ConfigurationError("rollback_on_failure must be boolean")
        if self.expected_exit_ip is not None:
            import ipaddress
            try:
                ipaddress.ip_address(self.expected_exit_ip)
            except (ValueError, TypeError):
                raise ConfigurationError("expected_exit_ip must be an IP address") from None

    def to_cdp(self) -> dict[str, Any]:
        result: dict[str, Any] = {"checkUrl": self.check_url, "checkTimeoutMs": self.timeout_ms,
                                  "rollbackOnFailure": self.rollback_on_failure}
        if self.expected_exit_ip is not None:
            result["expectedExitIp"] = self.expected_exit_ip
        return result


@dataclass(frozen=True)
class ProxyStatus:
    mode: str
    check_state: str
    context_id: str
    auth_configured: bool
    runtime_override: bool
    last_exit_ip: str | None
    last_http_status: int | None
    last_rollback: bool | None
    proxy_server: str
    check_url: str | None
    generation: str | None = None
    health_check_in_progress: bool = False
    health: ProxyHealthResult | None = None
    last_error_kind: str | None = None
    last_network_error: str | None = None
    switch_in_progress: bool = False

    @classmethod
    def from_cdp(cls, status: dict[str, Any]) -> ProxyStatus:
        if status.get("checkInProgress"):
            state = "checking"
        elif "lastCheckSucceeded" not in status:
            state = "unchecked"
        elif status["lastCheckSucceeded"]:
            state = "success"
        else:
            state = "failed_rolled_back" if status.get("lastRollback") else "failed_no_rollback"
        return cls(status.get("mode", "unknown"), state, status.get("browserContextId", ""),
                   bool(status.get("authConfigured")), bool(status.get("runtimeOverride")),
                   status.get("lastExitIp"), status.get("lastHttpStatus"), status.get("lastRollback"),
                   safe_url(status.get("proxyServer", "")),
                   safe_url(status["lastCheckUrl"]) if status.get("lastCheckUrl") else None,
                   status.get("generation"), bool(status.get("healthCheckInProgress")),
                   ProxyHealthResult.from_cdp(status["health"]) if status.get("health") else None,
                   _proxy_failure(status)[0], _proxy_failure(status)[1], bool(status.get("switchInProgress")))

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)


def _proxy_failure(status: dict[str, Any]) -> tuple[str | None, str | None]:
    if status.get('lastCheckSucceeded') is not False:
        return None, None
    message = status.get('lastError', '')
    match = re.search(r'net::ERR_[A-Z_]+', message)
    code = match.group() if match else None
    if code:
        if code == 'net::ERR_TIMED_OUT':
            return 'timeout', code
        if code in ('net::ERR_PROXY_AUTH_REQUESTED', 'net::ERR_PROXY_AUTH_UNSUPPORTED', 'net::ERR_INVALID_AUTH_CREDENTIALS'):
            return 'proxy_auth_error', code
        return 'network_error', code
    if status.get('lastHttpStatus') == 407:
        return 'proxy_auth_error', None
    if isinstance(status.get('lastHttpStatus'), int) and not 200 <= status['lastHttpStatus'] < 300:
        return 'http_error', None
    if message.startswith('Proxy exit IP mismatch:'):
        return 'exit_ip_mismatch', None
    if message == 'Proxy exit check response did not contain an IP address':
        return 'invalid_ip', None
    if 'cancelled' in message:
        return 'cancelled', None
    return 'unknown', None


@dataclass(frozen=True)
class ProxyHealthResult:
    ok: bool
    kind: str
    check_id: str
    generation: str
    stale: bool
    checked_at: float
    elapsed_ms: float
    exit_ip: str | None = None
    http_status: int | None = None
    network_error: str | None = None

    @classmethod
    def from_cdp(cls, value: dict[str, Any]) -> ProxyHealthResult:
        return cls(value['ok'], value['kind'], value['checkId'], value['generation'],
                   value['stale'], value['checkedAt'], value['elapsedMs'], value.get('exitIp'),
                   value.get('httpStatus'), value.get('networkError'))

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)


@dataclass(frozen=True)
class BrowserCapabilities:
    protocol_version: str
    features: tuple[str, ...]
    gpu_profiles: tuple[str, ...]
    fingerprint_fields: tuple[str, ...]
    context_gpu_available: bool
    check_timeout_min_ms: int
    check_timeout_max_ms: int
    check_body_max_bytes: int

    def supports(self, feature: str) -> bool:
        return feature in self.features

    def _require_current_protocol(self) -> None:
        required = {"contextFingerprint", "contextProxy", "contextGpuProfile", "proxyCheck",
                    "proxyGeneration", "proxySwitchBarrier", "contextAdblockNetwork",
                    "contextAdblockCosmetic", "contextAdblockScriptlets"}
        expected = {_fingerprint_field_name(item.name) for item in fields(FingerprintProfile)}
        actual = set(self.fingerprint_fields)
        missing = required.difference(self.features)
        if self.protocol_version != "1.0" or missing or expected != actual:
            raise CompatibilityError("BROWSER_CAPABILITIES_UNSUPPORTED", "browser.compatibility",
                                     "Use the YSbrowser build matching this SDK",
                                     details={"protocol_version": self.protocol_version,
                                              "missing_features": sorted(missing),
                                              "missing_fields": sorted(expected - actual),
                                              "unexpected_fields": sorted(actual - expected)})

    @classmethod
    def from_cdp(cls, value: dict[str, Any]) -> BrowserCapabilities:
        return cls(value['protocolVersion'], tuple(value['features']), tuple(value['gpuProfiles']),
                   tuple(value['fingerprintFields']), value['contextGpuAvailable'],
                   value['checkTimeoutMinMs'], value['checkTimeoutMaxMs'], value['checkBodyMaxBytes'])

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)
