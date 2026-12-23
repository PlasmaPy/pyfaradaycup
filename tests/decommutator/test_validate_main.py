"""Tests of the ``validate_l0`` command line tool."""

from __future__ import annotations

import json
import shutil
import struct
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from pyfaradaycup.decommutator import Finding, ValidationResult, validate_main

_PSP = Path(__file__).parent.parent.parent / "_psp"
_SSR_DIR = _PSP / "data" / "sci" / "sweap" / "raw" / "ssr" / "2026" / "215"
_GOOD_FILE = _SSR_DIR / "0523462907_3_EA"
_SC_L0_FILE = (
    _PSP
    / "moc_data_products"
    / "level_zero_telemetry"
    / "2026"
    / "215"
    / "hsk_spp_2026215_01.ptp.gz"
)


def _run(*args: object) -> Result:
    return CliRunner().invoke(
        validate_main.validate_l0, [str(arg) for arg in args], catch_exceptions=False
    )


@pytest.fixture
def zeroed_file(tmp_path: Path) -> Path:
    """Return a copy of a real L0 file with a region filled with zeros."""
    contents = bytearray(_GOOD_FILE.read_bytes())
    contents[65536:98304] = bytes(32768)
    path = tmp_path / "0523462907_3_EA"
    path.write_bytes(contents)
    return path


@pytest.fixture
def empty_file(tmp_path: Path) -> Path:
    """Return an empty file, which gives a warning."""
    path = tmp_path / "0000000000_0_EA"
    path.touch()
    return path


def test_good_file() -> None:
    """Test the output for one file with no problems."""
    result = _run(_GOOD_FILE)
    assert result.exit_code == 0
    assert result.output == f"OK: {_GOOD_FILE}\n"


def test_good_spacecraft_file() -> None:
    """Test that the options for spacecraft files are used."""
    result = _run("-sc", "--ptp", "-gz", _SC_L0_FILE)
    assert result.exit_code == 0
    assert result.output.startswith("OK: ")


def test_corrupted_file(zeroed_file: Path) -> None:
    """Test that the UTC times around a corrupted region are printed."""
    result = _run(zeroed_file)
    assert result.exit_code == 1
    status, problem, region = result.stdout.splitlines()
    assert status == f"ERROR: {zeroed_file}"
    assert problem.startswith("  F005 error: Region filled with zeros: 1, first at ")
    assert region.startswith("    bytes 655")
    assert region.count("Z (MET 5234") == 2  # ruff:ignore[PLR2004]
    assert "between 2026-08-0" in region


@pytest.mark.parametrize(
    ("options", "exit_code"),
    [((), 0), (("--strict",), 1), (("--strict", "--ignore", "f002"), 0)],
)
def test_strict(empty_file: Path, options: tuple[str, ...], exit_code: int) -> None:
    """Test that a warning changes the exit code only with --strict."""
    result = _run(*options, empty_file)
    assert result.exit_code == exit_code
    assert ("F002" in result.output) == ("--ignore" not in options)


@pytest.mark.parametrize("output_format", ["text", "json"])
def test_show_info(tmp_path: Path, output_format: str) -> None:
    """
    Test that problems that are common in good files are only printed with
    --show-info, and never change the exit code.
    """
    path = tmp_path / "0000000000_4_EA"
    shutil.copy(_GOOD_FILE, path)
    options = ("--strict", "--format", output_format)
    result = _run(*options, path)
    assert result.exit_code == 0
    assert "F007" not in result.stdout
    result = _run(*options, "--show-info", path)
    assert result.exit_code == 0
    assert "F007" in result.stdout
    if output_format == "text":
        assert result.stdout.startswith("OK: ")


def test_ignored_error(zeroed_file: Path) -> None:
    """Test that an ignored error does not change the exit code."""
    result = _run("--ignore", "F005", zeroed_file)
    assert result.exit_code == 0
    assert result.output == f"OK: {zeroed_file}\n"


def test_missing_file_does_not_stop_others(tmp_path: Path) -> None:
    """Test that files after one that cannot be read are checked."""
    result = _run(tmp_path / "missing", _GOOD_FILE)
    assert result.exit_code == 1
    assert "F001" in result.stdout
    assert f"OK: {_GOOD_FILE}" in result.stdout
    assert "Checked 2 files: 1 with errors, and 0 with only warnings" in result.stdout


def test_directory(tmp_path: Path, zeroed_file: Path, empty_file: Path) -> None:
    """Test that only instrument files directly in a directory are checked."""
    shutil.copy(_GOOD_FILE, tmp_path / "0523462910_4_EA")
    (tmp_path / "0523462910_4_DF").write_bytes(b"not checked")
    (tmp_path / "subdirectory").mkdir()
    result = _run(tmp_path)
    assert result.exit_code == 1
    # The oldest supported version of click mixes standard error into stdout
    lines = [line for line in result.stdout.splitlines() if line[0] not in " S"]
    assert lines == [
        f"WARNING: {empty_file}",
        f"ERROR: {zeroed_file}",
        f"OK: {tmp_path / '0523462910_4_EA'}",
        "Checked 3 files: 1 with errors, and 1 with only warnings",
    ]
    assert "Skipping 1 files" in result.output


def test_quiet(tmp_path: Path, zeroed_file: Path) -> None:
    """Test that only files with errors are printed with --quiet."""
    result = _run("--quiet", tmp_path, _GOOD_FILE)
    assert result.exit_code == 1
    assert result.stdout.startswith(f"ERROR: {zeroed_file}")
    assert "OK" not in result.stdout
    assert "Checked" not in result.stdout


def test_json(zeroed_file: Path, empty_file: Path) -> None:
    """Test the JSON output, which must be the only thing in standard output."""
    result = _run("--format", "json", zeroed_file, empty_file)
    assert result.exit_code == 1
    output = json.loads(result.stdout)
    assert output["schema_version"] == 1
    zeroed, empty = output["files"]
    assert zeroed["has_errors"]
    (finding,) = zeroed["findings"]
    assert finding["code"] == "F005"
    assert finding["utc_before"] <= finding["utc_after"]
    (finding,) = empty["findings"]
    assert finding["code"] == "F002"
    assert finding["utc_before"] is None


def test_verbose_lists_every_problem(tmp_path: Path) -> None:
    """Test that -v prints the position of each problem of the same kind."""
    unknown = struct.pack(">HHH", 0x0B55, 0xC000, 13) + bytes(14)
    path = tmp_path / "0523462907_3_EA"
    path.write_bytes(unknown * 2 + _GOOD_FILE.read_bytes())
    assert "bytes 20-40" not in _run(path).stdout
    result = _run("-v", path)
    assert "A201 error: Unknown APID (APID 0x355): 2\n" in result.stdout
    for position in ("bytes 0-20", "bytes 20-40"):
        assert f"    {position}, between start of file and 2026-08-0" in result.stdout
    assert result.stdout.count("): 20 bytes in packet header\n") == 2  # ruff:ignore[PLR2004]


def test_time_range_of_packets() -> None:
    """Test that problems with single packets have one time range for each code."""
    findings = (
        Finding("L302", 0, 5, "first", met_before=30, met_after=31),
        Finding("L302", 10, 15, "second", met_before=20, met_after=21),
        Finding("L304", 20, 25, "third", met_before=40),
    )
    result = ValidationResult(Path("l0"), 200, {}, findings)
    text = validate_main._format_text(result, {20: "UTC"}, show_all=False)
    lines = text.splitlines()
    assert lines[2] == "    between UTC (MET 20) and MET 31"
    assert lines[4] == "    between MET 40 and end of file"


def test_many_regions() -> None:
    """Test that only the first regions of each kind are listed by default."""
    findings = tuple(
        Finding("F005", 10 * i, 10 * i + 5, "zeros", met_before=i) for i in range(12)
    )
    result = ValidationResult(Path("l0"), 200, {}, findings)
    text = validate_main._format_text(result, {}, show_all=False)
    assert "    bytes 90-95, between MET 9 and end of file" in text
    assert "bytes 100-105" not in text
    assert text.endswith("    and 2 more; use -v for all")


def test_kernels_not_found(monkeypatch: pytest.MonkeyPatch, zeroed_file: Path) -> None:
    """Test that times are given as MET if there are no SPICE kernels."""
    monkeypatch.setattr(validate_main, "_get_newest_kernel", lambda **_: "missing.tls")
    result = _run(zeroed_file)
    assert result.exit_code == 1
    assert "between MET 5234" in result.stdout
    assert "Times are not converted to UTC" in result.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("-v", "-q", _GOOD_FILE), "cannot be used together"),
        (("--ptp", _GOOD_FILE), "--ptp requires -sc"),
        (("-sc", _SSR_DIR), "requires files rather than directories"),
        (("--ignore", "X999", _GOOD_FILE), "X999"),
        ((), "Missing argument"),
    ],
)
def test_usage_errors(args: tuple[object, ...], message: str) -> None:
    """Test that options that do not make sense together are rejected."""
    result = _run(*args)
    assert result.exit_code == 2  # ruff:ignore[PLR2004]
    assert message in result.output


def test_directory_without_l0_files(tmp_path: Path) -> None:
    """Test that a directory with nothing to check is an error."""
    result = _run(tmp_path)
    assert result.exit_code == 1
    assert "No L0 files with names like" in result.output
