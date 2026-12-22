"""Port of ``spp_swp_spc_load_ephemeris_standardset.pro``."""

from __future__ import annotations

__all__ = [
    "MOC_DIR_ENV",
    "Ephemeris",
    "get_lte_kernels",
    "spp_swp_spc_load_ephemeris_standardset",
]

import dataclasses
import datetime
import logging
import os
import pathlib
import re

import numpy as np
import spiceypy

from pyfaradaycup._paths import data_dir
from pyfaradaycup.decommutator._l0_to_l05 import _unload_kernels_afterward
from pyfaradaycup.utils.idl import cdf_epoch_tojuldays, julday

logger = logging.getLogger(__name__)

MOC_DIR_ENV = "PYFARADAYCUP_MOC_DIR"
"""The environment variable for the ``moc_data_products`` directory."""

SPICE_KERNEL_DIR = data_dir / "spice_kernels"
"""The text kernels in ``code_path + 'spice_kernels/'`` in IDL."""

SPACECRAFT_ID = -96
"""The NAIF ID of Parker Solar Probe."""

CK_TOLERANCE = 300
"""The tolerance for looking up the attitude, in ticks of the spacecraft clock."""

_ATTITUDE_FILE = re.compile(r"_(\d{4})_(\d{3})_(\d{2})\.ah\.bc$")
_RECONSTRUCTED_FILE = re.compile(r"_(\d{8})_(\d{8})_merge\.bsp$")

_LAST_HOUR = 23.9999999
"""The hour of the last day of a reconstructed ephemeris that IDL uses as its end."""


@dataclasses.dataclass(frozen=True)
class Ephemeris:
    """
    The ephemeris for the spectra of a day.

    Arrays have the spectra along the first axis, while ``stateRTN``,
    ``stateHGI``, and ``carrvec`` have them along the last axis in IDL.
    """

    e: np.ndarray
    """The times, as ``CDF_TIME_TT2000`` values (``epoch`` in IDL)."""

    etgrid: np.ndarray
    """The times given to SPICE, ``1e-9 * e``."""

    state_rtn: np.ndarray
    """The position (km) and velocity (km/s) in PSP_RTN, with shape ``(n, 6)``."""

    cmat_full: np.ndarray
    """
    The rotation from PSP_RTN to the spacecraft frame, with shape ``(n, 3,
    3)``, so that ``cmat_full[i, k]`` is the axis ``k`` of the spacecraft in
    PSP_RTN. It is NaN where there is no attitude.
    """

    cmat_sunvec: np.ndarray
    """The direction of -Z of the spacecraft in PSP_RTN, with shape ``(n, 3)``."""

    cmat_sunang: np.ndarray
    """The R component of `cmat_sunvec`."""

    carrvec: np.ndarray
    """The position (km) and velocity (km/s) in IAU_SUN, with shape ``(n, 6)``."""

    state_hgi: np.ndarray
    """
    The position (km) and velocity (km/s) in HCI, with shape ``(n, 6)``
    (``stateHGI`` in IDL, which is in HCI in spite of its name).
    """

    spks: tuple[str, ...] = ()
    """
    The names of the planetary and spacecraft ephemerides (SPKs), or none if
    they are not known, as for a cache file from IDL.
    """


def _moc_dir(moc_dir: str | os.PathLike[str] | None) -> pathlib.Path:
    """
    Return the ``moc_data_products`` directory.

    Raises
    ------
    FileNotFoundError
        If ``moc_dir`` is `None` and the environment variable is not set.
    """
    if moc_dir is None:
        moc_dir = os.environ.get(MOC_DIR_ENV)
    if not moc_dir:
        msg = (
            "The SPICE kernels are not distributed with pyfaradaycup. Give the "
            f"moc_data_products directory, or set {MOC_DIR_ENV} to it."
        )
        raise FileNotFoundError(msg)
    return pathlib.Path(moc_dir)


def _last_file(directory: pathlib.Path, pattern: str) -> pathlib.Path | None:
    """Return the last match in ``directory``, like ``file_search(...)[-1]``."""
    files = sorted(directory.glob(pattern), key=str)
    return files[-1] if files else None


def _yyyymmdd(text: str) -> datetime.date:
    """Return the date of a string such as ``20180812``."""
    return datetime.date(int(text[:4]), int(text[4:6]), int(text[6:]))


def get_lte_kernels(
    lim1: float,
    lim2: float,
    *,
    moc_dir: str | os.PathLike[str],
    soc_ephem_dir: str | os.PathLike[str] | None = None,
    predicts: bool = False,
) -> pathlib.Path:
    """
    Choose the long term ephemeris (SPK) of the spacecraft.

    This is the last reconstructed ephemeris, if the dates in its name
    overlap the range of times, and otherwise the last predicted one.

    Parameters
    ----------
    lim1, lim2 : float
        The range of Julian days.
    moc_dir : path-like
        The ``moc_data_products`` directory, with the predicted ephemerides
        in ``ephemerides/spp_nom_20180812_*_v*_*.bsp``.
    soc_ephem_dir : path-like, optional
        The directory with the reconstructed ephemerides,
        ``spp_recon_*_*_merge.bsp``. Defaults to
        ``teams/psp_soc/soc_ephem/ephem_current`` beside ``moc_dir``.
    predicts : bool, default: False
        Whether to always use the predicted ephemeris.

    Returns
    -------
    pathlib.Path
        The SPK file.

    Raises
    ------
    FileNotFoundError
        If there is no predicted ephemeris when one is needed.

    Notes
    -----
    As in IDL, only the last reconstructed ephemeris is considered.

    In IDL, the swap for limits that are reversed sets both to the lower
    one, so the range is only the lower limit, which is corrected here.
    The L2 to L3 step never reverses them. If there is no reconstructed
    ephemeris, IDL stops, and the predicted one is used here.
    """
    moc_dir = pathlib.Path(moc_dir)
    if soc_ephem_dir is None:
        soc_ephem_dir = (
            moc_dir.parent / "teams" / "psp_soc" / "soc_ephem" / "ephem_current"
        )
    jdmin, jdmax = sorted((lim1, lim2))
    reconstructed = _last_file(pathlib.Path(soc_ephem_dir), "spp_recon_*_*_merge.bsp")
    if reconstructed is not None and not predicts:
        match = _RECONSTRUCTED_FILE.search(reconstructed.name)
        if match is not None:
            start = julday(_yyyymmdd(match[1]))
            end = julday(_yyyymmdd(match[2])) + _LAST_HOUR / 24
            if start <= jdmax and end >= jdmin:
                return reconstructed
    predicted = _last_file(moc_dir / "ephemerides", "spp_nom_20180812_*_v*_*.bsp")
    if predicted is None:
        msg = f"There is no predicted ephemeris in {moc_dir / 'ephemerides'}"
        raise FileNotFoundError(msg)
    return predicted


def _attitude_kernels(
    moc_dir: pathlib.Path, jdmin: float, jdmax: float
) -> list[pathlib.Path]:
    """
    Return the attitude history (CK) with the highest version for each day
    from ``jdmin - 1`` to ``jdmax + 1``.
    """
    latest: dict[float, tuple[int, pathlib.Path]] = {}
    for file in sorted(moc_dir.glob("attitude_history/*/spp_*.ah.bc"), key=str):
        match = _ATTITUDE_FILE.search(file.name)
        if match is None:
            continue
        year, doy, version = (int(group) for group in match.groups())
        jd = julday(datetime.date(year, 1, 1)) + doy - 1.0
        # of equal versions, IDL's max uses the first
        if jd not in latest or version > latest[jd][0]:
            latest[jd] = (version, file)
    return [latest[jd][1] for jd in sorted(latest) if jdmin - 1 <= jd <= jdmax + 1]


def _text_kernel(
    moc_dir: pathlib.Path, subdirectory: str, pattern: str
) -> pathlib.Path:
    """Return the last kernel of a kind in ``moc_dir``, or in the package data."""
    file = _last_file(moc_dir / subdirectory, pattern) or _last_file(
        data_dir / "moc_data_products" / subdirectory, pattern
    )
    if file is None:
        msg = f"No {pattern} kernel was found"
        raise FileNotFoundError(msg)
    return file


def _valid_epochs(epoch: np.ndarray) -> np.ndarray:
    """Return the Julian days of the times with years 2018 to 2030."""
    jd = cdf_epoch_tojuldays(epoch)
    first = julday(datetime.date(2018, 1, 1))
    last = julday(datetime.date(2031, 1, 1))
    return jd[(jd >= first) & (jd < last)]


def _kernels(
    epoch: np.ndarray,
    moc_dir: pathlib.Path,
    *,
    soc_ephem_dir: str | os.PathLike[str] | None,
    spacecraft_ephemeris: str | os.PathLike[str] | None,
    planetary_ephemeris: str | os.PathLike[str] | None,
) -> list[pathlib.Path]:
    """Return the kernels to load for some times, in the order that IDL loads them."""
    jd = _valid_epochs(epoch)
    if jd.size == 0:
        msg = "No time is between 2018 and 2030"
        raise ValueError(msg)
    # long64 truncates toward zero
    jdmax = int(jd.max() + 1)
    jdmin = int(jd.min() - 1)
    if planetary_ephemeris is None:
        planetary_ephemeris = moc_dir / "planetary_ephemeris" / "de430.bsp"
    if spacecraft_ephemeris is None:
        spacecraft_ephemeris = get_lte_kernels(
            jdmin, jdmax + 0.1, moc_dir=moc_dir, soc_ephem_dir=soc_ephem_dir
        )
    attitude = _attitude_kernels(moc_dir, jdmin, jdmax)
    if not attitude:
        logger.warning("There are no attitude kernels in %s for these times", moc_dir)
    return [
        pathlib.Path(planetary_ephemeris),
        SPICE_KERNEL_DIR / "heliospheric.tf",
        _text_kernel(moc_dir, "leap_second_kernel", "naif0012.tls"),
        SPICE_KERNEL_DIR / "pck00010.tpc",
        SPICE_KERNEL_DIR / "spp_vDRAFT_20180830.tf",
        moc_dir / "frame_kernel" / "psp_dyn_2018_135_100.tf",
        _text_kernel(moc_dir, "operations_sclk_kernel", "*.tsc"),
        pathlib.Path(spacecraft_ephemeris),
        *attitude,
    ]


def _states(etgrid: np.ndarray, frame: str) -> np.ndarray:
    """Return the state of the spacecraft from the Sun in a frame, without corrections."""
    return np.array(
        [
            spiceypy.spkezr(str(SPACECRAFT_ID), et, frame, "None", "Sun")[0]
            for et in etgrid
        ]
    ).reshape(-1, 6)


def _attitude(etgrid: np.ndarray) -> np.ndarray:
    """Return the rotations from PSP_RTN to the spacecraft, or NaN without an attitude."""
    cmat_full = np.full((etgrid.size, 3, 3), np.nan)
    if spiceypy.ktotal("CK") == 0:
        # ckgp raises an error if no attitude kernel is loaded
        return cmat_full
    with spiceypy.no_found_check():
        for i, et in enumerate(etgrid):
            sclk = spiceypy.sce2c(SPACECRAFT_ID, et)
            cmat, _, found = spiceypy.ckgp(
                SPACECRAFT_ID * 1000, sclk, CK_TOLERANCE, "PSP_RTN"
            )
            if found:
                cmat_full[i] = cmat
    n_missing = int(np.isnan(cmat_full[:, 0, 0]).sum())
    if n_missing:
        logger.warning(
            "There is no attitude for %d of %d times", n_missing, etgrid.size
        )
    return cmat_full


@_unload_kernels_afterward
def spp_swp_spc_load_ephemeris_standardset(
    epoch: np.ndarray,
    *,
    moc_dir: str | os.PathLike[str] | None = None,
    soc_ephem_dir: str | os.PathLike[str] | None = None,
    spacecraft_ephemeris: str | os.PathLike[str] | None = None,
    planetary_ephemeris: str | os.PathLike[str] | None = None,
) -> Ephemeris:
    """
    Compute the position, velocity, and attitude of the spacecraft with
    SPICE.

    Parameters
    ----------
    epoch : numpy.ndarray
        The times, as ``CDF_TIME_TT2000`` values.
    moc_dir : path-like, optional
        The ``moc_data_products`` directory, with
        ``frame_kernel/psp_dyn_2018_135_100.tf`` and the
        ``attitude_history``, ``ephemerides``, and ``planetary_ephemeris``
        directories. Defaults to the ``PYFARADAYCUP_MOC_DIR`` environment
        variable. The leap second and spacecraft clock kernels are those
        of the package data if it has none.
    soc_ephem_dir : path-like, optional
        The directory with the reconstructed ephemerides, for
        `get_lte_kernels`.
    spacecraft_ephemeris : path-like, optional
        The SPK of the spacecraft, instead of the one that
        `get_lte_kernels` chooses.
    planetary_ephemeris : path-like, optional
        The SPK of the planets. Defaults to
        ``moc_dir/planetary_ephemeris/de430.bsp``.

    Returns
    -------
    Ephemeris
        The ephemeris.

    Raises
    ------
    FileNotFoundError
        If a kernel is missing, or the directory is not given.
    ValueError
        If no time is between 2018 and 2030.
    spiceypy.exceptions.SpiceyError
        If SPICE cannot compute a state, such as for a fill value.

    Notes
    -----
    As in IDL, the time given to SPICE is ``1e-9 * epoch``, which takes TT
    as TDB. The error is at most about 1.7 ms.

    IDL does not check whether there is an attitude for each time. Here,
    ``cmat_full`` is NaN without one, so that the velocities in RTN will be
    fill rather than wrong.

    The kernels are unloaded afterward, except those that were already
    loaded, while IDL clears every kernel. The name ``SPP_SPACECRAFT`` of
    the spacecraft stays defined.
    """
    epoch = np.asarray(epoch, dtype=np.int64)
    kernels = _kernels(
        epoch,
        _moc_dir(moc_dir),
        soc_ephem_dir=soc_ephem_dir,
        spacecraft_ephemeris=spacecraft_ephemeris,
        planetary_ephemeris=planetary_ephemeris,
    )
    for kernel in kernels:
        if not kernel.is_file():
            msg = f"The SPICE kernel {kernel} does not exist"
            raise FileNotFoundError(msg)
        logger.debug("Loading the SPICE kernel %s", kernel)
        spiceypy.furnsh(str(kernel))

    etgrid = 1e-9 * epoch
    # without this, there are errors with the RTN frame
    spiceypy.boddef("SPP_SPACECRAFT", SPACECRAFT_ID)

    cmat_full = _attitude(etgrid)
    cmat_sunvec = -cmat_full[:, 2, :]
    return Ephemeris(
        e=epoch,
        etgrid=etgrid,
        state_rtn=_states(etgrid, "PSP_RTN"),
        cmat_full=cmat_full,
        cmat_sunvec=cmat_sunvec,
        cmat_sunang=cmat_sunvec[:, 0],
        carrvec=_states(etgrid, "IAU_SUN"),
        state_hgi=_states(etgrid, "HCI"),
        spks=tuple(kernel.name for kernel in kernels if kernel.suffix == ".bsp"),
    )
