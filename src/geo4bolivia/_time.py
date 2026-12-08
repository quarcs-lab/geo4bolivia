"""Time in the panels: years, or years and months, and the breaks in a series.

A panel is annual (``geo_id``, ``year``) or monthly (``geo_id``, ``year``, ``month``, with
``month`` from 1 to 12). The analysis functions treat both alike: inside them, a monthly
panel's ``year`` column holds decimal years, ``year + (month - 1) / 12`` (December 2024 is
2024.917), so every horizon, speed and slope comes out in years, consecutive months are 1/12
apart, and the results give ``year`` and ``month`` back (``from_decimal``).

A period given by a user is a year (``2024``) or a month (``"2024-12"``). On monthly data a
year stands for its last month with data, and two periods compared by default are the same
calendar month: the last month with data and that month in the earliest year that has it.

Breaks in a series are recorded in a dataset's metadata (``geo:breaks``): a ``seam`` (the
series changes its source or sensor), a ``step`` (an input changes within a source) or a
``partial`` period (fewer months, less coverage). The functions that compare periods warn
(``BreakWarning``) when the periods they compare cross one, and their results say so.
"""

from __future__ import annotations

import fnmatch
import math
import re
import warnings
from numbers import Integral, Real

import numpy as np
import pandas as pd

YEAR, MONTH = "year", "month"
#: Where a table records that its ``year`` column holds decimal years of monthly data
FREQUENCY_KEY = "geo:frequency"
#: Where a table records the dataset each of its columns comes from (``load`` sets it)
DATASETS_KEY = "geo:datasets"
#: The prefix of the notes that a result's reading turns into a paragraph on the breaks
BREAK_NOTE = "Break in the series: "
KINDS = ("seam", "step", "partial")
_EPS = 1e-6
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _warning_base():
    from ._engine._validation import AnalysisWarning
    return AnalysisWarning


class BreakWarning(_warning_base()):
    """A comparison crosses a break in the series (``geo.breaks``): a change of source, of input,
    or a partial period. The numbers are computed; the warning says what they mix.

    A dataset records its breaks in its metadata (``geo:breaks``). A break the dataset adjusts
    for gives a note in ``.interpret()`` instead of a warning. Only columns that come from a
    dataset are checked (``load`` and ``combine`` record where each column comes from), so a
    column you compute yourself is not. ``warnings.simplefilter("error", geo.BreakWarning)``
    turns the warnings into errors."""


# --- frequency, keys and decimal years ---------------------------------------------------

def has_months(df) -> bool:
    """A table with ``year`` and ``month`` columns."""
    cols = getattr(df, "columns", ())
    return MONTH in cols and YEAR in cols


def is_monthly(df) -> bool:
    """A monthly table: with a ``month`` column, or decimal years marked as monthly."""
    return has_months(df) or getattr(df, "attrs", {}).get(FREQUENCY_KEY) == "monthly"


def keys(df) -> list[str]:
    """The time columns of a table: ``[]``, ``["year"]`` or ``["year", "month"]``."""
    cols = getattr(df, "columns", ())
    return [YEAR, MONTH] if has_months(df) else ([YEAR] if YEAR in cols else [])


def decimal(year, month):
    """Decimal years: ``year + (month - 1) / 12``."""
    return year + (month - 1) / 12


def split(t) -> tuple[int, int]:
    """``(year, month)`` of a decimal year."""
    t = float(t)
    year = math.floor(t + _EPS)
    return year, round((t - year) * 12) + 1


def to_decimal(df: pd.DataFrame) -> pd.DataFrame:
    """A monthly table with decimal years in ``year`` and no ``month`` column (marked as
    monthly in ``attrs``); any other table unchanged."""
    if not has_months(df):
        return df
    years = pd.to_numeric(df[YEAR], errors="coerce").astype(float)
    months = pd.to_numeric(df[MONTH], errors="coerce").astype(float)
    out = df.drop(columns=MONTH).assign(**{YEAR: decimal(years, months)})
    out.attrs = {**df.attrs, FREQUENCY_KEY: "monthly"}
    return out


def from_decimal(frame: pd.DataFrame) -> pd.DataFrame:
    """A table whose ``year`` holds decimal years with ``year`` and ``month`` again (integers,
    ``month`` right after ``year``)."""
    if YEAR not in frame.columns or MONTH in frame.columns:
        return frame
    t = pd.to_numeric(frame[YEAR], errors="coerce")
    if t.isna().all():
        return frame
    year = np.floor(t + _EPS)
    month = np.rint((t - year) * 12) + 1
    out = frame.copy()
    out[YEAR] = year.astype("Int64")
    out.insert(out.columns.get_loc(YEAR) + 1, MONTH, month.astype("Int64"))
    if not out[YEAR].isna().any():
        out[YEAR] = out[YEAR].astype("int64")
        out[MONTH] = out[MONTH].astype("int64")
    out.attrs = {k: v for k, v in frame.attrs.items() if k != FREQUENCY_KEY}
    return out


def periods(df: pd.DataFrame, variables=None) -> list:
    """The periods of a table with data for every one of ``variables``, sorted: years (ints) of
    an annual table, decimal years of a monthly one (``to_decimal``)."""
    data = to_decimal(df) if has_months(df) else df
    if YEAR not in data.columns:
        return []
    cols = [variables] if isinstance(variables, str) else list(variables or [])
    rows = data[data[cols].notna().all(axis=1)] if cols else data
    values = pd.to_numeric(rows[YEAR], errors="coerce").dropna().unique()
    if is_monthly(data):
        return sorted(float(v) for v in values)
    return sorted(int(v) for v in values)


# --- reading and writing periods -----------------------------------------------------------

def label(t, monthly: bool) -> str:
    """``"2024"``, or ``"2024-12"`` for a month."""
    if t is None:
        return ""
    if isinstance(t, str):
        return t
    if monthly:
        y, m = split(t)
        return f"{y}-{m:02d}"
    return str(int(t)) if float(t).is_integer() else f"{float(t):g}"


def long_label(t, monthly: bool) -> str:
    """``"2024"``, or ``"Dec 2024"`` for a month (figure titles and panel headers)."""
    if not monthly:
        return label(t, False)
    y, m = split(t)
    return f"{_MONTHS[m - 1]} {y}"


def suffix(t, monthly: bool) -> str:
    """The suffix of a column for a period: ``2024``, or ``2024m12`` for a month."""
    if not monthly:
        return label(t, False)
    y, m = split(t)
    return f"{y}m{m:02d}"


def span_text(values, monthly: bool) -> str:
    """The periods of a table in words: ``"2001–2020"``, ``"2012, 2024"``, or for months
    ``"1992-04 to 2024-12 (393 months)"``."""
    values = sorted(set(values))
    if not values:
        return "—"
    if not monthly:
        from .metadata import years_text
        return years_text(values)
    if len(values) == 1:
        return label(values[0], True)
    return f"{label(values[0], True)} to {label(values[-1], True)} ({len(values)} months)"


_MONTH_TEXT = re.compile(r"^\s*(\d{4})\s*(?:-|m|M|/)\s*(\d{1,2})\s*$")


def parse(value):
    """A period as a user gives it: ``2024`` (a year) stays an int; ``"2024-12"`` or
    ``"2024m12"`` (a month) becomes a decimal year; a decimal year stays as it is."""
    if isinstance(value, str):
        m = _MONTH_TEXT.match(value)
        if m:
            year, month = int(m.group(1)), int(m.group(2))
            if not 1 <= month <= 12:
                raise ValueError(f"{value!r}: the month must be between 1 and 12")
            return decimal(year, month)
        if value.strip().isdigit():
            return int(value.strip())
        raise ValueError(f"{value!r} is not a period: give a year (2024) or a month ('2024-12')")
    if isinstance(value, bool):
        raise TypeError(f"{value!r} is not a period")
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Real):
        return int(value) if float(value).is_integer() else float(value)
    if isinstance(value, pd.Timestamp | np.datetime64):
        ts = pd.Timestamp(value)
        return decimal(ts.year, ts.month)
    raise TypeError(f"{value!r} is not a period: give a year (2024) or a month ('2024-12')")


def _is_year(value) -> bool:
    return isinstance(value, Integral) and not isinstance(value, bool)


def resolve(value, have: list, monthly: bool, *, end: str = "last") -> tuple:
    """One of the periods ``have`` (sorted): ``value`` checked. On monthly data a year stands for
    its last month with data (``end="first"``: its first). Returns ``(period, note)``."""
    p = parse(value)
    if not monthly:
        if not _is_year(p):
            raise ValueError(f"{value!r} is a month, but the table is annual: give a year")
        if p not in have:
            raise ValueError(f"No rows for {p}; the years with data are {have}")
        return p, None
    if _is_year(p):
        inside = [t for t in have if split(t)[0] == p]
        if not inside:
            raise ValueError(f"No rows in {p}; the months with data are {span_text(have, True)}")
        chosen = inside[-1] if end == "last" else inside[0]
        if len(inside) == 1:
            return chosen, None
        return chosen, f"{p} is read as {label(chosen, True)}, its {end} month with data"
    found = [t for t in have if abs(t - p) < _EPS]
    if not found:
        raise ValueError(f"No rows for {label(p, True)}; the months with data are {span_text(have, True)}")
    return found[0], None


def pair(have: list, first=None, last=None, monthly: bool = False) -> tuple:
    """The two periods to compare, from ``have`` (sorted; at least two): those given, else the
    first and the last. On monthly data the defaults are the same calendar month: the last month
    with data and that month in the earliest year that has it; two years stand for the latest
    month both have. Returns ``(first, last, notes)``."""
    if len(have) < 2:
        raise ValueError(f"Two periods are needed; the table has {span_text(have, monthly)}")
    notes: list[str] = []
    if not monthly:
        a = have[0] if first is None else resolve(first, have, False)[0]
        b = have[-1] if last is None else resolve(last, have, False)[0]
        return a, b, notes
    pa = None if first is None else parse(first)
    pb = None if last is None else parse(last)
    if _is_year(pa) and _is_year(pb):
        common = sorted({split(t)[1] for t in have if split(t)[0] == pa} & {split(t)[1] for t in have if split(t)[0] == pb})
        if not common:
            raise ValueError(f"{pa} and {pb} have no calendar month with data in common")
        a, b = decimal(pa, common[-1]), decimal(pb, common[-1])
        notes.append(f"{pa} and {pb} are compared in {_MONTHS[common[-1] - 1]}, the latest month both have")
        return _snap(a, have), _snap(b, have), notes
    if pb is None:
        b = have[-1]
    elif _is_year(pb):
        b, note = resolve(pb, have, True)
        if note:
            notes.append(note)
    else:
        b = resolve(pb, have, True)[0]
    month = split(b)[1]
    if pa is None:
        same = [t for t in have if split(t)[1] == month and t < b - _EPS]
        a = same[0] if same else have[0]
    elif _is_year(pa):
        target = [t for t in have if split(t)[0] == pa and split(t)[1] == month]
        if target:
            a = target[0]
            notes.append(f"{pa} is read as {label(a, True)}, the calendar month of {label(b, True)}")
        else:
            a, note = resolve(pa, have, True)
            notes.append(note or f"{pa} has no {_MONTHS[month - 1]}: {label(a, True)} is used")
    else:
        a = resolve(pa, have, True)[0]
    return a, b, notes


def _snap(t: float, have: list) -> float:
    found = [h for h in have if abs(h - t) < _EPS]
    if not found:
        raise ValueError(f"No rows for {label(t, True)}")
    return found[0]


def window(have: list, first=None, last=None, monthly: bool = False) -> list:
    """The periods of ``have`` from ``first`` to ``last`` (inclusive; default: all). On monthly
    data a year as ``first`` starts at its first month with data, as ``last`` ends at its last."""
    if first is None and last is None:
        return list(have)
    a = have[0] if first is None else _bound(first, have, monthly, "first")
    b = have[-1] if last is None else _bound(last, have, monthly, "last")
    out = [t for t in have if a - _EPS <= t <= b + _EPS]
    if not out:
        raise ValueError(f"No periods with data between {first} and {last}")
    return out


def _bound(value, have: list, monthly: bool, end: str):
    p = parse(value)
    if monthly and _is_year(p):
        return decimal(p, 1) if end == "first" else decimal(p, 12)
    if not monthly and not _is_year(p):
        raise ValueError(f"{value!r} is a month, but the table is annual: give a year")
    return p


# --- breaks -------------------------------------------------------------------------------

def datasets_of(df) -> dict[str, str]:
    """``{column: dataset}`` recorded on a table (``load`` records it)."""
    return dict(getattr(df, "attrs", {}).get(DATASETS_KEY) or {})


def record(df: pd.DataFrame, dataset: str, columns=None) -> pd.DataFrame:
    """Record on ``df`` that ``columns`` (default: every column) come from ``dataset``."""
    cols = list(df.columns if columns is None else columns)
    df.attrs[DATASETS_KEY] = {**datasets_of(df), **{c: dataset for c in cols}}
    return df


def breaks_table(dataset: str, ref: str | None = None) -> list[dict]:
    """The breaks a dataset's metadata records (``geo:breaks``)."""
    from . import metadata
    return list(metadata.package(dataset, ref).get("geo:breaks") or [])


def _applies(entry: dict, variable: str) -> bool:
    patterns = entry.get("fields")
    return not patterns or any(fnmatch.fnmatchcase(variable, p) for p in patterns)


def _point(value, monthly_data: bool, end: str) -> float:
    """A break's period (a year or ``"YYYY-MM"``) on the data's time line."""
    p = parse(value)
    if _is_year(p):
        if not monthly_data:
            return float(p)
        return decimal(p, 12) if end == "old" else decimal(p, 1)
    return p


def _crosses(entry: dict, p0: float, p1: float, monthly_data: bool) -> bool:
    a_raw, b_raw = entry["between"]
    if not monthly_data and isinstance(a_raw, str):     # a monthly break, on annual (or annualised) data
        ya, yb = split(parse(a_raw))[0], split(parse(b_raw))[0]
        if ya == yb:                                    # the year mixes both sides of the break
            return p0 <= ya + _EPS and p1 >= ya - _EPS and p1 - p0 > _EPS
        return p0 <= ya + _EPS and p1 >= yb - _EPS
    a, b = _point(a_raw, monthly_data, "old"), _point(b_raw, monthly_data, "new")
    return p0 <= a + _EPS and p1 >= b - _EPS


def _partial_hits(entry: dict, points: list, monthly_data: bool) -> list:
    hits = []
    for raw in entry.get("periods", []):
        p = parse(raw)
        for t in points:
            same = (split(t)[0] == p) if (monthly_data and _is_year(p)) else abs(float(t) - float(
                p if _is_year(p) or monthly_data else split(p)[0])) < _EPS
            # on yearly data a partial month is reported as its year
            hit = raw if monthly_data or _is_year(p) else split(p)[0]
            if same and hit not in hits:
                hits.append(hit)
    return hits


def _describe(entry: dict) -> str:
    text = entry.get("label") or entry.get("kind", "break")
    if entry.get("description"):
        text += f" ({entry['description'].rstrip('.')})"
    return text


def check_breaks(source, variables, points: list, *, how: str = "pair", monthly: bool = False,
                 what: str = "This comparison", ref: str | None = None, stacklevel: int = 3) -> list[str]:
    """Warn when ``points`` cross a break recorded for the variables' dataset, and return the notes
    to add to the result.

    Parameters
    ----------
    source
        A dataset id, or a table that records where its columns come from (``load`` records it)
    variables
        The variables compared; a break applies to the variables its ``fields`` match (all by default)
    points
        The periods compared (decimal years on monthly data): ``how="pair"`` compares the first
        with the last; ``how="span"`` uses every period between them
    monthly
        Whether ``points`` are decimal years of monthly data
    """
    variables = [variables] if isinstance(variables, str) else [v for v in (variables or []) if v]
    pts = sorted(float(p) for p in points if p is not None and not pd.isna(p))
    if len(pts) < 1 or not variables:
        return []
    owners = {v: source for v in variables} if isinstance(source, str) else datasets_of(source)
    found: dict[tuple[str, int], list[str]] = {}
    entries: dict[tuple[str, int], dict] = {}
    for v in variables:
        ds = owners.get(v)
        if not ds:
            continue
        try:
            table = breaks_table(ds, ref)
        except Exception:      # offline, or a dataset that is not in the project
            continue
        for i, entry in enumerate(table):
            if _applies(entry, v):
                found.setdefault((ds, i), []).append(v)
                entries[(ds, i)] = entry
    notes: list[str] = []
    span = f"{label(pts[0], monthly)} to {label(pts[-1], monthly)}"
    for key, names in found.items():
        entry = entries[key]
        listed = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
        if entry.get("kind") == "partial":
            ends = [pts[0], pts[-1]] if how == "pair" else pts
            hits = _partial_hits(entry, ends if how == "pair" else [pts[0], pts[-1]], monthly)
            inside = [] if how == "pair" else _partial_hits(entry, pts[1:-1], monthly)
            if hits:
                msg = (f"{', '.join(map(str, hits))} {'is a' if len(hits) == 1 else 'are'} partial "
                       f"period{'s' if len(hits) > 1 else ''} of {listed}: {_describe(entry)}")
                notes.append(BREAK_NOTE + msg + ".")
                if not entry.get("adjusted"):
                    warnings.warn(f"{what}: {msg}.", BreakWarning, stacklevel=stacklevel)
            elif inside:
                notes.append(BREAK_NOTE + f"the span includes {', '.join(map(str, inside))}, partial "
                             f"period{'s' if len(inside) > 1 else ''} of {listed}: {_describe(entry)}.")
            continue
        if len(pts) < 2 or not entry.get("between") or not _crosses(entry, pts[0], pts[-1], monthly):
            continue
        a, b = entry["between"]
        where = f"between {a} and {b}"
        if entry.get("adjusted"):
            notes.append(BREAK_NOTE + f"{span} spans a {entry.get('kind', 'break')} {where} that this dataset "
                         f"adjusts for: {_describe(entry)}.")
            continue
        msg = f"{span} crosses a {entry.get('kind', 'break')} {where} in {listed}: {_describe(entry)}"
        notes.append(BREAK_NOTE + msg + ". Compare periods on the same side of it, or use a series that adjusts "
                     "for it.")
        warnings.warn(f"{what}: {msg}. Compare periods on the same side of it (geo.breaks() lists them).",
                      BreakWarning, stacklevel=stacklevel)
    return notes


# --- texts of monthly results ----------------------------------------------------------------

_DECIMAL_YEAR = re.compile(r"(?<![\w.])(1[89]\d{2}|2[01]\d{2})\.(\d{1,17})(?![\d])")


def months_in_text(text: str) -> str:
    """Decimal years written in a text (``2024.917``) as months (``2024-12``)."""

    def swap(m):
        t = float(f"{m.group(1)}.{m.group(2)}")
        y, mo = split(t)
        if abs(decimal(y, mo) - t) > 0.004:            # not a month: a number that looks like a year
            return m.group(0)
        return f"{y}-{mo:02d}"
    return _DECIMAL_YEAR.sub(swap, text)
