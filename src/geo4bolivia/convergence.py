"""Convergence: do lagging units catch up (beta), does dispersion fall (sigma), and do clubs form?"""

from __future__ import annotations

import dataclasses
import re
import warnings

import numpy as np
import pandas as pd

from . import _inputs, _time

ENTITY, TIME = _inputs.ENTITY, _inputs.TIME


def _keep(df: pd.DataFrame, rows) -> pd.DataFrame:
    """The selected rows, with the panel ids and labels that ``df`` declares."""
    out = df[rows].reset_index(drop=True)
    out.attrs = dict(df.attrs)
    return out


def _years(df: pd.DataFrame, variable: str, what: str) -> list[int]:
    """The years with data for ``variable``; an error when the table has no years."""
    if TIME not in df.columns:
        raise ValueError(f"{what} compares years, so the table needs a {TIME!r} column")
    have = _inputs.years(df, variable)
    if not have:
        raise ValueError(f"No rows with data for {variable!r}")
    return have


def _span(df: pd.DataFrame, variable: str, first, last, what: str) -> tuple:
    """The first and last period to use (checked) and the periods with data between them (on monthly
    data a year as ``first`` starts at its first month with data, as ``last`` ends at its last)."""
    have = _years(df, variable, what)
    monthly = _inputs.monthly(df)
    span = _time.window(have, first, last, monthly=monthly)
    if first is not None and last is not None and _time.parse(last) < _time.parse(first):
        raise ValueError(f"last ({last}) must not be before first ({first})")
    return span[0], span[-1], span


def _pair(df: pd.DataFrame, variable: str, first, last, what: str) -> tuple:
    """The two periods to compare: those given, else the first and last (on monthly data the same
    calendar month, the last month with data and that month in the earliest year with it)."""
    have = _years(df, variable, what)
    if len(have) < 2:
        raise ValueError(f"{what} compares two periods; {variable!r} has data for {_inputs.label(df, have[0])} only")
    a, b, notes = _time.pair(have, first, last, monthly=_inputs.monthly(df))
    if b < a:
        raise ValueError(f"last ({_inputs.label(df, b)}) must not be before first ({_inputs.label(df, a)})")
    for note in notes:
        _inputs.add_note(df, note)
    return a, b


def _positive(df: pd.DataFrame, variable: str, what: str) -> None:
    """Raise unless every value of ``variable`` is strictly positive."""
    bad = df[df[variable] <= 0]
    if len(bad):
        from .metadata import years_text
        raise ValueError(
            f"{what} takes the logarithm of the variable, so it needs a strictly positive variable in levels: "
            f"{variable!r} has {len(bad)} value(s) of zero or less (in "
            f"{_time.span_text(bad[TIME].unique(), True) if _inputs.monthly(df) else years_text(bad[TIME])}). "
            f"If {variable!r} is already a logarithm, pass its exponential instead; if its zeros are real "
            f"values (a unit without light, say), set them to missing first "
            f"(df[{variable!r}].where(df[{variable!r}] > 0)) and say how many units remain.")


def _logged(df: pd.DataFrame, variable: str, what: str) -> list[str]:
    """A warning (returned as a note) when the name or the label of ``variable`` says it is a logarithm."""
    from ._engine._labels import resolve_label
    from ._engine._validation import AnalysisWarning
    label = resolve_label(df, variable)
    if not (re.search(r"(^|_)(ln|log)(_|$)", variable, re.I) or re.search(r"\b(ln|log|logarithm)\b", label, re.I)):
        return []
    note = (f"{variable!r} looks like a logarithm" + (f" ({label})" if label != variable else "")
            + f": {what} takes the logarithm itself, so pass the variable in levels (its exponential)")
    warnings.warn(note, AnalysisWarning, stacklevel=3)
    return [note]


def _long_enough(need: int, ref: str | None) -> str:
    """A sentence naming the project's datasets with at least ``need`` years ('' when none can be found)."""
    try:
        from . import io, metadata
        found = {}
        for row in io.datasets(ref).itertuples():
            years = metadata.resource_years(metadata.resource(row.dataset, row.scale, ref))
            if len(years) >= need:
                found.setdefault(row.dataset, row.years)
    except Exception:  # offline, or no catalog
        return ""
    if not found:
        return ""
    listed = [f"{dataset} ({years})" for dataset, years in found.items()]
    more = f" and {len(listed) - 8} more" if len(listed) > 8 else ""
    return f" Datasets with at least {need} years: {', '.join(listed[:8])}{more}."


def _too_short(what: str, why: str, need: int, variable: str, have: list, instead: str,
               ref: str | None, monthly: bool = False) -> ValueError:
    """The error for a panel with too few years for a method: what it needs, what the data have, where to go."""
    unit = "periods" if monthly else "years"
    return ValueError(
        f"{what} {why}, so it needs at least {need} {unit}; {variable!r} has {len(have)} "
        f"({_time.span_text(have, monthly)}).{_long_enough(need, ref)} {instead}")


def _balanced(df: pd.DataFrame, variable: str, years: list, what: str) -> tuple[pd.DataFrame, list[str]]:
    """The units observed in every one of ``years``, and a note on the units left out."""
    rows = df[df[TIME].isin(years) & df[variable].notna()]
    have = rows.groupby(ENTITY)[TIME].nunique()
    complete = set(have.index[have.to_numpy() == len(years)])
    seen = df[ENTITY].unique()         # every unit of the table, those without any value in the window too
    a, b = _inputs.label(df, years[0]), _inputs.label(df, years[-1])
    every = "month" if _inputs.monthly(df) else "year"
    if len(complete) < 2:
        raise ValueError(f"{what} needs at least 2 units with data for {variable!r} in every {every} from "
                         f"{a} to {b}; {len(complete)} of {len(seen)} have them. "
                         "Try a shorter window with first= and last=.")
    notes = []
    if len(complete) < len(seen):
        notes.append(f"{len(seen) - len(complete)} of {len(seen)} units were left out: no data for {variable!r} "
                     f"in every {every} from {a} to {b}")
    return _keep(df, df[TIME].isin(years) & df[ENTITY].isin(complete)), notes


def _finish(result, df: pd.DataFrame, notes: list[str]):
    """An engine result as the public functions return it, with whole years and this module's notes first."""
    out = _inputs.finish(result, df)
    changes = {}
    for field, frame in out._frames().items():
        if TIME in frame.columns and pd.api.types.is_float_dtype(frame[TIME]) and (frame[TIME] % 1 == 0).all():
            changes[field] = frame.astype({TIME: int})
    if notes:
        changes["notes"] = (*notes, *out.notes)
    return dataclasses.replace(out, **changes) if changes else out


def beta_convergence(data, variable: str, controls=None, *, first=None, last=None, model: str | None = None, w=None,
                     spatial: bool = False, weights=None, fixed_effects=None, vcov: str = "hetero",
                     draws: int = 10_000, seed: int = 12345,
                     min_obs: int = 10, title: str | None = None,
                     map: str | None = None, gdf=None, ref: str | None = None):
    """Beta-convergence: did the units that started lower grow faster between two years?

    Regresses each unit's average yearly log growth between ``first`` and ``last`` on the
    logarithm of its level in ``first``. A negative slope is convergence.

    Parameters
    ----------
    data
        A dataset id, or a panel with ``geo_id`` and ``year``, e.g. from ``load``
    variable
        A numeric, strictly positive column in levels (its logarithm is taken here,
        so do not pass a variable that is already a logarithm)
    controls
        Numeric column name or list of names, measured in ``first`` (conditional
        convergence). No controls by default. Columns enter as supplied, not logged.
        Only baseline values must be present. Compare specifications on the same
        units if missing controls or boundaries reduce the sample.
    first, last
        The two periods (default: the first and the last year with data; on monthly data,
        the same calendar month: the last month with data and that month in the earliest
        year with it). Years, or months on monthly data (``"2024-12"``)
    model
        ``None`` selects OLS unless ``spatial=True``. Or specify ``"ols"`` or a spatial
        model estimated on the boundaries' weights: ``"sar"``
        (spatial lag of growth), ``"sem"`` (spatial error), ``"slx"`` (spatial lags of the
        regressors) or ``"sdm"`` (spatial Durbin: both lags)
    w
        Spatial weights from ``weights`` for the spatial models (default: queen contiguity
        among the units in the estimation sample). Supplied weights are ID-aligned and
        retain their transform and relative edge weights after restriction. Use
        row-standardized weights for the spatial-lag models.
    spatial
        Enable the Spatial Durbin model when ``model`` is omitted. Incompatible
        with explicit ``model="ols"``; other explicit models retain precedence.
    weights
        Alias for ``w``; pass at most one.
    fixed_effects
        Column(s), or coarser scale(s) the units lie in (e.g. the scale above
        them), that enter as dummy variables
    vcov
        Standard errors of the OLS estimate: ``"hetero"`` (robust, HC1) or ``"iid"``
    draws
        Simulation draws behind the standard errors of the spatial models' impacts
    seed
        Makes the draws reproducible
    min_obs
        The fewest units the regression accepts
    title
        The figure title
    map
        The map (scale) the units are drawn on and their neighbours found, e.g. one of
        the project's municipal maps (default: the data's own map; needed only for a table
        whose units are on several maps and that does not record which, see ``geo.scales()``)
    gdf
        Boundaries to use instead of the project's (a GeoDataFrame with ``geo_id``).
        Boundaries are loaded only for the spatial models; with ``"ols"``, passing ``gdf``
        adds the growth map

    Returns
    -------
    result object
        A result with ``.beta_total`` (the slope; for the spatial models the total impact, next
        to ``.beta_direct`` and ``.beta_indirect``, the spillover), their standard errors
        ``.se_total``, ``.se_direct`` and ``.se_indirect``, ``.speed`` (of convergence, per
        year) and ``.half_life`` (years to close half of a gap), ``.rho`` and ``.lam`` (the
        spatial parameters), ``.r2``, ``.aic``, ``.n_obs``, ``.horizon`` (years between
        ``first`` and ``last``), ``.df`` (one row per unit: ``initial``, ``final``, ``growth``
        and the controls), ``.fig`` (growth against the initial log level, with the fitted
        line), ``.fig_conditional`` (the same with controls and fixed effects partialled out;
        ``None`` without them), ``.fig_map`` (the map of growth; ``None`` without
        boundaries), ``.gt`` and ``.summary`` (the estimates; the OLS column is always
        there), ``.impacts`` (spatial model effects for every regressor, with estimates,
        standard errors, two-sided normal Wald p-values and 5% significance flags;
        undefined tests are missing), ``.w_spec``,
        ``.notes`` and ``.interpret()``.
    """
    from ._engine import convergence as engine

    what = "beta_convergence"
    if not isinstance(spatial, (bool, np.bool_)):
        raise TypeError("spatial must be a boolean")
    if w is not None and weights is not None:
        raise ValueError("Pass only one of w and weights")
    if weights is not None:
        w = weights
    if model is None:
        model = "sdm" if spatial else "ols"
    elif spatial and model == "ols":
        raise ValueError("spatial=True is incompatible with model='ols'")
    if model not in engine._BETA_MODELS:
        raise ValueError(f"Unknown model {model!r}; choose from {list(engine._BETA_MODELS)}")
    controls, fixed = _inputs.as_list(controls), _inputs.as_list(fixed_effects)
    if variable in controls:
        raise ValueError("The outcome cannot also be a control")
    if len(set(controls)) != len(controls):
        raise ValueError("Control names must be unique")
    if set(controls) & set(fixed):
        raise ValueError("A column cannot be both a control and fixed effect")
    if isinstance(data, str):
        from . import metadata
        columns = {f["name"] for f in metadata.fields(data, ref=ref)}
    else:
        columns = set(getattr(data, "columns", []))
    groups = [f for f in fixed if f not in columns]       # coarser scales, added as columns of unit names
    if groups:
        from .scales import scales as registry
        try:
            known = set(registry(ref=ref))
        except Exception:  # offline, or data that are not in the project
            known = set()
        unknown = [g for g in groups if g not in known]
        if unknown:
            raise ValueError(f"fixed_effects {unknown}: no such column in the data, and no such scale"
                             + (f" (the scales are {sorted(known)})" if known else ""))
    df =_inputs.panel(data, [variable, *controls, *[f for f in fixed if f in columns]], groups=groups, gdf=gdf,
                      scale=map,
                       numeric=False, ref=ref)
    text = [v for v in [variable, *controls] if not pd.api.types.is_numeric_dtype(df[v])]
    if text:
        raise TypeError(f"Column(s) {text} must be numeric")

    first, last = _pair(df, variable, first, last, what)
    if first == last:
        raise ValueError(f"{what} compares two periods; first and last are both {_inputs.label(df, first)}")
    _inputs.check_breaks(df, [variable, *controls], [first, last], what=what, ref=ref)
    fa, la = _inputs.label(df, first), _inputs.label(df, last)
    start = df[df[TIME] == first].dropna(subset=[variable, *controls, *fixed])
    if controls:
        start = start.loc[np.isfinite(start[controls].to_numpy(dtype=float)).all(axis=1)]
    end = df[(df[TIME] == last) & df[variable].notna()]
    ids = set(start[ENTITY]) & set(end[ENTITY])
    seen = df[ENTITY].nunique()        # every unit of the table, those without any value too
    extra = f", and for {[*controls, *fixed]} in {fa}" if controls or fixed else ""
    if not ids:
        raise ValueError(f"No unit has data for {variable!r} in both {fa} and {la}{extra}")
    notes = [f"growth between {fa} and {la}"]
    if len(ids) < seen:
        notes.append(f"{seen - len(ids)} of {seen} units were left out: no data for {variable!r} in both "
                     f"{fa} and {la}{extra}")
    df = _keep(df, df[TIME].isin([first, last]) & df[ENTITY].isin(ids))
    _positive(df, variable, what)
    notes += _logged(df, variable, what)

    geo = None
    if model != "ols":
        df, geo, w = _inputs.spatial(df, variable, year=[first, last], gdf=gdf, scale=map, w=w, ref=ref)
        if len(geo) < len(ids):
            notes.append(f"{len(ids) - len(geo)} of {len(ids)} units were left out: they are not in the boundaries")
    elif gdf is not None:
        geo = _inputs.shapes(df, gdf, scale=map, ref=ref)
    res = engine.analyze_beta_convergence(
        df, variable, controls or None, entity=ENTITY, time=TIME, start=first, end=last, model=model, gdf=geo,
        w=w if model != "ols" else None, fixed_effects=fixed or None, vcov=vcov, n_draws=draws, seed=seed,
        min_obs=min_obs, title=title)
    return _finish(res, df, notes)


def sigma_convergence(data, variable: str, *, first=None, last=None, vcov: str = "hetero",
                      title: str | None = None, ref: str | None = None):
    """Sigma-convergence: does the dispersion of a variable across units fall over time?

    Measures the dispersion of the logarithm of ``variable`` in every year, on the units
    observed in all of them. With two years it reports the observed change; with three
    or more usable years it can estimate a trend. A negative trend is convergence.

    Parameters
    ----------
    data
        A dataset id, or a panel with ``geo_id`` and ``year``, e.g. from ``load``
    variable
        A numeric, strictly positive column in levels (its logarithm is taken here)
    first, last
        The first and last year (or month, ``"2024-12"``) to use (default: every period
        with data). At least two are required; a trend needs three positive, finite
        dispersions. On monthly data the trend is per year
    vcov
        Standard errors of the trend: ``"hetero"`` (robust, HC1) or ``"iid"``
    title
        The figure title

    Returns
    -------
    result object
        A result with ``.std_slope`` (the trend of the log standard deviation per year:
        negative when dispersion falls), ``.std_se``, ``.std_pvalue`` and ``.std_r2``, the
        same for the Gini index (``.gini_slope``...) and the coefficient of variation
        (``.cv_slope``...), ``.n_units``, ``.n_periods``, ``.df`` (one row per year:
        ``n_units``, ``mean``, ``std``, ``gini`` and ``cv`` of the logarithm), ``.fig``
        (dispersion over time), ``.gt``, ``.summary`` (one row per measure), ``.notes`` and
        ``.interpret()``. With two years the figure shows markers only, the trend
        statistics are NaN, and the summary adds ``initial``, ``final``, ``change``
        (final minus initial), and ``direction`` (fell, rose, unchanged, or unavailable).
    """
    from ._engine import convergence as engine

    what = "sigma_convergence"
    df = _inputs.panel(data, variable, ref=ref)
    first, last, years = _span(df, variable, first, last, what)
    if len(years) < 2:
        raise _too_short(what, "compares dispersion over time", 2, variable, years,
                         "Use at least two different years with data.", ref, _inputs.monthly(df))
    _inputs.check_breaks(df, variable, years, how="span", what=what, ref=ref)
    df, notes = _balanced(df, variable, years, what)
    _positive(df, variable, what)
    notes += _logged(df, variable, what)
    res = engine.analyze_sigma_convergence(df, variable, entity=ENTITY, time=TIME, start=first, end=last, vcov=vcov,
                                           title=title)
    return _finish(res, df, notes)


def convergence_clubs(data, variable: str, *, first=None, last=None, log: bool = False, hp_filter: bool = True,
                      hp_lambda: float | None = None, trim: float = 0.3, tcrit: float = -1.65, cr: float = 0.0,
                      increment: float = 0.05, max_cr: float = 3.0, fraction: float = 0.0, adjust: bool = False,
                      merge: str = "ps", draw_map: bool = True, tiles: str | None = "carto-positron",
                      title: str | None = None,
                      map: str | None = None, gdf=None, ref: str | None = None):
    """Convergence clubs (Phillips and Sul): do all units converge, or do groups of them?

    Tests whether the units' paths converge (the log t test) and, when they do not, sorts
    the units into clubs that converge among themselves, on the units observed in every year.

    Parameters
    ----------
    data
        A dataset id, or a panel with ``geo_id`` and ``year``, e.g. from ``load``
    variable
        The numeric column to analyse, used as given: pass a logarithm, or set ``log``
    first, last
        The first and last year (or month) to use (default: every period with data). The
        periods in between must all be there: at least 6 of them at the default ``trim``
    log
        Take the logarithm of ``variable`` first (it must then be strictly positive)
    hp_filter
        Analyse each unit's Hodrick-Prescott trend instead of its raw path
    hp_lambda
        The filter's smoothing. Default: 400 for yearly data, as Phillips and Sul use, and
        129 600 for monthly data, the usual monthly value (Ravn and Uhlig's rule applied to
        their yearly 6.25). The monthly counterpart of 400 under the same rule,
        400 × 12⁴ ≈ 8.3 million, smooths much more; pass it to match a yearly analysis
    trim
        The share of the first years that the log t regression leaves out
    tcrit
        The t-statistic above which convergence is not rejected (-1.65: the 5% level)
    cr, increment, max_cr
        The threshold for adding a unit to a club's core group, the step
        by which it is raised while the club fails the test, and its ceiling
    fraction
        Sort the units by their mean over the last ``1 - fraction`` of the years
        instead of the last year (0)
    adjust
        Add the units to a club one at a time (Schnurbus et al.) instead of raising ``cr``
    merge
        Join neighbouring clubs that converge together: ``"ps"`` (until none do),
        ``"single"`` (one pass) or ``"none"``
    draw_map
        Draw the map of the clubs (``False``: no boundaries are loaded)
    tiles
        The basemap style (``None``: no basemap)
    title
        The figure title
    map
        The map (scale) the units are drawn on and their neighbours found, e.g. one of
        the project's municipal maps (default: the data's own map; needed only for a table
        whose units are on several maps and that does not record which, see ``geo.scales()``)
    gdf
        Boundaries to use instead of the project's (a GeoDataFrame with ``geo_id``)

    Returns
    -------
    result object
        A result with ``.n_clubs``, ``.n_divergent`` (units in no club), ``.converged`` (all
        units form one club), ``.global_tstat`` and ``.global_beta`` (the log t test on all
        units), ``.n_units``, ``.n_periods``, ``.membership`` (one row per unit with its
        ``club``; 0 = in no club), ``.summary`` and ``.gt`` (one row per club with its test),
        ``.df`` (one row per unit and year: ``value``, the ``relative`` path and ``club``),
        ``.fig`` (the clubs' average paths), ``.fig_paths`` (every unit's path),
        ``.fig_clubs`` (one panel per club), ``.fig_map`` (the map of the clubs; ``None``
        without boundaries), ``.notes`` and ``.interpret()``.
    """
    from ._engine import clubs as engine

    what = "convergence_clubs"
    if not 0.0 < trim < 1.0:
        raise ValueError(f"trim must be between 0 and 1; got {trim}")
    df = _inputs.panel(data, variable, gdf=gdf, scale=map, ref=ref)
    first, last, years = _span(df, variable, first, last, what)
    left = len(years) - engine._sround(trim * len(years))          # the engine's rule: years left after the trim
    if left < 4:
        need = next(n for n in range(4, 10_000) if n - engine._sround(trim * n) >= 4)
        why = f"follows the units' paths over time (its log t regression leaves out the first {trim:.0%} of the years)"
        instead = ("A smaller trim needs fewer years. " if len(years) >= 4 and need > 4 else "") + (
            "With two years, use beta_convergence (catching up) or inequality (dispersion).")
        raise _too_short(what, why, need, variable, years, instead, ref, _inputs.monthly(df))
    _inputs.check_breaks(df, variable, years, how="span", what=what, ref=ref)
    if hp_lambda is None:
        hp_lambda = 129_600.0 if _inputs.monthly(df) else 400.0
    df, notes = _balanced(df, variable, years, what)
    if log:
        from ._engine._labels import resolve_label, set_labels
        _positive(df, variable, f"{what} with log=True")
        df[variable] = np.log(df[variable].to_numpy(dtype=float))
        set_labels(df, {variable: f"log {resolve_label(df, variable)}"})

    geo = None
    if draw_map:
        try:
            geo = _inputs.shapes(df, gdf, scale=map, ref=ref)
        except Exception as error:
            if gdf is not None:
                raise
            notes.append(f"no map: the units' boundaries could not be found ({error}); pass gdf=")
    res = engine.analyze_convergence_clubs(
        df, variable, entity=ENTITY, time=TIME, gdf=geo, hp_filter=hp_filter, hp_lambda=hp_lambda, trim=trim,
        tcrit=tcrit, cr=cr, increment=increment, max_cr=max_cr, fraction=fraction, adjust=adjust, merge=merge,
        tiles=tiles, title=title)
    return _finish(res, df, notes)


__all__ = ["beta_convergence", "convergence_clubs", "sigma_convergence"]
