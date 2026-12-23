"""Tests of finding invalid packets and corrupted regions in L0 files."""

from __future__ import annotations

import collections
import gzip
import json
import logging
import struct
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from ccsdspy import utils

from pyfaradaycup.decommutator import Finding, Severity, l0_to_l05, validate_l0
from pyfaradaycup.decommutator._validation import _CODES

if TYPE_CHECKING:
    from collections.abc import Callable

_PSP = Path(__file__).parent.parent.parent / "_psp"
_SSR_DIR = _PSP / "data" / "sci" / "sweap" / "raw" / "ssr" / "2026" / "215"
_SC_L0_FILE = (
    _PSP
    / "moc_data_products"
    / "level_zero_telemetry"
    / "2026"
    / "215"
    / "hsk_spp_2026215_01.ptp.gz"
)

# The number of bytes in SPC housekeeping packets with APID 0x35E
_LENGTH_35E = 56


def _packet(apid: int, length: int, *, group_flags: int = 3) -> bytes:
    """Make a packet of zeros, where ``length`` includes the 6-byte header."""
    header = struct.pack(">HHH", 0x0800 | apid, group_flags << 14, length - 7)
    return header + bytes(length - 6)


def _wrap(packet: bytes, *, group_flags: int = 3) -> bytes:
    """Put a packet in a SWEM wrapper packet, which has a 12-byte header."""
    header = _packet(0x34D, 12 + len(packet), group_flags=group_flags)[:12]
    return header + packet


def _science_packet(apid: int, length: int, integration: int, settling: int) -> bytes:
    """Make an SPC science packet with integration and settling times."""
    packet = _packet(apid, length)
    return packet[:12] + (settling << 10 | integration).to_bytes(2) + packet[14:]


_GOOD = _wrap(_packet(0x35E, _LENGTH_35E))


def _validate(tmp_path: Path, contents: bytes) -> tuple[Finding, ...]:
    """Return the problems found in an instrument L0 file."""
    # A name without a time, so that it is not compared with the packets
    path = tmp_path / "l0_file"
    path.write_bytes(contents)
    return validate_l0(path).findings


def _without_info(findings: tuple[Finding, ...]) -> list[Finding]:
    """Leave out what is common in good files, like gaps in sequence counts."""
    return [finding for finding in findings if finding.severity != Severity.INFO]


def _set_header_bits(packet: bytes, header_bits: int) -> bytes:
    """Replace the version, type, and secondary header flag of a packet."""
    return bytes([header_bits << 3 | packet[0] & 0b111]) + packet[1:]


# A mission elapsed time in 2026
_MET = 523462907


def _set_met(packet: bytes, met: int) -> bytes:
    """Replace the mission elapsed time of a packet."""
    return packet[:6] + met.to_bytes(4) + packet[10:]


@pytest.mark.parametrize(
    "name",
    ["0523462904_2_EA", "0523462907_3_EA", "0523462910_4_EA", "0523462913_7_EA"],
)
def test_real_file(name: str) -> None:
    """Test that L0 files made in production have no problems."""
    result = validate_l0(_SSR_DIR / name)
    # Gaps in sequence counts are common in good files
    assert {finding.severity for finding in result.findings} <= {Severity.INFO}
    assert not result.has_errors
    assert result.size == (_SSR_DIR / name).stat().st_size


@pytest.mark.parametrize("name", ["0523462904_2_EA", "0523462910_4_EA"])
def test_packets_match_ccsdspy(name: str) -> None:
    """
    Test that the packets are the same as those found by ccsdspy.

    ccsdspy does not look inside of wrapper packets, so only the number
    of packets with APIDs that are never in wrapper packets is compared,
    and those of the wrapper packets themselves.
    """
    path = _SSR_DIR / name
    expected = collections.Counter(
        utils.get_packet_apid(packet[:6]) for packet in utils.iter_packet_bytes(path)
    )
    counts = validate_l0(path).packet_counts
    assert expected
    assert {apid: counts.get(apid) for apid in expected} == expected


def test_real_spacecraft_file() -> None:
    """Test that a spacecraft L0 file made in production has no problems."""
    result = validate_l0(_SC_L0_FILE, spacecraft=True, ptp=True, gzip=True)
    assert {finding.severity for finding in result.findings} <= {Severity.INFO}
    assert result.packet_counts[0x257] > 0


# In each case, one fault has to give exactly one finding. The second
# packet starts at byte 68, and the packet in it at byte 80.
_BAD_PACKET = _packet(0x341, 30)
_FILLER = bytes(range(1, 6))


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        pytest.param(b"", ("F002", 0, 0, None, ()), id="F002"),
        pytest.param(
            b"not an L0 file" * 100, ("F003", 0, 1400, None, ("H110",)), id="F003"
        ),
        pytest.param(bytes(100), ("F003", 0, 100, None, ("F005",)), id="F003 zeros"),
        pytest.param(
            _GOOD * 2 + _GOOD[:3], ("F004", 136, 139, None, ()), id="F004 header"
        ),
        pytest.param(
            _GOOD * 2 + _GOOD[:40], ("F004", 136, 176, 0x34D, ()), id="F004 packet"
        ),
        pytest.param(
            _packet(0x341, 30)[:-1] + b"\x01" + bytes(100) + _GOOD * 3,
            ("F005", 30, 130, None, ()),
            id="F005",
        ),
        pytest.param(
            _GOOD + _wrap(bytes(20)) + _GOOD,
            ("F005", 80, 100, 0x34D, ()),
            id="F005 in wrapper",
        ),
        pytest.param(
            # The length in the header of the wrapper packet is too long
            _GOOD + _packet(0x34D, 73)[:12] + _GOOD[12:] + _GOOD * 3,
            # by 5 bytes, but the packet in it can still be read
            ("F006", 68, 80, None, ("L302", "H101", "H102", "A201")),
            id="F006",
        ),
        pytest.param(
            # Nothing about the packet itself shows that its length is wrong
            _GOOD + _packet(0x341, 35)[:30] + _GOOD * 3,
            ("F006", 68, 98, None, ("H101", "H102", "A201")),
            id="F006 no other sign of wrong length",
        ),
        pytest.param(
            _GOOD + _packet(0x341, 60000)[:30] + _GOOD * 3,
            ("F006", 68, 98, 0x341, ()),
            id="F006 length past end of file",
        ),
        pytest.param(
            _GOOD + _set_header_bits(_BAD_PACKET, 0b00101) + _GOOD,
            ("H101", 68, 98, None, ()),
            id="H101",
        ),
        pytest.param(
            _GOOD + _set_header_bits(_BAD_PACKET, 0b00011) + _GOOD,
            ("H102", 68, 98, None, ()),
            id="H102",
        ),
        pytest.param(
            _GOOD + _set_header_bits(_BAD_PACKET, 0b00000) + _GOOD,
            ("H103", 68, 98, None, ()),
            id="H103",
        ),
        pytest.param(
            _GOOD + _wrap(_set_header_bits(_packet(0x360, 40), 0b00000)) + _GOOD,
            ("H103", 80, 120, 0x34D, ()),
            id="H103 in wrapper",
        ),
        pytest.param(
            _GOOD + _wrap(bytes(20), group_flags=2) + _GOOD,
            ("H104", 68, 100, 0x34D, ()),
            id="H104 no start",
        ),
        pytest.param(
            _wrap(_packet(0x360, 100)[:56], group_flags=1) + _GOOD,
            ("H104", 68, 136, 0x34D, ()),
            id="H104 no end",
        ),
        pytest.param(
            _GOOD + _set_header_bits(_BAD_PACKET, 0b11110) + _GOOD,
            ("H110", 68, 98, None, ("H101", "H102", "H103")),
            id="H110",
        ),
        pytest.param(
            _GOOD + _set_header_bits(_BAD_PACKET, 0b00101) + _FILLER + _GOOD * 3,
            ("H110", 68, 103, None, ("H101",)),
            id="H110 invalid length",
        ),
        pytest.param(
            _GOOD + _wrap(_packet(0x355, 40) + bytes(4)) + _GOOD,
            ("H110", 80, 124, None, ("A201", "L302")),
            id="H110 in wrapper",
        ),
        pytest.param(
            _GOOD + _packet(0x355, 20) + _GOOD, ("A201", 68, 88, 0x355, ()), id="A201"
        ),
        pytest.param(
            _GOOD + _wrap(_packet(0x355, 20)) + _GOOD,
            ("A201", 80, 100, 0x355, ()),
            id="A201 in wrapper",
        ),
        pytest.param(
            _GOOD + _packet(0x081, 54) + _GOOD, ("A202", 68, 122, 0x081, ()), id="A202"
        ),
        pytest.param(
            _GOOD + _packet(0x341, 30)[:4] + b"\x00\x00\x01" + _GOOD,
            ("L301", 68, 75, 0x341, ()),
            id="L301",
        ),
        pytest.param(
            _GOOD + _wrap(b"\x00\x00") + _GOOD,
            ("L301", 68, 82, 0x34D, ()),
            id="L301 wrapper",
        ),
        pytest.param(
            _GOOD + _wrap(_packet(0x360, 40) + bytes(4)) + _GOOD,
            ("L302", 80, 124, 0x360, ()),
            id="L302",
        ),
        pytest.param(
            _GOOD + _wrap(_packet(0x35E, 60)) + _GOOD,
            ("L304", 80, 140, 0x35E, ()),
            id="L304",
        ),
    ],
)
def test_one_finding(
    tmp_path: Path,
    contents: bytes,
    expected: tuple[str, int, int, int | None, tuple[str, ...]],
) -> None:
    """Test that each fault is reported once, with the most likely cause."""
    (finding,) = _validate(tmp_path, contents)
    assert (
        finding.code,
        finding.start,
        finding.end,
        finding.apid,
        finding.symptoms,
    ) == expected
    assert finding.message


@pytest.mark.parametrize("use_gzip", [True, False])
def test_unreadable_file(tmp_path: Path, *, use_gzip: bool) -> None:
    """Test that a file that is missing or not gzipped gives a finding."""
    path = tmp_path / "0000000000_0_EA"
    if use_gzip:
        path.write_bytes(_GOOD)
    result = validate_l0(path, gzip=use_gzip)
    assert [finding.code for finding in result.findings] == ["F001"]
    assert result.has_errors


def test_packets_kept_after_wrong_length(tmp_path: Path) -> None:
    """Test that a length that is too long does not hide the packets after it."""
    path = tmp_path / "0000000000_0_EA"
    path.write_bytes(_GOOD + _packet(0x34D, 73)[:12] + _GOOD[12:] + _GOOD * 3)
    result = validate_l0(path)
    assert result.packet_counts[0x35E] == 5  # ruff:ignore[PLR2004]


def test_checking_resumes(tmp_path: Path) -> None:
    """Test that problems are still found after a region that was skipped."""
    contents = _GOOD + _FILLER * 4 + _GOOD * 3 + _packet(0x355, 20) + _GOOD
    assert [f.code for f in _validate(tmp_path, contents)] == ["H110", "A201"]


def test_two_packets_with_same_problem(tmp_path: Path) -> None:
    """Test that each packet with an unknown APID is reported."""
    findings = _validate(tmp_path, _GOOD + _packet(0x355, 20) * 2 + _GOOD)
    assert [(f.code, f.start) for f in findings] == [("A201", 68), ("A201", 88)]


def test_met_around_region(tmp_path: Path) -> None:
    """Test that the times of the packets around a region of zeros are given."""
    before, after = (_set_met(_GOOD, _MET + s) for s in (0, 1000))
    (finding,) = _validate(tmp_path, before + bytes(500) + after * 3)
    assert (finding.met_before, finding.met_after) == (_MET, _MET + 1000)

    (finding,) = _validate(tmp_path, before + bytes(500))
    assert (finding.met_before, finding.met_after) == (_MET, None)


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        pytest.param(_packet(0x355, 20), "A201", id="A201"),
        pytest.param(_set_header_bits(_packet(0x341, 30), 0), "H103", id="H103"),
        pytest.param(_packet(0x341, 9), "L301", id="L301"),
        pytest.param(_wrap(_packet(0x35E, 56) + b"\x01"), "L302", id="L302"),
        pytest.param(_wrap(_packet(0x35E, 57)), "L304", id="L304"),
        pytest.param(_wrap(bytes(56)), "F005", id="F005 in wrapper"),
        pytest.param(_wrap(b"\xff" * 56), "H110", id="H110 in wrapper"),
        pytest.param(_set_met(_packet(0x341, 30), 5), "T501", id="T501"),
    ],
)
def test_met_around_packet(tmp_path: Path, bad: bytes, code: str) -> None:
    """Test that the times around a packet with a problem are given."""
    before, after = (_set_met(_GOOD, _MET + s) for s in (0, 1000))
    findings = _validate(tmp_path, before + bad + after)
    (finding,) = (finding for finding in findings if finding.code == code)
    assert (finding.met_before, finding.met_after) == (_MET, _MET + 1000)

    # There are no times before the first packet or after the last one
    finding = _validate(tmp_path, bad + after)[0]
    assert (finding.met_before, finding.met_after) == (None, _MET + 1000)
    finding = _validate(tmp_path, before + bad)[-1]
    assert (finding.met_before, finding.met_after) == (_MET, None)


@pytest.mark.parametrize(
    ("apid", "length"), [(0x351, 116), (0x352, 36), (0x353, 32), (0x354, 40)]
)
@pytest.mark.parametrize(
    ("integration", "settling", "is_valid"),
    [
        (6, 2, True),
        (249, 7, True),
        (1023, 1, True),
        (0, 0, False),
        (5, 2, False),
        (2, 6, True),
        (1023, 63, False),
    ],
)
def test_integration_and_settling_times(  # ruff:ignore[PLR0913]
    tmp_path: Path,
    apid: int,
    length: int,
    integration: int,
    settling: int,
    *,
    is_valid: bool,
) -> None:
    """Test that IT+ST has to be a power of 2 in SPC science packets."""
    packet = _science_packet(apid, length, integration, settling)
    findings = _validate(tmp_path, _GOOD + _wrap(packet) + _GOOD)
    if is_valid:
        assert findings == ()
        return
    (finding,) = findings
    assert (finding.code, finding.apid) == ("C601", apid)
    assert finding.severity == Severity.WARNING
    assert (finding.start, finding.end) == (80, 80 + length)
    assert finding.message == f"IT={integration}, ST={settling}"


def test_timing_not_checked_with_wrong_length(tmp_path: Path) -> None:
    """Test that a packet with a wrong length does not also give C601."""
    packet = _science_packet(0x353, 36, 5, 2)
    findings = _validate(tmp_path, _GOOD + _wrap(packet) + _GOOD)
    assert [finding.code for finding in findings] == ["L304"]


def test_timing_in_split_packet(tmp_path: Path) -> None:
    """Test the first part of a split packet, which can end before IT and ST."""
    packet = _science_packet(0x353, 32, 5, 2)
    for length, codes in ((13, []), (14, ["C601"])):
        first = _wrap(packet[:length], group_flags=1)
        last = _wrap(packet[length:], group_flags=2)
        findings = _validate(tmp_path, _GOOD + first + last + _GOOD)
        assert [finding.code for finding in findings] == codes


def test_met_around_packets_in_a_row(tmp_path: Path) -> None:
    """Test that times are given for each of several packets with problems."""
    before, after = (_set_met(_GOOD, _MET + s) for s in (0, 1000))
    findings = _validate(tmp_path, before + _packet(0x355, 20) * 2 + after)
    assert [(f.met_before, f.met_after) for f in findings] == [(_MET, _MET + 1000)] * 2


def test_met_around_packet_with_time(tmp_path: Path) -> None:
    """Test that the time of the packet with the problem is not used."""
    packets = [_set_met(_packet(0x341, 30), _MET + s) for s in (0, 10, 20)]
    packets[1] = _set_met(_wrap(_packet(0x35E, 57)), _MET + 10)
    (finding,) = _validate(tmp_path, b"".join(packets))
    assert finding.code == "L304"
    assert (finding.met_before, finding.met_after) == (_MET, _MET + 20)


def test_zeros_start_inside_packet(tmp_path: Path) -> None:
    """
    Test a real file with a block of zeros, like the corrupted files in
    the archive, where the zeros start and end inside of packets.
    """
    contents = bytearray((_SSR_DIR / "0523462907_3_EA").read_bytes())
    start, end = 65536, 98304
    contents[start:end] = bytes(end - start)
    path = tmp_path / "0523462907_3_EA"
    path.write_bytes(contents)

    result = validate_l0(path)

    (finding,) = _without_info(result.findings)
    assert result.has_errors
    assert finding.code == "F005"
    # The data next to the zeros can also be zero, and checking resumes at
    # the first whole packet after them
    assert start - 16 < finding.start <= start
    assert end <= finding.end < end + 5000
    assert finding.met_before is not None
    assert finding.met_after is not None
    assert finding.met_before <= finding.met_after


def _numbered(count: int, met: int) -> bytes:
    """Make a SWEM packet with a sequence count and a mission elapsed time."""
    packet = _set_met(_packet(0x341, 30), met)
    return packet[:2] + (0xC000 | count).to_bytes(2) + packet[4:]


@pytest.mark.parametrize(
    ("packets", "expected"),
    [
        pytest.param([(5, 0), (6, 1), (7, 1)], [], id="valid"),
        pytest.param([(16383, 0), (0, 1), (1, 2)], [], id="count starts again"),
        pytest.param([(5, 0), (8, 1)], [("S401", ())], id="gap"),
        pytest.param([(16382, 0), (2, 1)], [("S401", ())], id="gap at start of count"),
        pytest.param([(5, 0), (5, 0)], [("S402", ())], id="same packet"),
        pytest.param([(5, 0), (5, 1)], [("S402", ())], id="same count"),
        pytest.param([(0, 0), (0, 1)], [], id="restart"),
        pytest.param([(5, 0), (4, 1)], [("S403", ())], id="out of order"),
        pytest.param([(5, 1), (4, 0)], [("S403", ("T502",))], id="both out of order"),
        pytest.param([(5, 1), (6, 0)], [("T502", ())], id="earlier"),
        pytest.param([(5, 0), (6, 10**9), (7, 1)], [("T501", ())], id="in future"),
        pytest.param([(5, 0), (6, -_MET + 9), (7, 1)], [("T501", ())], id="in 2010"),
        pytest.param([(5, 0), (6, -_MET), (7, 1)], [], id="not set"),
    ],
)
def test_order(
    tmp_path: Path,
    packets: list[tuple[int, int]],
    expected: list[tuple[str, tuple[str, ...]]],
) -> None:
    """Test packets with given sequence counts, and times relative to 2026."""
    contents = b"".join(_numbered(count, _MET + met) for count, met in packets)
    findings = _validate(tmp_path, contents)
    assert [(f.code, f.symptoms) for f in findings] == expected


def test_order_is_separate_for_each_apid(tmp_path: Path) -> None:
    """Test that packets with different APIDs are not compared."""
    contents = _numbered(5, _MET) + _GOOD + _numbered(6, _MET)
    assert _validate(tmp_path, contents) == ()


def test_order_after_skipped_region(tmp_path: Path) -> None:
    """Test that packets lost in a bad region do not also give a gap."""
    packets = [_numbered(count, _MET + count) for count in range(20)]
    contents = b"".join(packets[:5]) + bytes(300) + b"".join(packets[15:])
    assert [f.code for f in _validate(tmp_path, contents)] == ["F005"]


@pytest.mark.parametrize(("lag", "expected"), [(-1, ["T503"]), (0, []), (10**7, [])])
def test_wrapper_time(tmp_path: Path, lag: int, expected: list[str]) -> None:
    """Test that a wrapper packet cannot be made before the packet in it."""
    met = _MET - 10**8
    contents = _set_met(_wrap(_set_met(_packet(0x360, 40), met)), met + lag)
    assert [f.code for f in _validate(tmp_path, contents)] == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (f"{_MET - 10:010d}_4_EA", []),
        (f"{_MET - 11:010d}_4_EA", ["F007"]),
        (f"{_MET + 11:010d}_4_EA", ["F007"]),
        ("renamed", []),
    ],
)
def test_filename_time(tmp_path: Path, name: str, expected: list[str]) -> None:
    """Test comparing the time in the filename with the first packet."""
    path = tmp_path / name
    # The time of the first packet is not set, so the second one is used
    path.write_bytes(_numbered(0, 0) + _numbered(1, _MET))
    assert [finding.code for finding in validate_l0(path).findings] == expected


def test_split_packet(tmp_path: Path) -> None:
    """Test that a packet split among wrapper packets has no problems."""
    packet = _packet(0x360, 100)
    contents = _wrap(packet[:60], group_flags=1) + _wrap(packet[60:], group_flags=2)
    assert _validate(tmp_path, contents + _GOOD) == ()


@pytest.mark.parametrize(
    ("apid", "length", "valid"),
    [
        (0x35E, 56, True),
        (0x35E, 60, False),
        (0x35F, 68, True),
        (0x35F, 64, False),
        # A 16-byte header and any number of 50-byte measurements
        (0x351, 16 + 2 * 50, True),
        (0x351, 16 + 50 + 2, True),  # padded to a multiple of 4 bytes
        (0x351, 16 + 2 * 50 + 4, False),
        (0x351, 12, False),
        (0x352, 24 + 2 * 6, True),
        (0x352, 24 + 2 * 6 + 4, False),
        (0x353, 16 + 14 + 2, True),
        (0x353, 16 + 14 + 6, False),
        (0x354, 16 + 3 * 8, True),
        (0x354, 16 + 3 * 8 + 4, False),
    ],
)
def test_spc_packet_length(
    tmp_path: Path, apid: int, length: int, *, valid: bool
) -> None:
    """Test that an SPC packet has to fit the layout for its APID."""
    # The integration and settling times are ignored in housekeeping packets
    packet = _science_packet(apid, length, 6, 2)[:length]
    findings = _validate(tmp_path, _wrap(packet))
    assert [f.code for f in findings] == ([] if valid else ["L304"])


def _ptp(packet: bytes, *, length: int | None = None) -> bytes:
    """Add a 17-byte PTP header, which starts with the total length."""
    length = len(packet) + 17 if length is None else length
    return struct.pack(">H", length) + b"\x03\x00\xbb" + bytes(12) + packet


@pytest.mark.parametrize(
    ("packet", "expected"),
    [
        (_ptp(_packet(0x081, 54)), []),
        (_ptp(_packet(0x256, 2452)), []),
        (_ptp(_packet(0x256, 2712)), []),
        (_ptp(_packet(0x7FE, 54)), ["A201"]),
        (_ptp(_packet(0x351, 54)), ["A202"]),
        (_ptp(_packet(0x081, 56)), ["L304"]),
        (_ptp(_packet(0x256, 2454)), ["L304"]),
        (_ptp(_packet(0x075, 54) + bytes(2)), ["L303"]),
        # Both the definition and the PTP header disagree with the length
        (_ptp(_packet(0x081, 56) + bytes(2)), ["L303"]),
        (_ptp(_packet(0x075, 54), length=90), ["F006"]),
        (bytes(500), ["F005"]),
    ],
)
def test_spacecraft_packets(tmp_path: Path, packet: bytes, expected: list[str]) -> None:
    """Test the problems found in a spacecraft PTP file."""
    real = gzip.decompress(_SC_L0_FILE.read_bytes())
    path = tmp_path / "hsk.ptp"
    path.write_bytes(real + packet + real)
    result = validate_l0(path, spacecraft=True, ptp=True)
    # The packets in the real file are repeated, so their counts are too
    codes = [finding.code for finding in _without_info(result.findings)]
    assert [code for code in codes if code != "S402"] == expected


def test_spacecraft_packets_without_ptp(tmp_path: Path) -> None:
    """Test a wrong length in a spacecraft file without PTP headers."""
    path = tmp_path / "hsk"
    path.write_bytes(_packet(0x081, 54) + _packet(0x081, 56) + _packet(0x081, 54))
    (finding,) = validate_l0(path, spacecraft=True).findings
    assert (finding.code, finding.start) == ("L304", 54)
    assert finding.message == "56 bytes in packet header, but expected 54"


def test_severity() -> None:
    """Test that a finding gets its severity and description from its code."""
    finding = Finding("L302", 0, 10, "message")
    assert finding.severity == Severity.WARNING
    assert finding.description == "Length does not match SWEM wrapper"


def test_codes() -> None:
    """Test that codes are not removed or renumbered, since scripts may use them."""
    assert set(_CODES) >= {
        *("F001", "F002", "F003", "F004", "F005", "F006"),
        *("H101", "H102", "H103", "H104", "H110"),
        *("A201", "A202"),
        *("L301", "L302", "L303", "L304"),
        *("S401", "S402", "S403", "T501", "T502", "T503", "F007", "C601"),
    }


def test_to_dict(tmp_path: Path) -> None:
    """Test that the result can be serialized as JSON."""
    path = tmp_path / "0000000000_0_EA"
    path.write_bytes(_GOOD + _packet(0x355, 20) + _GOOD)
    result = json.loads(json.dumps(validate_l0(path).to_dict()))
    assert result == {
        "l0file": str(path),
        "size": 156,
        "has_errors": True,
        "packet_counts": {"0x34D": 2, "0x35E": 2},
        "findings": [
            {
                "code": "A201",
                "severity": "error",
                "description": "Unknown APID",
                "message": "20 bytes in packet header",
                "apid": "0x355",
                "start": 68,
                "end": 88,
                "symptoms": [],
                "met_before": None,
                "met_after": None,
            }
        ],
    }


def test_l0_to_l05_reports_findings(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Test that `l0_to_l05` gives one warning for each kind of problem, and
    still converts the valid packets.
    """
    path = tmp_path / "0523462904_2_EA"
    path.write_bytes(_packet(0x355, 20) * 2 + (_SSR_DIR / path.name).read_bytes())
    result = l0_to_l05(path, l05dir=tmp_path)
    assert result.succeeded
    assert result.packet_counts[0x35F] == 129  # ruff:ignore[PLR2004]
    assert _packet_warnings(caplog, path) == [
        (
            "A201 Unknown APID (APID 0x355): 2 in 0523462904_2_EA, first at byte 0 "
            "(20 bytes in packet header)"
        )
    ]
    findings = _without_info(result.findings)
    assert [finding.code for finding in findings] == ["A201", "A201"]
    metadata, *_ = json.loads(json.dumps(result.to_metadata()))["findings"]
    assert (metadata["code"], metadata["count"], metadata["start"]) == ("A201", 2, 0)


# The positions in 0523462904_2_EA of the first SPC packet, which has APID
# 0x35F, and of the 80-byte wrapper packet that it is in
_WRAPPER_START = 3770
_PACKET_START = _WRAPPER_START + 12


def _change_length(contents: bytearray, start: int, change: int) -> None:
    """Change the length in the header of the packet at ``start``."""
    (length,) = struct.unpack_from(">H", contents, start + 4)
    struct.pack_into(">H", contents, start + 4, length + change)


def _change_apid(contents: bytearray, start: int, apid: int) -> None:
    """Change the APID in the header of the packet at ``start``."""
    struct.pack_into(">H", contents, start, 0x0800 | apid)


def _resize_packet(
    contents: bytearray, wrapper_start: int, wrapper_length: int, change: int
) -> None:
    """
    Add or remove bytes at the end of the packet in a wrapper packet.

    The lengths in the headers of both packets are updated to match.
    """
    end = wrapper_start + wrapper_length
    if change > 0:
        contents[end:end] = bytes(change)
    else:
        del contents[end + change : end]
    _change_length(contents, wrapper_start, change)
    _change_length(contents, wrapper_start + 12, change)


def _packet_warnings(caplog: pytest.LogCaptureFixture, path: Path) -> list[str]:
    """Return the warnings from reading ``path``, with only its name."""
    return [
        record.getMessage().replace(str(path.resolve()), path.name)
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name.endswith("_validation")
    ]


@pytest.mark.parametrize(
    ("corrupt", "expected_count", "expected"),
    [
        pytest.param(lambda _: None, 129, [], id="unmodified"),
        pytest.param(
            lambda contents: _change_length(contents, _PACKET_START, 4),
            129,
            [
                (
                    "L302 Length does not match SWEM wrapper (APID 0x35f): 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(72 bytes in packet header, but 68 in wrapper packet)"
                )
            ],
            id="length in header too long",
        ),
        pytest.param(
            lambda contents: _change_length(contents, _PACKET_START, -4),
            128,
            [
                (
                    "L302 Length does not match SWEM wrapper (APID 0x35f): 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(64 bytes in packet header, but 68 in wrapper packet)"
                )
            ],
            id="length in header too short",
        ),
        pytest.param(
            lambda contents: _resize_packet(contents, _WRAPPER_START, 80, 4),
            129,
            [
                (
                    "L304 Length does not fit packet definition (APID 0x35f): 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(72 bytes in packet header, but this does not fit its layout)"
                )
            ],
            id="packet too long",
        ),
        pytest.param(
            lambda contents: _resize_packet(contents, _WRAPPER_START, 80, -4),
            128,
            [
                (
                    "L304 Length does not fit packet definition (APID 0x35f): 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(64 bytes in packet header, but this does not fit its layout)"
                )
            ],
            id="packet too short",
        ),
        pytest.param(
            lambda contents: _change_length(contents, _WRAPPER_START, 4),
            129,
            [
                (
                    "F006 Region that cannot be decoded: 1 in 0523462904_2_EA, "
                    "first at byte 3770 "
                    "(the length of the packet at byte 3770 is probably wrong)"
                ),
            ],
            id="length in wrapper header too long",
        ),
        pytest.param(
            lambda contents: _change_length(contents, _WRAPPER_START, -4),
            129,
            [
                (
                    "F006 Region that cannot be decoded: 1 in 0523462904_2_EA, "
                    "first at byte 3770 "
                    "(the length of the packet at byte 3770 is probably wrong)"
                ),
            ],
            id="length in wrapper header too short",
        ),
        pytest.param(
            lambda contents: _change_apid(contents, _PACKET_START, 0x355),
            128,
            [
                (
                    "A201 Unknown APID (APID 0x355): 1 in 0523462904_2_EA, "
                    "first at byte 3782 (68 bytes in packet header)"
                )
            ],
            id="invalid APID",
        ),
        pytest.param(
            lambda contents: _change_apid(contents, _WRAPPER_START, 0x355),
            128,
            [
                (
                    "A201 Unknown APID (APID 0x355): 1 in 0523462904_2_EA, "
                    "first at byte 3770 (80 bytes in packet header)"
                )
            ],
            id="invalid APID in wrapper header",
        ),
        # The last packet in the file has 20 bytes, and is not from SPC
        pytest.param(
            lambda contents: contents.__delitem__(slice(-8, None)),
            129,
            [
                (
                    "F004 File ends inside a packet (APID 0x344): 1 in "
                    "0523462904_2_EA, first at byte 151558 "
                    "(20 bytes in packet header, but 12 left in file)"
                )
            ],
            id="file ends within packet",
        ),
        pytest.param(
            lambda contents: contents.__delitem__(slice(-17, None)),
            129,
            [
                (
                    "F004 File ends inside a packet: 1 in 0523462904_2_EA, "
                    "first at byte 151558 (the file ends within the header)"
                )
            ],
            id="file ends within header",
        ),
    ],
)
def test_corrupted_file(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    corrupt: Callable[[bytearray], None],
    expected_count: int,
    expected: list[str],
) -> None:
    """Test the warnings from `l0_to_l05` for a corrupted copy of a real file."""
    path = tmp_path / "0523462904_2_EA"
    contents = bytearray((_SSR_DIR / path.name).read_bytes())
    corrupt(contents)
    path.write_bytes(contents)

    result = l0_to_l05(path, l05dir=tmp_path, raise_on_failure=True)

    assert _packet_warnings(caplog, path) == expected
    assert result.packet_counts[0x35F] == expected_count


@pytest.mark.parametrize(
    ("corrupt", "expected"),
    [
        pytest.param(lambda _: None, [], id="unmodified"),
        # The first packet has APID 0x254, and follows a 17-byte PTP header
        pytest.param(
            lambda contents: _change_length(contents, 17, 4),
            [
                (
                    "L303 Length does not match PTP header (APID 0x254): 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 17 "
                    "(782 bytes in packet header, but 778 in PTP header)"
                )
            ],
            id="length in header too long",
        ),
        pytest.param(
            lambda contents: _change_length(contents, 17, -4),
            [
                (
                    "L303 Length does not match PTP header (APID 0x254): 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 17 "
                    "(774 bytes in packet header, but 778 in PTP header)"
                )
            ],
            id="length in header too short",
        ),
        pytest.param(
            lambda contents: _change_apid(contents, 17, 0x7FE),
            [
                (
                    "A201 Unknown APID (APID 0x7fe): 1 in hsk_spp_2026215_01.ptp.gz, "
                    "first at byte 17 (778 bytes in packet header)"
                )
            ],
            id="invalid APID",
        ),
        pytest.param(
            lambda contents: contents.__delitem__(slice(-8, None)),
            [
                (
                    "F004 File ends inside a packet (APID 0x257): 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 18904 "
                    "(4092 bytes in packet header, but 4084 left in file)"
                )
            ],
            id="file ends within packet",
        ),
    ],
)
def test_corrupted_spacecraft_file(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    corrupt: Callable[[bytearray], None],
    expected: list[str],
) -> None:
    """Test the warnings for a corrupted copy of a real spacecraft file."""
    path = tmp_path / _SC_L0_FILE.name
    contents = bytearray(gzip.decompress(_SC_L0_FILE.read_bytes()))
    corrupt(contents)
    path.write_bytes(gzip.compress(contents))

    l0_to_l05(path, l05dir=tmp_path, spacecraft=True, ptp=True, gzip=True)

    assert _packet_warnings(caplog, path) == expected


@pytest.mark.parametrize("change", [-4, 4])
@pytest.mark.parametrize(
    ("apid", "wrapper_start", "wrapper_length"),
    [(0x351, 100552, 728), (0x353, 124748, 464), (0x354, 124472, 276)],
)
def test_corrupted_science_file(  # ruff:ignore[PLR0913]
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    *,
    apid: int,
    wrapper_start: int,
    wrapper_length: int,
    change: int,
) -> None:
    """
    Test the warning for a real science packet that is made too long or
    too short to have a whole number of measurements.
    """
    path = tmp_path / "0523462907_3_EA"
    contents = bytearray((_SSR_DIR / path.name).read_bytes())
    _resize_packet(contents, wrapper_start, wrapper_length, change)
    path.write_bytes(contents)

    result = l0_to_l05(path, l05dir=tmp_path, raise_on_failure=True)

    assert _packet_warnings(caplog, path) == [
        (
            f"L304 Length does not fit packet definition (APID {apid:#05x}): 1 in "
            f"0523462907_3_EA, first at byte {wrapper_start + 12} "
            f"({wrapper_length - 12 + change} bytes in packet header, "
            "but this does not fit its layout)"
        )
    ]
    # The packet is still read, as it was before it was changed
    expected_counts = {0x351: 5, 0x352: 0, 0x353: 47, 0x354: 55, 0x35E: 185, 0x35F: 87}
    assert dict(result.packet_counts) == expected_counts
