import hashlib
import os
import subprocess
import sys
import pytest
from ysbrowser_sdk import installer
from ysbrowser_sdk.errors import ConfigurationError, SDKError
from test_installer import server, assert_clean, mock_release

def appimage_bytes(machine=62):
    header=bytearray(64)
    header[:6]=b'\x7fELF\x02\x01'
    header[8:11]=b'AI\x02'
    header[18:20]=machine.to_bytes(2,'little')
    return bytes(header)+b'local protocol fixture, never executable'

def test_linux_default_appimage_download_install_and_cache(server,tmp_path,monkeypatch):
    monkeypatch.setattr(installer.sys,'platform','linux')
    monkeypatch.setattr(installer.platform,'machine',lambda:'x86_64')
    monkeypatch.delenv('YSBROWSER_LINUX_BROWSER_URL',raising=False)
    url,state=server;state['data']=appimage_bytes()
    mock_release(monkeypatch, server)
    monkeypatch.setattr(subprocess,'Popen',lambda *a,**kw:pytest.fail('Installer executed downloaded code'))
    installed=installer.install_browser(directory=tmp_path)
    assert installed.name=='YSbrowser.AppImage' and installed.read_bytes()==state['data']
    assert installer.get_browser_path(tmp_path)==installed
    assert installer.install_browser(directory=tmp_path)==installed and state['requests']==1
    if os.name!='nt':assert installed.stat().st_mode&0o111
    assert_clean(tmp_path)

@pytest.mark.parametrize('host,machine',[('linux',183),('win32',62)])
def test_reject_foreign_appimage(server,tmp_path,monkeypatch,host,machine):
    monkeypatch.setattr(installer.sys,'platform',host)
    url,state=server;state['data']=appimage_bytes(machine)
    with pytest.raises(SDKError,match='BROWSER_ARCHIVE_INVALID'):
        installer.install_browser(url,directory=tmp_path)
    assert not (tmp_path/'installed.json').exists()
    assert_clean(tmp_path)

def test_default_checksum_cannot_be_silently_omitted(server,tmp_path,monkeypatch):
    url,state=server
    monkeypatch.setattr(installer, '_default_release', lambda timeout: (url, '0'*64))
    with pytest.raises(SDKError,match='BROWSER_CHECKSUM_MISMATCH'):
        installer.install_browser(directory=tmp_path)
    assert not (tmp_path/'installed.json').exists()

def test_linux_override_and_unsupported_default_architecture(monkeypatch):
    monkeypatch.setattr(installer.sys,'platform','linux')
    monkeypatch.setattr(installer.platform,'machine',lambda:'aarch64')
    monkeypatch.delenv('YSBROWSER_LINUX_BROWSER_URL',raising=False)
    with pytest.raises(ConfigurationError,match='x86_64'):
        installer._default_release(1)
    monkeypatch.setenv('YSBROWSER_LINUX_BROWSER_URL','https://example.test/native.zip')
    assert installer._default_release(1)==('https://example.test/native.zip', None)
