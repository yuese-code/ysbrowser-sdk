import json
import pytest
from ysbrowser_sdk import ContextConfig, Direct, FingerprintProfile, ProxyConfig, ConfigurationError


def test_config_roundtrip_requires_omitted_auth_to_be_supplied(tmp_path):
    config = ContextConfig(FingerprintProfile(fpseed='saved-profile', cpu_cores=4),
                           ProxyConfig('http://127.0.0.1:8080', username='private-user', password='private-secret'))
    path = tmp_path/'context.json'
    config.save(path)
    assert 'private-user' not in path.read_text() and 'private-secret' not in path.read_text()
    with pytest.raises(ConfigurationError):
        ContextConfig.load(path)
    restored = ContextConfig.load(path, proxy_username='private-user', proxy_password='private-secret')
    assert restored == config
    config.save(path, include_proxy_credentials=True)
    assert ContextConfig.load(path) == config
    assert ContextConfig.from_dict(ContextConfig().to_dict()).proxy == Direct()


@pytest.mark.parametrize('mutate', [
    *(lambda d, value=value: d.update(schema_version=value) for value in (1, 2, 3)),
    lambda d: d.pop('options'), lambda d: d.update(schema_version=99), lambda d: d.update(schema_version=True),
    lambda d: d.update(fingerprint={'unknown': 'a'}), lambda d: d.update(no_viewport='false'),
    lambda d: d.update(proxy={'mode':'system'}), lambda d: d.update(unrecognized='ignored'),
    lambda d: d.update(proxy={'mode':'direct','password':'unexpected'}),
])
def test_unknown_or_invalid_configuration_is_not_silently_accepted(mutate):
    data=ContextConfig().to_dict();mutate(data)
    with pytest.raises(ConfigurationError):ContextConfig.from_dict(data)
