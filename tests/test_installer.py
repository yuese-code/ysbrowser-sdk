import hashlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
import zipfile

import py7zr
import pytest

from ysbrowser_sdk import installer
from ysbrowser_sdk.errors import ConfigurationError, SDKError


def zip_bytes(entries=None):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in (entries or {"Chrome-bin/" + installer._executable_name(): b"fake exe", "Chrome-bin/resources.pak": b"resources"}).items():
            archive.writestr(name, content)
    return data.getvalue()


@pytest.fixture
def server():
    state = {"data": zip_bytes(), "requests": 0, "status": 200, "extra_length": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"] += 1
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/archive")
                self.end_headers()
                return
            self.send_response(state["status"])
            self.send_header("Content-Length", str(len(state["data"]) + state["extra_length"]))
            self.end_headers()
            self.wfile.write(state["data"])

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{http.server_port}/archive", state
    finally:
        http.shutdown()
        http.server_close()
        thread.join()


def assert_clean(root):
    assert not list(root.glob(".download-*"))
    assert not list(root.glob(".manifest-*"))
    assert not list(root.rglob("*.archive"))


def mock_release(monkeypatch, server):
    url, state = server
    manifest = {"sdk": installer.__version__, "release": "test", "browsers": []}
    for target, name in (("windows", "chrome.7z"), ("linux", "YSbrowser.AppImage")):
        manifest["browsers"].append({"platform": target, "name": name,
            "url": f"{installer._RELEASE_BASE}/download/test/{name}",
            "sha256": hashlib.sha256(state["data"]).hexdigest()})
    original = installer.urlopen
    def handle(request, **kwargs):
        if request.full_url == installer._RELEASE_MANIFEST:
            response = io.BytesIO(json.dumps(manifest).encode())
            response.geturl = lambda: installer._RELEASE_MANIFEST
            return response
        target = "linux" if sys.platform.startswith("linux") else "windows"
        assert request.full_url == next(item["url"] for item in manifest["browsers"] if item["platform"] == target)
        return original(url, **kwargs)
    monkeypatch.setattr(installer, "urlopen", handle)
    return manifest


@pytest.mark.parametrize("failure", ["wrong_sdk", "missing_hash", "foreign_url", "duplicate_platform"])
def test_release_metadata_is_checked_before_download(failure, server, tmp_path, monkeypatch):
    monkeypatch.delenv("YSBROWSER_LINUX_BROWSER_URL", raising=False)
    manifest = mock_release(monkeypatch, server)
    target = "linux" if sys.platform.startswith("linux") else "windows"
    asset = next(item for item in manifest["browsers"] if item["platform"] == target)
    code = "BROWSER_RELEASE_INVALID"
    if failure == "wrong_sdk":
        manifest["sdk"] = "older"
        code = "BROWSER_RELEASE_MISMATCH"
    elif failure == "missing_hash":
        del asset["sha256"]
    elif failure == "foreign_url":
        asset["url"] = "https://example.test/fake.zip"
    else:
        manifest["browsers"].append(dict(asset))
    with pytest.raises(SDKError, match=code):
        installer.install_browser(directory=tmp_path)
    assert server[1]["requests"] == 0
    assert not (tmp_path / "installed.json").exists()


@pytest.mark.parametrize('entry', ['api', 'cli'])
def test_builtin_release_download_without_url(entry, server, tmp_path, monkeypatch, capsys):
    url, state = server
    monkeypatch.delenv('YSBROWSER_LINUX_BROWSER_URL', raising=False)
    mock_release(monkeypatch, server)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('YSBROWSER_BROWSERS_PATH', raising=False)
    if entry == 'cli':
        from ysbrowser_sdk.cli import main
        monkeypatch.setattr('sys.argv', ['ysbrowser-sdk', 'install', '--quiet'])
        main()
        path = Path(json.loads(capsys.readouterr().out)['executable_path'])
    else:
        path = installer.install_browser()
    assert path.read_bytes() == b'fake exe'
    assert installer.install_browser() == path and state['requests'] == 1
    assert_clean(tmp_path/'browsers')


def test_install_reuse_and_default_resolution(server, tmp_path, monkeypatch):
    url, state = server
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YSBROWSER_BROWSERS_PATH", raising=False)
    checksum = hashlib.sha256(state["data"]).hexdigest()
    path = installer.install_browser(url, sha256=checksum.upper())
    assert path.read_bytes() == b"fake exe"
    assert path.is_relative_to(tmp_path / "browsers")
    assert installer.install_browser(url, sha256=checksum) == path
    assert state["requests"] == 1
    assert installer.get_browser_path() == path
    from ysbrowser_sdk.sync_api import YSBrowser as Sync
    from ysbrowser_sdk.async_api import YSBrowser as Async
    assert Sync().executable_path == Async().executable_path == str(path)
    assert Sync(path).executable_path == str(path)
    manifest = json.loads((tmp_path / "browsers/installed.json").read_text())
    assert not Path(manifest["active"]).is_absolute()
    assert_clean(tmp_path / "browsers")


def test_environment_and_explicit_directory(server, tmp_path, monkeypatch):
    url, _ = server
    monkeypatch.setenv("YSBROWSER_BROWSERS_PATH", str(tmp_path / "env"))
    path = installer.install_browser(url)
    explicit = installer.install_browser(url, directory=tmp_path / "explicit")
    assert installer.get_browser_path() == path
    assert installer.get_browser_path(tmp_path / "explicit") == explicit


def test_redirect_and_real_7z(server, tmp_path):
    url, state = server
    archive = tmp_path / "source.7z"
    with py7zr.SevenZipFile(archive, "w") as output:
        output.writestr(b"seven zip executable", "nested/" + installer._executable_name())
    state["data"] = archive.read_bytes()
    root = tmp_path / "installed"
    path = installer.install_browser(url.replace("/archive", "/redirect"), directory=root)
    assert path.read_bytes() == b"seven zip executable"
    assert_clean(root)


@pytest.mark.parametrize("problem, code", [
    ("sha", "BROWSER_CHECKSUM_MISMATCH"), ("html", "BROWSER_ARCHIVE_INVALID"),
    ("missing", "BROWSER_ARCHIVE_INVALID"), ("ambiguous", "BROWSER_ARCHIVE_INVALID"),
    ("http", "BROWSER_DOWNLOAD_FAILED"), ("truncated", "BROWSER_DOWNLOAD_FAILED"),
])
def test_failed_upgrade_preserves_previous_and_cleans_temporary(server, tmp_path, problem, code):
    url, state = server
    previous = installer.install_browser(url, directory=tmp_path)
    before = (tmp_path / "installed.json").read_bytes()
    kwargs = {}
    if problem == "sha": kwargs["sha256"] = "0" * 64
    if problem == "html": state["data"] = b"<html>upstream error</html>"
    if problem == "missing": state["data"] = zip_bytes({"readme.txt": b"no browser"})
    if problem == "ambiguous": state["data"] = zip_bytes({"a/"+installer._executable_name(): b"one", "b/"+installer._executable_name(): b"two"})
    if problem == "http": state["status"] = 502
    if problem == "truncated": state["extra_length"] = 100
    with pytest.raises(SDKError) as caught:
        installer.install_browser(url + "?new", directory=tmp_path, **kwargs)
    assert caught.value.code == code
    assert installer.get_browser_path(tmp_path) == previous
    assert (tmp_path / "installed.json").read_bytes() == before
    assert_clean(tmp_path)


@pytest.mark.parametrize("name", ["../chrome.exe", "/chrome.exe", "C:/chrome.exe", "nested/../chrome.exe", "chrome.exe:stream", "CON.txt", "x./chrome.exe", "x /chrome.exe", "..\\chrome.exe"])
def test_unsafe_archive_paths_never_extract(server, tmp_path, name):
    url, state = server
    state["data"] = zip_bytes({name: b"unsafe"})
    with pytest.raises(SDKError, match="BROWSER_ARCHIVE_UNSAFE"):
        installer.install_browser(url, directory=tmp_path / "install")
    assert not (tmp_path / "chrome.exe").exists()
    assert_clean(tmp_path / "install")


def test_links_and_duplicate_windows_paths_rejected(server, tmp_path):
    url, state = server
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as output:
        link = zipfile.ZipInfo("chrome.exe")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        output.writestr(link, "../outside")
    state["data"] = archive.getvalue()
    with pytest.raises(SDKError, match="BROWSER_ARCHIVE_UNSAFE"):
        installer.install_browser(url, directory=tmp_path)
    state["data"] = zip_bytes({"chrome.exe": b"one", "CHROME.EXE": b"two"})
    with pytest.raises(SDKError, match="BROWSER_ARCHIVE_UNSAFE"):
        installer.install_browser(url, directory=tmp_path)
    assert_clean(tmp_path)


def test_cache_reactivation_and_missing_file_redownload(server, tmp_path):
    url, state = server
    first = installer.install_browser(url, directory=tmp_path)
    second = installer.install_browser(url + "?v2", directory=tmp_path)
    assert installer.get_browser_path(tmp_path) == second
    assert installer.install_browser(url, directory=tmp_path) == first
    first.unlink()
    replacement = installer.install_browser(url, directory=tmp_path)
    assert replacement != first and replacement.exists()
    assert state["requests"] == 3


def test_lock_released_and_manifest_activation_failure_rolls_back(server, tmp_path, monkeypatch):
    url, state = server
    original = installer.install_browser(url, directory=tmp_path)
    with installer._lock(tmp_path):
        with pytest.raises(SDKError, match="BROWSER_INSTALL_BUSY"):
            installer.install_browser(url, directory=tmp_path)
    assert installer.install_browser(url, directory=tmp_path) == original
    before = set(tmp_path.iterdir())
    def fail(*_): raise OSError("simulated failed manifest commit")
    monkeypatch.setattr(installer, "_save_manifest", fail)
    with pytest.raises(SDKError, match="BROWSER_INSTALL_FAILED"):
        installer.install_browser(url + "?new", directory=tmp_path)
    assert set(tmp_path.iterdir()) == before
    assert installer.get_browser_path(tmp_path) == original


@pytest.mark.parametrize("kwargs", [{"url": "file:///chrome.7z"}, {"url": "https://user:secret@example.com/x"}, {"timeout_s": 0}, {"timeout_s": float("nan")}, {"sha256": "bad"}])
def test_invalid_arguments(kwargs, tmp_path):
    with pytest.raises(ConfigurationError):
        installer.install_browser(**({"url": "https://example.com/browser.7z", "directory": tmp_path} | kwargs))
    assert not list(tmp_path.iterdir())


def test_cli_success_failure_and_missing_default(server, tmp_path, monkeypatch, capsys):
    from ysbrowser_sdk.cli import main
    url, _ = server
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YSBROWSER_BROWSERS_PATH", raising=False)
    with pytest.raises(SDKError, match="BROWSER_NOT_INSTALLED"):
        installer.get_browser_path()
    monkeypatch.setattr("sys.argv", ["ysbrowser-sdk", "install", "--url", url, "--quiet"])
    main()
    assert Path(json.loads(capsys.readouterr().out)["executable_path"]).is_file()
    monkeypatch.setattr("sys.argv", ["ysbrowser-sdk", "install", "--url", "bad"])
    with pytest.raises(SystemExit) as caught:
        main()
    assert caught.value.code == 1
    assert json.loads(capsys.readouterr().out)["code"] == "INVALID_CONFIG"


def test_linux_default_never_downloads_windows_archive(server, tmp_path, monkeypatch):
    monkeypatch.setattr(installer.sys, 'platform', 'linux')
    monkeypatch.delenv('YSBROWSER_LINUX_BROWSER_URL', raising=False)
    mock_release(monkeypatch, server)
    assert installer._default_release(1)[0].endswith('/YSbrowser.AppImage')
    assert server[1]['requests'] == 0


@pytest.mark.parametrize('platform,native,foreign', [('linux','chrome','chrome.exe'),('win32','chrome.exe','chrome')])
def test_installer_selects_only_native_executable(server, tmp_path, monkeypatch, platform, native, foreign):
    monkeypatch.setattr(installer.sys, 'platform', platform)
    url, state = server
    state['data'] = zip_bytes({'browser/'+foreign: b'foreign fixture'})
    with pytest.raises(SDKError, match='BROWSER_ARCHIVE_INVALID'):
        installer.install_browser(url, directory=tmp_path)
    state['data'] = zip_bytes({'browser/'+native: b'native fixture'})
    path = installer.install_browser(url, directory=tmp_path)
    assert path.name == native and installer.get_browser_path(tmp_path) == path
    if __import__('os').name != 'nt' and sys.platform.startswith('linux'):
        assert path.stat().st_mode & 0o111


def test_republished_url_uses_new_pinned_hash_without_reusing_old_browser(server, tmp_path, monkeypatch):
    url, state = server
    old_hash = hashlib.sha256(state["data"]).hexdigest()
    monkeypatch.setattr(installer, "_default_release", lambda timeout: (url, old_hash))
    old_path = installer.install_browser(directory=tmp_path)
    assert old_path.read_bytes() == b"fake exe"
    native = "chrome" if sys.platform.startswith("linux") else "chrome.exe"
    state["data"] = zip_bytes({"Chrome-bin/" + native: b"repaired browser"})
    new_hash = hashlib.sha256(state["data"]).hexdigest()
    monkeypatch.setattr(installer, "_default_release", lambda timeout: (url, new_hash))
    new_path = installer.install_browser(directory=tmp_path)
    assert new_path != old_path and new_path.read_bytes() == b"repaired browser"
    assert old_path.read_bytes() == b"fake exe"
    assert installer.get_browser_path(tmp_path) == new_path
    assert state["requests"] == 2
    assert installer.install_browser(directory=tmp_path) == new_path
    assert state["requests"] == 2

