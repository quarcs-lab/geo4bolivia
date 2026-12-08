"""Build your own datasets: link, combine, extract from rasters, check and save.

These functions work anywhere, including Google Colab without a clone of the
repository. A typical workflow::

    mine = geo.link(my_table, scale="province", on="Province")    # names/codes -> geo_id
    geo.check(mine, scale="province")                             # same rules as the published data
    both = geo.combine(["<dataset>", "<dataset>"], scale="province", extra=[mine])  # one panel
    lights = geo.zonal("viirs_2020.tif", scale="province", year=2020, name="ntl")   # raster -> units
    geo.save(both, "my_panel", scale="province", variables={...})  # data/my_panel/: files, datapackage, README
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from . import _time, io, metadata, project, store
from .aggregate import aggregate
from .scales import ancestors, scales_of
from .scales import get as get_scale
from .scales import scales as registry

# --- link: attach geo_id to any table --------------------------------------------------

def normalize(text) -> str:
    """Comparable form of a unit name: no accents, case, spaces or punctuation."""
    if pd.isna(text):
        return ""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _candidates(units: pd.DataFrame) -> list[str]:
    skip = {"scale", "parent_id", "area_km2"} | {c for c in units.columns
                                                 if re.search(r"_id(_\d{4})?$", c) and c != "geo_id"}
    return [c for c in units.columns if c not in skip and units[c].notna().any()]


def link(df: pd.DataFrame, scale: str, on: str, key: str = "auto", errors: str = "raise",
         ref: str | None = None) -> pd.DataFrame:
    """Attach ``geo_id`` to a table that identifies units by name or by a source code.

    Parameters
    ----------
    df
        Your table (one row per unit, or per unit and year)
    scale
        Scale of your units, e.g. ``"province"`` (see ``geo.scales()``)
    on
        The column of ``df`` that identifies the unit
    key
        The column of ``geo.units(scale)`` to match against: ``"name"``, a
        source code column of ``geo.units(scale)`` (e.g. ``"gid"`` for GADM codes), or
        ``"auto"``: the name and code column matching most values, with the others
        filling the gaps (so mixed spellings from different sources still link).
        ``"auto"`` leaves out the integer codes whose names end in ``_id`` (and
        ``_id_<year>``), which are easily confused with other numbers: name them, e.g.
        ``key="mun_id"``. Matching ignores
        accents, case, spaces and punctuation ("BântéayMéanchey" = "Banteay Meanchey").
        A value shared by several units (two municipalities with the same name) is
        ambiguous and links to none of them: link such units by a code instead.
    errors
        ``"raise"`` (default), ``"warn"`` or ``"ignore"`` for values that match no unit
        or are ambiguous

    Returns
    -------
    pandas.DataFrame
        A copy of ``df`` with ``geo_id`` as its first column.
    """
    units = io.units(scale, ref=ref)
    if units.empty:
        raise ValueError(f"No units at scale {scale!r}; active scales: {', '.join(registry(active_only=True))}")
    values = df[on].map(normalize)
    columns = _candidates(units) if key == "auto" else [key]
    ranked, ambiguous = [], {}
    for col in columns:
        if col not in units.columns:
            raise KeyError(f"geo.units({scale!r}) has no column {col!r}; try one of {_candidates(units)}")
        lookup = units.dropna(subset=[col])
        keys = lookup[col].map(normalize)
        shared = keys.groupby(keys).transform("size") > 1          # e.g. two "San Javier"
        for k, ids_ in lookup.loc[shared, "geo_id"].groupby(keys[shared]):
            ambiguous.setdefault(k, set()).update(ids_)
        mapping = dict(zip(keys[~shared], lookup.loc[~shared, "geo_id"]))
        mapping.pop("", None)
        ranked.append((int(values.isin(mapping).sum()), col, mapping))
    ranked.sort(key=lambda r: -r[0])
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0] > 0:
        a, b = ranked[0], ranked[1]
        shared = values[values.isin(a[2]) & values.isin(b[2])]
        if (shared.map(a[2]) != shared.map(b[2])).any():
            raise ValueError(f"{on!r} matches both {a[1]!r} and {b[1]!r} equally well, but some of its values name "
                             f"different units in them (two lists of the same codes, e.g. before and after a "
                             f"renumbering); pass key={a[1]!r} or key={b[1]!r}")
    best = ranked[0][1]
    ids = pd.Series(pd.NA, index=df.index, dtype="object")
    for hits, _, mapping in ranked:      # best column first, the others fill the gaps
        if hits:
            ids = ids.fillna(values.map(mapping))
    out = df.copy()
    out.insert(0, "geo_id", ids)
    unlinked = out["geo_id"].isna() & df[on].notna()
    unclear = unlinked & values.isin(ambiguous)
    if unclear.any() and errors != "ignore":
        shown = [f"{v!r} ({', '.join(sorted(ambiguous[normalize(v)]))})"
                 for v in sorted(set(df.loc[unclear, on].astype(str)))[:10]]
        message = (f"{unclear.sum()} row(s) of {on!r} name several {scale} units and were not linked: "
                   f"{', '.join(shown)}. Link them by a code (key=...) instead.")
        if errors == "raise":
            raise ValueError(message)
        warnings.warn(message, stacklevel=2)
    missing = sorted(set(df.loc[unlinked & ~unclear, on].astype(str)))
    if missing and errors != "ignore":
        known = units[best].dropna().astype(str).tolist()
        hints = [f"{m!r} (did you mean {difflib.get_close_matches(m, known, n=1, cutoff=0.6)[0]!r}?)"
                 if difflib.get_close_matches(m, known, n=1, cutoff=0.6) else repr(m) for m in missing[:10]]
        message = (f"{len(missing)} value(s) of {on!r} match no {scale} {best!r}: {', '.join(hints)}. "
                   f"Fix them, e.g. df[{on!r}] = df[{on!r}].replace({{...}}), or pass errors='warn'.")
        if errors == "raise":
            raise ValueError(message)
        warnings.warn(message, stacklevel=2)
    return out


# --- check: the same rules the published datasets follow -------------------------------

def check(df: pd.DataFrame, scale: str | None = None, time: str | None = "year",
          ref: str | None = None) -> list[str]:
    """Problems that would stop ``df`` from being a valid panel at ``scale`` (empty list = OK).

    Checks: a ``geo_id`` column, ids known at the scale, one row per unit (and
    year, and month for monthly data) and integer years (and months, 1 to 12).

    Parameters
    ----------
    df
        Your panel, e.g. from ``geo.link``
    scale
        Its scale (default: inferred from ``geo_id``)
    time
        The year column, or ``None`` for a cross-section
    """
    problems = []
    if "geo_id" not in df.columns:
        return ["no geo_id column: use geo.link() first"]
    ids = df["geo_id"].dropna()
    if df["geo_id"].isna().any():
        problems.append(f"{df['geo_id'].isna().sum()} rows without geo_id")
    if scale is None:
        unrecognised = [i for i in ids.drop_duplicates() if not scales_of(i)]
        if unrecognised:
            problems.append(f"geo_id matching no scale's id pattern: {unrecognised[:5]}")
            return problems
        try:
            found = io.table_scales(df.dropna(subset=["geo_id"]), ref=ref)
        except ValueError as exc:
            return [*problems, str(exc)]
        if len(found) != 1:
            return problems + [f"ids from several scales: {sorted(found)}"]
        scale = found[0]
    unknown = sorted(set(ids) - set(io.units(scale, ref=ref)["geo_id"]))
    if unknown:
        problems.append(f"geo_id not found at scale {scale!r}: {unknown[:5]}")
    keys = ["geo_id"] + ([time] if time and time in df.columns else [])
    if time == "year" and "month" in df.columns:          # monthly data: one row per unit and month
        keys.append("month")
        if not pd.api.types.is_integer_dtype(df["month"]):
            problems.append("'month' is not an integer column")
        elif not df["month"].between(1, 12).all():
            problems.append("'month' has values outside 1-12")
    if df.duplicated(keys).any():
        problems.append(f"{df.duplicated(keys).sum()} duplicate rows for {keys}")
    if time and time in df.columns and not pd.api.types.is_integer_dtype(df[time]):
        problems.append(f"{time!r} is not an integer column")
    if time and time not in df.columns:
        problems.append(f"no {time!r} column (pass time=None for a cross-section)")
    return problems


# --- combine: several datasets on one scale ---------------------------------------------

def combine(datasets, scale: str, years=None, extra=(), rules: dict | None = None,
            ref: str | None = None) -> pd.DataFrame:
    """Merge datasets into one panel at ``scale``, aggregating finer ones up.

    Parameters
    ----------
    datasets
        Dataset ids, or ``{dataset: [variables]}`` to pick variables
    scale
        Target scale; each dataset must be published at it or nest in it
    years
        As in ``geo.load``
    extra
        Your own panels (with ``geo_id`` and ``year``) at ``scale``. Tables are joined on
        the time columns both have, so annual data repeat across the months of monthly data
    rules
        Aggregation rules overriding the metadata, ``{variable: rule}``

    Notes
    -----
    Variables without an aggregation rule (``none``) are dropped, with a warning,
    when a dataset has to be aggregated. Clashing column names get the dataset
    id as a prefix (``<dataset>_<column>``). Weighted means fetch their weights as
    ``geo.aggregate()`` does (``geo:weights`` in the metadata).
    """
    picks = datasets if isinstance(datasets, dict) else {d: None for d in datasets}
    frames: list[tuple[str, pd.DataFrame]] = []
    for ds, variables in picks.items():
        native = metadata.resource(ds, ref=ref)["geo:scale"]
        published = [r["geo:scale"] for r in metadata.package(ds, ref)["resources"]]
        at = scale if scale in published else native
        df = io.load(ds, scale=at, years=years, variables=variables, ref=ref)
        if at != scale:
            if scale not in ancestors(at, ref):
                raise ValueError(f"{ds!r} is published at {at!r}, which does not nest in {scale!r}. "
                                 f"Use geo.overlay() to move it, then pass the result in extra=.")
            have = dict(metadata.aggregation_rules(ds, at, ref), **(rules or {}))
            candidates = [v for v in metadata.variables(ds, at, ref) if v in df.columns]
            df = df[["geo_id", *_time.keys(df), *candidates]]
            keep = [v for v in candidates if have.get(v, "none") != "none"]
            dropped = [v for v in candidates if v not in keep]
            if dropped:
                warnings.warn(f"{ds}: no aggregation rule for {dropped}; dropped. Pass rules= to keep them.",
                              stacklevel=2)
            df = aggregate(df, to=scale, dataset=ds, rules=rules, variables=keep, ref=ref).drop(
                columns=["n_units", "coverage"])
        frames.append((ds, df))
    frames += [(f"extra{i}", df) for i, df in enumerate(extra, 1)]
    seen: dict[str, int] = {}
    for _, df in frames:
        for c in df.columns:
            seen[c] = seen.get(c, 0) + 1
    out = None
    owners: dict[str, str] = {}        # column -> dataset, which labels and the break checks read
    for name, df in frames:
        recorded = {c: name for c in df.columns} if name in picks else _time.datasets_of(df)
        renamed = {c: f"{name}_{c}" for c in df.columns if seen[c] > 1 and c not in ("geo_id", "year", "month")}
        owners.update({renamed.get(c, c): ds for c, ds in recorded.items()
                       if c in df.columns and c not in ("geo_id", "year", "month")})
        df = df.rename(columns=renamed)
        # the time keys both sides have: an annual table joined to a monthly one repeats across the months
        on = ["geo_id", *[k for k in ("year", "month") if k in df.columns and (out is None or k in out.columns)]]
        out = df if out is None else out.merge(df, on=on, how="outer")
    out = out.sort_values([c for c in ("geo_id", "year", "month") if c in out.columns]).reset_index(drop=True)
    out.attrs = {io.SCALE_KEY: scale}
    if owners:
        out.attrs[_time.DATASETS_KEY] = owners
    return out


# --- zonal: summarise a raster over units -----------------------------------------------

ZONAL_STATS = ("sum", "mean", "min", "max", "median", "count")


def zonal(raster, scale, stats=("sum", "mean"), name: str = "value", year: int | None = None,
          band: int = 1, all_touched: bool = False, ref: str | None = None) -> pd.DataFrame:
    """Summarise a raster (GeoTIFF path or URL) over the units of a scale.

    Parameters
    ----------
    raster
        Path or URL of a raster, or ``{year: path}`` for an annual series
    scale
        A scale id, or a GeoDataFrame with ``geo_id`` and polygons
    stats
        Any of ``sum``, ``mean``, ``min``, ``max``, ``median``, ``count``
    name
        Prefix of the output columns (``name_sum``, ``name_mean``, ...)
    year
        Year to record when ``raster`` is a single file
    all_touched
        Count every pixel a unit touches (default: pixel centres inside)

    Notes
    -----
    Needs ``rasterio``: in Colab, ``!pip install -q "geo4bolivia[raster]"``.
    Pixels are not split at unit edges, so use a fine raster, or
    ``all_touched=True`` for very small units. Nodata pixels are ignored.
    """
    try:
        import rasterio
        from rasterio.mask import mask as rio_mask
    except ImportError as exc:  # pragma: no cover
        raise ImportError(f'zonal() needs rasterio: !pip install -q "{project.PACKAGE}[raster]"') from exc
    bad = [s for s in stats if s not in ZONAL_STATS]
    if bad:
        raise ValueError(f"Unknown stats {bad}; use {ZONAL_STATS}")
    if isinstance(raster, dict):
        return pd.concat([zonal(path, scale, stats, name, y, band, all_touched, ref) for y, path in raster.items()],
                         ignore_index=True)
    shapes = io.boundaries(scale, ref=ref) if isinstance(scale, str) else scale
    rows = []
    with rasterio.open(raster) as src:
        shapes = shapes.to_crs(src.crs) if src.crs else shapes
        for gid, geom in zip(shapes["geo_id"], shapes.geometry):
            row = {"geo_id": gid}
            try:
                data, _ = rio_mask(src, [geom], crop=True, filled=False, indexes=band, all_touched=all_touched)
                values = data.compressed().astype("float64")
                values = values[np.isfinite(values)]
            except ValueError:            # unit outside the raster
                values = np.array([])
            for s in stats:
                if s == "count":
                    row[f"{name}_count"] = int(values.size)
                else:
                    row[f"{name}_{s}"] = float(getattr(np, s)(values)) if values.size else np.nan
            rows.append(row)
    out = pd.DataFrame(rows)
    if year is not None:
        out.insert(1, "year", int(year))
    return out


# --- save: write a dataset in the repository's format -----------------------------------

_TYPES = {"i": "integer", "u": "integer", "f": "number", "b": "boolean"}


def save(df: pd.DataFrame, name: str, scale: str, directory=".", title: str | None = None,
         description: str = "", variables: dict | None = None, sources=(), citation: str | None = None,
         license: str = "CC-BY-4.0") -> dict:
    """Save a panel exactly like the published datasets, ready to share or contribute.

    Parameters
    ----------
    df
        A valid panel (see ``geo.check``)
    name
        The dataset id: lowercase letters, digits, ``-`` or ``_``
    scale
        Its scale
    directory
        Where to write ``data/<name>/`` (default: the current folder)
    title, description
        What the dataset is
    variables
        ``{column: {"label", "description", "unit", "aggregation", "source"}}``
    sources
        Titles or ``{"title", "path"}`` dicts of the sources, cited first (as APA strings, ideally);
        a dict can set ``"geo:role": "intermediary"`` to be cited after the dataset
    citation
        The recommended citation of the dataset itself; it is cited after the original
        sources (``sources``) and before any others
    license
        An SPDX license id (default ``CC-BY-4.0``)

    Notes
    -----
    Writes the dataset's folder, laid out like the published datasets:
    ``<directory>/data/<name>/<scale>/<name>.csv`` and ``.parquet``,
    ``<directory>/data/<name>/datapackage.json`` (Frictionless) and
    ``<directory>/data/<name>/README.md`` (its variables, files and citations). Describe each
    variable in ``variables``: ``{"pop": {"label": "Population", "description":
    "Sum of WorldPop 100 m population over the unit", "unit": "people",
    "aggregation": "sum", "source": "WorldPop"}}``. The ``label`` is a readable
    name for plots; the description says how the variable was built. The
    aggregation rule (``sum``, ``mean``, ``weighted_mean:<field>``, ``none``, ...)
    tells ``geo.aggregate()`` how to move the variable to coarser scales.

    Returns the datapackage as a dict.
    """
    problems = check(df, scale)
    if problems:
        raise ValueError("Fix these first:\n- " + "\n- ".join(problems))
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
        raise ValueError("name must be lowercase letters, digits, '-' or '_' (it becomes a file name)")
    variables = variables or {}
    keys = ["geo_id", *_time.keys(df)]
    df = df.drop(columns="geometry", errors="ignore")
    df = df[keys + [c for c in df.columns if c not in keys]].sort_values(keys).reset_index(drop=True)
    sc = get_scale(scale)
    fields = [{"name": "geo_id", "title": f"{sc.label} ID", "type": "string",
               "description": f"{sc.label} geo ID", "geo:role": "id",
               "constraints": {"required": True, "pattern": sc.id_pattern}}]
    if "year" in df.columns:
        fields.append({"name": "year", "title": "Year", "type": "integer", "description": "Year",
                       "geo:role": "time",
                       "constraints": {"required": True}})
    if "month" in keys:
        fields.append({"name": "month", "title": "Month", "type": "integer", "description": "Month (1 to 12)",
                       "geo:role": "time", "constraints": {"required": True, "minimum": 1, "maximum": 12}})
    for col in df.columns[len(keys):]:
        info = variables.get(col, {})
        fields.append({"name": col, "title": info.get("label", col),
                       "type": _TYPES.get(df[col].dtype.kind, "string"),
                       "description": info.get("description", ""), "geo:unit": info.get("unit", ""),
                       "geo:aggregation": info.get("aggregation", "none"), "geo:source": info.get("source", "")})
    root = Path(directory)
    folder = f"data/{name}"
    csv_rel, pq_rel = f"{folder}/{scale}/{name}.csv", f"{folder}/{scale}/{name}.parquet"
    (root / csv_rel).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(root / csv_rel, index=False)
    df.to_parquet(root / pq_rel, index=False)
    years = [int(df["year"].min()), int(df["year"].max())] if "year" in df.columns else None
    package = {
        "name": name, "title": title or name, "description": description, "version": "1.0.0",
        "licenses": [{"name": license}],
        "sources": [{"geo:role": "original", **(s if isinstance(s, dict) else {"title": s})} for s in sources],
        "geo:categories": [], "geo:notes": [],
        "resources": [{
            "name": f"{name}-{scale}", "path": store.raw_url(csv_rel, project.config().get("default_ref", "main")),
            "format": "csv", "mediatype": "text/csv",
            "encoding": "utf-8", "geo:scale": scale, "geo:period": years,
            "geo:path": csv_rel, "geo:parquet": pq_rel,
            "schema": {"primaryKey": keys, "fields": fields},
        }],
    }
    if citation:
        package["geo:citation"] = citation
    (root / folder / "datapackage.json").write_text(json.dumps(package, indent=2, ensure_ascii=False) + "\n")
    (root / folder / "README.md").write_text(_readme(package, scale, len(df)))
    print(f"wrote {root / folder}/: datapackage.json, README.md, {scale}/{name}.csv and .parquet")
    return package


def _readme(package: dict, scale: str, rows: int) -> str:
    """A short README for a saved dataset's folder: what it is, its files, variables and citations."""
    name, res = package["name"], package["resources"][0]
    years = metadata.years_text(range(res["geo:period"][0], res["geo:period"][1] + 1)) if res["geo:period"] else "—"
    lines = [f"# {package['title']}", "", package["description"] or f"The dataset `{name}`.", "",
             f"- **Dataset id:** `{name}`", f"- **Scale:** {scale}", f"- **Years:** {years} ({rows:,} rows)", "",
             "| File | Format |", "| --- | --- |", f"| [`{scale}/{name}.csv`]({scale}/{name}.csv) | CSV |",
             f"| [`{scale}/{name}.parquet`]({scale}/{name}.parquet) | Parquet |",
             "| [`datapackage.json`](datapackage.json) | Metadata (Frictionless) |", "",
             "| Variable | Label | Description | Unit | Aggregation |", "| --- | --- | --- | --- | --- |"]
    for f in res["schema"]["fields"]:
        lines.append(f"| `{f['name']}` | {f.get('title', '')} | {f.get('description', '')} | "
                     f"{f.get('geo:unit', '')} | {f.get('geo:aggregation', '—')} |")
    sources = package.get("sources", [])
    cited = [s.get("title", "") for s in sources] + ([package["geo:citation"]] if package.get("geo:citation") else [])
    if cited:
        lines += ["", "## Cite", ""] + [f"{i}. {c}" for i, c in enumerate(metadata.citations(package), 1)]
    lines += ["", "## License", "", f"- {package['licenses'][0]['name']}"]
    return "\n".join(lines) + "\n"
