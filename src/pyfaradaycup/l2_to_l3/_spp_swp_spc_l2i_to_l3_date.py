"""Port of ``spp_swp_spc_l2i_to_l3_date.pro``."""

from __future__ import annotations

__all__ = ["spp_swp_spc_l2i_to_l3_date"]

import datetime
import logging
from typing import TYPE_CHECKING, Any

from pyfaradaycup.l05_to_l1._spp_swp_spc_l05_to_l1 import _parse_date
from pyfaradaycup.l2_to_l3._spp_swp_spc_load_l2 import spp_swp_spc_load_l2
from pyfaradaycup.l2_to_l3._spp_swp_spc_write_l3_spci_cdf import (
    spp_swp_spc_write_l3_spci_cdf,
)

if TYPE_CHECKING:
    import os
    import pathlib
    from collections.abc import Iterable

logger = logging.getLogger(__name__)


def spp_swp_spc_l2i_to_l3_date(
    dates: datetime.date | str | Iterable[datetime.date | str],
    *,
    l2dir: str | os.PathLike[str],
    l3dir: str | os.PathLike[str],
    **control: Any,  # ruff:ignore[ANN401]
) -> list[pathlib.Path]:
    """
    Make the L3i file for each date from the L2i file.

    Parameters
    ----------
    dates : datetime.date, str, or `~collections.abc.Iterable` of datetime.date or str
        The dates, in UTC, as dates or ISO 8601 strings like
        ``"2026-08-03"``. Duplicates are removed and the dates are sorted,
        unlike in IDL.
    l2dir : path-like
        The top L2 directory, which has ``YYYY/MM/`` subdirectories.
    l3dir : path-like
        The top L3 directory, where ``YYYY/MM/`` subdirectories are made.
    **control
        Other arguments of ``spp_swp_spc_write_l3_spci_cdf``, which are the ``control`` structure or the keywords in IDL.

    Returns
    -------
    list of pathlib.Path
        The L3i files that were written, where IDL returns -1 if there are
        none.

    Raises
    ------
    ValueError
        If a date is not a valid date.

    Notes
    -----
    A date without an L2i file is skipped with a warning, where IDL skips
    it silently. IDL stops if it is given both a ``control`` structure and
    keywords, since it calls ``create_struc``, which does not exist.
    """
    if isinstance(dates, (str, datetime.date)):
        dates = [dates]
    l3files: list[pathlib.Path] = []
    for date in sorted({_parse_date(date) for date in dates}):
        dat = spp_swp_spc_load_l2(date, l2dir=l2dir)
        if dat is None:
            logger.warning("No L2i file in %s is for %s; skipping it", l2dir, date)
            continue
        l3files.append(spp_swp_spc_write_l3_spci_cdf(dat, l3dir=l3dir, **control))
    logger.info("Generated the following L3 files: %s", [str(f) for f in l3files])
    return l3files
