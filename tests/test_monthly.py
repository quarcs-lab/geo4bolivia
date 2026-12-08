"""Monthly panels, breaks in a series and published coarser values, on a synthetic project.

The project has three nested scales (``country``, two ``region``s, 16 ``unit``s) and two datasets, built in a
temporary data folder with the package's own build helpers:

- ``mon``: monthly, 2001-01 to 2012-12, published gzipped (``geo:compress``), with a ``geo:wide`` selection and a
  seam between 2002-06 and 2002-07;
- ``ann``: annual, 2000-2010, with a seam (2004|2005), an adjusted step (2007|2008), a partial year (2000) and its
  own published ``region`` values, including a variable no rule aggregates (``z``) and one that exists only there
  (``z_within``).
"""

import importlib
import json
import shutil
import warnings
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import box

import geo4bolivia as geo
from geo4bolivia import _time, io, metadata, project, store

registry = importlib.import_module("geo4bolivia.scales")

SCALES = """
country:
  label: Country
  kind: admin
  parent: null
  id_pattern: '^BO$'
  status: active
region:
  label: Region
  kind: admin
  parent: country
  id_pattern: '^BO-\\d{2}$'
  status: active
unit:
  label: Unit
  kind: admin
  parent: region
  id_pattern: '^BO-\\d{2}-\\d{2}$'
  status: active
"""
LICENSE = {"name": "CC-BY-4.0", "title": "Creative Commons Attribution 4.0", "path": "https://creativecommons.org/"}
SOURCE = {"title": "A test source (2026).", "path": "https://example.org", "geo:role": "original",
          "geo:license": LICENSE}


def _caches():
    return (project.local_root, project.config, metadata.package, metadata.dataset_ids,
            registry._registry, io._units, io._ids)


def _id_field(pattern):
    return {"name": "geo_id", "title": "ID", "type": "string", "description": "geo ID", "geo:role": "id",
            "constraints": {"required": True, "pattern": pattern}}


def _var(name, rule, title=None):
    return {"name": name, "title": title or name.capitalize(), "type": "number", "description": f"The {name}.",
            "geo:unit": "index", "geo:aggregation": rule, "geo:source": "test"}


def _time_fields(monthly):
    out = [{"name": "year", "title": "Year", "type": "integer", "description": "Year", "geo:role": "time",
            "constraints": {"required": True}}]
    if monthly:
        out.append({"name": "month", "title": "Month", "type": "integer", "description": "Month", "geo:role": "time",
                    "constraints": {"required": True, "minimum": 1, "maximum": 12}})
    return out


def _resource(dataset, scale, pattern, fields, monthly=False, compress=False):
    path = f"data/{dataset}/{scale}/{dataset}.csv" + (".gz" if compress else "")
    res = {"name": f"{dataset}-{scale}", "path": store.raw_url(path), "format": "csv",
           "mediatype": "text/csv", "encoding": "utf-8", "geo:scale": scale}
    if compress:
        res["geo:compress"] = True
    res.update({"geo:path": path, "geo:parquet": f"data/{dataset}/{scale}/{dataset}.parquet",
                "schema": {"primaryKey": ["geo_id", "year", *(["month"] if monthly else [])],
                           "fields": [_id_field(pattern), *_time_fields(monthly), *fields]}})
    return res


def _package(name, resources, **extra):
    return {"name": name, "title": f"Test {name}", "description": f"The {name} test dataset.", "version": "1.0.0",
            "licenses": [LICENSE], "sources": [SOURCE], "geo:categories": [], "geo:notes": [],
            "geo:updated": "2026-12-08", **extra, "resources": resources}


@pytest.fixture
def months_project(tmp_path, monkeypatch):
    """A data folder with the three scales and the two datasets; the package reads it instead of the project's."""
    from geo4bolivia.build.common import publish, publish_geo, write_docs

    shutil.copy(Path(__file__).resolve().parents[1] / "project.yaml", tmp_path / "project.yaml")
    (tmp_path / "geo").mkdir()
    (tmp_path / "geo" / "scales.yaml").write_text(SCALES)
    monkeypatch.setenv(f"{project.ENV_PREFIX}_DATA_DIR", str(tmp_path))
    for f in _caches():
        f.cache_clear()

    lon0, lat0, step = -65.0, -17.0, 0.5
    cells, ids = [], []
    for r in range(4):
        for c in range(4):
            cells.append(box(lon0 + c * step, lat0 + r * step, lon0 + (c + 1) * step, lat0 + (r + 1) * step))
            region = 1 if c < 2 else 2
            ids.append(f"BO-{region:02d}-{len([i for i in ids if i.startswith(f'BO-{region:02d}')]) + 1:02d}")
    unit = gpd.GeoDataFrame({"geo_id": ids}, geometry=cells, crs="EPSG:4326")
    region = unit.assign(r=unit["geo_id"].str[:5]).dissolve("r").reset_index()[["r", "geometry"]].rename(
        columns={"r": "geo_id"})
    country = gpd.GeoDataFrame({"geo_id": ["BO"]}, geometry=[unit.union_all()], crs="EPSG:4326")
    units = pd.concat([
        pd.DataFrame({"geo_id": ["BO"], "scale": "country", "name": "Country"}),
        pd.DataFrame({"geo_id": ["BO-01", "BO-02"], "scale": "region", "name": ["West", "East"], "parent_id": "BO"}),
        pd.DataFrame({"geo_id": ids, "scale": "unit", "name": [f"Unit {i}" for i in ids],
                      "parent_id": [i[:5] for i in ids]}),
    ], ignore_index=True)
    publish_geo(units, {"country": country, "region": region, "unit": unit})

    # mon: log light converges (the poorer start grows faster), with a seasonal cycle and a seam in mid-2002
    rng = np.random.default_rng(7)
    start = rng.normal(0.0, 1.0, size=16)
    rows = []
    for i, gid in enumerate(ids):
        for y in range(2001, 2013):
            for m in range(1, 13):
                t = y + (m - 1) / 12 - 2001
                level = start[i] + (0.05 - 0.03 * start[i]) * t + 0.1 * np.sin(2 * np.pi * m / 12)
                level += 0.4 if (y, m) >= (2002, 7) else 0.0
                rows.append({"geo_id": gid, "year": y, "month": m, "light": float(np.exp(level)),
                             "ln_light": float(level)})
    mon = pd.DataFrame(rows)
    # ann: y adds up; z (an index) and z_within exist at the regions only as published values
    ann = pd.DataFrame([{"geo_id": gid, "year": y, "y": float(10 + i + (y - 2000) * (1 + i % 3)),
                         "z": float(rng.uniform())} for i, gid in enumerate(ids) for y in range(2000, 2011)])
    reg = ann.assign(r=ann["geo_id"].str[:5]).groupby(["r", "year"], as_index=False)["y"].sum().rename(
        columns={"r": "geo_id"})
    reg["z"] = 0.25 + 0.01 * (reg["year"] - 2000)
    reg["z_within"] = reg["z"] / 2

    (tmp_path / "data").mkdir(exist_ok=True)
    pkgs = {
        "mon": _package("mon", [_resource("mon", "unit", r"^BO-\d{2}-\d{2}$",
                                          [_var("light", "mean", "Light"), _var("ln_light", "none", "Log light")],
                                          monthly=True, compress=True)],
                        **{"geo:wide": ["light"],
                           "geo:breaks": [{"kind": "seam", "between": ["2002-06", "2002-07"], "label": "Test seam",
                                           "fields": ["light", "ln_light"]}],
                           "geo:map": {"variable": "light", "year": "2012-12", "panels": ["2003-12", "2012-12"]}}),
        "ann": _package("ann", [
            _resource("ann", "unit", r"^BO-\d{2}-\d{2}$", [_var("y", "sum"), _var("z", "none", "Zed")]),
            _resource("ann", "region", r"^BO-\d{2}$", [_var("y", "sum"), _var("z", "none", "Zed"),
                                                       _var("z_within", "none", "Zed within")])],
            **{"geo:breaks": [
                {"kind": "seam", "between": [2004, 2005], "label": "Annual seam", "fields": ["y", "z"]},
                {"kind": "step", "between": [2007, 2008], "label": "Adjusted step", "adjusted": True},
                {"kind": "partial", "periods": [2000], "label": "A partial year"}]}),
    }
    for name, pkg in pkgs.items():
        (tmp_path / "data" / name).mkdir()
        (tmp_path / "data" / name / "datapackage.json").write_text(json.dumps(pkg, indent=2))
    (tmp_path / "data" / "index.json").write_text(json.dumps({"datasets": list(pkgs)}))
    metadata.clear_cache()
    publish("mon", "unit", mon)
    publish("ann", "unit", ann)
    publish("ann", "region", reg)
    for name in pkgs:
        write_docs(name)
    yield tmp_path
    monkeypatch.delenv(f"{project.ENV_PREFIX}_DATA_DIR")
    for f in _caches():
        f.cache_clear()


def _no_break_warning():
    ctx = warnings.catch_warnings()
    ctx.__enter__()
    warnings.simplefilter("error", geo.BreakWarning)
    return ctx


# --- time ----------------------------------------------------------------------------------------------------------

def test_time_labels_and_the_same_month_default():
    t = _time.decimal(2024, 12)
    assert _time.label(t, True) == "2024-12" and _time.suffix(t, True) == "2024m12"
    assert _time.split(t) == (2024, 12) and _time.parse("2024-12") == pytest.approx(t)
    have = [_time.decimal(y, m) for y in range(2001, 2013) for m in range(1, 13)][3:]     # from 2001-04
    a, b, _ = _time.pair(have, None, None, True)
    assert (_time.split(a), _time.split(b)) == ((2001, 12), (2012, 12))       # the same calendar month
    a, b, notes = _time.pair(have, 2005, None, True)                       # a year means its last month
    assert _time.split(a) == (2005, 12) and notes


def test_load_months_periods_and_wide(months_project):
    df = geo.load("mon")
    assert list(df.columns[:3]) == ["geo_id", "year", "month"] and len(df) == 16 * 144
    assert set(geo.load("mon", months=12)["month"]) == {12}
    assert len(geo.load("mon", periods="2012-12")) == 16
    assert len(geo.load("mon", periods=("2012-01", "2012-06"))) == 16 * 6
    assert geo.datasets().set_index("dataset").loc["mon", "frequency"] == "monthly"
    wide = geo.load("mon", wide=True)                       # geo:wide: light only
    assert len(wide) == 16 and "light_2012m12" in wide.columns
    assert not any(c.startswith("ln_light") for c in wide.columns)
    assert "light2012m12" in geo.load("mon", wide="light").columns
    res = metadata.resource("mon")
    assert res["geo:frequency"] == "monthly" and res["geo:months"] == ["2001-01", "2012-12"]
    ann = metadata.resource("ann")                          # annual data get none of the monthly keys
    assert not {"geo:frequency", "geo:months", "geo:months_missing"} & set(ann)


def test_annual_means_the_months(months_project):
    df = geo.load("mon", variables="light")
    yr = geo.annual(df)
    assert len(yr) == 16 * 12 and (yr["n_months"] == 12).all() and "month" not in yr.columns
    manual = df.groupby(["geo_id", "year"])["light"].mean()
    np.testing.assert_allclose(yr.set_index(["geo_id", "year"])["light"].loc[manual.index], manual)
    with pytest.raises(ValueError, match="monthly panel"):
        geo.annual(yr)


# --- breaks --------------------------------------------------------------------------------------------------------

def test_change_warns_across_a_break_and_not_within_an_era(months_project):
    df = geo.load("mon", variables="ln_light")
    with pytest.warns(geo.BreakWarning, match="Test seam"):
        ch = geo.change(df, "ln_light")
    assert {"ln_light_2001m12", "ln_light_2012m12", "ln_light_change"} <= set(ch.columns)
    ctx = _no_break_warning()
    try:
        geo.change(df, "ln_light", first="2003-12", last="2012-12")
        annual = geo.load("ann", variables="y")
        geo.change(annual, "y", first=2006, last=2009)        # an adjusted step: a note, not a warning
    finally:
        ctx.__exit__(None, None, None)
    with pytest.warns(geo.BreakWarning, match="partial"):
        geo.change(annual, "y", first=2000, last=2003)
    table = geo.breaks("ann")
    assert list(table["kind"]) == ["seam", "step", "partial"] and table["adjusted"].tolist() == [False, True, False]


def test_analyses_on_monthly_data_speak_in_years_and_name_the_breaks(months_project):
    with pytest.warns(geo.BreakWarning):
        beta = geo.beta_convergence("mon", "light")
    assert beta.horizon == pytest.approx(11.0) and beta.beta_total < 0        # Dec 2001 to Dec 2012
    assert "Breaks in the series" in beta.interpret()
    ctx = _no_break_warning()
    try:
        within = geo.beta_convergence("mon", "light", first="2003-12")
    finally:
        ctx.__exit__(None, None, None)
    assert within.horizon == pytest.approx(9.0) and "Breaks in the series" not in within.interpret()
    with pytest.warns(geo.BreakWarning):
        geo.sigma_convergence("mon", "light")
    with pytest.warns(geo.BreakWarning):
        tr = geo.trend("mon", "light")
    assert "month" in tr.df.columns
    with pytest.warns(geo.BreakWarning):
        geo.inequality("mon", "light")
    with pytest.warns(geo.BreakWarning):
        fig = geo.map(geo.load("mon", variables="light"), "light", change=True)
    assert fig is not None


# --- published coarser values ------------------------------------------------------------------------------------

def test_aggregate_prefers_published_values_when_they_describe_the_table(months_project):
    df = geo.load("ann")
    theirs = geo.load("ann", scale="region").set_index(["geo_id", "year"])
    up = geo.aggregate(df, to="region", variables=["y", "z", "z_within"])
    assert set(up.attrs["geo:published"]) == {"y", "z", "z_within"}
    got = up.set_index(["geo_id", "year"])
    for v in ("y", "z", "z_within"):
        np.testing.assert_allclose(got[v], theirs.loc[got.index, v])
    # a table the user changed is computed from its own values
    changed = df.assign(y=df["y"] * 2)
    up2 = geo.aggregate(changed, to="region", variables=["y", "z"])
    assert up2.attrs["geo:published"] == ["z"]
    np.testing.assert_allclose(up2.set_index(["geo_id", "year"])["y"], theirs.loc[got.index, "y"] * 2)
    with pytest.raises(ValueError, match="published=True"):
        geo.aggregate(changed, to="region", variables="y", published=True)
    with pytest.warns(UserWarning, match="No aggregation rule"):
        computed = geo.aggregate(df, to="region", published=False)
    assert "z" not in computed.columns and computed.attrs["geo:published"] == []
    # a table without every unit of a region: that region is computed, the other published
    part = df[df["geo_id"] != "BO-01-01"]
    up3 = geo.aggregate(part, to="region", variables="y").set_index(["geo_id", "year"])["y"]
    np.testing.assert_allclose(up3.loc["BO-02"], theirs.loc["BO-02", "y"])
    assert (up3.loc["BO-01"] < theirs.loc["BO-01", "y"]).all()
    # an explicit rule is computed, not published (unless published=True)
    by_rule = geo.aggregate(df, to="region", variables=["y", "z"], rules={"y": "max"})
    assert by_rule.attrs["geo:published"] == ["z"]
    np.testing.assert_allclose(by_rule.set_index(["geo_id", "year"])["y"],
                               df.assign(r=df["geo_id"].str[:5]).groupby(["r", "year"])["y"].max().to_numpy())
    assert geo.aggregate(df, to="region", variables="y", rules={"y": "max"},
                         published=True).attrs["geo:published"] == ["y"]
    # several targets at once: the stacked table keeps the list of published variables
    stacked = geo.aggregate(df, to=["region", "region"], variables=["y", "z"])
    assert set(stacked["scale"]) == {"region"} and stacked.attrs["geo:published"] == ["y", "z"]


# --- files ---------------------------------------------------------------------------------------------------------

def test_monthly_files_repeat_byte_for_byte_and_stata_uses_ym(months_project):
    from geo4bolivia import stata
    from geo4bolivia.build.common import publish, write_docs
    res = metadata.resource("mon")
    paths = [res["geo:path"], res["geo:dta"], res["geo:gpkg"], res["geo:parquet"]]
    assert res["geo:path"].endswith(".csv.gz") and res["geo:dta"].endswith(".dta.zip")
    before = {p: (store.repo_root() / p).read_bytes() for p in paths}
    publish("mon", "unit", geo.load("mon"))
    write_docs("mon")
    after = {p: (store.repo_root() / p).read_bytes() for p in paths}
    assert before == after
    got = stata.read(store.repo_root() / res["geo:dta"])
    chars = {(v, k): t for v, k, t in got["characteristics"]}
    assert chars[("_dta", "_TStvar")] == "ym"
    ym = pd.to_datetime(got["data"]["ym"])
    assert ym.min() == pd.Timestamp("2001-01-01") and ym.max() == pd.Timestamp("2012-12-01")
    readme = (store.repo_root() / "data" / "mon" / "README.md").read_text()
    assert "## Breaks in the series" in readme and "mon.csv.gz" in readme and "`light_2012m12`" in readme


def test_validator_checks_monthly_metadata(months_project):
    from geo4bolivia import validate
    assert validate.validate_dataset("mon").ok and validate.validate_dataset("ann").ok
    path = store.repo_root() / "data" / "mon" / "datapackage.json"
    pkg = json.loads(path.read_text())
    pkg["geo:breaks"].append({"kind": "bump", "label": "?"})
    pkg["geo:wide"] = ["light", "nope"]
    path.write_text(json.dumps(pkg))
    metadata.clear_cache()
    errors = " | ".join(validate.validate_dataset("mon").errors)
    assert "kind must be one of" in errors and "nope" in errors
