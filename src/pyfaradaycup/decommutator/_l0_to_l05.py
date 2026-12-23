"""Convert SPC L0 files into L0.5 CDF files."""

# The original version of this file from /psp/code on fc was swp_spc_l02l1.py,
# which was run as a script.

# While the decommutator step goes from level 0 (L0) to level 0.5 (L05 or L0.5),
# the software and filenames have sometimes previously used level 1 (L1) in place
# of level 0.5. That has mostly been updated, but there are a few places that
# still use `L1` instead of `L05`.

# The following are relic comments from the original swp_spc_l02l1.py:

# Purpose: Convert binary "level-zero" or "ssr" files that come from the SWEM or Spacecraft
#         into L0.5 CDF files

# Requirements: Must have a reference to a skeleton file for the ApID that you wish to convert_one

# Input: path to a binary L0 file

# Output: saves a CDF file

# Revision History
# 	2020/02/03	-	Fix timing bug in 0x351 that arose when switching to spiceypy.  Add capability to produce 0x352 (time series) files.  Will require update to 0x352 (time series) skeleton also.  Update bug in naming of L1 files coming from gzip (spacecraft files, probably).  Remove versioning from skeleton files (since SVN is taking care of that).
# 	2020/01/29  -   Use spiceypy to adjust time of each measurement to SCET; remove unused command-line argument options
# 					Change method by which newest skeleton files are found; various other cleanups
# 	2019/08/27	-	Calling new ccsds_reader that separates out s/c from instr. packets
# 				-	Also, new ccsds_reader will use new packet finder (much faster), and does not scan through packets like before
# 	2019/08/23	-	Fixed bug that was reading in the oldest rather than newest skeleton file
# 				-	Added capability to read 0x081 and 0x262 packets from s/c hsk files.  Requires link to SC_HK.blk block definition file
# 				-	Added revision history


#  $URL: file:///psp/psp_swp_spc_code_repository/trunk/swp_spc_l02l1.py $
#  $LastChangedRevision: 97 $
#  $LastChangedDate: 2020-08-04 09:20:42 -0400 (Tue, 04 Aug 2020) $
#  $LastChangedBy: acase $

from __future__ import annotations

__all__ = [
    "DecommutationError",
    "DecommutationResult",
    "l0_to_l05",
]

import collections
import contextlib
import dataclasses
import functools
import hashlib
import importlib.metadata
import logging
import math
import pathlib
import platform
import socket
import time
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import spiceypy
from spacepy import pycdf

from pyfaradaycup._paths import data_dir
from pyfaradaycup.decommutator._validation import (
    Finding,
    _group_findings,
    _log_findings,
    validate_l0,
)
from pyfaradaycup.decommutator.ccsds_reader import _read_file, _read_file_sc
from pyfaradaycup.utils._cdf import close_cdf, temporary_path

if TYPE_CHECKING:
    import os
    from collections.abc import Callable, Generator

logger = logging.getLogger(__name__)

# Packages whose versions are recorded for provenance
_PROVENANCE_PACKAGES = ("pyfaradaycup", "numpy", "spacepy", "spiceypy")


def _apid_name(apid: int) -> str:
    """Return an APID as it appears in CDF file names, like ``0x35E``."""
    return f"0x{apid:03X}"


@dataclasses.dataclass(frozen=True)
class DecommutationResult:
    """
    What `l0_to_l05` did when converting one L0 file, and the inputs it used.
    """

    # Each field is documented in a docstring below it rather than in an
    # Attributes section, because napoleon and autodoc would otherwise
    # both document it, and Sphinx warns about duplicate descriptions.

    l0file: pathlib.Path
    """The L0 file that was converted."""

    l0file_sha256: str
    """The SHA-256 checksum of the L0 file, as hexadecimal digits."""

    cdf_files: dict[int, pathlib.Path]
    """The L0.5 CDF files that were written, keyed by APID."""

    failures: dict[int, str]
    """
    The reason that each APID that could not be converted failed, keyed
    by APID.
    """

    packet_counts: dict[int, int]
    """The number of packets read for each APID."""

    kernels: tuple[pathlib.Path, ...]
    """The SPICE kernels that were loaded."""

    skeletons: dict[int, pathlib.Path]
    """The skeleton CDF file used for each APID."""

    software_versions: dict[str, str]
    """
    The versions of Python, pyfaradaycup, and the packages it uses to
    decode packets and write CDF files.
    """

    hostname: str
    """The name of the computer that did the conversion."""

    elapsed: float
    """How long the conversion took, in seconds."""

    findings: tuple[Finding, ...] = ()
    """
    The problems with the L0 file that were found by
    `~pyfaradaycup.decommutator.validate_l0`. They do not affect
    ``succeeded``.
    """

    @property
    def succeeded(self) -> bool:
        """Whether every APID was converted."""
        return not self.failures

    def raise_for_failures(self) -> None:
        """
        Raise an exception if any APID could not be converted.

        Raises
        ------
        DecommutationError
            If ``failures`` is not empty.
        """
        if self.failures:
            raise DecommutationError(self)

    def to_metadata(self) -> dict[str, object]:
        """
        Return the result as a dictionary that can be serialized as JSON.

        This is meant for recording the result in a pipeline, as in
        ``dagster.MaterializeResult(metadata=result.to_metadata())``.

        Returns
        -------
        dict of str to object
            Every field of the result, and ``succeeded``. Paths are
            converted to strings, and APIDs to strings like ``"0x35E"``.
            Since a corrupted file can have thousands of problems,
            ``findings`` has only the first one with each code and APID,
            and a ``count`` of how many there are.
        """
        return {
            "l0file": str(self.l0file),
            "l0file_sha256": self.l0file_sha256,
            "succeeded": self.succeeded,
            "cdf_files": {_apid_name(a): str(p) for a, p in self.cdf_files.items()},
            "failures": {_apid_name(a): r for a, r in self.failures.items()},
            "packet_counts": {_apid_name(a): n for a, n in self.packet_counts.items()},
            "kernels": [str(path) for path in self.kernels],
            "skeletons": {_apid_name(a): str(p) for a, p in self.skeletons.items()},
            "software_versions": dict(self.software_versions),
            "hostname": self.hostname,
            "elapsed": self.elapsed,
            "findings": [
                {"count": len(group), **group[0].to_dict()}
                for group in _group_findings(self.findings).values()
            ],
        }


class DecommutationError(RuntimeError):
    """
    An exception for when one or more APIDs could not be converted.

    Parameters
    ----------
    result : DecommutationResult
        The result of the conversion, which is kept in the ``result``
        attribute so that the CDF files that were written can still be
        found.
    """

    def __init__(self, result: DecommutationResult) -> None:
        reasons = "; ".join(
            f"{_apid_name(apid)}: {reason}" for apid, reason in result.failures.items()
        )
        super().__init__(
            f"Could not convert {len(result.failures)} APIDs from "
            f"{result.l0file}: {reasons}"
        )
        self.result = result

    def __reduce__(self) -> tuple[type[DecommutationError], tuple[DecommutationResult]]:
        """Allow the exception to be pickled, as when sent between processes."""
        return type(self), (self.result,)


class NoPacketsError(ValueError):
    """
    An exception for when an L0 file has no packets for any supported APID.

    This happens when the L0 file is empty, is not an L0 file, or is
    corrupted, or when ``spacecraft`` does not match the kind of packets
    in the L0 file.

    Parameters
    ----------
    l0file : pathlib.Path
        The L0 file, which is kept in the ``l0file`` attribute.

    packet_counts : dict of int to int
        The number of packets read for each APID, which is kept in the
        ``packet_counts`` attribute.
    """

    def __init__(self, l0file: pathlib.Path, packet_counts: dict[int, int]) -> None:
        super().__init__(f"No packets for any supported APID in L0 file {l0file}")
        self.l0file = l0file
        self.packet_counts = packet_counts

    def __reduce__(
        self,
    ) -> tuple[type[NoPacketsError], tuple[pathlib.Path, dict[int, int]]]:
        """Allow the exception to be pickled, as when sent between processes."""
        return type(self), (self.l0file, self.packet_counts)


def _loaded_kernels() -> collections.Counter[str]:
    """Return the number of times that each SPICE kernel file is loaded."""
    return collections.Counter(
        spiceypy.kdata(i, "ALL")[0] for i in range(spiceypy.ktotal("ALL"))
    )


@contextlib.contextmanager
def _unload_new_kernels() -> Generator[None]:
    """
    Unload the SPICE kernels that are loaded within the context, at its end.

    SPICE keeps loaded kernels in a pool that is global to the process,
    and loading a kernel that is already loaded adds another copy of it.
    Without unloading, each call would add to the pool. Kernels that were
    loaded beforehand, by the caller or anyone else, are left loaded.
    """
    before = _loaded_kernels()
    try:
        yield
    finally:
        # spiceypy.unload removes the most recently loaded copy of a file
        for kernel, count in (_loaded_kernels() - before).items():
            for _ in range(count):
                spiceypy.unload(kernel)


def _unload_kernels_afterward[F: Callable[..., Any]](func: F) -> F:
    """
    Unload the SPICE kernels that ``func`` loads, after it returns or raises.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:  # ruff:ignore[ANN401]
        with _unload_new_kernels():
            return func(*args, **kwargs)

    return cast("F", wrapper)


# The kernels loaded by _furnsh since the outermost _share_kernels was
# entered, or None outside of it. This is global because the pool of
# kernels that SPICE keeps is global to the process.
_shared_kernels: set[str] | None = None


@contextlib.contextmanager
def _share_kernels() -> Generator[None]:
    """
    Load each SPICE kernel at most once within the context, and unload
    the kernels at its end.

    When contexts are nested, kernels are only unloaded at the end of the
    outermost one. Loading and unloading the kernels takes longer than
    the rest of the conversion of an L0 file with no packets, so this
    lets several L0 files be converted with the kernels loaded once.
    """
    global _shared_kernels  # ruff:ignore[PLW0603]
    if _shared_kernels is not None:
        yield
        return
    _shared_kernels = set()
    try:
        with _unload_new_kernels():
            yield
    finally:
        _shared_kernels = None


def _furnsh(kernel: str) -> None:
    """
    Load a SPICE kernel, unless this was already done in `_share_kernels`.

    A kernel that was loaded before the outermost `_share_kernels` is
    loaded again, so that it takes precedence over the other kernels that
    were loaded before.
    """
    if _shared_kernels is None:
        spiceypy.furnsh(kernel)
    elif kernel not in _shared_kernels:
        spiceypy.furnsh(kernel)
        _shared_kernels.add(kernel)


@_share_kernels()
def l0_to_l05(  # ruff:ignore[C901, PLR0912, PLR0913, PLR0915]
    l0file: str | os.PathLike[str],
    *,
    l05dir: str | os.PathLike[str] | None = None,
    spacecraft: bool = False,
    ptp: bool = False,
    gzip: bool = False,
    apidreq: int = 0,
    overwrite: bool = False,
    raise_on_failure: bool = False,
) -> DecommutationResult:
    """
    Convert one SPC L0 file into L0.5 CDF files, one per APID.

    Parameters
    ----------
    l0file : str or path-like
        Path to the L0 file to convert.

    l05dir : str or path-like, optional
        Directory for the L0.5 CDF files. Each CDF file is written into
        a subdirectory named after its APID, like
        ``APID35E/0523462910_4_EA_APID35E_L1.cdf``. If `None` (the
        default), the current directory is used. It and its
        subdirectories are created if they do not exist.

    spacecraft : bool, optional
        If `True`, read spacecraft housekeeping packets with
        ``_read_file_sc``.
        If `False`, read SWEAP instrument packets with
        ``_read_file``.

    ptp : bool, optional
        If `True`, the L0 file is a PTP file. Only used when
        ``spacecraft`` is `True`; otherwise a warning is logged.

    gzip : bool, optional
        If `True`, read the L0 file as gzip-compressed.

    apidreq : int, optional
        Only create a CDF for this APID. If ``0``, create a CDF for
        every supported APID found in the file.

    overwrite : bool, optional
        If `True`, replace L0.5 CDF files that already exist. If `False`
        and a file already exists, a `FileExistsError` is raised.

    raise_on_failure : bool, optional
        If `True`, raise a `DecommutationError` after converting every
        APID that could be converted, if any could not. If `False` (the
        default), check ``failures`` or call
        `DecommutationResult.raise_for_failures` on the result instead.

    Returns
    -------
    DecommutationResult
        The CDF files that were written, the APIDs that could not be
        converted, and the inputs and software versions that were used.

    Raises
    ------
    ValueError
        If ``l0file`` is not provided.

    FileExistsError
        If an L0.5 CDF file already exists and ``overwrite`` is `False`.

    RuntimeError
        If the SPICE kernels cannot be loaded, or the L0 file cannot be
        read.

    NoPacketsError
        If the L0 file has no packets for any supported APID, which
        usually means that it is empty, corrupted, or not an L0 file. No
        CDF files are written.

    DecommutationError
        If ``raise_on_failure`` is `True` and any APID could not be
        converted.

    Notes
    -----
    Errors for a single APID do not stop the conversion. If the
    skeleton file cannot be read, the CDF cannot be created, the CDF
    cannot be filled, or the APID is 0x07B (which is not implemented),
    the error is logged, recorded in the ``failures`` attribute of the
    result, and the next APID is processed. A CDF that could not be
    filled is deleted. Use ``raise_on_failure=True`` so that a
    caller such as a Dagster asset cannot mistake a partial conversion
    for a successful one.

    The L0 file is checked with `~pyfaradaycup.decommutator.validate_l0`.
    A warning is logged for each kind of problem, with the number of
    problems and the position of the first, and the problems are in the
    ``findings`` attribute of the result. They do not change which
    packets are converted.

    The SPICE kernels that this function loads are unloaded when it
    returns or raises, so it can be called more than once in the same
    process.

    Progress and errors are logged with the `logging` module rather than
    printed. Use `~pyfaradaycup.configure_logging` to show them or write
    them to a log file.

    Examples
    --------
    Convert an L0 file, writing the CDF files into the ``l05``
    directory, and raise an exception if any APID could not be
    converted:

    >>> from pyfaradaycup.decommutator import l0_to_l05
    >>> result = l0_to_l05(
    ...     "0523462910_4_EA", l05dir="l05", raise_on_failure=True
    ... )  # doctest: +SKIP
    >>> [hex(apid) for apid in sorted(result.cdf_files)]  # doctest: +SKIP
    ['0x351', '0x352', '0x353', '0x354', '0x35e', '0x35f']
    """
    if not l0file:
        raise ValueError("Please supply l0file")  # ruff:ignore[EM101, TRY003]

    starttime = time.perf_counter()

    # Use the current directory for output files if no directory is given
    l0file = pathlib.Path(l0file)
    l05dir = pathlib.Path("." if l05dir is None else l05dir)

    # Get a version of filename with no extension
    l0file_noext = l0file.stem
    if l0file_noext[-3:] == "ptp":
        l0file_noext = pathlib.Path(l0file_noext).stem

    logger.info("Converting L0 file %s", l0file)
    logger.debug(
        "Options: l05dir=%s, spacecraft=%s, ptp=%s, gzip=%s, apid=%s, overwrite=%s",
        l05dir,
        spacecraft,
        ptp,
        gzip,
        hex(apidreq),
        overwrite,
    )
    if ptp and not spacecraft:
        logger.warning("ptp=True is ignored unless spacecraft=True")

    # Make sure the L0 file exists and is readable
    try:
        l0file.open().close()
    except OSError as exc:
        msg = f"Could not read L0 file: {l0file}"
        raise RuntimeError(msg) from exc

    # Record where the results came from
    software_versions = dict(_software_versions())
    hostname = socket.gethostname()
    l0file_sha256 = _sha256(l0file)
    logger.debug(
        "Software versions: %s",
        ", ".join(f"{name} {version}" for name, version in software_versions.items()),
    )
    logger.debug("Host: %s, working directory: %s", hostname, pathlib.Path.cwd())
    logger.debug(
        "L0 file: %s, %d bytes, SHA-256 %s",
        l0file.resolve(),
        l0file.stat().st_size,
        l0file_sha256,
    )

    # Find the kernels before reading the L0 file, so that a missing kernel
    # is reported right away
    tls_path = _get_newest_kernel(tls=True)
    if not tls_path:
        msg = "Could not find leap second kernel"
        raise RuntimeError(msg)
    sclk_path = _get_newest_kernel(sclk=True)
    if not sclk_path:
        msg = "Could not find SCLK kernel"
        raise RuntimeError(msg)

    # Look for problems with the L0 file, which do not stop the conversion
    validation = validate_l0(l0file, spacecraft=spacecraft, ptp=ptp, gzip=gzip)
    _log_findings(validation)

    # Read in the L0 file into a python SPC data structure
    if spacecraft:
        logger.debug("Reading spacecraft housekeeping packets")
        l0data = _read_file_sc(path=l0file, ptp=ptp, gzip=gzip)
    else:
        logger.debug("Reading SWEAP instrument packets")
        l0data = _read_file(path=l0file, gzip=gzip)

    packet_counts = {
        apid: len(next(iter(values.values()), [])) for apid, values in l0data.items()
    }
    cdfproc = _cdf_procedures()
    if not any(packet_counts.get(apid, 0) for apid in cdfproc):
        raise NoPacketsError(l0file, packet_counts)

    # Load the kernels only once there are packets to convert, since many
    # L0 files have none, and loading the kernels is slow in comparison

    # Load in Leap Second Kernel
    try:
        logger.debug("Using leap second kernel %s", tls_path)
        _furnsh(tls_path)
    except Exception as exc:
        msg = f"Could not load leap second kernel: {tls_path}"
        raise RuntimeError(msg) from exc

    # Load in S/C Clock Kernel
    try:
        logger.debug("Using SCLK kernel %s", sclk_path)
        _furnsh(sclk_path)
    except Exception as exc:
        msg = f"Could not load SCLK kernel: {sclk_path}"
        raise RuntimeError(msg) from exc

    cdf_files: dict[int, pathlib.Path] = {}
    failures: dict[int, str] = {}
    skeletons: dict[int, pathlib.Path] = {}

    # Loop through the APIDs that we got
    for apid in l0data.keys():  # ruff:ignore[SIM118]
        logger.debug("Processing APID %s", hex(apid))

        if apid == 0x07B:  # ruff:ignore[PLR2004]
            failures[apid] = "CDFs for APID 0x07b are not implemented"
            logger.warning("Skipping APID 0x07b, because its CDFs are not implemented")
            continue

        # Make sure we need to do this apid
        if packet_counts[apid] == 0:
            logger.info("No packets found for APID %s", hex(apid))
            continue  # skip this apid if there were no packets received
        if (apidreq != 0) & (apidreq != apid):
            logger.debug("Skipping APID %s, which was not requested", hex(apid))
            continue  # skip this apid if user only wanted one apid and this isn't it

        # Filename for the L0.5 file we're about to write for this apid
        # in a subdirectory for the APID, like APID35E/
        apid_dirname = f"APID{apid:03X}"
        l1path = l05dir / apid_dirname / f"{l0file_noext}_{apid_dirname}_L1.cdf"

        # Make sure the skeleton file exists and is readable
        try:
            skeleton_filename = _get_newest_skeleton(apid)
            pathlib.Path(skeleton_filename).open().close()
            logger.debug("Using skeleton %s for APID %s", skeleton_filename, hex(apid))
        except OSError:
            failures[apid] = f"Could not read skeleton file {skeleton_filename}"
            logger.error(  # ruff:ignore[TRY400]
                "Could not read skeleton file %s for APID %s; skipping this APID",
                skeleton_filename,
                hex(apid),
            )
            continue
        except TypeError:
            failures[apid] = "Could not find skeleton file"
            logger.error(  # ruff:ignore[TRY400]
                "Could not find skeleton file for APID %s; skipping this APID",
                hex(apid),
            )
            continue
        skeletons[apid] = pathlib.Path(skeleton_filename)

        # See if the CDF file already exists
        overwritten = False
        try:
            # try to open and close it
            l1path.open().close()

            # if we get here, this file already exists. It is replaced
            # only once the new file is complete, if overwrite is set.
            if overwrite:
                logger.info("Overwriting existing L0.5 CDF file %s", l1path)
                overwritten = True
            else:
                msg = (
                    f"L0.5 CDF already exists and overwrite was not requested: {l1path}"
                )
                raise FileExistsError(msg)  # ruff:ignore[TRY301]
        except FileExistsError:
            raise
        except OSError:
            pass  # Apparently the file did not exist already
        except Exception as exc:
            msg = f"Could not check existence of L0.5 CDF file: {l1path}"
            raise RuntimeError(msg) from exc

        # Create a new CDF file from the provided skeleton, creating the
        # L0.5 directory and the APID subdirectory if they don't exist.
        # Unlike IDL, the CDF is written at a temporary path and renamed
        # when it is complete, so that an incomplete file is never left
        # at l1path, and an existing file is kept if this one fails.
        l1path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = temporary_path(l1path)
        try:
            cdf = pycdf.CDF(str(tmp_path), skeleton_filename)
        except pycdf.CDFError as exc:
            failures[apid] = f"Could not create {l1path}: {exc!r}"
            logger.error(  # ruff:ignore[TRY400]
                "Could not create %s for APID %s (%r); skipping this APID",
                l1path,
                hex(apid),
                exc,
            )
            _discard_partial_cdf(None, tmp_path)
            continue

        # Run a different procedure to put data into CDF file depending on APID
        try:
            cdfproc[apid](cdf, l0data[apid])
        except Exception as exc:  # ruff:ignore[BLE001]
            failures[apid] = f"Could not fill {l1path}: {exc!r}"
            logger.error(  # ruff:ignore[TRY400]
                "Could not fill %s for APID %s (%r); skipping this APID",
                l1path,
                hex(apid),
                exc,
            )
            _discard_partial_cdf(cdf, tmp_path)
            continue
        except BaseException:
            # Such as KeyboardInterrupt
            _discard_partial_cdf(cdf, tmp_path)
            raise

        try:
            close_cdf(cdf)
        except BaseException:
            _discard_partial_cdf(None, tmp_path)
            raise
        try:
            tmp_path.replace(l1path)
        except BaseException:
            _discard_partial_cdf(None, tmp_path)
            raise
        cdf_files[apid] = l1path
        # The message about overwriting the file is enough for the
        # console, so the message about writing it is only for the log file.
        logger.log(logging.DEBUG if overwritten else logging.INFO, "Wrote %s", l1path)

    result = DecommutationResult(
        l0file=l0file,
        l0file_sha256=l0file_sha256,
        cdf_files=cdf_files,
        failures=failures,
        packet_counts=packet_counts,
        kernels=(pathlib.Path(tls_path), pathlib.Path(sclk_path)),
        skeletons=skeletons,
        software_versions=software_versions,
        hostname=hostname,
        elapsed=time.perf_counter() - starttime,
        findings=validation.findings,
    )

    logger.info(
        "Wrote %d L0.5 CDF files from %s in %.1f s",
        len(cdf_files),
        l0file,
        result.elapsed,
    )
    if failures:
        logger.warning(
            "Could not convert %d APIDs: %s",
            len(failures),
            ", ".join(hex(apid) for apid in failures),
        )

    if raise_on_failure:
        result.raise_for_failures()
    return result


def _cdf_procedures() -> dict[int, Callable[..., object]]:
    """
    Return the procedure that fills the CDF file for each supported APID.

    The procedures are looked up each time, rather than kept in a
    module-level constant, so that tests can replace them.
    """
    return {
        0x081: _cdf35e_35f,
        0x1DE: _cdf35e_35f,
        0x254: _cdf35e_35f,
        0x256: _cdf35e_35f,
        0x257: _cdf35e_35f,
        0x262: _cdf35e_35f,
        0x351: _cdf351_353_354,
        0x352: _cdf352,
        0x353: _cdf351_353_354,
        0x354: _cdf351_353_354,
        0x35E: _cdf35e_35f,
        0x35F: _cdf35e_35f,
    }


@functools.cache
def _software_versions() -> dict[str, str]:
    """Return the versions of Python and the packages used for decommutation."""
    versions = {"Python": platform.python_version()}
    for package in _PROVENANCE_PACKAGES:
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            versions[package] = "unknown"
    return versions


def _sha256(path: pathlib.Path) -> str:
    """Return the SHA-256 checksum of a file as hexadecimal digits."""
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _discard_partial_cdf(cdf: pycdf.CDF | None, tmp_path: pathlib.Path) -> None:
    """
    Close and delete a CDF file that was not completely written.

    Errors from closing and deleting it are logged rather than raised,
    so that they do not replace the error that stopped it from being
    written.

    Parameters
    ----------
    cdf : spacepy.pycdf.CDF or None
        The open CDF file, or `None` if it is already closed or was
        never opened.
    tmp_path : pathlib.Path
        The temporary path that the CDF file was written at.
    """
    if cdf is not None:
        try:
            close_cdf(cdf)
        except pycdf.CDFError:
            logger.warning("Could not close %s", tmp_path, exc_info=True)
    try:
        tmp_path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not delete %s", tmp_path, exc_info=True)


def _cdf35e_35f(cdf: pycdf.CDF, dat: dict[str, list]) -> None:  # ruff:ignore[C901]
    """
    Fill a CDF with housekeeping data, one row per packet.

    This handles SPC housekeeping packets (APIDs 0x35E and 0x35F) and
    the spacecraft housekeeping packets that `l0_to_l05` sends here
    (APIDs 0x081, 0x1DE, 0x254, 0x256, 0x257, and 0x262).

    Parameters
    ----------
    cdf : spacepy.pycdf.CDF
        The L0.5 CDF file to write the data into.

    dat : dict of str to list
        Decoded L0 data for one APID, with one entry per packet for
        each mnemonic.

    Raises
    ------
    RuntimeError
        If ``"Epoch"`` cannot be calculated because ``dat`` has none of
        the expected MET fields, or if a variable cannot be written to
        the CDF, such as when the data has the wrong shape or type for
        that variable.

    Notes
    -----
    Unlike `_cdf352` and `_cdf351_353_354`, the data is not expanded:
    each packet becomes one row in the CDF.

    ``"Epoch"`` (nanoseconds past J2000) is calculated from whichever
    MET fields ``dat`` contains: ``"CCSDS_MET"`` for SPC packets, or
    one of several ``*_TPSH_MET_SEC`` fields for spacecraft packets.
    ``"Epoch"`` is also added to ``dat``.

    Each variable in the CDF is filled from the matching key in
    ``dat``. Variables with no matching key are filled with the
    variable's ``FILLVAL``.
    """
    # Calculate MET from the variables in the L0 data
    # MET of each NYS
    if "CCSDS_MET" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(dat["CCSDS_MET"], dat["SW_SPC_SUBSEC"])
    elif "FSW_HK_HK_INST_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["FSW_HK_HK_INST_TPSH_MET_SEC"],
            dat["FSW_HK_HK_INST_TPSH_MET_SUBSEC"],
            spacecraft=True,
        )
    elif "PDU_PRIO94_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["PDU_PRIO94_TPSH_MET_SEC"],
            dat["PDU_PRIO94_TPSH_MET_SUBSEC"],
            spacecraft=True,
        )
    elif "HK_HIGH_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["HK_HIGH_TPSH_MET_SEC"], dat["HK_HIGH_TPSH_MET_SUBSEC"], spacecraft=True
        )
    elif "HK_FSWL_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["HK_FSWL_TPSH_MET_SEC"], dat["HK_FSWL_TPSH_MET_SUBSEC"], spacecraft=True
        )
    elif "HK_LOW_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["HK_LOW_TPSH_MET_SEC"], dat["HK_LOW_TPSH_MET_SUBSEC"], spacecraft=True
        )
    elif "RIU_DERIVED_TPSH_MET_SEC" in dat.keys():  # ruff:ignore[SIM118]
        scet = _secsubsec2scet(
            dat["RIU_DERIVED_TPSH_MET_SEC"],
            dat["RIU_DERIVED_TPSH_MET_SUBSEC"],
            spacecraft=True,
        )

    else:
        msg = "Could not calculate Epoch, because no known MET field was found"
        raise RuntimeError(msg)

    # Fill in values for each variable
    keys = cdf.keys()
    dat["Epoch"] = scet

    for key in keys:
        try:
            cdf[key] = dat[key]  # create variable and insert data
        except KeyError:
            if key not in dat.keys():  # ruff:ignore[SIM118]
                cdf[key] = np.ones(len(dat["Epoch"])) * cdf[key].attrs["FILLVAL"]
        except (pycdf.CDFError, TypeError, ValueError) as exc:
            msg = f"Could not write variable {key!r} to the CDF: {exc}"
            raise RuntimeError(msg) from exc


def _cdf351_353_354(  # ruff:ignore[C901, PLR0912, PLR0915, RET503]
    cdf: pycdf.CDF,
    dat: dict[str, list],
    *,
    nocdf: bool = False,
) -> dict[str, list] | None:
    """
    Expand SPC science packets (APIDs 0x351, 0x353, 0x354) and write them to a CDF.

    Each packet holds all the measurements from one NY second. This
    function gives every measurement its own timestamp and puts each
    variable into a flat array. APID 0x351 holds AllGain (ALL) data,
    0x353 holds SCI data, and 0x354 holds RSS data.

    Parameters
    ----------
    cdf : spacepy.pycdf.CDF
        The L0.5 CDF file to write the data into. Not used if ``nocdf``
        is `True`.

    dat : dict of str to list
        Decoded L0 data for one of these APIDs, with one entry per
        packet for each mnemonic. Must include ``"CCSDS_ApID"``,
        ``"CCSDS_MET"``, ``"SW_SPCSUBSEC"``, ``"SW_SPC_INTTIME"``,
        ``"SW_SPC_SERVTIME"``, ``"WINDOW"``, and the variable that
        sets the number of measurements (``"A1S"``, ``"ASIN"``, or
        ``"ARSS"``). APID 0x351 also needs ``"SW_SPC_PKTNUM"``.

    nocdf : bool, optional
        If `True`, return the expanded data instead of writing it to
        ``cdf``.

    Returns
    -------
    dict of str to list or None
        If ``nocdf`` is `True`, the expanded data, with one value per
        measurement for each key. Otherwise, `None`.

    Raises
    ------
    RuntimeError
        If a variable in the CDF skeleton is not in the L0 data, or if
        a variable cannot be written to the CDF.

    Notes
    -----
    ``"Epoch"`` is in nanoseconds past J2000. Measurements are spaced
    by the integration time plus the settling time (IT + ST), in ticks
    of 1/1171.875 seconds (1024 ticks per NY second).
    """
    # Take data sorted by NYS, and produce one long variable with all data

    # APID of this packet
    apid = dat["CCSDS_ApID"][0]

    # Each different packet will require a different variable to calculate
    # The number of measurements each NYS
    if apid == 0x351:  # ruff:ignore[PLR2004]
        length_var = "A1S"
    elif apid == 0x353:  # ruff:ignore[PLR2004]
        length_var = "ASIN"
    elif apid == 0x354:  # ruff:ignore[PLR2004]
        length_var = "ARSS"

    # Calculate MET from the variables in the L0 data
    # MET of each NYS
    scet = _secsubsec2scet(dat["CCSDS_MET"], dat["SW_SPCSUBSEC"])

    # Same keys as original data dictionary, but will hold one variable per key
    # instead of one for every NYS for every key
    dat_exp = {}
    for key in dat.keys():  # ruff:ignore[SIM118]
        dat_exp[key] = []

    # Create the 'Epoch' variable in our data array
    dat_exp["Epoch"] = []

    # The number of packets timed with the default IT and ST because the
    # reported IT+ST was not a power of 2, and the reported (IT, ST) pairs
    n_default_itst = 0
    reported_itst = set()
    nskipped = 0

    # Loop through each NYS
    for i in range(len(scet)):
        this_scet = scet[i]

        # Number of ticks each measurement takes (1024 ticks per NYS)
        ticks_per_meas = dat["SW_SPC_INTTIME"][i] + dat["SW_SPC_SERVTIME"][i]

        # Make sure ST and IT are allowed values
        # (0 is checked first because it has no logarithm)
        if ticks_per_meas == 0 or math.log(ticks_per_meas, 2) % 1 != 0:  # ruff:ignore[FURB163]
            # the SPC FPGA will default to IT=6, ST=2 (the power-on defaults) if a non-integer power of 2 IT+ST is requested
            ticks_per_meas = 8

            # throw out packets if the IT and ST are different than both previous and next packets
            # this is almost surely an improperly identified packet that probably
            # isn't even an SPC packet, but got decommutated as such
            try:
                if (
                    (dat["SW_SPC_INTTIME"][i] != dat["SW_SPC_INTTIME"][i - 1])
                    & (dat["SW_SPC_INTTIME"][i] != dat["SW_SPC_INTTIME"][i + 1])
                    & (dat["SW_SPC_SERVTIME"][i] != dat["SW_SPC_SERVTIME"][i - 1])
                    & (dat["SW_SPC_SERVTIME"][i] != dat["SW_SPC_SERVTIME"][i + 1])
                ):
                    logger.debug("Skipping APID %s packet %d", hex(apid), i)
                    nskipped += 1
                    continue
            except IndexError:
                logger.debug("Skipping APID %s packet %d", hex(apid), i)
                nskipped += 1
                continue

            n_default_itst += 1
            reported_itst.add(
                (int(dat["SW_SPC_INTTIME"][i]), int(dat["SW_SPC_SERVTIME"][i]))
            )

        # Time that each measurement took this NYS
        tm_per_meas = (1.0 / 1171.875) * ticks_per_meas

        # Number of measurements this NYS
        nmeas = len(dat[length_var][i])

        # Expected number of measurements in a NYS
        exp_nmeas = 1024.0 / 1171.875 / tm_per_meas

        # Calculate the time array for this NYS
        add_time = np.arange(0, tm_per_meas * (nmeas - 0.1), tm_per_meas)

        # See if there were any times when we had retraces
        win = np.array(dat["WINDOW"][i])
        rtpix = (np.where((win[1:] - win[:-1]) < 0)[0]) + 1

        # Add on some time for each of the retraces
        # We don't need to do this if the expected number of measurements is equal to the number of measurements we received
        # This is because of the possibility that HV DAC tables were not loaded (probably only on the ground).
        # In that case, the FPGA does not actually take the time to do a retrace since it does not have to slew to a new DAC value
        # It doesn't matter that it is slewing to a new 'Window', since every window will have the same DAC value
        # There is a slight bug here in that the 'final' NYS after a HALT is sent, will likely be a partial packet
        #    so we might get tricked on our logical check here for the final packet when we do not have DAC tables loaded
        if nmeas != exp_nmeas:
            for thisrtpix in rtpix:
                add_time[thisrtpix:] += tm_per_meas

        # If we're in an AllGain packet, then the beginning of the packet might not be the beginning of the NYS (which is the time noted in the header)
        if apid == 0x351:  # ruff:ignore[PLR2004]
            pktnum = dat["SW_SPC_PKTNUM"][i]
            if pktnum != 0:
                if len(dat_exp["Epoch"]) == 0:
                    continue  # if file started on pktnum other than zero, then we can't know precise timing for the first 1-3 packets

                add_time += (dat_exp["Epoch"][-1] / 1e9 - this_scet / 1e9) + tm_per_meas

                # in case retrace was at end of last packet
                if (win[0] - dat_exp["WINDOW"][-1]) < 0:
                    add_time += tm_per_meas

        # Extend the new expanded dt
        dscet_extend = [this_scet + 1e9 * thisaddtime for thisaddtime in add_time]
        dat_exp["Epoch"].extend(dscet_extend)

        # Extend each of the data arrays
        for key in dat.keys():  # ruff:ignore[SIM118]
            try:
                dat_exp[key].extend(dat[key][i])
            except TypeError:
                expanded = np.ones(nmeas) * dat[key][i]
                dat_exp[key].extend(expanded)

    if n_default_itst:
        logger.warning(
            "%d APID %s packets report an invalid IT+ST that is not a power "
            "of 2 (IT/ST: %s), so the FPGA should have used its defaults. Their "
            "times assume IT=6, ST=2; the CDF keeps the reported values.",
            n_default_itst,
            hex(apid),
            ", ".join(f"{it}/{st}" for it, st in sorted(reported_itst)),
        )

    if nskipped:
        logger.warning(
            "Skipped %d APID %s packets whose IT+ST was not a power of 2 and "
            "differed from the packets before and after",
            nskipped,
            hex(apid),
        )

    if nocdf:
        return dat_exp
    # Fill in the CDF
    keys = list(cdf.keys())

    # Move 'Epoch' so that it is the first variable (so that we can be ISTP-compliant)
    if "Epoch" in keys:
        keys.remove("Epoch")
        keys.insert(0, "Epoch")

    for key in keys:
        try:
            # insert data
            cdf[key] = dat_exp[key]
        except KeyError as exc:
            msg = f"The CDF skeleton has variable {key!r}, but the L0 data does not"
            raise RuntimeError(msg) from exc
        except (pycdf.CDFError, TypeError, ValueError) as exc:
            msg = f"Could not write variable {key!r} to the CDF: {exc}"
            raise RuntimeError(msg) from exc


def _cdf352(  # ruff:ignore[C901, PLR0912, PLR0915]
    cdf: pycdf.CDF,
    dat: dict[str, list],
    *,
    nocdf: bool = False,
) -> dict[str, list] | tuple[()]:
    """
    Expand SPC time series (APID 0x352) packets into L0.5 data and write them to a CDF.

    Each 0x352 packet holds many fast measurements from one NY second,
    for four channels at a time. This function gives every measurement
    its own timestamp and puts each channel into a flat array.

    Parameters
    ----------
    cdf : spacepy.pycdf.CDF
        The L0.5 CDF file to write the data into. Not used if ``nocdf``
        is `True`.

    dat : dict of str to list
        Decoded L0 data for APID 0x352, with one entry per packet for
        each mnemonic. Must include ``"CCSDS_MET"``, ``"SW_SPCSUBSEC"``,
        ``"SPC_TIMESERCOLL"``, ``"SPC_TIMESERTICK"``, and the
        measurement arrays ``"G0_000"`` through ``"G3_000"``.

    nocdf : bool, optional
        If `True`, return the expanded data instead of writing it to
        ``cdf``.

    Returns
    -------
    dict of str to list or tuple
        If ``nocdf`` is `True`, the expanded data, with one value per
        measurement for each key. Otherwise, an empty tuple.

    Raises
    ------
    RuntimeError
        If an unexpected error occurs while expanding the packets.

    Notes
    -----
    ``"SPC_TIMESERCOLL"`` sets which four channels a packet contains:
    ``1``, ``2``, ``4``, and ``8`` for the A, B, C, and D collectors
    (channels 0-3), and ``16`` and ``32`` for two sets of housekeeping
    voltages. The values go into ``"VAR0"`` through ``"VAR3"``, and the
    channel names go into ``"VAR0_NAME"`` through ``"VAR3_NAME"``.
    Packets with any other value are logged as errors and skipped.

    Unlike `_cdf351_353_354`, if a variable cannot be written to the
    CDF, the error is logged and the remaining variables are still
    written.

    ``"Epoch"`` is in nanoseconds past J2000. Each measurement is
    spaced ``1 / (32 * 1171.875)`` seconds apart, starting at the
    packet's start tick. Values that appear once per packet are
    repeated for every measurement in that packet.
    """
    try:
        # Calculate SCET from the variables in the L0 data
        dt = _secsubsec2scet(dat["CCSDS_MET"], dat["SW_SPCSUBSEC"])

        # Same keys as original data dictionary, but will hold one variable per key
        # instead of one for every NYS for every key
        dat_exp = {}
        for key in dat.keys():  # ruff:ignore[SIM118]
            if key[-4:] == "_000":
                continue
            dat_exp[key] = []

        dat_exp["VAR0"] = []
        dat_exp["VAR1"] = []
        dat_exp["VAR2"] = []
        dat_exp["VAR3"] = []
        dat_exp["VAR0_NAME"] = []
        dat_exp["VAR1_NAME"] = []
        dat_exp["VAR2_NAME"] = []
        dat_exp["VAR3_NAME"] = []

        # Var names for each possible channel that might be contained in the packet
        avars = ["A0", "A1", "A2", "A3"]
        bvars = ["B0", "B1", "B2", "B3"]
        cvars = ["C0", "C1", "C2", "C3"]
        dvars = ["D0", "D1", "D2", "D3"]
        hk1vars = ["HV_DAC_IN", "P3p3_Vmon", "P12_Vmon", "N12_Vmon"]
        hk2vars = ["HV_Out", "Rail_Ctrl", "P5_Vmon", "N5_Vmon"]

        # To convert from the ID number in each packet header to the variables that
        # the packet actually contains values for
        coll2var = {1: avars, 2: bvars, 4: cvars, 8: dvars, 16: hk1vars, 32: hk2vars}

        # Create the 'Epoch' variable in our data array
        dat_exp["Epoch"] = []

        # Time that each measurement took this NYS
        tm_per_meas = 1.0 / 32.0 / 1171.875

        nskipped = 0
        for i in range(len(dt)):
            # MET for this NY second
            thisdt = dt[i]

            # Collector (or HSK values) that are being used this NYS
            # An integer that references which variables are actually contained in the packet
            coll_used = dat["SPC_TIMESERCOLL"][i]

            # Number of measurements this NYS
            nmeas = len(dat["G0_000"][i])  # should always be 20*32=640

            # Packet start time
            pkt_start = dat["SPC_TIMESERTICK"][i] / 1171.875

            # Calculate the time array for this NYS
            add_time = pkt_start + np.arange(
                0, tm_per_meas * (nmeas - 0.1), tm_per_meas
            )

            try:
                if coll_used not in coll2var:
                    raise ValueError(  # ruff:ignore[TRY003, TRY301]
                        f"Value: {coll_used} not in coll2var.keys()"  # ruff:ignore[EM102]
                    )  # probably a corrupt packet

                dat_exp["VAR0_NAME"].extend(
                    [coll2var[coll_used][0] for foo in range(nmeas)]
                )
                dat_exp["VAR1_NAME"].extend(
                    [coll2var[coll_used][1] for foo in range(nmeas)]
                )
                dat_exp["VAR2_NAME"].extend(
                    [coll2var[coll_used][2] for foo in range(nmeas)]
                )
                dat_exp["VAR3_NAME"].extend(
                    [coll2var[coll_used][3] for foo in range(nmeas)]
                )

                dat_exp["VAR0"].extend(dat["G0_000"][i])
                dat_exp["VAR1"].extend(dat["G1_000"][i])
                dat_exp["VAR2"].extend(dat["G2_000"][i])
                dat_exp["VAR3"].extend(dat["G3_000"][i])

            except ValueError as exc:
                # This was probably a false positive ID of a 0x352 packet
                logger.debug("Skipping APID 0x352 packet %d: %s", i, exc)
                nskipped += 1
                continue

            # Extend the expanded dt
            dt_extend = [thisdt + sec * 1e9 for sec in add_time]
            dat_exp["Epoch"].extend(dt_extend)

            # Extend each of the data arrays
            for key in dat.keys():  # ruff:ignore[SIM118]
                if key[-4:] == "_000":
                    continue
                try:
                    dat_exp[key].extend(dat[key][i])
                except TypeError:
                    expanded = np.ones(nmeas) * dat[key][i]
                    dat_exp[key].extend(expanded)

        if nskipped:
            logger.warning(
                "Skipped %d APID 0x352 packets that could not be processed", nskipped
            )

        if nocdf:
            return dat_exp
        # Fill in the CDF
        keys = list(cdf.keys())

        # Move 'Epoch' so that it is the first variable (so that we can be ISTP-compliant)
        if "Epoch" in keys:
            keys.remove("Epoch")
            keys.insert(0, "Epoch")
        for key in keys:
            try:
                # insert data
                cdf[key] = dat_exp[key]
            except KeyError:
                logger.warning(
                    "The CDF skeleton has variable %r, but the L0 data does not", key
                )
            except (pycdf.CDFError, TypeError, ValueError) as exc:
                logger.warning("Could not write variable %r to the CDF: %s", key, exc)
    except Exception as exc:
        msg = "Could not process the APID 0x352 packets"
        raise RuntimeError(msg) from exc

    return ()


def _secsubsec2scet(
    sec: list[int],
    subsec: list[int],
    *,
    spacecraft: bool = False,
) -> list[float]:
    """
    Convert MET seconds and subseconds to ephemeris time in nanoseconds.

    The conversion uses the PSP spacecraft clock through SPICE.

    Parameters
    ----------
    sec : list of int
        MET whole seconds, from the first 4 bytes of the CCSDS time
        field.

    subsec : list of int
        MET subseconds, from the next 2 bytes of the CCSDS time field.

    spacecraft : bool, optional
        If `True`, ``subsec`` is in units of 1/256 second, as used in
        spacecraft packets. If `False`, ``subsec`` is in units of
        1/65536 second, as used in SWEAP packets.

    Returns
    -------
    list of float
        Ephemeris time for each input, in nanoseconds past J2000,
        rounded to the nearest nanosecond.

    Notes
    -----
    The subseconds are rescaled to the 1/50000 second ticks used by
    the PSP clock kernel, and times are converted with
    ``spiceypy.cyice.scs2e_v`` (or ``spiceypy.scs2e``) using NAIF ID -96
    (PSP). The PSP clock (SCLK) and leap second kernels must be loaded.
    """
    if len(sec) == 0 and len(subsec) == 0:
        return []

    scale = 50000 / 256 if spacecraft else 50000 / 65536
    sclk_strs = [
        f"{s:1.0f}:{int(sub * scale):05.0f}" for s, sub in zip(sec, subsec, strict=True)
    ]

    scs2e_v = getattr(getattr(spiceypy, "cyice", None), "scs2e_v", None)
    if scs2e_v is not None:
        ephem_sec_j2000 = scs2e_v(-96, np.array(sclk_strs))
        return np.round(1e9 * ephem_sec_j2000).tolist()

    ephem_sec_j2000 = [spiceypy.scs2e(-96, s) for s in sclk_strs]
    return [float(np.round(1e9 * i)) for i in ephem_sec_j2000]


def _get_newest_kernel(
    *,
    tls: bool = False,
    sclk: bool = False,
) -> str:
    """
    Find the newest NAIF leap second or PSP clock (SCLK) kernel file.

    Exactly one of ``tls`` or ``sclk`` must be `True`.

    Parameters
    ----------
    tls : bool, optional
        If `True`, find the newest leap second kernel
        (``naif00NN.tls``).

    sclk : bool, optional
        If `True`, find the newest PSP clock kernel
        (``spp_sclk_NNNN.tsc``).

    Returns
    -------
    str
        Path to the kernel file with the highest version number.

    Raises
    ------
    RuntimeError
        If both or neither of ``tls`` and ``sclk`` are `True`.

    Notes
    -----
    The kernels are searched for under ``moc_data_products/`` in the
    package data directory, ``src/pyfaradaycup/data/``. The version
    number is read from the digits at the end of the file name.
    """
    # Choose exactly one of the options
    if tls + sclk != 1:
        raise RuntimeError("Need exactly one of tls or sclk")  # ruff:ignore[EM101, TRY003]

    # TODO: make this less hardcoded to the directory  # ruff:ignore[FIX002, TD002, TD003]
    # Kristoff said that there's a spacepy(.pycdf?) command that regenerates
    # these files; we'll need to look into this.  This should be automated.

    # Search in the MOC data product directory for newest file
    if tls:
        globdir = data_dir / "moc_data_products" / "leap_second_kernel"
        globstr = "naif00[0-9][0-9].tls"
        ndigits = 2
    elif sclk:  # probably only the most recent one is needed?
        globdir = data_dir / "moc_data_products" / "operations_sclk_kernel"
        globstr = "spp_sclk_[0-9][0-9][0-9][0-9].tsc"
        ndigits = 4

    files = sorted(globdir.glob(globstr))

    # isolate version numbers from the file path and find newest
    if tls or sclk:
        versions = [int(file.stem[-ndigits:]) for file in files]
    try:
        maxind = np.argmax(versions)
    except ValueError as exc:
        msg = f"Could not find any kernel files matching {globstr} in {globdir}"
        raise RuntimeError(msg) from exc

    # return path to newest file
    return str(files[maxind])


def _get_newest_skeleton(apid: int) -> str:
    """
    Return the path to the skeleton CDF file for an APID.

    Parameters
    ----------
    apid : int
        The APID of the skeleton file, such as ``0x352``.

    Returns
    -------
    str
        The path ``cdf_skeletons/psp_swp_spc_l1_<apid>_skeleton.cdf``
        inside the package data directory, ``src/pyfaradaycup/data/``,
        with the APID as three lowercase hexadecimal digits.

    Notes
    -----
    The function does not check that the file exists. Earlier versions
    searched for the newest versioned skeleton file; that code is
    kept below as comments.
    """
    # skeleton ≈ metadata schema in the form of an empty CDF file
    return str(
        data_dir
        / "cdf_skeletons"
        / f"psp_swp_spc_l1_{hex(apid)[2:].zfill(3)}_skeleton.cdf"  # ruff:ignore[FURB116]
    )
