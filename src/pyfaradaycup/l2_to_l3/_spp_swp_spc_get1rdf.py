"""Port of ``spp_swp_spc_get1rdf.pro``."""

from __future__ import annotations

__all__ = ["MomentEstimate", "Rdf", "spp_swp_spc_get1rdf"]

import dataclasses
import logging
from typing import TYPE_CHECKING

import numpy as np

from pyfaradaycup.l1_to_l2._spp_swp_spc_get_effective_area import (
    spp_swp_spc_get_effective_area,
)
from pyfaradaycup.l1_to_l2._spp_swp_spc_moments import DTOR
from pyfaradaycup.l1_to_l2._spp_swp_spc_voltwin2kmswin import spp_swp_spc_voltwin2kmswin
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angles import spp_swp_spc_get_angles
from pyfaradaycup.l2_to_l3._spp_swp_spc_pmax_response import (
    spp_swp_spc_pmax_response,
    spp_swp_spc_pmax_response_normal_curvefit,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_splineinvert import spp_swp_spc_splineinvert
from pyfaradaycup.l2_to_l3._spp_swp_spc_zmoments import spp_swp_spc_zmoments
from pyfaradaycup.utils.idl import fitcurve, interpol, label_region, median

if TYPE_CHECKING:
    import os

    from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import AngleTable
    from pyfaradaycup.l2_to_l3._spp_swp_spc_zmoments import ZMoments
    from pyfaradaycup.utils.idl import FitCurveResult

logger = logging.getLogger(__name__)

ROOT2Q_M = np.float32(13842.0)
"""``sqrt(2 e / m_p)`` in SI units, hard-coded in IDL."""

E_PC = 1.60218e-7
"""The elementary charge in pC, hard-coded in IDL."""

AREA0 = 137.260 * 1e-6
"""The base area of the sensor in m², hard-coded in IDL."""

M3PERCM3 = 1e-6
"""Cubic meters per cubic centimeter."""

MPERQ = np.float32(1.04396848e-8)
"""The mass to charge ratio of the proton in kg/C, hard-coded in IDL."""

N_FLAGS = 32
"""The number of data quality flags."""

SATURATION_PA = 1000
"""The current above which the saturation flag is set, in pA."""

# single precision literals and constants of IDL, as Python numbers so
# that they do not determine the type of a result
_SQRT2 = float(np.sqrt(np.float32(2)))
_PI = float(np.float32(np.pi))
_HWHM = float(np.sqrt(np.float32(-2) * np.log(np.float32(0.5))))
_ALPHA_FRACTION = float(np.float32(0.05))
_MAX_ALPHA_FRACTION = float(np.float32(0.06))

_MIN_FLAG_POINTS = 3
_MIN_FIT_POINTS = 5


@dataclasses.dataclass(frozen=True)
class MomentEstimate:
    """
    The density and speeds of a population (``moment_estimate`` in IDL).

    The uncertainties are single precision, since the first structure of
    this name in IDL has the single precision ``!values.f_nan`` for them.
    """

    type: str
    """The name of the estimator."""

    n: np.float64
    """The density in cm⁻³."""

    w: np.float64
    """The most probable thermal speed in km/s."""

    u: np.float64
    """The bulk speed toward the sensor in km/s."""

    dn: np.float32
    """The uncertainty of `n`."""

    dw: np.float32
    """The uncertainty of `w`."""

    du: np.float32
    """The uncertainty of `u`."""


@dataclasses.dataclass(frozen=True)
class Rdf:
    """The structure returned by `spp_swp_spc_get1rdf`."""

    estimates: tuple[MomentEstimate, ...]
    """
    The estimates from the peak and its half width, the total moment, the
    moment where the signal is above the noise, that moment near the peak,
    the fit of two proton Maxwellians together, the fits of the first and
    the second one, and the alpha particle limit model.
    """

    phi: np.float32
    """The east–west flow angle of the primary peak, in radians."""

    theta: np.float32
    """The north–south flow angle of the primary peak, in radians."""

    dphi: np.float32
    """The uncertainty of `phi`."""

    dtheta: np.float32
    """The uncertainty of `theta`."""

    phi_p2: np.float32
    """The east–west flow angle of the secondary peak, in radians."""

    theta_p2: np.float32
    """The north–south flow angle of the secondary peak, in radians."""

    dphi_p2: np.float32
    """The uncertainty of `phi_p2`."""

    dtheta_p2: np.float32
    """The uncertainty of `theta_p2`."""

    flags: np.ndarray
    """The data quality flags (``int16``), which are -1 where not known."""


@dataclasses.dataclass(frozen=True)
class _Spectrum:
    """The measured currents and noise of a spectrum."""

    volt: np.ndarray
    dvolt: np.ndarray
    a: np.ndarray
    b: np.ndarray
    c: np.ndarray
    d: np.ndarray
    itot: np.ndarray
    noisemid: np.float32
    noiselow: np.float32
    noisehi: np.float32
    err: np.ndarray
    """The uncertainty of the total current that the fits use."""

    vkms: np.ndarray
    """The mean speed of each window, in km/s (``vstar * 1d-3``)."""

    def respond(self, p: np.ndarray, **kwargs: float) -> np.ndarray:
        """Return the model current for the parameters ``p``."""
        return spp_swp_spc_pmax_response(self.volt, self.dvolt, p, **kwargs).current

    def fit(
        self, y: np.ndarray, peak: np.ndarray, weights: np.ndarray, guess: np.ndarray
    ) -> FitCurveResult:
        """Fit a Maxwellian to the currents ``y`` in the windows ``peak``."""
        # IDL computes the edges in the single precision of the voltages
        half = self.dvolt / 2.0
        x = np.stack([self.volt - half, self.volt + half], axis=1)
        return fitcurve(
            x[peak],
            y[peak],
            weights,
            guess,
            spp_swp_spc_pmax_response_normal_curvefit,
            noderivative=True,
        )


@dataclasses.dataclass(frozen=True)
class _Model:
    """The flux and distribution functions on the 1 V grid."""

    v: np.ndarray
    vstar: np.ndarray
    pv: np.ndarray
    pv_rezero: np.ndarray
    pv_err: np.ndarray
    pv_minnoise: np.ndarray

    @property
    def vkms(self) -> np.ndarray:
        """The speeds as ``vstar_model/1d3``."""
        return self.vstar.astype(np.float64) / 1e3

    @property
    def vkms_product(self) -> np.ndarray:
        """The speeds as ``vstar_model*1d-3``, which can round differently."""
        return self.vstar.astype(np.float64) * 1e-3

    def fv(self, pv: np.ndarray) -> np.ndarray:
        """Return the distribution in voltage for a flux function, in cm⁻³ V⁻¹."""
        return (
            M3PERCM3 * pv.astype(np.float64) / (AREA0 * E_PC * self.vstar.astype(float))
        )

    def vdf(self, pv: np.ndarray) -> np.ndarray:
        """Return the distribution in speed for a flux function, in cm⁻³ km⁻¹ s."""
        return (MPERQ * self.vstar) * self.fv(pv) * 1e3


@dataclasses.dataclass(frozen=True)
class _FlowAngles:
    """The flow angles and area correction of a peak."""

    phi: np.float32
    theta: np.float32
    sigma_phi: np.float32
    sigma_theta: np.float32
    afrac: np.float32
    sigma_afrac: np.float32
    off_table_flag: np.ndarray


def _max(array: np.ndarray) -> tuple[np.floating, int]:
    """
    Return the maximum and its first subscript, skipping NaNs.

    If every element is NaN, this returns NaN and 0.
    """
    if np.all(np.isnan(array)):
        return array[0], 0
    loc = int(np.nanargmax(array))
    return array[loc], loc


def _clip(subscripts: np.ndarray, size: int) -> np.ndarray:
    """Clip an array of subscripts to the array, as IDL does."""
    return np.clip(subscripts, 0, size - 1)


def _near(loc: int, size: int) -> np.ndarray:
    """Return the subscripts of a peak and its neighbors, clipped as in IDL."""
    return _clip(np.array([loc - 1, loc, loc + 1]), size)


def _peak(current: np.ndarray) -> tuple[np.ndarray, int, int]:
    """
    Return the windows to fit around the peak of a model current.

    These are the contiguous windows where the current is more than a
    fifth of the maximum, or 5 windows if there are fewer than that.

    Returns
    -------
    windows : numpy.ndarray
        The subscripts of the windows, clipped to the array.
    loc : int
        The subscript of the peak.
    npeak : int
        The number of windows above a fifth of the maximum.
    """
    maximum, loc = _max(current)
    regions = label_region(current > maximum / 5.0)
    windows = np.flatnonzero(regions == regions[loc])
    npeak = windows.size
    if npeak < _MIN_FIT_POINTS:
        windows = _clip(max(loc - 2, 0) + np.arange(_MIN_FIT_POINTS), current.size)
    return windows, loc, npeak


def _spectrum(  # ruff:ignore[PLR0913, PLR0917]
    volt: np.ndarray,
    dvolt: np.ndarray,
    a: np.ndarray,
    b: np.ndarray,
    c: np.ndarray,
    d: np.ndarray,
    delta_vars: np.ndarray | None,
) -> _Spectrum:
    """Return the total current, its uncertainty, and the noise levels."""
    itot = a + b + c + d
    noise_est1 = a[-1] + b[-1] + c[-1] + d[-1]
    noise_est0 = a[0] + b[0] + c[0] + d[0]
    if delta_vars is not None:
        uncertainty = np.sqrt(np.sum(delta_vars * delta_vars, axis=1))
    else:
        uncertainty = np.float32(0.04) * itot
    noise_difference = noise_est1 - noise_est0
    half = dvolt / 2.0
    window = spp_swp_spc_voltwin2kmswin(volt_hi=volt + half, volt_lo=volt - half)
    return _Spectrum(
        volt=volt,
        dvolt=dvolt,
        a=a,
        b=b,
        c=c,
        d=d,
        itot=itot,
        noisemid=(noise_est0 + noise_est1) / np.float32(2),
        noiselow=np.fmin(noise_est0, noise_est1),
        noisehi=np.fmax(noise_est0, noise_est1),
        err=np.sqrt(noise_difference * noise_difference + uncertainty * uncertainty),
        vkms=window.vkms_mid * 1e3 * 1e-3,
    )


def _flux_model(s: _Spectrum) -> _Model:
    """Return the total flux function on the 1 V grid, and that of the noise."""

    def phi_v(meas: np.ndarray | np.floating) -> np.ndarray:
        model = spp_swp_spc_splineinvert(s.volt, s.dvolt, meas, calcmodel=True).model
        assert model is not None  # ruff:ignore[S101]  # since calcmodel=True
        return model.phi_v

    grid = spp_swp_spc_splineinvert(s.volt, s.dvolt, s.a, calcmodel=True).model
    assert grid is not None  # ruff:ignore[S101]  # since calcmodel=True
    # noiselow is also the minimum noise level
    noise = phi_v(s.noiselow)
    pv = grid.phi_v + phi_v(s.b) + phi_v(s.c) + phi_v(s.d)
    return _Model(
        v=grid.v,
        vstar=ROOT2Q_M * np.sqrt(grid.v),
        pv=pv,
        pv_rezero=pv - noise,
        pv_err=phi_v(s.noisehi) - noise,
        pv_minnoise=noise,
    )


def _peak_halfwidth(m: _Model) -> tuple[np.float64, np.float64, np.float64]:
    """Return the speed, thermal speed, and density from the peak (estimator 0)."""
    vdf_rezero = m.vdf(m.pv_rezero)
    pkamp, loc = _max(vdf_rezero)
    regions = label_region(vdf_rezero > pkamp / 2.0)
    vkms = m.vkms
    halfmax = vkms[regions == regions[loc]]
    w = _SQRT2 * 0.5 * (halfmax.max() - halfmax.min()) / _HWHM
    n = m.vdf(m.pv)[loc] * np.sqrt(_PI * (w * w))
    return vkms[loc], w, n


def _proton_band(m: _Model, upk: np.float64) -> np.ndarray:
    """Return where the 1 V grid is in the energy band of the protons."""
    y = np.float32(0.1) * m.pv_rezero
    if y.size < 3:  # ruff:ignore[PLR2004]
        msg = "The 1 V grid has fewer than 3 points"
        raise IndexError(msg)
    y[:3] = 0  # clamp the low energy end
    pvalpha = interpol(y, np.float32(2) * m.v, m.v)
    pband = (
        (m.pv_rezero > np.float32(2) * pvalpha)
        & (m.pv_rezero > m.pv_err)
        & (np.abs(m.vkms_product) < _SQRT2 * upk)
    )
    pband[0] = False
    return pband


def _moment_estimate(name: str, mom: ZMoments) -> MomentEstimate:
    """Return the moments with the most probable thermal speed, in km/s."""
    return MomentEstimate(
        type=name,
        n=mom.moments[0],
        w=_SQRT2 * mom.moments[2] * 1e-3,
        u=mom.moments[1] * 1e-3,
        dn=np.float32(mom.sigma[0]),
        dw=np.float32(_SQRT2 * mom.sigma[2] * 1e-3),
        du=np.float32(mom.sigma[1] * 1e-3),
    )


def _fit_estimate(name: str, p: np.ndarray, sigma: np.ndarray) -> MomentEstimate:
    """Return the estimate for the parameters of a fit."""
    return MomentEstimate(
        type=name,
        n=p[2],
        w=p[1],
        u=p[0],
        dn=np.float32(sigma[2]),
        dw=np.float32(sigma[1]),
        du=np.float32(sigma[0]),
    )


def _two_maxwellians(
    p1: np.ndarray, sigma_p1: np.ndarray, p2: np.ndarray, sigma_p2: np.ndarray
) -> MomentEstimate:
    """
    Combine the two proton fits, and propagate their uncertainties.

    As in IDL, if there is no second population, the thermal speed and
    speed are those of the first, while the uncertainty of the density
    still includes that of the fit of the second.
    """
    u1, w1, n1 = p1
    u2, w2, n2 = p2
    du1, dw1, dn1 = sigma_p1
    du2, dw2, dn2 = sigma_p2
    nptot = n1 + n2
    nptot2 = nptot * nptot
    nreduced = n1 * n2 / nptot
    dnptot = np.sqrt(dn1 * dn1 + dn2 * dn2)
    vcom = (u1 * n1 + u2 * n2) / nptot
    dvpp = u1 - u2
    dvcom = np.sqrt(
        (n1 * (u1 - u2) * dn2 / nptot2) ** 2
        + (n2 * (u2 - u1) * dn1 / nptot2) ** 2
        + (n1 * du1 / nptot) ** 2
        + (n2 * du2 / nptot) ** 2
    )
    weq_sq = (
        (n1 * (w1 * w1)) / nptot
        + (n2 * (w2 * w2)) / nptot
        + nreduced * (dvpp * dvpp) / nptot
    )
    dweq_sq = np.sqrt(
        (n2 * (w1 * w1) * dn1 / nptot2) ** 2
        + (2.0 * n1 * w1 * dw1 / nptot) ** 2
        + (n1 * (w2 * w2) * dn2 / nptot2) ** 2
        + (2.0 * n2 * w2 * dw2 / nptot) ** 2
        + ((dvpp * dvpp) * ((n1 * dn2 * (n1 - n2)) / (nptot * nptot2))) ** 2
        + ((dvpp * dvpp) * ((n2 * dn1 * (n2 - n1)) / (nptot * nptot2))) ** 2
        + ((2.0 * nreduced / nptot) * dvpp * du1) ** 2
        + ((2.0 * nreduced / nptot) * dvpp * du2) ** 2
    )
    weq = np.sqrt(weq_sq)
    dweq = dweq_sq / (2.0 * np.sqrt(weq_sq))
    if not np.isfinite(weq):
        weq, dweq, vcom, dvcom = w1, dw1, u1, du1
    return MomentEstimate(
        type="proton 2-maxwellian fit",
        n=nptot,
        w=weq,
        u=vcom,
        dn=np.float32(dnptot),
        dw=np.float32(dweq),
        du=np.float32(dvcom),
    )


def _flow_angles(  # ruff:ignore[PLR0913]
    s: _Spectrum,
    loc: int,
    machnum: np.float64,
    *,
    kew: np.float32,
    kns: np.float32,
    angle_table: AngleTable,
    effective_area_table: str | os.PathLike[str] | None,
) -> _FlowAngles:
    """
    Return the flow angles and the area correction in the neighborhood of a
    peak, weighted by the current.

    The area correction is the ratio of the effective area to that at
    normal incidence in the analytic approximation.
    """
    near = _near(loc, s.itot.size)
    a, b, c, d, itot = (x[near] for x in (s.a, s.b, s.c, s.d, s.itot))
    vv = kew * ((d + a) - (b + c)) / itot
    uu = kns * ((d + c) - (b + a)) / itot
    machnums = np.full(near.size, machnum, dtype=np.float64)
    angles = spp_swp_spc_get_angles(us=uu, vs=vv, machnum=machnums, table=angle_table)

    def average(values: np.ndarray) -> np.float32:
        # NaNs are left out of the numerator only, as in IDL
        return np.float32(np.nansum(values * itot) / np.sum(itot))

    phi = average(angles.phi)
    theta = average(angles.theta)
    sigphi = np.sqrt(average((angles.phi - phi) * (angles.phi - phi)))
    sigtheta = np.sqrt(average((angles.theta - theta) * (angles.theta - theta)))

    # the errors from noise; these are arrays of one element, so that the
    # single precision arithmetic does not depend on the version of NumPy
    peak = np.array([loc])
    a, b, c, d, itot_peak = (x[peak] for x in (s.a, s.b, s.c, s.d, s.itot))
    kp = phi / (kew * ((d + a) - (b + c)) / itot_peak)
    di = np.array([s.noisemid]) / 4.0
    itot_sq = itot_peak * itot_peak
    dphi = np.sqrt(
        ((4.0 * (kp * kp)) / (itot_sq * itot_sq))
        * (2.0 * (di * di))
        * ((a + d) * (a + d) + (b + c) * (b + c))
    )[0]
    sigma_phi = np.sqrt(sigphi * sigphi + dphi * dphi)
    # IDL uses dphi rather than dtheta here
    sigma_theta = np.sqrt(sigtheta * sigtheta + dphi * dphi)

    normal = spp_swp_spc_get_effective_area(0.0, 0.0, approx=True, units="degrees").dat
    afracs = (
        spp_swp_spc_get_effective_area(
            angles.phi, angles.theta, machnum=machnums, table=effective_area_table
        ).dat
        / normal
    )
    afrac = average(afracs)
    sigafrac = np.sqrt(average((afracs - afrac) * (afracs - afrac)))
    area = spp_swp_spc_get_effective_area(
        (np.abs(phi) + np.abs(sigma_phi)) / DTOR,
        (np.abs(theta) + np.abs(sigma_theta)) / DTOR,
        machnum=machnum,
        table=effective_area_table,
        units="degrees",
    ).dat
    dafrac = np.float32(area / normal) - afrac
    return _FlowAngles(
        phi=phi,
        theta=theta,
        sigma_phi=sigma_phi,
        sigma_theta=sigma_theta,
        afrac=afrac,
        sigma_afrac=np.sqrt(dafrac * dafrac + sigafrac * sigafrac),
        off_table_flag=angles.off_table_flag,
    )


def _correct_density(estimate: MomentEstimate, angles: _FlowAngles) -> MomentEstimate:
    """Correct a density for the effective area of the sensor."""
    n = estimate.n / angles.afrac
    relative = estimate.dn / angles.afrac
    area = n * angles.sigma_afrac / angles.afrac
    return dataclasses.replace(
        estimate, n=n, dn=np.float32(np.sqrt(relative * relative + area * area))
    )


def _get1rdf(  # ruff:ignore[PLR0915]
    s: _Spectrum,
    *,
    kew: np.float32,
    kns: np.float32,
    angle_table: AngleTable,
    effective_area_table: str | os.PathLike[str] | None,
) -> Rdf:
    """Analyze a spectrum, without the error handling of IDL's ``CATCH``."""
    flags = np.full(N_FLAGS, -1, dtype=np.int16)
    itot = s.itot
    size = itot.size
    flags[4] = max(x.max() for x in (s.a, s.b, s.c, s.d)) > SATURATION_PA
    flags[15] = (s.noiselow > 6) and (s.noisehi > 6)  # ruff:ignore[PLR2004]
    flags[13] = np.count_nonzero(itot > s.noisehi) < 3  # ruff:ignore[PLR2004]

    m = _flux_model(s)
    ppa, ppaloc = _max(itot)
    flags[1] = ppa < np.float32(4) * s.noiselow
    flags[2] = ppa < s.noisehi
    flags[12] = s.volt[ppaloc] == s.volt.min()
    flags[11] = s.volt[ppaloc] == s.volt.max()

    # estimator 0: absolute peak and half width
    upk, wpk, npk = _peak_halfwidth(m)
    flags[5] = wpk >= upk

    pband = _proton_band(m, upk)
    band = np.flatnonzero(pband)
    # where() gives -1 if there are none, which is clipped to 0
    ends = band[[0, -1]] if band.size else np.array([0, 0])
    prange: np.ndarray = 1e-3 * m.vstar[ends].astype(np.float64)

    # estimators 1, 2, and 3: the full moment, the moment of the protons
    # above the noise, and that near the peak
    sigmask = (m.pv_rezero > m.pv_minnoise) & pband
    near_peak = np.abs(m.vkms_product - upk) < 4.0 * np.abs(wpk / _SQRT2)
    fv = m.fv(m.pv)
    fv_err = m.fv(m.pv_err)
    moments = [
        _moment_estimate(
            name, spp_swp_spc_zmoments(m.v, px, m.vstar, measure_errors=fv_err)
        )
        for name, px in (
            ("total moment", fv),
            ("s > ds moment", fv * sigmask),
            ("localized s > ds moment", fv * (sigmask & near_peak)),
        )
    ]

    # estimator 4: fit of the tallest peak
    guess = np.array([upk, wpk, npk])
    peak1, pk1loc, npeak1 = _peak(s.respond(guess))
    flags[3] = npeak1 < _MIN_FLAG_POINTS
    p1 = s.fit(itot, peak1, 1.0 / s.err[peak1], guess).a
    p1curr = s.respond(p1)
    # renormalize chi-squared to get realistic error bars
    tk = np.flatnonzero((s.vkms > prange.min()) & (s.vkms < prange.max()))
    ntk = tk.size
    if ntk < peak1.size:
        tk = peak1
    residual = itot - p1curr
    chisqdof = np.sum(((residual * residual) / s.err)[tk]) / np.float64(ntk - 3)
    fit1 = s.fit(itot, peak1, 1.0 / (chisqdof * s.err[peak1]), p1)
    p1, sigma_p1 = fit1.a, fit1.sigma
    p1curr = s.respond(p1)
    flags[6] = (
        (np.abs(upk - p1[0]) > np.fmin(2 * wpk, 100))
        or (p1[1] > p1[0] / 2)
        or (p1[2] < 0)
        or (fit1.status != 0)
    )

    # estimator 4b: alpha particles with the proton speed and half the
    # thermal speed, which is not a fit
    a1 = np.array([p1[0], p1[1] / 2.0, _ALPHA_FRACTION * p1[2]])
    a1curr = s.respond(a1, mass=4.0, charge=2.0)
    a1[2] = np.fmin(
        a1[2] / _max(a1curr / (itot - p1curr))[0], _MAX_ALPHA_FRACTION * p1[2]
    )
    # the peak current is that before the density is changed, as in IDL
    a1pkcurr, a1pkloc = _max(a1curr)
    a1pkloc = min(size - 2, a1pkloc)
    a1curr = s.respond(a1, mass=4.0, charge=2.0)
    flags[9] = 1
    flags[14] = a1pkcurr < 2.0 * p1curr[a1pkloc]
    # a subscript of -1 is the last element, as in IDL
    flags[10] = (itot[a1pkloc - 1] >= itot[a1pkloc]) or (
        itot[a1pkloc + 1] >= itot[a1pkloc]
    )
    flags[8] = (flags[10] == 1) or (a1pkcurr < np.float32(4) * s.noiselow)

    # estimator 4c: secondary component
    i_rem = itot - (p1curr + a1curr)
    pk2, pk2loc = _max(i_rem * (s.vkms <= prange.max()) * (s.vkms >= prange.min()))
    p2 = p1.copy()
    p2[0] = s.vkms[pk2loc]
    p2[2] = p2[2] / _max(s.respond(p2) / np.fmax(i_rem, s.noisemid))[0]
    p2curr = s.respond(p2)
    peak2, _, _ = _peak(p2curr)
    p2 = s.fit(i_rem, peak2, 1.0 / s.err[peak2], p2).a
    residual = itot - (p1curr + s.respond(p2) + a1curr)
    chisqdof = np.sum(((residual * residual) / s.err)[tk]) / np.float64(ntk - 3)
    fit2 = s.fit(i_rem, peak2, 1.0 / (chisqdof * s.err[peak2]), p2)
    p2, sigma_p2 = fit2.a, fit2.sigma
    # no significant secondary component, or it peaks out of the range
    if (
        (pk2 < s.noisemid)
        or (pk2loc == 0)
        or (p2[0] < prange[0])
        or (p2[0] > prange[1])
        or (p2[2] < 0)
        or (p2[1] < 0)
        or (fit2.status != 0)
    ):
        p2 = np.array([np.nan, np.nan, 0.0])

    # the flow angles and areas for the primary and secondary peaks
    angles1, angles2 = (
        _flow_angles(
            s,
            loc,
            _SQRT2 * p[0] / p[1],
            kew=kew,
            kns=kns,
            angle_table=angle_table,
            effective_area_table=effective_area_table,
        )
        for loc, p in ((pk1loc, p1), (pk2loc, p2))
    )

    nan3 = np.full(3, np.nan)
    estimates = [
        _fit_estimate("peak halfwidth", np.array([upk, wpk, npk]), nan3),
        *moments,
        _two_maxwellians(p1, sigma_p1, p2, sigma_p2),
        _fit_estimate("proton 1 maxwellian fit", p1, sigma_p1),
    ]
    estimates = [_correct_density(estimate, angles1) for estimate in estimates]
    estimates += [
        _correct_density(
            _fit_estimate("proton 2 maxwellian fit", p2, sigma_p2), angles2
        ),
        # the alpha particle density is not corrected
        _fit_estimate("alpha limit model", a1, nan3),
    ]

    flags[0] = np.any(flags[[2, 6, 11, 12, 13, 5]] > 0)
    limit = np.float32(15) * DTOR
    flags[7] = (
        (np.abs(angles1.sigma_phi) > limit)
        or (np.abs(angles1.sigma_theta) > limit)
        or (median(angles1.off_table_flag) == 1)
    )
    return Rdf(
        estimates=tuple(estimates),
        phi=angles1.phi,
        theta=angles1.theta,
        dphi=angles1.sigma_phi,
        dtheta=angles1.sigma_theta,
        phi_p2=angles2.phi,
        theta_p2=angles2.theta,
        dphi_p2=angles2.sigma_phi,
        dtheta_p2=angles2.sigma_theta,
        flags=flags,
    )


def spp_swp_spc_get1rdf(  # ruff:ignore[PLR0913]
    volt: np.ndarray,
    dvolt: np.ndarray,
    a_pa: np.ndarray,
    b_pa: np.ndarray,
    c_pa: np.ndarray,
    d_pa: np.ndarray,
    *,
    angle_table: AngleTable,
    delta_vars: np.ndarray | None = None,
    effective_area_table: str | os.PathLike[str] | None = None,
    kew: float = 1.0,
    kns: float = 1.0,
) -> Rdf | None:
    """
    Analyze the reduced distribution function of one spectrum.

    This estimates the density, speed, and thermal speed of the protons
    from the peak, from moments, and from fits of Maxwellians, and the
    flow angles and data quality flags. The estimators are described in
    the attributes of `Rdf`.

    Parameters
    ----------
    volt : numpy.ndarray
        The voltages at the centers of the windows, in V, in increasing
        order.
    dvolt : numpy.ndarray
        The widths (peak to peak) of the windows, in V.
    a_pa, b_pa, c_pa, d_pa : numpy.ndarray
        The currents on the sensor plates, in pA.
    angle_table : AngleTable
        The flow angle lookup table, which replaces IDL's
        ``angle_table_pointer``.
    delta_vars : numpy.ndarray, optional
        The uncertainties of the currents, in pA, with shape ``(n, 4)``.
        Defaults to 4% of the total current as that of the total.
    effective_area_table : path-like, optional
        The effective area table. Defaults to that of
        `~pyfaradaycup.l1_to_l2._spp_swp_spc_get_effective_area.spp_swp_spc_get_effective_area`.
    kew, kns : float, default: 1
        The factors for the east–west and north–south ratios of the
        currents, which correct for crosstalk.

    Returns
    -------
    Rdf or None
        The results, or `None` if the spectrum could not be analyzed,
        where IDL returns -1.

    Notes
    -----
    The currents and voltages are taken to be single precision, as in L2
    files.

    IDL catches every error with ``CATCH`` and returns -1. Here, only an
    `IndexError`, a `ValueError`, such as from too few points to fit, or a
    `numpy.linalg.LinAlgError` gives `None`.

    The second population estimate that IDL makes before the fits
    (estimator 0.5) is not used by anything, so it is not ported, and
    neither are the plots, the distribution functions ``vdf0`` and
    ``vdf1``, and the ``nofit`` and ``rezero`` keywords, which the L2 to L3
    step does not use.

    These behaviors of IDL are reproduced:

    - The uncertainty of ``theta`` uses that of ``phi``.
    - The moments use an area of 137.260 mm², and the fits 131.78035 mm².
    - The density of the alpha particles is not corrected for the
      effective area, and its peak current for the flags is that of the
      first guess.
    - The uncertainty of the total density includes that of a second
      population that was rejected.
    - NaN angles are left out of the weighted averages, but their weights
      are not, so if every angle is NaN, the average is 0.
    """
    # the noise levels and the fits are single precision in IDL
    volt, dvolt, a_pa, b_pa, c_pa, d_pa = (
        np.asarray(x, dtype=np.float32) for x in (volt, dvolt, a_pa, b_pa, c_pa, d_pa)
    )
    if delta_vars is not None:
        delta_vars = np.asarray(delta_vars, dtype=np.float32)
    try:
        with np.errstate(all="ignore"):
            return _get1rdf(
                _spectrum(volt, dvolt, a_pa, b_pa, c_pa, d_pa, delta_vars),
                kew=np.float32(kew),
                kns=np.float32(kns),
                angle_table=angle_table,
                effective_area_table=effective_area_table,
            )
    except (IndexError, ValueError, np.linalg.LinAlgError) as error:
        logger.debug("The spectrum could not be analyzed: %s", error)
        return None
