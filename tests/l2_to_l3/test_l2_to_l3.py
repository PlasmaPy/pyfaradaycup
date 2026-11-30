"""Test converting L2i files into L3i files, from Python and the command line."""

from __future__ import annotations

import dataclasses
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import pytest_check
from click.testing import CliRunner
from spacepy import pycdf

from pyfaradaycup.l2_to_l3 import (
    _spp_swp_spc_l2i_to_l3_date as driver,
)
from pyfaradaycup.l2_to_l3 import (
    _spp_swp_spc_write_l3_spci_cdf as writer,
)
from pyfaradaycup.l2_to_l3 import spp_swp_spc_l2i_to_l3_date
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_ephemeris_standardset import Ephemeris
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2 import (
    L2i,
    L2Variable,
    spp_swp_spc_load_l2,
)
from pyfaradaycup.l2_to_l3._spp_swp_spc_write_l3_spci_cdf import (
    L3_SKELETON,
    _savefile,
    crosspn,
    spp_swp_spc_write_l3_spci_cdf,
)
from pyfaradaycup.l2_to_l3.main import EXIT_FAILURE, EXIT_NO_DATA, l2_to_l3
from pyfaradaycup.utils._cdf import ignore_chararray_deprecation

if TYPE_CHECKING:
    from collections.abc import Callable

    from pyfaradaycup.l2_to_l3._spp_swp_spc_get_angle_table import AngleTable

FILL = np.float32(-1e31)
"""The fill value of the variables of the L3i file."""

STRIDE = 50
"""Every one of this many spectra is used in the tests that run in CI."""

NO_ATTITUDE = 12
"""The spectrum, of those used, that has no attitude."""

MONTH = Path("2026", "08")

NAME = "spp_swp_spc_l3i_20260803_v00.cdf"

EXACT = (
    "Epoch", "sc_pos_HCI", "sc_vel_HCI", "carr_latitude", "carr_longitude",
    "wa_fit_uncertainty", "va_fit_SC_uncertainty", "va_fit_RTN_uncertainty",
    "array32_index", "vector_index", "general_flag", "DQF_flagnames",
)  # fmt: skip
"""The variables that do not depend on the analysis of the spectra."""

MOMENTS = ("wp_moment", "wp_moment_deltahigh", "wp_moment_deltalow")
"""The variables from the moments alone, which agree to rounding."""

RTOL = 1e-4
"""The tolerance for the variables that depend on the fits or flow angles."""

FRACTION = 0.85
"""
The fraction of values that agree to `RTOL`. The rest are of spectra whose
results depend on rounding, as described in ``test_get1rdf.py``, which
includes more of the uncertainties.
"""

FILL_MISMATCHES = 8
"""The most spectra in which a variable is fill only here or in production."""

FLAG_MISMATCHES = 8
"""The most spectra with a data quality flag that is different in production."""


def _invoke(*args: str) -> Any:  # ruff:ignore[ANN401]
    return CliRunner().invoke(l2_to_l3, list(args), catch_exceptions=False)


def _read(file: Path) -> dict[str, np.ndarray]:
    """Return the raw values of every variable of a CDF file."""
    with pycdf.CDF(str(file)) as cdf:
        return {name: np.asarray(cdf.raw_var(name)[...]) for name in cdf}


@pytest.fixture
def l2i(l2_dir: Path) -> L2i:
    """Return some of the spectra of the L2i file for 2026-08-03."""
    dat = spp_swp_spc_load_l2("2026-08-03", l2dir=l2_dir)
    assert dat is not None
    nspec = dat["epoch"].dat.size
    return dataclasses.replace(
        dat,
        variables={
            name: (
                L2Variable(variable.dat[::STRIDE], variable.fillval)
                if variable.dat.shape[:1] == (nspec,)
                else variable
            )
            for name, variable in dat.variables.items()
        },
    )


def _synthetic_ephemeris(epoch: np.ndarray, **_: object) -> Ephemeris:
    """Return an ephemeris with a rotation about the Z axis of the spacecraft."""
    n = epoch.size
    cmat = np.tile([[0.0, 1.0, 0.0], [0.0, 0.0, -1.0], [-1.0, 0.0, 0.0]], (n, 1, 1))
    cmat[NO_ATTITUDE] = np.nan
    state = np.tile([1e7, 0.0, 0.0, 10.0, 100.0, -5.0], (n, 1))
    return Ephemeris(
        e=epoch,
        etgrid=1e-9 * epoch,
        state_rtn=state,
        cmat_full=cmat,
        cmat_sunvec=-cmat[:, 2],
        cmat_sunang=-cmat[:, 2, 0],
        carrvec=np.tile([0.0, 1e7, 1e7, 0.0, 0.0, 0.0], (n, 1)),
        state_hgi=state,
        spks=("planets.bsp", "spacecraft.bsp"),
    )


@pytest.fixture
def synthetic(
    monkeypatch: pytest.MonkeyPatch, l2i: L2i, synthetic_table: AngleTable
) -> None:
    """Use a synthetic angle table and ephemeris, and some of the spectra."""
    monkeypatch.setattr(
        writer, "spp_swp_spc_get_angle_table", lambda _: synthetic_table
    )
    monkeypatch.setattr(writer, "spp_swp_spc_get_l3ephempars", _synthetic_ephemeris)
    monkeypatch.setattr(driver, "spp_swp_spc_load_l2", lambda *_, **__: l2i)


def test_crosspn() -> None:
    """The cross products agree with `numpy.cross`, for one or many vectors."""
    rng = np.random.default_rng(0)
    x1, x2 = rng.normal(size=(2, 5, 3))
    np.testing.assert_allclose(crosspn(x1, x2), np.cross(x1, x2))
    np.testing.assert_allclose(crosspn(x1[0], x2), np.cross(x1[0], x2))


@pytest.mark.usefixtures("synthetic")
def test_l2_to_l3_cli(
    tmp_path: Path,
    l2_dir: Path,
    l3i_file: Path,
    cdf_metadata: Callable[[str], dict[str, Any]],
) -> None:
    """The tool writes a file with the metadata and the moments of production, and a log."""
    result = _invoke(
        f"--l2dir={l2_dir}",
        f"--l3dir={tmp_path / 'L3'}",
        f"--logdir={tmp_path / 'logs'}",
        "2026-08-03",
    )
    assert result.exit_code == 0, result.output
    (path,) = (tmp_path / "L3" / MONTH).iterdir()
    assert path.name == NAME

    actual, production = _read(path), _read(l3i_file)
    for name in ("Epoch", *MOMENTS):
        np.testing.assert_allclose(
            actual[name], production[name][::STRIDE], rtol=1e-6, err_msg=name
        )
    np.testing.assert_array_equal(
        actual["DQF"][:, 16], production["DQF"][::STRIDE][:, 16]
    )
    for name in ("array32_index", "vector_index", "DQF_flagnames"):
        np.testing.assert_array_equal(actual[name], production[name])

    expected_metadata, actual_metadata = (
        cdf_metadata(str(file)) for file in (l3i_file, path)
    )
    for metadata in (expected_metadata, actual_metadata):
        metadata["global_attributes"].pop("Generation_date", None)
        # the list in the production file is out of date
        metadata["global_attributes"].pop("Calibrations_used")
        for variable in metadata["variables"].values():
            if variable["rv"]:
                # there are not as many records
                variable["shape"] = variable["shape"][1:]
    for key, value in expected_metadata.items():
        with pytest_check.check:
            assert actual_metadata[key] == value, key

    (log_file,) = (tmp_path / "logs").iterdir()
    assert re.fullmatch(r"l2_to_l3_20260803_\d{8}T\d{6}Z\.log", log_file.name)
    text = log_file.read_text()
    assert "Wrote 33 spectra" in text
    # production releases are made with this correction
    assert "'ew_timedep_correct': True" in text


def _calibrations(path: Path) -> list[str]:
    """Return the entries of ``Calibrations_used``."""
    with ignore_chararray_deprecation(), pycdf.CDF(str(path)) as cdf:
        return [str(entry) for entry in cdf.attrs["Calibrations_used"]]


L2_CALIBRATIONS = [
    "psp_swp_spc_calfiles_sensorgainoffsets_20211124_v00",
    "psp_swp_spc_calfiles_sensorgains_20171010_v00",
    "psp_swp_spc_calfiles_sensorcrosstalk_20190210_v00",
    "psp_swp_spc_calfiles_mvind2volt_20180801_v00",
]


@pytest.mark.parametrize(
    "correction", [None, "ew_timedep_correct", "ns_timedep_correct"]
)
@pytest.mark.usefixtures("synthetic")
def test_calibrations_used(tmp_path: Path, l2i: L2i, correction: str | None) -> None:
    """The calibration files and ephemerides that were used are listed."""
    options: dict[str, Any] = {} if correction is None else {correction: True}
    path = spp_swp_spc_write_l3_spci_cdf(
        l2i, l3dir=tmp_path, min_volt=7000.0, **options
    )
    history = [] if correction is None else ["psp_swp_spc_calfiles_crosstalk_history"]
    assert _calibrations(path) == [
        *L2_CALIBRATIONS,
        "synthetic",
        "psp_swp_spc_calfiles_effectiveAreaTable_v0",
        *history,
        "planets.bsp",
        "spacecraft.bsp",
    ]


@pytest.mark.parametrize(
    ("file", "name"),
    [
        ("a/spp_swp_calfiles_spc_effectiveAreaTable_v1.idl", "effectiveAreaTable_v1"),
        (
            "spp_swp_spc_calfiles_spc_uvphithetalookup_20190819.idl",
            "uvphithetalookup_20190819",
        ),
    ],
)
def test_calibration_name(file: str, name: str) -> None:
    """Calibration files are named in the style of production files."""
    assert writer._calibration_name(file) == f"psp_swp_spc_calfiles_{name}"
    assert writer._calibration_name("my_table.idl") == "my_table"


@pytest.mark.usefixtures("synthetic")
def test_geometry(tmp_path: Path, l2_dir: Path) -> None:
    """The velocities are rotated into RTN, and are fill without an attitude."""
    (path,) = spp_swp_spc_l2i_to_l3_date("2026-08-03", l2dir=l2_dir, l3dir=tmp_path)
    data = _read(path)
    valid = np.all(data["vp_fit_RTN"] != FILL, axis=1)
    assert valid.sum() > 0
    assert not valid[NO_ATTITUDE]
    assert data["np_fit"][NO_ATTITUDE] != FILL
    assert np.all(data["vp_fit_SC"][NO_ATTITUDE] != FILL)
    assert np.all(data["vp_moment_RTN_deltahigh"][NO_ATTITUDE] == FILL)

    sc = data["vp_fit_SC"][valid]
    # R is -Z, T is X, and N is -Y of the spacecraft, whose velocity in RTN
    # is the same as in HCI here
    expected = np.stack([-sc[:, 2] + 10, sc[:, 0] + 100, -sc[:, 1] - 5], axis=1)
    np.testing.assert_allclose(data["vp_fit_RTN"][valid], expected, rtol=1e-5)
    uncertainty = data["vp_fit_SC_uncertainty"][valid]
    uncertain = np.all(uncertainty != FILL, axis=1)
    np.testing.assert_allclose(
        data["vp_fit_RTN_uncertainty"][valid][uncertain],
        uncertainty[uncertain][:, [2, 0, 1]],
        rtol=1e-5,
    )
    np.testing.assert_array_equal(data["va_fit_RTN"], data["vp_fit_RTN"])
    np.testing.assert_array_equal(
        data["vp_moment_RTN_deltalow"], data["vp_moment_RTN_deltahigh"]
    )
    np.testing.assert_allclose(data["carr_longitude"], 90, rtol=1e-6)
    np.testing.assert_allclose(data["carr_latitude"], 45, rtol=1e-6)
    # the thermal speed of the alpha particles is half that of the protons
    np.testing.assert_allclose(
        data["wa_fit"][valid], data["wp1_fit"][valid] / 2, rtol=1e-6
    )


@pytest.mark.usefixtures("synthetic")
def test_new_version(tmp_path: Path, l2_dir: Path) -> None:
    """Each run makes a new version, and leaves no temporary files."""
    for _ in range(2):
        spp_swp_spc_l2i_to_l3_date(
            ["2026-08-03"], l2dir=l2_dir, l3dir=tmp_path, min_volt=7000.0
        )
    assert sorted(path.name for path in (tmp_path / MONTH).iterdir()) == [
        NAME,
        NAME.replace("v00", "v01"),
    ]
    # there are no windows above 7000 V, so no spectrum is analyzed
    data = _read(tmp_path / MONTH / NAME)
    assert np.all(data["np_moment"] == FILL)
    assert np.all(data["DQF"] == -128)  # ruff:ignore[PLR2004]
    assert np.all(data["sc_pos_HCI"] != FILL)


@pytest.mark.usefixtures("synthetic")
def test_abc_only(tmp_path: Path, l2i: L2i) -> None:
    """With ``abc_only``, the current on plate D is not used."""
    changed = dataclasses.replace(
        l2i,
        variables={
            **l2i.variables,
            "d_current": L2Variable(
                l2i["d_current"].dat.copy(), l2i["d_current"].fillval
            ),
        },
    )
    current = changed["d_current"].dat
    current[current != changed["d_current"].fillval] *= 3
    first, second, third = (
        _read(
            spp_swp_spc_write_l3_spci_cdf(
                dat, l3dir=tmp_path, savefile=tmp_path / f"{i}.cdf", abc_only=abc_only
            )
        )
        for i, (dat, abc_only) in enumerate(
            [(l2i, True), (changed, True), (changed, False)]
        )
    )
    np.testing.assert_array_equal(first["np_moment"], second["np_moment"])
    assert np.any(first["np_moment"] != third["np_moment"])


@pytest.mark.usefixtures("synthetic")
def test_failure_leaves_no_file(
    tmp_path: Path, l2i: L2i, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the file cannot be written, neither it nor a temporary file is left."""

    def fail(*_: object, **__: object) -> None:
        msg = "no space"
        raise OSError(msg)

    monkeypatch.setattr(writer, "_write_data_to_cdf", fail)
    with pytest.raises(OSError, match="no space"):
        spp_swp_spc_write_l3_spci_cdf(l2i, l3dir=tmp_path)
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


def test_savefile(tmp_path: Path, l2i: L2i) -> None:
    """The date is that of the median time, without fill values."""
    epoch = l2i["epoch"].dat.copy()
    fillval = l2i["epoch"].fillval
    epoch[0] = fillval
    assert _savefile(tmp_path, epoch, fillval) == tmp_path / MONTH / NAME
    with pytest.raises(ValueError, match="fill value"):
        _savefile(tmp_path, np.full(3, fillval), fillval)


def test_skeleton_exists() -> None:
    """The skeleton is the last of the L3 skeletons."""
    assert max(L3_SKELETON.parent.glob("psp_l3_spci_000*.cdf")) == L3_SKELETON


def test_no_data(
    tmp_path: Path, l2_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A date without an L2i file is skipped, and the tool has its own exit code."""
    with caplog.at_level(logging.WARNING):
        assert (
            spp_swp_spc_l2i_to_l3_date("2020-01-01", l2dir=l2_dir, l3dir=tmp_path) == []
        )
    assert "No L2i file" in caplog.text
    result = _invoke(f"--l2dir={l2_dir}", f"--logdir={tmp_path}", "2020-01-01")
    assert result.exit_code == EXIT_NO_DATA


def test_failure(tmp_path: Path, l2_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error for one date does not stop the next, and takes precedence."""

    def fail(*_: object, **__: object) -> None:
        msg = "could not write"
        raise RuntimeError(msg)

    monkeypatch.setattr(driver, "spp_swp_spc_write_l3_spci_cdf", fail)
    result = _invoke(
        f"--l2dir={l2_dir}", f"--logdir={tmp_path}", "2026-08-03", "2020-01-01"
    )
    assert result.exit_code == EXIT_FAILURE
    logs = {path.name[:17]: path.read_text() for path in tmp_path.glob("*.log")}
    assert "could not write" in logs["l2_to_l3_20260803"]
    assert "there is no L2i file" in logs["l2_to_l3_20200101"]


def test_usage_error(tmp_path: Path) -> None:
    """``-v`` and ``-q`` cannot be used together."""
    result = _invoke("-v", "-q", f"--l2dir={tmp_path}", "2026-08-03")
    assert result.exit_code == 2  # ruff:ignore[PLR2004]
    assert "cannot be used together" in result.output


@pytest.mark.slow
def test_l2_to_l3_matches_idl(  # ruff:ignore[PLR0913]
    tmp_path: Path,
    l2_dir: Path,
    l3i_file: Path,
    angle_table_file: Path,
    production_kernels: dict[str, Path],
    cdf_metadata: Callable[[str], dict[str, Any]],
) -> None:
    """The L3i file for 2026-08-03 is the same as the one made in production."""
    result = _invoke(
        f"--l2dir={l2_dir}",
        f"--l3dir={tmp_path}",
        f"--logdir={tmp_path}",
        f"--angle-table={angle_table_file}",
        *(
            f"--{name.replace('_', '-')}={path}"
            for name, path in production_kernels.items()
        ),
        "2026-08-03",
    )
    assert result.exit_code == 0, result.output
    path = tmp_path / MONTH / NAME
    actual, expected = _read(path), _read(l3i_file)
    assert list(actual) == list(expected)
    for name, theirs in expected.items():
        ours = actual[name]
        with pytest_check.check:
            if name in EXACT or theirs.dtype.kind == "S":
                np.testing.assert_array_equal(ours, theirs, err_msg=name)
            elif name == "DQF":
                mismatches = np.any(ours != theirs, axis=1).sum()
                assert mismatches <= FLAG_MISMATCHES
            elif name in MOMENTS:
                np.testing.assert_allclose(ours, theirs, rtol=1e-6, err_msg=name)
            else:
                fill = (ours == FILL) != (theirs == FILL)
                spectra = np.any(fill.reshape(len(fill), -1), axis=1)
                assert spectra.sum() <= FILL_MISMATCHES, name
                both = (ours != FILL) & (theirs != FILL)
                close = np.isclose(ours[both], theirs[both], rtol=RTOL, atol=0)
                assert close.mean() > FRACTION, name

    assert _calibrations(path) == [
        *L2_CALIBRATIONS,
        "psp_swp_spc_calfiles_uvphithetalookup_20190819",
        "psp_swp_spc_calfiles_effectiveAreaTable_v0",
        "psp_swp_spc_calfiles_crosstalk_history",
        production_kernels["planetary_ephemeris"].name,
        production_kernels["spacecraft_ephemeris"].name,
    ]

    expected_metadata, actual_metadata = (
        cdf_metadata(str(file)) for file in (l3i_file, path)
    )
    for metadata in (expected_metadata, actual_metadata):
        metadata["global_attributes"].pop("Generation_date", None)
        # the list in the production file is out of date
        metadata["global_attributes"].pop("Calibrations_used")
    for key, value in expected_metadata.items():
        with pytest_check.check:
            assert actual_metadata[key] == value, key
