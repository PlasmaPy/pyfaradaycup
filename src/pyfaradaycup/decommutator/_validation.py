"""Find invalid packets and corrupted regions in L0 files."""

from __future__ import annotations

__all__ = ["Finding", "Severity", "ValidationResult", "validate_l0"]

import collections
import dataclasses
import datetime
import enum
import functools
import itertools
import logging
import pathlib
import re
import struct
from typing import TYPE_CHECKING

from pyfaradaycup._paths import data_dir
from pyfaradaycup.decommutator.ccsds_reader import (
    APID,
    _file2bytestr,
    _get_layout,
    _get_layout_sc,
    _spacecraft_definition_file,
)

if TYPE_CHECKING:
    import os
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

# The APIDs of the SWEM wrapper packets that contain instrument packets
_WRAPPER_APIDS = range(0x348, 0x351)

# The APIDs of the SPC packets that are read from instrument files
_SPC_APIDS = (0x351, 0x352, 0x353, 0x354, 0x35E, 0x35F)

# The APIDs of the SPC packets with the integration and settling times,
# and the byte where these two fields start in all of them
_SPC_SCIENCE_APIDS = (0x351, 0x352, 0x353, 0x354)
_SPC_TIMING_START = 12

# The APIDs of the spacecraft packets that are read from spacecraft files
_SPACECRAFT_APIDS = (0x081, 0x262, 0x07B, 0x254, 0x257, 0x256)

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

# The lengths in bytes of a CCSDS primary header, of that header and the
# mission elapsed time (MET) after it, of the header of a SWEM wrapper
# packet, and of a PTP header
_PRIMARY_HEADER_LENGTH = 6
_HEADER_LENGTH = 10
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

# This many zeros in a row, where there should be a header, are taken to
# be a region that was filled with zeros
_ZEROS = bytes(16)

# How many more packets must follow a packet header that was found by
# searching, so that data that looks like a header is not mistaken for one
_PACKETS_TO_CONFIRM = 2


# The number of values that the sequence count can have before it
# starts again from zero
_SEQUENCE_COUNTS = 2**14

# Mission elapsed time (MET) is in seconds since the start of 2010, to
# within the leap seconds and clock drift that do not matter here
_MET_EPOCH = datetime.datetime(2010, 1, 1, tzinfo=datetime.UTC)
_LAUNCH_DATE = datetime.datetime(2018, 8, 12, tzinfo=datetime.UTC)
_FIRST_MET = int((_LAUNCH_DATE - _MET_EPOCH).total_seconds())

# The MET of packets that were made before the clock was set
_UNSET_METS = (0, 0xFFFFFFFF)

# The names of L0 files from the solid state recorder start with a MET
_FILENAME_MET_PATTERN = re.compile(r"([0-9]{10})_[0-9]+_[A-Z]{2}")

# The first time in a file is usually within this many seconds of the
# time in its name
_FILENAME_MET_TOLERANCE = 10


class Severity(enum.StrEnum):
    """How serious a problem with an L0 file is."""

    ERROR = "error"
    """Data were lost or cannot be decoded."""

    WARNING = "warning"
    """Something is unexpected, but it may not mean that the file is corrupted."""

    INFO = "info"
    """Something is worth knowing, but is common in good files."""


# The severity and description of each code. A code must never be reused
# for something else, since scripts may depend on it.
_CODES: dict[str, tuple[Severity, str]] = {
    "F001": (Severity.ERROR, "File cannot be read or decompressed"),
    "F002": (Severity.WARNING, "File is empty"),
    "F003": (Severity.ERROR, "No packets recognized"),
    "F004": (Severity.ERROR, "File ends inside a packet"),
    "F005": (Severity.ERROR, "Region filled with zeros"),
    "F006": (Severity.ERROR, "Region that cannot be decoded"),
    "F007": (Severity.INFO, "First time differs from filename"),
    "H101": (Severity.ERROR, "Invalid CCSDS version"),
    "H102": (Severity.ERROR, "Invalid packet type"),
    "H103": (Severity.ERROR, "Invalid secondary header flag"),
    "H104": (Severity.WARNING, "Incomplete group of split packets"),
    "H110": (Severity.ERROR, "Corrupted packet header"),
    "A201": (Severity.ERROR, "Unknown APID"),
    "A202": (Severity.WARNING, "APID from another kind of L0 file"),
    "L301": (Severity.ERROR, "Packet too short for its headers"),
    "L302": (Severity.WARNING, "Length does not match SWEM wrapper"),
    "L303": (Severity.ERROR, "Length does not match PTP header"),
    "L304": (Severity.WARNING, "Length does not fit packet definition"),
    "S401": (Severity.INFO, "Gap in sequence counts"),
    "S402": (Severity.WARNING, "Repeated sequence count"),
    "S403": (Severity.INFO, "Sequence count out of order"),
    "T501": (Severity.WARNING, "Impossible time"),
    "T502": (Severity.INFO, "Time earlier than previous packet"),
    "T503": (Severity.WARNING, "Wrapper packet earlier than packet inside it"),
    "C601": (Severity.WARNING, "IT+ST is not a power of 2"),
}


@dataclasses.dataclass(frozen=True)
class Finding:
    """One problem that `validate_l0` found in an L0 file."""

    # Each field is documented in a docstring below it rather than in an
    # Attributes section, as in DecommutationResult.

    code: str
    """The code for the kind of problem, like ``"F005"``."""

    start: int
    """
    The position in bytes where the problem starts, after any
    decompression.
    """

    end: int
    """The position in bytes just after the problem."""

    message: str
    """The details of this problem."""

    apid: int | None = None
    """The APID of the packet with the problem, if there is one."""

    symptoms: tuple[str, ...] = ()
    """
    The codes of other problems that were found, but which are most
    likely caused by this one.
    """

    met_before: int | None = None
    """
    The mission elapsed time in seconds of the last packet before the
    problem, or `None` if there is none. For SWEAP instrument files, this
    is the time of the wrapper packet.
    """

    met_after: int | None = None
    """
    The mission elapsed time in seconds of the first packet after the
    problem, or `None` if there is none.
    """

    @property
    def severity(self) -> Severity:
        """How serious the problem is."""
        return _CODES[self.code][0]

    @property
    def description(self) -> str:
        """The kind of problem that ``code`` stands for."""
        return _CODES[self.code][1]

    def to_dict(self) -> dict[str, object]:
        """
        Return the problem as a dictionary that can be serialized as JSON.

        Returns
        -------
        dict of str to object
            Every field, ``severity``, and ``description``. The APID is
            converted to a string like ``"0x35E"``.
        """
        return {
            "code": self.code,
            "severity": str(self.severity),
            "description": self.description,
            "message": self.message,
            "apid": None if self.apid is None else f"0x{self.apid:03X}",
            "start": self.start,
            "end": self.end,
            "symptoms": list(self.symptoms),
            "met_before": self.met_before,
            "met_after": self.met_after,
        }


@dataclasses.dataclass(frozen=True)
class ValidationResult:
    """What `validate_l0` found in one L0 file."""

    l0file: pathlib.Path
    """The L0 file that was checked."""

    size: int
    """The size of the L0 file in bytes, after any decompression."""

    packet_counts: dict[int, int]
    """
    The number of packets with each APID that is expected in this kind
    of file, except those damaged by a region that cannot be decoded.
    Packets inside of SWEM wrapper packets are counted separately from
    the wrapper packets.
    """

    findings: tuple[Finding, ...]
    """The problems that were found, in order of position."""

    @property
    def has_errors(self) -> bool:
        """Whether any of the problems is an error, rather than a warning."""
        return any(finding.severity == Severity.ERROR for finding in self.findings)

    def to_dict(self) -> dict[str, object]:
        """
        Return the result as a dictionary that can be serialized as JSON.

        Returns
        -------
        dict of str to object
            Every field and ``has_errors``. The path is converted to a
            string, and APIDs to strings like ``"0x35E"``.
        """
        return {
            "l0file": str(self.l0file),
            "size": self.size,
            "has_errors": self.has_errors,
            "packet_counts": {
                f"0x{apid:03X}": count
                for apid, count in sorted(self.packet_counts.items())
            },
            "findings": [finding.to_dict() for finding in self.findings],
        }


def validate_l0(
    l0file: str | os.PathLike[str],
    *,
    spacecraft: bool = False,
    ptp: bool = False,
    gzip: bool = False,
) -> ValidationResult:
    """
    Find invalid packets and corrupted regions in an L0 file.

    Parameters
    ----------
    l0file : str or path-like
        Path to the L0 file.

    spacecraft : bool, optional
        If `True`, the file has spacecraft housekeeping packets rather
        than SWEAP instrument packets.

    ptp : bool, optional
        If `True`, each packet is preceded by a PTP header. Ignored
        unless ``spacecraft`` is `True`.

    gzip : bool, optional
        If `True`, read the file as gzip-compressed.

    Returns
    -------
    ValidationResult
        The problems that were found, and the number of packets. A file
        that cannot be read is reported as a problem rather than raising
        an exception.

    Notes
    -----
    Each header, APID, and length is checked while stepping from one
    packet to the next. When the next packet is not where it should be,
    checking resumes at the next position that has several packets in a
    row.

    When one fault causes several problems, only the most likely cause
    is reported, and the codes of the others are in its ``symptoms``.

    Examples
    --------
    >>> from pyfaradaycup.decommutator import validate_l0
    >>> result = validate_l0("0523462910_4_EA")  # doctest: +SKIP
    >>> result.has_errors  # doctest: +SKIP
    False
    """
    path = pathlib.Path(l0file)
    try:
        contents = _file2bytestr(path, gzip=gzip)
    except RuntimeError as exc:
        reason = f"{exc.__cause__ or exc}"
        return ValidationResult(path, 0, {}, (Finding("F001", 0, 0, reason),))
    if not contents:
        return ValidationResult(
            path, 0, {}, (Finding("F002", 0, 0, "the file has 0 bytes"),)
        )

    checker: _PacketChecker
    if spacecraft:
        checker = _SpacecraftChecker(path, contents, ptp=ptp)
    else:
        checker = _InstrumentChecker(contents)
    checker.check()
    findings = checker.findings + _check_filename(path, checker.first_met)
    packet_counts = {a: n for a, n in checker.packet_counts.items() if n}
    # A damaged packet has a count of 0, but was still recognized
    if not checker.packet_counts and all(f.code != "A202" for f in findings):
        # Any other problems are because it is not this kind of file
        findings = [
            Finding(
                "F003",
                0,
                len(contents),
                "the file may be corrupted, or not an L0 file of this kind",
                symptoms=_unique(f.code for f in findings),
            )
        ]
    return ValidationResult(
        path,
        len(contents),
        packet_counts,
        tuple(sorted(findings, key=lambda finding: finding.start)),
    )


def _check_filename(path: pathlib.Path, first_met: int | None) -> list[Finding]:
    """Compare the time in the name of an L0 file with its first packet."""
    match = _FILENAME_MET_PATTERN.fullmatch(path.name)
    if match is None or first_met is None:
        return []
    difference = first_met - int(match[1])
    if abs(difference) <= _FILENAME_MET_TOLERANCE:
        return []
    message = f"the MET of the first packet is {first_met}, or {difference:+d} s"
    return [Finding("F007", 0, 0, message)]


def _unique(codes: Iterable[str]) -> tuple[str, ...]:
    """Return the codes without duplicates, in their original order."""
    return tuple(dict.fromkeys(codes))


def _group_findings(
    findings: Iterable[Finding],
) -> dict[tuple[str, int | None], list[Finding]]:
    """
    Group problems by code and APID.

    A corrupted file can have thousands of problems of the same kind, so
    they are reported together.
    """
    groups: dict[tuple[str, int | None], list[Finding]] = {}
    for finding in findings:
        groups.setdefault((finding.code, finding.apid), []).append(finding)
    return groups


def _log_findings(result: ValidationResult) -> None:
    """
    Log one message for each kind of problem in an L0 file.

    Errors are logged as warnings, since they do not stop an L0 file from
    being converted. Each problem is also logged at the ``DEBUG`` level,
    except for those that are common in good files.
    """
    path = result.l0file.resolve()
    for finding in result.findings:
        if finding.severity == Severity.INFO:
            continue
        logger.debug(
            "%s at bytes %d-%d: %s (%s)",
            finding.code,
            finding.start,
            finding.end,
            finding.description,
            finding.message,
        )
    for (code, apid), group in _group_findings(result.findings).items():
        first = group[0]
        logger.log(
            logging.INFO if first.severity == Severity.INFO else logging.WARNING,
            "%s %s%s: %d in %s, first at byte %d (%s)",
            code,
            first.description,
            "" if apid is None else f" (APID {apid:#05x})",
            len(group),
            path,
            first.start,
            first.message,
        )


def _primary_header(contents: bytes, start: int) -> tuple[int, int, int, int] | None:
    """
    Decode the 6-byte CCSDS primary header at ``start``.

    Returns the first five bits (the version, type, and secondary header
    flag), the APID, the group flags, and the length of the whole packet
    in bytes, or `None` if the file ends before the end of the header.
    """
    if start + _PRIMARY_HEADER_LENGTH > len(contents):
        return None
    word, sequence, data_length = struct.unpack_from(">HHH", contents, start)
    # The header has the number of bytes after the primary header, minus 1
    length = data_length + _PRIMARY_HEADER_LENGTH + 1
    return word >> 11, word & 0x7FF, sequence >> 14, length


def _header_problems(header_bits: int) -> list[str]:
    """Return the code for each field that is invalid in the first five bits."""
    if header_bits == _HEADER_BITS:
        return []
    problems = []
    if header_bits >> 2:
        problems.append("H101")
    if header_bits & 0b10:
        problems.append("H102")
    if not header_bits & 0b1:
        problems.append("H103")
    return problems


class _PacketChecker:
    """
    Step through the packets in the contents of an L0 file.

    Subclasses define which APIDs are expected, and check each packet
    further with ``check_packet``.

    A pointer is the position where a packet starts, including the PTP
    header before it if there is one.
    """

    def __init__(
        self,
        contents: bytes,
        *,
        valid_apids: frozenset[int],
        other_apids: frozenset[int],
        ptp: bool = False,
    ) -> None:
        self.contents = contents
        self.valid_apids = valid_apids
        self.other_apids = other_apids - valid_apids
        self.ptp = ptp
        self.offset = _PTP_HEADER_LENGTH if ptp else 0
        self.findings: list[Finding] = []
        self.packet_counts: collections.Counter[int] = collections.Counter()
        # The APIDs that were counted for the latest packet, which are more
        # than one for a packet inside of a wrapper packet
        self._counted: list[int] = []
        # The latest time, and whether it is from the packet being checked
        self._met: int | None = None
        self._met_is_new = False
        self.first_met: int | None = None
        now = datetime.datetime.now(datetime.UTC)
        # Allow for the clock of this computer being a day behind
        self._last_met = int((now - _MET_EPOCH).total_seconds()) + 86400
        # The sequence count and MET of the latest packet with each APID,
        # with whether the packet was in a wrapper packet
        self._latest: dict[tuple[int, bool], tuple[int, int | None]] = {}
        # The index of the first finding that needs the MET of a later packet
        self._needs_met = 0

    def check_packet(self, start: int, length: int) -> None:
        """Check a packet with an expected APID."""
        raise NotImplementedError

    def reset(self) -> None:
        """Forget about earlier packets, after a region was skipped."""
        self._latest.clear()

    def check(self) -> None:
        """Check every packet in the file."""
        pointer = 0
        # The position of the previous packet, if this one is next to it
        previous: int | None = None
        while pointer < len(self.contents):
            met_before = self._met
            self._met_is_new = False
            n_earlier = len(self.findings)
            following = self._check_next(pointer, previous)
            if following is None:
                # The skipped region can replace earlier findings
                n_earlier = min(n_earlier, len(self.findings) - 1)
            self._add_times(n_earlier, met_before)
            if following is None:
                previous = None
                pointer = self.findings[-1].end
            else:
                previous = pointer
                pointer = following

    def _add_times(self, n_earlier: int, met_before: int | None) -> None:
        """
        Add the times of the packets before and after each problem.

        The first ``n_earlier`` findings are from before the latest packet
        or region, and ``met_before`` is the latest time before it.
        """
        self._needs_met = min(self._needs_met, n_earlier)
        if self._met_is_new:
            for i in range(self._needs_met, n_earlier):
                self.findings[i] = dataclasses.replace(
                    self.findings[i], met_after=self._met
                )
            self._needs_met = n_earlier
        for i in range(n_earlier, len(self.findings)):
            self.findings[i] = dataclasses.replace(
                self.findings[i], met_before=met_before
            )

    def _check_next(self, pointer: int, previous: int | None) -> int | None:
        """
        Check the packet at ``pointer``.

        Returns the position of the next packet, or `None` if a region
        was skipped, which is then the last finding.
        """
        start = pointer + self.offset
        if self._is_zeros(pointer, len(self.contents)):
            self._skip_zeros(pointer, previous)
            return None

        header = _primary_header(self.contents, start)
        if header is None:
            self._skip(
                "F004", pointer, len(self.contents), "the file ends within the header"
            )
            return None

        header_bits, apid, _, length = header
        problems = _header_problems(header_bits)
        header_is_bad = bool(problems)
        if apid not in self.valid_apids and apid not in self.other_apids:
            problems.append("A201")
        following = self._following(pointer, start, length)

        if following > len(self.contents):
            self._skip_unusable_length(pointer, previous, problems, apid, length)
            return None
        if len(problems) > 1 or (
            problems and not self._leads_to_packet(following, strict=header_is_bad)
        ):
            # The length is probably wrong too, so it cannot be used to
            # find the next packet
            self._skip_region(pointer, previous, problems)
            return None

        if problems:
            self.findings.append(
                Finding(
                    problems[0],
                    start,
                    start + length,
                    f"{length} bytes in packet header",
                    apid=None if header_is_bad else apid,
                )
            )
            return following

        self._check_length(pointer, start, apid, length)
        return following

    def _check_length(self, pointer: int, start: int, apid: int, length: int) -> None:
        """Check a packet with a valid header."""
        if length < _HEADER_LENGTH:
            self.add("L301", start, length, apid, f"{length} bytes in packet header")
            return
        met = self._check_order(start, length, apid)
        if met is not None:
            self._set_met(met)
        if apid in self.other_apids:
            self.add("A202", start, length, apid, f"{length} bytes in packet header")
            return
        self._counted.clear()
        self._count(apid)
        if self.ptp:
            # A PTP header starts with the length of itself and the packet
            expected = (
                int.from_bytes(self.contents[pointer : pointer + 2])
                - _PTP_HEADER_LENGTH
            )
            if expected != length:
                self.add(
                    "L303",
                    start,
                    length,
                    apid,
                    f"{length} bytes in packet header, but {expected} in PTP header",
                )
                return
        self.check_packet(start, length)

    def _check_order(
        self, start: int, length: int, apid: int, *, in_wrapper: bool = False
    ) -> int | None:
        """
        Check the sequence count and time of a packet.

        They are compared with the previous packet with the same APID.
        Returns the MET, or `None` if it is impossible or was not set.
        """
        word, met = struct.unpack_from(">HxxI", self.contents, start + 2)
        count = word % _SEQUENCE_COUNTS
        problems = {}
        possible_met = met if _FIRST_MET <= met <= self._last_met else None
        if possible_met is None and met not in _UNSET_METS:
            problems["T501"] = f"MET {met}"

        key = (apid, in_wrapper)
        latest = self._latest.get(key)
        self._latest[key] = (count, possible_met)
        if latest is not None:
            latest_count, latest_met = latest
            step = (count - latest_count) % _SEQUENCE_COUNTS
            # The count of the first packets after a restart can stay at 0
            if step == 0 and count != 0:
                same = "the same" if possible_met == latest_met else "a different"
                problems["S402"] = f"count {count}, with {same} time"
            elif step >= _SEQUENCE_COUNTS // 2:
                problems["S403"] = f"count {count} after {latest_count}"
            if possible_met is not None and latest_met is not None and met < latest_met:
                problems["T502"] = f"{latest_met - met} s earlier"
            if 1 < step < _SEQUENCE_COUNTS // 2:
                problems["S401"] = f"{step - 1} missing before count {count}"

        if problems:
            code, *symptoms = problems
            self.findings.append(
                Finding(
                    code,
                    start,
                    start + length,
                    problems[code],
                    apid=apid,
                    symptoms=tuple(symptoms),
                )
            )
        return possible_met

    def add(self, code: str, start: int, length: int, apid: int, message: str) -> None:
        """Record a problem with one packet."""
        self.findings.append(Finding(code, start, start + length, message, apid=apid))

    def _count(self, apid: int) -> None:
        """Count a packet, or a packet inside of it."""
        self.packet_counts[apid] += 1
        self._counted.append(apid)

    def _set_met(self, met: int) -> None:
        """Remember the time of a valid packet."""
        self._met = met
        self._met_is_new = True
        if self.first_met is None:
            self.first_met = met

    def _following(self, pointer: int, start: int, length: int) -> int:
        """Return the position where the next packet should be."""
        if self.ptp:
            ptp_length = int.from_bytes(self.contents[pointer : pointer + 2])
            # Always move forward, even if the PTP length is wrong
            return pointer + max(ptp_length, _PTP_HEADER_LENGTH)
        return start + length

    def _leads_to_packet(self, pointer: int, *, strict: bool) -> bool:
        """
        Return whether there is a packet header at ``pointer``.

        The end of the file also counts. If ``strict``, then the APID has
        to be known.
        """
        header = _primary_header(self.contents, pointer + self.offset)
        if header is None:
            return pointer <= len(self.contents)
        return header[0] == _HEADER_BITS and (
            not strict or header[1] in self.valid_apids or header[1] in self.other_apids
        )

    def _is_zeros(self, start: int, end: int) -> bool:
        """Return whether there are only zeros after ``start``, up to ``_ZEROS``."""
        region = self.contents[start : min(end, start + len(_ZEROS))]
        return len(region) >= _PRIMARY_HEADER_LENGTH and not any(region)

    def _skip_zeros(self, pointer: int, previous: int | None) -> None:
        """Skip a region of zeros where there should be a packet."""
        start = pointer
        message = ""
        if previous is not None:
            packet = self.contents[previous:pointer]
            zeros = len(packet) - len(packet.rstrip(b"\x00"))
            # A packet can end with a few zeros without being damaged
            if zeros >= len(_ZEROS):
                start = pointer - zeros
                message = f", including the end of the packet at byte {previous}"
        end = self._next_packet(pointer)
        self._skip(
            "F005",
            start,
            end,
            f"{end - start} bytes{message}",
            symptoms=self._discard_packet(previous) if start < pointer else (),
        )

    def _skip_unusable_length(
        self,
        pointer: int,
        previous: int | None,
        problems: list[str],
        apid: int,
        length: int,
    ) -> None:
        """Skip a packet with a length that goes past the end of the file."""
        end = self._next_packet(pointer + 1)
        left = len(self.contents) - pointer - self.offset
        message = f"{length} bytes in packet header, but {left} left in file"
        if problems:
            self._skip_region(pointer, previous, problems)
        elif end == len(self.contents):
            self._skip("F004", pointer, end, message, apid=apid)
        else:
            self._skip("F006", pointer, end, message, apid=apid)

    def _skip_region(
        self, pointer: int, previous: int | None, problems: list[str]
    ) -> None:
        """Skip to the next packet after a header that is not usable."""
        # If the length of the previous packet is wrong, there can be a
        # packet before this position
        end = self._next_packet((pointer if previous is None else previous) + 1)
        earlier = [
            finding.code
            for finding in self.findings
            if previous is not None and finding.start >= previous
        ]
        if previous is not None and (
            end <= pointer or {"L301", "L302", "L303"} & set(earlier)
        ):
            self._skip(
                "F006",
                previous,
                end,
                f"the length of the packet at byte {previous} is probably wrong",
                symptoms=self._discard_packet(previous) + tuple(problems),
            )
        else:
            self._skip(
                "H110",
                pointer,
                end,
                f"{end - pointer} bytes skipped",
                symptoms=tuple(problems),
            )

    def _skip(  # ruff:ignore[PLR0913]
        self,
        code: str,
        start: int,
        end: int,
        message: str,
        *,
        apid: int | None = None,
        symptoms: tuple[str, ...] = (),
    ) -> None:
        """Record a region that cannot be decoded, which ends at ``end``."""
        self.findings.append(
            Finding(code, start, end, message, apid=apid, symptoms=_unique(symptoms))
        )
        self.reset()

    def _discard_packet(self, previous: int | None) -> tuple[str, ...]:
        """
        Remove the count of the packet at ``previous``, which is damaged,
        and the problems found with it, and return their codes.
        """
        self.packet_counts.subtract(self._counted)
        self._counted.clear()
        codes = []
        while (
            previous is not None
            and self.findings
            and self.findings[-1].start >= previous
        ):
            codes.append(self.findings.pop().code)
        return tuple(reversed(codes))

    def _next_packet(self, pointer: int) -> int:
        """
        Return the position of the next packet, or the end of the file.

        A packet is found by searching for an expected header that is
        followed by more packets.
        """
        by_first_byte: dict[int, bytes] = {}
        for apid in sorted(self.valid_apids):
            word = (_HEADER_BITS << 11 | apid).to_bytes(2)
            by_first_byte[word[0]] = by_first_byte.get(word[0], b"") + word[1:]
        header = b"|".join(
            re.escape(bytes([first])) + b"[" + re.escape(second) + b"]"
            for first, second in by_first_byte.items()
        )
        # Bytes 2 to 4 of a PTP header are always the same
        ptp = b"..\x03\x00\xbb.{12}" if self.ptp else b""
        # A lookahead is used so that overlapping matches are found
        pattern = re.compile(b"(?=" + ptp + b"(?:" + header + b"))", re.DOTALL)
        for match in pattern.finditer(self.contents, pointer):
            if self._is_packet(match.start()):
                return match.start()
        return len(self.contents)

    def _is_packet(self, pointer: int) -> bool:
        """Return whether there are several packets in a row at ``pointer``."""
        for _ in range(_PACKETS_TO_CONFIRM + 1):
            if pointer == len(self.contents):
                return True
            header = _primary_header(self.contents, pointer + self.offset)
            if header is None or not self._leads_to_packet(pointer, strict=True):
                return False
            following = self._following(pointer, pointer + self.offset, header[3])
            if following <= pointer + self.offset or following > len(self.contents):
                return False
            pointer = following
        return True


class _InstrumentChecker(_PacketChecker):
    """Check the packets in a SWEAP instrument L0 file."""

    def __init__(self, contents: bytes) -> None:
        super().__init__(
            contents, valid_apids=_SWEAP_APIDS, other_apids=_spacecraft_apids()
        )
        self._layouts = {apid: _get_layout(apid) for apid in _SPC_APIDS}
        # Whether each wrapper APID is between the first and last parts
        # of a packet that was split. An APID is missing before its first
        # packet, because a packet can be split between two files.
        self._in_group: dict[int, bool] = {}

    def reset(self) -> None:
        """Forget about earlier packets, after a region was skipped."""
        super().reset()
        self._in_group.clear()

    def check_packet(self, start: int, length: int) -> None:
        """
        Check the instrument packet inside of a SWEM wrapper packet.

        ``start`` and ``length`` are for the wrapper packet. Other
        packets, which are from the SWEM itself, are not checked further.
        """
        wrapper = _primary_header(self.contents, start)
        if wrapper is None or wrapper[1] not in _WRAPPER_APIDS:
            return
        _, wrapper_apid, group_flags, _ = wrapper

        self._check_group(start, length, wrapper_apid, group_flags)
        # Group flags of 1 mean the first part, 3 mean a packet that is not
        # split, and 0 and 2 mean later parts, which have no instrument header.
        if group_flags not in (1, 3):
            return

        inner_start = start + _WRAPPER_HEADER_LENGTH
        available = length - _WRAPPER_HEADER_LENGTH
        inner = _primary_header(self.contents, inner_start)
        if available < _PRIMARY_HEADER_LENGTH or inner is None:
            self.add(
                "L301",
                start,
                length,
                wrapper_apid,
                f"{length} bytes in packet header, but too short for an "
                "instrument packet",
            )
            return
        if self._is_zeros(inner_start, start + length):
            self.add(
                "F005",
                inner_start,
                available,
                wrapper_apid,
                "in the wrapper packet, where there should be an instrument packet",
            )
            return

        self._check_inner(
            inner,
            inner_start,
            available,
            wrapper_apid,
            is_split=group_flags == 1,
        )

    def _check_inner(
        self,
        header: tuple[int, int, int, int],
        inner_start: int,
        available: int,
        wrapper_apid: int,
        *,
        is_split: bool,
    ) -> None:
        """Check an instrument packet with ``available`` bytes in its wrapper."""
        header_bits, apid, _, inner_length = header
        problems = _header_problems(header_bits)
        if apid not in self.valid_apids:
            problems.append("A201")
        # The first part of a split packet has the length of the whole packet
        if not is_split and inner_length != available:
            problems.append("L302")
        if (not problems or problems == ["L302"]) and available >= _HEADER_LENGTH:
            met = self._check_order(inner_start, available, apid, in_wrapper=True)
            wrapper_start = inner_start - _WRAPPER_HEADER_LENGTH
            wrapper_met = int.from_bytes(
                self.contents[wrapper_start + 6 : wrapper_start + 10]
            )
            # A wrapper packet can be made long after the packet inside it,
            # but not before
            if met is not None and _FIRST_MET <= wrapper_met < met:
                self.add(
                    "T503",
                    inner_start,
                    available,
                    apid,
                    f"MET {met}, but {wrapper_met} in wrapper packet",
                )
        if not problems:
            self._count(apid)
            layout = self._layouts.get(apid)
            if layout is None or _is_layout_length(layout, inner_length):
                self._check_timing(inner_start, available, apid)
                return
            self.add(
                "L304",
                inner_start,
                available,
                apid,
                f"{inner_length} bytes in packet header, but this does not fit "
                "its layout",
            )
            return

        message = f"{inner_length} bytes in packet header"
        if "L302" in problems:
            message += f", but {available} in wrapper packet"
        if len(problems) == 1:
            code = problems[0]
            if code == "L302":
                self._count(apid)
            is_known = code in ("A201", "L302")
            self.add(
                code,
                inner_start,
                available,
                apid if is_known else wrapper_apid,
                message,
            )
            return
        self.findings.append(
            Finding(
                "H110",
                inner_start,
                inner_start + available,
                f"in an APID {wrapper_apid:#05x} wrapper packet",
                symptoms=tuple(problems),
            )
        )

    def _check_timing(self, start: int, length: int, apid: int) -> None:
        """
        Check the integration and settling times, if it is an SPC science packet.

        If their sum is not a power of 2, the FPGA should have ignored
        them and used its defaults, so the packet has the wrong values.
        """
        # The first part of a split packet can end before these fields
        if apid not in _SPC_SCIENCE_APIDS or length < _SPC_TIMING_START + 2:
            return
        # The settling time is the first 6 bits, and the integration time
        # is the next 10
        (word,) = struct.unpack_from(">H", self.contents, start + _SPC_TIMING_START)
        settling, integration = word >> 10, word & 0x3FF
        if (integration + settling).bit_count() != 1:
            self.add("C601", start, length, apid, f"IT={integration}, ST={settling}")

    def _check_group(
        self, start: int, length: int, apid: int, group_flags: int
    ) -> None:
        """Check that every part of a split packet is there."""
        in_group = self._in_group.get(apid)
        # The first part and packets that are not split start something new,
        # and the other parts continue a packet
        if in_group is not None and in_group == bool(group_flags & 1):
            self.add(
                "H104",
                start,
                length,
                apid,
                "the end of the previous packet is missing"
                if in_group
                else "the start of the packet is missing",
            )
        self._in_group[apid] = group_flags in (0, 1)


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


class _SpacecraftChecker(_PacketChecker):
    """Check the packets in a spacecraft housekeeping L0 file."""

    def __init__(self, path: pathlib.Path, contents: bytes, *, ptp: bool) -> None:
        super().__init__(
            contents,
            valid_apids=_spacecraft_apids(),
            other_apids=_SWEAP_APIDS,
            ptp=ptp,
        )
        # The file is also chosen, and any problem with that is logged,
        # when the packets are decoded
        definition_file = _spacecraft_definition_file(
            path, contents, ptp=ptp, level=logging.DEBUG
        )
        self._lengths: dict[int, tuple[int, ...]] = {}
        for apid in _SPACECRAFT_APIDS:
            layout = _get_layout_sc(
                apid, filename=data_dir / "sc_hk_def" / definition_file
            )
            if layout is not None:
                # Packets have an even number of bytes
                self._lengths[apid] = (layout[1] + layout[1] % 2,)
        self._lengths[0x256] = _LENGTHS_0X256

    def check_packet(self, start: int, length: int) -> None:
        """Check the length of a packet, if its APID is one that is read."""
        header = _primary_header(self.contents, start)
        if header is None:
            return
        apid = header[1]
        expected = self._lengths.get(apid)
        if expected is not None and length not in expected:
            self.add(
                "L304",
                start,
                length,
                apid,
                f"{length} bytes in packet header, but expected "
                f"{' or '.join(str(n) for n in expected)}",
            )


@functools.cache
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
