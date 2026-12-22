# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project overview

`pyfaradaycup` provides tools for data pipelines and data analysis for
Faraday cups. Source code is in `src/pyfaradaycup/`, tests are in
`tests/`, and documentation is in `docs/`.

The `pyfaradaycup.decommutator` subpackage converts binary Level 0 (L0)
files into Level 0.5 (L0.5 or L05) CDF files:

- `ccsds_reader` reads CCSDS packets.
- `_validation` defines `validate_l0`, which finds invalid packets and
  corrupted regions in L0 files. Each kind of problem has a code that
  must not be reused or renumbered.
- `_l0_to_l05` defines `l0_to_l05`, which performs the conversion from
  L0 to L0.5, and is exported from `pyfaradaycup.decommutator`. Older
  code and filenames sometimes use "L1" to mean L0.5.
- `validate_main` defines the `validate_l0` command line tool.
- `main` defines the `l0_to_l05` command line tool with Click,
  which takes a required `L0PATH` argument that is an L0 file or a
  directory of L0 files.

The `pyfaradaycup.l2_to_l3` subpackage is a port of the IDL code that
converts SPC L2i CDF files into L3i CDF files of proton and alpha
moments and fits. Like `pyfaradaycup.l1_to_l2`, it has one private
module for each IDL routine, named after it (for example,
`_spp_swp_spc_load_l2` for `spp_swp_spc_load_l2.pro`). Routines that L1
to L2 also uses are ported in `pyfaradaycup.l1_to_l2` and imported from
there, and IDL built-ins are in `pyfaradaycup.utils.idl`.

- `_spp_swp_spc_write_l3_spci_cdf` analyzes every spectrum of a day and
  writes the L3i file, and `_spp_swp_spc_get1rdf` analyzes one spectrum.
- `main` defines the `l2_to_l3` command line tool.
- `README.md` lists the differences from IDL, the comparison with a file
  made in production, and possible bugs in the IDL code, and `TODO.md`
  lists the remaining tasks. Update them when the code changes.
- The results of some fits depend on rounding, so they can differ between
  platforms and versions of NumPy.

## Tracking tasks

- Keep track of short-term tasks in the `TODO.md` file of the directory
  that they are about (for example, `src/pyfaradaycup/l1_to_l2/TODO.md`).
  Create the file if it does not exist, and link to it from the
  `README.md` in the same directory if there is one.
- Use `README.md` to describe the code and how it behaves, rather than to
  list tasks.
- Write each new task as a Markdown checkbox (`- [ ]`) that says what to do,
  and mark it with ⚠️ if it would change numerical results.
- Remove a task from `TODO.md` in the same pull request that finishes it,
  and describe the resulting behavior in `README.md` if needed.

## Labels

Add labels to each issue and pull request you open (for example, with
`gh pr create --label`). See the descriptions of all labels with
`gh label list`.

- Give each one a label for its kind: `bug` for issues and `bugfix` for
  pull requests that fix one, `enhancement`, `documentation`, `testing`,
  `validation`, `refactoring`, `CI`, `dependencies`, `packaging`, or
  `needs decision`.
- Add a label for each processing step that it is about: `L0 → L0.5`
  (`decommutator`), `L0.5 → L1` (`l05_to_l1`), `L1 → L2` (`l1_to_l2`), or
  `L2 → L3` (`l2_to_l3`). Older issues and code use "L1" to mean L0.5.
- Add other labels where they apply, such as `CLI`, `performance`,
  `calibration`, `data I/O`, and `breaking change` (for any backward
  incompatible change to the public API or to a command line tool).
- Label behavior of the original IDL pipeline that may be a bug with
  `possible IDL bug`. Once it is decided, replace that label with
  `confirmed IDL bug` or `IDL behavior is intentional`. A confirmed bug
  has `needs IDL bugfix` until it is fixed in the IDL pipeline, and then
  `fixed in IDL`.
- Label a pull request with `departure from IDL pipeline` if it makes
  the CDF files differ from those of the IDL pipeline, in data or in
  metadata other than fields that always differ (such as the date of
  creation or the software version), and label an issue with it once it
  is decided to make such a change. In the same pull request, add the
  difference to the "Differences from the original code" (or
  "Differences from IDL") section of the subpackage's `README.md`.

## Development

- Use [uv](https://docs.astral.sh/uv/) to manage environments.
- Use [nox](https://nox.thea.codes/) sessions defined in `noxfile.py`:
  - `nox -s tests-3.13`: run tests against Python 3.13
  - `nox -s tests-3.14`: run tests against Python 3.14
  - `nox -s tests_lowest_direct`: run tests against Python 3.13 with the
    lowest allowed versions of direct dependencies
  - `nox -s typecheck`: run static type checking
  - `nox -s docs`: build the documentation
  - `nox -s dagster_with_coverage`: run all tests, including Dagster
    tests, with code coverage (the `tests` sessions skip Dagster tests)
  - `nox -s zizmor`: find security issues in GitHub workflows

### Checks before creating a pull request

Lint every change with `uvx prek --quiet`. Besides that, run only the
checks for the kinds of files that differ from `upstream/main`. If more
than one row applies, run the checks of each. If no row applies, run the
tests with Python 3.14.

| Changed files                                             | Checks                                      |
| --------------------------------------------------------- | ------------------------------------------- |
| Only `.md` files outside of `docs/source/`                | None                                        |
| Python code in `src/`                                     | `tests-3.13`, `tests-3.14`, `typecheck`     |
| Docstrings or comments in `src/`, with no changes to code | `tests-3.14` (for doctests), `docs`         |
| Public API or docstrings of public objects                | `docs`                                      |
| Only files in `tests/`                                    | The changed tests (3.13, 3.14), `typecheck` |
| `conftest.py`                                             | `tests-3.13`, `tests-3.14`, `typecheck`     |
| Data files in `src/pyfaradaycup/data/` or `_psp/`         | `tests-3.13`, `tests-3.14`                  |
| Files in `docs/source/`                                   | `docs`                                      |
| Files in `.github/workflows/`                             | `zizmor`                                    |
| `pyproject.toml`, `uv.lock`, or `noxfile.py`              | `validate_lockfile`, and affected sessions  |
| Lower bounds of dependencies in `pyproject.toml`          | `tests_lowest_direct`                       |
| Dagster-related code or tests                             | `dagster_with_coverage`                     |

Run each check as a nox session (for example, `nox -s tests-3.13`). To run
only some of the tests, give their paths after `--` (for example,
`nox -s tests-3.14 -- tests/l1_to_l2`). When only part of the code in `src/`
changes, first run the tests of that subpackage, and then all of the tests
once before creating the pull request. Report which checks were run, and do
not say that a check passes if it was skipped.

## Python compatibility

- Python 3.13 is supported, so do not use syntax or standard library
  features introduced after Python 3.13.

## Testing

- Test data files are in `_psp/data/sci/`. Keep new test data files
  small.
- Each skeleton CDF file in `src/pyfaradaycup/data/cdf_skeletons/` has a
  text description with the same name and a `.txt` extension, so that
  changes to the binary CDF files can be reviewed with `git diff`.
  `tests/test_cdf_description.py` checks that each description matches
  its CDF file. After adding or changing a skeleton CDF file, regenerate
  the descriptions with `uv run python -m pyfaradaycup._cdf_description`
  and commit them with the CDF file. Don't edit the descriptions by hand.
- The SPC flow angle lookup table
  (`spp_swp_spc_calfiles_spc_uvphithetalookup_20190819.idl`, 138 MB) is
  too large for the repository. Tests that need it are skipped unless the
  `PYFARADAYCUP_CALIBRATION_DIR` environment variable is set to the
  directory that contains it.
- The SPICE kernels for the L3 ephemeris are also too large. The tests
  that compare it with production are skipped unless the
  `PYFARADAYCUP_MOC_DIR` environment variable is set to the
  `moc_data_products` directory.
- Warnings are treated as errors during tests.
- Doctests in `src/pyfaradaycup/` run only in the session for the newest
  supported Python version (`nox -s tests-3.14`), so examples in
  docstrings must pass there.

## Files in the sdist and wheel

- Everything in `src/pyfaradaycup/` is included in the sdist and wheel,
  except for files that match `build-backend.source-exclude` in the
  `[tool.uv]` table of `pyproject.toml`. A file excluded from the sdist is
  also left out of the wheel.
- Include each data file that the code reads at run time, and the text
  description of each skeleton CDF file that is included. Tests in the
  `tests` sessions run against the installed package, so they need these
  files too.
- Exclude data files in `src/pyfaradaycup/data/` that no code reads, such as
  superseded versions and files kept only for reference. Before excluding a
  file, check for code that finds it with a glob pattern or makes its name
  from parts, and not only for its full name.
- When code starts to read an excluded file, remove the file from
  `source-exclude` in the same pull request. An editable install has the
  excluded files, so code that needs one can work there and fail for users.
- Put data that only the tests need in `_psp/`, which is not distributed.
- After adding, removing, or excluding a data file, run `nox -s build` and
  check the contents with `tar -tzf dist/*.tar.gz` and
  `unzip -l dist/*.whl`.

## Conventions

- Add tests for new functionality.
- Use numpydoc docstrings and type annotations.
- When making suggestions, make sure that the suggestions are specific, unambiguous, and actionable.
