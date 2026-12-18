"""Fixtures for testing the conversion of L2 files into L3 files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pytest

from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import (
    ANGLE_TABLE_NAME,
    CALIBRATION_DIR_ENV,
    AngleTable,
    spp_swp_spc_get_angle_table,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import MOC_DIR_ENV

if TYPE_CHECKING:
    from collections.abc import Callable

repo_root = Path(__file__).parent.parent.parent
spc_dir = repo_root / "_psp" / "data" / "sci" / "sweap" / "spc"
l2_dir = spc_dir / "L2"
l3_dir = spc_dir / "L3"

L2I_FILE = l2_dir / "2026" / "08" / "spp_swp_spc_l2i_20260803_v00.cdf"
"""The L2i file made in production for 2026-08-03."""

L3I_FILE = l3_dir / "2026" / "08" / "spp_swp_spc_l3i_20260803_v00.cdf"
"""The L3i file made in production for 2026-08-03."""


@pytest.fixture(scope="session")
def angle_table_file() -> Path:
    """
    Return the path of the flow angle lookup table.

    The table is not in the repository, so tests that use it are skipped
    unless the ``PYFARADAYCUP_CALIBRATION_DIR`` environment variable is
    set to the directory that contains it.
    """
    calibration_dir = os.environ.get(CALIBRATION_DIR_ENV)
    if not calibration_dir:
        pytest.skip(f"{CALIBRATION_DIR_ENV} is not set")
    path = Path(calibration_dir) / ANGLE_TABLE_NAME
    if not path.is_file():
        pytest.skip(f"{path} does not exist")
    return path


@pytest.fixture(scope="session")
def angle_table(angle_table_file: Path) -> AngleTable:
    """Return the flow angle lookup table, which is read once."""
    return spp_swp_spc_get_angle_table(angle_table_file)


@pytest.fixture(scope="session")
def moc_dir() -> Path:
    """
    Return the ``moc_data_products`` directory with the SPICE kernels.

    The kernels are not in the repository, so tests that use them are
    skipped unless the ``PYFARADAYCUP_MOC_DIR`` environment variable is set.
    """
    directory = os.environ.get(MOC_DIR_ENV)
    if not directory:
        pytest.skip(f"{MOC_DIR_ENV} is not set")
    return Path(directory)


@pytest.fixture(name="l2_dir")
def l2_dir_fixture() -> Path:
    """Return the L2 directory in ``_psp/``."""
    return l2_dir


@pytest.fixture
def l2i_file() -> Path:
    """Return the L2i file made in production for 2026-08-03."""
    return L2I_FILE


@pytest.fixture
def l3i_file() -> Path:
    """Return the L3i file made in production for 2026-08-03."""
    return L3I_FILE


SLOPE = np.float32(0.03125)
"""The change in the ratios per degree at the largest Mach number, a power of 2."""

SYNTHETIC_MACHNUMS = np.array([5.0, 10.0, 20.0], dtype=np.float32)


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


@pytest.fixture(scope="session")
def make_angle_table() -> Callable[..., AngleTable]:
    """Return a function that makes a small synthetic flow angle lookup table."""
    return _synthetic_table


@pytest.fixture(scope="session")
def synthetic_table() -> AngleTable:
    """Return a small table whose ratios are proportional to the angles."""
    return _synthetic_table()


PRODUCTION_SPK = "spp_nom_20180812_20300101_v044_PostV7_short.bsp"
"""
The predicted ephemeris that was used in production for 2026-08-03. There is
a newer one now, so `get_lte_kernels` would not choose it.
"""


@pytest.fixture(scope="session")
def production_kernels(moc_dir: Path) -> dict[str, Path]:
    """Return the kernels that reproduce the production L3i file for 2026-08-03."""
    spk = moc_dir / "ephemerides" / PRODUCTION_SPK
    # de430s gives the same results, and is in the directory
    planets = [
        moc_dir / "planetary_ephemeris" / "de430.bsp",
        *sorted(moc_dir.glob("old_SPADER/*/app/data/spice/de430s.bsp")),
    ]
    planets = [file for file in planets if file.is_file()]
    if not spk.is_file() or not planets:
        pytest.skip(f"The kernels for 2026-08-03 are not in {moc_dir}")
    return {
        "moc_dir": moc_dir,
        "spacecraft_ephemeris": spk,
        "planetary_ephemeris": planets[0],
    }
