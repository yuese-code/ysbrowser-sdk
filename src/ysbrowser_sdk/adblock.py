"""Download selected text subscriptions once and prepare a Context snapshot.

The browser performs matching. This module never routes page requests through
Python, changes the proxy, or modifies fingerprints. Downloading a list does not
grant it permission to load executable scriptlet resources.
"""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener

from .errors import ConfigurationError

MAX_LIST_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 48 * 1024 * 1024


class _HTTPSRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.username or parsed.password:
            raise ValueError('Subscription redirect must remain HTTPS without URL credentials')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen(request, timeout=30):
    return build_opener(_HTTPSRedirects()).open(request, timeout=timeout)


@contextmanager
def _lock(root: Path):
    with (root / '.rules.lock').open('a+b') as handle:
        # Locking beyond EOF is supported on Windows. Do not initialize a byte
        # before taking the lock: simultaneous first users could write into a
        # byte another process has already locked.
        deadline = time.monotonic() + 120
        while True:
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ConfigurationError('Adblock cache is busy; retry after its updater completes') from None
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def filter_catalog() -> list[dict]:
    """Detached catalog entries, including upstream URLs, not rule contents."""
    path = Path(__file__).with_name('adblock_catalog.json')
    return json.loads(path.read_text(encoding='utf-8'))['lists']


@dataclass(frozen=True)
class AdblockConfig:
    mode: str = 'disabled'
    lists: tuple[str, ...] = ('easylist', 'easyprivacy')
    custom_urls: tuple[str, ...] = ()
    cache_dir: str | None = None
    max_age_hours: float = 24
    offline: bool = False
    allow_stale: bool = True
    rule_scope: str = 'all'
    cosmetic: bool = True
    scriptlets: bool = True

    def __post_init__(self):
        if self.mode not in ('standard', 'aggressive', 'disabled'):
            raise ConfigurationError('adblock mode must be standard, aggressive or disabled')
        if self.rule_scope not in ('network', 'all'):
            raise ConfigurationError('adblock rule_scope must be network or all')
        if type(self.cosmetic) is not bool or type(self.scriptlets) is not bool:
            raise ConfigurationError('adblock cosmetic and scriptlets must be booleans')
        for field in ('lists', 'custom_urls'):
            value = getattr(self, field)
            if not isinstance(value, (tuple, list)) or not all(isinstance(x, str) and x for x in value):
                raise ConfigurationError(f'adblock {field} must be a list of non-empty strings')
            object.__setattr__(self, field, tuple(dict.fromkeys(value)))
        if type(self.offline) is not bool or type(self.allow_stale) is not bool:
            raise ConfigurationError('adblock offline and allow_stale must be booleans')
        if type(self.max_age_hours) not in (float, int) or not 0 <= self.max_age_hours <= 8760:
            raise ConfigurationError('adblock max_age_hours must be between 0 and 8760')
        if self.cache_dir is not None and (not isinstance(self.cache_dir, str) or not self.cache_dir):
            raise ConfigurationError('adblock cache_dir must be a non-empty string')
        known = {x['id'] for x in filter_catalog()}
        if set(self.lists) - known:
            raise ConfigurationError('Unknown adblock list IDs; use filter_catalog()')
        for url in self.custom_urls:
            parsed = urlsplit(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ConfigurationError('Custom adblock subscriptions require HTTPS without URL credentials or fragments')
        if len(self.lists) + len(self.custom_urls) > 64:
            raise ConfigurationError('Select at most 64 adblock subscriptions')

    def to_dict(self) -> dict:
        return {key: list(value) if isinstance(value, tuple) else value
                for key, value in vars(self).items()}


def _atomic(path: Path, data: bytes) -> None:
    name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.rules-', delete=False) as stream:
            name = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if name is not None:
            name.unlink(missing_ok=True)


def _read_cached(root: Path, key: str) -> tuple[dict, bytes] | None:
    try:
        meta = json.loads((root / (key + '.json')).read_text(encoding='utf-8'))
        if not isinstance(meta, dict) or not math.isfinite(float(meta.get('checked_at', 0))):
            return None
        digest = meta['sha256']
        if not isinstance(digest, str) or len(digest) != 64 or any(x not in '0123456789abcdef' for x in digest):
            return None
        path = root / (digest + '.txt')
        if path.stat().st_size > MAX_LIST_BYTES:
            return None
        body = path.read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            return None
        body.decode('utf-8-sig')
        return meta, body
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        return None


def _validate_body(body: bytes) -> None:
    if not body or len(body) > MAX_LIST_BYTES or b'\0' in body:
        raise ValueError('empty, oversized or binary filter subscription')
    value = body.decode('utf-8-sig').lstrip().lower()
    if value.startswith(('<!doctype html', '<html', '{', '[')) and not value.startswith('[adblock'):
        raise ValueError('subscription returned a document instead of filter text')


def _subscription(root: Path, url: str, config: AdblockConfig) -> tuple[bytes, dict]:
    key = hashlib.sha256(url.encode()).hexdigest()
    cached = _read_cached(root, key)
    if cached:
        meta, body = cached
        fresh = 0 <= time.time() - float(meta.get('checked_at', 0)) < config.max_age_hours * 3600
        if config.offline or fresh:
            return body, {'sha256':meta['sha256'], 'cached':True, 'stale':not fresh}
    if config.offline:
        raise ConfigurationError('Adblock subscription is missing or corrupt in offline cache')
    headers = {'User-Agent':'YSbrowser-SDK filter-updater/1', 'Accept':'text/plain'}
    if cached:
        for header, field in (('If-None-Match', 'etag'), ('If-Modified-Since', 'modified')):
            if isinstance(meta.get(field), str):
                headers[header] = meta[field]
    try:
        try:
            with urlopen(Request(url, headers=headers), timeout=30) as response:
                if urlsplit(response.url).scheme != 'https':
                    raise ValueError('subscription redirected away from HTTPS')
                body = response.read(MAX_LIST_BYTES + 1)
                _validate_body(body)
                meta = {'sha256':hashlib.sha256(body).hexdigest(), 'checked_at':time.time(),
                        'etag':response.headers.get('ETag'), 'modified':response.headers.get('Last-Modified')}
                _atomic(root / (meta['sha256'] + '.txt'), body)
        except HTTPError as exc:
            if exc.code != 304 or not cached:
                raise
            meta, body = cached
            meta = dict(meta, checked_at=time.time())
        _atomic(root / (key + '.json'), json.dumps(meta).encode())
        return body, {'sha256':meta['sha256'], 'cached':False, 'stale':False}
    except (OSError, URLError, ValueError, UnicodeError):
        if cached and config.allow_stale:
            return cached[1], {'sha256':cached[0]['sha256'], 'cached':True, 'stale':True}
        # URLs can contain API credentials in query strings; don't echo them.
        raise ConfigurationError('Adblock subscription download failed; no usable cache') from None


def prepare_adblock(config: AdblockConfig) -> dict:
    """A complete, immutable text snapshot suitable for a local or remote CDP.

    Caller should use a worker thread in async programs. The cross-process lock
    is bounded by the SDK installer's lock semantics. Cache objects are shared,
    but the snapshot and browser state are per Context.
    """
    if not isinstance(config, AdblockConfig):
        raise ConfigurationError('adblock must be AdblockConfig')
    if config.mode == 'disabled':
        return {'mode':'disabled', 'ruleScope':config.rule_scope, 'cosmetic':config.rule_scope=='all' and config.cosmetic, 'scriptlets':config.rule_scope=='all' and config.scriptlets, 'lists':[], 'snapshot':''}
    catalog = {item['id']:item for item in filter_catalog()}
    selected = [catalog[key] for key in config.lists]
    selected += [{'id':'custom-' + hashlib.sha256(url.encode()).hexdigest()[:16],
                  'group':'optional', 'sources':[url]} for url in config.custom_urls]
    if not selected:
        raise ConfigurationError('Select at least one filter list or use disabled mode')
    root = Path(config.cache_dir or os.environ.get('YSBROWSER_ADBLOCK_CACHE') or
                (Path(os.environ.get('LOCALAPPDATA', Path.home() / '.cache')) / 'YSbrowser' / 'adblock'))
    root = root.resolve()
    if os.name == 'nt' and not str(root).startswith('\\\\?\\'):
        value = str(root)
        root = Path('\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value)
    root.mkdir(parents=True, exist_ok=True)
    lists, total, fetched = [], 0, {}
    with _lock(root):
        for item in selected:
            parts, states = [], []
            for url in item['sources']:
                if url not in fetched:
                    fetched[url] = _subscription(root, url, config)
                body, state = fetched[url]
                total += len(body)
                if total > MAX_SNAPSHOT_BYTES:
                    raise ConfigurationError('Selected adblock snapshot exceeds 48 MiB')
                parts.append(body.decode('utf-8-sig'))
                states.append(state)
            text = '\n'.join(parts)
            lists.append({'id':item['id'], 'group':item['group'], 'text':text,
                          'sha256':hashlib.sha256(text.encode()).hexdigest(),
                          'stale':any(s['stale'] for s in states)})
    snapshot = hashlib.sha256(json.dumps([(x['id'], x['group'], x['sha256']) for x in lists],
                                         separators=(',', ':')).encode()).hexdigest()
    return {'mode':config.mode, 'ruleScope':config.rule_scope, 'cosmetic':config.rule_scope=='all' and config.cosmetic, 'scriptlets':config.rule_scope=='all' and config.scriptlets, 'snapshot':snapshot, 'lists':lists}


async def prepare_adblock_async(config: AdblockConfig) -> dict:
    return await asyncio.to_thread(prepare_adblock, config)
