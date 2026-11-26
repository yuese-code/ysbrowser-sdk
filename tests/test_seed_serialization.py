import dataclasses
import json
import pytest
from ysbrowser_sdk import FingerprintProfile, ConfigurationError

@pytest.mark.parametrize("value", [None, "23", ""])
def test_canvas_seed_serialization_and_restore(value):
    p = FingerprintProfile(fpseed="base", canvas_seed=value)
    restored = FingerprintProfile(**json.loads(json.dumps(dataclasses.asdict(p))))
    assert restored == p
    expected = {"fpseed": "base"}
    if value is not None:
        expected["canvasSeed"] = value
    assert p.to_cdp() == expected

@pytest.mark.parametrize("value", [23, True, " ", [], {}])
def test_invalid_canvas_seed(value):
    with pytest.raises(ConfigurationError):
        FingerprintProfile(canvas_seed=value).to_cdp()

@pytest.mark.parametrize("field", ["rect_seed", "dom_rect_seed", "svg_rect_seed", "text_seed"])
def test_removed_text_aliases_rejected(field):
    with pytest.raises(TypeError):
        FingerprintProfile(**{field: "23"})


def test_resolved_profile_keeps_inherited_seed_and_explicit_disable():
    from ysbrowser_sdk.models import _resolved_fingerprint_profile
    merged = {"fpseed": "launch", "canvasSeed": "", "fontSeed": "fonts", "cpuCores": 8}
    profile = _resolved_fingerprint_profile(merged)
    assert profile.to_cdp() == merged
    assert profile.canvas_seed == "" and profile.fpseed == "launch"
    with pytest.raises(ConfigurationError):
        _resolved_fingerprint_profile({"textSeed": "old"})


@pytest.mark.parametrize("name", ["canvas_seed", "webgl_seed", "audio_seed", "font_seed", "speech_seed", "screen_seed"])
def test_empty_seed_from_browser_status_survives_export_restore(name):
    from ysbrowser_sdk import ContextConfig
    from ysbrowser_sdk.models import _resolved_fingerprint_profile
    original = FingerprintProfile(**{name: ""})
    resolved = _resolved_fingerprint_profile(original.to_cdp())
    restored = ContextConfig.from_dict(ContextConfig(fingerprint=resolved).to_dict())
    assert getattr(resolved, name) == ""
    assert restored.fingerprint.to_cdp() == original.to_cdp()
