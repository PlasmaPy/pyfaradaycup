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

## Checking the packets

Packets are found by searching an L0 file for the headers of supported APIDs, so a packet with a corrupted header is passed over.
To make such problems visible, `_check_packets` also steps through the file from one packet to the next, and logs these problems as warnings.
There is one warning for each kind of problem, with the number of packets and the position of the first, and each packet is logged at the `DEBUG` level.
The warnings do not change which packets are converted, so the CDF files are the same with or without them.

- **Invalid APIDs.**
  For instrument files, the valid APIDs (`_SWEAP_APIDS`) are those found in a sample of about 14,000 L0 files, because `sweap_tlm.blk` does not define all of the APIDs from the SWEM and SPAN.
  They are not from a specification, so an APID that is valid but rare could be missing.
  For spacecraft files, they are the APIDs in any of the files in `sc_hk_def/`.
- **Unexpected lengths.**
  An instrument packet should fill the SWEM wrapper packet that it is in, unless it is split among several of them.
  An SPC packet should also fit its layout in `sweap_tlm.blk`: a fixed length for housekeeping, or a whole number of measurements for science data, with any padding needed to reach a multiple of 4 bytes.
  A spacecraft packet should have the length in the definition file for its date, except that APID 0x256 has two known lengths, and in a PTP file it should match the PTP header.
  No packet should extend past the end of the file.
- **Invalid headers.**
  If there is no packet header where the previous packet ends, then the length of the previous packet may be wrong.
  Checking resumes at the next packet found by searching.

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
