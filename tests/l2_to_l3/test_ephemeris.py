"""Test the ephemeris of the L2 to L3 step."""

from __future__ import annotations

import dataclasses
import datetime
from typing import TYPE_CHECKING

import numpy as np
import pytest
import spiceypy
from spacepy import pycdf

from pyfaradaycup._paths import data_dir
from pyfaradaycup.l1_to_l2._spp_swp_spc_moments import DTOR
from pyfaradaycup.l2_to_l3 import _spp_swp_spc_get_l3ephempars as ephempars
from pyfaradaycup.l2_to_l3._spp_swp_spc_get_l3ephempars import (
    spp_swp_spc_get_l3ephempars,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import (
    MOC_DIR_ENV,
    Ephemeris,
    _attitude_kernels,
    get_lte_kernels,
    spp_swp_spc_load_ephemeris_standardset,
)
from pyfaradaycup.utils.idl import julday

if TYPE_CHECKING:
    from pathlib import Path

JD = julday(datetime.date(2026, 8, 3))

FILL_EPOCH = np.iinfo(np.int64).min

PRODUCTION_SPK = "spp_nom_20180812_20300101_v044_PostV7_short.bsp"
"""
The predicted ephemeris that was used in production for 2026-08-03. There is
a newer one now, so `get_lte_kernels` would not choose it.
"""

RTN_ATOL = 2e-4
"""
The tolerance for velocities in RTN in km/s, which is for the rounding of the
velocities in the spacecraft frame to single precision in the L3i file.
"""

RTN_FRAME = """KPL/FK
\\begindata
   FRAME_PSP_RTN                = -96914
   FRAME_-96914_NAME            = 'PSP_RTN'
   FRAME_-96914_CLASS           =  5
   FRAME_-96914_CLASS_ID        =  96914
   FRAME_-96914_CENTER          =  10
   FRAME_-96914_RELATIVE        = 'J2000'
   FRAME_-96914_DEF_STYLE       = 'PARAMETERIZED'
   FRAME_-96914_FAMILY          = 'TWO-VECTOR'
   FRAME_-96914_PRI_AXIS        = 'X'
   FRAME_-96914_PRI_VECTOR_DEF  = 'OBSERVER_TARGET_POSITION'
   FRAME_-96914_PRI_OBSERVER    = 'SUN'
   FRAME_-96914_PRI_TARGET      = 'SPP_SPACECRAFT'
   FRAME_-96914_PRI_ABCORR      = 'NONE'
   FRAME_-96914_PRI_FRAME       = 'IAU_SUN'
   FRAME_-96914_SEC_AXIS        = 'Z'
   FRAME_-96914_SEC_VECTOR_DEF  = 'CONSTANT'
   FRAME_-96914_SEC_FRAME       = 'IAU_SUN'
   FRAME_-96914_SEC_SPEC        = 'RECTANGULAR'
   FRAME_-96914_SEC_VECTOR      = ( 0, 0, 1 )
\\begintext
"""
"""The RTN frame, as defined in ``psp_dyn_2018_135_100.tf``."""


def _touch(directory: Path, *names: str) -> list[Path]:
    """Make empty files in a directory."""
    directory.mkdir(parents=True, exist_ok=True)
    files = [directory / name for name in names]
    for file in files:
        file.touch()
    return files


@pytest.fixture
def epochs() -> np.ndarray:
    """Return three times on 2026-08-03, as ``CDF_TIME_TT2000`` values."""
    start = datetime.datetime(2026, 8, 3, 1)  # ruff:ignore[DTZ001]
    return np.array(
        [
            pycdf.lib.datetime_to_tt2000(start + datetime.timedelta(hours=hours))
            for hours in range(3)
        ],
        dtype=np.int64,
    )


@pytest.fixture
def synthetic_moc_dir(tmp_path: Path, epochs: np.ndarray) -> Path:
    """
    Return a directory of kernels for a spacecraft that moves along a line,
    and whose axes are those of J2000 for the first two times.
    """
    directory = tmp_path / "moc_data_products"
    for name in ("planetary_ephemeris", "frame_kernel", "ephemerides"):
        (directory / name).mkdir(parents=True)
    (directory / "attitude_history" / "2026").mkdir(parents=True)
    (directory / "frame_kernel" / "psp_dyn_2018_135_100.tf").write_text(RTN_FRAME)

    times = 1e-9 * epochs
    grid = np.linspace(times[0] - 7200, times[-1] + 7200, 9)

    def write_spk(path: Path, body: int, center: int, states: np.ndarray) -> None:
        handle = spiceypy.spkopn(str(path), "synthetic", 0)
        spiceypy.spkw09(
            handle, body, center, "J2000", grid[0], grid[-1], "synthetic", 3,
            len(grid), states.tolist(), grid.tolist(),
        )  # fmt: skip
        spiceypy.spkcls(handle)

    write_spk(
        directory / "planetary_ephemeris" / "de430.bsp", 10, 0, np.zeros((len(grid), 6))
    )
    velocity = np.array([1.0, 50.0, 3.0])
    position = np.array([-2.5e7, -1.0e8, 6.8e6]) + np.outer(grid - times[0], velocity)
    states = np.hstack([position, np.tile(velocity, (len(grid), 1))])
    write_spk(
        directory / "ephemerides" / "spp_nom_20180812_20300101_v044_PostV7.bsp",
        -96, 10, states,
    )  # fmt: skip

    sclk = data_dir / "moc_data_products" / "operations_sclk_kernel"
    lsk = data_dir / "moc_data_products" / "leap_second_kernel" / "naif0012.tls"
    kernels = [str(lsk), str(max(sclk.glob("*.tsc")))]
    for kernel in kernels:
        spiceypy.furnsh(kernel)
    ticks = [spiceypy.sce2c(-96, time) for time in times[:2]]
    for kernel in kernels:
        spiceypy.unload(kernel)
    ck = directory / "attitude_history" / "2026" / "spp_2026_215_01.ah.bc"
    handle = spiceypy.ckopn(str(ck), "synthetic", 0)
    spiceypy.ckw01(
        handle, ticks[0], ticks[-1], -96000, "J2000", 0, "synthetic", 2, ticks,
        [[1.0, 0.0, 0.0, 0.0]] * 2, [[0.0, 0.0, 0.0]] * 2,
    )  # fmt: skip
    spiceypy.ckcls(handle)
    return directory


def test_load_ephemeris(
    synthetic_moc_dir: Path, epochs: np.ndarray, caplog: pytest.LogCaptureFixture
) -> None:
    """The states and attitude agree with the kernels, and the kernels are unloaded."""
    loaded = spiceypy.ktotal("ALL")
    ephemeris = spp_swp_spc_load_ephemeris_standardset(
        epochs, moc_dir=synthetic_moc_dir
    )
    assert spiceypy.ktotal("ALL") == loaded
    np.testing.assert_array_equal(ephemeris.etgrid, 1e-9 * epochs)

    start = np.array([-2.5e7, -1.0e8, 6.8e6])
    elapsed = ephemeris.etgrid - ephemeris.etgrid[0]
    position = start + np.outer(elapsed, [1.0, 50.0, 3.0])
    distance = np.linalg.norm(position, axis=1)
    for state in (ephemeris.state_rtn, ephemeris.carrvec, ephemeris.state_hgi):
        np.testing.assert_allclose(
            np.linalg.norm(state[:, :3], axis=1), distance, rtol=1e-12
        )
    # the spacecraft is along R
    np.testing.assert_allclose(ephemeris.state_rtn[:, 0], distance, rtol=1e-12)
    np.testing.assert_allclose(ephemeris.state_rtn[:, 1:3], 0, atol=1e-5)
    # HCI is inertial
    np.testing.assert_allclose(
        np.linalg.norm(ephemeris.state_hgi[:, 3:], axis=1),
        np.linalg.norm([1.0, 50.0, 3.0]),
        rtol=1e-9,
    )
    # the spacecraft axes are those of J2000, so the rotation takes R to the
    # direction of the position in J2000
    np.testing.assert_allclose(
        ephemeris.cmat_full[:2, :, 0],
        position[:2] / distance[:2, np.newaxis],
        atol=1e-9,
    )
    np.testing.assert_array_equal(
        ephemeris.cmat_sunvec[:2], -ephemeris.cmat_full[:2, 2, :]
    )
    # there is no attitude for the last time
    assert np.all(np.isnan(ephemeris.cmat_full[2]))
    assert np.isnan(ephemeris.cmat_sunang[2])
    assert "no attitude for 1 of 3" in caplog.text


def test_load_ephemeris_without_attitude_kernels(
    synthetic_moc_dir: Path, epochs: np.ndarray, caplog: pytest.LogCaptureFixture
) -> None:
    """Without attitude kernels, the attitude is NaN and there is a warning."""
    for file in synthetic_moc_dir.glob("attitude_history/*/*.bc"):
        file.unlink()
    ephemeris = spp_swp_spc_load_ephemeris_standardset(
        epochs, moc_dir=synthetic_moc_dir
    )
    assert np.all(np.isnan(ephemeris.cmat_full))
    assert "no attitude kernels" in caplog.text


def test_load_ephemeris_fill_epoch(synthetic_moc_dir: Path, epochs: np.ndarray) -> None:
    """A fill value is given to SPICE, which raises an error, as in IDL."""
    epochs[1] = FILL_EPOCH
    with pytest.raises(spiceypy.exceptions.SpiceyError):
        spp_swp_spc_load_ephemeris_standardset(epochs, moc_dir=synthetic_moc_dir)
    spiceypy.reset()


def test_load_ephemeris_missing(
    synthetic_moc_dir: Path, epochs: np.ndarray, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing directory, kernel, or valid time is an error that says what is missing."""
    monkeypatch.delenv(MOC_DIR_ENV, raising=False)
    with pytest.raises(FileNotFoundError, match=MOC_DIR_ENV):
        spp_swp_spc_load_ephemeris_standardset(epochs)
    with pytest.raises(ValueError, match="between 2018 and 2030"):
        spp_swp_spc_load_ephemeris_standardset(
            np.array([FILL_EPOCH]), moc_dir=synthetic_moc_dir
        )
    (synthetic_moc_dir / "planetary_ephemeris" / "de430.bsp").unlink()
    with pytest.raises(FileNotFoundError, match="de430"):
        spp_swp_spc_load_ephemeris_standardset(epochs, moc_dir=synthetic_moc_dir)


def test_get_lte_kernels(tmp_path: Path) -> None:
    """The last reconstructed ephemeris is used if it overlaps, or else the last predict."""
    moc_dir = tmp_path / "moc_data_products"
    with pytest.raises(FileNotFoundError, match="predicted ephemeris"):
        get_lte_kernels(JD, JD, moc_dir=moc_dir)
    _, predict = _touch(
        moc_dir / "ephemerides",
        "spp_nom_20180812_20300101_v043_PostV7.bsp",
        "spp_nom_20180812_20300101_v044_PostV7.bsp",
    )
    assert get_lte_kernels(JD, JD, moc_dir=moc_dir) == predict

    soc = tmp_path / "teams" / "psp_soc" / "soc_ephem" / "ephem_current"
    earlier, last = _touch(
        soc,
        "spp_recon_20180812_20260701_merge.bsp",
        "spp_recon_20180812_20260803_merge.bsp",
    )
    assert get_lte_kernels(JD, JD + 2, moc_dir=moc_dir) == last
    # the limits can be reversed
    assert get_lte_kernels(JD + 2, JD, moc_dir=moc_dir) == last
    assert get_lte_kernels(JD + 1, JD + 2, moc_dir=moc_dir) == predict
    assert get_lte_kernels(JD, JD, moc_dir=moc_dir, predicts=True) == predict
    last.unlink()
    assert get_lte_kernels(JD, JD, moc_dir=moc_dir) == predict
    assert get_lte_kernels(JD - 60, JD, moc_dir=moc_dir) == earlier
    assert get_lte_kernels(JD - 60, JD, moc_dir=moc_dir, soc_ephem_dir=tmp_path) == (
        predict
    )


def test_attitude_kernels(tmp_path: Path) -> None:
    """The highest version of each day within a day of the range is used."""
    directory = tmp_path / "attitude_history" / "2026"
    _touch(
        directory,
        "spp_2026_213_01.ah.bc",
        "spp_2026_214_01.ah.bc",
        "spp_2026_214_10.ah.bc",
        "spp_2026_214_02.ah.bc",
        "spp_2026_215_01.ah.bc",
        "spp_2026_218_01.ah.bc",
        "spp_unexpected.ah.bc",
    )
    day_215 = julday(datetime.date(2026, 8, 3))
    files = _attitude_kernels(tmp_path, day_215, day_215)
    assert [file.name for file in files] == [
        "spp_2026_214_10.ah.bc",
        "spp_2026_215_01.ah.bc",
    ]


def _ephemeris(epochs: np.ndarray) -> Ephemeris:
    """Return an ephemeris with different values in each element."""
    n = epochs.size

    def values(*shape: int) -> np.ndarray:
        return np.arange(np.prod(shape), dtype=np.float64).reshape(shape)

    return Ephemeris(
        e=epochs,
        etgrid=1e-9 * epochs,
        state_rtn=values(n, 6),
        cmat_full=values(n, 3, 3),
        cmat_sunvec=values(n, 3),
        cmat_sunang=values(n),
        carrvec=values(n, 6) + 100,
        state_hgi=values(n, 6) + 200,
    )


def _assert_same(first: Ephemeris, second: Ephemeris) -> None:
    """Check that two ephemerides have the same values."""
    for field in dataclasses.fields(Ephemeris):
        np.testing.assert_array_equal(
            getattr(first, field.name), getattr(second, field.name)
        )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[np.ndarray]:
    """Replace the SPICE computation, and return a list of the times it is called with."""
    calls: list[np.ndarray] = []

    def compute(epoch: np.ndarray, **_: object) -> Ephemeris:
        calls.append(epoch)
        return _ephemeris(epoch)

    monkeypatch.setattr(ephempars, "spp_swp_spc_load_ephemeris_standardset", compute)
    return calls


def test_ephempars_cache(
    tmp_path: Path, epochs: np.ndarray, calls: list[np.ndarray]
) -> None:
    """A cache file is written, and used again for the same times only."""
    first = spp_swp_spc_get_l3ephempars(epochs, ephemeris_dir=tmp_path)
    files = [file for file in tmp_path.rglob("*") if file.is_file()]
    assert files == [tmp_path / "2026" / "08" / "spp_swp_spc_l3ephem_20260803.npz"]
    _assert_same(spp_swp_spc_get_l3ephempars(epochs, ephemeris_dir=tmp_path), first)
    assert len(calls) == 1
    # the sum of the differences is 0, so IDL would use the file for these times
    other = epochs + np.array([1, -1, 0])
    spp_swp_spc_get_l3ephempars(other, ephemeris_dir=tmp_path)
    assert len(calls) == 2  # ruff:ignore[PLR2004]


def test_ephempars_no_cache(epochs: np.ndarray, calls: list[np.ndarray]) -> None:
    """Without a directory for the cache, the ephemeris is computed."""
    spp_swp_spc_get_l3ephempars(epochs)
    assert len(calls) == 1


def test_ephempars_idl_cache(
    tmp_path: Path,
    epochs: np.ndarray,
    calls: list[np.ndarray],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache file from IDL is used, with the spectra moved to the first axis."""
    expected = _ephemeris(epochs)
    # the order of dimensions that readsav gives
    save = {
        "e": expected.e,
        "etgrid": expected.etgrid,
        "statertn": expected.state_rtn,
        "cmat_full": np.moveaxis(expected.cmat_full, 0, -1),
        "cmat_sunvec": expected.cmat_sunvec.T,
        "cmat_sunang": expected.cmat_sunang,
        "carrvec": expected.carrvec,
        "statehgi": expected.state_hgi,
    }
    monkeypatch.setattr(ephempars, "readsav", lambda _: save)
    _touch(tmp_path / "2026" / "08", "spp_swp_spc_l3ephem_20260803.idl")
    _assert_same(spp_swp_spc_get_l3ephempars(epochs, ephemeris_dir=tmp_path), expected)
    assert calls == []


def test_ephempars_few_epochs(epochs: np.ndarray) -> None:
    """With fewer than 2 valid times, the median is not defined."""
    with pytest.raises(ValueError, match="At least 2"):
        spp_swp_spc_get_l3ephempars(np.array([epochs[0], FILL_EPOCH]))


def _production(l3i_file: Path, name: str) -> np.ndarray:
    """Return a variable of the production L3i file."""
    with pycdf.CDF(str(l3i_file)) as cdf:
        return np.asarray(cdf.raw_var(name)[...])


def _rtn_velocity(ephemeris: Ephemeris) -> np.ndarray:
    """Return the velocity of the spacecraft in an inertial RTN frame."""
    position, velocity = ephemeris.state_hgi[:, :3], ephemeris.state_hgi[:, 3:]
    r = position / np.linalg.norm(position, axis=1, keepdims=True)
    t = np.cross([0.0, 0.0, 1.0], r)
    t /= np.linalg.norm(t, axis=1, keepdims=True)
    n = np.cross(r, t)
    return np.stack([np.sum(velocity * axis, axis=1) for axis in (r, t, n)], axis=1)


@pytest.fixture(scope="module")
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


def test_production_ephemeris(
    production_kernels: dict[str, Path], l3i_file: Path
) -> None:
    """The ephemeris and the velocities in RTN are those of the production L3i file."""
    ephemeris = spp_swp_spc_load_ephemeris_standardset(
        _production(l3i_file, "Epoch"), **production_kernels
    )
    state = ephemeris.state_hgi.astype(np.float32)
    np.testing.assert_array_equal(state[:, :3], _production(l3i_file, "sc_pos_HCI"))
    np.testing.assert_array_equal(state[:, 3:], _production(l3i_file, "sc_vel_HCI"))
    x, y, z = ephemeris.carrvec[:, :3].T
    for name, angle in (
        ("carr_longitude", np.arctan2(y, x)),
        ("carr_latitude", np.arctan2(z, np.sqrt(y**2 + x**2))),
    ):
        np.testing.assert_array_equal(
            (angle / DTOR).astype(np.float32), _production(l3i_file, name)
        )

    vsc_rtn = _rtn_velocity(ephemeris)
    for name in ("vp_fit", "vp1_fit", "vp_moment", "v3_fit"):
        sc = _production(l3i_file, f"{name}_SC").astype(np.float64)
        rtn = _production(l3i_file, f"{name}_RTN")
        valid = np.all(sc > -1e30, axis=1)  # ruff:ignore[PLR2004]
        assert valid.sum() > 0
        rotation = np.swapaxes(ephemeris.cmat_full[valid], 1, 2)
        ours = (rotation @ sc[valid][:, :, np.newaxis])[:, :, 0] + vsc_rtn[valid]
        np.testing.assert_allclose(ours, rtn[valid], rtol=0, atol=RTN_ATOL)
