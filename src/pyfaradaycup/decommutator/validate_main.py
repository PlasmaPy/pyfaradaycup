"""Command line tool for finding problems in SPC L0 files."""

from __future__ import annotations

__all__ = ["validate_l0"]

import dataclasses
import json
import logging
import pathlib
import re
from typing import TYPE_CHECKING

import click
import spiceypy
from spiceypy.utils.exceptions import SpiceyError

from pyfaradaycup._logging import configure_logging, console_level
from pyfaradaycup.decommutator import _validation
from pyfaradaycup.decommutator._l0_to_l05 import (
    _furnsh,
    _get_newest_kernel,
    _secsubsec2scet,
    _share_kernels,
)
from pyfaradaycup.decommutator._validation import (
    _CODES,
    Finding,
    Severity,
    ValidationResult,
    _group_findings,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

EXIT_PROBLEMS = 1
"""The exit code when an L0 file has problems."""

JSON_SCHEMA_VERSION = 1
"""
The version of the format of the JSON output, which is increased when a
change could break a script that reads it.
"""

INSTRUMENT_FILENAME_PATTERN = re.compile(r"[0-9]+_[0-9]+_EA")
"""
The pattern that the whole name of a file must match to be checked when
it is in a directory, like ``0523462910_4_EA``.
"""

# The codes for regions that cannot be decoded, which are listed one by one
_REGION_CODES = frozenset({"F004", "F005", "F006", "H110"})

# How many regions that cannot be decoded to list for each kind of
# problem, unless every problem is listed
_MAX_REGIONS = 10


def _l0_files(l0paths: Iterable[pathlib.Path]) -> list[pathlib.Path]:
    """
    Return the L0 files to check, including those directly in directories.

    Raises
    ------
    click.ClickException
        If a directory has no SWEAP instrument L0 files.
    """
    l0files = []
    for l0path in l0paths:
        if not l0path.is_dir():
            l0files.append(l0path)
            continue
        paths = sorted(path for path in l0path.iterdir() if path.is_file())
        matches = [p for p in paths if INSTRUMENT_FILENAME_PATTERN.fullmatch(p.name)]
        if not matches:
            msg = (
                f"No L0 files with names like 0523462910_4_EA (matching "
                f"{INSTRUMENT_FILENAME_PATTERN.pattern}) in directory {l0path}"
            )
            raise click.ClickException(msg)
        if len(matches) < len(paths):
            click.echo(
                f"Skipping {len(paths) - len(matches)} files in {l0path} that do "
                "not have names like 0523462910_4_EA",
                err=True,
            )
        l0files.extend(matches)
    return l0files


def _load_kernels() -> bool:
    """Load the kernels for spacecraft clock times, and return whether it worked."""
    try:
        for kernel in (_get_newest_kernel(tls=True), _get_newest_kernel(sclk=True)):
            _furnsh(kernel)
    except Exception as exc:  # ruff:ignore[BLE001]
        logger.warning("Times are not converted to UTC, without SPICE kernels: %s", exc)
        return False
    return True


def _met_to_utc(met: int | None) -> str | None:
    """
    Convert mission elapsed time in seconds to UTC, like ``2026-08-03T04:05:06Z``.

    Returns `None` if there is no time, or if it cannot be converted. The
    kernels must already be loaded.
    """
    if met is None:
        return None
    try:
        (nanoseconds,) = _secsubsec2scet([met], [0])
        return f"{spiceypy.et2utc(nanoseconds / 1e9, 'ISOC', 0)}Z"
    except SpiceyError as exc:
        logger.debug("Could not convert MET %d to UTC: %s", met, exc)
        return None


def _utc_times(result: ValidationResult) -> dict[int, str | None]:
    """Return the UTC time for each MET before or after a problem."""
    mets = {
        met
        for finding in result.findings
        for met in (finding.met_before, finding.met_after)
        if met is not None
    }
    # Loading the kernels is slow, so only do it if there are any times
    if not mets or not _load_kernels():
        return {}
    return {met: _met_to_utc(met) for met in mets}


def _format_time(met: int | None, utc: dict[int, str | None], missing: str) -> str:
    """Return a time for the text output, or ``missing`` if there is none."""
    if met is None:
        return missing
    time = utc.get(met)
    return f"MET {met}" if time is None else f"{time} (MET {met})"


def _format_time_range(
    findings: Iterable[Finding], utc: dict[int, str | None]
) -> str | None:
    """
    Return the time range that includes every problem.

    Returns `None` if none of the packets around them have a time.
    """
    findings = list(findings)
    before = [f.met_before for f in findings if f.met_before is not None]
    after = [f.met_after for f in findings if f.met_after is not None]
    if not before and not after:
        return None
    # A missing time means that there is no packet on that side
    first = min(before) if len(before) == len(findings) else None
    last = max(after) if len(after) == len(findings) else None
    return (
        f"between {_format_time(first, utc, 'start of file')} "
        f"and {_format_time(last, utc, 'end of file')}"
    )


def _format_position(finding: Finding, utc: dict[int, str | None]) -> str:
    """Return the position and any time range of a problem."""
    position = f"bytes {finding.start}-{finding.end}"
    time_range = _format_time_range([finding], utc)
    return position if time_range is None else f"{position}, {time_range}"


def _format_text(
    result: ValidationResult, utc: dict[int, str | None], *, show_all: bool
) -> str:
    """Return the text output for one L0 file."""
    if result.has_errors:
        status = "ERROR"
    elif _has_problems(result, strict=True):
        status = "WARNING"
    else:
        status = "OK"
    lines = [f"{status}: {result.l0file}"]
    for (code, apid), group in _group_findings(result.findings).items():
        first = group[0]
        name = "" if apid is None else f" (APID {apid:#05x})"
        heading = f"  {code} {first.severity}: {first.description}{name}: {len(group)}"
        if show_all:
            lines.append(heading)
            lines.extend(
                f"    {_format_position(finding, utc)}: {finding.message}"
                for finding in group
            )
            continue
        lines.append(f"{heading}, first at byte {first.start} ({first.message})")
        if code not in _REGION_CODES:
            time_range = _format_time_range(group, utc)
            if time_range is not None:
                lines.append(f"    {time_range}")
            continue
        lines.extend(
            f"    {_format_position(finding, utc)}" for finding in group[:_MAX_REGIONS]
        )
        if len(group) > _MAX_REGIONS:
            lines.append(f"    and {len(group) - _MAX_REGIONS} more; use -v for all")
    return "\n".join(lines)


def _to_json(result: ValidationResult, utc: dict[int, str | None]) -> dict[str, object]:
    """Return the JSON output for one L0 file, which has times in UTC."""
    return result.to_dict() | {
        "findings": [
            finding.to_dict()
            | {
                "utc_before": utc.get(finding.met_before)
                if finding.met_before is not None
                else None,
                "utc_after": utc.get(finding.met_after)
                if finding.met_after is not None
                else None,
            }
            for finding in result.findings
        ]
    }


def _has_problems(result: ValidationResult, *, strict: bool) -> bool:
    """Return whether the L0 file should give a nonzero exit code."""
    return result.has_errors or (
        strict and any(f.severity == Severity.WARNING for f in result.findings)
    )


@click.command(name="validate_l0")
@click.version_option(package_name="pyfaradaycup")
@click.option(
    "-v",
    "--verbose",
    count=True,
    help=(
        "List every problem, rather than the first of each kind. With -vv, "
        "also print details of what the tool is doing."
    ),
)
@click.option(
    "-q",
    "--quiet",
    is_flag=True,
    help="Only print the L0 files that cause a nonzero exit code.",
)
@click.option("-gz", "--gzip", is_flag=True, help="Read in L0 files as gzip")
@click.option(
    "-sc",
    "--spacecraft",
    is_flag=True,
    help=(
        "Expect S/C housekeeping packets instead of SWEAP instrument packets. "
        "Directories cannot be given."
    ),
)
@click.option(
    "--ptp",
    is_flag=True,
    help="Indicate that input L0 files are PTP files. Requires -sc.",
)
@click.option(
    "--strict",
    is_flag=True,
    help="Exit with a nonzero code for warnings as well as errors.",
)
@click.option(
    "--show-info",
    is_flag=True,
    help=(
        "Also print things that are common in good files, like gaps in "
        "sequence counts. There can be thousands of them."
    ),
)
@click.option(
    "--ignore",
    metavar="CODE",
    multiple=True,
    type=click.Choice(sorted(_CODES), case_sensitive=False),
    help="Ignore problems with this code, like L302. Can be given more than once.",
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["text", "json"]),
    default="text",
    show_default=True,
    help="The format of the output. JSON has every problem, even without -v.",
)
@click.argument(
    "l0paths",
    metavar="L0PATH...",
    nargs=-1,
    required=True,
    type=click.Path(path_type=pathlib.Path),
)
def validate_l0(  # ruff:ignore[PLR0913]
    *,
    verbose: int,
    quiet: bool,
    gzip: bool,
    spacecraft: bool,
    ptp: bool,
    strict: bool,
    show_info: bool,
    ignore: tuple[str, ...],
    output_format: str,
    l0paths: tuple[pathlib.Path, ...],
) -> None:
    """
    Find invalid packets and corrupted regions in SPC L0 files.

    Each L0PATH is an L0 file, or a directory of SWEAP instrument L0
    files. For a directory, every file directly in it with a name like
    0523462910_4_EA is checked, and other files are skipped.

    To check every instrument file in a directory:

    \b
        validate_l0 /path/to/ssr_telemetry/2026/215

    Each kind of problem has a code. The first letter is F for the file or
    a region of it, H for packet headers, A for APIDs, L for packet
    lengths, S for sequence counts, T for times, and C for commanded
    settings. An error means that data were lost or cannot be decoded, and
    a warning means that something is unexpected.

    The times of the packets before and after each region that cannot be
    decoded are given, so that the data can be requested again. For each
    other kind of problem, one time range that includes all of them is
    given, or the times around each one with -v.

    The results are printed to standard output, and other messages to
    standard error. The L0 files are not changed.

    The exit code is 1 if any L0 file has an error, such as a file that
    cannot be read. With --strict, it is also 1 if any L0 file has a
    warning, such as a file that is empty. Otherwise, it is 0.
    """  # ruff:ignore[D301]
    if verbose and quiet:
        raise click.UsageError(  # ruff:ignore[TRY003]
            "-v/--verbose and -q/--quiet cannot be used together"  # ruff:ignore[EM101]
        )
    if ptp and not spacecraft:
        raise click.UsageError("--ptp requires -sc/--spacecraft")  # ruff:ignore[EM101, TRY003]
    if spacecraft and any(l0path.is_dir() for l0path in l0paths):
        raise click.UsageError(  # ruff:ignore[TRY003]
            "-sc/--spacecraft requires files rather than directories"  # ruff:ignore[EM101]
        )

    l0files = _l0_files(l0paths)
    json_results = []
    n_errors = n_warnings = 0
    any_problems = False
    # Load the SPICE kernels at most once, rather than once per L0 file
    with (
        configure_logging(
            level=console_level(verbose=max(verbose, 1) - 1, quiet=quiet)
        ),
        _share_kernels(),
    ):
        for l0file in l0files:
            result = _validation.validate_l0(
                l0file, spacecraft=spacecraft, ptp=ptp, gzip=gzip
            )
            result = dataclasses.replace(
                result,
                findings=tuple(
                    f
                    for f in result.findings
                    if f.code not in ignore
                    and (show_info or f.severity != Severity.INFO)
                ),
            )
            n_errors += result.has_errors
            n_warnings += not result.has_errors and _has_problems(result, strict=True)
            has_problems = _has_problems(result, strict=strict)
            any_problems |= has_problems
            if quiet and not has_problems:
                continue
            utc = _utc_times(result)
            if output_format == "json":
                json_results.append(_to_json(result, utc))
            else:
                click.echo(_format_text(result, utc, show_all=verbose > 0))

    if output_format == "json":
        click.echo(
            json.dumps(
                {"schema_version": JSON_SCHEMA_VERSION, "files": json_results},
                indent=2,
            )
        )
    elif len(l0files) > 1 and not quiet:
        click.echo(
            f"Checked {len(l0files)} files: {n_errors} with errors, and "
            f"{n_warnings} with only warnings"
        )
    if any_problems:
        raise SystemExit(EXIT_PROBLEMS)


if __name__ == "__main__":
    validate_l0()
