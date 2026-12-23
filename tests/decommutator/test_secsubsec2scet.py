"""Tests of the conversion of spacecraft clock times to ephemeris times."""

from __future__ import annotations

import datetime
import math
from typing import TYPE_CHECKING

import numpy as np
import pytest
import spiceypy

from pyfaradaycup.decommutator._l0_to_l05 import _get_newest_kernel, _secsubsec2scet

if TYPE_CHECKING:
    from collections.abc import Generator

TICKS_PER_SECOND = 50000
"""The number of ticks of the PSP clock kernel in one second."""

NS_PER_TICK = 20_000

ATOL_NS = 256
"""
The times are float64 numbers of nanoseconds, and are multiples of 64 or
128 ns for the dates used here, so a difference of two of them can be off
by this much.
"""

# Records of SCLK01_COEFFICIENTS_96 in spp_sclk_2000.tsc, which are the clock
# ticks and the time (TDT, which is the same as TT)
CLOCK_RECORDS = [
    (13589166450000, "2018-08-12T15:23:15.029296"),
    (13607286350000, "2018-08-16T20:03:13.012315"),
    (15780755750000, "2020-01-01T22:53:00.777657"),
    (26399383700000, "2026-09-24T23:16:06.114491"),
    (26414265600000, "2026-09-28T09:56:44.176165"),
]


@pytest.fixture(autouse=True)
def _kernels() -> Generator[None]:
    """Load the leap second and clock kernels for each test."""
    kernels = [_get_newest_kernel(tls=True), _get_newest_kernel(sclk=True)]
    for kernel in kernels:
        spiceypy.furnsh(kernel)
    yield
    for kernel in kernels:
        spiceypy.unload(kernel)


def _tdb_ns(tdt: str) -> float:
    """
    Return the ephemeris time (TDB), in ns past J2000, for a time in TDT.

    This uses the formula and constants of the NAIF leap second kernel
    ``naif0012.tls``, as described in the NAIF "Time Required Reading"
    (https://naif.jpl.nasa.gov/pub/naif/toolkit_docs/C/req/time.html),
    rather than SPICE.
    """
    since_j2000 = datetime.datetime.fromisoformat(tdt).replace(
        tzinfo=datetime.UTC
    ) - datetime.datetime(2000, 1, 1, 12, tzinfo=datetime.UTC)
    microseconds = since_j2000 // datetime.timedelta(microseconds=1)
    mean_anomaly = 6.239996 + 1.99096871e-7 * (microseconds * 1e-6)
    eccentric_anomaly = mean_anomaly + 1.671e-2 * math.sin(mean_anomaly)
    return microseconds * 1000 + 1.657e-3 * math.sin(eccentric_anomaly) * 1e9


@pytest.mark.parametrize("spacecraft", [True, False])
@pytest.mark.parametrize(("ticks", "tdt"), CLOCK_RECORDS)
def test_known_times(ticks: int, tdt: str, *, spacecraft: bool) -> None:
    """Test whole seconds against the records in the clock kernel."""
    assert ticks % TICKS_PER_SECOND == 0
    (actual,) = _secsubsec2scet([ticks // TICKS_PER_SECOND], [0], spacecraft=spacecraft)
    np.testing.assert_allclose(actual, _tdb_ns(tdt), rtol=0, atol=ATOL_NS)


@pytest.mark.parametrize(
    ("subseconds_per_second", "spacecraft"), [(65536, False), (256, True)]
)
def test_subseconds_are_truncated(
    subseconds_per_second: int, *, spacecraft: bool
) -> None:
    """
    Test that the subseconds are truncated to ticks of 1/50000 s.

    This is the same as in the original code. A time can therefore be
    early by up to one tick.
    """
    second = CLOCK_RECORDS[-1][0] // TICKS_PER_SECOND
    subsec = np.unique(np.linspace(0, subseconds_per_second - 1, 300, dtype=int))
    times = _secsubsec2scet(
        [second] * subsec.size, subsec.tolist(), spacecraft=spacecraft
    )
    elapsed = np.array(times) - times[0]

    ticks = subsec * TICKS_PER_SECOND // subseconds_per_second
    np.testing.assert_allclose(elapsed, ticks * NS_PER_TICK, rtol=0, atol=2 * ATOL_NS)

    early = subsec / subseconds_per_second * 1e9 - elapsed
    assert early.min() >= -2 * ATOL_NS
    assert early.max() <= NS_PER_TICK + 2 * ATOL_NS
    # check that rounding to the nearest tick would not give the same times
    assert early.max() > NS_PER_TICK / 2 + 2 * ATOL_NS


def test_units_of_subseconds() -> None:
    """Test that the same time in both units of subseconds is converted the same."""
    second = CLOCK_RECORDS[-1][0] // TICKS_PER_SECOND
    subsec = list(range(256))
    seconds = [second] * len(subsec)
    spacecraft = _secsubsec2scet(seconds, subsec, spacecraft=True)
    assert spacecraft == _secsubsec2scet(seconds, [256 * i for i in subsec])


def test_no_times() -> None:
    """Test that no clock times give no ephemeris times."""
    assert _secsubsec2scet([], []) == []


def test_fallback_without_cyice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test ``spiceypy.scs2e`` fallback matches ``cyice.scs2e_v``."""
    second = CLOCK_RECORDS[-1][0] // TICKS_PER_SECOND
    subsec = [0, 128, 255]
    expected = _secsubsec2scet([second] * len(subsec), subsec, spacecraft=True)
    monkeypatch.setattr(spiceypy, "cyice", None, raising=False)
    actual = _secsubsec2scet([second] * len(subsec), subsec, spacecraft=True)
    assert actual == expected
    assert all(
        type(a) is float and type(b) is float
        for a, b in zip(actual, expected, strict=True)
    )


@pytest.mark.parametrize(("sec", "subsec"), [([1], []), ([], [1])])
def test_mismatched_lengths_raise(sec: list[int], subsec: list[int]) -> None:
    """Test mismatched input lengths raise ``ValueError``."""
    with pytest.raises(ValueError, match="zip"):
        _secsubsec2scet(sec, subsec)
