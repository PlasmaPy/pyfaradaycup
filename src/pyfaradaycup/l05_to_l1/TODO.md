# L0.5 to L1: to do

> [!NOTE]
> This file was generated with Claude.

- [ ] **Remove duplicate records based on the exact `CDF_TIME_TT2000` values of `Epoch`.**
  To mimic IDL, records are de-duplicated by comparing their times as float64 Julian days, which differ by about 40 µs near the present.
  Records that are less than about 40 µs apart are therefore treated as duplicates, and one of them is dropped.
  Comparing the int64 values of `Epoch` instead would only drop records with exactly the same time.
  `test_cdf_merge_to_daily_merges_near_duplicates` will need to be changed.
- [ ] **Check the conversion of times to dates and Julian days against IDL.**
  The documentation of `CDF_EPOCH_TOJULDAYS` does not say how it handles leap seconds, and `CDF_merge_to_daily` calls `CDF_EPOCH, /BREAKDOWN` on `CDF_TIME_TT2000` values without `/TT2000`.
  Compare `pyfaradaycup.utils.idl.cdf_epoch_tojuldays` and `pyfaradaycup.utils.idl.julday` with IDL for times near midnight and during the leap second at the end of 2016.
