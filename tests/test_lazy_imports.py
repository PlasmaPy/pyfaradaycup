"""Tests for lazy subpackage imports."""

from __future__ import annotations

import subprocess
import sys

import pytest

import pyfaradaycup


def test_l0_to_l05_does_not_import_l1_to_l2() -> None:
    """Test ``l0_to_l05`` does not import ``l1_to_l2`` or ``scipy.io``."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, pyfaradaycup.decommutator.main; "
                "assert 'pyfaradaycup.l1_to_l2' not in sys.modules; "
                "assert 'scipy.io' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", ["decommutator", "l05_to_l1", "l1_to_l2", "utils"])
def test_lazy_subpackage_attribute_and_dir(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test lazy subpackages work via attribute lookup and ``dir()``."""
    monkeypatch.delattr(pyfaradaycup, name, raising=False)
    assert name not in pyfaradaycup.__dict__
    assert name in dir(pyfaradaycup)
    module = getattr(pyfaradaycup, name)
    assert module.__name__ == f"pyfaradaycup.{name}"
    assert pyfaradaycup.__dict__[name] is module


def test_unknown_attribute_raises() -> None:
    """Test unknown attributes raise ``AttributeError``."""
    with pytest.raises(AttributeError, match="no attribute"):
        _ = pyfaradaycup.nonexistent_subpackage
