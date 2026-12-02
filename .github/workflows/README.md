# GitHub workflows

<!--This file originally came from PlasmaPy -->

The [`.github/workflows`](.) directory contains [YAML] files that describe the [GitHub Actions] workflows used for during package development, including for continuous integration (CI) checks on pull requests (PRs).

## Workflows

### CI

- [`ci.yml`](./ci.yml) — perform standard continuous integration (CI) checks on PRs

### Quality assurance

- [`typecheck.yml`](./typecheck.yml) – perform static type checking with ty when Python files, stubs, notebooks, or requirements change
- [`pyhc-actions.yml`](./pyhc-actions.yml) – check for interoperability with the Python in Heliophysics Community (PyHC) environment

[github actions]: https://docs.github.com/en/actions
[yaml]: https://en.wikipedia.org/wiki/YAML
