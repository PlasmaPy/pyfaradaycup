# To do

Short-term tasks that are not specific to one subpackage. Tasks for a subpackage are in the `TODO.md` file of its directory, such as [`src/pyfaradaycup/l2_to_l3/TODO.md`](src/pyfaradaycup/l2_to_l3/TODO.md).

- [ ] Remove the temporary pin of `validate-pyproject-schema-store==2026.7.8` from the `validate-pyproject` hook in `.pre-commit-config.yaml`, and go back to `validate-pyproject[all,store]`, since [the issue that needed the pin](https://github.com/henryiii/validate-pyproject-schema-store/issues/269) was closed on 2026-07-30.
- [ ] Update the pinned `additional_dependencies` in `.pre-commit-config.yaml`, such as `black==26.5.1` (for `blacken-docs`) and `bibtex-tidy@1.14.0`, which pre-commit.ci's autoupdate does not update because it only changes each hook's `rev`.
