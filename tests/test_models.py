import json

import pytest

from ysbrowser_sdk import ConfigurationError, FingerprintProfile, ProxyCheck, ProxyConfig, ProxyStatus, SDKError


@pytest.mark.parametrize("kwargs", [
    {"cpu_cores": True}, {"cpu_cores": 0}, {"cpu_cores": 257},
    {"device_memory": float("nan")}, {"device_memory": 0}, {"device_memory": True},
    {"fpseed": ""}, {"timezone": 5},
    {"web_rtc_ip_policy": "invalid"},
])
def test_invalid_profiles_rejected_before_cdp(kwargs):
    with pytest.raises(ConfigurationError):
        FingerprintProfile(**kwargs).to_cdp()


def test_webrtc_proxy_mode_is_opt_in():
    assert FingerprintProfile().to_cdp() == {}
    assert FingerprintProfile(web_rtc_ip_policy="proxy").to_cdp() == {"webRtcIpPolicy": "proxy"}
    assert FingerprintProfile(web_rtc_ip_policy="disabled").to_cdp() == {"webRtcIpPolicy": "disabled"}
    with pytest.raises(TypeError):
        FingerprintProfile(web_rtc_proxy_ip="203.0.113.1")


@pytest.mark.parametrize("server", [
    "http://user:password@localhost:80", "ftp://localhost:80", "http://localhost",
    "http://localhost:70000", "http://localhost:80/?secret=abc", "http://localhost:80/path",
])
def test_ambiguous_or_credential_bearing_proxy_urls_rejected(server):
    with pytest.raises(ConfigurationError) as error:
        ProxyConfig(server)
    assert server not in str(error.value)


def test_secrets_stay_out_of_repr_status_and_error_output():
    proxy = ProxyConfig("http://localhost:8123", username="private-user", password="private-password")
    check = ProxyCheck("https://example.com/private?signature=private-signature")
    status = ProxyStatus.from_cdp({"mode": "fixed_servers", "proxyServer": "http://private-user:private-password@localhost:8123",
                                   "lastCheckUrl": check.check_url, "lastError": "private-password private-signature"})
    error = SDKError("TEST", "test", "Controlled failure", details={"status": status.to_dict()},
                     original_error=RuntimeError("private-password private-signature"))
    text = repr(proxy) + repr(check) + repr(status) + str(error) + json.dumps(error.to_dict())
    for value in ("private-user", "private-password", "private-signature"):
        assert value not in text
    assert error.original_error is not None


@pytest.mark.parametrize(("raw", "expected"), [
    ({}, "unchecked"), ({"checkInProgress": True}, "checking"),
    ({"lastCheckSucceeded": True}, "success"),
    ({"lastCheckSucceeded": False, "lastRollback": True}, "failed_rolled_back"),
    ({"lastCheckSucceeded": False, "lastRollback": False}, "failed_no_rollback"),
])
def test_status_distinguishes_configuration_from_verification(raw, expected):
    assert ProxyStatus.from_cdp(raw).check_state == expected


@pytest.mark.parametrize("kwargs", [
    {"check_url": "file:///tmp/a"}, {"check_url": "https://a.test", "timeout_ms": 999},
    {"check_url": "https://a.test", "expected_exit_ip": "not-an-ip"},
    {"check_url": "https://a.test", "rollback_on_failure": "false"},
])
def test_proxy_check_validation(kwargs):
    with pytest.raises(ConfigurationError):
        ProxyCheck(**kwargs)


def test_unadapted_upstream_version_is_rejected(monkeypatch):
    from ysbrowser_sdk import CompatibilityError
    from ysbrowser_sdk import runtime
    monkeypatch.setattr(runtime.metadata, "version", lambda _: "99.0.0")
    with pytest.raises(CompatibilityError) as error:
        runtime.runtime_info()
    assert error.value.code == "UNSUPPORTED_RUNTIME"


def test_sync_api_matches_reviewed_generation():
    import importlib.util
    from pathlib import Path
    project = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("sdk_sync_generator", project / "tools/generate_sync.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.generate() == (project / "src/ysbrowser_sdk/sync_api.py").read_text(encoding="utf-8")

@pytest.mark.parametrize("flag", ["--webrtc-proxy-ip=192.0.2.1", "--webrtc-ip-policy=default", "--text-seed=old"])
def test_removed_launch_options_fail_before_start(flag):
    from ysbrowser_sdk import YSBrowser
    from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser
    for browser in (YSBrowser, SyncBrowser):
        with pytest.raises(ConfigurationError):
            browser(__file__, args=[flag])


def test_current_protocol_rejects_old_fingerprint_field_and_missing_features():
    from dataclasses import fields, replace
    from ysbrowser_sdk.models import BrowserCapabilities, _fingerprint_field_name
    from ysbrowser_sdk.errors import CompatibilityError
    names = tuple(_fingerprint_field_name(f.name) for f in fields(FingerprintProfile))
    required = ("contextFingerprint","contextGpuProfile","contextProxy","proxyCheck","proxyGeneration",
                "proxySwitchBarrier","contextAdblockNetwork","contextAdblockCosmetic","contextAdblockScriptlets")
    current = BrowserCapabilities("1.0",required,(),names,False,1000,60000,65536)
    current._require_current_protocol()
    for stale in (replace(current,fingerprint_fields=names+("webRtcProxyIp",)),
                  replace(current,features=required[:-1])):
        with pytest.raises(CompatibilityError):
            stale._require_current_protocol()
