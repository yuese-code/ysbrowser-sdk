"""Portable Context configuration, separate from sensitive login state."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .errors import ConfigurationError
from .options import ContextOptions
from .adblock import AdblockConfig
from .models import Direct, FingerprintProfile, ProxyConfig


def write_json(path: str | Path, data: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent,
                                         prefix='.' + target.name + '.', suffix='.tmp', delete=False) as stream:
            name = stream.name
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        os.replace(name, target)
    finally:
        if name and Path(name).exists():
            Path(name).unlink()


@dataclass(frozen=True)
class ContextConfig:
    fingerprint: FingerprintProfile = field(default_factory=FingerprintProfile, repr=False)
    proxy: ProxyConfig | Direct = field(default_factory=Direct)
    no_viewport: bool = True
    options: ContextOptions = field(default_factory=ContextOptions, repr=False)
    adblock: AdblockConfig | None = None

    def __post_init__(self):
        if self.adblock is not None and not isinstance(self.adblock, AdblockConfig):
            raise ConfigurationError('adblock must be AdblockConfig')
        if not isinstance(self.fingerprint, FingerprintProfile) or not isinstance(self.proxy, (Direct, ProxyConfig)) or type(self.no_viewport) is not bool:
            raise ConfigurationError('Invalid ContextConfig types')
        self.fingerprint.to_cdp()
        if not isinstance(self.options, ContextOptions):
            raise ConfigurationError('options must be ContextOptions')
        self.options.to_native()
        if self.no_viewport and self.options.viewport is not None:
            raise ConfigurationError('ContextConfig with a viewport requires no_viewport=False')

    def to_dict(self, *, include_proxy_credentials: bool = False, include_sensitive_options: bool = False) -> dict[str, Any]:
        if type(include_proxy_credentials) is not bool:
            raise ConfigurationError('include_proxy_credentials must be boolean')
        proxy: dict[str, Any] = {'mode': 'direct'}
        if isinstance(self.proxy, ProxyConfig):
            proxy = {'mode': 'fixed_servers', 'server': self.proxy.server,
                     'bypass_list': self.proxy.bypass_list, 'requires_auth': self.proxy.username is not None}
            if include_proxy_credentials and self.proxy.username is not None:
                proxy.update(username=self.proxy.username, password=self.proxy.password)
        fingerprint = {f.name: getattr(self.fingerprint, f.name) for f in fields(self.fingerprint)
                       if getattr(self.fingerprint, f.name) is not None}
        options = self.options.to_dict(include_sensitive=include_sensitive_options)
        return {'schema_version': 4, 'fingerprint': fingerprint, 'proxy': proxy,
                'no_viewport': self.no_viewport, 'options': options,
                'adblock': self.adblock.to_dict() if self.adblock is not None else None}

    def save(self, path: str | Path, *, include_proxy_credentials: bool = False, include_sensitive_options: bool = False) -> None:
        write_json(path, self.to_dict(include_proxy_credentials=include_proxy_credentials, include_sensitive_options=include_sensitive_options))

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, proxy_username: str | None = None,
                  proxy_password: str | None = None, options: ContextOptions | None = None) -> ContextConfig:
        if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 4:
            raise ConfigurationError('Unsupported Context configuration schema')
        if set(data) != {'schema_version', 'fingerprint', 'proxy', 'no_viewport', 'options', 'adblock'}:
            raise ConfigurationError('Expected the complete schema 4 Context configuration')
        try:
            profile = FingerprintProfile(**data['fingerprint'])
            raw = data['proxy']
            if not isinstance(raw, dict):
                raise ValueError()
            if raw.get('mode') == 'direct' and set(raw) == {'mode'}:
                if proxy_username is not None or proxy_password is not None:
                    raise ConfigurationError('Direct configuration cannot accept proxy credentials')
                proxy = Direct()
            elif raw.get('mode') == 'fixed_servers':
                if set(raw) - {'mode', 'server', 'bypass_list', 'requires_auth', 'username', 'password'}:
                    raise ValueError()
                if type(raw.get('requires_auth')) is not bool:
                    raise ValueError()
                if (proxy_username is None) != (proxy_password is None):
                    raise ConfigurationError('Supply both proxy_username and proxy_password')
                username = proxy_username if proxy_username is not None else raw.get('username')
                password = proxy_password if proxy_password is not None else raw.get('password')
                if raw['requires_auth'] and (username is None or password is None):
                    raise ConfigurationError('Proxy credentials were omitted from this file; supply both explicitly')
                if not raw['requires_auth'] and (username is not None or password is not None):
                    raise ConfigurationError('Configuration does not declare proxy authentication')
                proxy = ProxyConfig(raw['server'], username=username, password=password, bypass_list=raw.get('bypass_list'))
            else:
                raise ValueError()
            restored = ContextOptions.from_dict(data['options'], overrides=options)
            adblock = AdblockConfig(**data['adblock']) if data.get('adblock') is not None else None
            return cls(profile, proxy, data['no_viewport'], restored, adblock)
        except ConfigurationError:
            raise
        except (KeyError, TypeError, ValueError):
            raise ConfigurationError('Invalid Context configuration structure') from None

    @classmethod
    def load(cls, path: str | Path, *, proxy_username: str | None = None,
             proxy_password: str | None = None, options: ContextOptions | None = None) -> ContextConfig:
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ConfigurationError('Cannot read Context configuration JSON') from None
        return cls.from_dict(data, proxy_username=proxy_username, proxy_password=proxy_password, options=options)
