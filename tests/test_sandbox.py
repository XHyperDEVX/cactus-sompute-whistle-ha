"""Install seccomp only in a disposable child process."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="Linux seccomp required")
def test_python_native_and_child_sockets_are_denied():
    source = r'''
import ctypes
import errno
import os
import socket
import subprocess
import sys
from whistle_server.sandbox import deny_network

deny_network()
assert os.environ["CACTUS_TELEMETRY"] == "0"
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family, socket.SOCK_STREAM)
    except OSError as exc:
        assert exc.errno == errno.EPERM
    else:
        raise AssertionError("Python socket creation allowed")
libc = ctypes.CDLL(None, use_errno=True)
assert libc.socket(2, 1, 0) == -1
assert ctypes.get_errno() == errno.EPERM
subprocess.run([sys.executable, "-c", "import socket,errno\ntry: socket.socket()\nexcept OSError as e: assert e.errno == errno.EPERM\nelse: raise AssertionError('child escaped')"], check=True)
print("network-denied")
'''
    env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "cactus_whistle")}
    result = subprocess.run(
        [sys.executable, "-c", source], env=env, capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr
    assert "network-denied" in result.stdout
