# /// script
# requires-python = ">=3.13"
# dependencies = [ "nox[uv]", "nox-uv", "uv" ]
# ///

"""
Nox is an automation tool used to run tests, build documentation, and
perform other checks. Nox sessions are defined in noxfile.py.

Running `nox` without arguments will run tests with the version of
Python that `nox` is installed under. To invoke a nox session, enter the
top-level directory of this repository and run `nox -s "<session>"`,
where <session> is replaced with the name of the session. To list
available sessions, run `nox -l`.

Doctests are run only for the most recent versions of Python and package
dependencies, and not when code coverage checks are performed. Some of
the checks require the most recent supported version of Python to be
installed.

Nox documentation: https://nox.thea.codes
"""

import os
import pathlib

import nox
import nox.command
import nox_uv

nox.options.default_venv_backend = "uv"

nox.options.sessions = ["tests-3.13", "dagster_with_coverage", "lint", "typecheck"]

SUPPORTED_PYTHON_VERSIONS: tuple[str, ...] = (
    "3.13",
    "3.14",
    "3.15",
)
SUPPORTED_OPERATING_SYSTEMS: tuple[str, ...] = ("linux", "macos", "windows")

MAXPYTHON = SUPPORTED_PYTHON_VERSIONS[-1]
MINPYTHON = SUPPORTED_PYTHON_VERSIONS[0]

RUNNING_ON_CI: bool = os.getenv("CI") is not None
RUNNING_ON_RTD: bool = os.getenv("READTHEDOCS") is not None

# Read the Docs does not have HDF5, which is needed to build h5py from
# source because h5py does not yet provide wheels for Python 3.15.
DOCPYTHON = "3.14" if RUNNING_ON_RTD else "3.15"


@nox_uv.session(uv_groups=["test"], python=SUPPORTED_PYTHON_VERSIONS)
def tests(session: nox.Session) -> None:
    """Run tests with pytest."""
    session.install(".")

    # Test examples in docstrings only using the most recent Python
    # because string representations may change.
    doctest_options = ["--doctest-modules"] if session.python == MAXPYTHON else []

    session.run("pytest", *doctest_options, *session.posargs)


@nox.session(python=MINPYTHON)
def tests_lowest_direct(session: nox.Session) -> None:
    """
    Run tests with the lowest allowed versions of direct dependencies.

    The project and the ``test`` dependency group are installed with
    ``--resolution=lowest-direct``, which picks the lowest version of
    each dependency that satisfies the lower bounds in pyproject.toml.
    Indirect dependencies are resolved to their highest compatible
    versions. This session does not use uv.lock.
    """
    session.install("--resolution=lowest-direct", "--group=test", ".")
    session.run("pytest", *session.posargs)


@nox_uv.session(uv_groups=["test", "dagster"], python=MAXPYTHON)
def dagster_with_coverage(session: nox.Session) -> None:
    """
    Run all tests, including Dagster tests, with code coverage.

    Dagster has many dependencies, so it is installed only for this
    session. The ``tests`` session skips the Dagster tests.

    The project is installed in editable mode (by ``uv sync``) so that
    file paths in the coverage report point to ``src/``, which is
    needed for the report uploaded to Codecov to map onto the source.

    In CI, reports are uploaded by ``codecov/codecov-action``. To upload
    a report locally, set the ``CODECOV_TOKEN`` environment variable and
    run ``uvx --from codecov-cli codecovcli upload-process``.

    Configuration: ``[tool.coverage]`` in pyproject.toml
    """
    session.run(
        "pytest",
        "--cov",
        "--cov-report=xml",
        "--cov-report=term",
        *session.posargs,
    )


if RUNNING_ON_RTD:
    rtd_output_path = pathlib.Path(os.environ.get("READTHEDOCS_OUTPUT")) / "html"  # ty: ignore[invalid-argument-type]
    rtd_output_path.mkdir(parents=True, exist_ok=True)
    doc_build_dir = str(rtd_output_path)
else:
    doc_build_dir = "docs/_build/html"


SPHINX_BASE_COMMAND: list[str] = [
    "sphinx-build",
    "docs/source/",
    doc_build_dir,
    "--nitpicky",
    "--keep-going",
    # Rebuild every page, since warnings are only shown for pages that
    # are rebuilt
    "--fresh-env",
    "--write-all",
]

if not RUNNING_ON_RTD:
    SPHINX_BASE_COMMAND.extend(["--fail-on-warning"])

BUILD_HTML: tuple[str, ...] = ("--builder", "html")
CHECK_HYPERLINKS: tuple[str, ...] = ("--builder", "linkcheck")

DOC_TROUBLESHOOTING_MESSAGE = """

📘 Tips for troubleshooting common documentation build failures are in
PlasmaPy's documentation guide at:

🔗 https://docs.plasmapy.org/en/latest/contributing/doc_guide.html#troubleshooting
"""


@nox_uv.session(python=DOCPYTHON, uv_groups=["docs"])
def docs(session: nox.Session) -> None:
    """
    Build documentation with Sphinx.

    This session may require installation of pandoc and graphviz.

    Configuration file: docs/source/conf.py
    """
    if RUNNING_ON_CI:
        session.log(DOC_TROUBLESHOOTING_MESSAGE)

    # Can we use pixi or conda to install graphviz and pandoc if they
    # are not installed?

    # session.run_install("dot", "-V", external=True)
    # session.run_install("pandoc", "--version", external=True)

    session.run(*SPHINX_BASE_COMMAND, *BUILD_HTML, *session.posargs)

    landing_page = pathlib.Path(doc_build_dir) / "index.html"
    if landing_page.exists():
        session.log(f"The documentation may be previewed at {landing_page}")
    else:
        session.error(f"Documentation preview landing page not found: {landing_page}")


@nox_uv.session(python=DOCPYTHON, uv_groups=["docs"])
def htmlzip(session: nox.Session) -> None:
    """Bundle documentation build into a zip file on Read the Docs."""
    if not RUNNING_ON_RTD:
        session.error("This session must be run on Read the Docs.")

    html_build_dir = pathlib.Path(doc_build_dir)
    html_landing_page = (html_build_dir / "index.html").resolve()
    readthedocs_output = html_build_dir.parent
    if not html_landing_page.exists():
        session.error(
            f"No documentation build found at: {html_landing_page}\n"
            f"It appears the documentation has not been built.",
        )

    command = [
        "sphinx-build",
        "--show-traceback",
        "--doctree-dir",
        f"{html_build_dir / '.doctrees'}",
        "--builder",
        "singlehtml",
        "--define",
        "language=en",
        "./docs/source",  # source directory
        f"{readthedocs_output / 'htmlzip'}",  # output directory
    ]
    session.run(*command)

    # now build the zip file
    readthedocs_project = os.environ.get("READTHEDOCS_PROJECT")
    readthedocs_language = os.environ.get("READTHEDOCS_LANGUAGE")
    readthedocs_version = os.environ.get("READTHEDOCS_VERSION")

    # mimic RTD default naming convention
    zip_name = f"{readthedocs_project}-{readthedocs_language}-{readthedocs_version}.zip"

    cwd = pathlib.Path.cwd()
    session.chdir(f"{readthedocs_output / 'htmlzip'}")
    session.run("zip", "-r", "-m", f"{zip_name}", ".", external=True)
    session.chdir(f"{cwd}")

    session.log(f"The htmlzip was placed in: {readthedocs_output / 'htmlzip'}")


@nox_uv.session(uv_groups=["typecheck", "test", "nox"])
def typecheck(session: nox.Session) -> None:
    """
    Perform static type checking with ty.

    Besides ty, this session installs the dependencies imported by the
    package (``src/``), the tests (``test`` group), and ``noxfile.py``
    (``nox`` group). Dagster is not installed, since the tests import it
    with ``pytest.importorskip``.

    If no positional arguments are provided, fixes will be applied when
    running locally. In CI, fixes are not applied, so that any errors
    cause the session to fail.
    """
    session.install(".")
    default_options = [] if RUNNING_ON_CI else ["--fix"]
    session.run("ty", "check", *(session.posargs or default_options))


@nox.session(venv_backend="none")
def validate_lockfile(session: nox.Session) -> None:
    """
    Ensure that the lockfiles are consistent with their requirements.

    ``uv.lock`` locks the requirements in ``pyproject.toml``, and
    ``noxfile.py.lock`` locks the inline script metadata at the top of
    ``noxfile.py``, which ``uv run noxfile.py`` installs.

    This check is normally performed locally when running pre-commit or
    prek. Because pre-commit.ci blocks network access, this check is
    instead done in CI via a GitHub workflow that calls this session.
    In CI, Nox is run with ``uv run --locked noxfile.py``, which also
    fails when ``noxfile.py.lock`` is inconsistent with ``noxfile.py``.
    """
    if RUNNING_ON_CI:
        errmsg = (
            "The Python environments in file '{lockfile}' are inconsistent "
            "with the requirements defined in '{source}'. "
            "After installing Nox, this problem can be fixed by running "
            "`nox -s validate_lockfile` in the top-level directory of "
            "your clone of the repository, and then pushing the updated "
            "'{lockfile}' to GitHub. "
        )
    else:
        errmsg = (
            "File '{lockfile}' has been updated for consistency with the "
            "requirements defined in '{source}'."
        )

    # In CI, check the lockfile rather than updating it, since `uv lock`
    # succeeds after updating an inconsistent lockfile.
    check_option = ["--check"] if RUNNING_ON_CI else []

    lock_commands = {
        ("uv.lock", "pyproject.toml"): [],
        ("noxfile.py.lock", "noxfile.py"): ["--script", "noxfile.py"],
    }

    for (lockfile, source), script_options in lock_commands.items():
        try:
            session.run("uv", "lock", "--no-progress", *script_options, *check_option)
        except nox.command.CommandFailed:
            session.error(errmsg.format(lockfile=lockfile, source=source))


@nox.session
def build(session: nox.Session) -> None:
    """
    Build the source distribution (sdist) and wheel.

    The sdist and wheel are deposited into the dist/ directory. The
    build backend is installed by ``uv build`` in an isolated
    environment. Because of ``--no-sources``, the build ignores any
    ``[tool.uv.sources]``, as a build for publishing on PyPI would.
    """
    session.run("uv", "build", "--no-sources", *session.posargs)
    session.notify("check_build")


@nox.session
def check_build(session: nox.Session) -> None:
    """
    Validate the source distribution and wheel.

    This session requires that `nox -s build` has already been run.
    """
    session.install("twine")
    session.run("twine", "check", "dist/*", *session.posargs)


@nox_uv.session(python=MAXPYTHON, uv_only_groups=["lint"], uv_no_install_project=True)
def lint(session: nox.Session) -> None:
    """Run all pre-commit hooks defined in .pre-commit-config.yaml."""
    session.run(
        "pre-commit",
        "run",
        "--all-files",
        *session.posargs,
    )


ZIZMOR_TROUBLESHOOTING_MESSAGE = """

🪧 Run this check locally with `nox -s zizmor` to find potential
security vulnerabilities in GitHub workflows and perform safe fixes.

🧰 Perform safe and unsafe fixes with `nox -s zizmor -- --fix=all`.

📜 Audit rules: https://woodruffw.github.io/zizmor/audits

🔗 If a reported potential vulnerability does not necessitate a fix,
then either append a comment like `# zizmor: ignore[unpinned-uses]` to
the reported line (replacing `unpinned-uses` with the audit rule code),
or add the appropriate configuration settings to: .github/zizmor.yml
"""


@nox_uv.session(python=MAXPYTHON, uv_groups=["zizmor"], uv_no_install_project=True)
def zizmor(session: nox.Session) -> None:
    """
    Find common security issues in GitHub workflows.

    Because some of the zizmor audit rules require a GitHub token,
    running this check locally may produce different results than
    running it in CI.

    If no positional arguments are provided, safe fixes will be applied
    when running locally. In CI, fixes are not applied, so that any
    findings cause the session to fail.

    To perform unsafe fixes, run `nox -s zizmor -- --fix=unsafe-only`.

    Configuration file: .github/zizmor.yml
    """
    if RUNNING_ON_CI:
        session.log(ZIZMOR_TROUBLESHOOTING_MESSAGE)
    default_options = [] if RUNNING_ON_CI else ["--quiet", "--fix=safe"]
    session.run("zizmor", ".github", *(session.posargs or default_options))


if __name__ == "__main__":
    nox.main()
