"""Explicit native Context options without duplicate fingerprint/proxy controls."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields
import math
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import ConfigurationError
from .models import _http_url

_SENSITIVE = {'http_credentials', 'client_certificates', 'extra_http_headers'}
_LOCAL = {'default_timeout_ms', 'navigation_timeout_ms'}


def _size(value, name):
    if not isinstance(value, dict) or set(value) != {'width', 'height'} or any(
        type(v) is not int or v <= 0 for v in value.values()
    ):
        raise ConfigurationError(f'{name} must contain positive integer width and height')


def _origin(value):
    if not isinstance(value, str):
        raise ConfigurationError('Credential origin must be a string')
    _http_url(value)
    parsed = urlsplit(value)
    if parsed.path not in ('', '/') or parsed.query:
        raise ConfigurationError('Credential origin must be an HTTP(S) origin without path or query')


@dataclass(frozen=True)
class ContextOptions:
    viewport: dict[str, int] | None = None
    accept_downloads: bool | None = None
    base_url: str | None = None
    ignore_https_errors: bool | None = None
    http_credentials: dict[str, Any] | None = field(default=None, repr=False)
    client_certificates: list[dict[str, Any]] | None = field(default=None, repr=False)
    extra_http_headers: dict[str, str] | None = field(default=None, repr=False)
    permissions: list[str] | None = None
    record_video_dir: str | Path | None = None
    record_video_size: dict[str, int] | None = None
    record_video_fps: int | None = None
    record_har_path: str | Path | None = None
    record_har_content: str | None = None
    record_har_mode: str | None = None
    record_har_omit_content: bool | None = None
    record_har_url_filter: str | None = None
    service_workers: str | None = None
    java_script_enabled: bool | None = None
    offline: bool | None = None
    color_scheme: str | None = None
    reduced_motion: str | None = None
    forced_colors: str | None = None
    contrast: str | None = None
    device_scale_factor: float | None = None
    default_timeout_ms: float | None = None
    navigation_timeout_ms: float | None = None

    def __post_init__(self):
        self._values()

    def _values(self) -> dict[str, Any]:
        # Revalidate on each use: frozen dataclasses can still contain mutable dicts.
        data = {f.name: copy.deepcopy(getattr(self, f.name)) for f in fields(self)
                if getattr(self, f.name) is not None}
        for name in ('accept_downloads', 'ignore_https_errors', 'record_har_omit_content',
                     'java_script_enabled', 'offline'):
            if name in data and type(data[name]) is not bool:
                raise ConfigurationError(f'{name} must be boolean')
        for name in ('viewport', 'record_video_size'):
            if name in data:
                _size(data[name], name)
        for name in ('device_scale_factor', 'default_timeout_ms', 'navigation_timeout_ms'):
            if name in data:
                v = data[name]
                if isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or v < 0 or (name == 'device_scale_factor' and v == 0):
                    raise ConfigurationError(f'{name} must be a finite nonnegative number (scale must be positive)')
        if 'base_url' in data:
            if not isinstance(data['base_url'], str):
                raise ConfigurationError('base_url must be a string')
            _http_url(data['base_url'])
        for name, values in {
            'record_har_content': ('embed', 'attach', 'omit'), 'record_har_mode': ('full', 'minimal'),
            'service_workers': ('allow', 'block'), 'color_scheme': ('light', 'dark', 'no-preference', 'null'),
            'reduced_motion': ('reduce', 'no-preference', 'null'), 'forced_colors': ('active', 'none', 'null'),
            'contrast': ('more', 'no-preference', 'null'),
        }.items():
            if name in data and data[name] not in values:
                raise ConfigurationError(f'Unsupported {name}')
        for name in ('record_video_dir', 'record_har_path'):
            if name in data:
                if not isinstance(data[name], (str, Path)) or not str(data[name]).strip():
                    raise ConfigurationError(f'{name} must be a nonempty path')
                data[name] = str(data[name])
        if 'record_video_fps' in data and (type(data['record_video_fps']) is not int or data['record_video_fps'] <= 0):
            raise ConfigurationError('record_video_fps must be a positive integer')
        if any(k in data for k in ('record_video_size', 'record_video_fps')) and 'record_video_dir' not in data:
            raise ConfigurationError('Video size/fps requires record_video_dir')
        if any(k.startswith('record_har_') and k != 'record_har_path' for k in data) and 'record_har_path' not in data:
            raise ConfigurationError('HAR options require record_har_path')
        if 'record_har_url_filter' in data and not isinstance(data['record_har_url_filter'], str):
            raise ConfigurationError('record_har_url_filter must be a glob string')
        if 'permissions' in data and (not isinstance(data['permissions'], (list, tuple)) or any(not isinstance(v, str) or not v for v in data['permissions'])):
            raise ConfigurationError('permissions must be a sequence of nonempty strings')
        if 'permissions' in data:
            data['permissions'] = list(data['permissions'])
        headers = data.get('extra_http_headers')
        if headers is not None:
            if not isinstance(headers, dict) or any(not isinstance(k, str) or not k or not isinstance(v, str) or any(c in k+v for c in '\r\n') for k, v in headers.items()):
                raise ConfigurationError('extra_http_headers must map header names to strings without newlines')
            if any(k.lower() in ('user-agent', 'accept-language', 'proxy-authorization', 'proxy-connection') or k.lower().startswith('sec-ch-ua') for k in headers):
                raise ConfigurationError('Fingerprint and proxy headers are managed by their dedicated SDK configuration')
        credentials = data.get('http_credentials')
        if credentials is not None:
            if not isinstance(credentials, dict) or set(credentials) - {'username', 'password', 'origin', 'send'} or any(not isinstance(credentials.get(k), str) for k in ('username', 'password')):
                raise ConfigurationError('http_credentials requires username/password strings and optional origin/send')
            if 'origin' in credentials:
                _origin(credentials['origin'])
            if 'send' in credentials and credentials['send'] not in ('always', 'unauthorized'):
                raise ConfigurationError('Invalid HTTP credential send policy')
        certificates = data.get('client_certificates')
        if certificates is not None:
            if not isinstance(certificates, (list, tuple)):
                raise ConfigurationError('client_certificates must be a sequence')
            for cert in certificates:
                if not isinstance(cert, dict) or set(cert) - {'origin', 'certPath', 'keyPath', 'pfxPath', 'passphrase'} or 'origin' not in cert:
                    raise ConfigurationError('Certificate requires origin and certPath/keyPath or pfxPath; inline bytes are not supported')
                _origin(cert['origin'])
                if ('pfxPath' in cert) == ('certPath' in cert or 'keyPath' in cert) or ('pfxPath' not in cert and not {'certPath', 'keyPath'} <= set(cert)):
                    raise ConfigurationError('Use either certPath+keyPath or pfxPath')
                for k in ('certPath', 'keyPath', 'pfxPath'):
                    if k in cert:
                        if not isinstance(cert[k], (str, Path)) or not str(cert[k]).strip():
                            raise ConfigurationError('Certificate paths must be nonempty')
                        cert[k] = str(cert[k])
                if 'passphrase' in cert and not isinstance(cert['passphrase'], str):
                    raise ConfigurationError('Certificate passphrase must be a string')
            data['client_certificates'] = list(certificates)
        return data

    def to_native(self) -> dict[str, Any]:
        return {k: v for k, v in self._values().items() if k not in _LOCAL}

    def to_dict(self, *, include_sensitive: bool = False) -> dict[str, Any]:
        if type(include_sensitive) is not bool:
            raise ConfigurationError('include_sensitive must be boolean')
        values = self._values()
        requires = sorted(k for k in values if k in _SENSITIVE and not include_sensitive)
        return {'values': {k: v for k, v in values.items() if k not in requires}, 'requires': requires}

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, overrides: ContextOptions | None = None) -> ContextOptions:
        if not isinstance(data, dict) or set(data) != {'values', 'requires'} or not isinstance(data['values'], dict) or not isinstance(data['requires'], list) or any(not isinstance(k, str) or k not in _SENSITIVE for k in data['requires']):
            raise ConfigurationError('Invalid ContextOptions configuration')
        if overrides is not None and not isinstance(overrides, cls):
            raise ConfigurationError('options override must be ContextOptions')
        values = {**data['values'], **(overrides._values() if overrides is not None else {})}
        if any(k not in values or values[k] is None for k in data['requires']):
            raise ConfigurationError('Sensitive Context options were omitted; supply the required fields through options=ContextOptions(...)')
        try:
            return cls(**values)
        except TypeError:
            raise ConfigurationError('Unknown ContextOptions fields') from None
