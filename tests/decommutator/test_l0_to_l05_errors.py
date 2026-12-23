"""
Tests of how `l0_to_l05` handles errors and APIDs that it skips.

Most of these tests change one part of the conversion of the instrument
L0 file in ``_psp/`` with `pytest.MonkeyPatch`, so that no new data
files are needed.
"""

from __future__ import annotations

import importlib.metadata
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest
from spacepy import pycdf

from pyfaradaycup.decommutator import _l0_to_l05, ccsds_reader, l0_to_l05

if TYPE_CHECKING:
    from collections.abc import Callable

repo_root = Path(__file__).parent.parent.parent
l0file = (
    repo_root
    / "_psp"
    / "data"
    / "sci"
    / "sweap"
    / "raw"
    / "ssr"
    / "2026"
    / "215"
    / "0523462910_4_EA"
)


def _change_l0_data(
    monkeypatch: pytest.MonkeyPatch,
    apid: int,
    change: Callable[[dict[str, list]], object],
) -> None:
    """Change the decoded packets of one APID before they are converted."""

    def read_file(**kwargs: object) -> dict[int, dict[str, list]]:
        data = ccsds_reader._read_file(**kwargs)  # ty: ignore[invalid-argument-type]
        change(data[apid])
        return data

    monkeypatch.setattr(_l0_to_l05, "_read_file", read_file)


def test_l0_to_l05_no_l0file() -> None:
    """Test that an empty L0 file name raises ValueError."""
    with pytest.raises(ValueError, match="Please supply l0file"):
        l0_to_l05("")


@pytest.mark.parametrize(
    ("kernel", "message"),
    [
        ("tls", "Could not find leap second kernel"),
        ("sclk", "Could not find SCLK kernel"),
    ],
)
def test_l0_to_l05_kernel_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kernel: str, message: str
) -> None:
    """Test that a kernel that is not found raises RuntimeError before reading."""
    get_newest_kernel = _l0_to_l05._get_newest_kernel

    def newest_kernel(**kwargs: bool) -> str:
        return "" if kwargs.get(kernel) else get_newest_kernel(**kwargs)

    monkeypatch.setattr(_l0_to_l05, "_get_newest_kernel", newest_kernel)
    with pytest.raises(RuntimeError, match=message):
        l0_to_l05(l0file, l05dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_l0_to_l05_apid_with_no_packets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that an APID with no packets is skipped, and is not a failure."""

    def remove_packets(values: dict[str, list]) -> None:
        for name in values:
            values[name] = []

    _change_l0_data(monkeypatch, 0x351, remove_packets)
    with caplog.at_level(logging.INFO, logger="pyfaradaycup"):
        result = l0_to_l05(l0file, l05dir=tmp_path, apidreq=0x352)
    assert result.packet_counts[0x351] == 0
    assert "No packets found for APID 0x351" in caplog.messages
    assert result.succeeded
    assert set(result.cdf_files) == {0x352}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["APID352"]


def test_l0_to_l05_skeleton_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Test that an APID with no skeleton file is recorded as a failure,
    and the other APIDs are converted.
    """
    get_newest_skeleton = _l0_to_l05._get_newest_skeleton

    def newest_skeleton(apid: int) -> str | None:
        return None if apid == 0x352 else get_newest_skeleton(apid)  # ruff:ignore[PLR2004]

    monkeypatch.setattr(_l0_to_l05, "_get_newest_skeleton", newest_skeleton)
    result = l0_to_l05(l0file, l05dir=tmp_path)
    assert result.failures == {0x352: "Could not find skeleton file"}
    assert set(result.cdf_files) == {0x351, 0x353, 0x354, 0x35E, 0x35F}
    assert set(result.skeletons) == set(result.cdf_files)


def test_l0_to_l05_existence_cannot_be_checked(tmp_path: Path) -> None:
    """
    Test that an error other than OSError while checking whether the L0.5
    CDF file exists raises RuntimeError.
    """
    with pytest.raises(RuntimeError, match="Could not check existence"):
        l0_to_l05(l0file, l05dir=tmp_path / "null\0byte", apidreq=0x352)


def _fill_value(path: Path, name: str) -> tuple[np.ndarray, object]:
    """Return the values and the fill value of a variable in a CDF file."""
    with pycdf.CDF(str(path)) as cdf:
        return cdf[name][...], cdf[name].attrs["FILLVAL"]


def test_housekeeping_variable_not_in_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Test that a housekeeping variable in the CDF skeleton that is not in
    the data is filled with its fill value.
    """
    _change_l0_data(monkeypatch, 0x35E, lambda values: values.pop("SPC_FAWINWIDTH"))
    result = l0_to_l05(l0file, l05dir=tmp_path, apidreq=0x35E)
    assert result.succeeded
    values, fillval = _fill_value(result.cdf_files[0x35E], "SPC_FAWINWIDTH")
    assert len(values) == result.packet_counts[0x35E]
    assert np.all(values == fillval)


def _not_numbers(values: dict[str, list], name: str) -> None:
    """Replace the values of a variable with strings that are not numbers."""
    values[name] = ["not a number"] * len(values[name])


@pytest.mark.parametrize(
    ("apid", "name"), [(0x35E, "SPC_FAWINWIDTH"), (0x353, "AGAIN")]
)
def test_variable_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apid: int, name: str
) -> None:
    """
    Test that a variable that cannot be written to the CDF is recorded as
    a failure for housekeeping and science APIDs.
    """
    _change_l0_data(monkeypatch, apid, lambda values: _not_numbers(values, name))
    result = l0_to_l05(l0file, l05dir=tmp_path, apidreq=apid)
    assert f"Could not write variable {name!r} to the CDF" in result.failures[apid]
    assert result.cdf_files == {}


def test_science_variable_not_in_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Test that a science variable in the CDF skeleton that is not in the
    data is recorded as a failure.
    """
    _change_l0_data(monkeypatch, 0x353, lambda values: values.pop("ACOS"))
    result = l0_to_l05(l0file, l05dir=tmp_path, apidreq=0x353)
    assert (
        "The CDF skeleton has variable 'ACOS', but the L0 data does not"
        in result.failures[0x353]
    )
    assert result.cdf_files == {}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda values: values.pop("SPC_ELECMODE"),
            "The CDF skeleton has variable 'SPC_ELECMODE', but the L0 data does not",
        ),
        (
            lambda values: _not_numbers(values, "SPC_ELECMODE"),
            "Could not write variable 'SPC_ELECMODE' to the CDF",
        ),
    ],
)
def test_time_series_variable_only_warns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    change: Callable[[dict[str, list]], object],
    message: str,
) -> None:
    """
    Test that, unlike for other APIDs, a time series (APID 0x352) variable
    that is missing from the data or cannot be written is only logged as a
    warning, and the CDF file is written without it.
    """
    _change_l0_data(monkeypatch, 0x352, change)
    with caplog.at_level(logging.WARNING, logger="pyfaradaycup"):
        result = l0_to_l05(l0file, l05dir=tmp_path, apidreq=0x352)
    assert result.succeeded
    assert any(m.startswith(message) for m in caplog.messages)
    with pycdf.CDF(str(result.cdf_files[0x352])) as cdf:
        assert len(cdf["SPC_ELECMODE"]) == 0
        assert len(cdf["Epoch"]) > 0


def test_software_versions_package_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that the version of a package that is not installed is unknown."""
    version = importlib.metadata.version

    def package_version(package: str) -> str:
        if package == "spiceypy":
            raise importlib.metadata.PackageNotFoundError(package)
        return version(package)

    _l0_to_l05._software_versions.cache_clear()
    monkeypatch.setattr(importlib.metadata, "version", package_version)
    try:
        versions = _l0_to_l05._software_versions()
        assert versions["spiceypy"] == "unknown"
        assert versions["numpy"] == version("numpy")
    finally:
        _l0_to_l05._software_versions.cache_clear()


def test_software_versions_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that ``_software_versions`` is cached."""
    calls = 0
    version = importlib.metadata.version

    def counting_version(package: str) -> str:
        nonlocal calls
        calls += 1
        return version(package)

    _l0_to_l05._software_versions.cache_clear()
    monkeypatch.setattr(importlib.metadata, "version", counting_version)
    try:
        first = _l0_to_l05._software_versions()
        first_calls = calls
        second = _l0_to_l05._software_versions()
        assert second is first
        assert calls == first_calls
    finally:
        _l0_to_l05._software_versions.cache_clear()
