# Spacecraft housekeeping Level 0 data

`hsk_spp_2026215_01.ptp.gz` is a small part of the spacecraft housekeeping file with the same name in `moc_data_products/level_zero_telemetry/2026/215/` of the data pipeline.

Each record of a PTP file is a 2-byte record length, the rest of a 17-byte PTP header, and a CCSDS packet.
The file holds the first 3 records of each of APIDs 0x081, 0x07B, 0x254, 0x256, 0x257, and 0x262, and the first 3 records of other APIDs, in their original order.
It was compressed with `gzip.GzipFile(..., mtime=0)` so that it can be made again byte for byte.

The L0.5 CDF files made from it with `l0_to_l05(..., spacecraft=True, ptp=True, gzip=True)` are in `data/sc_hsk/L05/`.
The packets decoded from this file by `_read_file_sc` match those decoded by `read_file_sc` in the original `ccsds_reader_pipeline.py`.
