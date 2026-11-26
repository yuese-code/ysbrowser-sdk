"""Opt-in page event collection and local diagnostic bundles."""
from __future__ import annotations

import asyncio
from collections import deque
import copy
import math
from pathlib import Path
import tempfile
import time

from ._async_runtime import acquire, complete
from .configuration import write_json
from .errors import ConfigurationError, SDKError
from .models import safe_url


class DiagnosticsMixin:
    def _init_diagnostics(self):
        self._diagnostic_lock = asyncio.Lock()
        self._diagnostic_attach_lock = asyncio.Lock()
        self._diagnostic_enabled = False
        self._diagnostic_messages = False
        self._diagnostic_events = deque(maxlen=100)
        self._diagnostic_pages = {}
        self._diagnostic_trace = False
        self._diagnostic_runtime = False
        self._diagnostic_sessions = {}
        self._diagnostic_attach_errors = deque(maxlen=100)
        self.raw.on('page', self._attach_diagnostic_page)

    def _record_page_event(self, page, kind, message=None, level=None):
        if not self._diagnostic_enabled:
            return
        event = {'kind': kind, 'at': time.time()*1000, 'origin': safe_url(page.url)}
        if level is not None:
            event['level'] = level
        if self._diagnostic_messages and message is not None:
            event['message'] = str(message)[:2000]
        self._diagnostic_events.append(event)

    async def _attach_diagnostic_page(self, page):
        async with self._diagnostic_attach_lock:
            await self._attach_diagnostic_page_unlocked(page)

    async def _attach_diagnostic_page_unlocked(self, page):
        if not self._diagnostic_enabled or page in self._diagnostic_pages or page.is_closed():
            return
        handlers = [
            ('crash', lambda *_: self._record_page_event(page, 'page_crash')),
            ('close', lambda *_: self._detach_diagnostic_page(page)),
        ]
        if not self._diagnostic_runtime:
            handlers.extend([
                ('console', lambda msg: self._record_page_event(page, 'console', msg.text if self._diagnostic_messages else None, msg.type)),
                ('pageerror', lambda error: self._record_page_event(page, 'page_error', error if self._diagnostic_messages else None)),
            ])
        self._diagnostic_pages[page] = handlers
        for event, handler in handlers:
            page.on(event, handler)
        if self._diagnostic_runtime:
            session = None
            try:
                session = await acquire(self.raw.new_cdp_session(page), lambda value: value.detach())
                session.on('Runtime.consoleAPICalled', lambda event: self._record_page_event(
                    page, 'console', ' '.join(str(arg.get('value', arg.get('description', arg.get('type', ''))))
                                              for arg in event.get('args', [])) if self._diagnostic_messages else None,
                    event.get('type', 'log')))
                session.on('Runtime.exceptionThrown', lambda event: self._record_page_event(
                    page, 'page_error', self._runtime_exception(event) if self._diagnostic_messages else None))
                await session.send('Runtime.enable')
                if not self._diagnostic_enabled or page.is_closed():
                    await session.detach()
                else:
                    self._diagnostic_sessions[page] = session
            except BaseException as exc:
                self._diagnostic_attach_errors.append({'origin': safe_url(page.url), 'error_type': type(exc).__name__})
                if session is not None:
                    try:
                        await complete(session.detach())
                    except Exception:
                        pass
                if not isinstance(exc, Exception):
                    raise

    def _runtime_exception(self, event):
        details = event.get('exceptionDetails', {})
        return details.get('exception', {}).get('description', details.get('text', 'Page exception'))

    def _detach_diagnostic_page(self, page):
        self._diagnostic_sessions.pop(page, None)
        for event, handler in self._diagnostic_pages.pop(page, []):
            page.remove_listener(event, handler)

    def _detach_diagnostics(self):
        self._diagnostic_enabled = False
        for page in list(self._diagnostic_pages):
            self._detach_diagnostic_page(page)

    async def start_diagnostics(self, *, include_messages: bool = False,
                                max_events: int = 100, trace: bool = False,
                                runtime_events: bool = True) -> None:
        """Begin bounded collection. trace=True records screenshots and DOM snapshots.

        Messages are excluded by default. Explicitly enabling them preserves
        page-provided text (up to 2000 characters per event) in saved bundles.
        """
        if type(include_messages) is not bool or type(trace) is not bool or type(runtime_events) is not bool or type(max_events) is not int or not 1 <= max_events <= 10000:
            raise ConfigurationError('Diagnostics flags must be boolean; max_events must be 1..10000')
        async with self._diagnostic_lock:
            self._ensure_open()
            if self._diagnostic_enabled:
                raise SDKError('DIAGNOSTICS_ACTIVE', 'diagnostics.start', 'Stop the current diagnostic collection before starting another')
            if trace:
                await acquire(self.raw.tracing.start(screenshots=True, snapshots=True, sources=False),
                              lambda _: self.raw.tracing.stop())
                self._diagnostic_trace = True
            self._diagnostic_events = deque(maxlen=max_events)
            self._diagnostic_messages = include_messages
            self._diagnostic_runtime = runtime_events
            self._diagnostic_attach_errors = deque(maxlen=100)
            self._diagnostic_enabled = True
            try:
                for page in self.raw.pages:
                    await self._attach_diagnostic_page(page)
            except BaseException:
                await complete(self._stop_diagnostics_unlocked())
                raise

    async def capture_diagnostics(self, directory: str | Path, *, page=None,
                                  screenshot: bool = True, full_page: bool = False,
                                  stop_trace: bool = True, max_pages: int = 5,
                                  timeout_ms: float = 5000) -> dict:
        """Create a unique local bundle and report partial failures without retrying actions.

        Trace must have been started beforehand by start_diagnostics(trace=True).
        This saves no storage_state, cookies, passwords, custom argv or HTML file.
        Screenshots/trace and explicitly included messages can contain page data.
        """
        if any(type(v) is not bool for v in (screenshot, full_page, stop_trace)) or type(max_pages) is not int or not 1 <= max_pages <= 100:
            raise ConfigurationError('Capture flags must be boolean; max_pages must be 1..100')
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, (float, int)) or not math.isfinite(timeout_ms) or timeout_ms <= 0:
            raise ConfigurationError('timeout_ms must be positive and finite')
        if page is not None and page.context is not self.raw:
            raise ConfigurationError('Diagnostic page must belong to this Context')
        async with self._diagnostic_lock:
            parent = Path(directory).resolve()
            parent.mkdir(parents=True, exist_ok=True)
            bundle = Path(tempfile.mkdtemp(prefix='ysdiagnostics-', dir=parent))
            report = {'schema_version': 1, 'created_at': time.time()*1000,
                      'directory': str(bundle), 'pages': [], 'errors': [], 'trace': None,
                      'messages_included': self._diagnostic_messages}
            try:
                report['context'] = await self.diagnostics()
            except Exception as exc:
                report['errors'].append({'stage': 'context', 'error_type': type(exc).__name__})
            pages = [page] if page is not None else list(self.raw.pages)
            report['pages_omitted'] = max(0, len(pages)-max_pages)
            for index, current in enumerate(pages[:max_pages]):
                entry = {'origin': safe_url(current.url), 'closed': current.is_closed(), 'screenshot': None}
                if screenshot:
                    if current.is_closed():
                        entry['screenshot_error'] = 'PageClosed'
                    else:
                        try:
                            file = bundle / f'page-{index+1}.png'
                            await current.screenshot(path=str(file), full_page=full_page, timeout=timeout_ms)
                            entry['screenshot'] = file.name
                        except Exception as exc:
                            entry['screenshot_error'] = type(exc).__name__
                report['pages'].append(entry)
            if stop_trace and self._diagnostic_trace:
                try:
                    await complete(self.raw.tracing.stop(path=str(bundle/'trace.zip')))
                    report['trace'] = 'trace.zip'
                except Exception as exc:
                    report['errors'].append({'stage': 'trace', 'error_type': type(exc).__name__})
                finally:
                    self._diagnostic_trace = False
            report['trace_still_recording'] = self._diagnostic_trace
            report['page_events'] = copy.deepcopy(list(self._diagnostic_events))
            report['runtime_events'] = self._diagnostic_runtime
            report['event_attachment_errors'] = copy.deepcopy(list(self._diagnostic_attach_errors))
            report['report_path'] = str(bundle/'report.json')
            write_json(bundle/'report.json', report)
            return report

    async def stop_diagnostics(self) -> None:
        """Detach collectors; discard any owned trace not already captured."""
        async with self._diagnostic_lock:
            await complete(self._stop_diagnostics_unlocked())

    async def _stop_diagnostics_unlocked(self):
        try:
            if self._diagnostic_trace and not self._closed:
                await complete(self.raw.tracing.stop())
        finally:
            self._diagnostic_trace = False
            await complete(self._stop_diagnostic_sessions())

    async def _stop_diagnostic_sessions(self):
        self._diagnostic_enabled = False
        async with self._diagnostic_attach_lock:
            for session in list(self._diagnostic_sessions.values()):
                try:
                    await session.detach()
                except Exception:
                    pass
            self._detach_diagnostics()
