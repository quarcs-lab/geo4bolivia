"""Moving data between spatial scales.

- ``aggregate`` goes *up* a nested hierarchy (e.g. municipality -> province
  -> country) using the published crosswalks and per-variable rules.
- ``overlay`` moves data between scales that do not nest (grids, custom zones,
  historical boundaries) by area-weighted interpolation.
"""

from __future__ import annotations

import warnings

import geopandas as gpd
import numpy as np
import pandas as pd

from . import _time, io, metadata, project
from .scales import ancestors

# Equal-area projection from project.yaml, so areas and overlay weights are exact
EQUAL_AREA_CRS = project.equal_area_crs()
RULES = ("sum", "mean", "min", "max", "weighted_mean:<field>", "none")


def _scale_of(df: pd.DataFrame, ref: str | None = None, scale: str | None = None) -> str:
    """The scale (map) of a table's units: ``scale``, the one the table records, or the one its IDs fit."""
    return io.table_scale(df, scale, ref)


def _resolve_rules(variables, dataset, rules, ref=None, scale=None):
    resolved = dict(metadata.aggregation_rules(dataset, scale, ref=ref)) if dataset else {}
    resolved.update(rules or {})
    missing = [v for v in variables if resolved.get(v, "none") == "none"]
    if missing:
        raise ValueError(
            f"No aggregation rule for: {', '.join(missing)}. Pass rules={{'{missing[0]}': 'mean'}} "
            f"(one of {', '.join(RULES)}) or leave these variables out with variables=[...]."
        )
    for v in variables:
        r = resolved[v]
        if not (r in ("sum", "mean", "min", "max") or r.startswith("weighted_mean:")):
            raise ValueError(f"Unknown rule {r!r} for {v!r}; use one of {', '.join(RULES)}")
    return {v: resolved[v] for v in variables}


def _fetch_weights(data: pd.DataFrame, rule: dict, dataset: str | None, source: str, keys: list[str],
                   ref: str | None) -> pd.DataFrame:
    """Join the weights of ``weighted_mean`` rules that the data lacks, from the dataset
    named for them in the metadata's ``geo:weights`` (e.g. census population)."""
    needed = {r.split(":", 1)[1] for r in rule.values() if r.startswith("weighted_mean:")}
    needed -= set(data.columns)
    if not needed or not dataset:
        return data
    pointers = metadata.weight_sources(dataset, ref)
    for w in sorted(needed):
        holder = pointers.get(w, dataset)
        try:
            available = [f["name"] for f in metadata.fields(holder, source, ref)]
        except KeyError:              # the holder is not published at this scale
            continue
        if w not in available:
            continue
        extra = io.load(holder, scale=source, variables=w, ref=ref)
        on = [k for k in keys if k in extra.columns]
        if "year" in keys and "year" in extra.columns:
            missing = sorted(set(data["year"]) - set(extra["year"]))
            if missing:
                warnings.warn(f"Weight {w!r} ({holder}) has no values for {missing}; those years get no "
                              f"weighted means.", stacklevel=3)
        data = data.merge(extra[on + [w]], on=on, how="left")
    return data


def _owner(df: pd.DataFrame) -> str | None:
    """The one dataset a table's columns come from, as ``load`` records it (``None`` if several or none)."""
    found = set(_time.datasets_of(df).values())
    return found.pop() if len(found) == 1 else None


def _same_values(df: pd.DataFrame, dataset: str, scale: str, variables: list[str], keys: list[str],
                 ref: str | None) -> list[str]:
    """The ``variables`` whose values in ``df`` are the dataset's own (as published at ``scale``)."""
    try:
        own = io.load(dataset, scale=scale, variables=variables, ref=ref)
    except (KeyError, ValueError):
        return []
    joined = df[keys + variables].merge(own[keys + variables], on=keys, how="left", suffixes=("", "__own"),
                                        indicator=True)
    if (joined["_merge"] != "both").any():
        return []
    same = []
    for v in variables:
        a = pd.to_numeric(joined[v], errors="coerce").to_numpy(dtype=float)
        b = pd.to_numeric(joined[f"{v}__own"], errors="coerce").to_numpy(dtype=float)
        if np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[~np.isnan(a)], b[~np.isnan(b)], rtol=1e-9,
                                                                    atol=0.0):
            same.append(v)
    return same


def aggregate(df: pd.DataFrame, to, dataset: str | None = None, rules: dict | None = None,
              variables=None, weights: pd.DataFrame | None = None, map: str | None = None,
              ref: str | None = None, *, published: bool | None = None) -> pd.DataFrame:
    """Aggregate a panel up to a coarser, nested scale (or to several at once).

    Parameters
    ----------
    df
        Panel with ``geo_id``, optionally ``year`` (and ``month``), and variable columns
    to
        Target scale id, or a list of them (e.g. ``["department", "country"]``),
        each containing the source scale (see ``geo.ancestors``)
    dataset
        Take each variable's ``geo:aggregation`` rule from this dataset's metadata
        (default: the dataset the table comes from, as ``load`` records it)
    rules
        Explicit rules that override the metadata, e.g. ``{"y": "weighted_mean:pop"}``; a
        variable named here is computed by its rule, not taken from published values
        (unless ``published=True``)
    variables
        Variables to aggregate (default: every numeric column except ids and year,
        leaving out, with a warning, those without a rule)
    weights
        Extra columns to join on ``geo_id`` (and ``year`` if present) for
        ``weighted_mean`` rules whose weight is not already in ``df``. When the dataset's
        metadata names where a weight lives (``geo:weights``, e.g. census population),
        it is loaded automatically.
    map
        The scale (map) of ``df``'s units, needed only when their geo IDs belong to several
        maps and the table does not record which (``load`` records it)
    published
        Some datasets publish their own values at coarser scales (computed from the source
        pixels, so exact, and including statistics that no rule can aggregate, such as a
        Gini index). ``None`` (default) takes a published value for a variable, unit and
        period when the table holds the dataset's own values at its native scale and every
        unit of the target, and ``rules`` does not name the variable; other values are
        computed by the rules. ``True`` requires published values (an error when a variable
        has none); ``False`` always computes.

    Returns
    -------
    pandas.DataFrame
        One row per target unit (and period) with ``n_units``, the number of
        source units with data for at least one of the variables, and ``coverage``, their share of all the source
        units in the target (1.0 when every unit has data). Both describe the table: a
        published value covers the whole target whatever they say. With a list of targets,
        the results are stacked with a ``scale`` column. ``attrs["geo:published"]`` lists
        the variables that took published values.
    """
    if not isinstance(to, str):
        parts = []
        for target in to:
            part = aggregate(df, target, dataset=dataset, rules=rules, variables=variables, weights=weights, map=map,
                             ref=ref, published=published)
            part.insert(1, "scale", target)
            parts.append(part)
        out = pd.concat(parts, ignore_index=True)
        published_vars = sorted({v for part in parts for v in part.attrs.get("geo:published", [])})
        out.attrs = {"geo:published": published_vars}       # several scales: no single geo:scale
        return out
    source = _scale_of(df, ref, map)
    if to == source:
        return df.copy()
    if to not in ancestors(source, ref):
        raise ValueError(f"{source!r} units do not nest in {to!r}; use geo.overlay() instead.")
    if published not in (None, True, False):
        raise TypeError("published must be None, True or False")

    keys = ["geo_id", *_time.keys(df)]
    owner = dataset or _owner(df)
    # the dataset's own values at the target, when it publishes them and the table is at its native scale
    target_res = None
    if owner and published is not False:
        try:
            native = metadata.resource(owner, ref=ref)["geo:scale"]
            target_res = metadata.resource(owner, to, ref) if native == source else None
        except KeyError:
            target_res = None
    if published is True and target_res is None:
        raise ValueError(f"{owner or 'This table'!r} publishes no values at {to!r} for {source!r} data; "
                         "use published=None or False")
    at_target = ({f["name"] for f in target_res["schema"]["fields"] if f.get("geo:role", "variable") == "variable"}
                 if target_res else set())
    if variables is None:
        # every numeric column except ids and source keys (asdf_id, ...); variables without
        # a rule are skipped with a warning (unless the dataset publishes them at the target)
        not_variables = {f["name"] for f in metadata.fields(owner, ref=ref)
                         if f.get("geo:role", "variable") != "variable"} if owner else set()
        variables = [c for c in df.columns if c not in keys and c != "geometry" and c not in not_variables
                     and not c.endswith("_id") and pd.api.types.is_numeric_dtype(df[c])
                     and c not in ("n_units", "coverage")]
        known = dict(metadata.aggregation_rules(owner, ref=ref)) if owner else {}
        known.update(rules or {})
        if owner or rules:
            skipped = [v for v in variables if known.get(v, "none") == "none" and v not in at_target]
            if skipped and len(skipped) < len(variables):
                warnings.warn(f"No aggregation rule for {skipped}; left out. Pass rules= to include them.",
                              stacklevel=2)
                variables = [v for v in variables if v not in skipped]
    elif isinstance(variables, str):
        variables = [variables]
    else:
        variables = list(variables)
    only_there = [v for v in variables if v not in df.columns]
    if only_there and not set(only_there) <= at_target:
        raise ValueError(f"No column(s) {[v for v in only_there if v not in at_target]} in the table")

    in_table = [v for v in variables if v in df.columns]
    same = set(_same_values(df, owner, source, [v for v in in_table if v in at_target], keys, ref)) \
        if target_res is not None else set()
    if published is None:              # an explicit rule asks for the computed value
        same -= set(rules or {})
    same |= set(only_there)            # fields the dataset publishes at the target only (e.g. within-group parts)
    if published is True:
        lacking = [v for v in variables if v not in same]
        if lacking:
            raise ValueError(f"published=True: {lacking} have no published values at {to!r}, or the table's "
                             "values are not the dataset's own")
    known_rules = dict(metadata.aggregation_rules(owner, ref=ref)) if owner else {}
    known_rules.update(rules or {})
    computable = [v for v in in_table if v not in same or known_rules.get(v, "none") != "none"]
    rule = _resolve_rules([v for v in computable], owner, rules, ref)

    data = df.drop(columns="geometry", errors="ignore")
    if weights is not None:
        on = [k for k in keys if k in weights.columns]
        data = data.merge(weights[[c for c in weights.columns if c in on or c not in data.columns]], on=on, how="left")
    data = _fetch_weights(data, rule, owner, source, keys, ref)
    full = io.crosswalk(source, to, ref=ref)[["geo_id_from", "geo_id_to"]]
    totals = full.groupby("geo_id_to")["geo_id_from"].nunique()
    data = data.merge(full, left_on="geo_id", right_on="geo_id_from", how="left")
    if data["geo_id_to"].isna().any():
        bad = data.loc[data["geo_id_to"].isna(), "geo_id"].unique()[:5]
        raise ValueError(f"Units missing from the {source}->{to} crosswalk: {list(bad)}")

    group = ["geo_id_to"] + keys[1:]
    # the source units that contributed: those with data for at least one of the variables
    present = [v for v in variables if v in data.columns]
    has_data = data[present].notna().any(axis=1) if present else pd.Series(True, index=data.index)
    out = data.groupby(group)["geo_id"].nunique().rename("n_units").to_frame()
    complete = out["n_units"] == out.index.get_level_values(0).map(totals).to_numpy()   # every unit of the target
    out["n_units"] = data[has_data].groupby(group)["geo_id"].nunique().reindex(out.index).fillna(0).astype(int)
    for var, r in rule.items():
        g = data.groupby(group)
        if r == "sum":
            out[var] = g[var].sum(min_count=1)
        elif r in ("mean", "min", "max"):
            out[var] = getattr(g[var], r)()
        else:
            w = r.split(":", 1)[1]
            if w not in data.columns:
                raise ValueError(f"Weight {w!r} for {var!r} is not in the data; pass it via weights= "
                                 f"(a table with geo_id{', year' if 'year' in keys else ''} and {w!r})")
            ok = data[var].notna() & data[w].notna()
            num = (data[var] * data[w]).where(ok).groupby([data[c] for c in group]).sum(min_count=1)
            den = data[w].where(ok).groupby([data[c] for c in group]).sum(min_count=1)
            out[var] = num / den
    used: list[str] = []
    if same:
        top = io.load(owner, scale=to, variables=sorted(same), ref=ref).rename(columns={"geo_id": "geo_id_to"})
        top = top.set_index(group).reindex(out.index)
        for var in variables:
            if var not in same:
                continue
            values = top[var].where(complete)
            out[var] = values.combine_first(out[var]) if var in out.columns else values
            if bool(values.notna().any()):
                used.append(var)
        if published is True and not complete.all():
            raise ValueError(f"published=True: the table lacks some units of {to!r}, whose published values "
                             "would not describe it")
    out = out.reset_index().rename(columns={"geo_id_to": "geo_id"})
    out["coverage"] = out["n_units"] / out["geo_id"].map(totals)
    out = out[["geo_id", *keys[1:], *variables, "n_units", "coverage"]]
    out.attrs[io.SCALE_KEY] = to
    out.attrs["geo:published"] = used
    if owner:
        _time.record(out, owner, variables)
    return out


def _as_target(target, id_col: str) -> gpd.GeoDataFrame:
    if isinstance(target, str):
        return io.boundaries(target)[["geo_id", "geometry"]]
    if id_col not in target.columns:
        raise ValueError(f"Target GeoDataFrame needs an id column {id_col!r}")
    return target[[id_col, "geometry"]].rename(columns={id_col: "geo_id"})


def overlay_weights(source, target, id_col: str = "geo_id") -> pd.DataFrame:
    """Area of every source-target intersection, in an equal-area projection.

    Parameters
    ----------
    source, target
        Scale ids, or GeoDataFrames with ``id_col`` and polygons
    id_col
        The id column of GeoDataFrame inputs

    Returns
    -------
    pandas.DataFrame
        Columns ``geo_id_from``, ``geo_id_to``, ``area_km2``, ``share_of_from`` (the
        part of the source unit inside the target) and ``share_of_to``.
    """
    src = _as_target(source, id_col).to_crs(EQUAL_AREA_CRS)
    tgt = _as_target(target, id_col).to_crs(EQUAL_AREA_CRS)
    src["area_from"] = src.area
    tgt["area_to"] = tgt.area
    pieces = gpd.overlay(src.rename(columns={"geo_id": "geo_id_from"}),
                         tgt.rename(columns={"geo_id": "geo_id_to"}), how="intersection", keep_geom_type=True)
    pieces["area"] = pieces.area
    pieces = pieces.groupby(["geo_id_from", "geo_id_to"], as_index=False).agg(
        area=("area", "sum"), area_from=("area_from", "first"), area_to=("area_to", "first"))
    pieces["share_of_from"] = pieces["area"] / pieces["area_from"]
    pieces["share_of_to"] = pieces["area"] / pieces["area_to"]
    pieces["area_km2"] = pieces["area"] / 1e6
    return pieces[["geo_id_from", "geo_id_to", "area_km2", "share_of_from", "share_of_to"]]


def overlay(df: pd.DataFrame, target, extensive=(), intensive=(), source=None,
            id_col: str = "geo_id") -> pd.DataFrame:
    """Area-weighted interpolation of a panel onto non-nested units.

    Parameters
    ----------
    df
        Panel with ``geo_id``, optionally ``year``, and the variables
    target
        A scale id or a GeoDataFrame with ``id_col`` and polygons (e.g. a grid)
    extensive
        Counts/totals (population, GDP): split by the share of each
        source unit's area falling in the target, then summed
    intensive
        Rates/averages (GDP per capita, HDI): area-weighted mean over
        the parts of source units inside the target
    source
        The source scale or GeoDataFrame (default: inferred from ``geo_id``)

    Notes
    -----
    Assumes values are spread uniformly within each source unit. Returns one row
    per target unit (and year), with ``geo_id`` holding the target ids.
    """
    extensive, intensive = list(extensive), list(intensive)
    if not extensive and not intensive:
        raise ValueError("Name the variables to move: extensive=[...] and/or intensive=[...]")
    w = overlay_weights(source if source is not None else _scale_of(df), target, id_col)
    keys = ["year"] if "year" in df.columns else []
    data = df.drop(columns="geometry", errors="ignore").merge(
        w, left_on="geo_id", right_on="geo_id_from", how="inner")
    group = ["geo_id_to", *keys]
    parts = []
    for var in extensive:
        parts.append((data[var] * data["share_of_from"]).groupby([data[c] for c in group]).sum(min_count=1).rename(var))
    for var in intensive:
        ok = data[var].notna()
        num = (data[var] * data["area_km2"]).where(ok).groupby([data[c] for c in group]).sum(min_count=1)
        den = data["area_km2"].where(ok).groupby([data[c] for c in group]).sum(min_count=1)
        parts.append((num / den).rename(var))
    out = pd.concat(parts, axis=1).reset_index().rename(columns={"geo_id_to": "geo_id"})
    return out
