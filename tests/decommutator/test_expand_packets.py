"""
Tests of how SPC science packets are expanded into one row per measurement.

`_cdf351_353_354` and `_cdf352` give each measurement its own time. A
mistake in them gives wrong times rather than an error, so they are
tested here with small dictionaries of made-up packet data, using
``nocdf=True`` so that no CDF file is needed.

The conversion from MET to ephemeris time is replaced with one that
returns whole seconds, so that these tests do not need the SPICE
kernels, and so that the times of the measurements can be checked in
units of the time between measurements.
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pytest

from pyfaradaycup.decommutator import _l0_to_l05
from pyfaradaycup.decommutator._l0_to_l05 import _cdf351_353_354, _cdf352

TICKS_PER_SECOND = 1171.875
"""SPC ticks per second, with 1024 ticks in each NY second."""

NS_PER_SECOND = 1e9

ATOL_STEPS = 1e-9
"""
Tolerance of the time of each measurement, in units of the time between
measurements. The times are float64 nanoseconds of about 1e11, which are
exact to about 1e-5 ns, much less than this tolerance of about 0.01 ns.
"""

MET = [100, 101, 102]
"""The MET of the packets, in seconds."""


@pytest.fixture(autouse=True)
def _whole_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Convert MET to nanoseconds without SPICE, ignoring the subseconds."""

    def secsubsec2scet(sec: list[int], _subsec: list[int]) -> list[float]:
        return [NS_PER_SECOND * s for s in sec]

    monkeypatch.setattr(_l0_to_l05, "_secsubsec2scet", secsubsec2scet)


def _steps(epoch: list[float], met: float, ticks_per_measurement: float) -> np.ndarray:
    """Return the times of measurements after ``met``, in measurements."""
    step_ns = NS_PER_SECOND * ticks_per_measurement / TICKS_PER_SECOND
    return (np.asarray(epoch) - NS_PER_SECOND * met) / step_ns


def _science_packets(
    apid: int,
    inttime: list[int],
    servtime: list[int],
    windows: list[list[int]],
    **extra: list[Any],
) -> dict[str, list]:
    """Return decoded packets of APID 0x351, 0x353, or 0x354."""
    npackets = len(inttime)
    length_var = {0x351: "A1S", 0x353: "ASIN", 0x354: "ARSS"}[apid]
    return {
        "CCSDS_ApID": [apid] * npackets,
        "CCSDS_MET": MET[:npackets],
        "SW_SPCSUBSEC": [0] * npackets,
        "SW_SPC_INTTIME": inttime,
        "SW_SPC_SERVTIME": servtime,
        "WINDOW": windows,
        length_var: [
            [10 * i + j for j in range(len(w))] for i, w in enumerate(windows)
        ],
        **extra,
    }


@pytest.mark.parametrize("apid", [0x353, 0x354])
def test_measurement_times(apid: int) -> None:
    """
    Test that measurements are spaced by IT + ST, and that values that
    appear once per packet are repeated for each measurement.
    """
    dat = _science_packets(apid, [6, 12], [2, 4], [[0, 1, 2], [5, 6]])
    result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    np.testing.assert_allclose(
        _steps(result["Epoch"][:3], MET[0], 8), [0, 1, 2], rtol=0, atol=ATOL_STEPS
    )
    np.testing.assert_allclose(
        _steps(result["Epoch"][3:], MET[1], 16), [0, 1], rtol=0, atol=ATOL_STEPS
    )
    length_var = "ASIN" if apid == 0x353 else "ARSS"  # ruff:ignore[PLR2004]
    assert list(result[length_var]) == [0, 1, 2, 10, 11]
    assert list(result["CCSDS_MET"]) == [100, 100, 100, 101, 101]
    assert list(result["WINDOW"]) == [0, 1, 2, 5, 6]


@pytest.mark.parametrize(
    ("nmeas", "expected"),
    [
        # Fewer measurements than the 128 expected for IT + ST = 8, so a
        # step is added at the retrace before the window number decreases
        (4, [0, 1, 3, 4]),
        # As many measurements as expected, which happens when the DAC
        # tables are not loaded, so no time is added at a retrace
        (128, list(range(128))),
    ],
)
def test_retrace(nmeas: int, expected: list[int]) -> None:
    """Test that a step is added at each retrace only for a partial NY second."""
    # The window number decreases once, after measurement 1 or 63
    windows = [[0, 1, 0, 1]] if nmeas == 4 else [[j % 64 for j in range(nmeas)]]  # ruff:ignore[PLR2004]
    dat = _science_packets(0x353, [6], [2], windows)
    result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    np.testing.assert_allclose(
        _steps(result["Epoch"], MET[0], 8), expected, rtol=0, atol=ATOL_STEPS
    )


def test_integration_time_not_power_of_2(caplog: pytest.LogCaptureFixture) -> None:
    """
    Test that IT + ST that is not a power of 2 is replaced with the
    power-on defaults (IT=6, ST=2), with one warning.

    The packets in the middle have the same IT and ST as a packet next to
    them, so they are kept. The last packet is always skipped, because the
    comparison with the packet after it raises `IndexError`.
    """
    dat = _science_packets(0x353, [5, 5, 5], [1, 1, 1], [[0, 1], [0, 1], [0, 1]])
    with caplog.at_level(logging.DEBUG, logger="pyfaradaycup"):
        result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    np.testing.assert_allclose(
        _steps(result["Epoch"], MET[0], 8),
        [0, 1, 1171.875 / 8, 1171.875 / 8 + 1],
        rtol=0,
        atol=ATOL_STEPS,
    )
    assert list(result["CCSDS_MET"]) == [100, 100, 101, 101]
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        (
            "2 APID 0x353 packets report an invalid IT+ST that is not a power of 2 "
            "(IT/ST: 5/1), so the FPGA should have used its defaults. Their times "
            "assume IT=6, ST=2; the CDF keeps the reported values."
        ),
        (
            "Skipped 1 APID 0x353 packets whose IT+ST was not a power of 2 and "
            "differed from the packets before and after"
        ),
    ]
    assert "Skipping APID 0x353 packet 2" in caplog.messages


def test_several_invalid_integration_times(caplog: pytest.LogCaptureFixture) -> None:
    """
    Test that one warning lists each IT and ST that was reported, and that
    the reported values are kept in the data.
    """
    dat = _science_packets(0x353, [5, 4, 6], [2, 2, 2], [[0, 1], [0, 1], [0, 1]])
    with caplog.at_level(logging.WARNING, logger="pyfaradaycup"):
        result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    assert list(result["SW_SPC_INTTIME"]) == [5, 5, 4, 4, 6, 6]
    assert list(result["SW_SPC_SERVTIME"]) == [2] * 6
    (message,) = caplog.messages
    assert message.startswith("2 APID 0x353 packets report an invalid IT+ST ")
    assert "(IT/ST: 4/2, 5/2)" in message


def test_integration_and_settling_times_of_zero(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Test that IT + ST of 0 is replaced with the power-on defaults, like
    other values that are not a power of 2.
    """
    dat = _science_packets(0x353, [0, 0, 6], [0, 0, 2], [[0, 1], [0, 1], [0, 1]])
    with caplog.at_level(logging.WARNING, logger="pyfaradaycup"):
        result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    np.testing.assert_allclose(
        _steps(result["Epoch"], MET[0], 8),
        [i * TICKS_PER_SECOND / 8 + j for i in range(3) for j in range(2)],
        rtol=0,
        atol=ATOL_STEPS,
    )
    assert list(result["SW_SPC_INTTIME"]) == [0, 0, 0, 0, 6, 6]
    (message,) = caplog.messages
    assert "(IT/ST: 0/0)" in message


def test_valid_integration_times(caplog: pytest.LogCaptureFixture) -> None:
    """Test that there is no warning if every IT + ST is a power of 2."""
    dat = _science_packets(0x353, [6, 6, 12], [2, 2, 4], [[0, 1], [0, 1], [0, 1]])
    with caplog.at_level(logging.WARNING, logger="pyfaradaycup"):
        _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert caplog.messages == []


@pytest.mark.parametrize(("bad_inttime", "bad_servtime"), [(5, 1), (0, 0)])
@pytest.mark.parametrize("bad", [0, 1])
def test_integration_time_differs_from_neighbors(
    bad: int, bad_inttime: int, bad_servtime: int
) -> None:
    """
    Test that a packet whose IT + ST is not a power of 2, and whose IT and
    ST both differ from those of the packets before and after it, is
    skipped.

    For the first packet, the packet before it is the last packet, since
    an index of -1 is the last element of a list.
    """
    inttime = [6, 6, 6]
    servtime = [2, 2, 2]
    inttime[bad] = bad_inttime
    servtime[bad] = bad_servtime
    dat = _science_packets(0x353, inttime, servtime, [[0, 1], [0, 1], [0, 1]])
    result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    kept = [MET[i] for i in range(3) if i != bad]
    assert list(result["CCSDS_MET"]) == [met for met in kept for _ in range(2)]


@pytest.mark.parametrize("retrace", [False, True])
def test_allgain_continues_previous_packet(*, retrace: bool) -> None:
    """
    Test AllGain (APID 0x351) packets that do not start a NY second.

    A packet with a nonzero ``SW_SPC_PKTNUM`` at the start of the data is
    dropped, since its time is not known. The times of a later packet with
    a nonzero ``SW_SPC_PKTNUM`` continue from the end of the packet before
    it, with an extra step if the window number decreases between them.
    """
    second = [0, 1] if retrace else [3, 4]
    dat = _science_packets(
        0x351,
        [6, 6, 6],
        [2, 2, 2],
        [[0, 1], [1, 2], second],
        SW_SPC_PKTNUM=[1, 0, 1],
    )
    result = _cdf351_353_354(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert result is not None
    assert list(result["CCSDS_MET"]) == [101, 101, 102, 102]
    expected = [0, 1, 3, 4] if retrace else [0, 1, 2, 3]
    np.testing.assert_allclose(
        _steps(result["Epoch"], MET[1], 8), expected, rtol=0, atol=ATOL_STEPS
    )


def _time_series_packets(collections: list[int], nmeas: int = 3) -> dict[str, list]:
    """Return decoded APID 0x352 packets with the given collections."""
    npackets = len(collections)
    return {
        "CCSDS_MET": MET[:npackets],
        "SW_SPCSUBSEC": [0] * npackets,
        "SPC_TIMESERCOLL": collections,
        "SPC_TIMESERTICK": [0] * npackets,
        **{
            f"G{k}_000": [
                [100 * i + 10 * k + j for j in range(nmeas)] for i in range(npackets)
            ]
            for k in range(4)
        },
    }


def test_time_series() -> None:
    """Test that APID 0x352 measurements are spaced by 1/32 of a tick."""
    result = _cdf352(None, _time_series_packets([1, 16]), nocdf=True)  # ty: ignore[invalid-argument-type]
    assert isinstance(result, dict)
    np.testing.assert_allclose(
        _steps(result["Epoch"][:3], MET[0], 1 / 32), [0, 1, 2], rtol=0, atol=ATOL_STEPS
    )
    np.testing.assert_allclose(
        _steps(result["Epoch"][3:], MET[1], 1 / 32), [0, 1, 2], rtol=0, atol=ATOL_STEPS
    )
    assert result["VAR0_NAME"] == ["A0"] * 3 + ["HV_DAC_IN"] * 3
    assert result["VAR3_NAME"] == ["A3"] * 3 + ["N12_Vmon"] * 3
    assert result["VAR0"] == [0, 1, 2, 100, 101, 102]
    assert result["VAR3"] == [30, 31, 32, 130, 131, 132]


def test_time_series_skips_unknown_collection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    Test that an APID 0x352 packet with an unknown collection is skipped
    and counted, without changing the packets around it.
    """
    dat = _time_series_packets([1, 3, 2])
    with caplog.at_level(logging.WARNING, logger="pyfaradaycup"):
        result = _cdf352(None, dat, nocdf=True)  # ty: ignore[invalid-argument-type]
    assert isinstance(result, dict)
    assert caplog.messages == [
        "Skipped 1 APID 0x352 packets that could not be processed"
    ]
    assert result["VAR0_NAME"] == ["A0"] * 3 + ["B0"] * 3
    assert result["VAR0"] == [0, 1, 2, 200, 201, 202]
    assert list(result["CCSDS_MET"]) == [100, 100, 100, 102, 102, 102]
    np.testing.assert_allclose(
        _steps(result["Epoch"][3:], MET[2], 1 / 32), [0, 1, 2], rtol=0, atol=ATOL_STEPS
    )
