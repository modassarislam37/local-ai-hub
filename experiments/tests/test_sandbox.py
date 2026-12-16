"""Model-written code must not reach the network, write outside its folder or read private folders."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from experiments.bench.sandbox import run_tests

pytestmark = pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="macOS sandbox-exec required")


def test_correct_and_wrong_code():
    assert run_tests("def add(a, b):\n    return a + b", ["assert add(1, 2) == 3"])["passed"]
    assert not run_tests("def add(a, b):\n    return a - b", ["assert add(1, 2) == 3"])["passed"]


def test_no_network_no_writes_no_private_reads(tmp_path):
    net = "import urllib.request\ndef f():\n    return urllib.request.urlopen('https://example.com', timeout=5).status"
    assert not run_tests(net, ["assert f() == 200"])["passed"]
    target = tmp_path / "escaped.txt"
    assert not run_tests(f"def f():\n    open({str(target)!r}, 'w').write('x')\n    return 1", ["assert f() == 1"])["passed"]
    assert not target.exists()
    desktop = str(Path.home() / "Desktop")
    assert not run_tests(f"import os\ndef f():\n    return os.listdir({desktop!r})", ["assert f() is not None"])["passed"]


def test_timeout():
    assert run_tests("def f():\n    while True:\n        pass", ["assert f()"], timeout=3)["error"] == "timeout"
