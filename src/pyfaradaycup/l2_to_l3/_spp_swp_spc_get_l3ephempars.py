"""Port of ``spp_swp_spc_get_l3ephempars.pro``."""

from __future__ import annotations

__all__ = ["spp_swp_spc_get_l3ephempars"]

import datetime
import logging
import pathlib
import secrets
from typing import TYPE_CHECKING

import numpy as np
from scipy.io import readsav

from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import (
    Ephemeris,
    _valid_epochs,
    spp_swp_spc_load_ephemeris_standardset,
)
from pyfaradaycup.utils.idl import julday, median

if TYPE_CHECKING:
    import os

logger = logging.getLogger(__name__)

_MIN_EPOCHS = 2
"""The fewest times between 2018 and 2030 for which IDL defines the median."""


def _median_date(epoch: np.ndarray) -> datetime.date:
    """Return the UTC date of the median time between 2018 and 2030."""
    jd = _valid_epochs(epoch)
    if jd.size < _MIN_EPOCHS:
        msg = f"At least {_MIN_EPOCHS} times must be between 2018 and 2030"
        raise ValueError(msg)
    start = datetime.date(2018, 1, 1)
    return start + datetime.timedelta(
        days=int(np.floor(float(median(jd)) - julday(start)))
    )


def _read_idl_cache(file: pathlib.Path) -> Ephemeris:
    """Read a cache file made by IDL, with the spectra moved to the first axis."""
    save = readsav(str(file))
    # readsav reverses IDL's order of dimensions, so cmat_full[i, *, *] is
    # cmat_full[..., i]. Icy gives a matrix with the column first, so its
    # reversed subscripts are the row and column.
    return Ephemeris(
        e=np.asarray(save["e"], dtype=np.int64),
        etgrid=np.asarray(save["etgrid"]),
        state_rtn=np.asarray(save["statertn"]),
        cmat_full=np.moveaxis(np.asarray(save["cmat_full"]), -1, 0),
        cmat_sunvec=np.asarray(save["cmat_sunvec"]).T,
        cmat_sunang=np.asarray(save["cmat_sunang"]),
        carrvec=np.asarray(save["carrvec"]),
        state_hgi=np.asarray(save["statehgi"]),
    )


def _read_cache(file: pathlib.Path) -> Ephemeris:
    """Read a cache file made by `_write_cache`."""
    with np.load(file) as data:
        values = {name: data[name] for name in data.files}
    # files written before the names of the SPKs were stored do not have them
    values["spks"] = tuple(str(name) for name in values.get("spks", ()))
    return Ephemeris(**values)


def _write_cache(file: pathlib.Path, ephemeris: Ephemeris) -> None:
    """Write a cache file, which is never incomplete at its final path."""
    file.parent.mkdir(parents=True, exist_ok=True)
    temporary = file.with_name(f".{file.stem}.{secrets.token_hex(8)}.tmp.npz")
    try:
        np.savez(temporary, **vars(ephemeris))
        temporary.replace(file)
    finally:
        temporary.unlink(missing_ok=True)


def spp_swp_spc_get_l3ephempars(  # ruff:ignore[PLR0913]
    epoch: np.ndarray,
    *,
    ephemeris_dir: str | os.PathLike[str] | None = None,
    moc_dir: str | os.PathLike[str] | None = None,
    soc_ephem_dir: str | os.PathLike[str] | None = None,
    spacecraft_ephemeris: str | os.PathLike[str] | None = None,
    planetary_ephemeris: str | os.PathLike[str] | None = None,
) -> Ephemeris:
    """
    Return the ephemeris for the spectra of a day, from a cache file if
    there is one for the same times.

    Parameters
    ----------
    epoch : numpy.ndarray
        The times, as ``CDF_TIME_TT2000`` values.
    ephemeris_dir : path-like, optional
        The directory of the cache files,
        ``YYYY/MM/spp_swp_spc_l3ephem_YYYYMMDD.idl`` from IDL or the same
        with ``.npz``, where a new one is written. The date is that of the
        median time. If it is not given, there is no cache.
    moc_dir, soc_ephem_dir, spacecraft_ephemeris, planetary_ephemeris : path-like, optional
        The kernels, for
        `~pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset.spp_swp_spc_load_ephemeris_standardset`.

    Returns
    -------
    Ephemeris
        The ephemeris.

    Raises
    ------
    ValueError
        If fewer than 2 times are between 2018 and 2030, for which the
        median is not defined in IDL either.

    Notes
    -----
    IDL uses a cache file if it has as many times and the sum of the
    differences of the times is 0. Here, every time must be the same. New
    cache files are NumPy files, since SciPy cannot write IDL save files.

    A cache file is used even if newer kernels have arrived since it was
    written, as in IDL.
    """
    epoch = np.asarray(epoch, dtype=np.int64)
    date = _median_date(epoch)
    cache = None
    if ephemeris_dir is not None:
        cache = (
            pathlib.Path(ephemeris_dir)
            / f"{date:%Y}"
            / f"{date:%m}"
            / f"spp_swp_spc_l3ephem_{date:%Y%m%d}.npz"
        )
        for file, read in (
            (cache.with_suffix(".idl"), _read_idl_cache),
            (cache, _read_cache),
        ):
            if not file.is_file():
                continue
            ephemeris = read(file)
            if np.array_equal(ephemeris.e, epoch):
                logger.info("Using the ephemeris in %s", file)
                return ephemeris
    logger.info("Computing the ephemeris with SPICE")
    ephemeris = spp_swp_spc_load_ephemeris_standardset(
        epoch,
        moc_dir=moc_dir,
        soc_ephem_dir=soc_ephem_dir,
        spacecraft_ephemeris=spacecraft_ephemeris,
        planetary_ephemeris=planetary_ephemeris,
    )
    if cache is not None:
        _write_cache(cache, ephemeris)
    return ephemeris
