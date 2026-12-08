"""Dataset metadata: one Frictionless Data Package per dataset, ``data/<dataset>/datapackage.json``.

Every dataset has a folder of its own: ``data/<dataset>/`` holds its datapackage, its
generated README and one subfolder per map or scale with the files
(``data/<dataset>/<scale>/<dataset>.csv`` and ``.parquet``). ``data/index.json`` lists the
dataset ids. Each package lists one resource per spatial scale the dataset is published at.
GDO-specific information lives in ``geo:``-prefixed properties:

- package: ``geo:categories``, ``geo:notes``, ``geo:notebooks``,
  ``geo:weights`` (``{"population": "sdg"}``: the dataset that holds each weight a
  ``weighted_mean:<field>`` rule names when the field is not in this dataset;
  ``geo.aggregate()`` and ``geo.combine()`` load it from there),
  ``geo:map`` (the headline map: ``{"variable", "year"[, "scale", "classify": "log",
  "panels": [first, last]]}``; ``panels`` draws the page map as one panel per period; on
  monthly data the periods are months, ``"2024-12"``), ``geo:updated``,
  ``geo:wide`` (the variables of the wide files and of ``load(wide=True)``, default: all;
  a resource may carry its own), ``geo:breaks`` (breaks in the series: ``[{"kind": "seam" |
  "step" | "partial", "between": [last old period, first new period] | "periods": [...],
  "label", "description", "fields": [fnmatch patterns], "adjusted": true}]``; the functions
  that compare periods warn when they cross one, see ``geo.breaks``),
  ``"retired"`` in ``data/index.json`` (``{"<old id>": {"replaced_by", "ref"}}``)
- source: ``geo:role`` (``original`` | ``intermediary``), ``geo:creator``,
  ``geo:homepage``, ``geo:license`` (``{"name", "title", "path"}``, the license of
  the source itself) and ``geo:attribution`` (the credit text the source asks for)
- resource: ``geo:scale``, ``geo:period`` ([first, last] year), ``geo:years``
  (every year with rows, e.g. ``[2012, 2024]`` for a two-period panel), ``geo:units``
  (number of units with rows), ``geo:path`` (CSV path in the repo,
  ``data/<dataset>/<scale>/<dataset>.csv``), ``geo:parquet``,
  ``geo:source_geometry``, ``geo:compress`` (``true``: the CSV is published gzipped,
  ``.csv.gz``, and the Stata file zipped, ``.dta.zip``). The build writes ``geo:period``,
  ``geo:years`` and ``geo:units`` from the data and, for monthly data (a ``month`` column),
  ``geo:frequency: "monthly"`` and ``geo:months`` (first and last month, ``"YYYY-MM"``).
- field: ``geo:unit``, ``geo:source``, ``geo:role`` (``id`` | ``time`` |
  ``source_key`` | ``variable``), ``geo:aggregation`` (``sum`` | ``mean`` |
  ``min`` | ``max`` | ``weighted_mean:<field>`` | ``none``) and, when a panel stores
  values at nominal years, ``geo:reference_years`` (``{"2012": "2008", "2024":
  "average 2022–2024"}``: the actual years behind each stored year)

Standard Frictionless properties carry the rest: each field's ``title`` is its
label for plots and its ``description`` says how it was built; the package's
``licenses`` is the license of the published files.
"""

from __future__ import annotations

import json
from functools import cache

from . import project, store

INDEX = "data/index.json"   # list of dataset ids, so remote clients can discover them


def package_path(dataset: str) -> str:
    """Where a dataset's datapackage lives in the data repository."""
    return f"data/{dataset}/datapackage.json"


def _index(ref: str | None = None) -> dict:
    return json.load(store.open_binary(INDEX, ref))


@cache
def dataset_ids(ref: str | None = None) -> tuple[str, ...]:
    return tuple(_index(ref)["datasets"])


def retired(ref: str | None = None) -> dict[str, dict]:
    """``{old id: {"replaced_by", "ref"}}``: datasets that were removed, and where they went."""
    return dict(_index(ref).get("retired") or {})


@cache
def package(dataset: str, ref: str | None = None) -> dict:
    if dataset not in dataset_ids(ref):
        gone = retired(ref).get(dataset)
        if gone:
            new, old_ref = gone.get("replaced_by"), gone.get("ref")
            raise KeyError(f"{dataset!r} was retired" + (f"; use {new!r} instead" if new else "")
                           + (f". The old data are still at ref={old_ref!r}, e.g. "
                              f"geo.load({dataset!r}, ref={old_ref!r})" if old_ref else ""))
        raise KeyError(f"Unknown dataset {dataset!r}; available: {', '.join(dataset_ids(ref))}")
    return json.load(store.open_binary(package_path(dataset), ref))


def clear_cache() -> None:
    """Forget metadata read so far (after the build rewrites a datapackage)."""
    dataset_ids.cache_clear()
    package.cache_clear()


def resource(dataset: str, scale: str | None = None, ref: str | None = None) -> dict:
    """The dataset's resource at ``scale`` (its first, native scale by default)."""
    resources = package(dataset, ref)["resources"]
    if scale is None:
        return resources[0]
    for res in resources:
        if res["geo:scale"] == scale:
            return res
    have = ", ".join(r["geo:scale"] for r in resources)
    raise KeyError(f"{dataset!r} is published at: {have}. Use geo.aggregate() to reach {scale!r}.")


def fields(dataset: str, scale: str | None = None, ref: str | None = None) -> list[dict]:
    """The fields of the dataset's resource at ``scale`` (its native one by default): each resource
    has its own schema, and a coarser one may have fields the native one lacks."""
    return resource(dataset, scale, ref)["schema"]["fields"]


def all_fields(dataset: str, ref: str | None = None) -> list[dict]:
    """Every field of every resource of a dataset, once each (the first resource's version)."""
    out: dict[str, dict] = {}
    for res in package(dataset, ref)["resources"]:
        for f in res["schema"]["fields"]:
            out.setdefault(f["name"], f)
    return list(out.values())


def variables(dataset: str, scale: str | None = None, ref: str | None = None) -> list[str]:
    return [f["name"] for f in fields(dataset, scale, ref) if f.get("geo:role", "variable") == "variable"]


def aggregation_rules(dataset: str, scale: str | None = None, ref: str | None = None) -> dict[str, str]:
    return {f["name"]: f.get("geo:aggregation", "none")
            for f in fields(dataset, scale, ref) if f.get("geo:role", "variable") == "variable"}


def weight_sources(dataset: str, ref: str | None = None) -> dict[str, str]:
    """``{weight field: dataset}`` from ``geo:weights``: where to find weights this dataset lacks."""
    return dict(package(dataset, ref).get("geo:weights", {}))


def observatory_citation() -> str:
    """The observatory's own citation (``citation: apa`` in project.yaml)."""
    cfg = project.config()
    cited = (cfg.get("citation") or {}).get("apa")
    return cited or f"{cfg['name']}. {cfg.get('website') or 'https://github.com/' + cfg['repository']}"


def citations(pkg: dict) -> list[str]:
    """How to cite a dataset, in order: its original sources, then who processes and maintains the
    data, then the other sources (boundaries, intermediaries). APA, one string each.

    The maintainer is the observatory (``citation`` in project.yaml), unless the package carries a
    ``geo:citation`` of its own, as a dataset saved with ``geo.save(..., citation=)`` does.
    """
    sources = pkg.get("sources", [])
    original = [s.get("title", "") for s in sources if s.get("geo:role") == "original"]
    others = [s.get("title", "") for s in sources if s.get("geo:role") != "original"]
    out: list[str] = []
    for text in [*original, pkg.get("geo:citation") or observatory_citation(), *others]:
        if text and text not in out:
            out.append(text)
    return out


def frequency(res: dict) -> str:
    """``"monthly"`` for a resource with a ``month`` column, else ``"annual"``."""
    if res.get("geo:frequency"):
        return res["geo:frequency"]
    return "monthly" if any(f["name"] == "month" for f in res["schema"]["fields"]) else "annual"


def time_keys(res: dict) -> list[str]:
    """The time columns of a resource: ``["year"]`` or ``["year", "month"]``."""
    return ["year", "month"] if frequency(res) == "monthly" else ["year"]


def primary_key(res: dict) -> list[str]:
    """The columns that identify a row: ``geo_id`` and the time columns."""
    key = res["schema"].get("primaryKey")
    return list(key) if key else ["geo_id", *time_keys(res)]


def resource_months(res: dict) -> list[str]:
    """The months a monthly resource has rows for, ``"YYYY-MM"`` (``[]`` for annual data)."""
    if frequency(res) != "monthly" or not res.get("geo:months"):
        return []
    first, last = res["geo:months"]
    y0, m0 = (int(x) for x in first.split("-"))
    y1, m1 = (int(x) for x in last.split("-"))
    missing = set(res.get("geo:months_missing") or [])
    out = []
    for k in range(y0 * 12 + m0 - 1, y1 * 12 + m1):
        text = f"{k // 12}-{k % 12 + 1:02d}"
        if text not in missing:
            out.append(text)
    return out


def periods_text(res: dict) -> str:
    """A resource's periods in words: ``"2001–2020"``, ``"2012, 2024"`` or
    ``"1992-04 to 2024-12 (393 months)"``."""
    months = resource_months(res)
    if months:
        return months[0] if len(months) == 1 else f"{months[0]} to {months[-1]} ({len(months)} months)"
    return years_text(resource_years(res))


def breaks(dataset: str, ref: str | None = None) -> list[dict]:
    """The breaks in a dataset's series (``geo:breaks``)."""
    return list(package(dataset, ref).get("geo:breaks") or [])


def wide_variables(dataset: str, scale: str | None = None, ref: str | None = None) -> list[str] | None:
    """The variables of the dataset's wide files (``geo:wide`` of the resource, else of the package);
    ``None``: every variable."""
    pkg = package(dataset, ref)
    chosen = resource(dataset, scale, ref).get("geo:wide", pkg.get("geo:wide"))
    return list(chosen) if chosen else None


def resource_years(res: dict) -> list[int]:
    """The years a resource has rows for: ``geo:years``, else every year of ``geo:period``."""
    if res.get("geo:years"):
        return [int(y) for y in res["geo:years"]]
    first, last = res["geo:period"]
    return list(range(int(first), int(last) + 1))


def years_text(years) -> str:
    """'2001–2020' for consecutive years, '2012, 2024' otherwise."""
    years = sorted(set(int(y) for y in years))
    if not years:
        return "—"
    if len(years) == 1:
        return str(years[0])
    if years == list(range(years[0], years[-1] + 1)):
        return f"{years[0]}–{years[-1]}"
    return ", ".join(map(str, years))


def field_index(ref: str | None = None) -> dict[str, dict]:
    """Every field of every dataset by name (the first dataset that defines a name wins; a table
    that records where its columns come from, ``geo:datasets``, is labelled from those)."""
    out: dict[str, dict] = {}
    for ds in dataset_ids(ref):
        for res in package(ds, ref)["resources"]:
            for f in res["schema"]["fields"]:
                out.setdefault(f["name"], {**f, "dataset": ds})
    return out
