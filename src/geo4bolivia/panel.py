"""Working with panels: the change of each unit between two periods, and monthly panels as annual ones."""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from . import _time

_KEYS = ("geo_id", "year", "month")


def change(df: pd.DataFrame, variables=None, first=None, last=None) -> pd.DataFrame:
    """The change of each unit between two periods of a panel, one row per unit.

    Parameters
    ----------
    df
        A long panel with ``geo_id``, ``year`` (and ``month``, for monthly data) and
        variables (e.g. from ``geo.load``)
    variables
        A variable or list of them (default: every numeric variable)
    first, last
        The two periods to compare: years (``2013``) or, on monthly data, months
        (``"2013-12"``). Default: the panel's first and last year; on monthly data the same
        calendar month, the last month with data and that month in the earliest year that has
        it (a year given alone stands for that month, or its last month with data)

    Returns
    -------
    pandas.DataFrame
        One row per unit. For each variable ``v``: ``v_<first>``, ``v_<last>``,
        ``v_change`` (last minus first), ``v_pct_change`` (in percent of the first
        value), ``v_annual_change`` (the change divided by the years between them),
        ``v_rank_<first>`` and ``v_rank_<last>`` (1 = highest value) and
        ``v_rank_change`` (positive when the unit climbed). On monthly data the periods in
        the names are months, ``v_2024m12``. Text columns that are constant within a unit
        (``name``, ``department``...) are kept.

        The years are the stored years: for panels stored at nominal years (see
        ``geo.reference_years``), the actual span of an indicator may differ. A comparison
        across a break in the series (``geo.breaks``) warns (``BreakWarning``).
    """
    if "geo_id" not in df.columns or "year" not in df.columns:
        raise ValueError("change() needs a long panel with geo_id and year columns (e.g. from geo.load)")
    data = df.drop(columns="geometry", errors="ignore")
    monthly = _time.has_months(data)
    t = _time.decimal(data["year"].astype(float), data["month"].astype(float)) if monthly else data["year"]
    have = sorted(float(v) for v in t.dropna().unique()) if monthly else sorted(int(y) for y in t.dropna().unique())
    if len(have) < 2:
        raise ValueError(f"change() needs at least two periods; the panel has {have}")
    first, last, notes = _time.pair(have, first, last, monthly=monthly)
    for note in notes:
        warnings.warn(f"change(): {note}", stacklevel=2)
    if abs(first - last) < 1e-9:
        raise ValueError("first and last must differ")
    if variables is None:
        variables = [c for c in data.columns if c not in _KEYS and not c.endswith("_id")
                     and pd.api.types.is_numeric_dtype(data[c])]
    elif isinstance(variables, str):
        variables = [variables]
    missing = [v for v in variables if v not in data.columns]
    if missing:
        raise ValueError(f"No column(s) {missing} in the panel")
    _time.check_breaks(df, variables, [first, last], monthly=monthly, what="change()", stacklevel=3)

    labels = [c for c in data.columns if c not in _KEYS and c not in variables
              and not pd.api.types.is_numeric_dtype(data[c])
              and (data.groupby("geo_id")[c].nunique(dropna=False) <= 1).all()]
    out = data[["geo_id", *labels]].drop_duplicates("geo_id").set_index("geo_id")
    a = data[(t - first).abs() < 1e-6].set_index("geo_id")
    b = data[(t - last).abs() < 1e-6].set_index("geo_id")
    span = last - first
    s0, s1 = _time.suffix(first, monthly), _time.suffix(last, monthly)
    for v in variables:
        x0, x1 = a[v].reindex(out.index), b[v].reindex(out.index)
        r0 = x0.rank(ascending=False, method="min")
        r1 = x1.rank(ascending=False, method="min")
        out[f"{v}_{s0}"] = x0
        out[f"{v}_{s1}"] = x1
        out[f"{v}_change"] = x1 - x0
        out[f"{v}_pct_change"] = (x1 - x0) / x0.abs().replace(0, np.nan) * 100
        out[f"{v}_annual_change"] = (x1 - x0) / span
        out[f"{v}_rank_{s0}"] = r0.astype("Int64")
        out[f"{v}_rank_{s1}"] = r1.astype("Int64")
        out[f"{v}_rank_change"] = (r0 - r1).astype("Int64")
    out = out.reset_index()
    if df.attrs.get("geo:scale"):                 # the map the units are on, as load records it
        out.attrs["geo:scale"] = df.attrs["geo:scale"]
    owners = _time.datasets_of(df)
    if owners:
        out.attrs[_time.DATASETS_KEY] = owners
    return out


_HOW = ("mean", "sum", "min", "max", "median", "last")


def annual(df: pd.DataFrame, variables=None, how: str | dict = "mean", min_months: int = 1) -> pd.DataFrame:
    """A monthly panel as an annual one: one row per unit and year.

    Parameters
    ----------
    df
        A monthly panel with ``geo_id``, ``year`` and ``month`` (e.g. from ``geo.load``)
    variables
        A variable or list of them (default: every numeric variable)
    how
        How to combine a year's months: ``"mean"`` (default), ``"sum"``, ``"min"``,
        ``"max"``, ``"median"`` or ``"last"`` (the last month with data), or a dict
        ``{variable: how}``
    min_months
        The fewest months with data a unit-year needs; fewer give a missing value
        (``12``: complete years only)

    Returns
    -------
    pandas.DataFrame
        ``geo_id``, ``year``, the constant text columns (``name``...), ``n_months`` (the
        months with data for the first variable) and the variables, combined. The table
        keeps the map and the dataset its columns come from, so the breaks in the series
        still apply; a year of fewer months is a partial year.
    """
    if not _time.has_months(df):
        raise ValueError("annual() needs a monthly panel with geo_id, year and month columns")
    data = df.drop(columns="geometry", errors="ignore")
    if variables is None:
        variables = [c for c in data.columns if c not in _KEYS and not c.endswith("_id")
                     and pd.api.types.is_numeric_dtype(data[c])]
    elif isinstance(variables, str):
        variables = [variables]
    missing = [v for v in variables if v not in data.columns]
    if missing:
        raise ValueError(f"No column(s) {missing} in the panel")
    rules = how if isinstance(how, dict) else dict.fromkeys(variables, how)
    bad = {v: r for v, r in rules.items() if r not in _HOW}
    if bad:
        raise ValueError(f"how must be one of {list(_HOW)}, not {bad}")
    if isinstance(min_months, bool) or not 1 <= int(min_months) <= 12:
        raise ValueError("min_months must be between 1 and 12")
    labels = [c for c in data.columns if c not in _KEYS and c not in variables
              and not pd.api.types.is_numeric_dtype(data[c])
              and (data.groupby("geo_id")[c].nunique(dropna=False) <= 1).all()]
    data = data.sort_values(["geo_id", "year", "month"])
    groups = data.groupby(["geo_id", "year"], sort=True)
    out = groups[variables[0]].count().rename("n_months").to_frame() if variables else groups.size().to_frame("n_months")
    for v in variables:
        rule = rules.get(v, "mean")
        g = groups[v]
        values = g.apply(lambda s: s.dropna().iloc[-1] if s.notna().any() else np.nan) if rule == "last" else getattr(g, rule)()
        if rule == "sum":                            # a sum of no months is missing, not zero
            values = values.where(g.count() > 0)
        out[v] = values.where(g.count() >= int(min_months))
    out = out.reset_index()
    if labels:
        out = out.merge(data[["geo_id", *labels]].drop_duplicates("geo_id"), on="geo_id", how="left")
        out = out[["geo_id", *labels, "year", "n_months", *variables]]
    out.attrs = {k: v for k, v in df.attrs.items() if k != _time.FREQUENCY_KEY}
    return out
