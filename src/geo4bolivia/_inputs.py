"""Preparing the inputs of the analysis functions.

Every analysis function accepts a dataset id or a panel (``geo_id``, ``year`` and
variables, e.g. from ``load``) and finds the rest itself: the units' names and labels
from the metadata, their boundaries from the units' scale, and queen contiguity weights
from those boundaries. Explicit ``gdf=`` and ``w=`` replace what would be found, so the
functions also run on data that are not in the project.

The functions here translate that into what the analysis engine (``_engine``) expects:
a plain DataFrame with the panel ids and labels declared, a GeoDataFrame keyed by
``geo_id``, and ``libpysal`` weights keyed the same way.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterable

import geopandas as gpd
import pandas as pd

from . import _time, io, project
from .io import SCALE_KEY

ENTITY, TIME, NAME = "geo_id", "year", "name"
_LABELS_KEY = "geo_labels"     # where the engine keeps the labels declared on a table (``_engine._labels``)
_NOTE_KEY = "geo_left_out"      # a note on the units ``spatial`` left out, passed on to the result
_NOTES_KEY = "geo_notes"        # other notes for the result (how a period was read, breaks in the series)


def as_list(value) -> list:
    """``None`` -> ``[]``; a string -> ``[string]``; anything else -> a list."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else list(value)


def _labels(df: pd.DataFrame, ref: str | None) -> dict[str, str]:
    """Metadata labels for the columns that have one (none when the metadata cannot be read)."""
    from .discover import labels
    try:
        return labels(df, ref=ref)
    except Exception:  # offline, or data that are not in the project
        return {}


def _with_names(df: pd.DataFrame, gdf, groups: list[str], ref: str | None) -> pd.DataFrame:
    """Add ``name`` (and group columns) when they are missing and can be found."""
    wanted = [g for g in groups if g not in df.columns]
    if NAME in df.columns and not wanted:
        return df
    if gdf is not None and NAME in getattr(gdf, "columns", []) and NAME not in df.columns and not wanted:
        return df.assign(**{NAME: df[ENTITY].map(gdf.set_index(ENTITY)[NAME]).fillna(df[ENTITY])})
    try:
        named = io.add_names(df, groups=wanted or None, ref=ref)
        return named if NAME not in df.columns else named.assign(**{NAME: df[NAME].to_numpy()})
    except Exception:
        if wanted:
            raise
        return df.assign(**{NAME: df[ENTITY].astype(str)})


def _distinct_groups(df: pd.DataFrame, ref: str | None) -> pd.DataFrame:
    """Group columns whose names repeat get the parent unit's name in brackets.

    A column named after a coarser scale holds that scale's unit names, and names can
    repeat (several provinces called the same in different departments). Grouping, fixed
    effects and clusters would then merge different units, so each repeated name is made
    distinct: ``"<name> (<name of the unit it lies in>)"``.
    """
    from .scales import ancestors
    if df.empty:
        return df
    try:
        scale = io.table_scales(df, ref=ref, strict=False)[0]
        coarser = [c for c in ancestors(scale, ref) if c in df.columns]
        if not coarser:
            return df
        own = io.units(scale, ref=ref).set_index(ENTITY)
        every = io.units(ref=ref)
        above = every[every["scale"].isin(ancestors(scale, ref))].set_index(ENTITY)   # unique IDs
    except Exception:                        # data that are not in the project
        return df
    for group in coarser:
        units_of_group = above[above["scale"] == group]
        names = units_of_group[NAME]
        repeated = names[names.duplicated(keep=False)]
        ids = df[ENTITY].map(own.get(f"{group}_id", pd.Series(dtype=object)))
        if repeated.empty or ids.isna().any() or not (df[group] == ids.map(names)).all():
            continue                         # nothing to do, or a column of the user's own
        distinct = names.copy()
        parent_names = units_of_group.loc[repeated.index, "parent_id"].map(above[NAME])
        distinct[repeated.index] = repeated + " (" + parent_names + ")"
        df = df.assign(**{group: ids.map(distinct)})
    return df


def _has_scale(dataset: str, scale: str, ref: str | None) -> bool:
    from . import metadata
    return any(r["geo:scale"] == scale for r in metadata.package(dataset, ref)["resources"])


def panel(data, variables=None, *, groups=None, gdf=None, numeric: bool = True, scale: str | None = None,
          ref: str | None = None) -> pd.DataFrame:
    """A dataset id or a frame, as a plain panel ready for the engine.

    Parameters
    ----------
    data
        A dataset id, or a table with ``geo_id`` (and ``year``), with or without geometry
    variables
        The columns the analysis needs; they must exist (and be numeric)
    groups
        Coarser scales whose unit names are needed as columns (e.g. ``"department"``)
    gdf
        Explicit boundaries, used for the units' names when the table has none
    scale
        The map (scale) of the units, the ``map=`` of the public functions: a dataset
        published on it is loaded there; otherwise the units are drawn on its boundaries.
        Default: the dataset's own map, or the one a table records (``load`` records it)

    Returns
    -------
    pandas.DataFrame
        A copy with ``name`` (and the groups), whose ``attrs`` declare the panel ids
        (``geo_id``, ``year``, ``name``), the labels of its columns for the engine and,
        when known, the units' map.
    """
    from ._engine._labels import set_labels
    from ._engine._panel import set_panel

    variables, groups = as_list(variables), as_list(groups)
    if scale is not None:
        from .scales import check
        check(scale, ref)
    if isinstance(data, str):
        native = scale if scale is not None and _has_scale(data, scale, ref) else None
        df = io.load(data, native, variables=variables or None, names=True, groups=groups or None, ref=ref)
        recorded = scale or df.attrs.get(SCALE_KEY)
    else:
        if not isinstance(data, pd.DataFrame):
            raise TypeError("data must be a dataset id or a DataFrame with a geo_id column")
        if ENTITY not in data.columns:
            raise ValueError(f"The table needs a {ENTITY!r} column (as returned by load)")
        recorded = scale or getattr(data, "attrs", {}).get(SCALE_KEY)
        df = pd.DataFrame(data).drop(columns="geometry", errors="ignore").copy()
        for key in (_time.FREQUENCY_KEY, _NOTES_KEY, _NOTE_KEY):     # what an earlier step recorded
            if key in data.attrs:
                df.attrs[key] = data.attrs[key]
        missing = [v for v in variables if v not in df.columns]
        if missing:
            raise ValueError(f"No column(s) {missing} in the table; it has {[c for c in df.columns if c != ENTITY]}")
        if recorded:
            df.attrs[SCALE_KEY] = recorded
        df = _with_names(df, gdf, groups, ref)
    if recorded:
        df.attrs[SCALE_KEY] = recorded
    owners = _time.datasets_of(data) if not isinstance(data, str) else _time.datasets_of(df)
    df = _time.to_decimal(df)       # monthly data: decimal years in ``year``, so every horizon is in years
    if owners:
        df.attrs[_time.DATASETS_KEY] = owners
    df = _distinct_groups(df, ref)
    if numeric:
        text = [v for v in variables if not pd.api.types.is_numeric_dtype(df[v])]
        if text:
            raise TypeError(f"Column(s) {text} must be numeric")
    df = df.reset_index(drop=True)
    set_panel(df, entity=ENTITY, time=TIME if TIME in df.columns else None, entity_name=NAME)
    # labels the user declared with ``labels(df, own=...)`` win over the metadata's
    own = dict(getattr(data, "attrs", {}).get(_LABELS_KEY) or {})
    set_labels(df, {**{k: v for k, v in _labels(df, ref).items() if k not in (ENTITY, NAME, TIME)}, **own})
    return df


def years(df: pd.DataFrame, variables=None) -> list:
    """The periods of a panel with data for every one of ``variables``, sorted: years, or decimal
    years for monthly data (``_time``); ``[]`` without a year column."""
    if TIME not in df.columns:
        return []
    return _time.periods(df, as_list(variables))


def monthly(df) -> bool:
    """A panel of monthly data (decimal years in ``year``)."""
    return _time.is_monthly(df)


def label(df, period) -> str:
    """A period as text: ``2024``, or ``2024-12`` for monthly data."""
    return _time.label(period, monthly(df))


def pick_period(df: pd.DataFrame, variables, year) -> tuple:
    """The period to analyse and a note on how it was read: the one asked for (checked; on monthly
    data a year is its last month with data), else the last with data; ``(None, None)`` without years."""
    have = years(df, variables)
    if not have:
        if year is not None and TIME not in df.columns:
            raise ValueError("The table has no year column, so year= cannot be used")
        if TIME in df.columns:
            raise ValueError(f"No year has data for {as_list(variables)}")
        return None, None
    if year is None:
        return have[-1], None
    return _time.resolve(year, have, monthly(df))


def pick_year(df: pd.DataFrame, variables, year):
    """The year (or month) to analyse: the one asked for (checked), else the last with data."""
    return pick_period(df, variables, year)[0]


def add_note(df: pd.DataFrame, note: str | None) -> None:
    """Record a note for the result of the analysis of ``df`` (``finish`` adds it)."""
    if note:
        df.attrs[_NOTES_KEY] = [*df.attrs.get(_NOTES_KEY, []), note]


def check_breaks(df: pd.DataFrame, variables, points, *, how: str = "pair", what: str = "This comparison",
                 ref: str | None = None) -> list[str]:
    """Warn when the periods compared cross a break in the series of the variables' dataset, and
    record the notes on ``df`` for the result (``finish``)."""
    notes = _time.check_breaks(df, variables, points, how=how, monthly=monthly(df), what=what, ref=ref,
                               stacklevel=4)
    for note in notes:
        add_note(df, note)
    return notes


def shapes(df: pd.DataFrame | None, gdf=None, *, scale: str | None = None, ids: Iterable | None = None,
           ref: str | None = None) -> gpd.GeoDataFrame:
    """The boundaries of the units of a panel, keyed by ``geo_id``.

    Parameters
    ----------
    df
        The panel whose units are needed (``None`` with ``scale`` or ``gdf``: every unit)
    gdf
        Explicit boundaries with a ``geo_id`` column (default: the project's, for the units' scale)
    scale
        The units' scale (default: inferred from ``geo_id``)
    ids
        Keep only these units (default: the units of ``df``)
    """
    from ._engine._geo import _GEO_KEY

    if ids is None and df is not None:
        ids = df[ENTITY].dropna().unique()
    if gdf is None:
        if scale is None:
            if df is None or not len(df):
                raise ValueError("Give a scale, boundaries (gdf=) or a table with units")
            scale = io.table_scale(df, ref=ref)
        # in the project's equal-area projection, so distances (nearest neighbours, distance
        # bands, kernels) are in metres without guessing a projection
        gdf = io.boundaries(scale, ref=ref).to_crs(project.equal_area_crs())
    elif not isinstance(gdf, gpd.GeoDataFrame) or ENTITY not in gdf.columns:
        raise ValueError(f"gdf must be a GeoDataFrame with a {ENTITY!r} column")
    else:
        scale = None                          # boundaries of the user's own
    out = gdf[[c for c in (ENTITY, NAME) if c in gdf.columns] + [gdf.geometry.name]]
    if ids is not None:
        out = out[out[ENTITY].isin(set(ids))]
        if out.empty:
            raise ValueError("None of the table's geo_id values is in the boundaries")
    out = out.reset_index(drop=True)
    if out.crs is None:
        out = out.set_crs("EPSG:4326")
    out.attrs[_GEO_KEY] = {"entity": ENTITY, "entity_name": NAME if NAME in out.columns else None}
    if scale is not None:
        out.attrs[SCALE_KEY] = scale
    return out


def on_map(w, gdf):
    """Weights whose description (``spec``, every result's ``w_spec``) names the map they were built on."""
    scale = getattr(gdf, "attrs", {}).get(SCALE_KEY)
    meta = getattr(w, "geo_meta", None)
    if scale and isinstance(meta, dict) and meta.get("spec") and f"(on {scale})" not in meta["spec"]:
        meta["spec"] = f"{meta['spec']} (on {scale})"
    return w


def spatial_weights(gdf: gpd.GeoDataFrame, w=None, *, method: str = "queen", **options):
    """The weights to use: the ones given, else contiguity (or ``method``) weights built from ``gdf``.

    Given weights that cover more units than ``gdf`` are restricted to its units (and
    standardized again), so they can be built once for a scale and reused on datasets
    that lack some units.
    """
    from ._engine._validation import AnalysisWarning
    from ._engine.weights import make_weights
    if w is None:
        # What the engine warns about here (an island attached to its nearest neighbour, the
        # projection used for distances) is recorded in the weights' description, which every
        # result carries as ``w_spec``: a default should not warn on every call.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", AnalysisWarning)
            return on_map(make_weights(gdf, method=method, entity=ENTITY, **options), gdf)
    ids = list(gdf[ENTITY])
    known = set(w.id_order)
    if set(ids) == known:
        return w
    absent = [i for i in ids if i not in known]
    if absent:
        raise ValueError(f"The weights lack {len(absent)} unit(s) of the data (e.g. {absent[:3]}); "
                         "build them with weights() on the same units")
    from ._engine._geo import _subset_spatial_weights
    spec = getattr(w, "geo_meta", {}).get("spec")
    sub = _subset_spatial_weights(w, ids)
    if spec:
        sub.geo_meta["spec"] = f"{str(spec).replace(f'n={w.n}', f'n={sub.n}')} (restricted from {w.n} units)"
    return sub


def one_year(df: pd.DataFrame):
    """The year (or month) of a panel that holds a single one (``None`` without a year column)."""
    have = years(df)
    return have[0] if len(have) == 1 else None


def spatial(data, variables=None, *, year=None, gdf=None, w=None, groups=None, weights: bool = True,
            scale: str | None = None, ref: str | None = None) -> tuple[pd.DataFrame, gpd.GeoDataFrame, object]:
    """The three inputs of a spatial analysis: the panel, its boundaries and its weights.

    Parameters
    ----------
    data, variables, groups, gdf, scale
        See ``panel`` (``scale`` is the public functions' ``map=``)
    year
        ``None`` or a year: keep that year only (the last with data for every
        variable when ``None``); ``"all"``: keep every year with data; a list of years:
        keep those
    w
        The weights to use (default: queen contiguity)
    weights
        ``False`` skips the weights (``None`` is returned in their place)

    Notes
    -----
    The panel keeps only the units with data for every variable in every year kept, the
    boundaries are restricted to those units, and the default weights are built on them:
    a unit without data is not a neighbour, and every table and statistic refers to the
    same set of units.
    """
    df = panel(data, variables, groups=groups, gdf=gdf, scale=scale, ref=ref)
    cols = as_list(variables)
    notes = []
    if TIME in df.columns:
        if isinstance(year, str) and year.lower() == "all":
            df = df[df[TIME].isin(years(df, cols))]        # a year without any data is not a year of the panel
        elif isinstance(year, list | tuple):
            picked = [pick_period(df, cols, y) for y in year]
            notes = [n for _, n in picked if n]
            df = df[df[TIME].isin([p for p, _ in picked])]
        else:
            chosen, note = pick_period(df, cols, year)
            notes = [note] if note else []
            df = df[df[TIME] == chosen]
    elif year is not None and not (isinstance(year, str) and year.lower() == "all"):
        raise ValueError("The table has no year column, so year= cannot be used")
    if cols:
        ok = df[cols].notna().all(axis=1)
        n_years = df[TIME].nunique() if TIME in df.columns else 1
        counts = ok.groupby(df[ENTITY]).sum()
        ids = counts.index[counts.to_numpy() == n_years]
        if not len(ids):
            raise ValueError(f"No unit has data for {cols} in every year kept ({years(df) or 'no years'})")
    else:
        ids = df[ENTITY].unique()
    geo = shapes(df, gdf, ids=ids, ref=ref)
    kept = df[df[ENTITY].isin(set(geo[ENTITY]))].reset_index(drop=True)
    kept.attrs = dict(df.attrs)
    for note in notes:
        add_note(kept, note)
    left_out = df[ENTITY].nunique() - kept[ENTITY].nunique()
    if left_out:
        when = years(kept)
        kept.attrs[_NOTE_KEY] = (
            f"{left_out} of {df[ENTITY].nunique()} units are left out: no data for {', '.join(cols) or 'the variables'}"
            + (f" in {label(kept, when[0])}" if len(when) == 1 else " in every year kept" if when else "")
            + ", or no boundary")
    return kept, geo, (spatial_weights(geo, w) if weights else None)

def finish(result, names: pd.Series | pd.DataFrame | None = None):
    """An engine result as the public functions return it.

    Its tables use the package's column names (``geo_id`` and ``year`` instead of the
    engine's ``entity`` and ``period``), and those with one row per unit get the unit
    ``name`` next to ``geo_id`` when ``names`` (a panel, or a Series indexed by
    ``geo_id``) is given. Its maps credit their basemap below the map (``_basemap.credit``).
    """
    import dataclasses

    from ._engine._basemap import credit_all

    out = _whole_years(result._public_view())
    for field in dataclasses.fields(out):
        credit_all(getattr(out, field.name))
    if names is None:
        return out
    if isinstance(names, pd.DataFrame):
        if monthly(names):                                # decimal years back to years and months
            changes = {f: _time.from_decimal(frame) for f, frame in out._frames().items() if TIME in frame.columns}
            if changes:
                out = dataclasses.replace(out, **changes)
        labels = names.attrs.get(_LABELS_KEY)
        if labels and isinstance(getattr(out, "df", None), pd.DataFrame):
            out.df.attrs[_LABELS_KEY] = dict(labels)      # the readings name variables by their labels
        extra = [n for n in [names.attrs.get(_NOTE_KEY), *names.attrs.get(_NOTES_KEY, [])] if n]
        if extra and isinstance(getattr(out, "notes", None), tuple | list):
            fresh = [n for n in dict.fromkeys(extra) if n not in out.notes]
            if fresh:
                out = dataclasses.replace(out, notes=(*fresh, *out.notes))
        if NAME not in names.columns:
            return out
        names = names.drop_duplicates(ENTITY).set_index(ENTITY)[NAME]
    changes = {}
    for field, frame in out._frames().items():
        if ENTITY in frame.columns and NAME not in frame.columns:
            frame = frame.copy()
            frame.insert(frame.columns.get_loc(ENTITY) + 1, NAME, frame[ENTITY].map(names))
            changes[field] = frame
    return dataclasses.replace(out, **changes) if changes else out


def _whole_years(result):
    """A result whose ``year`` columns hold whole numbers as integers (the engine may return floats or objects)."""
    import dataclasses

    changes = {}
    for field, frame in result._frames().items():
        if TIME not in frame.columns or pd.api.types.is_integer_dtype(frame[TIME]):
            continue
        numbers = pd.to_numeric(frame[TIME], errors="coerce")
        if numbers.notna().all() and (numbers % 1 == 0).all():
            changes[field] = frame.assign(**{TIME: numbers.astype(int)})
    return dataclasses.replace(result, **changes) if changes else result
