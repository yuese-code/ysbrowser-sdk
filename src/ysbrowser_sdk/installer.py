"""Download and install a native Windows or Linux YSbrowser distribution."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.client import HTTPException
import json
import math
import os
import platform
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid
import zipfile

from .errors import ConfigurationError, SDKError
from ._version import __version__

_RELEASE_BASE = "https://github.com/yuese-code/YSbrowser/releases"
_RELEASE_MANIFEST = _RELEASE_BASE + "/latest/download/browser-release.json"
__all__ = ["install_browser", "get_browser_path"]
_MANIFEST = "installed.json"


def _directory(directory: str | Path | None) -> Path:
    return Path(directory if directory is not None else os.environ.get("YSBROWSER_BROWSERS_PATH", "./browsers")).expanduser().resolve()


def _error(code: str, message: str) -> SDKError:
    return SDKError(code, "browser.install", message)


def _manifest(root: Path) -> dict:
    path = root / _MANIFEST
    if not path.exists():
        return {"schema_version": 1, "installations": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1 or not isinstance(data.get("installations"), dict):
            raise ValueError()
        return data
    except (ValueError, AttributeError, OSError):
        raise _error("BROWSER_INSTALL_INVALID", "Cannot read installed.json; select another installation directory or restore its manifest") from None


def _installed_path(root: Path, relative: object) -> Path | None:
    if not isinstance(relative, str) or not relative:
        return None
    path = (root / relative).resolve()
    if path.is_relative_to(root) and path.name.lower() in _executable_names() and path.is_file():
        return path
    return None


def get_browser_path(directory: str | Path | None = None) -> Path:
    """Return the active installed executable. Never downloads or starts a browser."""
    root = _directory(directory)
    result = _installed_path(root, _manifest(root).get("active"))
    if result is None:
        raise _error("BROWSER_NOT_INSTALLED", "No installed browser found. Run: python -m ysbrowser_sdk install, or pass executable_path to YSBrowser")
    return result


@contextmanager
def _lock(root: Path):
    # OS locks are released when a process exits, including an interrupted installer.
    with (root / ".install.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise _error("BROWSER_INSTALL_BUSY", "Another installer is using this directory; retry after it finishes") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _save_manifest(root: Path, data: dict) -> None:
    name = root / (".manifest-" + uuid.uuid4().hex + ".tmp")
    try:
        name.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(name, root / _MANIFEST)
    finally:
        name.unlink(missing_ok=True)


def _check_member(name: str, seen: set[str]) -> None:
    # Validate before extraction, including Windows alternate streams/device names.
    normalized = name.replace("\\", "/").rstrip("/")
    parts = normalized.split("/")
    forbidden = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)', re.I)
    if (not normalized or PurePosixPath(normalized).is_absolute()
            or any(p in ("", ".", "..") or p[-1:] in (" ", ".")
                   or any(ord(c) < 32 or c in ':<>"|?*' for c in p)
                   or forbidden.match(p) for p in parts)):
        raise _error("BROWSER_ARCHIVE_UNSAFE", "Archive contains an unsafe path")
    key = normalized.casefold()
    if key in seen:
        raise _error("BROWSER_ARCHIVE_UNSAFE", "Archive contains duplicate paths")
    seen.add(key)


def _space(root: Path, size: int) -> None:
    if size < 0 or shutil.disk_usage(root).free < size + 64 * 1024 * 1024:
        raise _error("BROWSER_INSTALL_DISK_FULL", "Insufficient disk space to extract the browser")


def _extract(archive: Path, destination: Path) -> None:
    with archive.open("rb") as stream:
        header = stream.read(64)
    if header.startswith(b"\x7fELF"):
        if (not sys.platform.startswith("linux") or len(header) != 64
                or header[4:6] != b"\x02\x01" or header[8:11] != b"AI\x02"
                or int.from_bytes(header[18:20], "little") != 62
                or platform.machine().lower() not in ("x86_64", "amd64")):
            raise _error("BROWSER_ARCHIVE_INVALID", "Expected a Linux x86_64 type-2 AppImage on an x86_64 host")
        _space(destination, archive.stat().st_size)
        target = destination / "YSbrowser.AppImage"
        shutil.copyfile(archive, target)
        target.chmod(0o755)
        return  # Installation never executes downloaded code.
    seen: set[str] = set()
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as source:
            entries = source.infolist()
            for entry in entries:
                _check_member(entry.filename, seen)
                mode = entry.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
                    raise _error("BROWSER_ARCHIVE_UNSAFE", "Encrypted archives and special files are not supported")
            _space(destination, sum(e.file_size for e in entries))
            source.extractall(destination)
    else:
        import py7zr
        if not py7zr.is_7zfile(archive):
            raise _error("BROWSER_ARCHIVE_INVALID", "Expected a .7z/.zip archive or Linux x86_64 AppImage")
        with py7zr.SevenZipFile(archive, mode="r") as source:
            if source.needs_password():
                raise _error("BROWSER_ARCHIVE_UNSAFE", "Encrypted browser archives are not supported")
            entries = source.list()
            for entry in entries:
                _check_member(entry.filename, seen)
                if entry.is_symlink or not (entry.is_file or entry.is_directory):
                    raise _error("BROWSER_ARCHIVE_UNSAFE", "Archive links and special files are not supported")
            _space(destination, sum(e.uncompressed for e in entries))
            source.extractall(path=destination)
    # A release may put chrome.exe at the root or inside a directory.
    for path in destination.rglob("*"):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise _error("BROWSER_ARCHIVE_UNSAFE", "Extracted archive contains a link")


def _download(url: str, archive: Path, timeout_s: float, progress: bool) -> str:
    digest = hashlib.sha256()
    request = Request(url, headers={"User-Agent": f"ysbrowser-sdk/{__version__}", "Accept-Encoding": "identity"})
    with urlopen(request, timeout=timeout_s) as response, archive.open("wb") as output:
        if urlsplit(response.url).scheme not in ("http", "https") or response.status != 200:
            raise _error("BROWSER_DOWNLOAD_FAILED", "The server did not return a complete HTTP archive")
        expected = response.headers.get("Content-Length")
        expected = int(expected) if expected is not None else None
        received = 0
        last_report = 0.0
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
            received += len(chunk)
            if progress and time.monotonic() - last_report >= 5:
                total = f" / {expected / 1048576:.1f}" if expected else ""
                print(f"Downloading: {received / 1048576:.1f}{total} MiB", file=sys.stderr, flush=True)
                last_report = time.monotonic()
        if not received or (expected is not None and received != expected):
            raise _error("BROWSER_DOWNLOAD_FAILED", "The browser download was empty or incomplete")
    return digest.hexdigest()


def install_browser(url: str | None = None, *, directory: str | Path | None = None,
                    sha256: str | None = None, timeout_s: float = 60,
                    progress: bool = False) -> Path:
    """Install a native .7z/.zip or Linux AppImage; reuse a matching release.

    directory defaults to YSBROWSER_BROWSERS_PATH, otherwise ./browsers (working
    directory). timeout_s is the network socket timeout, not the total duration.
    Downloaded archives are deleted on completion or a handled failure.
    """
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ConfigurationError("timeout_s must be a finite positive number")
    if url is None:
        url, release_hash = _default_release(timeout_s)
        if release_hash is not None:
            if sha256 is not None and (not isinstance(sha256, str) or release_hash != sha256.lower()):
                raise ConfigurationError("sha256 conflicts with the published release checksum")
            sha256 = release_hash
    try:
        parsed = urlsplit(url)
        valid_url = parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password
    except (TypeError, ValueError):
        valid_url = False
    if not valid_url:
        raise ConfigurationError("url must be an HTTP(S) archive URL without embedded credentials")
    if sha256 is not None and (not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256)):
        raise ConfigurationError("sha256 must contain 64 hexadecimal characters")
    checksum = sha256.lower() if sha256 else None
    root = _directory(directory)
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    stage = "download"
    try:
        root.mkdir(parents=True, exist_ok=True)
        with _lock(root):
            manifest = _manifest(root)
            cached = manifest["installations"].get(key, {})
            if isinstance(cached, dict):
                path = _installed_path(root, cached.get("executable"))
                if path and (checksum is None or checksum == cached.get("sha256")):
                    manifest["active"] = cached["executable"]
                    _save_manifest(root, manifest)
                    return path
            # Same filesystem: extracted directory and manifest can be committed by rename.
            with tempfile.TemporaryDirectory(prefix=".download-", dir=root) as temporary:
                work = Path(temporary)
                archive = work / "browser.archive"
                actual_sha = _download(url, archive, timeout_s, progress)
                if checksum is not None and actual_sha != checksum:
                    raise _error("BROWSER_CHECKSUM_MISMATCH", "Downloaded archive does not match sha256")
                stage = "extract"
                extracted = work / "extracted"
                extracted.mkdir()
                if progress:
                    print("Extracting browser...", file=sys.stderr, flush=True)
                _extract(archive, extracted)
                candidates = [p for p in extracted.rglob("*") if p.is_file() and p.name.lower() in _executable_names()]
                if len(candidates) != 1:
                    raise _error("BROWSER_ARCHIVE_INVALID", "Archive must contain exactly one native browser executable for this platform")
                if sys.platform.startswith("linux"):
                    candidates[0].chmod(candidates[0].stat().st_mode | 0o111)
                relative = candidates[0].relative_to(extracted)
                stage = "activate"
                target = root / (key[:16] + "-" + uuid.uuid4().hex[:12])
                extracted.rename(target)
                try:
                    executable = (target / relative).relative_to(root).as_posix()
                    manifest["installations"][key] = {"executable": executable, "sha256": actual_sha}
                    manifest["active"] = executable
                    _save_manifest(root, manifest)
                except BaseException:
                    shutil.rmtree(target)
                    raise
                return target / relative
    except SDKError:
        raise
    except Exception as exc:
        code = {"download": "BROWSER_DOWNLOAD_FAILED", "extract": "BROWSER_EXTRACT_FAILED", "activate": "BROWSER_INSTALL_FAILED"}[stage]
        # Do not echo signed URLs, credentials or proxy configuration in errors.
        raise _error(code, f"Browser {stage} failed ({type(exc).__name__}); check network, archive format, directory permissions and free disk space") from None


def _executable_name() -> str:
    if sys.platform == "win32":
        return "chrome.exe"
    if sys.platform.startswith("linux"):
        return "chrome"
    raise ConfigurationError("YSbrowser supports Windows and Linux runtimes")


def _executable_names() -> tuple[str, ...]:
    name = _executable_name()
    return (name, "ysbrowser.appimage") if sys.platform.startswith("linux") else (name,)


def _default_release(timeout_s: float) -> tuple[str, str | None]:
    if sys.platform.startswith("linux"):
        override = os.environ.get("YSBROWSER_LINUX_BROWSER_URL")
        if override:
            return override, None
        target = "linux"
    elif sys.platform == "win32":
        target = "windows"
    else:
        raise ConfigurationError("YSbrowser supports Windows and Linux runtimes")
    if platform.machine().lower() not in ("amd64", "x86_64"):
        raise ConfigurationError("The published browser requires x86_64; use --url for another native build")

    request = Request(_RELEASE_MANIFEST, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout_s) as response:
            if urlsplit(response.geturl()).scheme != "https":
                raise ValueError("insecure release manifest redirect")
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("release manifest exceeds 64 KiB")
        manifest = json.loads(raw)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("sdk"), str):
            raise ValueError("missing SDK version")
        if manifest["sdk"] != __version__:
            raise _error("BROWSER_RELEASE_MISMATCH", f"Latest browser release does not target SDK {__version__}; supply a matching executable_path or archive URL")
        tag = manifest["release"]
        if not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", tag):
            raise ValueError("invalid release tag")
        asset, = (item for item in manifest["browsers"] if item["platform"] == target)
        name, url, digest = asset["name"], asset["url"], asset["sha256"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) or url != f"{_RELEASE_BASE}/download/{tag}/{name}":
            raise ValueError("invalid browser asset URL")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
            raise ValueError("invalid browser checksum")
        return url, digest.lower()
    except (ValueError, KeyError, TypeError) as exc:
        raise _error("BROWSER_RELEASE_INVALID", "The published browser release manifest is invalid") from exc
    except (OSError, HTTPException):
        raise _error("BROWSER_DOWNLOAD_FAILED", "Could not retrieve the official browser release manifest") from None
