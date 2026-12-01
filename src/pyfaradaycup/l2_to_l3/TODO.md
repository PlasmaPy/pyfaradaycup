# L2 to L3: to do

> [!NOTE]
> This file was generated with Claude.

Items marked with ⚠️ would change the numerical results, so the L3i files would no longer match the ones made in production exactly.

- [ ] Compare with an ephemeris cache file made by IDL, such as `spp_swp_spc_l3ephem_20260803.idl`, to check how the dimensions of `cmat_full` are read from it.
- [ ] Find out what IDL gives for `cmat_full` when there is no attitude for a time, where the port gives NaN.
- [ ] Use `astropy.constants` instead of the hard-coded constants, such as `13842`, `9.58e7`, `1.04396848e-8`, `15.348852`, and those of `spp_swp_spc_ev2kms` and `spp_swp_spc_pmax_response`. ⚠️
- [ ] Decide whether to change or flag the fits that depend on rounding, such as those of peaks in a single window, whose thermal speed is not constrained, and some of which have a general flag of 0. ⚠️
- [ ] Decide which of the possible bugs in the original code, listed in [`README.md`](./README.md), to fix. ⚠️
- [ ] Compare with production L3i files for other dates, such as dates during the crosstalk transitions or with reconstructed ephemerides.
- [ ] Decide whether to process dates in parallel, as IDL does.
- [ ] Decide whether to port `spp_swp_spc_saltandpepper_filter`, which is only used with the `saltandpepper_filter` tag of `control`.
- [ ] Decide whether to port the release steps that follow L3: `spp_swp_spc_cleanup_low_versions`, `psp_swp_spc_validate_date`, and `spp_swp_spc_L3_ephem_patch`, which redoes the ephemeris of existing L3 files.
