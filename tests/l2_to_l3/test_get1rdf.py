"""Test the analysis of a spectrum with ``spp_swp_spc_get1rdf``."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import numpy as np
import pytest
from spacepy import pycdf

from pyfaradaycup.l1_to_l2._spp_swp_spc_crosstalk_correction_factor import (
    spp_swp_spc_crosstalk_correction_factor,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_get1rdf import (
    MomentEstimate,
    Rdf,
    _two_maxwellians,
    spp_swp_spc_get1rdf,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2 import spp_swp_spc_load_l2
from pyfaradaycup.l2_to_l3._spp_swp_spc_pmax_response import spp_swp_spc_pmax_response

if TYPE_CHECKING:
    from pathlib import Path

    from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import AngleTable
    from pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2 import L2i

FILL = np.float32(-1e31)
"""The fill value of the variables of the L3i file."""

MOMENT_RTOL = 1e-6
"""
The tolerance for the speeds from moments, which do not depend on a fit.

They are the same as in the production file to the last bit on the machine
where the port was developed, but sums can be rounded differently elsewhere.
"""

FIT_RTOL = 2e-3
"""
The tolerance for the results of the fits that are well resolved.

The fits stop when chi-squared decreases by less than 1e-3 in a step, and
the derivatives are finite differences, so for some spectra a change in the
last bits changes when the fit stops, and so its result by about 1e-3.
"""

TYPICAL_FIT_RTOL = 1e-5
"""The tolerance for the results of most of the fits."""

TYPICAL_FRACTION = 0.97
"""The fraction of the well resolved fits that agree to `TYPICAL_FIT_RTOL`."""

RESOLVED_W_OVER_U = 0.02
"""
The smallest ratio of the thermal speed to the bulk speed of a fit that is
well resolved. Narrower peaks are in a single window, so that the density
and thermal speed are degenerate, and the fits depend on rounding.
"""

FLAG_MISMATCHES = 8
"""
The most spectra of the day with a flag that is different from production.

There are 5, of which each also has a flag that changes if the first guess
of the fit changes by a few parts in 10⁹.
"""

SECONDARY_RTOL = 1e-4
"""The tolerance for the second Maxwellian and the uncertainties of the fits."""

SECONDARY_FRACTION = 0.85
"""
The fraction of the spectra that agree to `SECONDARY_RTOL`. The others are
spectra whose own results change by more than 1e-5 when the first guess of
the fit changes by a few parts in 10⁹, which includes many uncertainties.
"""

FILL_MISMATCHES = 5
"""The most spectra of the day that have one of these only here or in production."""

ANGLE_MISMATCHES = 3
"""
The most well resolved spectra of the day with a flow angle that is
different from production. There is 1, with a Mach number of 13.002 here
and 12.995 in production, and the slice of the lookup table changes at 13.
"""

U = 400.0
W = 40.0
N = 10.0


@dataclasses.dataclass(frozen=True)
class Day:
    """Some spectra of a day, and the production file's values for them."""

    spectra: np.ndarray
    results: list[Rdf | None]
    production: dict[str, np.ndarray]

    @property
    def analyzed(self) -> np.ndarray:
        """Whether each spectrum was analyzed."""
        return np.array([result is not None for result in self.results])

    def estimate(self, index: int, name: str) -> np.ndarray:
        """Return a field of an estimate for the spectra that were analyzed."""
        return np.array(
            [
                getattr(result.estimates[index], name)
                for result in self.results
                if result is not None
            ]
        )

    def expected(self, name: str) -> np.ndarray:
        """Return a variable of the production file for the analyzed spectra."""
        return self.production[name][self.spectra][self.analyzed]


def _analyze(
    l2i: L2i, spectra: np.ndarray, angle_table: AngleTable
) -> list[Rdf | None]:
    """Analyze spectra of an L2i file, with inputs as ``spp_swp_spc_write_l3_spci_cdf`` makes them."""
    kew, _ = spp_swp_spc_crosstalk_correction_factor(l2i["epoch"].dat)
    lo, hi = l2i["mv_lo"].dat, l2i["mv_hi"].dat
    fill = l2i["mv_lo"].fillval
    time = l2i["measurement_time"]
    currents = [l2i[f"{plate}_current"] for plate in "abcd"]
    uncertainties = [l2i[f"{plate}_current_delta_var"].dat for plate in "abcd"]
    results: list[Rdf | None] = []
    for i in spectra:
        ok = (lo[i] != fill) & (hi[i] != fill) & (lo[i] > 0) & (hi[i] < 6000)  # ruff:ignore[PLR2004]
        ok &= time.dat[i] != time.fillval
        for current in currents:
            ok &= current.dat[i] != current.fillval
        if ok.sum() <= 8 or np.ptp(lo[i][ok]) <= 100:  # ruff:ignore[PLR2004]
            results.append(None)
            continue
        results.append(
            spp_swp_spc_get1rdf(
                ((lo[i] + hi[i]) / 2)[ok],
                (hi[i] - lo[i])[ok],
                *(current.dat[i][ok] for current in currents),
                angle_table=angle_table,
                delta_vars=np.stack([delta[i][ok] for delta in uncertainties], axis=1),
                kew=kew[i],
            )
        )
    return results


def _production(l3i_file: Path) -> dict[str, np.ndarray]:
    """Return the variables of the production L3i file that are compared."""
    with pycdf.CDF(str(l3i_file)) as cdf:
        names = [name for name in cdf if cdf.raw_var(name).rv()]
        return {name: np.asarray(cdf.raw_var(name)[...]) for name in names}


def _day(
    l2_dir: Path, l3i_file: Path, angle_table: AngleTable, spectra: np.ndarray
) -> Day:
    """Analyze spectra of 2026-08-03."""
    l2i = spp_swp_spc_load_l2("2026-08-03", l2dir=l2_dir)
    assert l2i is not None
    return Day(
        spectra=spectra,
        results=_analyze(l2i, spectra, angle_table),
        production=_production(l3i_file),
    )


def _check_moments(day: Day) -> None:
    """Check the spectra that are fill, and the moments that do not use the angles."""
    np.testing.assert_array_equal(
        day.analyzed, day.production["np_moment"][day.spectra] != FILL
    )
    for name, ours in (
        ("wp_moment", day.estimate(3, "w")),
        ("vp_moment_SC", -day.estimate(3, "u")),
    ):
        theirs = day.expected(name)
        theirs = theirs if theirs.ndim == 1 else theirs[:, 2]
        np.testing.assert_array_equal(np.isfinite(ours), theirs != FILL)
        finite = np.isfinite(ours)
        np.testing.assert_allclose(ours[finite], theirs[finite], rtol=MOMENT_RTOL)


def _check_fits(day: Day, *names: str) -> None:
    """Check parameters of the fit of the first Maxwellian that is well resolved."""
    speed = -day.expected("vp1_fit_SC")[:, 2]
    good = (day.expected("DQF")[:, 0] == 0) & (
        day.expected("wp1_fit") > RESOLVED_W_OVER_U * speed
    )
    production = {
        "n": day.expected("np1_fit"),
        "w": day.expected("wp1_fit"),
        "u": speed,
    }
    assert good.sum() > 0
    for name in names:
        ours, theirs = day.estimate(5, name)[good], production[name][good]
        np.testing.assert_allclose(ours, theirs, rtol=FIT_RTOL)
        close = np.abs(ours / theirs - 1) < TYPICAL_FIT_RTOL
        assert close.mean() > TYPICAL_FRACTION


def _flag_mismatches(day: Day, ignore: tuple[int, ...]) -> int:
    """Return the number of spectra with a flag that is different from production."""
    ours = np.array([result.flags for result in day.results if result is not None])
    mismatch = ours != day.expected("DQF")
    # the writer sets the full scan flag
    mismatch[:, [16, *ignore]] = False
    return int(mismatch.any(axis=1).sum())


def test_get1rdf_sample(
    l2_dir: Path, l3i_file: Path, synthetic_table: AngleTable
) -> None:
    """
    Some spectra have the moments, fits, and flags of the production file,
    except for the results that depend on the flow angles, since the actual
    lookup table is not used.
    """
    day = _day(l2_dir, l3i_file, synthetic_table, np.arange(0, 1627, 25))
    _check_moments(day)
    _check_fits(day, "w", "u")
    # flag 7 is from the flow angles
    assert _flag_mismatches(day, ignore=(7,)) <= 1


def _check_secondary_and_uncertainties(day: Day) -> None:
    """Check the fit of the second Maxwellian, and the uncertainties of the fits."""
    results = [result for result in day.results if result is not None]
    secondary = np.array([result.estimates[6].n > 0 for result in results])
    for name, index, field in (
        ("n3_fit", 6, "n"),
        ("w3_fit", 6, "w"),
        ("n3_fit_uncertainty", 6, "dn"),
        ("w3_fit_uncertainty", 6, "dw"),
        ("np_fit_uncertainty", 4, "dn"),
        ("np1_fit_uncertainty", 5, "dn"),
        ("wp1_fit_uncertainty", 5, "dw"),
    ):
        ours, theirs = day.estimate(index, field), day.expected(name)
        present = np.isfinite(ours) & (secondary | (index != 6))  # ruff:ignore[PLR2004]
        assert np.count_nonzero(present != (theirs != FILL)) <= FILL_MISMATCHES
        both = present & (theirs != FILL)
        close = np.isclose(ours[both], theirs[both], rtol=SECONDARY_RTOL, atol=0)
        assert close.mean() > SECONDARY_FRACTION


@pytest.mark.slow
def test_get1rdf_day(l2_dir: Path, l3i_file: Path, angle_table: AngleTable) -> None:
    """The results for a day have the values of the production file."""
    day = _day(l2_dir, l3i_file, angle_table, np.arange(1627))
    _check_moments(day)
    _check_fits(day, "n", "w", "u")
    assert _flag_mismatches(day, ignore=()) <= FLAG_MISMATCHES
    _check_secondary_and_uncertainties(day)

    good = day.expected("DQF")[:, 0] == 0
    good &= (
        day.expected("wp1_fit") > RESOLVED_W_OVER_U * -day.expected("vp1_fit_SC")[:, 2]
    )
    for name, index, sign in (("phi", 0, 1), ("theta", 1, -1)):
        angle = np.array([getattr(r, name) for r in day.results if r is not None])
        speed = day.estimate(5, "u")
        ours = (sign * speed * np.tan(angle))[good]
        theirs = day.expected("vp1_fit_SC")[good, index]
        # a fit whose Mach number is near that of a slice of the table can get
        # the angle of the other slice, as spectrum 1023 does
        close = np.isclose(ours, theirs, rtol=FIT_RTOL, atol=1e-2)
        assert np.count_nonzero(~close) <= ANGLE_MISMATCHES
    # the densities from the moments need the angles and areas
    ours, theirs = day.estimate(3, "n")[good], day.expected("np_moment")[good]
    np.testing.assert_allclose(ours, theirs, rtol=FIT_RTOL)


def _maxwellian(*, flip: bool = False) -> tuple[np.ndarray, ...]:
    """Return windows and currents on the plates for a Maxwellian."""
    edges = np.geomspace(300.0, 2500.0, 33)
    volt = (edges[1:] + edges[:-1]) / 2
    dvolt = np.diff(edges)
    current = spp_swp_spc_pmax_response(volt, dvolt, np.array([U, W, N])).current + 1e-3
    plates = [current * share for share in (0.24, 0.24, 0.26, 0.26)]
    if flip:
        plates.reverse()
    return (volt, dvolt, *plates)


def test_get1rdf_maxwellian(synthetic_table: AngleTable) -> None:
    """The parameters of a Maxwellian are recovered by the moments and the fit."""
    result = spp_swp_spc_get1rdf(*_maxwellian(), angle_table=synthetic_table)
    assert result is not None
    for index, rtol in ((3, 0.03), (5, 0.01)):
        np.testing.assert_allclose(result.estimates[index].u, U, rtol=rtol)
        np.testing.assert_allclose(result.estimates[index].w, W, rtol=rtol)
    assert result.estimates[5].type == "proton 1 maxwellian fit"
    # the uncertainties are single precision
    assert result.estimates[5].dn.dtype == np.float32
    assert np.isnan(result.estimates[0].du)
    assert result.estimates[7].u == result.estimates[5].u
    assert result.flags.dtype == np.int16
    assert result.flags[9] == 1
    assert np.all(result.flags[17:] == -1)
    # the currents are 2% more on C and D, so theta is u / SLOPE
    assert result.theta > 0


def test_get1rdf_angles_follow_the_plates(synthetic_table: AngleTable) -> None:
    """Exchanging the plates reverses ``theta``, and crosstalk factors change it."""
    result = spp_swp_spc_get1rdf(*_maxwellian(), angle_table=synthetic_table)
    flipped = spp_swp_spc_get1rdf(*_maxwellian(flip=True), angle_table=synthetic_table)
    larger = spp_swp_spc_get1rdf(*_maxwellian(), angle_table=synthetic_table, kns=1.5)
    assert result is not None
    assert flipped is not None
    assert larger is not None
    np.testing.assert_allclose(flipped.theta, -result.theta, rtol=1e-5)
    assert larger.theta > result.theta


def test_get1rdf_too_few_points(synthetic_table: AngleTable) -> None:
    """A spectrum that cannot be analyzed gives `None`, where IDL returns -1."""
    volt, dvolt, *plates = (x[:2] for x in _maxwellian())
    assert (
        spp_swp_spc_get1rdf(volt, dvolt, *plates, angle_table=synthetic_table) is None
    )


def test_two_maxwellians() -> None:
    """Two populations are combined with the density weighted speed and their spread."""
    sigma = np.array([1.0, 2.0, 0.1])
    estimate = _two_maxwellians(
        np.array([400.0, 30.0, 6.0]), sigma, np.array([500.0, 40.0, 2.0]), sigma
    )
    assert isinstance(estimate, MomentEstimate)
    np.testing.assert_allclose(estimate.n, 8.0)
    np.testing.assert_allclose(estimate.u, 425.0)
    # mean of w**2, and the reduced density times the separation squared
    expected = (6 * 30**2 + 2 * 40**2) / 8 + (6 * 2 / 8) * 100**2 / 8
    np.testing.assert_allclose(estimate.w, np.sqrt(expected))
    np.testing.assert_allclose(estimate.dn, np.sqrt(0.02), rtol=1e-6)


def test_two_maxwellians_without_second() -> None:
    """
    Without a second population, the speeds are those of the first, but the
    uncertainty of the density includes that of the rejected fit, as in IDL.
    """
    estimate = _two_maxwellians(
        np.array([400.0, 30.0, 6.0]),
        np.array([1.0, 2.0, 0.3]),
        np.array([np.nan, np.nan, 0.0]),
        np.array([1.0, 2.0, 0.4]),
    )
    assert (estimate.n, estimate.w, estimate.u) == (6.0, 30.0, 400.0)
    assert (estimate.dw, estimate.du) == (2.0, 1.0)
    np.testing.assert_allclose(estimate.dn, 0.5, rtol=1e-6)
