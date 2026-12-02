# GitHub workflows

<!--This file originally came from PlasmaPy -->

The [`.github/workflows`](.) directory contains [YAML] files that describe the [GitHub Actions] workflows used for during package development, including for continuous integration (CI) checks on pull requests (PRs).

## Workflows

### CI

- [`ci.yml`](./ci.yml) — perform standard continuous integration (CI) checks on PRs
- [`validate-lockfile.yml`](./validate-lockfile.yml) — check that `uv.lock` is consistent with `pyproject.toml` and that `noxfile.py.lock` is consistent with `noxfile.py` when any of these files or this workflow changes

### Quality assurance

- [`typecheck.yml`](./typecheck.yml) – perform static type checking with ty when Python files, stubs, notebooks, requirements, or this workflow change
- [`pyhc-actions.yml`](./pyhc-actions.yml) – check for interoperability with the Python in Heliophysics Community (PyHC) environment

### Security

- [`zizmor.yml`](./zizmor.yml) – find potential security vulnerabilities in GitHub workflows when files in `.github/`, `noxfile.py`, `noxfile.py.lock`, or `uv.lock` change

[github actions]: https://docs.github.com/en/actions
[yaml]: https://en.wikipedia.org/wiki/YAML
