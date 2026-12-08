"""Understanding the data: find variables, read a dataset's documentation, cite it, label and describe panels.

Everything here reads the Frictionless metadata (``data/<dataset>/datapackage.json``),
so it works for any dataset, including the ones you save with ``geo.save()``
once they are registered::

    geo.search("poverty")              # which variables match, in which datasets and years
    geo.info("<dataset>")              # what a dataset is, its coverage, sources, license, citation
    geo.reference_years("<dataset>")   # the actual years behind each stored year
    geo.breaks("<dataset>")            # breaks in its series: seams, steps, partial periods
    geo.cite("<dataset>")              # how to cite it: original sources, the observatory, the rest
    geo.labels(df)                     # {column: readable label}, for plot labels=
    geo.describe(df)                   # summary statistics per variable and year
"""

from __future__ import annotations

import html
import re
import textwrap
import unicodedata

import pandas as pd

from . import _time, metadata, project
from .scales import get as get_scale


def _fold(text) -> str:
    """Lowercase without accents, for matching words."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", text.lower())


def _variables(ref=None):
    """``(dataset, field, resource)`` for every variable of every dataset, once per scale."""
    for ds in metadata.dataset_ids(ref):
        for res in metadata.package(ds, ref)["resources"]:
            for f in res["schema"]["fields"]:
                if f.get("geo:role", "variable") == "variable":
                    yield ds, f, res


def search(text: str, dataset: str | None = None, ref: str | None = None) -> pd.DataFrame:
    """Find variables whose name, label or description contain every word of ``text``.

    Matching ignores case and accents (``"educacion"`` finds "Educación"). Results
    are ranked: matches in the variable name or label come first.

    Parameters
    ----------
    text
        One or more words, e.g. ``"poverty"`` or ``"night lights"``
    dataset
        Search only this dataset

    Returns
    -------
    pandas.DataFrame
        One row per variable and scale: ``dataset``, ``variable``, ``label``, ``unit``,
        ``years``, ``scale``, ``units`` (with data) and ``description``. Pass the
        ``dataset`` and ``variable`` to ``geo.load(dataset, variables=variable)``.
    """
    words = _fold(text).split()
    if not words:
        raise ValueError("Pass one or more words to search for, e.g. geo.search('poverty')")
    rows = []
    for ds, f, res in _variables(ref):
        if dataset and ds != dataset:
            continue
        head = _fold(f"{f['name']} {f.get('title', '')}")
        hay = f"{head} {_fold(f.get('description', ''))} {_fold(ds)}"
        if not all(w in hay for w in words):
            continue
        rows.append({"dataset": ds, "variable": f["name"], "label": f.get("title", f["name"]),
                     "unit": f.get("geo:unit", ""), "years": metadata.periods_text(res),
                     "scale": res["geo:scale"], "units": res.get("geo:units"),
                     "description": f.get("description", ""),
                     "_score": sum(w in head for w in words)})
    columns = ["dataset", "variable", "label", "unit", "years", "scale", "units", "description"]
    if not rows:
        return pd.DataFrame(columns=columns)
    out = pd.DataFrame(rows).sort_values(["_score", "dataset"], ascending=[False, True], kind="stable")
    out["units"] = out["units"].astype("Int64")
    return out[columns].reset_index(drop=True)


def reference_years(dataset: str, variable: str | None = None, scale: str | None = None,
                    ref: str | None = None) -> pd.DataFrame:
    """The actual years behind each stored year, one row per variable and stored year.

    Some panels store values at nominal years: the SDG Atlas, for example, stores its
    initial values at 2012 and its final values at 2024, while an indicator may come
    from a survey of 2008 and 2023.

    Parameters
    ----------
    dataset
        Dataset id
    variable
        One variable (default: all)
    scale
        The resource's scale (default: the dataset's native scale)

    Returns
    -------
    pandas.DataFrame
        Columns ``variable``, ``label``, ``year`` (as stored) and ``reference`` (the
        actual years; the stored year when they are the same).
    """
    res = metadata.resource(dataset, scale, ref)
    years = metadata.resource_years(res)
    rows = []
    for f in res["schema"]["fields"]:
        if f.get("geo:role", "variable") != "variable" or (variable and f["name"] != variable):
            continue
        actual = f.get("geo:reference_years") or {}
        for y in years:
            if not actual or str(y) in actual:
                rows.append({"variable": f["name"], "label": f.get("title", f["name"]), "year": y,
                             "reference": str(actual.get(str(y), y))})
    if variable and not rows:
        raise ValueError(f"{dataset!r} has no variable {variable!r}; see geo.dictionary({dataset!r})")
    return pd.DataFrame(rows, columns=["variable", "label", "year", "reference"])


def breaks(dataset: str, variable: str | None = None, ref: str | None = None) -> pd.DataFrame:
    """The breaks in a dataset's series, recorded in its metadata (``geo:breaks``).

    A ``seam`` is where the series changes its source or sensor, a ``step`` where an input
    changes within a source, and a ``partial`` period has fewer months or less coverage. The
    functions that compare periods (``change``, ``map(change=True)``, ``beta_convergence``,
    ``trend``, ``transitions``...) warn (``geo.BreakWarning``) when the periods they compare
    cross a break, and their ``.interpret()`` says so; an ``adjusted`` break (the dataset
    corrects for it) only gives a note.

    Parameters
    ----------
    dataset
        Dataset id
    variable
        Only the breaks that apply to this variable

    Returns
    -------
    pandas.DataFrame
        One row per break: ``kind``, ``between`` (the last period before it and the first
        after it, ``"2011 | 2012"``), ``periods`` (the partial periods), ``label``,
        ``description``, ``adjusted`` and ``fields`` (the variables it applies to; empty:
        all). Empty when the dataset records none.
    """
    rows = []
    known = {f["name"] for f in metadata.all_fields(dataset, ref)}
    if variable is not None and variable not in known:
        raise ValueError(f"{dataset!r} has no variable {variable!r}; see geo.dictionary({dataset!r})")
    for entry in metadata.breaks(dataset, ref):
        if variable is not None and not _time._applies(entry, variable):
            continue
        rows.append({"kind": entry.get("kind", ""),
                     "between": " | ".join(str(p) for p in entry.get("between", [])),
                     "periods": ", ".join(str(p) for p in entry.get("periods", [])),
                     "label": entry.get("label", ""), "description": entry.get("description", ""),
                     "adjusted": bool(entry.get("adjusted", False)),
                     "fields": ", ".join(entry.get("fields", []))})
    return pd.DataFrame(rows, columns=["kind", "between", "periods", "label", "description", "adjusted", "fields"])


def _docs_url(dataset: str) -> str:
    """The dataset's folder on GitHub, where its README (the generated documentation) is shown."""
    repo = project.config()["repository"]
    return f"https://github.com/{repo}/tree/{project.config().get('default_ref', 'main')}/data/{dataset}"


def _year(pkg: dict) -> str:
    return str(pkg.get("geo:updated", ""))[:4] or "n.d."


def cite(dataset: str, style: str = "apa", ref: str | None = None) -> str:
    """How to cite a dataset: its original sources first, then the observatory that processes and
    maintains the data, then the other sources (boundaries, intermediaries).

    Parameters
    ----------
    dataset
        Dataset id
    style
        ``"apa"`` (plain text, one citation per paragraph) or ``"bibtex"`` (the observatory's
        BibTeX entry, with every citation in APA as comments above it)

    Returns
    -------
    str
        A string; print it: ``print(geo.cite("<dataset>"))``.
    """
    pkg = metadata.package(dataset, ref)
    cited = metadata.citations(pkg)
    if style == "apa":
        return "\n\n".join(cited)
    if style == "bibtex":
        cfg = project.config()
        entry = (cfg.get("citation") or {}).get("bibtex")
        if not entry or pkg.get("geo:citation"):
            key = re.sub(r"[^a-z0-9]", "", cfg.get("short_name", cfg["name"]).lower()) + f"_{dataset}_{_year(pkg)}"
            entry = (f"@misc{{{key},\n"
                     f"  author       = {{{{{cfg['name']}}}}},\n"
                     f"  title        = {{{{{pkg['title']}}}}},\n"
                     f"  year         = {{{_year(pkg)}}},\n"
                     f"  howpublished = {{\\url{{{_docs_url(dataset)}}}}},\n"
                     f"  note         = {{Dataset {dataset}, {cfg['name']}}}\n}}")
        comments = "\n".join(f"% {i}. {c}" for i, c in enumerate(cited, 1))
        return f"% Cite, in this order:\n{comments}\n\n{entry.strip()}"
    raise ValueError("style must be 'apa' or 'bibtex'")


class DatasetInfo:
    """A dataset's documentation, printed as text (or as HTML in a notebook). ``.dict`` holds it all."""

    def __init__(self, dataset: str, ref: str | None = None):
        pkg = metadata.package(dataset, ref)
        self.dataset = dataset
        self.dict = pkg
        self.title = pkg.get("title", dataset)
        self.description = pkg.get("description", "")
        self.coverage = [{"scale": r["geo:scale"], "units": r.get("geo:units"),
                          "years": metadata.periods_text(r), "frequency": metadata.frequency(r),
                          "variables": sum(f.get("geo:role", "variable") == "variable" for f in r["schema"]["fields"])}
                         for r in pkg["resources"]]
        self.breaks = [_break_text(b) for b in pkg.get("geo:breaks", [])]
        mappings: dict[str, int] = {}
        for f in metadata.all_fields(dataset, ref):
            if f.get("geo:reference_years"):
                text = "; ".join(f"{k}: {v}" for k, v in f["geo:reference_years"].items())
                mappings[text] = mappings.get(text, 0) + 1
        self.reference_years = mappings
        self.licenses = [lic.get("title") or lic.get("name", "") for lic in pkg.get("licenses", [])]
        self.sources = [{"title": s.get("title", ""), "creator": s.get("geo:creator", ""),
                         "role": s.get("geo:role", ""),
                         "license": (s.get("geo:license") or {}).get("title") or (s.get("geo:license") or {}).get("name", ""),
                         "credit": s.get("geo:attribution", "")} for s in pkg.get("sources", [])]
        self.citations = metadata.citations(pkg)
        self.notes = list(pkg.get("geo:notes", []))
        self.notebooks = [n.get("title", "") for n in pkg.get("geo:notebooks", [])]
        self.docs = _docs_url(dataset)

    def _coverage_lines(self) -> list[str]:
        out = []
        for c in self.coverage:
            units = f"{c['units']} {c['scale']} units" if c["units"] is not None else f"{c['scale']} units"
            monthly = " (monthly)" if c.get("frequency") == "monthly" else ""
            out.append(f"{units}, {c['years']}{monthly}, {c['variables']} variables")
        return out

    def __repr__(self) -> str:
        wrap = lambda t, ind="  ": textwrap.fill(t, 96, initial_indent=ind, subsequent_indent=ind)
        lines = [f"{self.title}  [{self.dataset}]", "", wrap(self.description), "", "Coverage"]
        lines += [f"  - {t}" for t in self._coverage_lines()]
        if self.reference_years:
            lines += ["", "Actual years behind the stored years (geo.reference_years)"]
            lines += [f"  - {k}  ({n} variables)" for k, n in self.reference_years.items()]
        if self.breaks:
            lines += ["", "Breaks in the series (geo.breaks)", *[wrap(f"- {b}") for b in self.breaks]]
        lines += ["", "License of the published files", *[f"  - {lic}" for lic in self.licenses], "", "Sources"]
        for s in self.sources:
            lines.append(wrap(f"- {s['title']}"))
            if s["license"]:
                lines.append(wrap(f"License: {s['license']}", "    "))
        if self.citations:
            lines += ["", "Cite, in this order (geo.cite)", *[wrap(f"{i}. {c}") for i, c in enumerate(self.citations, 1)]]
        if self.notes:
            lines += ["", "Notes", *[wrap(f"- {n}") for n in self.notes]]
        if self.notebooks:
            lines += ["", "Notebooks", *[f"  - {n}" for n in self.notebooks]]
        lines += ["", f"Documentation: {self.docs}"]
        return "\n".join(lines)

    def _repr_html_(self) -> str:
        e = html.escape
        li = lambda items: "<ul>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>"
        parts = [f"<h3>{e(self.title)} <code>{e(self.dataset)}</code></h3>", f"<p>{e(self.description)}</p>",
                 "<h4>Coverage</h4>", li(self._coverage_lines())]
        if self.reference_years:
            parts += ["<h4>Actual years behind the stored years</h4>",
                      li(f"{k} ({n} variables)" for k, n in self.reference_years.items())]
        if self.breaks:
            parts += ["<h4>Breaks in the series</h4>", li(self.breaks)]
        parts += ["<h4>License of the published files</h4>", li(self.licenses), "<h4>Sources</h4>",
                  li(f"{s['title']}" + (f" — License: {s['license']}" if s["license"] else "") for s in self.sources)]
        if self.citations:
            parts += ["<h4>Cite, in this order</h4>", "<ol>" + "".join(f"<li>{e(c)}</li>" for c in self.citations) + "</ol>"]
        if self.notes:
            parts += ["<h4>Notes</h4>", li(self.notes)]
        if self.notebooks:
            parts += ["<h4>Notebooks</h4>", li(self.notebooks)]
        parts.append(f'<p><a href="{e(self.docs)}" target="_blank">Documentation</a></p>')
        return "<div>" + "".join(parts) + "</div>"


def _break_text(entry: dict) -> str:
    """A break in words: ``"seam between 2011 and 2012: <label> (adjusted)"``."""
    if entry.get("between"):
        a, b = entry["between"]
        where = f"{entry.get('kind', 'break')} between {a} and {b}"
    else:
        where = f"partial: {', '.join(str(p) for p in entry.get('periods', []))}"
    return f"{where}: {entry.get('label', '')}" + (" (adjusted for in this dataset)" if entry.get("adjusted") else "")


def info(dataset: str, ref: str | None = None) -> DatasetInfo:
    """What a dataset is: description, coverage (scales, units, years or months), actual
    reference years, breaks in its series, license, sources with their licenses, citation,
    notes and notebooks.

    Parameters
    ----------
    dataset
        Dataset id (see ``geo.datasets()``)

    Returns
    -------
    DatasetInfo
        A ``DatasetInfo``: in a notebook it displays as formatted HTML; ``print()``
        gives plain text, and ``.dict`` the full datapackage.
    """
    return DatasetInfo(dataset, ref)


# --- labels and summaries ----------------------------------------------------------------

_DERIVED = [  # suffixes written by geo.change() and the wide tables, most specific first
    (r"^(?P<v>.+)_pct_change$", "% change in {label}"),
    (r"^(?P<v>.+)_annual_change$", "Annual change in {label}"),
    (r"^(?P<v>.+)_rank_change$", "Rank change in {label}"),
    (r"^(?P<v>.+)_rank_(?P<y>\d{4})$", "Rank in {label}, {y}"),
    (r"^(?P<v>.+)_rank_(?P<y>\d{4})m(?P<m>\d{2})$", "Rank in {label}, {y}-{m}"),
    (r"^(?P<v>.+)_change$", "Change in {label}"),
    (r"^(?P<v>.+)_(?P<y>\d{4})$", "{label}, {y}"),
    (r"^(?P<v>.+)_(?P<y>\d{4})m(?P<m>\d{2})$", "{label}, {y}-{m}"),
]


def _scale_label(name: str) -> str | None:
    try:
        return get_scale(name).label
    except KeyError:
        return None


def labels(data, own: dict[str, str] | None = None, ref: str | None = None) -> dict[str, str]:
    """Readable labels for the columns of a panel (or every field of a dataset id).

    Variables take their metadata ``title``; columns written by ``geo.change()``
    (``<var>_2024``, ``<var>_change``...) are labelled from their variable; group
    columns (``department``) take the scale's label.

    Parameters
    ----------
    data
        A panel (any DataFrame) or a dataset id
    own
        Labels for columns of your own, ``{column: label}``. They are stored on the
        table, so the figures, tables and readings of the analysis functions use them

    Returns
    -------
    dict
        ``{column: label}`` for the columns it knows. Pass it to Plotly:
        ``px.scatter(df, x=..., y=..., labels=geo.labels(df))``.
    """
    if own is not None:
        if isinstance(data, str):
            raise TypeError("own= labels need a table, not a dataset id")
        data.attrs["geo_labels"] = {**(data.attrs.get("geo_labels") or {}), **{str(k): str(v) for k, v in own.items()}}
    if isinstance(data, str):
        return {f["name"]: f.get("title", f["name"]) for f in metadata.all_fields(data, ref=ref)}
    known = {k: f.get("title", k) for k, f in metadata.field_index(ref).items()}
    for dataset in dict.fromkeys(_time.datasets_of(data).values()):   # the dataset the table came from wins
        try:
            known.update({f["name"]: f.get("title", f["name"]) for f in metadata.all_fields(dataset, ref)})
        except KeyError:                                            # a dataset that is not (or no longer) here
            continue
    known.update({"geo_id": "geo ID", "name": "Unit name", "year": "Year", "month": "Month", "n_units": "Units",
                  "n_months": "Months with data", "coverage": "Share of units with data", "scale": "Scale"})
    out = {}
    for col in data.columns:
        if col in known:
            out[col] = known[col]
            continue
        scale_label = _scale_label(col)
        if scale_label:
            out[col] = scale_label
            continue
        for pattern, template in _DERIVED:
            m = re.match(pattern, col)
            if m and m.group("v") in known:
                out[col] = template.format(label=known[m.group("v")], y=m.groupdict().get("y", ""),
                                           m=m.groupdict().get("m", ""))
                break
    out.update({c: label for c, label in (data.attrs.get("geo_labels") or {}).items() if c in data.columns})
    return out


def describe(df: pd.DataFrame, variables=None, by: str | None = "year", ref: str | None = None) -> pd.DataFrame:
    """Summary statistics of a panel's variables, per ``by`` group (default: per year).

    Parameters
    ----------
    df
        A panel, e.g. from ``geo.load``
    variables
        A variable or list of them (default: every numeric variable)
    by
        A column to group by: ``"year"`` (default), ``None`` to pool all rows, or a
        group such as ``"department"`` (after ``geo.load(..., groups=["department"])``)

    Returns
    -------
    pandas.DataFrame
        One row per variable (and group): ``variable``, ``label``, ``unit``, ``count``,
        ``mean``, ``std``, ``min``, ``p25``, ``median``, ``p75`` and ``max``.
    """
    skip = {"geo_id", "year", "month", "n_units", "n_months", "coverage"} | ({by} if by else set())
    if variables is None:
        variables = [c for c in df.columns if c not in skip and c != "geometry" and not c.endswith("_id")
                     and pd.api.types.is_numeric_dtype(df[c])]
    elif isinstance(variables, str):
        variables = [variables]
    index = metadata.field_index(ref)
    names = labels(df[[*variables]], ref=ref)
    data = df.drop(columns="geometry", errors="ignore")
    long = data.melt(id_vars=[by] if by else [], value_vars=variables, var_name="variable")
    keys = ["variable", by] if by else ["variable"]
    g = long.groupby(keys, sort=False)["value"]
    out = pd.DataFrame({"count": g.count(), "mean": g.mean(), "std": g.std(), "min": g.min(),
                        "p25": g.quantile(0.25), "median": g.median(), "p75": g.quantile(0.75),
                        "max": g.max()}).reset_index()
    out.insert(1, "label", out["variable"].map(names).fillna(out["variable"]))
    out.insert(2, "unit", out["variable"].map(lambda v: index.get(v, {}).get("geo:unit", "")))
    order = {v: i for i, v in enumerate(variables)}
    out = out.sort_values([by] if by else [], kind="stable") if by else out
    out = out.sort_values("variable", key=lambda s: s.map(order), kind="stable").reset_index(drop=True)
    return out
