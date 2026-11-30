# L2 to L3

This directory contains the code that converts Parker Solar Probe SPC L2i CDF files into L3i CDF files.
The L3i files, such as `spp_swp_spc_l3i_20260803_v00.cdf`, have the proton and alpha particle moments and fits for each spectrum in the L2i file of the same day, such as `spp_swp_spc_l2i_20260803_v00.cdf`, along with the ephemeris of the spacecraft and data quality flags.

In IDL, `spp_swp_spc_process_l3i_multithread_daterange` starts one IDL process for each date, which calls `spp_swp_spc_l2i_to_l3_date`.
That reads the L2i file with `spp_swp_spc_load_l2`, and `spp_swp_spc_write_l3_spci_cdf` analyzes each spectrum with `spp_swp_spc_get1rdf` and writes the L3i file.
The L3 step is commented out of `scripts/spp_swp_spc_soc_L0L2_processing_idlscript`; the release session scripts (`scripts/psp_swp_spc_vv_rel2*_session_script*`) run it by hand with `ew_timedep_correct=1`.

The `l2_to_l3` command line tool (`main.py`) makes the L3i file for each date, one after another.
Like the release scripts, it corrects the east–west flow angle for the time-dependent crosstalk by default (`--no-ew-timedep-correct` turns this off), while the Python functions have the IDL default of no correction.

```sh
l2_to_l3 \
    --l2dir=/path/to/L2 \
    --l3dir=/path/to/L3 \
    --moc-dir=/path/to/moc_data_products \
    --angle-table=/path/to/spp_swp_spc_calfiles_spc_uvphithetalookup_20190819.idl \
    -v 2026-08-03
```

The code is a port of IDL code, and keeps the names of the IDL routines where possible.
Routines that the L1 to L2 step also uses, such as `spp_swp_spc_get_effective_area` and `spp_swp_spc_crosstalk_correction_factor`, are ported in `pyfaradaycup.l1_to_l2` and imported from there.

| Python                                                                                                                                        | Original                                                                                        |
| --------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `_spp_swp_spc_load_l2.py`: `spp_swp_spc_load_l2`, `L2i`, `L2Variable`                                                                         | `spp_swp_spc_load_l2.pro`, and the structure from `read_myCDF`                                  |
| `_spp_swp_spc_l3i_flagnames.py`: `spp_swp_spc_l3i_flagnames`                                                                                  | `spp_swp_spc_l3i_flagnames.pro`                                                                 |
| `_spp_swp_spc_get_angle_table.py`: `spp_swp_spc_get_angle_table`, `AngleTable`                                                                | `spp_swp_spc_get_angle_table.pro`, and the `table` structure it restores                        |
| `_spp_swp_spc_splineinvert.py`: `spp_swp_spc_splineinvert`, `SplineInvert`, `SplineModel`                                                     | `spp_swp_spc_splineinvert.pro`, and its `coeffs` and `model` outputs                            |
| `_spp_swp_spc_zmoments.py`: `spp_swp_spc_zmoments`, `ZMoments`, `sign`                                                                        | `spp_swp_spc_zmoments.pro`, and `SIGN` from CDAWlib (`idllib/CDAWlib/sign.pro`)                 |
| `_spp_swp_spc_pmax_response.py`: `spp_swp_spc_pmax_response`, `PmaxResponse`, `spc_fluxfunction`, `spp_swp_spc_pmax_response_normal_curvefit` | the routines of the same names in `spp_swp_spc_pmax_response.pro`                               |
| `_spp_swp_spc_get_angles.py`: `spp_swp_spc_get_angles`, `Angles`                                                                              | the table lookup of `spp_swp_spc_get_angles.pro`                                                |
| `_spp_swp_spc_get1rdf.py`: `spp_swp_spc_get1rdf`, `Rdf`, `MomentEstimate`                                                                     | `spp_swp_spc_get1rdf.pro`, and the structures it returns                                        |
| `_spp_swp_spc_get_l3ephempars.py`: `spp_swp_spc_get_l3ephempars`                                                                              | `spp_swp_spc_get_l3ephempars.pro`                                                               |
| `_spp_swp_spc_load_ephemeris_standardset.py`: `spp_swp_spc_load_ephemeris_standardset`, `get_lte_kernels`, `Ephemeris`                        | `spp_swp_spc_load_ephemeris_standardset.pro`, and `get_lte_kernels` in the same file            |
| `_spp_swp_spc_write_l3_spci_cdf.py`: `spp_swp_spc_write_l3_spci_cdf`, `crosspn`                                                               | `spp_swp_spc_write_l3_spci_cdf.pro`, which also has `crosspn`                                   |
| `_spp_swp_spc_l2i_to_l3_date.py`: `spp_swp_spc_l2i_to_l3_date`                                                                                | `spp_swp_spc_l2i_to_l3_date.pro`                                                                |
| `main.py`: `l2_to_l3`                                                                                                                         | the release session scripts, for a list of dates                                                |
| `pyfaradaycup.l1_to_l2._spp_swp_spc_get_effective_area`: `spp_swp_spc_get_effective_area`                                                     | `spp_swp_spc_get_effective_area.pro`, now with the warm plasma and analytic approximation cases |
| `pyfaradaycup.l1_to_l2._spp_swp_spc_ev2kms`: `spp_swp_spc_ev2kms`                                                                             | `spp_swp_spc_ev2kms.pro`                                                                        |
| `pyfaradaycup.utils.idl`: `fitcurve`, `trisol`, `interpolate`                                                                                 | IDL's `CURVEFIT` (`idllib/curvefit.pro`), `TRISOL`, and `INTERPOLATE`                           |

`spp_swp_spc_process_l3i_multithread.pro`, which runs `spp_swp_spc_l2i_to_l3_date` for many dates in parallel, is not ported.

> [!NOTE]
> This file was generated with Claude.

## Similarities to the original code

- Each `.pro` file has a module of the same name with a leading underscore, and the routines have the names of the IDL routines.
- The routines call each other in the same way, from `spp_swp_spc_l2i_to_l3_date` to `spp_swp_spc_get1rdf` and the routines it calls.
- The algorithms, the hard-coded constants, the defaults, and the rules for choosing files are those of IDL, including the behaviors that look like bugs (see below), except where a difference is listed.
- The types of the arrays and the constants are those of IDL, since they affect the results.

## Reproducing the production file

The L3i file made in production for 2026-08-03 is reproduced, apart from spectra whose fits depend on rounding (see below), by giving the ephemerides that were used:

```sh
l2_to_l3 \
    --l2dir=/path/to/L2 \
    --l3dir=/path/to/L3 \
    --moc-dir=/path/to/moc_data_products \
    --spacecraft-ephemeris=/path/to/spp_nom_20180812_20300101_v044_PostV7_short.bsp \
    --planetary-ephemeris=/path/to/de430s.bsp \
    --angle-table=/path/to/spp_swp_spc_calfiles_spc_uvphithetalookup_20190819.idl \
    2026-08-03
```

Without `--spacecraft-ephemeris`, the predicted ephemeris that is last in order of file name is used if no reconstructed one covers the date.
Since new predictions arrive, the results of reprocessing a date can change.
`tests/l2_to_l3/test_l2_to_l3.py` makes this comparison if `PYFARADAYCUP_CALIBRATION_DIR` and `PYFARADAYCUP_MOC_DIR` are set.

## Inputs

- The L2i files, such as `spp_swp_spc_l2i_20260803_v00.cdf`.
- The L3 skeleton `psp_l3_spci_00000000_v08.cdf`, in the package data, which is the last `psp_l3_spci_000*.cdf` in `/psp/code/cdf_skeletons/`.
  Its variables and attributes are the same as in the L3i file made in production for 2026-08-03, apart from `Logical_file_id`, `Generation_date`, and the values of `DQF_flagnames` and `array32_index`, which are written with each file.
- The flow angle lookup table `spp_swp_spc_calfiles_spc_uvphithetalookup_20190819.idl`, the default in IDL.
  It is 138 MB, so it is not in the package data.
  Give its path with `--angle-table` (`uvphithetalookup_file` in Python), or set the `PYFARADAYCUP_CALIBRATION_DIR` environment variable to the directory that contains it.
  Tests that need it are skipped otherwise.
- The effective area table and the crosstalk coupling history, which are in the package data for the L1 to L2 step.
- SPICE kernels, in the `moc_data_products` directory that is given with `--moc-dir` (`moc_dir` in Python) or the `PYFARADAYCUP_MOC_DIR` environment variable, for the ephemeris.
  The small text kernels that IDL has in `code_path + 'spice_kernels/'` (`heliospheric.tf`, `pck00010.tpc`, and `spp_vDRAFT_20180830.tf`), the leap second kernel, and the spacecraft clock kernel are in the package data.
  The others, such as the SPKs and the attitude kernels, are too large for it.

## Differences from the original code

### Reading the L2i file (`spp_swp_spc_load_l2`)

- The L2 directory is an argument, rather than the `l2_path` of the `spp_swp_spc_paths` COMMON block or of the `control` structure.
- Only a single date is supported, rather than a date, an array of dates, or file names.
  The L3 step only uses a single date.
- `None` is returned when there is no L2i file, rather than `-1`.
- Only the values (`.dat`) and fill values (`.fillval`) of the variables are kept, with lower-case names, since these are all that the L3 step uses.
  The values are the raw values, so times are `CDF_TIME_TT2000` integers, as in IDL.
- The `nan` keyword, which the L3 step does not use, is not ported.

Like IDL, the last `l2dir/YYYY/MM/*_l2i_*YYYYMMDD*.cdf` file is read, which is the highest version.
The pattern does not match the `l2ifa`, `l2ifs`, or `l2ical` files, but it would match a release file such as `psp_swp_spc_l2i_20260803_v02.cdf`, which sorts before `spp_swp_spc_l2i_20260803_v00.cdf`.

### Names of the data quality flags (`spp_swp_spc_l3i_flagnames`)

- More than 32 names raise `ValueError`, where IDL stops with a subscript error.
- The `version` keyword, which IDL ignores, is not ported.

### Flow angle lookup table (`spp_swp_spc_get_angle_table`)

- The arrays are transposed from the order that `scipy.io.readsav` gives, so that they have IDL's order of dimensions, and `u[i, j, m]` here is `table.u[i, j, m]` in IDL.
  `phi` varies along the first dimension and `theta` along the second; `u` and `v` have a third dimension for the Mach number.
- The default file is in the directory given by `PYFARADAYCUP_CALIBRATION_DIR`, rather than `code_path + 'calibration/'`.

### Flux function (`spp_swp_spc_splineinvert`)

- The results are a dataclass with the flux function at the windows (which IDL returns) and the `coeffs` and `model` outputs of IDL.
- Fewer than 3 distinct voltages raise `ValueError`, where IDL stops with a subscript error.

Behaviors of IDL that are reproduced, and could be changed later:

- A scalar current (as `spp_swp_spc_get1rdf` passes for the noise levels) is used for every window, because IDL clips the subscripts of a scalar.
  The flux function returned for it is the value of the last window.
- The 1 V model starts at `fix(min(volt))`, below the first window if its voltage is not an integer, and has `floor(max(volt) - min(volt))` points, so it can end before the last window.
  A point below the first window gets the value of the last segment, extrapolated, since IDL adds `9999999` to `V - x` for the windows above `V` and then takes the minimum.
- The spline is double precision, and the coefficients and the model are single precision.

The curvature term of the response is `P'' * dV^2 / 32`, which the IDL code computes as `dV^2 * b / 16` with the quadratic coefficient `b = P'' / 2` of the spline.
This is what expanding the first Fourier amplitude of the current under sinusoidal modulation gives, and it agrees with the series of `spp_swp_spc_pmax_response` (see its tests).
The header of `spp_swp_spc_splineinvert.pro` writes the term as `(1/16) * (P") * dvolt^2`, which is right only if `P"` means `b`.

### Moments (`spp_swp_spc_zmoments`)

- The results are a dataclass with the moments (which IDL returns) and the `SIGMA`, `SKEWNESS`, and `KURTOSIS` outputs of IDL.

Behaviors of IDL that are reproduced:

- The sums leave out NaNs, except the two for the uncertainty of the fourth moment.
- The spacing of the grid has the type of the grid, so it is single precision for the 1 V model.
- The exponent `1./3.` of the third moment is single precision.

### Response to a Maxwellian (`spp_swp_spc_pmax_response`)

- `spp_swp_spc_pmax_response` returns a dataclass with the current and the terms `I0` to `I3`, rather than setting arguments.
- `spp_swp_spc_pmax_response_normal_curvefit` returns the current, for `fitcurve` with `noderivative=True`, rather than setting `f`.
  Its `x` has shape `(n, 2)`, so that `x[:, 0]` is the lower voltages, as `x[*, 0]` is in IDL.
- The other procedures in `spp_swp_spc_pmax_response.pro`, such as `spp_swp_spc_pdoublemax_response` and the other `*_curvefit` procedures, are not ported, since the L2 to L3 step does not use them.
- The unused variables of `spp_swp_spc_pmax_response`, such as the Mach numbers `um` and `vm`, are not ported.

Behaviors of IDL that are reproduced:

- The single precision literals `sqrt(2.)`, `1./192.`, `1./9216.`, and the default area `131.78035` mm².
- The hard-coded `e / m_p` of 9.58e7 C/kg, which is larger than that of CODATA 2018 by 1.2 parts in 10⁴, and `e (e / m_p)` of 15.348852 pC C/kg.
- An area, charge, or mass of 0 is taken as the default, since IDL uses `keyword_set`.

The series agrees with the first Fourier amplitude of the collected current with sinusoidal modulation, computed without expanding, to 6e-8 of the peak current for windows 10% wide, and the flux function integrates to the charge flux `e n u`.

### Flow angles (`spp_swp_spc_get_angles`)

- The table is an argument, read once with `spp_swp_spc_get_angle_table`, rather than a pointer or a file.
- An `IndexError` is raised where IDL stops with a subscript error, when the closest cell is on the upper edge of the table.
  On the lower edge, a subscript of -1 is the last element in both NumPy and IDL 8 or later.
  Neither happens with the default table, whose ratios are NaN beyond about 50°.
- If every residual is NaN, as for NaN ratios, the angles are NaN; what IDL returns then is not documented.
- The cold linear approximation, currents instead of ratios, and the time-dependent crosstalk correction with `epoch` are not ported, since the L2 to L3 step does not use them.

Behaviors of IDL that are reproduced:

- The slice of the table at or below the Mach number is used (`value_locate`), not the nearest one, despite the comment in IDL.
  Below the first slice, or for a Mach number that is not finite, the angles are NaN.
- Cells beyond the 80° field of view are excluded by adding NaN to their residuals, and of equal residuals, the first in IDL's order of elements is used.
- The off table flag compares the ratios with the range of the slice, skipping NaNs.

At Mach 100 and small angles, the table agrees with the cold linear approximation `theta = u / 0.035` degrees of the L1 to L2 step to 1%.

### Effective area (`spp_swp_spc_get_effective_area`)

The port in `pyfaradaycup.l1_to_l2` now has the warm plasma case (with `machnum`) and the analytic approximation (with `approx`), and the `units` of the angles, which IDL takes from structures, with plain arrays in degrees.
The cold plasma limit, which the L1 to L2 step uses, is unchanged.

Behaviors of IDL that are reproduced:

- The analytic approximation uses `ac = 24.35`, since IDL overwrites `ac = 24.35 * rad`, so for angles in radians the area is `A0 * (1 - 1.17 * alpha)`, and the 45° limit is 45 radians.
  `spp_swp_spc_get1rdf` only uses it at normal incidence, where it is `A0` = 131.783 mm².
- In the warm plasma case, the subscript of the Mach number is limited to the largest Mach number (100) rather than to the last subscript, and a NaN angle gives the area in the first row of the table, rather than NaN.
  The densities of the production L3i file show this, for the spectra without a flow angle.
  It implies that NaN stays NaN in `alpha_targ/!dtor < 90.`, unlike in other uses of `<` and `>`, and that `INTERPOLATE` takes a NaN subscript as 0.
  That a NaN Mach number does the same is an assumption.
- The arithmetic has the precision of the angles, with correctly rounded single precision `tan`, `sqrt`, and `atan`.

### Analysis of a spectrum (`spp_swp_spc_get1rdf`)

- The result is a dataclass, or `None` where IDL returns -1.
  IDL catches every error with `CATCH`; here, only `IndexError` and `ValueError` give `None`.
- The plots, `vdf0`, `vdf1`, `nofit`, `rezero`, `hold`, and `step` are not ported, and neither is estimator 0.5 (a second, separated peak), whose results IDL does not use.
- If the curvature matrix of a fit is exactly singular, the step is rejected and the fit fails, since `fitcurve` takes its inverse as NaN.
  IDL's `INVERT` returns a result that is not valid.
  Whether this happens depends on rounding, and so on the version of NumPy.

Behaviors of IDL that are reproduced:

- The uncertainty of `theta` is made from that of `phi` (see the possible bugs).
- The moments use an area of 137.260 mm², and the fits 131.78035 mm².
- The density of the alpha particles is not corrected for the effective area, and the peak current that its flags use is that of the first guess.
- The uncertainty of the total density includes that of a second population that was rejected.
- NaN angles are left out of the weighted averages, but their weights are not, so a spectrum without a flow angle has angles of 0.
- Arrays of subscripts are clipped, and a subscript of -1 is the last element.
- The uncertainties of the estimates are single precision.

Compared with the L3i file made in production for 2026-08-03, with `ew_timedep_correct`, the 20190819 angle table, and version 0 of the effective area table:

- The same 53 of the 1627 spectra are not analyzed, and the thermal speeds and speeds from the moments of the other 1574 are the same to the last bit.
- The results of the fits are the same to 1e-5 for every spectrum whose own result changes by less than 1e-5 when the first guess changes by a few parts in 10⁹ (1340 to 1512 of the 1574 spectra, depending on the variable).
  The median difference is about 1e-7.
- The other spectra depend on rounding.
  About 40 have a density, thermal speed, or speed that differs by more than 1e-4, and some of them differ greatly.
  In many, the peak is in a single window, so that the curvature matrix is singular; in others, the fit does not converge, or stops when chi-squared decreases by just under or over 1e-3.
  The flags that differ, in 5 spectra, also change with the first guess.
- The same holds for the fit of the second population and the uncertainties: the values that are stable in this sense agree to 2.2e-5, and those that differ by more than 1e-4, or are fill in only one of the files, are not stable.
  The uncertainties are less stable than the parameters, so only 535 of 1205 values of `np_fit_uncertainty` are stable to 1e-5.

The other choices do not match: without `ew_timedep_correct`, no east–west velocity component agrees to 1e-4, with the 20200417 table, only one spectrum's density and east–west component do, and with version 1 of the effective areas, no density does.

### Ephemeris (`spp_swp_spc_get_l3ephempars`, `spp_swp_spc_load_ephemeris_standardset`)

- The directories are arguments, and the SPKs can be given, so that an older one can be used.
- The results are a dataclass with the spectra along the first axis.
- The leap second and spacecraft clock kernels are those of the package data if `moc_dir` has none.
- New cache files are `.npz` files, since SciPy cannot write IDL save files.
  The `.idl` cache files of IDL can be read, but this has not been tested with an actual file.
- A cache file is used only if every time is the same, rather than if the sum of the differences is 0.
- With no reconstructed ephemeris, the predicted one is used, where IDL stops.
- In `get_lte_kernels`, limits that are reversed are swapped, where IDL sets both to the lower one.
- Without an attitude for a time, `cmat_full` is NaN, so that the velocities in RTN will be fill, and a warning is logged.
  IDL does not check `found`.
- Afterward, only the kernels that were loaded are unloaded, while IDL clears every kernel.
- The unused keywords `HG_frame_name`, `unload`, and `corr`, and the `predicts` keyword of `spp_swp_spc_load_ephemeris_standardset`, are not ported.

Behaviors of IDL that are reproduced:

- The time given to SPICE is `1e-9 * TT2000`, which takes TT as TDB.
- The predicted ephemeris is the last in order of file name, and only the last reconstructed ephemeris is considered.
- An error from SPICE, such as for a fill value, stops the day.

With the kernels that production used for 2026-08-03 (`spp_nom_20180812_20300101_v044_PostV7_short.bsp`, rather than the newer `v45` that would now be chosen, and `de430s.bsp` for `de430.bsp`), `sc_pos_HCI`, `sc_vel_HCI`, `carr_longitude`, and `carr_latitude` are the same as in the production L3i file.
The velocities in RTN from its velocities in the spacecraft frame, `C.T @ v + vsc_RTN`, agree to 1.1e-4 km/s, with the rounding of the latter to single precision.

### Writing the L3i file (`spp_swp_spc_write_l3_spci_cdf`, `spp_swp_spc_l2i_to_l3_date`)

- The tags of the `control` structure are arguments, and so are the directories.
- `saltandpepper_filter`, the `version`, `show`, and `step` keywords, and `areafile`, which IDL does not use, are not ported.
- The `Calibrations_used` global attribute lists the files that were used, where IDL keeps the list of the skeleton.
  These are the calibration files that L1 to L2 uses by default (the L2i file does not say which were used), the angle and effective area tables, the crosstalk history if a correction with it is made, and the ephemerides (SPKs).
  The names are in the style of the skeleton, such as `psp_swp_spc_calfiles_effectiveAreaTable_v0`.
  The ephemerides are not known, and so not listed, if they are from a cache file from IDL.
- The output directories are made with their parents.
- The file is written at a temporary path and then renamed, so that a file that exists is complete.
- A date without an L2i file is skipped with a warning.
- Without an attitude, the velocities in RTN are fill, since the rotation is NaN.
- The tool writes a log file for each date, and an error for one date does not stop the next one.

Behaviors of IDL that are reproduced:

- Spectra are analyzed if more than 8 windows are valid and their voltages span more than 100 V, and the variables of the others are fill values.
- `vp_moment_RTN_deltalow` is made from the `deltahigh` of the spacecraft frame (see the possible bugs).
- The alpha particles have the velocity of the protons, and a density uncertainty of half the density.
- `array32_index` and `general_flag` are always fill values.
- The date is that of the median time, whose Julian days are subscripted with the subscripts of the valid times twice.

The L3i file for 2026-08-03 is compared with the one made in production.
The times, ephemeris, labels, flag names, attributes (except `Generation_date` and `Calibrations_used`), and thermal speeds from the moments (with their uncertainties) are the same.
The velocities from the moments are the same for all but one spectrum, whose Mach number is near that of a slice of the angle table.
The other variables agree as described for `spp_swp_spc_get1rdf`.

The whole file is not the same, since nearly every spectrum has a value from a fit that differs in the last digits (Linux, NumPy 2.5.4):

- 42 of the 82 variables are identical, including 12 of the 52 that vary with time.
- 86% of the values of the 51 variables that vary with time other than `Epoch` are identical, counting fill values.
- Of the 1574 spectra that are analyzed, 5 have every variable identical, 1064 have every variable within 1e-5, 1401 within 1e-4, and 1479 within 1e-3.

The comparison in the tests therefore has tolerances, and passing it does not mean that the files are the same.
For most variables, 85% of the values that are not fill in either file need to agree to 1e-4, and up to 8 spectra can have different flags, or a variable that is fill in only one of the files.

### Speed (`spp_swp_spc_ev2kms`)

`spp_swp_spc_write_l3_spci_cdf` calls this in IDL but does not use the speeds, so the port of it does not call it.
The elementary charge (1.6021892e-19 C) and proton mass (1.67262178e-27 kg) hard-coded in IDL are used.
They differ from CODATA 2018 by 8 parts in 10⁶ and 9 parts in 10⁸, so the speeds are larger by 4 parts in 10⁶.

### Types

IDL gives a double precision result when a double precision literal, such as `1d-6`, is combined with a single precision array, while NumPy gives a single precision result for a Python number such as `1e-6`.
Where this matters, the array is cast to double precision, as in the distribution functions of `spp_swp_spc_get1rdf`.
Single precision literals of IDL that are combined with double precision values, such as `sqrt(2.)`, are rounded to single precision and then converted to Python numbers.

## Possible bugs in the original code

These were found by reading the IDL code and porting it, and are described in more detail in `CLAUDE.md` of the snapshot of the IDL code.
Unless a difference is listed above, they are reproduced.

- `spp_swp_spc_l2i_to_l3_date` calls `create_struc`, which does not exist (`create_struct` is meant), when it is given both `control` and other keywords.

- `spp_swp_spc_crosstalk_correction_factor` uses `cb` twice and not `db` in the north–south factor, which the L3 step applies only with `ns_timedep_correct` (#160).

- In `spp_swp_spc_get1rdf`, `dtheta` uses `kp` instead of `kt`, and `sigma_theta` uses `dphi` instead of `dtheta`.

- In `spp_swp_spc_write_l3_spci_cdf`, `vp_moment_RTN_deltalow` is computed from `deltahigh`.
  `vp_moment_SC_deltahigh` is from the lowest speed and `deltalow` from the highest, unlike those of the density and thermal speed, but this is right for the Z component, which is minus the speed.

- The densities from the moments are normalized with an area of 137.260 mm², and those from the fits with 131.78035 mm², and the fits are corrected with the ratio to the 131.783 mm² of the analytic approximation of `spp_swp_spc_get_effective_area`, whose comment says that 137.260 mm² is the revised area.

- `spp_swp_spc_get_l3ephempars` reuses a cache file when the sum of the differences of the times is 0, rather than when every time is the same.

- The time is converted for SPICE with `et = 1e-9 * TT2000`, which treats TT as TDB (an error of up to about 1.7 ms).

- In `get_lte_kernels`, the predicted ephemeris is the last in order of file name, and so the one with the latest end date and not necessarily the latest version.

- In `get_lte_kernels`, the swap for reversed limits sets `jdmax = jdmin`.

- The output directories are made with `mkdir`, without `-p`.

- In the analytic approximation of `spp_swp_spc_get_effective_area`, `ac = 24.35 * rad` is overwritten with `ac = 24.35`, so the first term of the approximation never applies for angles in radians.

- The `Calibrations_used` global attribute of the skeleton, and so of the files made in production, is out of date.
  It lists `sensorgainoffsets_20190618_v02`, `uvphithetalookup_20200417`, and `effectiveAreaTable_v1`, while `sensorgainoffsets_20211124_v00`, `uvphithetalookup_20190819`, and `effectiveAreaTable_v0` were used for 2026-08-03.
  It also lists `dVthermalcorrection_20181217_v00`, which is not used, and not the sensor gains or the crosstalk history.

## To do

Items marked with ⚠️ would change the numerical results, so the L3i files would no longer match the ones made in production exactly.

- [ ] Compare with an ephemeris cache file made by IDL, such as `spp_swp_spc_l3ephem_20260803.idl`, to check how the dimensions of `cmat_full` are read from it.
- [ ] Find out what IDL gives for `cmat_full` when there is no attitude for a time, where the port gives NaN.
- [ ] Use `astropy.constants` instead of the hard-coded constants, such as `13842`, `9.58e7`, `1.04396848e-8`, `15.348852`, and those of `spp_swp_spc_ev2kms` and `spp_swp_spc_pmax_response`. ⚠️
- [ ] Decide whether to change or flag the fits that depend on rounding, such as those of peaks in a single window, whose thermal speed is not constrained, and some of which have a general flag of 0. ⚠️
- [ ] Decide which of the possible bugs to fix. ⚠️
- [ ] Compare with production L3i files for other dates, such as dates during the crosstalk transitions or with reconstructed ephemerides.
- [ ] Decide whether to process dates in parallel, as IDL does.
- [ ] Decide whether to port `spp_swp_spc_saltandpepper_filter`, which is only used with the `saltandpepper_filter` tag of `control`.
- [ ] Decide whether to port the release steps that follow L3: `spp_swp_spc_cleanup_low_versions`, `psp_swp_spc_validate_date`, and `spp_swp_spc_L3_ephem_patch`, which redoes the ephemeris of existing L3 files.
