"""Command line tool for converting SPC L2i CDF files into L3i CDF files."""

from __future__ import annotations

__all__ = ["l2_to_l3"]

import datetime
import logging
import pathlib
from typing import Any

import click

from pyfaradaycup._logging import configure_logging, console_level
from pyfaradaycup.l05_to_l1.main import _parse_dates
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import CALIBRATION_DIR_ENV
from pyfaradaycup.l2_to_l3._spp_swp_spc_l2i_to_l3_date import spp_swp_spc_l2i_to_l3_date
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import MOC_DIR_ENV

logger = logging.getLogger(__name__)

EXIT_FAILURE = 1
"""The exit code when the L3i file for a date could not be made."""

EXIT_NO_DATA = 65
"""
The exit code when there is no L2i file for a date.

This is ``EX_DATAERR`` from ``sysexits.h``, as for ``l1_to_l2``.
"""

_DIRECTORY = click.Path(file_okay=False, path_type=pathlib.Path)
_EXISTING_DIRECTORY = click.Path(exists=True, file_okay=False, path_type=pathlib.Path)
_EXISTING_FILE = click.Path(exists=True, dir_okay=False, path_type=pathlib.Path)


def _log_file_path(logdir: pathlib.Path | None, date: datetime.date) -> pathlib.Path:
    """
    Return the path of the log file for making the L3i file for ``date``.

    The name contains the date and the current UTC time, like
    ``l2_to_l3_20260803_20261124T142301Z.log``.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    name = f"l2_to_l3_{date:%Y%m%d}_{now:%Y%m%dT%H%M%SZ}.log"
    return pathlib.Path("." if logdir is None else logdir) / name


@click.command(name="l2_to_l3")
@click.version_option(package_name="pyfaradaycup")
@click.option(
    "-v",
    "--verbose",
    count=True,
    help=(
        "Print more messages to the screen: -v for progress, and -vv for "
        "details. Without it, only warnings and errors are printed. The log "
        "file always has every message."
    ),
)
@click.option("-q", "--quiet", is_flag=True, help="Only print errors to the screen.")
@click.option(
    "--l2dir",
    required=True,
    type=_EXISTING_DIRECTORY,
    help="Input L2 directory, with YYYY/MM/ subdirectories.",
)
@click.option(
    "--l3dir",
    type=_DIRECTORY,
    help=(
        "Output L3 directory, where YYYY/MM/ subdirectories are created. "
        "Defaults to the current directory."
    ),
)
@click.option(
    "--logdir",
    type=_DIRECTORY,
    help="Output for log files. Defaults to the current directory. Created if it does not exist.",
)
@click.option(
    "--moc-dir",
    type=_EXISTING_DIRECTORY,
    help=(
        "The moc_data_products directory, with the SPICE kernels. Defaults to "
        f"the {MOC_DIR_ENV} environment variable."
    ),
)
@click.option(
    "--soc-ephem-dir",
    type=_EXISTING_DIRECTORY,
    help=(
        "Directory with the reconstructed ephemerides (spp_recon_*_merge.bsp). "
        "Defaults to teams/psp_soc/soc_ephem/ephem_current beside --moc-dir."
    ),
)
@click.option(
    "--spacecraft-ephemeris",
    type=_EXISTING_FILE,
    help=(
        "The SPK of the spacecraft. Defaults to the reconstructed ephemeris if "
        "it covers the date, and otherwise to the last predicted one."
    ),
)
@click.option(
    "--planetary-ephemeris",
    type=_EXISTING_FILE,
    help="The SPK of the planets. Defaults to planetary_ephemeris/de430.bsp in --moc-dir.",
)
@click.option(
    "--ephemeris-dir",
    type=_DIRECTORY,
    help="Directory for ephemeris cache files. Without it, there is no cache.",
)
@click.option(
    "--angle-table",
    "uvphithetalookup_file",
    type=_EXISTING_FILE,
    help=(
        "The flow angle lookup table. Defaults to the one in the directory given "
        f"by the {CALIBRATION_DIR_ENV} environment variable."
    ),
)
@click.option(
    "--ew-timedep-correct/--no-ew-timedep-correct",
    default=True,
    show_default=True,
    help="Correct the east-west flow angle for the time-dependent crosstalk.",
)
@click.option(
    "--ns-timedep-correct/--no-ns-timedep-correct",
    default=False,
    show_default=True,
    help="Correct the north-south flow angle for the time-dependent crosstalk.",
)
@click.option(
    "--min-volt",
    type=float,
    default=0.0,
    show_default=True,
    help="Only use windows above this voltage.",
)
@click.option(
    "--max-volt",
    type=float,
    default=6000.0,
    show_default=True,
    help="Only use windows below this voltage.",
)
@click.option(
    "--abc-only",
    is_flag=True,
    help="Replace the current on plate D with that on plate A.",
)
@click.argument(
    "dates", metavar="DATE...", nargs=-1, required=True, callback=_parse_dates
)
def l2_to_l3(  # ruff:ignore[PLR0913]
    *,
    verbose: int,
    quiet: bool,
    l2dir: pathlib.Path,
    l3dir: pathlib.Path | None,
    logdir: pathlib.Path | None,
    dates: list[datetime.date],
    **control: Any,  # ruff:ignore[ANN401]
) -> None:
    """
    Make SPC L3i CDF files from daily L2i CDF files.

    Each DATE is a date in UTC, like 2026-08-03. For each date, the highest
    version of the L2i file in the YYYY/MM/ subdirectory of --l2dir is read,
    the proton and alpha particle moments and fits of each spectrum are
    found, and a new version of the L3i file is written.

    The flow angle lookup table and most of the SPICE kernels are too large
    to be distributed with pyfaradaycup, so they have to be given with the
    options or environment variables below.

    To make the L3i file for 2026-08-03, printing progress messages to the
    screen:

    \b
        l2_to_l3 \\
            --l2dir=/path/to/L2 \\
            --l3dir=/path/to/L3 \\
            --logdir=/path/to/logdir \\
            --moc-dir=/path/to/moc_data_products \\
            --angle-table=/path/to/lookup_table.idl \\
            -v \\
            2026-08-03

    This writes a file such as 2026/08/spp_swp_spc_l3i_20260803_v00.cdf into
    the directory given by --l3dir, and a log file, such as
    l2_to_l3_20260803_20261124T142301Z.log, into the directory given by
    --logdir. Each date gets its own log file.

    The exit code is 1 if the L3i file for any date could not be made.
    Otherwise, the exit code is 65 (EX_DATAERR from sysexits.h) if there is
    no L2i file for any one of the dates. A date that fails does not stop
    the remaining dates from being converted.
    """  # ruff:ignore[D301]
    if verbose and quiet:
        raise click.UsageError(  # ruff:ignore[TRY003]
            "-v/--verbose and -q/--quiet cannot be used together"  # ruff:ignore[EM101]
        )
    exit_codes = {
        _convert(
            date,
            verbose=verbose,
            quiet=quiet,
            l2dir=l2dir,
            l3dir=pathlib.Path() if l3dir is None else l3dir,
            logdir=logdir,
            control=control,
        )
        for date in dates
    }
    # A failure to convert takes precedence over a date with no data,
    # since it is more likely to need investigating
    for exit_code in (EXIT_FAILURE, EXIT_NO_DATA):
        if exit_code in exit_codes:
            raise SystemExit(exit_code)


def _convert(  # ruff:ignore[PLR0913]
    date: datetime.date,
    *,
    verbose: int,
    quiet: bool,
    l2dir: pathlib.Path,
    l3dir: pathlib.Path,
    logdir: pathlib.Path | None,
    control: dict[str, Any],
) -> int:
    """
    Make the L3i file for one date, with its own log file.

    Returns
    -------
    int
        ``0`` if the L3i file was made, `EXIT_NO_DATA` if there is no L2i
        file for the date, and `EXIT_FAILURE` otherwise.
    """
    log_file = _log_file_path(logdir, date)
    with configure_logging(
        level=console_level(verbose=verbose, quiet=quiet),
        log_file=log_file,
        file_mode="exclusive",
        capture_warnings=True,
    ):
        ctx = click.get_current_context()
        logger.info("Running %s with options %s", ctx.command_path, ctx.params)
        logger.info("Writing log file %s", log_file)
        try:
            l3files = spp_swp_spc_l2i_to_l3_date(
                date, l2dir=l2dir, l3dir=l3dir, **control
            )
        except Exception:
            # Record the traceback in the log file as well as on the screen
            logger.exception("Could not make the L3i file for %s", date)
            return EXIT_FAILURE
        if not l3files:
            logger.error(
                "Could not make the L3i file for %s: there is no L2i file in %s",
                date,
                l2dir,
            )
            return EXIT_NO_DATA
        return 0


if __name__ == "__main__":
    l2_to_l3()
