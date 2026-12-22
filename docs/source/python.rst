.. _python:

=================================
Converting L0 files from Python
=================================

The :ref:`l0_to_l05 <cli>` command line tool calls
:func:`~pyfaradaycup.decommutator.l0_to_l05`, which can also be called
directly. Calling it from Python is better suited to a pipeline such as
Dagster than running the command line tool in a subprocess, since the
pipeline can then capture exceptions, log messages, and the result.

.. code-block:: python

   from pyfaradaycup.decommutator import l0_to_l05

   result = l0_to_l05("/path/to/0523462910_4_EA", l05dir="/path/to/l05dir")

This writes one L0.5 CDF file for each APID in the L0 file, and returns
a :class:`~pyfaradaycup.decommutator.DecommutationResult` with the CDF
files that were written, the APIDs that could not be converted, and the
inputs and software versions that were used. Every argument other than
the L0 file must be given by keyword.

Handling failures
=================

An APID that cannot be converted, for example because its CDF skeleton
is missing, does not stop the other APIDs from being converted. By
default, the reason is recorded in
:attr:`~pyfaradaycup.decommutator.DecommutationResult.failures` and no
exception is raised, so a caller that ignores the result can mistake a
partial conversion for a successful one. To raise a
:class:`~pyfaradaycup.decommutator.DecommutationError` instead, either
pass ``raise_on_failure=True``, or call
:meth:`~pyfaradaycup.decommutator.DecommutationResult.raise_for_failures`
on the result:

.. code-block:: python

   result = l0_to_l05(l0file, l05dir=l05dir, raise_on_failure=True)

The exception has the result in its ``result`` attribute, so the CDF
files that were written can still be found.

If the L0 file has no packets for any supported APID, which usually
means that it is empty, corrupted, or not an L0 file, a
:class:`~pyfaradaycup.decommutator.NoPacketsError` is raised and no CDF
files are written, whatever the value of ``raise_on_failure``. The
``l0_to_l05`` command line tool exits with code 65 in this case,
rather than 1.

Checking an L0 file for problems
================================

:func:`~pyfaradaycup.decommutator.validate_l0` looks for invalid packets
and corrupted regions in an L0 file, without converting it:

.. code-block:: python

   from pyfaradaycup.decommutator import validate_l0

   result = validate_l0("/path/to/0523462910_4_EA")
   for finding in result.findings:
       print(finding.code, finding.severity, finding.description, finding.message)

Each :class:`~pyfaradaycup.decommutator.Finding` has a code for the kind
of problem, its severity, and its position in the file. For a region
that cannot be decoded, it also has the mission elapsed times of the
packets before and after the region.
:attr:`~pyfaradaycup.decommutator.ValidationResult.has_errors` is `True`
if data were lost or cannot be decoded, rather than only being
unexpected. The :ref:`validate_l0 <cli>` command line tool prints the same
results.

:func:`~pyfaradaycup.decommutator.l0_to_l05` does the same checks, logs a
warning for each kind of problem, and has the problems in
:attr:`~pyfaradaycup.decommutator.DecommutationResult.findings`. They do
not stop the L0 file from being converted.

Using Dagster
=============

This asset converts one L0 file for each partition, fails if any APID
could not be converted, and records the result as metadata of the
materialization:

.. code-block:: python

   import dagster

   from pyfaradaycup.decommutator import l0_to_l05

   l0_files = dagster.DynamicPartitionsDefinition(name="l0_files")


   @dagster.asset(partitions_def=l0_files)
   def l05_cdf_files(
       context: dagster.AssetExecutionContext,
   ) -> dagster.MaterializeResult:
       result = l0_to_l05(
           context.partition_key,
           l05dir="/path/to/l05dir",
           overwrite=True,
           raise_on_failure=True,
       )
       return dagster.MaterializeResult(metadata=result.to_metadata())

Here the partition key is the path of the L0 file. ``overwrite=True``
lets a retry replace CDF files written by an earlier attempt, which would
otherwise raise a `FileExistsError`.

:meth:`~pyfaradaycup.decommutator.DecommutationResult.to_metadata`
returns the result with paths and APIDs converted to strings, so that it
can be serialized as JSON.

To show log messages from the conversion in the Dagster event log, see
:ref:`logging-dagster`.

Converting L0.5 files into L1 files from Python
===============================================

The :ref:`l05_to_l1 <cli>` command line tool calls
:func:`~pyfaradaycup.l05_to_l1.spp_swp_spc_l05_to_l1_date` for each
date, which can also be called directly:

.. code-block:: python

   from pyfaradaycup.l05_to_l1 import spp_swp_spc_l05_to_l1_date

   l1files = spp_swp_spc_l05_to_l1_date(
       "2026-08-03", l05dir="/path/to/L05", l1dir="/path/to/L1"
   )

This merges the records on that date from every L0.5 file in
``/path/to/L05`` into one L1 file for each APID, and returns the paths
of the L1 files. If no L0.5 files have data for the date,
:class:`~pyfaradaycup.l05_to_l1.NoL05DataError` is raised, and the
``l05_to_l1`` command line tool exits with code 65.

The names of the functions are the same as in the IDL code that they
were ported from, and
:func:`~pyfaradaycup.l05_to_l1.cdf_merge_to_daily` can merge any CDF
files with a ``CDF_TIME_TT2000`` variable named ``Epoch``.

Converting L2i files into L3i files from Python
===============================================

The :ref:`l2_to_l3 <cli>` command line tool calls
:func:`~pyfaradaycup.l2_to_l3.spp_swp_spc_l2i_to_l3_date` for each date,
which can also be called directly:

.. code-block:: python

   from pyfaradaycup.l2_to_l3 import spp_swp_spc_l2i_to_l3_date

   l3files = spp_swp_spc_l2i_to_l3_date(
       "2026-08-03",
       l2dir="/path/to/L2",
       l3dir="/path/to/L3",
       moc_dir="/path/to/moc_data_products",
       uvphithetalookup_file="/path/to/lookup_table.idl",
       ew_timedep_correct=True,
   )

This writes a new version of the L3i file, and returns the paths of the
L3i files. A date without an L2i file is skipped. The SPICE kernels and
the flow angle lookup table are too large to be distributed with
pyfaradaycup. Their locations can also be given with the
``PYFARADAYCUP_MOC_DIR`` environment variable, which is the
``moc_data_products`` directory, and the ``PYFARADAYCUP_CALIBRATION_DIR``
environment variable, which is the directory that has the table.

Unlike the command line tool, the function does not correct for the
time-dependent crosstalk unless ``ew_timedep_correct`` is given, as in
the IDL code.
