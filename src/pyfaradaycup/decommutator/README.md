# Decommutator

This directory contains the code that converts Parker Solar Probe SPC L0 files into L0.5 CDF files.
For historical reasons, the output files are named `*_L1.cdf`.

- `main.py` defines the `l0_to_l05` command line tool.
- `_l0_to_l05.py` defines the `l0_to_l05` function, which does the conversion for one L0 file.
- `ccsds_reader.py` reads the CCSDS packets from an L0 file.

The remaining tasks are in [`TODO.md`](./TODO.md).

> [!NOTE]
> This file was generated with Claude.

## Calling it from Python

A Dagster asset should call `pyfaradaycup.decommutator.l0_to_l05` rather than the `l0_to_l05` command line tool (`pyfaradaycup.decommutator.main.l0_to_l05`), which ends the Python process when it finishes.
`docs/source/python.rst` has an example asset.

- The command line tool is a thin wrapper, and the checks that matter are in the function.
  Keep it that way when adding options.
- If an APID cannot be converted, such as when `Epoch` cannot be calculated for housekeeping packets because they have no known MET field, no CDF is written for it, and the reason is recorded in `failures` of the `DecommutationResult`.
- `DecommutationResult.to_metadata` returns the result in a form that can be used as the metadata of an asset materialization.
- `tests/decommutator/test_dagster.py` converts an L0 file in an asset, and runs only in `nox -s dagster_with_coverage`.

## SPICE kernels

The SPICE kernels are loaded after an L0 file is read, and only if it has packets, because many L0 files have none and loading the kernels takes longer than the rest of their conversion.
A kernel that cannot be found is still reported before the L0 file is read.

The `l0_to_l05` function unloads the kernels that it loaded.
When the command line tool converts a directory, they are instead loaded once and unloaded after the last L0 file, with `_share_kernels`.

## Writing the CDF files

Each CDF is written at a hidden temporary path in the same directory, like `.0523462910_4_EA_APID352_L1.<random>.tmp.cdf`, and renamed when it is complete.
An existing CDF is replaced only by a complete one, so it is kept if writing the new one fails.
A run that is killed while writing a CDF can still leave a temporary file behind, but never an incomplete file with the final name.

## Converting spacecraft clock times

`_secsubsec2scet` converts the clock times of packets to ephemeris times (TDB), in nanoseconds past J2000, with the PSP clock kernel.
The subseconds (in units of 1/65536 s in SWEAP packets, and 1/256 s in spacecraft packets) are truncated to the 1/50000 s ticks of the clock kernel, as in the original code, so a time can be early by up to 20 µs.
`tests/decommutator/test_secsubsec2scet.py` compares the times with records in the clock kernel.
