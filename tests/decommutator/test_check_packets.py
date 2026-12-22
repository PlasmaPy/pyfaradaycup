"""Tests of the warnings about invalid APIDs and packet lengths in L0 files."""

from __future__ import annotations

import gzip
import logging
import struct
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pyfaradaycup.decommutator import l0_to_l05
from pyfaradaycup.decommutator.ccsds_reader import _read_file, _read_file_sc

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


_GOOD = _wrap(_packet(0x35E, _LENGTH_35E))


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _read(
    tmp_path: Path, contents: bytes, caplog: pytest.LogCaptureFixture
) -> tuple[int, list[str]]:
    """Return the number of APID 0x35E packets read, and the warnings."""
    path = tmp_path / "0000000000_0_EA"
    path.write_bytes(contents)
    data = _read_file(path)
    return len(data[0x35E]["CCSDS_ApID"]), _warnings(caplog)


@pytest.mark.parametrize(
    "name",
    ["0523462904_2_EA", "0523462907_3_EA", "0523462910_4_EA", "0523462913_7_EA"],
)
def test_no_warnings_for_real_file(name: str, caplog: pytest.LogCaptureFixture) -> None:
    """Test that L0 files made in production have no invalid packets."""
    _read_file(_SSR_DIR / name)
    assert _warnings(caplog) == []


def test_no_warnings_for_real_spacecraft_file(caplog: pytest.LogCaptureFixture) -> None:
    """Test that a spacecraft L0 file made in production has no invalid packets."""
    _read_file_sc(_SC_L0_FILE, ptp=True, gzip=True)
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param(_packet(0x355, 20), id="outer"),
        pytest.param(_wrap(_packet(0x355, 20)), id="in wrapper"),
    ],
)
def test_invalid_apid(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, contents: bytes
) -> None:
    """Test that there is one warning for all packets with the same invalid APID."""
    count, warnings = _read(tmp_path, _GOOD + contents * 2 + _GOOD, caplog)
    assert count == 2  # ruff:ignore[PLR2004]
    (warning,) = warnings
    assert warning.startswith("Packets with invalid APID 0x355: 2 in ")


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
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    apid: int,
    length: int,
    *,
    valid: bool,
) -> None:
    """Test that an SPC packet has to fit the layout for its APID."""
    _, warnings = _read(tmp_path, _wrap(_packet(apid, length)), caplog)
    if valid:
        assert warnings == []
    else:
        (warning,) = warnings
        assert warning.startswith(
            f"APID {apid:#05x} packets with an unexpected length: 1 in "
        )
        assert "first at byte 12 " in warning


def test_length_differs_from_wrapper(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the warning for a packet that does not fill its wrapper packet."""
    contents = _wrap(_packet(0x360, 40) + bytes(4))
    _, warnings = _read(tmp_path, contents + _GOOD, caplog)
    (warning,) = warnings
    assert warning.startswith("APID 0x360 packets with an unexpected length: 1 in ")
    assert "40 bytes in packet header, but 44 in wrapper packet" in warning


def test_wrapper_too_short(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Test the warning for a wrapper packet with no room for a packet."""
    _, warnings = _read(tmp_path, _wrap(b"\x00\x00") + _GOOD, caplog)
    (warning,) = warnings
    assert warning.startswith("APID 0x34d packets with an unexpected length: 1 in ")


def test_invalid_instrument_header(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the warning for a wrapper packet that does not contain a packet."""
    _, warnings = _read(tmp_path, _wrap(bytes(20)) + _GOOD, caplog)
    (warning,) = warnings
    assert warning.startswith("Invalid instrument packet headers: 1 in ")


def test_split_packet(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Test that a packet split among wrapper packets gives no warnings."""
    packet = _packet(0x360, 100)
    contents = _wrap(packet[:60], group_flags=1) + _wrap(packet[60:], group_flags=2)
    count, warnings = _read(tmp_path, contents + _GOOD, caplog)
    assert (count, warnings) == (1, [])


@pytest.mark.parametrize("cut", [3, 40])
def test_file_ends_within_packet(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, cut: int
) -> None:
    """Test the warning for a file that ends within a header or a packet."""
    _, warnings = _read(tmp_path, _GOOD + _GOOD[:cut], caplog)
    (warning,) = warnings
    expected = {
        3: "Incomplete packet headers: 1 in ",
        40: "APID 0x34d packets with an unexpected length: 1 in ",
    }
    assert warning.startswith(expected[cut])


def test_resumes_after_wrong_length(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Test that checking resumes at the next packet after a wrong length
    leads to somewhere that is not the start of a packet.
    """
    wrong_length = _packet(0x341, 30) + bytes(5)
    contents = wrong_length + _GOOD + _wrap(_packet(0x355, 20)) + _GOOD
    count, warnings = _read(tmp_path, contents, caplog)
    assert count == 2  # ruff:ignore[PLR2004]
    header_warning, apid_warning = warnings
    assert header_warning.startswith("Invalid packet headers: 1 in ")
    assert "first at byte 30 " in header_warning
    assert apid_warning.startswith("Packets with invalid APID 0x355: 1 in ")


def test_resumes_after_invalid_apid(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Test that a wrong length is not used if the APID is also invalid."""
    contents = _packet(0x355, 20) + bytes(5) + _GOOD
    count, warnings = _read(tmp_path, contents, caplog)
    assert count == 1
    (warning,) = warnings
    assert warning.startswith("Packets with invalid APID 0x355: 1 in ")


def _ptp(packet: bytes, *, length: int | None = None) -> bytes:
    """Add a 17-byte PTP header, which starts with the total length."""
    length = len(packet) + 17 if length is None else length
    return struct.pack(">H", length) + b"\x03\x00\xbb" + bytes(12) + packet


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        (_ptp(_packet(0x081, 54)), None),
        (_ptp(_packet(0x256, 2452)), None),
        (_ptp(_packet(0x256, 2712)), None),
        (_ptp(_packet(0x7FE, 54)), "Packets with invalid APID 0x7fe: 1 in "),
        (_ptp(_packet(0x081, 56)), "APID 0x081 packets with an unexpected length: 1"),
        (_ptp(_packet(0x256, 2454)), "APID 0x256 packets with an unexpected length: 1"),
        (
            _ptp(_packet(0x075, 54) + bytes(2)),
            "APID 0x075 packets with an unexpected length: 1",
        ),
    ],
)
def test_spacecraft_packets(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    contents: bytes,
    expected: str | None,
) -> None:
    """Test the warnings about packets in a spacecraft PTP file."""
    real = gzip.decompress(_SC_L0_FILE.read_bytes())
    path = tmp_path / "hsk.ptp"
    path.write_bytes(real + contents + real)
    _read_file_sc(path, ptp=True)
    warnings = _warnings(caplog)
    if expected is None:
        assert warnings == []
    else:
        (warning,) = warnings
        assert warning.startswith(expected)


def test_spacecraft_packet_not_read_without_ptp(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Test the warning for a packet that is not read because of its length,
    in a spacecraft file without PTP headers.
    """
    path = tmp_path / "hsk"
    path.write_bytes(_packet(0x081, 54) + _packet(0x081, 56) + _packet(0x081, 54))
    data = _read_file_sc(path)
    assert len(next(iter(data[0x081].values()))) == 2  # ruff:ignore[PLR2004]
    (warning,) = _warnings(caplog)
    assert warning.startswith("APID 0x081 packets with an unexpected length: 1 in ")
    assert "56 bytes in packet header, but expected 54" in warning


def test_l0_to_l05_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Test that `l0_to_l05` warns and still converts the valid packets."""
    path = tmp_path / "0523462904_2_EA"
    path.write_bytes(_packet(0x355, 20) + (_SSR_DIR / path.name).read_bytes())
    result = l0_to_l05(path, l05dir=tmp_path)
    assert result.packet_counts[0x35F] == 129  # ruff:ignore[PLR2004]
    (warning,) = _warnings(caplog)
    assert warning == (
        f"Packets with invalid APID 0x355: 1 in {path}, first at byte 0 "
        "(20 bytes in packet header)"
    )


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
        if record.levelno >= logging.WARNING and record.name.endswith("ccsds_reader")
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
                    "APID 0x35f packets with an unexpected length: 1 in "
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
                    "APID 0x35f packets with an unexpected length: 1 in "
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
                    "APID 0x35f packets with an unexpected length: 1 in "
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
                    "APID 0x35f packets with an unexpected length: 1 in "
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
                    "APID 0x35f packets with an unexpected length: 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(68 bytes in packet header, but 72 in wrapper packet)"
                ),
                (
                    "Invalid packet headers: 1 in 0523462904_2_EA, first at byte 3854 "
                    "(the length of the previous packet may be wrong)"
                ),
            ],
            id="length in wrapper header too long",
        ),
        pytest.param(
            lambda contents: _change_length(contents, _WRAPPER_START, -4),
            129,
            [
                (
                    "APID 0x35f packets with an unexpected length: 1 in "
                    "0523462904_2_EA, first at byte 3782 "
                    "(68 bytes in packet header, but 64 in wrapper packet)"
                ),
                (
                    "Invalid packet headers: 1 in 0523462904_2_EA, first at byte 3846 "
                    "(the length of the previous packet may be wrong)"
                ),
            ],
            id="length in wrapper header too short",
        ),
        pytest.param(
            lambda contents: _change_apid(contents, _PACKET_START, 0x355),
            128,
            [
                (
                    "Packets with invalid APID 0x355: 1 in 0523462904_2_EA, "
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
                    "Packets with invalid APID 0x355: 1 in 0523462904_2_EA, "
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
                    "APID 0x344 packets with an unexpected length: 1 in "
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
                    "Incomplete packet headers: 1 in 0523462904_2_EA, "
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


def test_spacecraft_packet_counted_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    Test that a packet is counted once if its length differs from both
    its definition file and its PTP header.
    """
    path = tmp_path / "hsk.ptp"
    path.write_bytes(_ptp(_packet(0x081, 56), length=54 + 17) + bytes(2))
    _read_file_sc(path, ptp=True)
    assert _packet_warnings(caplog, path)[0] == (
        "APID 0x081 packets with an unexpected length: 1 in hsk.ptp, "
        "first at byte 17 (56 bytes in packet header, but expected 54)"
    )


@pytest.mark.parametrize(
    ("corrupt", "expected"),
    [
        pytest.param(lambda _: None, [], id="unmodified"),
        # The first packet has APID 0x254, and follows a 17-byte PTP header
        pytest.param(
            lambda contents: _change_length(contents, 17, 4),
            [
                (
                    "APID 0x254 packets with an unexpected length: 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 17 "
                    "(782 bytes in packet header, but expected 778)"
                )
            ],
            id="length in header too long",
        ),
        pytest.param(
            lambda contents: _change_length(contents, 17, -4),
            [
                (
                    "APID 0x254 packets with an unexpected length: 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 17 "
                    "(774 bytes in packet header, but expected 778)"
                )
            ],
            id="length in header too short",
        ),
        pytest.param(
            lambda contents: _change_apid(contents, 17, 0x7FE),
            [
                (
                    "Packets with invalid APID 0x7fe: 1 in hsk_spp_2026215_01.ptp.gz, "
                    "first at byte 17 (778 bytes in packet header)"
                )
            ],
            id="invalid APID",
        ),
        pytest.param(
            lambda contents: contents.__delitem__(slice(-8, None)),
            [
                (
                    "APID 0x257 packets with an unexpected length: 1 in "
                    "hsk_spp_2026215_01.ptp.gz, first at byte 18921 "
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
            f"APID {apid:#05x} packets with an unexpected length: 1 in "
            f"0523462907_3_EA, first at byte {wrapper_start + 12} "
            f"({wrapper_length - 12 + change} bytes in packet header, "
            "but this does not fit its layout)"
        )
    ]
    # The packet is still read, as it was before it was changed
    expected_counts = {0x351: 5, 0x352: 0, 0x353: 47, 0x354: 55, 0x35E: 185, 0x35F: 87}
    assert dict(result.packet_counts) == expected_counts
