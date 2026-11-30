"""Test looking up flow angles with ``spp_swp_spc_get_angles``."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pyfaradaycup.l1_to_l2._spp_swp_spc_moments import DTOR
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import AngleTable
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angles import spp_swp_spc_get_angles

MACH_INDEX = 12
"""The slice of the table for a Mach number of 10."""


def _node(table: AngleTable, phi: float, theta: float) -> tuple[int, int]:
    """Return the subscripts of the cell of the table at ``phi`` and ``theta``."""
    i = int(np.flatnonzero(table.phi[:, 0] == phi)[0])
    j = int(np.flatnonzero(table.theta[0, :] == theta)[0])
    return i, j


def _ratios(
    table: AngleTable, i: int, j: int, m: int = MACH_INDEX
) -> tuple[np.ndarray, ...]:
    """Return the ratios ``u`` and ``v`` of a cell of the table, as arrays."""
    return np.array([table.u[i, j, m]]), np.array([table.v[i, j, m]])


@pytest.mark.parametrize(("phi", "theta"), [(5.0, -3.0), (0.0, 0.0), (-20.0, 12.5)])
def test_get_angles_at_nodes(angle_table: AngleTable, phi: float, theta: float) -> None:
    """The ratios of a cell give its angles exactly, in radians."""
    i, j = _node(angle_table, phi, theta)
    us, vs = _ratios(angle_table, i, j)
    angles = spp_swp_spc_get_angles(us=us, vs=vs, machnum=10.0, table=angle_table)
    assert angles.phi[0] == np.float32(phi) * DTOR
    assert angles.theta[0] == np.float32(theta) * DTOR
    assert angles.off_table_flag[0] == 0
    assert angles.phi.dtype == np.float32


def test_get_angles_between_nodes(angle_table: AngleTable) -> None:
    """Between two cells, the gradient correction gives an angle between theirs."""
    i, j = _node(angle_table, 5.0, -3.0)
    m = MACH_INDEX
    us = np.array([(angle_table.u[i, j, m] + angle_table.u[i + 1, j, m]) / 2])
    vs = np.array([(angle_table.v[i, j, m] + angle_table.v[i + 1, j, m]) / 2])
    angles = spp_swp_spc_get_angles(us=us, vs=vs, machnum=10.0, table=angle_table)
    phi = angles.phi[0] / DTOR
    assert 5.0 < phi < 5.25  # ruff:ignore[PLR2004]


def test_get_angles_mach_slice_below(angle_table: AngleTable) -> None:
    """The slice at or below the Mach number is used, not the nearest one."""
    i, j = _node(angle_table, 5.0, -3.0)
    us, vs = _ratios(angle_table, i, j)
    angles = spp_swp_spc_get_angles(us=us, vs=vs, machnum=10.9, table=angle_table)
    assert angles.phi[0] == np.float32(5.0) * DTOR


def test_get_angles_hot_and_nan(angle_table: AngleTable) -> None:
    """A Mach number below the table, or NaN, gives NaN angles."""
    i, j = _node(angle_table, 5.0, -3.0)
    us, vs = _ratios(angle_table, i, j)
    angles = spp_swp_spc_get_angles(
        us=np.repeat(us, 2),
        vs=np.repeat(vs, 2),
        machnum=np.array([0.1, np.nan]),
        table=angle_table,
    )
    assert np.all(np.isnan(angles.phi))
    assert np.all(np.isnan(angles.theta))
    assert np.all(angles.off_table_flag == 0)


def test_get_angles_off_table(angle_table: AngleTable) -> None:
    """Ratios outside the slice are flagged, and get the nearest cell in the field of view."""
    angles = spp_swp_spc_get_angles(
        us=np.array([5.0]), vs=np.array([0.0]), machnum=10.0, table=angle_table
    )
    assert angles.off_table_flag[0] == 1
    assert np.hypot(angles.phi[0], angles.theta[0]) / DTOR <= angles.max_fov_degrees


def test_get_angles_never_at_edge(angle_table: AngleTable) -> None:
    """The ratios of the table are NaN on its edges, so no lookup uses an edge cell."""
    for m in range(angle_table.machnum.size):
        u = angle_table.u[:, :, m]
        assert not np.isfinite(u[[0, -1], :]).any()
        assert not np.isfinite(u[:, [0, -1]]).any()


def test_get_angles_crosstalk_factors(angle_table: AngleTable) -> None:
    """``kew`` and ``kns`` multiply the east–west and north–south ratios."""
    i, j = _node(angle_table, 5.0, -3.0)
    us, vs = _ratios(angle_table, i, j)
    angles = spp_swp_spc_get_angles(
        us=us / 2, vs=vs / 4, machnum=10.0, table=angle_table, kns=2.0, kew=4.0
    )
    assert angles.phi[0] == np.float32(5.0) * DTOR
    assert angles.theta[0] == np.float32(-3.0) * DTOR


COLD_LINEAR_RTOL = 0.01
"""
The agreement of the table with the cold linear approximation of the L1 to
L2 step, ``theta = u / 0.035`` degrees, for small angles at Mach 100.
"""


@pytest.mark.parametrize("theta", [1.0, 2.0, 3.0])
def test_get_angles_cold_linear(angle_table: AngleTable, theta: float) -> None:
    """At a high Mach number and small angles, the table agrees with the cold linear approximation."""
    i, j = _node(angle_table, 0.0, theta)
    u = angle_table.u[i, j, -1]
    np.testing.assert_allclose(u / 0.035, theta, rtol=COLD_LINEAR_RTOL)


# The tests below use a small synthetic table, so that they run without
# the lookup table, which is not in the repository.

SLOPE = np.float32(0.03125)
"""The change in the ratios per degree at the largest Mach number, a power of 2."""

SYNTHETIC_MACHNUMS = np.array([5.0, 10.0, 20.0], dtype=np.float32)

SYNTHETIC_RTOL = 1e-5
"""The tolerance for single precision rounding in the gradient correction."""


def _synthetic_table(
    *, max_phi: float = 5.0, max_theta: float = 6.0, nan_border: bool = True
) -> AngleTable:
    """
    Return a table with ``u`` proportional to ``theta`` and ``v`` to ``phi``.

    The ratios are ``SLOPE * angle / (m + 1)`` in slice ``m``, at a
    resolution of 0.25°. As in the actual table, the ratios at the edges
    are NaN, unless ``nan_border`` is false.
    """
    phi_1d = np.arange(-max_phi, max_phi + 0.25, 0.25, dtype=np.float32)
    theta_1d = np.arange(-max_theta, max_theta + 0.25, 0.25, dtype=np.float32)
    phi, theta = np.meshgrid(phi_1d, theta_1d, indexing="ij")
    scale = SLOPE / np.arange(1, SYNTHETIC_MACHNUMS.size + 1, dtype=np.float32)
    u = theta[:, :, np.newaxis] * scale
    v = phi[:, :, np.newaxis] * scale
    if nan_border:
        for ratio in (u, v):
            ratio[[0, -1], :] = np.nan
            ratio[:, [0, -1]] = np.nan
    return AngleTable(
        u=u,
        v=v,
        phi=phi,
        theta=theta,
        machnum=SYNTHETIC_MACHNUMS,
        file=Path("synthetic.idl"),
    )


@pytest.fixture
def synthetic_table() -> AngleTable:
    """Return a small table whose ratios are proportional to the angles."""
    return _synthetic_table()


def test_synthetic_at_node(synthetic_table: AngleTable) -> None:
    """The ratios of a cell give its angles, and ``u`` gives ``theta``."""
    i, j = _node(synthetic_table, 1.5, -3.0)
    us, vs = _ratios(synthetic_table, i, j, m=1)
    angles = spp_swp_spc_get_angles(us=us, vs=vs, machnum=10.0, table=synthetic_table)
    assert angles.phi[0] == np.float32(1.5) * DTOR
    assert angles.theta[0] == np.float32(-3.0) * DTOR
    assert angles.phi.dtype == angles.theta.dtype == np.float32
    assert angles.off_table_flag.dtype == np.uint8
    assert angles.off_table_flag[0] == 0
    assert angles.calfile == synthetic_table.file


@pytest.mark.parametrize(
    ("machnum", "m"), [(5.0, 0), (9.9, 0), (10.0, 1), (19.9, 1), (20.0, 2), (99.0, 2)]
)
def test_synthetic_between_nodes(
    synthetic_table: AngleTable, machnum: float, m: int
) -> None:
    """
    Where the ratios are linear in the angles, the gradient correction is
    exact, in the slice at or below the Mach number.
    """
    phi, theta = 1.6, -2.95
    scale = float(SLOPE) / (m + 1)
    angles = spp_swp_spc_get_angles(
        us=np.array([theta * scale]),
        vs=np.array([phi * scale]),
        machnum=machnum,
        table=synthetic_table,
    )
    np.testing.assert_allclose(angles.phi / DTOR, phi, rtol=SYNTHETIC_RTOL)
    np.testing.assert_allclose(angles.theta / DTOR, theta, rtol=SYNTHETIC_RTOL)


def test_synthetic_default_machnum(synthetic_table: AngleTable) -> None:
    """Without a Mach number, it is 13, which is in the slice for 10 here."""
    i, j = _node(synthetic_table, 1.5, -3.0)
    us, vs = _ratios(synthetic_table, i, j, m=1)
    angles = spp_swp_spc_get_angles(us=us, vs=vs, table=synthetic_table)
    assert angles.phi[0] == np.float32(1.5) * DTOR
    assert angles.machnum[0] == 13  # ruff:ignore[PLR2004]


def test_synthetic_hot_and_nan_machnum(synthetic_table: AngleTable) -> None:
    """A Mach number that is below the table or NaN gives NaN angles."""
    angles = spp_swp_spc_get_angles(
        us=np.zeros(3),
        vs=np.zeros(3),
        machnum=np.array([1.0, np.nan, 10.0]),
        table=synthetic_table,
    )
    np.testing.assert_array_equal(np.isnan(angles.phi), [True, True, False])
    np.testing.assert_array_equal(np.isnan(angles.theta), [True, True, False])


def test_synthetic_nan_ratios(synthetic_table: AngleTable) -> None:
    """NaN ratios give NaN angles, and are not flagged as off the table."""
    angles = spp_swp_spc_get_angles(
        us=np.array([np.nan]), vs=np.array([0.0]), machnum=10.0, table=synthetic_table
    )
    assert np.isnan(angles.phi[0])
    assert np.isnan(angles.theta[0])
    assert angles.off_table_flag[0] == 0


@pytest.mark.parametrize(("u_sign", "v_sign"), [(1, 0), (-1, 0), (0, 1), (0, -1)])
def test_synthetic_off_table(
    synthetic_table: AngleTable, u_sign: int, v_sign: int
) -> None:
    """
    Ratios outside the range of the slice are flagged, and have the angles
    of the closest cell, uncorrected since its neighbor is NaN.
    """
    angles = spp_swp_spc_get_angles(
        us=np.array([float(u_sign)]),
        vs=np.array([float(v_sign)]),
        machnum=10.0,
        table=synthetic_table,
    )
    assert angles.off_table_flag[0] == 1
    # one cell inside of the NaNs on the edge
    assert angles.theta[0] == np.float32(5.75 * u_sign) * DTOR
    assert angles.phi[0] == np.float32(4.75 * v_sign) * DTOR


def test_synthetic_fov_and_max_correction(synthetic_table: AngleTable) -> None:
    """
    Cells outside the field of view are not used, and a correction of more
    than 0.25° is not made.
    """
    i, j = _node(synthetic_table, 0.0, 4.0)
    us, vs = _ratios(synthetic_table, i, j, m=1)
    angles = spp_swp_spc_get_angles(
        us=us, vs=vs, machnum=10.0, table=synthetic_table, fov=2.0
    )
    assert angles.max_fov_degrees == 2.0  # ruff:ignore[PLR2004]
    assert angles.theta[0] == np.float32(2.0) * DTOR
    assert angles.phi[0] == 0
    assert angles.off_table_flag[0] == 0


def test_synthetic_crosstalk_factors(synthetic_table: AngleTable) -> None:
    """``kns`` multiplies the north–south ratio, and ``kew`` the east–west ratio."""
    i, j = _node(synthetic_table, 1.5, -3.0)
    us, vs = _ratios(synthetic_table, i, j, m=1)
    angles = spp_swp_spc_get_angles(
        us=us / 2, vs=vs / 4, machnum=10.0, table=synthetic_table, kns=2.0, kew=4.0
    )
    assert angles.phi[0] == np.float32(1.5) * DTOR
    assert angles.theta[0] == np.float32(-3.0) * DTOR


def test_synthetic_angles_beyond_90() -> None:
    """Angles of more than 90° become NaN, if the field of view includes them."""
    table = _synthetic_table(max_phi=92.0, max_theta=92.0)
    phi_i, zero_j = _node(table, 91.0, 0.0)
    zero_i, theta_j = _node(table, 0.0, 91.0)
    angles = spp_swp_spc_get_angles(
        us=np.array([table.u[phi_i, zero_j, 1], table.u[zero_i, theta_j, 1]]),
        vs=np.array([table.v[phi_i, zero_j, 1], table.v[zero_i, theta_j, 1]]),
        machnum=10.0,
        table=table,
        fov=200.0,
    )
    np.testing.assert_array_equal(np.isnan(angles.phi), [True, False])
    np.testing.assert_array_equal(np.isnan(angles.theta), [False, True])


def test_synthetic_upper_edge_raises() -> None:
    """If the closest cell is on the upper edge, its gradient is out of range."""
    table = _synthetic_table(nan_border=False)
    with pytest.raises(IndexError, match="out of bounds"):
        spp_swp_spc_get_angles(
            us=np.array([0.0]), vs=np.array([1.0]), machnum=10.0, table=table
        )


def test_synthetic_lower_edge() -> None:
    """
    If the closest cell is on the lower edge, its gradient uses the last
    element, as a scalar subscript of -1 does in IDL 8 or later.
    """
    table = _synthetic_table(nan_border=False)
    offset = 0.1
    phi = table.phi[0, 0] - offset
    angles = spp_swp_spc_get_angles(
        us=np.array([0.0]),
        vs=np.array([phi * SLOPE / 2]),
        machnum=10.0,
        table=table,
    )
    # the table is linear, so the gradient is the same across its ends
    np.testing.assert_allclose(angles.phi / DTOR, phi, rtol=SYNTHETIC_RTOL)
    assert angles.off_table_flag[0] == 1
