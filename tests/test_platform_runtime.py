import sys
import pytest
from ysbrowser_sdk import __version__, runtime
from ysbrowser_sdk.errors import ConfigurationError
from ysbrowser_sdk.sync_api import YSBrowser as SyncBrowser
from ysbrowser_sdk.async_api import YSBrowser as AsyncBrowser

@pytest.mark.parametrize('platform,expected,allowed',[
 ('win32','warp',('warp','swiftshader')),
 ('linux','llvmpipe',('llvmpipe','native','software','swiftshader')),
])
def test_same_sdk_selects_native_host_backends(monkeypatch,tmp_path,platform,expected,allowed):
 monkeypatch.setattr(runtime.sys,'platform',platform)
 executable=tmp_path/'browser';executable.write_bytes(b'local constructor fixture')
 assert runtime.default_gpu_backend()==expected and runtime.supported_gpu_backends()==allowed
 for cls in [SyncBrowser,AsyncBrowser]:
  assert cls(executable).server_gpu_backend==expected
  for backend in allowed:assert cls(executable,server_gpu_backend=backend).server_gpu_backend==backend
  for backend in set(['warp','native','software','llvmpipe','unknown'])-set(allowed):
   with pytest.raises(ConfigurationError):cls(executable,server_gpu_backend=backend)

def test_runtime_reports_installed_sdk_version_and_actual_platform():
 info=runtime.runtime_info();assert info['sdk_version']==__version__=='0.11.17'
 assert info['validated_platform']==('Windows' if sys.platform=='win32' else 'Linux')

def test_unsupported_platform_is_explicit(monkeypatch):
 monkeypatch.setattr(runtime.sys,'platform','unsupported-fixture')
 with pytest.raises(ConfigurationError):runtime.default_gpu_backend()

