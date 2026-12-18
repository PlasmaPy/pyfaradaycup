"""Port of ``spp_swp_spc_write_l3_spci_cdf.pro``."""

from __future__ import annotations

__all__ = ["L3_SKELETON", "crosspn", "spp_swp_spc_write_l3_spci_cdf"]

import dataclasses
import datetime
import functools
import logging
import pathlib
import re
from typing import TYPE_CHECKING, Any

import numpy as np
from spacepy import pycdf

from pyfaradaycup._paths import data_dir
from pyfaradaycup.l1_to_l2._calibration import _calfile
from pyfaradaycup.l1_to_l2._spp_swp_spc_crosstalk_correction_factor import (
    CROSSTALK_HISTORY,
    spp_swp_spc_crosstalk_correction_factor,
)
from pyfaradaycup.l1_to_l2._spp_swp_spc_get_effective_area import (
    EFFECTIVE_AREA_TABLE,
    _idl_function,
)
from pyfaradaycup.l1_to_l2._spp_swp_spc_moments import DTOR
from pyfaradaycup.l2_to_l3._spp_swp_spc_get1rdf import spp_swp_spc_get1rdf
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import (
    spp_swp_spc_get_angle_table,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_l3ephempars import (
    spp_swp_spc_get_l3ephempars,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_l3i_flagnames import spp_swp_spc_l3i_flagnames
from pyfaradaycup.utils._cdf import ignore_chararray_deprecation, temporary_path
from pyfaradaycup.utils.cdf_to_survey import _read_master_cdf, _write_data_to_cdf
from pyfaradaycup.utils.idl import cdf_epoch_tojuldays, julday, median

if TYPE_CHECKING:
    import os
    from collections.abc import Iterator

    from pyfaradaycup.l2_to_l3._spp_swp_spc_get1rdf import MomentEstimate, Rdf
    from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import Ephemeris
    from pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2 import L2i

logger = logging.getLogger(__name__)

L3_SKELETON = data_dir / "cdf_skeletons" / "psp_l3_spci_00000000_v08.cdf"
"""The skeleton of the L3i files, the last ``psp_l3_spci_000*.cdf``."""

_PREFIX = "spp_swp_spc_l3i_"

MIN_WINDOWS = 8
"""Spectra must have more valid windows than this to be analyzed."""

MIN_VOLT_RANGE = 100
"""The voltages of a spectrum must span more than this to be analyzed, in V."""

FULL_SCAN_MODES = (1, 5)
"""The values of ``MODE_FLAG`` for full scans of ions and electrons."""

FULL_SCAN_FLAG = 16
"""The subscript of the data quality flag for full scans."""


L2_CALIBRATIONS = ("sensorgainoffsets", "sensorgains", "sensorcrosstalk", "mvind2volt")
"""
The kinds of calibration files that the L1 to L2 step uses by default.

The thermal correction of the window widths is a formula, rather than the
``dVthermalcorrection`` file.
"""

_CALIBRATION_PREFIX = re.compile(r"^spp_swp_(?:spc_)?calfiles_spc_")


def _calibration_name(file: str | os.PathLike[str]) -> str:
    """
    Return the name of a calibration file in the style of ``Calibrations_used``.

    This is like ``psp_swp_spc_calfiles_effectiveAreaTable_v0`` for
    ``spp_swp_calfiles_spc_effectiveAreaTable_v0.idl``. Other names are kept.
    """
    return _CALIBRATION_PREFIX.sub("psp_swp_spc_calfiles_", pathlib.Path(file).stem)


def _calibrations_used(
    files: list[str | os.PathLike[str]], spks: tuple[str, ...]
) -> list[str]:
    """
    Return the entries of the ``Calibrations_used`` global attribute.

    These are the calibration files that L1 to L2 uses by default, since the
    L2i file does not say which were used, then ``files``, which L3 used, and
    then the names of the ephemerides.
    """
    l2files = [
        _calfile(None, f"spp_swp_calfiles_spc_{kind}_*.txt") for kind in L2_CALIBRATIONS
    ]
    return [*(_calibration_name(file) for file in (*l2files, *files)), *spks]


def crosspn(x1: np.ndarray, x2: np.ndarray) -> np.ndarray:
    """
    Return the cross product of two lists of vectors.

    Parameters
    ----------
    x1, x2 : numpy.ndarray
        Vectors, with shape ``(n, 3)`` or ``(3,)``. In IDL, the shape is
        ``[3, n]``.

    Returns
    -------
    numpy.ndarray
        The cross products, in the order of operations of IDL.

    Examples
    --------
    >>> import numpy as np
    >>> crosspn(np.array([0.0, 0.0, 1.0]), np.array([[1.0, 0.0, 0.0]])).tolist()
    [[0.0, 1.0, 0.0]]
    """
    x1, x2 = np.asarray(x1), np.asarray(x2)
    return np.stack(
        [
            x1[..., 1] * x2[..., 2] - x2[..., 1] * x1[..., 2],
            x1[..., 2] * x2[..., 0] - x2[..., 2] * x1[..., 0],
            x1[..., 0] * x2[..., 1] - x2[..., 0] * x1[..., 1],
        ],
        axis=-1,
    )


def _unit(vectors: np.ndarray) -> np.ndarray:
    """Return vectors divided by their lengths."""
    return vectors / np.sqrt(np.sum(vectors**2, axis=1))[:, np.newaxis]


def _spacecraft_velocity_rtn(ephemeris: Ephemeris) -> np.ndarray:
    """Return the velocity of the spacecraft in inertial RTN, in km/s."""
    rhat = _unit(ephemeris.state_hgi[:, :3])
    that = _unit(crosspn(np.array([0.0, 0.0, 1.0]), rhat))
    nhat = crosspn(rhat, that)
    velocity = ephemeris.state_hgi[:, 3:]
    return np.stack(
        [np.sum(velocity * axis, axis=1) for axis in (rhat, that, nhat)], axis=1
    )


@dataclasses.dataclass(frozen=True)
class _Skeleton:
    """The parts of a skeleton that are needed to make the buffer."""

    record_varying: dict[str, bool]
    shapes: dict[str, tuple[int, ...]]
    dtypes: dict[str, Any]
    fillvals: dict[str, Any]


def _read_skeleton(skeletonfile: pathlib.Path) -> _Skeleton:
    """Read the data and support data variables of a skeleton."""
    skeleton = _Skeleton({}, {}, {}, {})
    with ignore_chararray_deprecation(), pycdf.CDF(str(skeletonfile)) as cdf:
        for name in cdf:
            var = cdf.raw_var(name)
            var_type = var.attrs["VAR_TYPE"]
            if isinstance(var_type, bytes):
                var_type = var_type.decode()
            if str(var_type).strip() not in {"data", "support_data"}:
                continue
            skeleton.record_varying[name] = var.rv()
            skeleton.shapes[name] = var.shape[1:] if var.rv() else var.shape
            skeleton.dtypes[name] = pycdf.lib.numpytypedict[var.type()]
            skeleton.fillvals[name] = var.attrs["FILLVAL"]
    return skeleton


def _l3data(skeleton: _Skeleton, nspec: int) -> dict[str, np.ndarray]:
    """Return arrays of the fill values of the variables of the skeleton."""
    return {
        name: np.full(
            (nspec, *shape) if skeleton.record_varying[name] else shape,
            skeleton.fillvals[name],
            dtype=skeleton.dtypes[name],
        )
        for name, shape in skeleton.shapes.items()
    }


def _savefile(l3dir: pathlib.Path, epoch: np.ndarray, fillval: int) -> pathlib.Path:
    """
    Return the next version of the L3i file for the day of the median time.

    As in IDL, the Julian days of the valid times are subscripted with the
    subscripts of the valid times a second time, which matters only if
    there are fill values, and the subscripts are clipped.
    """
    ok = np.flatnonzero(epoch != fillval)
    if ok.size == 0:
        msg = "Every time of the L2i file is a fill value"
        raise ValueError(msg)
    jds = cdf_epoch_tojuldays(epoch[ok])
    jd = float(median(jds[np.clip(ok, 0, jds.size - 1)]))
    origin = datetime.date(2000, 1, 1)
    date = origin + datetime.timedelta(days=int(np.floor(jd - julday(origin))))
    savepath = l3dir / f"{date:%Y}" / f"{date:%m}"
    stem = f"{_PREFIX}{date:%Y%m%d}"
    versions = [
        int(match.group(1))
        for path in savepath.glob(f"{stem}_*.cdf")
        if (match := re.search(r"(\d\d)\.cdf$", path.name))
    ]
    version = max(versions) + 1 if versions else 0
    return savepath / f"{stem}_v{version:02d}.cdf"


@dataclasses.dataclass(frozen=True)
class _Window:
    """The valid windows of a spectrum, as given to ``spp_swp_spc_get1rdf``."""

    volt: np.ndarray
    dvolt: np.ndarray
    currents: list[np.ndarray]
    delta_vars: np.ndarray


def _windows(
    dat: L2i, *, min_volt: float, max_volt: float, abc_only: bool
) -> Iterator[_Window | None]:
    """Yield the valid windows of each spectrum, or `None` if it is not analyzed."""
    mvlo, mvhi = dat["mv_lo"].dat, dat["mv_hi"].dat
    fillval = dat["mv_lo"].fillval
    mv = (mvlo + mvhi) / 2
    dmv = mvhi - mvlo
    plates = "abca" if abc_only else "abcd"
    currents = [dat[f"{plate}_current"].dat for plate in plates]
    deltas = [dat[f"{plate}_current_delta_var"].dat for plate in plates]
    time = dat["measurement_time"]
    for i in range(mvlo.shape[0]):
        ok = (mvlo[i] != fillval) & (mvhi[i] != fillval)
        for plate, current in zip("abcd", currents, strict=True):
            ok &= current[i] != dat[f"{plate}_current"].fillval
        ok &= (mvlo[i] > min_volt) & (mvhi[i] < max_volt)
        ok &= time.dat[i] != time.fillval
        if ok.sum() <= MIN_WINDOWS or not np.ptp(mvlo[i][ok]) > MIN_VOLT_RANGE:
            yield None
            continue
        yield _Window(
            volt=mv[i][ok],
            dvolt=dmv[i][ok],
            currents=[current[i][ok] for current in currents],
            delta_vars=np.stack([delta[i][ok] for delta in deltas], axis=1),
        )


def _velocity(
    u: np.float64, phi: np.float32, theta: np.float32
) -> tuple[np.ndarray, np.float32, np.float32]:
    """Return the velocity in the spacecraft frame, and the cosines of the angles squared."""
    angles = np.array([phi, theta], dtype=np.float32)
    tan_phi, tan_theta = _idl_function(np.tan, angles)
    cos = _idl_function(np.cos, angles)
    cos2_phi, cos2_theta = cos * cos
    velocity = np.array([u * tan_phi, u * (-tan_theta), -u], dtype=np.float64)
    return velocity, cos2_phi, cos2_theta


def _velocity_and_uncertainty(  # ruff:ignore[PLR0913]
    u: np.float64,
    du: np.float32,
    phi: np.float32,
    theta: np.float32,
    dphi: np.float32,
    dtheta: np.float32,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the velocity in the spacecraft frame and its uncertainty, in km/s."""
    velocity, cos2_phi, cos2_theta = _velocity(u, phi, theta)
    uncertainty = np.array(
        [
            np.sqrt((velocity[0] * du / u) ** 2 + (u * dphi / cos2_phi) ** 2),
            np.sqrt((velocity[1] * du / u) ** 2 + (u * dtheta / cos2_theta) ** 2),
            du,
        ],
        dtype=np.float64,
    )
    return velocity, uncertainty


def _range(
    estimates: tuple[MomentEstimate, ...], name: str
) -> tuple[np.float64, np.float64]:
    """Return the least and greatest values of the first four estimates with uncertainties."""
    values = np.array([getattr(e, name) for e in estimates[:4]], dtype=np.float64)
    deltas = np.array([getattr(e, f"d{name}") for e in estimates[:4]], dtype=np.float64)
    # IDL's min and max with /nan give NaN if every value is NaN, as fmin does
    return (
        functools.reduce(np.fmin, values - deltas),
        functools.reduce(np.fmax, values + deltas),
    )


@dataclasses.dataclass(frozen=True)
class _Record:
    """Where to put the results for a spectrum, and its rotation into RTN."""

    data: dict[str, np.ndarray]
    i: int
    cmat: np.ndarray
    vsc_rtn: np.ndarray

    def put(self, name: str, value: Any) -> None:  # ruff:ignore[ANN401]
        """Set a variable of this spectrum, in the type of the variable."""
        self.data[name][self.i] = value

    def rotate_uncertainty(self, uncertainty: np.ndarray) -> np.ndarray:
        """Rotate uncertainties into RTN, by summing in quadrature."""
        return np.sqrt(np.abs(self.cmat).T @ uncertainty**2)

    def put_velocity(
        self, name: str, velocity: np.ndarray, uncertainty: np.ndarray
    ) -> None:
        """Set the velocity in the spacecraft frame and in inertial RTN."""
        self.put(f"{name}_SC", velocity)
        self.put(f"{name}_SC_uncertainty", uncertainty)
        self.put(f"{name}_RTN", self.cmat.T @ velocity + self.vsc_rtn)
        self.put(f"{name}_RTN_uncertainty", self.rotate_uncertainty(uncertainty))

    def put_fit(
        self,
        estimate: MomentEstimate,
        names: tuple[str, str, str],
        angles: tuple[np.float32, np.float32, np.float32, np.float32],
    ) -> None:
        """Set the density, thermal speed, and velocity of a fit."""
        n, w, v = names
        self.put(n, estimate.n)
        self.put(f"{n}_uncertainty", estimate.dn)
        self.put(w, estimate.w)
        self.put(f"{w}_uncertainty", estimate.dw)
        self.put_velocity(
            v, *_velocity_and_uncertainty(estimate.u, estimate.du, *angles)
        )


def _put_moments(record: _Record, result: Rdf) -> None:
    """
    Set the moments of a spectrum.

    As in IDL, ``deltahigh`` of the velocity is from the lowest estimate and
    ``deltalow`` from the highest, as they are for the component -Z, and
    ``vp_moment_RTN_deltalow`` is made from ``deltahigh``.
    """
    estimate = result.estimates[3]
    lowest, highest = _range(result.estimates, "u")
    # IDL stores these as single precision before it uses them
    high = np.float32(estimate.u - lowest)
    low = np.float32(highest - estimate.u)
    du = np.abs(high + low)
    velocity, uncertainty = _velocity_and_uncertainty(
        estimate.u, du, result.phi, result.theta, result.dphi, result.dtheta
    )
    for name in ("n", "w"):
        value = getattr(estimate, name)
        lowest, highest = _range(result.estimates, name)
        record.put(f"{name}p_moment", value)
        record.put(f"{name}p_moment_deltalow", value - lowest)
        record.put(f"{name}p_moment_deltahigh", highest - value)
    record.put("vp_moment_SC", velocity)
    deltahigh = np.array([*uncertainty[:2], high], dtype=np.float32)
    deltalow = np.array([*uncertainty[:2], low], dtype=np.float32)
    record.put("vp_moment_SC_deltahigh", deltahigh)
    record.put("vp_moment_SC_deltalow", deltalow)
    record.put("vp_moment_RTN", record.cmat.T @ velocity + record.vsc_rtn)
    rtn_delta = record.rotate_uncertainty(deltahigh)
    record.put("vp_moment_RTN_deltahigh", rtn_delta)
    record.put("vp_moment_RTN_deltalow", rtn_delta)


def _put_result(record: _Record, result: Rdf, *, full_scan: bool) -> None:
    """Set the variables of a spectrum that was analyzed."""
    estimates = result.estimates
    angles = (result.phi, result.theta, result.dphi, result.dtheta)
    record.put_fit(estimates[4], ("np_fit", "wp_fit", "vp_fit"), angles)
    record.put_fit(estimates[5], ("np1_fit", "wp1_fit", "vp1_fit"), angles)
    if estimates[6].n > 0:
        record.put_fit(
            estimates[6],
            ("n3_fit", "w3_fit", "v3_fit"),
            (result.phi_p2, result.theta_p2, result.dphi_p2, result.dtheta_p2),
        )
        record.put("pop3_mtoq", 1.0)

    # the alpha particles have the velocity of the protons, and the
    # uncertainties that are not set here are fill values
    record.put("na_fit", estimates[7].n)
    record.put("na_fit_uncertainty", estimates[7].n / 2.0)
    record.put("wa_fit", estimates[7].w)
    for frame in ("SC", "RTN"):
        record.put(f"va_fit_{frame}", record.data[f"vp_fit_{frame}"][record.i])

    _put_moments(record, result)
    record.put("DQF", result.flags)
    record.data["DQF"][record.i, FULL_SCAN_FLAG] = full_scan


def _write(
    savefile: pathlib.Path,
    skeletonfile: pathlib.Path,
    buffer: dict[str, np.ndarray],
    calibrations: list[str],
) -> None:
    """Write the L3i file at a temporary path, and then rename it."""
    savefile.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = temporary_path(savefile)
    try:
        with ignore_chararray_deprecation():
            _read_master_cdf(skeletonfile, tmp_file)
            _write_data_to_cdf(
                tmp_file,
                buffer,
                logical_file_id=savefile.stem,
                global_attributes={"Calibrations_used": calibrations},
            )
        tmp_file.replace(savefile)
    except BaseException:
        tmp_file.unlink(missing_ok=True)
        raise


def spp_swp_spc_write_l3_spci_cdf(  # ruff:ignore[PLR0913]
    dat: L2i,
    *,
    l3dir: str | os.PathLike[str],
    skeletonfile: str | os.PathLike[str] = L3_SKELETON,
    savefile: str | os.PathLike[str] | None = None,
    uvphithetalookup_file: str | os.PathLike[str] | None = None,
    effective_area_table_file: str | os.PathLike[str] | None = None,
    coupling_history_file: str | os.PathLike[str] | None = None,
    ew_timedep_correct: bool = False,
    ns_timedep_correct: bool = False,
    min_volt: float = 0.0,
    max_volt: float = 6000.0,
    abc_only: bool = False,
    ephemeris_dir: str | os.PathLike[str] | None = None,
    moc_dir: str | os.PathLike[str] | None = None,
    soc_ephem_dir: str | os.PathLike[str] | None = None,
    spacecraft_ephemeris: str | os.PathLike[str] | None = None,
    planetary_ephemeris: str | os.PathLike[str] | None = None,
) -> pathlib.Path:
    """
    Analyze each spectrum of an L2i file, and write the L3i file.

    Parameters
    ----------
    dat : L2i
        The L2i file, from
        `~pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2.spp_swp_spc_load_l2`.
    l3dir : path-like
        The L3 directory, where ``YYYY/MM/`` subdirectories are made
        (``l3_path`` in IDL).
    skeletonfile : path-like, optional
        The skeleton of the L3i file.
    savefile : path-like, optional
        The file to write. Defaults to the next version of
        ``l3dir/YYYY/MM/spp_swp_spc_l3i_YYYYMMDD_vNN.cdf``, for the date of
        the median time.
    uvphithetalookup_file : path-like, optional
        The flow angle lookup table, for
        `~pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table.spp_swp_spc_get_angle_table`.
    effective_area_table_file : path-like, optional
        The effective area table.
    coupling_history_file : path-like, optional
        The history of the crosstalk coupling.
    ew_timedep_correct, ns_timedep_correct : bool, default: False
        Whether to correct the east–west and north–south ratios of the
        currents for the time-dependent crosstalk. The releases are made
        with ``ew_timedep_correct``.
    min_volt, max_volt : float
        The windows between these voltages are used. Defaults to 0 V and
        6000 V.
    abc_only : bool, default: False
        Whether to replace the current on plate D with that on plate A.
    ephemeris_dir : path-like, optional
        The directory of the ephemeris cache files.
    moc_dir, soc_ephem_dir, spacecraft_ephemeris, planetary_ephemeris : path-like, optional
        The SPICE kernels, for
        `~pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset.spp_swp_spc_load_ephemeris_standardset`.

    Returns
    -------
    pathlib.Path
        The L3i file.

    Raises
    ------
    FileNotFoundError
        If the flow angle lookup table or a SPICE kernel does not exist.
    ValueError
        If the times are all fill values, or too few are between 2018 and
        2030.

    Notes
    -----
    The keywords of IDL's ``control`` structure are arguments here, except
    ``saltandpepper_filter``, which is not ported.

    As in IDL, the variables of a spectrum that is not analyzed, and values
    that are NaN or infinite, are fill values, and ``array32_index`` and
    ``general_flag`` are always fill values.

    The ``Calibrations_used`` global attribute lists the calibration files
    and ephemerides that were used, rather than the list of the skeleton,
    which is out of date. The L2i file does not say which calibration files
    it was made with, so the defaults of the L1 to L2 step are listed.

    The file is written at a temporary path and then renamed.
    """
    epoch = np.asarray(dat["epoch"].dat, dtype=np.int64)
    l3dir = pathlib.Path(l3dir)
    skeletonfile = pathlib.Path(skeletonfile)
    if savefile is None:
        savefile = _savefile(l3dir, epoch, dat["epoch"].fillval)
    savefile = pathlib.Path(savefile)

    get_kew, get_kns = spp_swp_spc_crosstalk_correction_factor(
        epoch, file=coupling_history_file
    )
    ones = np.ones(epoch.size, dtype=np.float32)
    kew = get_kew if ew_timedep_correct else ones
    kns = get_kns if ns_timedep_correct else ones

    skeleton = _read_skeleton(skeletonfile)
    l3data = _l3data(skeleton, epoch.size)
    l3data["Epoch"][:] = epoch

    ephemeris = spp_swp_spc_get_l3ephempars(
        epoch,
        ephemeris_dir=ephemeris_dir,
        moc_dir=moc_dir,
        soc_ephem_dir=soc_ephem_dir,
        spacecraft_ephemeris=spacecraft_ephemeris,
        planetary_ephemeris=planetary_ephemeris,
    )
    vsc_rtn = _spacecraft_velocity_rtn(ephemeris)
    x, y, z = ephemeris.carrvec[:, :3].T
    l3data["carr_longitude"][:] = np.arctan2(y, x) / DTOR
    l3data["carr_latitude"][:] = np.arctan2(z, np.sqrt(y**2 + x**2)) / DTOR
    l3data["sc_pos_HCI"][:] = ephemeris.state_hgi[:, :3]
    l3data["sc_vel_HCI"][:] = ephemeris.state_hgi[:, 3:]

    angle_table = spp_swp_spc_get_angle_table(uvphithetalookup_file)
    full_scan = np.isin(dat["mode_flag"].dat, FULL_SCAN_MODES)
    analyzed = 0
    windows = _windows(dat, min_volt=min_volt, max_volt=max_volt, abc_only=abc_only)
    # overflows become infinite, and then fill values
    with np.errstate(all="ignore"):
        for i, window in enumerate(windows):
            if window is None:
                continue
            result = spp_swp_spc_get1rdf(
                window.volt,
                window.dvolt,
                *window.currents,
                delta_vars=window.delta_vars,
                angle_table=angle_table,
                effective_area_table=effective_area_table_file,
                kew=kew[i],
                kns=kns[i],
            )
            if result is None:
                continue
            analyzed += 1
            record = _Record(l3data, i, ephemeris.cmat_full[i], vsc_rtn[i])
            _put_result(record, result, full_scan=bool(full_scan[i]))

    for name, values in l3data.items():
        if np.issubdtype(values.dtype, np.floating):
            values[~np.isfinite(values)] = skeleton.fillvals[name]
    buffer = {**l3data, "DQF_flagnames": np.array(spp_swp_spc_l3i_flagnames())}
    calibrations: list[str | os.PathLike[str]] = [
        angle_table.file,
        effective_area_table_file or EFFECTIVE_AREA_TABLE,
    ]
    if ew_timedep_correct or ns_timedep_correct:
        calibrations.append(coupling_history_file or CROSSTALK_HISTORY)
    _write(
        savefile, skeletonfile, buffer, _calibrations_used(calibrations, ephemeris.spks)
    )
    logger.info(
        "Wrote %d spectra to %s, of which %d were analyzed",
        epoch.size,
        savefile,
        analyzed,
    )
    return savefile
