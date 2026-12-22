"""Functionality for the CCSDS reader pipeline."""

#  $URL: file:///psp/psp_swp_spc_code_repository/trunk/ccsds_reader_pipeline.py $
#  $LastChangedRevision: 103 $
#  $LastChangedDate: 2020-08-13 08:42:52 -0400 (Thu, 13 Aug 2020) $
#  $LastChangedBy: acase $

from __future__ import annotations

__all__ = [
    "APID",
]

import collections
import datetime
import itertools
import logging
import pathlib
import re
import struct
import time
import warnings
from typing import TYPE_CHECKING

import dateutil.parser
import numpy as np

from pyfaradaycup._paths import data_dir

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Iterable, Iterator

logger = logging.getLogger(__name__)

# The APIDs of the SWEM wrapper packets that contain instrument packets
_WRAPPER_APIDS = range(0x348, 0x351)

# The APIDs that are expected in SWEAP L0 files, including those of the
# SWEM and the SPAN instruments. The packet definitions in sweap_tlm.blk
# only cover some of these, so this is instead every APID found in about
# 14,000 L0 files from between 2018 and 2026.
_SWEAP_APIDS = frozenset(
    itertools.chain(
        range(0x340, 0x355),
        range(0x35E, 0x368),
        range(0x36D, 0x378),
        range(0x37D, 0x3B0),
        range(0x3B8, 0x3BC),
        range(0x3BE, 0x3C0),
    )
)

# The lengths in bytes of a CCSDS primary header, of the header of a SWEM
# wrapper packet, and of a PTP header
_PRIMARY_HEADER_LENGTH = 6
_WRAPPER_HEADER_LENGTH = 12
_PTP_HEADER_LENGTH = 17

# The first five bits of every packet: version 0, type 0 (telemetry), and
# a secondary header flag of 1
_HEADER_BITS = 0b00001

# SPC science packets are padded to a multiple of this many bytes
_SPC_PADDING = 4

# The possible lengths in bytes of spacecraft APID 0x256 packets, which
# differ from the length in the spacecraft housekeeping definition files
_LENGTHS_0X256 = (0x098D + 7, 0x0A91 + 7)


def _file2bytestr(
    path: str | os.PathLike[str],
    *,
    gzip: bool = False,
) -> bytes:
    """
    Read the entire contents of a file into a bytes object.

    Parameters
    ----------
    path : str or path-like
        Path to the file to read.

    gzip : bool, optional
        If `True`, read the file as gzip-compressed.

    Returns
    -------
    bytes
        The raw contents of the file.

    Notes
    -----
    If the file cannot be read, a `RuntimeError` is raised.
    """
    try:
        if gzip:
            import gzip  # ruff:ignore[PLC0415]  # ty: ignore[invalid-assignment]

            with gzip.open(path, "rb") as f:  # ty: ignore[missing-attribute]
                bytestr = f.read()
            return bytestr  # ruff:ignore[RET504]
        return pathlib.Path(path).read_bytes()

    except Exception as exc:
        msg = f"Could not read in file: {path}"
        raise RuntimeError(msg) from exc


def _choose_file(path: str | os.PathLike[str]) -> str:
    """
    Check that a file can be opened and return its path.

    Parameters
    ----------
    path : str or path-like
        Path to the file to check.

    Returns
    -------
    str
        The input ``path`` as a string.

    Raises
    ------
    RuntimeError
        If the file cannot be opened.

    Notes
    -----
    An interactive file dialog was used here previously to choose a
    file when none could be opened, but it has been removed.
    """
    path = str(path)
    try:
        pathlib.Path(path).open().close()
    except OSError as exc:
        msg = f"Could not open file: {path}"
        raise RuntimeError(msg) from exc
    return path


# The unused function _wrapper_status was removed in PR #214. It searched
# the bytes of a CCSDS file for SWEM wrapper packets (APIDs 0x348-0x350)
# followed by an instrument packet, and returned the mission elapsed time,
# APID, and sequence count from the headers of both packets of each pair,
# without decoding the packet data.


def _read_file(
    path: str | os.PathLike[str],
    *,
    gzip: bool = False,
) -> dict[int, dict[str, list]]:
    """
    Read SPC instrument packets from an L0 file.

    Parameters
    ----------
    path : str or path-like
        Path to the L0 file to read.

    gzip : bool, optional
        If `True`, read the file as gzip-compressed.

    Returns
    -------
    dict of int to dict of str to list
        The decoded data, keyed by APID and then by mnemonic, with one
        entry per packet. Only APIDs 0x351-0x354, 0x35E, and 0x35F are
        read. If no packets are found, each list is empty.

    Raises
    ------
    RuntimeError
        If the file cannot be opened or read.

    Notes
    -----
    Packets are found by searching the raw bytes for a SWEM wrapper
    header (APID 0x348-0x350) followed by an SPC instrument header.
    The packet layouts are read from ``sweap_tlm.blk`` in the package
    data directory. A summary of the number of packets found for each
    APID is logged, and the reason each packet was rejected is logged
    at the ``DEBUG`` level.

    A warning is logged if the file has packets with an invalid APID or
    an unexpected length. This does not change which packets are read.
    """
    # make sure the file can be read
    path = _choose_file(path)

    # convert file to a hex string
    bytestr = _file2bytestr(path, gzip=gzip)

    # define the apids that are ok
    ok_apids = [0x351, 0x352, 0x353, 0x354, 0x35E, 0x35F]

    # create a dictionary that we can store data in
    data = {}

    # store the format for each apid in a dictionary
    apidformat = {}
    for apid in ok_apids:
        layout = _get_layout(apid)
        apidformat[apid] = layout
        if layout:
            data[apid] = {}
            for name in layout.names:
                data[apid][name] = []

    # create a list of two dictionaries that can keep track of
    # the count of good packets found and bad packets found
    goodcnt = {}
    for thisap in data:
        goodcnt[thisap] = 0
    errcnt = {}
    pktcnt = [goodcnt, errcnt]

    # Define a pattern that will match a SWEM wrapper header and an SPC instrument header
    # 0x348 through 0x350 is a SWEM wrapper apid, 0x351,0x352,0x353,0x354,0x35e,0x35f are SPC APIDs
    pattern = struct.pack("1B", 0x0B)
    pattern += b"["
    for wrap_ap in _WRAPPER_APIDS:  # allowable wrapper apids
        pattern += struct.pack("1B", wrap_ap & 255)
    pattern += b"]"
    pattern += b"." * 10
    pattern += struct.pack("1B", 0x0B)
    pattern += b"["
    for inst_ap in ok_apids:  # allowable SPC instrument apids
        pattern += struct.pack("1B", inst_ap & 255)
    pattern += b"]"

    # Find all occurrences of the beginning of a packet
    pkt_inds = np.array(
        [(m.start(0), m.end(0)) for m in re.finditer(pattern, bytestr, re.DOTALL)]
    )
    _check_packets(
        path,
        bytestr,
        candidates=[start for start, _ in pkt_inds],
        valid_apids=_SWEAP_APIDS,
        check_packet=lambda start, length, problems: _check_instrument_packet(
            bytestr, start, length, apidformat, problems
        ),
    )
    if pkt_inds.size == 0:
        logger.warning("No packets found in %s", pathlib.Path(path).resolve())
        return data
    pkt_starts = pkt_inds[:, 0]

    # Loop through each packet beginning and decommutate it
    starttime = time.perf_counter()
    rejections: collections.Counter[str] = collections.Counter()
    for pointer in pkt_starts:
        rejection = _read_bytestr(bytestr, pointer + 12, data, apidformat, pktcnt)
        if rejection is not None:
            rejections[rejection] += 1

    _log_packet_summary(
        path, len(pkt_starts), pktcnt, rejections, time.perf_counter() - starttime
    )

    return data


def _read_file_sc(  # ruff:ignore[C901, PLR0912, PLR0915]
    path: str | os.PathLike[str],
    *,
    ptp: bool = False,
    gzip: bool = False,
) -> dict[int, dict[str, list]]:
    """
    Read spacecraft housekeeping packets from an L0 file.

    Parameters
    ----------
    path : str or path-like
        Path to the L0 file to read.

    ptp : bool, optional
        If `True`, the file is a PTP file, in which each packet is
        preceded by a PTP header.

    gzip : bool, optional
        If `True`, read the file as gzip-compressed.

    Returns
    -------
    dict of int to dict of str to list
        The decoded data, keyed by APID and then by mnemonic, with one
        entry per packet. Only APIDs 0x07B, 0x081, 0x254, 0x256, 0x257,
        and 0x262 are read. If no packets are found, each list is empty.

    Raises
    ------
    RuntimeError
        If the file cannot be opened or read.

    Notes
    -----
    The packet layouts depend on the version of the spacecraft flight
    software, so the spacecraft housekeeping definition (``.blk``) file
    is chosen by date. The date is taken from the MET of the first
    packet in the file. If that fails, it is taken from a
    ``<year>/<day of year>`` part of ``path``, and if that also fails,
    the newest definition file is used. The flight software versions
    and their dates are listed in ``sc_hsk/L1/APID257_combined.txt`` in
    the package data directory.

    A summary of the number of packets found for each APID is logged,
    and the reason each packet was rejected is logged at the ``DEBUG``
    level.

    A warning is logged if the file has packets with an invalid APID or
    an unexpected length. This does not change which packets are read.
    """
    # make sure the file can be read
    path = _choose_file(path)

    # convert file to a hex string
    bytestr = _file2bytestr(path, gzip=gzip)

    # We'll need to find which apid dictionary to use,
    # based on which version of FSW was running
    # Those versions (and respective dates) are listed in the L0.5 APID257 file
    # That file is created via psp_sc_hsk_257_l052l1.py
    # Both it and the corresponding SC_HK files that we will read in
    # (in sc_hk_def/) are in the package data directory
    with (
        data_dir / "sc_hsk" / "L1" / "APID257_combined.txt"
    ).open() as f:  # Should L1 be changed to L05?
        lines = f.readlines()
    vers_dt = np.array([dateutil.parser.isoparse(line.split(",")[0]) for line in lines])
    versions = np.array([line.split(",")[1].strip() for line in lines])

    # And we have to hardwire how to relate a particular version number to a SC_HK.blk filename
    # This will have to be manually updated every time they update FSW
    sc_hk_filenames = {
        "05.01.01": "SPP.SC.HK.05.01.01_G01.blk",
        "05.04.00": "SPP.SC.HK.05.04.00_G04.blk",
        "05.05.01": "SPP.SC.HK.05.05.01_G02.blk",
        "05.06.00": "SPP.SC.HK.05.06.02_G06.blk",
    }

    # get the first packet header in the file and see what the date/time is
    # and thus which SC_HK.blk file to use
    # we'll assume the first bytes in the file are a header
    try:
        if ptp:
            cchead = _parse_ccsds_head(bytestr[17:27])
        else:
            cchead = _parse_ccsds_head(bytestr[:10])
        if (
            (cchead["CCSDS_Version"] != 0)
            | (cchead["CCSDS_PacketType"] != 0)
            | (cchead["CCSDS_SecHdrFlag"] != 1)
        ):
            raise ValueError("CCSDS header values not as expected")  # ruff:ignore[EM101, TRY003, TRY301]
        file_dt = datetime.datetime(2010, 1, 1) + datetime.timedelta(  # ruff:ignore[DTZ001]
            seconds=cchead["CCSDS_MET"]
        )
        try:
            good_time = np.where(vers_dt < file_dt)[0][-1]
        except IndexError:
            good_time = 0
        sc_hk_filename = sc_hk_filenames[versions[good_time]]
    except (ValueError, KeyError) as exc:
        logger.warning(
            "Could not find which SC_HK file to use from the packet header (%r); "
            "trying the date in the file path",
            exc,
        )
        try:
            # Look for .../<year>/<day of year>/... in the path
            parts = pathlib.Path(path).parts
            year, doy = next(
                (year, doy)
                for year, doy in itertools.pairwise(parts[:-1])
                if re.fullmatch("20[1-5][0-9]", year)
                and re.fullmatch("[0-9][0-9][0-9]", doy)
            )
            file_dt = datetime.datetime(  # ruff:ignore[DTZ001]
                int(year), 1, 1
            ) + datetime.timedelta(days=int(doy) - 1)
            try:
                good_time = np.where(vers_dt < file_dt)[0][-1]
            except IndexError:
                good_time = 0
            sc_hk_filename = sc_hk_filenames[versions[good_time]]
        except (StopIteration, KeyError):
            # StopIteration: no <year>/<day of year> in the path
            # KeyError: no SC_HK file for that flight software version
            sc_hk_filename = list(sc_hk_filenames.values())[-1]
            logger.warning(
                "Could not find the date in the file path; using the newest "
                "SC_HK file, %s",
                sc_hk_filename,
            )

    # define the apids that are ok
    ok_apids = [0x081, 0x262, 0x07B, 0x254, 0x257, 0x256]
    lengths = {}  # store the length of each apid that we'll find in the sc_hk file

    # create a dictionary that we can store data in
    data = {}
    # store the format for each apid in a dictionary
    apidformat = {}
    for apid in ok_apids:
        apidformat[apid], lengths[apid] = _get_layout_sc(
            apid,
            filename=data_dir / "sc_hk_def" / sc_hk_filename,
        )  # ty: ignore[not-iterable]
        if apidformat[apid]:
            data[apid] = {}
            for name in apidformat[apid].names:
                data[apid][name] = []

    # since sc_hk file lists total length, but we search for length in apid header (total length - 7)
    # Also, packets need to be multiples of 2 bytes, so actual packet length will be rounded up to nearest multiple of 2
    for key, val in lengths.items():
        lengths[key] = 2 * np.ceil((val) / 2.0).astype(int) - 7

    # create a list of two dictionaries that can keep track of
    # the count of good packets found and bad packets found
    goodcnt = {}
    for thisap in data:
        goodcnt[thisap] = 0
    errcnt = {}
    pktcnt = [goodcnt, errcnt]

    if ptp:
        pattern = struct.pack(
            "3B", 0x03, 0x00, 0xBB
        )  # 2,3,4,5,6th bytes (start from zero) of PTP header
        pattern += b"." * 12
        pattern += b"("
        for inst_ap in ok_apids:  # allowable SPC instrument apids
            pattern += struct.pack(
                "2B", (2048 + inst_ap & 0xFF00) >> 8, 2048 + inst_ap & 0x00FF
            )
            pattern += b"|"
        pattern = pattern[:-1]  # get rid of that last "|"
        pattern += b")"

        offset_bytes = 15  # since we searched before 2 bytes into the PTP header, we need to offset the rest of the PTP header
    else:
        pattern = b"("
        for inst_ap in ok_apids:  # allowable SPC instrument apids
            pattern += struct.pack(
                "2B", (2048 + inst_ap & 0xFF00) >> 8, 2048 + inst_ap & 0x00FF
            )
            pattern += b".."
            if inst_ap == 0x256:  # ruff:ignore[PLR2004]
                # because the length shown in SPP.SC.HK.XX.YY.ZZ_GWW.blk doesn't correspond to packet length
                # we just hard-code the length
                # As of 2020/06/08 there were only two different possible sizes of 0x256 packets 0x098d and 0x0a91
                pattern += b"(\x09\x8d|\x0a\x91)"
            else:
                pattern += struct.pack(
                    "2B", (lengths[inst_ap] & 0xFF00) >> 8, lengths[inst_ap] & 0x00FF
                )
            pattern += b"|"
        pattern = pattern[:-1]  # get rid of that last "|"
        pattern += b")"

        offset_bytes = (
            0  # we searched for beginning of CCSDS packets, so no offset necessary
        )

    # Find all occurrences of the beginning of a packet
    pkt_inds = np.array(
        [(m.start(0), m.end(0)) for m in re.finditer(pattern, bytestr, re.DOTALL)]
    )
    expected_lengths: dict[int, tuple[int, ...]] = {
        apid: (int(length) + 7,) for apid, length in lengths.items()
    } | {0x256: _LENGTHS_0X256}
    _check_packets(
        path,
        bytestr,
        # The pattern for PTP files starts 2 bytes into the PTP header
        candidates=[start - 2 if ptp else start for start, _ in pkt_inds],
        valid_apids=_spacecraft_apids(),
        check_packet=lambda start, length, problems: _check_spacecraft_packet(
            bytestr, start, length, expected_lengths, problems
        ),
        ptp=ptp,
    )
    if pkt_inds.size == 0:
        logger.warning("No packets found in %s", pathlib.Path(path).resolve())
        return data
    pkt_starts = pkt_inds[:, 0]

    # Loop through each packet beginning and decommutate it
    starttime = time.perf_counter()
    rejections: collections.Counter[str] = collections.Counter()
    for pointer in pkt_starts:
        rejection = _read_bytestr(
            bytestr, pointer + offset_bytes, data, apidformat, pktcnt
        )
        if rejection is not None:
            rejections[rejection] += 1

    _log_packet_summary(
        path, len(pkt_starts), pktcnt, rejections, time.perf_counter() - starttime
    )

    return data


class _PacketProblems:
    """
    Count the problems with the packets in an L0 file.

    Each problem is logged at the ``DEBUG`` level when it is found. The
    problems are then summarized with one warning for each kind, since a
    corrupted file can have thousands of them. A packet is counted once
    for each kind of problem, even if it is found in more than one way.
    """

    def __init__(self) -> None:
        self._starts: dict[str, set[int]] = {}
        self._first: dict[str, tuple[int, str]] = {}

    def add(self, start: int, problem: str, detail: str) -> None:
        """Record a problem with the packet that starts at byte ``start``."""
        logger.debug("Packet at byte %d: %s (%s)", start, problem, detail)
        self._starts.setdefault(problem, set()).add(start)
        self._first.setdefault(problem, (start, detail))

    def log_warnings(self, path: str | os.PathLike[str]) -> None:
        """Log a warning for each kind of problem."""
        for problem, starts in self._starts.items():
            start, detail = self._first[problem]
            logger.warning(
                "%s: %d in %s, first at byte %d (%s)",
                problem,
                len(starts),
                pathlib.Path(path).resolve(),
                start,
                detail,
            )


def _check_packets(  # ruff:ignore[PLR0913]
    path: str | os.PathLike[str],
    bytestr: bytes,
    *,
    candidates: Iterable[int],
    valid_apids: frozenset[int],
    check_packet: Callable[[int, int, _PacketProblems], None],
    ptp: bool = False,
) -> None:
    """
    Log warnings about invalid APIDs and packet lengths in an L0 file.

    Packets are decoded after searching for the headers of supported
    APIDs, which passes over any packet with an unexpected header. This
    function instead steps from each packet to the next, using the
    length in each header.

    Parameters
    ----------
    path : str or path-like
        Path to the L0 file, for the warnings.

    bytestr : bytes
        The contents of the L0 file.

    candidates : iterable of int
        The increasing positions where packets (or their PTP headers)
        were found by searching. After a packet header or length that
        cannot be right, checking resumes at the next of these.

    valid_apids : frozenset of int
        The APIDs that are allowed.

    check_packet : callable
        A function that is given the position and length in bytes of
        each packet with a valid APID, and the `_PacketProblems` to add
        any problems to.

    ptp : bool, optional
        If `True`, each packet is preceded by a PTP header.
    """
    problems = _PacketProblems()
    remaining = iter(candidates)
    offset = _PTP_HEADER_LENGTH if ptp else 0
    pointer: int | None = 0

    while pointer is not None and pointer < len(bytestr):
        start = pointer + offset
        header = _primary_header(bytestr, start)
        if header is None:
            problems.add(
                start, "Incomplete packet headers", "the file ends within the header"
            )
            break

        header_bits, apid, _, length = header
        if header_bits != _HEADER_BITS:
            problems.add(
                start,
                "Invalid packet headers",
                "the length of the previous packet may be wrong",
            )
            pointer = _next_candidate(remaining, pointer)
            continue

        is_valid = apid in valid_apids
        if not is_valid:
            _add_invalid_apid(problems, start, apid, length)

        if start + length > len(bytestr):
            _add_length_problem(
                problems, start, apid, length, f"{len(bytestr) - start} left in file"
            )
            pointer = _next_candidate(remaining, pointer)
            continue

        if is_valid:
            check_packet(start, length, problems)

        next_pointer = (
            _check_ptp_length(bytestr, pointer, apid, length, problems)
            if ptp
            else start + length
        )

        if not is_valid:
            # The length may be as wrong as the APID, so only use it if it
            # leads to another packet
            following = _primary_header(bytestr, next_pointer + offset)
            if following is not None and following[0] != _HEADER_BITS:
                pointer = _next_candidate(remaining, pointer)
                continue
        pointer = next_pointer

    problems.log_warnings(path)


def _check_ptp_length(
    bytestr: bytes, pointer: int, apid: int, length: int, problems: _PacketProblems
) -> int:
    """
    Check the length of a packet against the PTP header at ``pointer``.

    Returns the position of the next PTP header.
    """
    # A PTP header starts with the length of itself and the packet
    ptp_length = int.from_bytes(bytestr[pointer : pointer + 2])
    if ptp_length != length + _PTP_HEADER_LENGTH:
        _add_length_problem(
            problems,
            pointer + _PTP_HEADER_LENGTH,
            apid,
            length,
            f"{ptp_length - _PTP_HEADER_LENGTH} in PTP header",
        )
    # Always move forward, even if the PTP length is wrong
    return pointer + max(ptp_length, _PTP_HEADER_LENGTH)


def _primary_header(bytestr: bytes, start: int) -> tuple[int, int, int, int] | None:
    """
    Decode the 6-byte CCSDS primary header at ``start``.

    Returns the first five bits (the version, type, and secondary header
    flag), the APID, the group flags, and the length of the whole packet
    in bytes, or `None` if the file ends before the end of the header.
    """
    if start + _PRIMARY_HEADER_LENGTH > len(bytestr):
        return None
    word, sequence, data_length = struct.unpack_from(">HHH", bytestr, start)
    # The header has the number of bytes after the primary header, minus 1
    length = data_length + _PRIMARY_HEADER_LENGTH + 1
    return word >> 11, word & 0x7FF, sequence >> 14, length


def _next_candidate(candidates: Iterator[int], pointer: int) -> int | None:
    """Return the first candidate after ``pointer``, or `None`."""
    return next((start for start in candidates if start > pointer), None)


def _add_invalid_apid(
    problems: _PacketProblems, start: int, apid: int, length: int
) -> None:
    """Record that a packet has an APID that is not expected."""
    problems.add(
        start,
        f"Packets with invalid APID {apid:#05x}",
        f"{length} bytes in packet header",
    )


def _add_length_problem(
    problems: _PacketProblems, start: int, apid: int, length: int, expected: str
) -> None:
    """Record that a packet does not have the expected length."""
    problems.add(
        start,
        f"APID {apid:#05x} packets with an unexpected length",
        f"{length} bytes in packet header, but {expected}",
    )


def _check_instrument_packet(
    bytestr: bytes,
    start: int,
    length: int,
    layouts: dict[int, APID | None],
    problems: _PacketProblems,
) -> None:
    """
    Check the instrument packet inside of a SWEM wrapper packet.

    ``start`` and ``length`` are for the wrapper packet. Other packets,
    which are from the SWEM itself, are not checked further.
    """
    wrapper = _primary_header(bytestr, start)
    if wrapper is None or wrapper[1] not in _WRAPPER_APIDS:
        return

    # An instrument packet can be split among several wrapper packets.
    # Group flags of 1 mean the first part, 3 mean a packet that is not
    # split, and 0 and 2 mean later parts, which have no instrument header.
    group_flags = wrapper[2]
    if group_flags not in (1, 3):
        return

    inner_start = start + _WRAPPER_HEADER_LENGTH
    available = length - _WRAPPER_HEADER_LENGTH
    if available < _PRIMARY_HEADER_LENGTH:
        _add_length_problem(
            problems, start, wrapper[1], length, "too short for an instrument packet"
        )
        return

    inner = _primary_header(bytestr, inner_start)
    assert inner is not None  # ruff:ignore[S101]
    header_bits, apid, _, inner_length = inner
    if header_bits != _HEADER_BITS:
        problems.add(
            inner_start,
            "Invalid instrument packet headers",
            f"in an APID {wrapper[1]:#05x} wrapper packet",
        )
        return
    if apid not in _SWEAP_APIDS:
        _add_invalid_apid(problems, inner_start, apid, inner_length)

    if group_flags == 3 and inner_length != available:  # ruff:ignore[PLR2004]
        _add_length_problem(
            problems, inner_start, apid, inner_length, f"{available} in wrapper packet"
        )
        return

    layout = layouts.get(apid)
    if layout is not None and not _is_layout_length(layout, inner_length):
        _add_length_problem(
            problems, inner_start, apid, inner_length, "this does not fit its layout"
        )


def _is_layout_length(layout: APID, length: int) -> bool:
    """
    Return whether a packet of ``length`` bytes fits the layout of an SPC packet.

    A packet has either a fixed length, or a fixed part followed by a
    whole number of measurements and any padding needed to make the
    length a multiple of 4 bytes.
    """
    n_repeated = len(getattr(layout, "sw_data_vars", []))
    n_fixed = len(layout.bits) - n_repeated
    fixed = sum(layout.bits[:n_fixed]) // 8
    measurement = sum(layout.bits[n_fixed:]) // 8
    if not measurement:
        return length == fixed
    if length < fixed:
        return False
    extra = (length - fixed) % measurement
    return extra in (0, -(length - extra) % _SPC_PADDING)


def _check_spacecraft_packet(
    bytestr: bytes,
    start: int,
    length: int,
    expected_lengths: dict[int, tuple[int, ...]],
    problems: _PacketProblems,
) -> None:
    """Check the length of a spacecraft packet, if its APID is one that is read."""
    header = _primary_header(bytestr, start)
    if header is None:
        return
    apid = header[1]
    expected = expected_lengths.get(apid)
    if expected is not None and length not in expected:
        _add_length_problem(
            problems,
            start,
            apid,
            length,
            f"expected {' or '.join(str(n) for n in expected)}",
        )


def _spacecraft_apids() -> frozenset[int]:
    """
    Return the APIDs in any of the spacecraft housekeeping definition files.

    All of the files are used, rather than only the one for the date of
    the L0 file, because some APIDs are missing from the newer ones.
    """
    return frozenset(
        int(apid, 16)
        for blk_path in (data_dir / "sc_hk_def").glob("*.blk")
        for apid in re.findall(
            r"^SC_HK_0x([0-9A-F]{3})", blk_path.read_text(), re.MULTILINE
        )
    )


def _log_packet_summary(
    path: str | os.PathLike[str],
    npackets: int,
    pktcnt: list[dict[int, int]],
    rejections: collections.Counter[str],
    elapsed: float,
) -> None:
    """
    Log how many packets were read for each APID, and how many were
    rejected for each reason.

    The full path of the L0 file is logged, even if ``path`` is relative.
    """
    logger.info(
        "Read %d candidate packets from %s in %.2f s",
        npackets,
        pathlib.Path(path).resolve(),
        elapsed,
    )
    for apid, count in pktcnt[0].items():
        logger.info("APID %s: found %d packets", hex(apid), count)
    for apid, count in pktcnt[1].items():
        logger.info(
            "APID %s: skipped %d packets with no known layout", hex(apid), count
        )
    for reason, count in rejections.items():
        logger.info("Rejected %d packets: %s", count, reason)


def _read_bytestr(
    bytestr: bytes,
    pointer,  # ruff:ignore[ANN001]
    data: dict[int, dict[str, list]],
    apidformat,  # ruff:ignore[ANN001]
    pktcnt: list[dict[int, int]],
) -> str | None:
    """
    Decode the packet that starts at ``pointer`` and add it to ``data``.

    Returns the reason the packet was rejected, or `None` if it was not.
    Packets with an APID that has no layout are counted in ``pktcnt``
    rather than rejected.
    """
    # Parse the CCSDS header
    try:
        ccsds_head = _parse_ccsds_head(bytestr[pointer : pointer + 10])
    except ValueError:
        return _reject_packet(pointer, "full CCSDS header not present")
    apid = ccsds_head["CCSDS_ApID"]
    pkt_len = ccsds_head["CCSDS_PacketLen"]

    # Verify that the CCSDS header is valid
    if ccsds_head["CCSDS_Version"] != 0:
        return _reject_packet(pointer, "CCSDS version is invalid")

    if ccsds_head["CCSDS_PacketType"] != 0:
        return _reject_packet(pointer, "CCSDS type is invalid")

    if ccsds_head["CCSDS_SecHdrFlag"] != 1:
        return _reject_packet(pointer, "CCSDS secondary header flag is invalid")

    # Make sure the full packet is here
    if pointer + pkt_len + 7 > len(bytestr):
        return _reject_packet(pointer, "full CCSDS packet not available at end of file")

    # This packet only (no PTP header and no wrapper header (if they existed))
    thispkt = bytestr[pointer : pointer + pkt_len + 7]

    # make sure we know how to decom this packet
    if apid in apidformat.keys():  # ruff:ignore[SIM118]
        # count this as a good packet
        pktcnt[0][apid] += 1

        # parse the packet and add decommed values to data variable
        _parse_pkt(
            thispkt, data, apidformat, apid
        )  # could send this off to a parallel task?  Might try that if too slow this way

    elif apid in pktcnt[1].keys():  # ruff:ignore[SIM118]
        pktcnt[1][apid] += 1
    else:
        pktcnt[1][apid] = 1

    return None


def _reject_packet(pointer: int, reason: str) -> str:
    """Log at the ``DEBUG`` level why a packet was rejected, and return the reason."""
    logger.debug("Rejected packet at byte %d: %s", pointer, reason)
    return reason


def _parse_ccsds_head(bytestr: bytes) -> dict[str, int]:
    """
    Decode a 10-byte CCSDS packet header into its fields.

    Parameters
    ----------
    bytestr : bytes
        The header bytes. Only the first 10 bytes are used.

    Returns
    -------
    dict of str to int
        The header fields, with keys ``"CCSDS_Version"``,
        ``"CCSDS_PacketType"``, ``"CCSDS_SecHdrFlag"``, ``"CCSDS_ApID"``,
        ``"CCSDS_GroupFlags"``, ``"CCSDS_SeqCnt"``, ``"CCSDS_PacketLen"``,
        and ``"CCSDS_MET"``.

    Raises
    ------
    ValueError
        If ``bytestr`` is shorter than 10 bytes.

    Warns
    -----
    UserWarning
        If ``bytestr`` is longer than 10 bytes.

    Notes
    -----
    The first 6 bytes are the standard CCSDS primary header. The next
    4 bytes are read as the mission elapsed time (MET), in seconds, from
    the secondary header.
    """
    bytearr = struct.unpack("B" * len(bytestr), bytestr)

    exp_length = 10
    if len(bytearr) < exp_length:
        raise ValueError("CCSDS header is not as long as expected")  # ruff:ignore[EM101, TRY003]
    # For now, issue a warning when the bytearr is too long.
    # If bytearr being too long turns out to be normal and
    # expected behavior, we can remove this warning later,
    # or set it to the debug level of verbosity with a logger.
    if len(bytearr) > exp_length:
        warnings.warn(
            f"CCSDS header is {len(bytearr)} bytes long; only the first "
            f"{exp_length} bytes will be decoded",
            stacklevel=2,
        )

    head = {}
    head["CCSDS_Version"] = bytearr[0] >> 5
    head["CCSDS_PacketType"] = (bytearr[0] & 0b00010000) >> 4
    head["CCSDS_SecHdrFlag"] = (bytearr[0] & 0b00001000) >> 3
    head["CCSDS_ApID"] = 256 * (bytearr[0] & 0b00000111) + bytearr[1]
    head["CCSDS_GroupFlags"] = bytearr[2] >> 6
    head["CCSDS_SeqCnt"] = 256 * (bytearr[2] & 0b00111111) + bytearr[3]
    head["CCSDS_PacketLen"] = 256 * bytearr[4] + bytearr[5]
    head["CCSDS_MET"] = (
        2**24 * bytearr[6] + 2**16 * bytearr[7] + 2**8 * bytearr[8] + bytearr[9]
    )

    # return the dictionary
    return head


def _parse_pkt(  # ruff:ignore[C901, PLR0912]
    bytestr: bytes,
    data: dict[int, dict[str, list]],
    apidformat,  # ruff:ignore[ANN001]
    apid: int,
) -> None:
    """Parse one CCSDS packet"""  # ruff:ignore[D400]
    # The format for this APIDs packet list
    form = apidformat[apid]
    thisdat = data[apid]

    # Convert to a bit string
    bytearr = struct.unpack("B" * len(bytestr), bytestr)
    str_bin = f"{int.from_bytes(bytestr):0{8 * len(bytestr)}b}"

    # For SWEAP packets, we just have each mnemonic listed and each bit length
    # So we have to step through them in order
    # Take care of the variables in sw_data (the repeating bit of the packet) separately
    pointer = 0
    if hasattr(form, "sw_data_vars"):  # ruff:ignore[SIM108]
        sw_data_vars_len = len(form.sw_data_vars)
    else:
        sw_data_vars_len = 0

    """
	#This *might* be a faster way to parse values?
	#This will work for the non sw_data_vars variables,
	#but I haven't written anything for the sw_data_vars yet

	for i_bit, bit in enumerate(form.bits[0:len(form.bits)-sw_data_vars_len]):

		bytes = bytearr[form.bytestart[i_bit]:form.byteend[i_bit]+1] #the bytes that contain the value for this mnemonic
		valint = sum([bytes[len(bytes)-1-i]<<i*8 for i in range(len(bytes))]) #those bytes combined into single integer
		mask = 2**form.bits[i_bit]-1 << (7-form.bitend[i_bit])
		thisval = (valint & mask) >> (7-form.bitend[i_bit])

		#store in our data variable
		thisname = form.names[i_bit]
		thisdat[thisname].append(thisval)
	"""

    # SC packets are defined in a different format than SWEAP packets
    # Each mnemonic has a start byte, start bit, and length
    # Loop through each name
    if apid in [0x081, 0x262, 0x07B, 0x254, 0x257, 0x256]:
        for i_name, thisname in enumerate(form.names):
            startbit = 8 * form.startbyte[i_name] + (7 - form.startbit[i_name])
            endbit = startbit + form.bits[i_name]
            thisbin = str_bin[startbit:endbit]
            try:
                thisval = int(thisbin, 2)
            except ValueError:
                # The packet ends before this mnemonic, so thisbin is empty
                thisval = -999
            thisdat[thisname].append(thisval)
        return

    # If the full packet isn't here, then don't bother parsing
    if len(bytearr) * 8.0 < sum(form.bits):
        logger.debug("Skipped short APID %s packet", hex(apid))
        return

    for i_bit, bit in enumerate(form.bits[0 : len(form.bits) - sw_data_vars_len]):
        thisbin = str_bin[pointer : pointer + bit]
        thisname = form.names[i_bit]
        try:
            thisval = int(thisbin, 2)
        except ValueError as exc:
            msg = f"Could not decode {thisname} in an APID {hex(apid)} packet"
            raise RuntimeError(msg) from exc

        # store in our data variable
        thisdat[thisname].append(thisval)

        # advance the pointer
        pointer += bit

    # Read in the portion of the packet that repeats over and over (the data)
    if hasattr(form, "sw_data_vars"):
        # A dictionary to store the lists for this packet
        # Which will get appended to the lists from previous packets
        newdat = {}
        for key in form.sw_data_vars:
            newdat[key] = []

        n_vars = len(form.sw_data_vars)
        total_sw_data_length = np.sum(form.bits[-n_vars:])

        while (pointer + total_sw_data_length) <= len(str_bin):
            for i in range(n_vars):
                thisbin = str_bin[pointer : pointer + form.bits[-n_vars + i]]
                thisname = form.sw_data_vars[i]
                try:
                    thisval = int(thisbin, 2)
                except ValueError as exc:
                    msg = f"Could not decode {thisname} in an APID {hex(apid)} packet"
                    raise RuntimeError(msg) from exc
                newdat[thisname].append(thisval)
                pointer += form.bits[-n_vars + i]

        for key in form.sw_data_vars:
            thisdat[key].append(newdat[key])


class APID:
    """
    Store the bit layout of one packet type (APID).

    An empty instance is created by ``_get_layout`` or ``_get_layout_sc``,
    which then fill in the attributes from a telemetry definition file.

    Attributes
    ----------
    names : list of str
        Mnemonic (field name) of each field in the packet.

    bits : list of int
        Length of each field, in bits.

    bytestart, bitstart : list or numpy.ndarray of int
        Byte and bit position where each field starts. Set by
        ``_get_layout``.

    byteend, bitend : list or numpy.ndarray of int
        Byte and bit position where each field ends. Set by
        ``_get_layout``.

    startbyte, startbit : list of int
        Byte and bit position where each field starts, as listed in the
        spacecraft housekeeping definition file. Set by ``_get_layout_sc``.

    data : dict of str to list
        An empty list for each mnemonic. Set by ``_get_layout``.

    Notes
    -----
    ``_get_layout`` and ``_get_layout_sc`` also add an ``apid`` attribute
    (the APID as an int). ``_get_layout`` adds a ``sw_data_vars``
    attribute (a list of mnemonics in the science data block) for
    packets that have one.
    """

    apid: int
    sw_data_vars: list[str]

    def __init__(self) -> None:
        self.names: list[str] = []
        self.bits: list[int] = []
        self.bytestart = []
        self.bitstart = []
        self.byteend = []
        self.bitend = []
        self.data: dict[str, list] = {}
        self.startbyte: list[int] = []
        self.startbit: list[int] = []


def _get_layout(apid: int) -> APID | None:
    """
    Read the bit layout for one SWEAP APID from ``sweap_tlm.blk``.

    Parameters
    ----------
    apid : int
        The APID to look up, such as ``0x352``.

    Returns
    -------
    apid_obj or None
        The layout of each field in the packet, or `None` if the APID
        is not found in the file.

    Raises
    ------
    RuntimeError
        If ``sweap_tlm.blk`` cannot be read, or if a line in the
        section for this APID cannot be parsed.

    Notes
    -----
    The file ``sweap_tlm.blk`` is read from the package data directory,
    ``src/pyfaradaycup/data/``.
    """
    blk_path = data_dir / "sweap_tlm.blk"
    try:
        with blk_path.open() as file:
            lines = file.readlines()
    except OSError as exc:
        msg = f"Unable to read {blk_path}"
        raise RuntimeError(msg) from exc
    for i, line in enumerate(lines):
        if line[0:8] == f"APID_{hex(apid)[2:].zfill(3)}".upper():  # ruff:ignore[FURB116]
            logger.debug("Found layout for APID %s in %s", hex(apid), blk_path)
            thisapid = APID()
            thisapid.apid = apid
            line = (  #  ruff:ignore[PLW2901]
                ""  # so that the while loop will start out ok
            )
            while line[0:4] != "APID":
                i += 1  # ruff:ignore[PLW2901]
                line = lines[i]  # ruff:ignore[PLW2901]
                try:
                    if line.strip()[0] not in ["(", "{", "}", ")"]:
                        pieces = re.split(",|;", line.strip())
                        thisapid.names.append(pieces[0].strip())
                        thisapid.bits.append(int(pieces[3].strip()))
                        thisapid.data[pieces[0].strip()] = []
                        if hasattr(thisapid, "sw_data_vars"):
                            thisapid.sw_data_vars.append(thisapid.names[-1])
                    elif (line.strip()[0:9] == "( SW_DATA") | (
                        line.strip()[0:12] == "( SW_SPC_SCI"
                    ):
                        thisapid.sw_data_vars = []
                except IndexError:
                    break
                except ValueError as exc:
                    msg = (
                        f"Could not parse line {i + 1} of {blk_path}: {line.strip()!r}"
                    )
                    raise RuntimeError(msg) from exc

            start = np.array(
                [0] + [sum(thisapid.bits[0:i]) for i in range(1, len(thisapid.bits))]
            )
            length = np.array(thisapid.bits) - 1
            thisapid.bytestart = np.floor(start / 8.0).astype(int)
            thisapid.bitstart = start - 8 * thisapid.bytestart.astype(int)
            endbits = start + length
            thisapid.byteend = np.floor(endbits / 8.0).astype(int)
            thisapid.bitend = endbits - 8 * thisapid.byteend.astype(int)

            return thisapid

    # if we didn't find that APID
    logger.error("Did not find APID %s in %s", hex(apid), blk_path)
    return None


def _get_layout_sc(  # ruff:ignore[C901]
    apid: int,
    *,
    filename: str | os.PathLike[str] | None = None,
) -> tuple[APID, int] | None:
    """
    Read the bit layout for one spacecraft housekeeping APID.

    Parameters
    ----------
    apid : int
        The APID to look up.

    filename : str or path-like
        Path to the spacecraft housekeeping telemetry definition
        (``.blk``) file. Although it has a default of `None`, it must be
        provided.

    Returns
    -------
    tuple or None
        A tuple containing the layout of each field in the packet (an
        `apid_obj`) and the packet length from the file's
        ``Block[...]`` line (an `int`), or `None` if the APID is not
        found in the file.

    Raises
    ------
    ValueError
        If ``filename`` is not provided.

    RuntimeError
        If the file cannot be read, or if a line in the section for
        this APID cannot be parsed.

    Notes
    -----
    The APID section in the file starts with a line like
    ``SC_HK_0x<APID>``. Fields written as ``mnemonic[N]`` are treated
    as ``N`` bytes long (``8 * N`` bits).
    """
    if filename is None:
        raise ValueError("Please supply filename")  # ruff:ignore[EM101, TRY003]
    try:
        with pathlib.Path(filename).open() as file:
            lines = file.readlines()
    except OSError as exc:
        msg = f"Unable to read the spacecraft housekeeping definition file {filename}"
        raise RuntimeError(msg) from exc
    logger.debug("Using spacecraft housekeeping definition file %s", filename)

    for i, line in enumerate(lines):
        if line[0:11] == f"SC_HK_0x{hex(apid)[2:].zfill(3).upper()}":  # ruff:ignore[FURB116]
            logger.debug("Found layout for APID %s in %s", hex(apid), filename)
            thisapid = APID()
            thisapid.apid = apid

            line = ""  # ruff:ignore[PLW2901]
            while line[0:4] != "SC_H":
                i += 1  # ruff:ignore[PLW2901]
                line = lines[i].strip()  # ruff:ignore[PLW2901]
                if line[0:8] == "( Block[":
                    length = int(line.split("[")[1].split("]")[0])
                try:
                    if line[0] not in ["(", "{", "}", ")"]:
                        pieces = re.split(",|;", line)
                        # for some reason packet definitions with many bytes look like "mnemonic[32], x, y, z (for 32 byte long packet), rather than having the bit length actually show 8*32 bits
                        if pieces[0][-1] == "]":
                            bitlength = 8 * int(pieces[0].split("[")[1].split("]")[0])
                            pieces[3] = str(bitlength)
                            pieces[0] = pieces[0].split("[")[0]
                        thisapid.names.append(pieces[0].strip())
                        thisapid.startbyte.append(int(pieces[1].strip()))
                        thisapid.startbit.append(int(pieces[2].strip()))
                        thisapid.bits.append(int(pieces[3].strip()))
                except IndexError:
                    break
                except ValueError as exc:
                    msg = f"Could not parse line {i + 1} of {filename}: {line!r}"
                    raise RuntimeError(msg) from exc
            return (thisapid, length)
    # if we didn't find that APID
    logger.error("Did not find APID %s in %s", hex(apid), filename)
    return None
