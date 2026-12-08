"""Checks that the geography layer and every dataset are consistent.

Run with ``geo4bolivia validate`` (everything) or ``geo4bolivia validate <dataset>``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import geopandas as gpd
import numpy as np
import pandas as pd

from . import metadata, project, store
from .scales import ancestors
from .scales import scales as registry

NEST_TOLERANCE = 0.995   # share of a child's area that must fall inside its parent


@dataclass
class Report:
    name: str
    errors: list[str] = field(default_factory=list)
    checks: int = 0

    def check(self, ok: bool, message: str) -> bool:
        self.checks += 1
        if not ok:
            self.errors.append(message)
        return ok

    @property
    def ok(self) -> bool:
        return not self.errors

    def __str__(self) -> str:
        head = f"{'PASS' if self.ok else 'FAIL'}  {self.name}  ({self.checks} checks, {len(self.errors)} errors)"
        return "\n".join([head, *[f"      - {e}" for e in self.errors]])


def _nan_for_none(frame: pd.DataFrame) -> pd.DataFrame:
    """Missing values of text columns as NaN, so files that read them as None compare equal."""
    frame = frame.copy()
    for c in frame.select_dtypes(include="object").columns:
        frame[c] = frame[c].where(frame[c].notna(), np.nan)
    return frame


def _units() -> pd.DataFrame:
    return pd.read_parquet(store.repo_root() / "geo/units.parquet")


def validate_geo() -> Report:
    rep = Report("geo (scales, units, boundaries, crosswalks)")
    root = store.repo_root()
    units = _units()
    reg = registry()
    rep.check(not units.duplicated(["scale", "geo_id"]).any(), "duplicate geo_id within a scale in geo/units")
    # a geo ID may repeat only across maps of the same units: scales with the same ID pattern
    shared = units[units["geo_id"].duplicated(keep=False)]
    patterns = shared["scale"].map(lambda s: reg[s].id_pattern if s in reg else s)
    mixed = shared.assign(p=patterns).groupby("geo_id")["p"].nunique()
    rep.check(not (mixed > 1).any(),
              f"geo IDs shared by scales with different ID patterns: {list(mixed[mixed > 1].index[:5])}")
    rep.check(set(units["scale"]) <= set(reg), f"units with unknown scales: {set(units['scale']) - set(reg)}")
    for sid, sc in registry(active_only=True).items():
        u = units[units["scale"] == sid]
        rep.check(len(u) > 0, f"active scale {sid!r} has no units")
        bad = u.loc[~u["geo_id"].map(sc.matches), "geo_id"].tolist()
        rep.check(not bad, f"{sid}: ids not matching {sc.id_pattern}: {bad[:5]}")
        if sc.parent:
            parents = set(units.loc[units["scale"] == sc.parent, "geo_id"])
            rep.check(u["parent_id"].isin(parents).all(), f"{sid}: parent_id not found among {sc.parent} units")
            if sc.kind == "admin":
                rep.check((u["geo_id"].str.rsplit("-", n=1).str[0] == u["parent_id"]).all(),
                          f"{sid}: ids do not nest by prefix in parent_id")
        # boundaries
        path = root / f"geo/boundaries/{sid}.parquet"
        if not rep.check(path.exists(), f"missing {path.relative_to(root)}"):
            continue
        b = gpd.read_parquet(path)
        rep.check(set(b["geo_id"]) == set(u["geo_id"]), f"{sid}: boundary ids differ from units")
        rep.check(b.geometry.is_valid.all(), f"{sid}: invalid geometries")
        rep.check(b.crs is not None and (b.crs.to_epsg() == 4326 or b.crs.to_string() == "OGC:CRS84"),
                  f"{sid}: boundaries not in WGS 84 / CRS84")
        rep.check((root / f"geo/boundaries/{sid}.geojson").exists(), f"{sid}: missing GeoJSON boundaries")
    # crosswalks: complete, weights sum to 1, and children really lie inside parents
    def check_crosswalk(path, sid, target):
        xw = pd.read_csv(path)
        rep.check(set(xw["geo_id_from"]) == set(units.loc[units["scale"] == sid, "geo_id"]),
                  f"{sid}__{target}: does not cover every {sid} unit")
        rep.check(set(xw["geo_id_to"]) <= set(units.loc[units["scale"] == target, "geo_id"]),
                  f"{sid}__{target}: links to ids that are not {target} units")
        sums = xw.groupby("geo_id_from")["weight_area"].sum()
        rep.check(np.allclose(sums, 1.0, atol=1e-4), f"{sid}__{target}: weights do not sum to 1")

    expected = set()
    for sid in registry(active_only=True):
        for target in ancestors(sid):
            path = root / f"geo/crosswalks/{sid}__{target}.csv"
            expected.add(path.name)
            if rep.check(path.exists(), f"missing crosswalk {sid}__{target}"):
                check_crosswalk(path, sid, target)
    for path in sorted((root / "geo/crosswalks").glob("*__*.csv")):   # others, e.g. between two maps
        if path.name in expected:
            continue
        sid, target = path.stem.split("__", 1)
        if rep.check(sid in reg and target in reg, f"crosswalk {path.name} names an unknown scale"):
            check_crosswalk(path, sid, target)
    from .aggregate import overlay_weights  # local import: geometry work only when validating
    for sid, sc in registry(active_only=True).items():
        if not sc.parent:
            continue
        xw = pd.read_csv(root / f"geo/crosswalks/{sid}__{sc.parent}.csv")
        ow = overlay_weights(gpd.read_parquet(root / f"geo/boundaries/{sid}.parquet"),
                             gpd.read_parquet(root / f"geo/boundaries/{sc.parent}.parquet"))
        inside = xw.merge(ow, on=["geo_id_from", "geo_id_to"], how="left")["share_of_from"].fillna(0)
        # a map drawn from another source than its parents (``nesting: ids``) nests by ID: its
        # units lie mostly, not exactly, inside their parent
        least = 0.5 if sc.extra.get("nesting") == "ids" else NEST_TOLERANCE
        low = xw.loc[inside.values < least, "geo_id_from"].tolist()
        rep.check(not low, f"{sid} units less than {least:.1%} inside their {sc.parent}: {low[:5]}")
    return rep


_PANDAS_KIND = {"string": "O", "integer": "iu", "number": "fiu"}


def validate_dataset(dataset: str) -> Report:
    rep = Report(f"dataset {dataset}")
    root = store.repo_root()
    units = _units()
    pkg = metadata.package(dataset)
    for key in ("name", "title", "description", "licenses", "sources", "resources"):
        rep.check(key in pkg, f"datapackage missing {key!r}")
    licenses = pkg.get("licenses") or [{}]
    rep.check(all(lic.get("name") for lic in licenses), "'licenses' must list licenses that have a 'name'")
    for src in pkg.get("sources", []):
        name = src.get("title", "")[:40]
        rep.check(bool(name), f"a source has no 'title': {src}")
        rep.check(bool(src.get("geo:license", {"name": "-"}).get("name")), f"source {name!r}: geo:license has no 'name'")
    rep.check((root / f"data/{dataset}/README.md").is_file(),
              f"data/{dataset}/README.md is missing (run the build: write_docs)")
    for res in pkg["resources"]:
        sid = res["geo:scale"]
        tag = f"{dataset}[{sid}]"
        csv_ext = "csv.gz" if res.get("geo:compress") else "csv"
        for key, ext in (("geo:path", csv_ext), ("geo:parquet", "parquet")):
            want = f"data/{dataset}/{sid}/{dataset}.{ext}"
            rep.check(res.get(key) == want, f"{tag}: {key} should be {want} (one folder per dataset"
                      + (", gzipped with geo:compress" if res.get("geo:compress") else "") + ")")
        url = store.raw_url(res["geo:path"], project.config().get("default_ref", "main"))
        rep.check(res.get("path") == url, f"{tag}: resource path should be the public URL {url}")
        csv_path, pq_path = root / res["geo:path"], root / res["geo:parquet"]
        if not (rep.check(csv_path.exists(), f"{tag}: missing {res['geo:path']}")
                and rep.check(pq_path.exists(), f"{tag}: missing {res['geo:parquet']}")):
            continue
        _check_wide(rep, dataset, res, tag)
        _check_stata(rep, dataset, res, tag)
        df = pd.read_parquet(pq_path)
        text = {f["name"]: str for f in res["schema"]["fields"] if f.get("type") == "string"}
        csv = pd.read_csv(csv_path, dtype={"geo_id": str, **text})
        schema = res["schema"]
        names = [f["name"] for f in schema["fields"]]
        rep.check(list(df.columns) == names, f"{tag}: columns {list(df.columns)} != schema {names}")
        rep.check(list(csv.columns) == names, f"{tag}: CSV columns differ from schema")
        if list(df.columns) != names:
            continue
        try:
            left, right = df, csv[names]
            strings = [c for c in text if c in df.columns and c != "geo_id"]
            if strings:                   # text with gaps: compare as plain objects, missing as None
                left, right = left.copy(), right.copy()
                for c in strings:
                    left[c] = left[c].astype(object).where(left[c].notna(), None)
                    right[c] = right[c].astype(object).where(right[c].notna(), None)
            pd.testing.assert_frame_equal(left, right, check_dtype=False, rtol=1e-6)
            rep.check(True, "")
        except AssertionError as exc:
            rep.check(False, f"{tag}: CSV and Parquet differ: {str(exc).splitlines()[0]}")
        for f in schema["fields"]:
            rep.check(bool(f.get("title")), f"{tag}: {f['name']} has no 'title' (its label for plots)")
            rep.check(bool(f.get("description")), f"{tag}: {f['name']} has no 'description'")
            col, kind = df[f["name"]], _PANDAS_KIND.get(f["type"])
            if kind and col.notna().any():
                ok = col.dtype.kind in kind or (f["type"] == "string" and pd.api.types.is_string_dtype(col))
                rep.check(ok, f"{tag}: {f['name']} has dtype {col.dtype}, schema says {f['type']}")
            cons = f.get("constraints", {})
            if cons.get("required"):
                rep.check(col.notna().all(), f"{tag}: {f['name']} has missing values")
            if "pattern" in cons:
                bad = col.dropna()[~col.dropna().map(lambda v, pattern=cons["pattern"]: re.fullmatch(pattern, str(v)) is not None)]
                rep.check(bad.empty, f"{tag}: {f['name']} values not matching {cons['pattern']}: {bad.head(3).tolist()}")
            if "minimum" in cons:
                rep.check((col.dropna() >= cons["minimum"]).all(), f"{tag}: {f['name']} below {cons['minimum']}")
            if "maximum" in cons:
                rep.check((col.dropna() <= cons["maximum"]).all(), f"{tag}: {f['name']} above {cons['maximum']}")
            agg = f.get("geo:aggregation")
            if agg and agg.startswith("weighted_mean:"):
                rep.check(_weight_available(pkg, agg.split(":", 1)[1], sid, names),
                          f"{tag}: weight for {f['name']} is neither a field nor in a geo:weights dataset at {sid}")
            if f.get("geo:role") == "source_key" and "geo:units_column" in f:
                ucol = f["geo:units_column"]
                pairs = df[["geo_id", f["name"]]].drop_duplicates()
                ref = units.loc[units["scale"] == sid, ["geo_id", ucol]].rename(columns={ucol: "_expected"})
                joined = pairs.merge(ref, on="geo_id", how="left")
                as_text = lambda s: s.astype("string").str.removesuffix(".0")   # 57 == "57"
                rep.check((as_text(joined[f["name"]]) == as_text(joined["_expected"])).fillna(False).all(),
                          f"{tag}: {f['name']} disagrees with geo/units.{ucol} for some geo_id")
        pk = metadata.primary_key(res)
        rep.check(not df.duplicated(pk).any(), f"{tag}: duplicate {pk}")
        if "month" in df.columns:
            rep.check(df["month"].between(1, 12).all(), f"{tag}: month outside 1-12")
            rep.check(pk == ["geo_id", "year", "month"], f"{tag}: the primaryKey of monthly data is geo_id, year, month")
            codes = sorted({int(y) * 12 + int(m) - 1 for y, m in df[["year", "month"]].drop_duplicates().to_numpy()})
            text_of = lambda k: f"{k // 12}-{k % 12 + 1:02d}"
            rep.check(res.get("geo:frequency") == "monthly", f"{tag}: monthly data need geo:frequency 'monthly' "
                      "(rebuild it)")
            rep.check(res.get("geo:months") == [text_of(codes[0]), text_of(codes[-1])],
                      f"{tag}: geo:months {res.get('geo:months')} does not match the data (rebuild it)")
            gaps = [text_of(k) for k in range(codes[0], codes[-1] + 1) if k not in set(codes)]
            rep.check(list(res.get("geo:months_missing") or []) == gaps,
                      f"{tag}: geo:months_missing does not match the data (rebuild it)")
        else:
            rep.check(res.get("geo:frequency", "annual") == "annual", f"{tag}: geo:frequency says monthly, but the "
                      "data have no month column")
        known = set(units.loc[units["scale"] == sid, "geo_id"])
        unknown = sorted(set(df["geo_id"]) - known)
        rep.check(not unknown, f"{tag}: geo_id not in geo/units ({sid}): {unknown[:5]}")
        first, last = res["geo:period"]
        rep.check(df["year"].between(first, last).all(), f"{tag}: years outside geo:period {first}-{last}")
        rep.check(df["year"].min() == first and df["year"].max() == last, f"{tag}: geo:period does not match the data")
        if "geo:years" in res:
            rep.check(sorted(int(y) for y in df["year"].unique()) == list(res["geo:years"]),
                      f"{tag}: geo:years {res['geo:years']} does not match the data (rebuild it)")
        if "geo:units" in res:
            rep.check(df["geo_id"].nunique() == res["geo:units"],
                      f"{tag}: geo:units {res['geo:units']} != {df['geo_id'].nunique()} units in the data (rebuild it)")
        stored = {str(y) for y in df["year"].unique()}
        for f in schema["fields"]:
            ref = f.get("geo:reference_years")
            if ref is not None:
                rep.check(isinstance(ref, dict) and set(ref) <= stored,
                          f"{tag}: {f['name']} geo:reference_years must map stored years to their reference years")
    if "geo:map" in pkg:
        _check_map(rep, dataset, pkg["geo:map"])
    _check_breaks(rep, dataset, pkg)
    for res in pkg["resources"]:
        _check_wide_selection(rep, dataset, pkg, res)
    return rep


def _check_breaks(rep: Report, dataset: str, pkg: dict) -> None:
    """``geo:breaks``: known kinds, two periods for a seam or step, periods for a partial one, and
    ``fields`` patterns that match some field."""
    import fnmatch

    from . import _time
    entries = pkg.get("geo:breaks")
    if entries is None:
        return
    if not rep.check(isinstance(entries, list), "geo:breaks must be a list"):
        return
    names = {f["name"] for r in pkg["resources"] for f in r["schema"]["fields"]}
    for i, b in enumerate(entries):
        tag = f"geo:breaks[{i}]"
        if not rep.check(isinstance(b, dict) and b.get("kind") in _time.KINDS,
                         f"{tag}: kind must be one of {list(_time.KINDS)}"):
            continue
        rep.check(bool(b.get("label")), f"{tag}: needs a label")
        try:
            if b["kind"] == "partial":
                rep.check(bool(b.get("periods")) and not b.get("between"),
                          f"{tag}: a partial break lists its periods (and no between)")
                for p in b.get("periods", []):
                    _time.parse(p)
            else:
                between = b.get("between")
                if rep.check(isinstance(between, list) and len(between) == 2,
                             f"{tag}: between must be [last period before, first period after]"):
                    a, c = (_time.parse(p) for p in between)
                    rep.check(float(a) < float(c), f"{tag}: between must be in order")
        except (TypeError, ValueError) as exc:
            rep.check(False, f"{tag}: {exc}")
        for pattern in b.get("fields", []):
            rep.check(any(fnmatch.fnmatchcase(n, pattern) for n in names), f"{tag}: fields {pattern!r} matches no field")


def _check_wide_selection(rep: Report, dataset: str, pkg: dict, res: dict) -> None:
    """``geo:wide`` names variables of the resource, and the wide table fits in a GeoPackage layer."""
    from .build.common import GPKG_MAX_FIELDS
    chosen = res.get("geo:wide", pkg.get("geo:wide"))
    variables = [f["name"] for f in res["schema"]["fields"] if f.get("geo:role", "variable") == "variable"]
    if chosen is not None:
        unknown = [v for v in chosen if v not in variables]
        rep.check(not unknown, f"{dataset}[{res['geo:scale']}]: geo:wide names {unknown}, not variables of its schema")
    n_periods = len(metadata.resource_months(res)) or len(metadata.resource_years(res))
    width = len(chosen if chosen is not None else variables) * n_periods
    rep.check(width + 12 <= GPKG_MAX_FIELDS,
              f"{dataset}[{res['geo:scale']}]: the wide table would have about {width} columns, more than a "
              f"GeoPackage layer holds ({GPKG_MAX_FIELDS}); list fewer variables in geo:wide")


def _weight_available(pkg: dict, weight: str, scale: str, names: list[str]) -> bool:
    """A ``weighted_mean`` weight is a field of the resource, or of the dataset ``geo:weights`` names."""
    if weight in names:
        return True
    holder = pkg.get("geo:weights", {}).get(weight)
    if not holder:
        return False
    try:
        return weight in [f["name"] for f in metadata.fields(holder, scale)]
    except KeyError:
        return False


def _check_wide(rep: Report, dataset: str, res: dict, tag: str) -> None:
    """The wide files (``geo:gpkg``, ``geo:geojson``): where the build puts them, present, and
    holding the panel's values (``io.wide_table``); the GeoPackage's ``variables`` table
    describes every variable column."""
    import pyogrio

    from . import io
    from .build.common import wide_paths
    root = store.repo_root()
    want = wide_paths(dataset, res["geo:scale"])
    for key, path in want.items():
        if not rep.check(res.get(key) == path, f"{tag}: {key} should be {path} (run the build)"):
            return
        if not rep.check((root / path).is_file(), f"{tag}: missing {path} (run the build)"):
            return
    try:
        table = io.wide_table(dataset, res["geo:scale"])
    except ValueError as exc:   # a broken panel (e.g. duplicate unit-years), reported by the checks below
        rep.check(False, f"{tag}: the wide table cannot be built from the panel: {exc}")
        return
    for key in want:
        path = res[key]
        try:
            got = pyogrio.read_dataframe(root / path, layer=dataset if key == "geo:gpkg" else None,
                                         read_geometry=False)
        except Exception as exc:   # any reading error means a broken file
            rep.check(False, f"{tag}: {path} cannot be read: {exc}")
            continue
        if not rep.check(list(got.columns) == list(table.columns), f"{tag}: {path} columns differ from the panel's"):
            continue
        got = got.sort_values("geo_id").reset_index(drop=True)
        try:
            pd.testing.assert_frame_equal(_nan_for_none(table), _nan_for_none(got), check_dtype=False, rtol=1e-6)
            rep.check(True, "")
        except AssertionError as exc:
            rep.check(False, f"{tag}: {path} differs from the panel (run the build): {str(exc).splitlines()[0]}")
    try:
        described = pyogrio.read_dataframe(root / res["geo:gpkg"], layer="variables")
        rep.check(list(described["column"]) == list(io.wide_dictionary(dataset, res["geo:scale"])["column"]),
                  f"{tag}: the GeoPackage's variables table does not describe its columns (run the build)")
    except Exception as exc:
        rep.check(False, f"{tag}: {res['geo:gpkg']} has no variables table: {exc}")


def _check_stata(rep: Report, dataset: str, res: dict, tag: str) -> None:
    """The Stata file (``geo:dta``): where the build puts it, present, and holding what
    ``stata.contents`` builds from the panel and the metadata: the data, the labels, the value
    labels, the notes and the panel settings."""
    from . import stata
    root = store.repo_root()
    path = stata.stata_path(dataset, res["geo:scale"])
    if not rep.check(res.get("geo:dta") == path, f"{tag}: geo:dta should be {path} (run the build)"):
        return
    if not rep.check((root / path).is_file(), f"{tag}: missing {path} (run the build)"):
        return
    try:
        want = stata.contents(dataset, res["geo:scale"])
    except (ValueError, KeyError, TypeError) as exc:   # a broken panel or metadata, reported by the other checks
        rep.check(False, f"{tag}: the Stata file cannot be built from the panel and metadata: {exc!r}")
        return
    try:
        got = stata.read(root / path)
    except Exception as exc:   # any reading error means a broken file
        rep.check(False, f"{tag}: {path} cannot be read: {exc}")
        return
    if not rep.check(list(got["data"].columns) == list(want["data"].columns),
                     f"{tag}: {path} columns differ from the panel's (run the build)"):
        return
    try:
        pd.testing.assert_frame_equal(want["data"], got["data"], check_dtype=False, rtol=1e-6)
        rep.check(True, "")
    except AssertionError as exc:
        rep.check(False, f"{tag}: {path} differs from the panel (run the build): {str(exc).splitlines()[0]}")
    for key in ("data_label", "variable_labels", "value_labels", "characteristics"):
        rep.check(got[key] == want[key], f"{tag}: {path} {key.replace('_', ' ')} differ from the metadata (run the build)")


def _check_map(rep: Report, dataset: str, spec: dict) -> None:
    """The headline map (``geo:map``) must name a variable and a year that has data."""
    try:
        res = metadata.resource(dataset, spec.get("scale"))
    except KeyError as exc:
        rep.check(False, f"geo:map: {exc}")
        return
    variable, year = spec.get("variable"), spec.get("year")
    if not rep.check(variable in metadata.variables(dataset, res["geo:scale"]),
                     f"geo:map: {variable!r} is not a variable of {dataset}"):
        return
    monthly = metadata.frequency(res) == "monthly"
    df = pd.read_parquet(store.repo_root() / res["geo:parquet"],
                         columns=["year", *(["month"] if monthly else []), variable])

    def rows(period):
        """The rows of a period: a year, or on monthly data a month (``"2024-12"``)."""
        if not monthly:
            return df["year"] == period
        text = str(period)
        if not re.fullmatch(r"\d{4}-\d{2}", text):
            rep.check(False, f"geo:map: {dataset} is monthly, so its periods are months ('2024-12'), not {period!r}")
            return pd.Series(False, index=df.index)
        return (df["year"] == int(text[:4])) & (df["month"] == int(text[5:]))

    values = df.loc[rows(year), variable].dropna()
    rep.check(not values.empty, f"geo:map: {variable} has no values in {year}")
    for panel in spec.get("panels", []):
        rep.check(df.loc[rows(panel), variable].notna().any(), f"geo:map: panel {panel} of {variable} has no values")
    if rep.check(spec.get("classify", "log") == "log", "geo:map: classify must be 'log' or absent"):
        # zeros go into the lowest class of a log map; negative values have no logarithm
        rep.check(spec.get("classify") != "log" or ((values >= 0).all() and (values > 0).any()),
                  f"geo:map: {variable} has negative values (or no positive one), so it cannot be classified on "
                  "a log scale")


def validate_layout() -> Report:
    """One folder per dataset: ``data/<dataset>/`` for every id of ``data/index.json``, and nothing
    left of the layout before 0.9.0 (``metadata/``, ``docs/datasets/``)."""
    rep = Report("layout")
    root = store.repo_root()
    ids = set(metadata.dataset_ids())
    folders = {p.parent.name for p in (root / "data").glob("*/datapackage.json")}
    rep.check(folders <= ids, f"data/ has datapackages not listed in {metadata.INDEX}: {sorted(folders - ids)}")
    rep.check(ids <= folders, f"{metadata.INDEX} lists datasets with no data/<dataset>/datapackage.json: "
                              f"{sorted(ids - folders)}")
    for old in ("metadata", "docs/datasets"):
        rep.check(not (root / old).exists(), f"{old}/ is from the layout before 0.9.0: move it into data/<dataset>/")
    return rep


def run(dataset: str | None = None) -> list[Report]:
    targets = [dataset] if dataset else list(metadata.dataset_ids())
    reports = [] if dataset else [validate_geo(), validate_layout()]
    reports += [validate_dataset(d) for d in targets]
    return reports
