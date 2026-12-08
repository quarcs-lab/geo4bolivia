"""Monthly data: the seasons of a variable and its departures from the usual month.

``seasonality`` describes the yearly cycle: each month as a share of its unit's mean in the
same year, averaged over the years, so growth and shifts between years do not show as
seasons. ``anomalies`` compares each month with the same calendar month in baseline years
(the years just before, or a fixed span), to find shocks in time and on the map.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from . import _inputs, _time
from ._engine._labels import resolve_label
from ._engine._theme import active_diverging_scale, apply_default_layout, color_for
from ._engine.pedagogy import Interpretable
from ._engine.pedagogy._interpret._shared import _ASSOC_NOTE
from .explore import _month_date, _panel, _rgba
from .io import SCALE_KEY

ENTITY, TIME, NAME = _inputs.ENTITY, _inputs.TIME, _inputs.NAME
MONTH = _time.MONTH
_ABBR = _time._MONTHS
_EPS = 1e-6


# --- shared helpers -------------------------------------------------------------------------

def _monthly_panel(data, variable: str, by: str | None, what: str, ref: str | None) -> pd.DataFrame:
    """The panel (decimal years) of a monthly dataset, or a clear error for annual data."""
    df = _panel(data, variable, [by], ref=ref)
    if not _inputs.monthly(df):
        name = data if isinstance(data, str) else "this table"
        raise ValueError(f"{what} needs monthly data (year and month columns), and {name} is annual. "
                         "Load a monthly dataset (geo.datasets() lists their frequency).")
    return df


def _year_month(t: pd.Series) -> tuple[np.ndarray, np.ndarray]:
    """Integer years and months of decimal years."""
    t = pd.to_numeric(t, errors="coerce").to_numpy(dtype=float)
    year = np.floor(t + _EPS)
    month = np.rint((t - year) * 12) + 1
    return year.astype(int), month.astype(int)


def _month_name(m: int) -> str:
    return calendar.month_name[int(m)]


def _lower(label: str) -> str:
    """A label inside a sentence: "Department" becomes "department", an acronym stays."""
    return label[0].lower() + label[1:] if len(label) > 1 and label[1].islower() else label


def _as_change(x: float) -> str:
    """100 × a difference of logarithms as the percentage change it stands for."""
    r = 100 * (np.exp(x / 100) - 1)
    return "no change" if round(r) == 0 else f"{abs(r):.0f}% {'below' if r < 0 else 'above'}"


def _pct(share: float) -> str:
    return f"{share:.0%}" if 0.01 <= share <= 0.99 or share in (0.0, 1.0) else f"{share:.1%}"


def _owner_breaks(df: pd.DataFrame, variable: str, ref: str | None) -> list[dict]:
    """The breaks recorded for the dataset ``variable`` comes from that apply to it."""
    owner = _time.datasets_of(df).get(variable)
    if not owner:
        return []
    try:
        table = _time.breaks_table(owner, ref)
    except Exception:  # offline, or data that are not in the project
        return []
    return [e for e in table if _time._applies(e, variable)]


def _names(df: pd.DataFrame, ids) -> list[str]:
    names = df.drop_duplicates(ENTITY).set_index(ENTITY)[NAME] if NAME in df.columns else pd.Series(dtype=object)
    return [str(names.get(i, i)) for i in ids]


# --- seasonality ----------------------------------------------------------------------------

@dataclass(frozen=True, repr=False)
class SeasonalityResult(Interpretable):
    """Result of ``seasonality``.

    ``df`` has one row per calendar month (and group of ``by``): ``index``, the median across
    units of each unit's month as a percentage of its mean in the same year (100 = an average
    month), the interquartile range of the units (``lower``, ``upper``) and ``n_units``.
    ``units`` has one row per unit: its ``peak_month`` and ``trough_month`` (1 to 12), its
    ``amplitude`` (peak minus trough, in points of the index) and ``n_years`` (the complete
    years it rests on). ``profiles`` has each unit's index in each calendar month.
    """

    df: pd.DataFrame
    units: pd.DataFrame
    profiles: pd.DataFrame
    fig: go.Figure
    var: str
    by: str | None
    first: str
    last: str
    peak_month: int
    trough_month: int
    amplitude: float
    n_units: int
    n_left_out: int
    label: str
    by_label: str | None = None
    notes: tuple[str, ...] = ()

    def interpret(self, *, lang: str = "en") -> str:
        """The months of the peak and the trough, the size of the swing and where it is widest, in words."""
        overall = self._overall()
        peak, trough = overall.loc[self.peak_month], overall.loc[self.trough_month]
        lines = [f"From {self.first} to {self.last}, the typical unit's **{self.label}** was highest in "
                 f"**{_month_name(self.peak_month)}**, at {peak:.1f}% of its mean in the same year, and lowest in "
                 f"**{_month_name(self.trough_month)}**, at {trough:.1f}%: a seasonal swing of "
                 f"{self.amplitude:.1f} points (the median across {self.n_units:,} units)."]
        if len(self.units):
            counts = self.units["peak_month"].value_counts()
            top = [f"{_month_name(m)} ({n:,} units)" for m, n in counts.head(2).items()]
            widest = self.units.sort_values("amplitude", ascending=False).head(3)
            lines.append(f"Unit by unit, the peak falls most often in {' and '.join(top)}. The median unit swings "
                         f"{self.units['amplitude'].median():.1f} points between its highest and its lowest "
                         "month; the widest swings are in " + "; ".join(
                             f"{n}, {a:.0f} points" for n, a in zip(widest[NAME], widest["amplitude"], strict=True))
                         + ".")
        if self.by is not None:
            swing = (self.df.groupby(self.by)["index"].max() - self.df.groupby(self.by)["index"].min())
            swing = swing.dropna().sort_values(ascending=False)
            if len(swing) > 1:
                lines.append(f"By {_lower(self.by_label or self.by)}: the typical unit swings most in "
                             f"**{swing.index[0]}** "
                             f"({swing.iloc[0]:.1f} points) and least in **{swing.index[-1]}** "
                             f"({swing.iloc[-1]:.1f}).")
        how = ("Each month is divided by its unit's mean in the same calendar year, so growth from one year to the "
               "next and shifts between years do not show as seasons. Only years with all twelve months count")
        if self.n_left_out:
            how += (f", and {self.n_left_out:,} unit{'s are' if self.n_left_out > 1 else ' is'} left out (no "
                    "complete year with a mean above 0)")
        lines.append(how + ".")
        return "\n\n".join([*lines, _ASSOC_NOTE])

    def _overall(self) -> pd.Series:
        """The median profile across every unit, by calendar month."""
        wide = self.profiles.pivot(index=ENTITY, columns=MONTH, values="index")
        return wide.median()


def seasonality(data, variable: str, *, by: str | None = None, first=None, last=None, min_years: int = 1,
                title: str | None = None, ref: str | None = None) -> SeasonalityResult:
    """The seasons of a monthly variable: each calendar month against its unit's yearly mean.

    Each unit's month is divided by the unit's mean in the same calendar year (an index,
    100 = an average month), and the index of each calendar month is averaged over the
    years. Dividing within each year keeps growth from one year to the next, and shifts
    between years, out of the seasons.

    Parameters
    ----------
    data
        A monthly dataset id, or a monthly panel with ``geo_id``, ``year`` and ``month``,
        e.g. from ``load``
    variable
        The numeric column (levels, not logs: the index divides by the yearly mean)
    by
        One profile per group: a column of the table, or a coarser scale of its units
        (e.g. the first-level administrative scale), whose names are added
    first, last
        The first and last month (``"2013-01"``) or year to use (default: all)
    min_years
        The complete years (all twelve months) a unit needs to have a profile
    title
        The figure title

    Notes
    -----
    Only years with all twelve months count, and a year whose mean is 0 has no index.
    A break in the series inside a calendar year (``geo.breaks``) changes the level within
    that year, so it warns; a break between two years (a change in January) does not enter
    the index.

    Returns
    -------
    SeasonalityResult
        A result with ``.df`` (one row per calendar month and group: the median ``index``,
        ``lower`` and ``upper`` quartiles, ``n_units``), ``.units`` (each unit's
        ``peak_month``, ``trough_month``, ``amplitude`` and ``n_years``), ``.profiles``
        (each unit's index by calendar month), ``.fig``, ``.peak_month``,
        ``.trough_month`` and ``.amplitude`` of the median profile, ``.notes`` and
        ``.interpret()``.
    """
    if int(min_years) < 1:
        raise ValueError("min_years must be at least 1")
    df = _monthly_panel(data, variable, by, "seasonality", ref)
    label = resolve_label(df, variable)
    by_label = resolve_label(df, by) if by is not None else None
    rows = df.dropna(subset=[variable] + ([by] if by is not None else []))
    have = _inputs.years(rows, variable)
    if first is not None or last is not None:
        have = _time.window(have, first, last, monthly=True)
        rows = rows[rows[TIME].isin(have)]
    if not have:
        raise ValueError(f"No months with data for {variable!r}")
    notes: list[str] = []
    year, month = _year_month(rows[TIME])
    frame = pd.DataFrame({ENTITY: rows[ENTITY].to_numpy(), "_y": year, MONTH: month,
                          "value": rows[variable].to_numpy(dtype=float)})
    # breaks inside a calendar year move the level within the year: check each year on its own
    for y in sorted(set(year)):
        months = [t for t in have if _time.split(t)[0] == y]
        if len(months) > 1:
            notes += _time.check_breaks(df, variable, months, how="span", monthly=True, what="seasonality",
                                        ref=ref, stacklevel=3)
    notes = list(dict.fromkeys(notes))
    between = [e for e in _owner_breaks(df, variable, ref) if e.get("kind") != "partial" and e.get("between")
               and _time.split(_time._point(e["between"][0], True, "old"))[0]
               != _time.split(_time._point(e["between"][1], True, "new"))[0]
               and _time._crosses(e, have[0], have[-1], True)]
    if between:
        notes.append("The span crosses " + "; ".join(e.get("label", e["kind"]) for e in between) + ", between two "
                     "calendar years: the index compares months within each year, so it does not enter the seasons.")
    complete = frame.groupby([ENTITY, "_y"])[MONTH].transform("nunique") == 12
    full = frame[complete].copy()
    full["_mean"] = full.groupby([ENTITY, "_y"])["value"].transform("mean")
    full = full[full["_mean"] > 0]
    full["index"] = 100 * full["value"] / full["_mean"]
    profiles = (full.groupby([ENTITY, MONTH])["index"].agg(["mean", "size"])
                .rename(columns={"mean": "index", "size": "n_years"}).reset_index())
    enough = profiles.groupby(ENTITY)["n_years"].transform("min") >= int(min_years)
    profiles = profiles[enough & (profiles.groupby(ENTITY)[MONTH].transform("nunique") == 12)]
    kept = profiles[ENTITY].unique()
    n_all = rows[ENTITY].nunique()
    if not len(kept):
        raise ValueError(f"No unit has {int(min_years)} complete year(s) of {variable!r} with a mean above 0 "
                         "between the months given")
    groups = rows.drop_duplicates(ENTITY).set_index(ENTITY)
    profiles.insert(1, NAME, profiles[ENTITY].map(groups[NAME]).astype(str))
    if by is not None:
        profiles.insert(2, by, profiles[ENTITY].map(groups[by]))
    wide = profiles.pivot(index=ENTITY, columns=MONTH, values="index")
    units = pd.DataFrame({ENTITY: wide.index, NAME: _names(rows, wide.index),
                          "peak_month": wide.idxmax(axis=1).astype(int).to_numpy(),
                          "trough_month": wide.idxmin(axis=1).astype(int).to_numpy(),
                          "amplitude": (wide.max(axis=1) - wide.min(axis=1)).to_numpy(),
                          "n_years": profiles.groupby(ENTITY)["n_years"].min().reindex(wide.index).to_numpy()})
    if by is not None:
        units.insert(2, by, units[ENTITY].map(groups[by]))

    def summary(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
        g = frame.groupby(keys)["index"]
        return pd.DataFrame({"index": g.median(), "lower": g.quantile(0.25), "upper": g.quantile(0.75),
                             "n_units": g.count()}).reset_index()

    table = summary(profiles, [MONTH]) if by is None else summary(profiles, [by, MONTH])
    overall = wide.median()
    peak, trough = int(overall.idxmax()), int(overall.idxmin())

    fig = go.Figure()
    lines = [None] if by is None else list(dict.fromkeys(table[by]))
    for k, group in enumerate(lines):
        part = table if group is None else table[table[by] == group]
        name = "Median unit" if group is None else str(group)
        colour = color_for(k)
        x = [_ABBR[m - 1] for m in part[MONTH]]
        if by is None:                          # one band; with groups the bands would hide each other
            fig.add_trace(go.Scatter(x=x + x[::-1], y=part["upper"].tolist() + part["lower"].tolist()[::-1],
                                     fill="toself", fillcolor=_rgba(colour, 0.25), line={"width": 0},
                                     mode="lines", hoverinfo="skip", showlegend=False, legendgroup=name))
        fig.add_trace(go.Scatter(x=x, y=part["index"], mode="lines+markers", name=name, legendgroup=name,
                                 line={"color": colour, "width": 3}, marker={"size": 7},
                                 customdata=np.c_[part["lower"], part["upper"], part["n_units"]],
                                 hovertemplate=(f"<b>{name}</b>, %{{x}}<br>index: %{{y:.1f}}<br>middle half of "
                                                "the units: %{customdata[0]:.1f} to %{customdata[1]:.1f}<br>"
                                                "%{customdata[2]:,} units<extra></extra>")))
    fig.add_hline(y=100, line={"dash": "dot", "color": "rgba(0,0,0,0.45)", "width": 1})
    shown_first, shown_last = _time.label(have[0], True), _time.label(have[-1], True)
    apply_default_layout(fig, title=title if title is not None else f"{label}: the seasons",
                         subtitle=(f"Each month as % of its unit's mean in the same year, {shown_first} to "
                                   f"{shown_last}; median across units"
                                   + (f", by {by_label}" if by is not None else " and interquartile range")),
                         legend={"title": {"text": by_label}} if by is not None else {})
    fig.update_xaxes(title_text="Month", categoryorder="array", categoryarray=list(_ABBR))
    fig.update_yaxes(title_text="Index (100 = the unit's yearly mean)")
    units = units.reset_index(drop=True)
    units.attrs = {k: v for k, v in df.attrs.items() if k == SCALE_KEY}   # its map, for geo.map(res.units, ...)
    return SeasonalityResult(df=table, units=units,
                             profiles=profiles.reset_index(drop=True), fig=fig, var=variable, by=by,
                             first=shown_first, last=shown_last, peak_month=peak, trough_month=trough,
                             amplitude=float(overall.max() - overall.min()), n_units=len(kept),
                             n_left_out=int(n_all - len(kept)), label=label, by_label=by_label, notes=tuple(notes))


# --- anomalies ------------------------------------------------------------------------------

@dataclass(frozen=True, repr=False)
class AnomaliesResult(Interpretable):
    """Result of ``anomalies``.

    ``df`` has one row per unit and month: the ``value``, its ``baseline`` (the mean of the same
    calendar month in the baseline years), ``n_baseline`` (the years that baseline rests on),
    the ``anomaly`` and ``crosses_break`` (the month and its baseline lie on two sides of a
    break in the series). ``summary`` has one row per month (and group): the ``median``
    anomaly across units, ``share_below`` (the share of units below their baseline) and
    ``n_units``. ``worst`` and ``best`` are the months whose median anomaly is lowest and
    highest.
    """

    df: pd.DataFrame
    summary: pd.DataFrame
    fig: go.Figure
    var: str
    by: str | None
    measure: str
    baseline: str
    first: str
    last: str
    worst: str
    worst_value: float
    worst_share_below: float
    best: str
    best_value: float
    n_units: int
    n_zero: int
    n_crossing: int
    label: str
    period: str | None = None
    by_label: str | None = None
    notes: tuple[str, ...] = ()

    def interpret(self, *, lang: str = "en") -> str:
        """The months furthest below and above their baselines, and where, in words."""
        measure = ("in log points: 100 × the difference of the logarithms, close to a percentage change for "
                   "small changes (−30 is 26% below, +30 is 35% above)" if self.measure == "percent"
                   else "in standard deviations of the baseline months")
        lines = [f"Each month of **{self.label}** is compared with {self.baseline}, {measure}."]
        lines.append(f"From {self.first} to {self.last}, the median unit was furthest below its baseline in "
                     f"**{self.worst}** ({self._v(self.worst_value)}; {_pct(self.worst_share_below)} of the "
                     f"units were below theirs) and furthest above it in **{self.best}** "
                     f"({self._v(self.best_value)}).")
        overall = self.summary if self.by is None else self._overall()
        below = int((overall["median"] < 0).sum())
        lines.append(f"The median unit was below its baseline in {below:,} of {len(overall):,} months.")
        if self.by is not None:
            worst = self.summary.loc[self.summary.groupby(self.by)["median"].idxmin()].sort_values("median")
            if len(worst) > 1:
                first = worst.iloc[0]
                lines.append(f"By {_lower(self.by_label or self.by)}: the deepest fall of the median unit is in "
                             f"**{first[self.by]}**, {self._v(first['median'])} in "
                             f"{_time.label(_time.decimal(first[TIME], first[MONTH]), True)}.")
        if self.period is not None:
            py, pm = _time.split(_time.parse(self.period))
            month = self.df[(self.df[TIME] == py) & (self.df[MONTH] == pm)].dropna(subset=["anomaly"])
            if len(month):
                low = month.sort_values("anomaly").head(3)
                lines.append(f"In {self.period}, {int((month['anomaly'] < 0).sum()):,} of {len(month):,} units "
                             f"were below their baseline (median {self._v(month['anomaly'].median())}); the "
                             "largest falls were in " + "; ".join(
                                 f"{n}, {self._v(a)}" for n, a in zip(low[NAME], low["anomaly"], strict=True))
                             + ".")
        if self.n_zero:
            lines.append(f"{self.n_zero:,} unit-months with a value or a baseline of 0 have no anomaly: the logarithm "
                         "of 0 does not exist.")
        if self.n_crossing:
            lines.append(f"{self.n_crossing:,} unit-months are compared with a baseline on the other side of a break "
                         "in the series (`crosses_break`): their anomaly mixes the change with the break.")
        return "\n\n".join([*lines, _ASSOC_NOTE])

    def _v(self, x: float) -> str:
        """An anomaly in the result's measure, with the percentage change a log difference stands for."""
        if self.measure == "percent":
            return f"{x:+.1f}, {_as_change(x)}"
        return f"{x:+.2f} SD"

    def _overall(self) -> pd.DataFrame:
        g = self.df.groupby([TIME, MONTH])["anomaly"]
        return pd.DataFrame({"median": g.median()}).reset_index()


def anomalies(data, variable: str, *, baseline=3, measure: str = "percent", period=None, by: str | None = None,
              first=None, last=None, title: str | None = None, ref: str | None = None) -> AnomaliesResult:
    """Each month of a monthly variable against the same calendar month in baseline years.

    The anomaly of a unit in a month compares its value with the mean of the same
    calendar month (all Septembers, say) in the baseline years, so the seasons do not
    show as anomalies: what remains are shocks (a lockdown, fires, a gap in the
    observations) and growth since the baseline.

    Parameters
    ----------
    data
        A monthly dataset id, or a monthly panel with ``geo_id``, ``year`` and ``month``
    variable
        The numeric column (levels: the percent anomaly takes its logarithm)
    baseline
        An integer N: each month against the same month in the N previous years (a
        rolling baseline, at least one of them with data). Or two years, ``(2017, 2019)``:
        every month against the same month in those years (a fixed baseline)
    measure
        ``"percent"``: 100 × (ln value − ln baseline), in log points: close to a percentage
        change for small changes (−30 is 26% below, +30 is 35% above; the reading gives
        both); months with a value or baseline of 0 have none. ``"z"``: the
        difference in standard deviations of the baseline months (needs three baseline
        years with data)
    period
        A month (``"2020-09"``) to map instead of the heatmap of every month
    by
        Summaries per group: a column of the table, or a coarser scale of its units
    first, last
        The first and last month (or year) to report (default: every month with a
        baseline); the baseline may use earlier years
    title
        The figure title

    Notes
    -----
    A month compared with a baseline on the other side of a break in the series
    (``geo.breaks``), or with a baseline that includes a partial period, warns; the rows
    are marked in ``crosses_break``.

    Returns
    -------
    AnomaliesResult
        A result with ``.df`` (unit-months: ``value``, ``baseline``, ``n_baseline``,
        ``anomaly``, ``crosses_break``), ``.summary`` (months: the ``median`` anomaly
        across units, ``share_below``, ``n_units``), ``.fig`` (a heatmap of the median
        anomaly by year and month, lines per group with ``by``, or a map of ``period``),
        ``.worst`` and ``.best`` months, ``.notes`` and ``.interpret()``.
    """
    if measure not in ("percent", "z"):
        raise ValueError(f"measure must be 'percent' or 'z', not {measure!r}")
    df = _monthly_panel(data, variable, by, "anomalies", ref)
    label = resolve_label(df, variable)
    by_label = resolve_label(df, by) if by is not None else None
    rows = df.dropna(subset=[variable] + ([by] if by is not None else []))
    have = _inputs.years(rows, variable)
    if not have:
        raise ValueError(f"No months with data for {variable!r}")
    year, month = _year_month(rows[TIME])
    frame = pd.DataFrame({ENTITY: rows[ENTITY].to_numpy(), "_y": year, MONTH: month,
                          "value": rows[variable].to_numpy(dtype=float)})
    wide = frame.pivot_table(index=[ENTITY, MONTH], columns="_y", values="value", aggfunc="mean")
    wide = wide.reindex(columns=range(int(year.min()), int(year.max()) + 1))
    if isinstance(baseline, bool) or not (isinstance(baseline, int | np.integer) or
                                          (isinstance(baseline, list | tuple) and len(baseline) == 2)):
        raise ValueError("baseline must be a number of previous years (3) or two years, e.g. (2017, 2019)")
    if isinstance(baseline, int | np.integer):
        n = int(baseline)
        if n < 1:
            raise ValueError("baseline must be at least one previous year")
        if measure == "z" and n < 3:
            raise ValueError("measure='z' needs a baseline of at least three years")
        years_t = wide.T
        base = years_t.rolling(n, min_periods=1).mean().shift(1).T
        count = years_t.notna().astype(float).rolling(n, min_periods=1).sum().shift(1).T
        spread = years_t.rolling(n, min_periods=min(2, n)).std().shift(1).T
        text = f"the mean of the same calendar month in the {n} previous year{'s' if n > 1 else ''}"
        fixed = None
    else:
        a, b = (_time.parse(v) for v in baseline)
        if not all(isinstance(v, int) for v in (a, b)) or a > b:
            raise ValueError(f"baseline must be two years, first then last, e.g. (2017, 2019), not {baseline!r}")
        cols = [c for c in wide.columns if a <= c <= b]
        if not cols:
            raise ValueError(f"No years with data between {a} and {b}")
        if measure == "z" and len(cols) < 3:
            raise ValueError("measure='z' needs a baseline of at least three years")
        base = pd.DataFrame({c: wide[cols].mean(axis=1) for c in wide.columns})
        count = pd.DataFrame({c: wide[cols].notna().sum(axis=1).astype(float) for c in wide.columns})
        spread = pd.DataFrame({c: wide[cols].std(axis=1) for c in wide.columns})
        text = f"the mean of the same calendar month in {a}–{b}" if a != b else f"the same calendar month of {a}"
        fixed = (a, b)

    def long(table: pd.DataFrame, name: str) -> pd.Series:
        return table.stack(future_stack=True).rename(name)

    merged = frame.set_index([ENTITY, MONTH, "_y"])
    stacked = pd.concat([long(base, "baseline"), long(count, "n_baseline"), long(spread, "_sd")], axis=1)
    stacked.index = stacked.index.set_names([ENTITY, MONTH, "_y"])
    merged = merged.join(stacked, how="left").reset_index()
    merged["n_baseline"] = merged["n_baseline"].fillna(0).astype(int)
    merged.loc[merged["n_baseline"] == 0, "baseline"] = np.nan
    if measure == "percent":
        ok = (merged["value"] > 0) & (merged["baseline"] > 0)
        merged["anomaly"] = np.where(ok, 100 * (np.log(merged["value"].where(ok)) - np.log(merged["baseline"]
                                                                                           .where(ok))), np.nan)
    else:
        ok = (merged["n_baseline"] >= 3) & (merged["_sd"] > 0)
        merged["anomaly"] = np.where(ok, (merged["value"] - merged["baseline"]) / merged["_sd"], np.nan)
    merged["_t"] = _time.decimal(merged["_y"], merged[MONTH])
    reported = sorted(merged.loc[merged["baseline"].notna(), "_t"].unique())
    if first is not None or last is not None:
        reported = _time.window(reported, first, last, monthly=True)
    if not reported:
        raise ValueError("No month has a baseline: give a later first month or another baseline")
    merged = merged[merged["_t"].isin(reported)].copy()
    n_zero = int((merged["baseline"].notna() & merged["anomaly"].isna()).sum()) if measure == "percent" else 0

    # breaks between each month and its baseline years
    notes: list[str] = []
    if fixed is None:
        lo = _time.decimal(merged["_y"] - int(baseline), merged[MONTH])
        hi = merged["_t"]
    else:
        start, end = _time.decimal(fixed[0], merged[MONTH]), _time.decimal(fixed[1], merged[MONTH])
        lo, hi = np.minimum(start, merged["_t"]), np.maximum(end, merged["_t"])
    crossing = pd.Series(False, index=merged.index)
    spans: list[tuple[float, float]] = []
    entries = _owner_breaks(df, variable, ref)
    for entry in entries:
        if entry.get("kind") == "partial" or not entry.get("between"):
            continue
        a_pt = _time._point(entry["between"][0], True, "old")
        b_pt = _time._point(entry["between"][1], True, "new")
        hit = (lo <= a_pt + _EPS) & (hi >= b_pt - _EPS) & merged["baseline"].notna()
        if hit.any():
            i = hit.idxmax()
            spans.append((float(lo[i]), float(hi[i])))
            if not entry.get("adjusted"):
                crossing |= hit
    for a_, b_ in spans:
        notes += _time.check_breaks(df, variable, [a_, b_], how="pair", monthly=True, what="anomalies", ref=ref,
                                    stacklevel=3)
    partial_months = [_time.parse(p) for e in entries if e.get("kind") == "partial" for p in e.get("periods", [])
                      if isinstance(_time.parse(p), float)]
    used = set()
    for p in partial_months:                    # a partial month among the baseline months
        py, pm = _time.split(p)
        hit = (merged[MONTH] == pm) & merged["baseline"].notna()
        if fixed is not None:
            hit &= fixed[0] <= py <= fixed[1]
        else:
            hit &= (merged["_y"] > py) & (merged["_y"] - int(baseline) <= py)
        if hit.any():
            used.add(p)
            crossing |= hit
    if used:
        notes += _time.check_breaks(df, variable, [min(used)], how="pair", monthly=True,
                                    what="anomalies (a baseline month)", ref=ref, stacklevel=3)
    notes = list(dict.fromkeys(notes))
    merged["crosses_break"] = crossing.to_numpy()

    groups = rows.drop_duplicates(ENTITY).set_index(ENTITY)
    out = pd.DataFrame({ENTITY: merged[ENTITY], NAME: merged[ENTITY].map(groups[NAME]).astype(str)})
    if by is not None:
        out[by] = merged[ENTITY].map(groups[by])
    out[TIME] = merged["_y"].astype(int)
    out[MONTH] = merged[MONTH].astype(int)
    for c in ("value", "baseline", "n_baseline", "anomaly", "crosses_break"):
        out[c] = merged[c].to_numpy()
    out = out.sort_values([ENTITY, TIME, MONTH]).reset_index(drop=True)

    def summarise(frame: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
        g = frame.dropna(subset=["anomaly"]).groupby(keys)["anomaly"]
        return pd.DataFrame({"median": g.median(), "share_below": g.apply(lambda s: float((s < 0).mean())),
                             "n_units": g.count()}).reset_index()

    overall = summarise(out, [TIME, MONTH])
    summary = overall if by is None else summarise(out, [by, TIME, MONTH])
    if overall.empty:
        raise ValueError("No month has an anomaly: every value or baseline is missing or 0")
    w, bst = overall.loc[overall["median"].idxmin()], overall.loc[overall["median"].idxmax()]

    def lab(row) -> str:
        return _time.label(_time.decimal(int(row[TIME]), int(row[MONTH])), True)

    shown_first, shown_last = _time.label(reported[0], True), _time.label(reported[-1], True)
    unit_text = "log points" if measure == "percent" else "SD"
    title_text = title if title is not None else f"{label}: anomalies"
    shown_period = None
    if period is not None:
        p, note = _time.resolve(period, reported, True)
        if note:
            notes.append(note)
        shown_period = _time.label(p, True)
        py, pm = _time.split(p)
        one = out[(out[TIME] == py) & (out[MONTH] == pm)].dropna(subset=["anomaly"])
        panel = one[[ENTITY, NAME, TIME, MONTH, "anomaly"]].copy()
        panel.attrs = {k: v for k, v in df.attrs.items() if k == SCALE_KEY}
        from .plot import map as _map
        # the colour range covers 95% of the units, so a few extreme ones do not wash out the rest
        reach = float(np.nanpercentile(np.abs(panel["anomaly"]), 95)) if len(panel) else 1.0
        fig = _map(panel, "anomaly", year=shown_period,
                   title=title if title is not None else f"{label}: anomaly in {_time.long_label(p, True)}",
                   color_continuous_scale=active_diverging_scale(), range_color=(-reach, reach))
    elif by is None:
        grid = overall.pivot(index=TIME, columns=MONTH, values="median").reindex(columns=range(1, 13))
        reach = float(np.nanmax(np.abs(grid.to_numpy()))) if grid.notna().any().any() else 1.0
        fig = go.Figure(go.Heatmap(z=grid.to_numpy(), x=list(_ABBR), y=[str(y) for y in grid.index],
                                   colorscale=active_diverging_scale(), zmid=0, zmin=-reach, zmax=reach,
                                   colorbar={"title": {"text": unit_text}},
                                   hovertemplate="%{x} %{y}<br>median anomaly: %{z:.1f}<extra></extra>"))
        apply_default_layout(fig, title=title_text,
                             subtitle=f"Median across units of each month against {text}")
        fig.update_xaxes(title_text="Month")
        fig.update_yaxes(title_text="Year", autorange="reversed", type="category")
    else:
        fig = go.Figure()
        for k, group in enumerate(dict.fromkeys(summary[by])):
            part = summary[summary[by] == group]
            x = [_month_date(_time.decimal(y, m)) for y, m in zip(part[TIME], part[MONTH], strict=True)]
            fig.add_trace(go.Scatter(x=x, y=part["median"], mode="lines", name=str(group),
                                     line={"color": color_for(k), "width": 2},
                                     hovertemplate=f"<b>{group}</b>, %{{x|%b %Y}}<br>median: %{{y:.1f}}"
                                                   "<extra></extra>"))
        fig.add_hline(y=0, line={"dash": "dot", "color": "rgba(0,0,0,0.45)", "width": 1})
        apply_default_layout(fig, title=title_text,
                             subtitle=f"Median across units of each month against {text}, by {by_label}",
                             legend={"title": {"text": by_label}})
        fig.update_xaxes(title_text="Month", type="date")
        fig.update_yaxes(title_text=f"Anomaly ({unit_text})")
    out.attrs = {k: v for k, v in df.attrs.items() if k == SCALE_KEY}
    return AnomaliesResult(df=out, summary=summary, fig=fig, var=variable, by=by, measure=measure,
                           baseline=text, first=shown_first, last=shown_last, worst=lab(w),
                           worst_value=float(w["median"]), worst_share_below=float(w["share_below"]),
                           best=lab(bst), best_value=float(bst["median"]), n_units=int(out[ENTITY].nunique()),
                           n_zero=n_zero, n_crossing=int(out["crosses_break"].sum()), label=label,
                           period=shown_period, by_label=by_label, notes=tuple(notes))


__all__ = ["AnomaliesResult", "SeasonalityResult", "anomalies", "seasonality"]
