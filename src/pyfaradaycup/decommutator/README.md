# Decommutator

This directory contains the code that converts Parker Solar Probe SPC L0 files into L0.5 CDF files.
For historical reasons, the output files are named `*_L1.cdf`.

- `main.py` defines the `l0_to_l05` command line tool.
- `_l0_to_l05.py` defines the `l0_to_l05` function, which does the conversion for one L0 file.
- `ccsds_reader.py` reads the CCSDS packets from an L0 file.
- `validate_main.py` defines the `validate_l0` command line tool.
- `_validation.py` defines the `validate_l0` function, which finds invalid packets and corrupted regions in an L0 file.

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
To make such problems visible, `validate_l0` in `_validation.py` steps through the file from one packet to the next.
It returns a `ValidationResult` with a `Finding` for each problem.
The `validate_l0` command line tool prints the findings as text or JSON, with the times of the packets before and after each problem, so that the data can be requested again.
For problems with single packets, the text output has one time range for each kind of problem and APID unless `-v` is given.
The times are from the outer packets, so for SWEAP instrument files they are when the wrapper packets were made, which can be long after the instrument packets inside of them.
There are no times for F001, F002, F003, and F007.
`l0_to_l05` also calls it, logs one warning for each kind of error or warning, and has the findings in its result.
The findings do not change which packets are converted, so the CDF files are the same with or without them.

### Codes

A code must never be reused for something else, since scripts may depend on it.

| Code | Severity | Meaning                                                                            |
| ---- | -------- | ---------------------------------------------------------------------------------- |
| F001 | error    | The file cannot be read or decompressed.                                           |
| F002 | warning  | The file is empty.                                                                 |
| F003 | error    | No packets were recognized.                                                        |
| F004 | error    | The file ends inside a packet.                                                     |
| F005 | error    | A region is filled with zeros.                                                     |
| F006 | error    | Another region cannot be decoded, usually because the length in a header is wrong. |
| F007 | info     | The time in the filename is more than 10 s from that of the first packet.          |
| H101 | error    | The CCSDS version is not 0.                                                        |
| H102 | error    | The packet type is not telemetry.                                                  |
| H103 | error    | The secondary header flag is not set.                                              |
| H104 | warning  | Part of a packet that was split among wrapper packets is missing.                  |
| H110 | error    | A packet header is corrupted, with more than one invalid field.                    |
| A201 | error    | The APID is unknown.                                                               |
| A202 | warning  | The APID is from another kind of L0 file (instrument or spacecraft).               |
| L301 | error    | The packet is too short for its headers.                                           |
| L302 | warning  | The length does not match the SWEM wrapper packet.                                 |
| L303 | error    | The length does not match the PTP header.                                          |
| L304 | warning  | The length does not fit the packet definition.                                     |
| S401 | info     | There is a gap in the sequence counts for an APID.                                 |
| S402 | warning  | The sequence count is the same as for the previous packet with this APID.          |
| S403 | info     | The sequence count is lower than for the previous packet with this APID.           |
| T501 | warning  | The time is before launch or in the future.                                        |
| T502 | info     | The time is earlier than for the previous packet with this APID.                   |
| T503 | warning  | The wrapper packet is earlier than the packet inside of it.                        |
| C601 | warning  | The IT+ST of an SPC science packet is not a power of 2.                            |

### Choosing the cause

One fault often causes several problems, so only the most likely cause is reported, and the codes of the others are in `symptoms`.
When there is no valid header where the previous packet ends:

1. If there are 16 zeros (or only zeros up to the end of the file), it is F005, which includes any zeros at the end of the previous packet.
1. If the packet extends past the end of the file and no packets come after it, it is F004.
1. If the length of the previous packet is probably wrong, it is F006.
   This is when its length has a problem, or when there is a packet before the position where it should end.
1. Otherwise, it is H110.

Checking resumes at the next expected header that is followed by at least two more packets or the end of the file.

### What is expected

- **APIDs.**
  For instrument files, the known APIDs (`_SWEAP_APIDS`) are those found in a sample of about 14,000 L0 files, because `sweap_tlm.blk` does not define all of the APIDs from the SWEM and SPAN.
  They are not from a specification, so an APID that is valid but rare could be missing.
  For spacecraft files, they are the APIDs in any of the files in `sc_hk_def/`.

- **Lengths.**
  An instrument packet should fill the SWEM wrapper packet that it is in, unless it is split among several of them.
  An SPC packet should also fit its layout in `sweap_tlm.blk`: a fixed length for housekeeping, or a whole number of measurements for science data, with any padding needed to reach a multiple of 4 bytes.
  A spacecraft packet should have the length in the definition file for its date, except that APID 0x256 has two known lengths, and in a PTP file it should match the PTP header.

- **Sequence counts and times.**
  Each packet is compared with the previous one with the same APID, starting again after a region that cannot be decoded.
  In the archive, gaps in the sequence counts are common, so they do not mean that a file is corrupted.
  A time of 0 or 0xFFFFFFFF is ignored, since it seems to be from before the clock was set.
  Repeated counts of 0 are ignored too, since they seem to be from after a restart.
  A wrapper packet is often made 10 to 30 s after the packet inside of it, or months after it for stored data, but not before it.

- **Integration and settling times.**
  The sum of the integration time (IT) and settling time (ST) of an SPC science packet should be a power of 2.
  Otherwise, the FPGA should have ignored the commanded values and used its defaults (IT=6, ST=2), so the values in the packet are not the ones that were used.
  This is only checked for packets with a valid header and length.

### Comparison with the archive

- The four instrument files from 2024 that were marked as corrupted in the archive each have one or two blocks of zeros, with good data after them.
  Each block gives one F005, and the replacements for these files have no problems.
- A random sample of 1,000 instrument files had no errors.
  There were 41 files with L302, 34 with F002, 16 with S402, and 15 with L304.
- L302 and L304 are warnings because in these files every wrapper packet is still where it should be, so the file itself does not seem to be corrupted.
  In the files looked at more closely, L302 was for SPAN packets from 2019, and L304 was for SPC packets with APID 0x351 that had lengths typical of 0x353, or the reverse.
- A random sample of 1,744 instrument files, with about 5.9 million SPC science packets, had no C601.

### Why ccsdspy is not used

`ccsdspy.utils.validate` in `ccsdspy` 2.1.0 checks for unknown APIDs, truncated files, and missing sequence counts.
However, it cannot resume after an invalid packet, and it does not give the positions of problems, read PTP headers, or look inside of SWEM wrapper packets.
It is only used in the tests, to check that the packets found in good files are the same.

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
