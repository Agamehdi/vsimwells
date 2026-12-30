"""Reading, unit conversion and aggregation. No Streamlit calls in this file."""
import ast
import io
import re
import zipfile

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- conversions
BBL = 6.28981        # bbl per m3
SCF = 35.31467       # scf per m3
PSI = 14.50377       # psi per bar
GOR_F = SCF / BBL    # sm3/sm3 -> scf/stb

FIELD, METRIC = "Field", "Metric"

# key: label, rate column, cumulative column, fluid
STREAMS = {
    "oil":  ("Oil", "QOP", "COP", "liq"),
    "wat":  ("Water", "QWP", "CWP", "liq"),
    "gas":  ("Gas", "QGP", "CGP", "gas"),
    "wi":   ("Water injection", "QWI", "CWI", "liq"),
    "gi":   ("Gas injection", "QGI", "CGI", "gas"),
    "gl":   ("Gas lift", "QGLG", "CGLG", "gas"),
}
RATE_COLS = [v[1] for v in STREAMS.values()]
CUM_COLS = [v[2] for v in STREAMS.values()]

RATE_U = {
    ("liq", FIELD): (BBL / 1e3, "Mstb/d"), ("liq", METRIC): (1.0, "m³/d"),
    ("gas", FIELD): (SCF / 1e6, "MMscf/d"), ("gas", METRIC): (1.0, "m³/d"),
}
CUM_U = {
    ("liq", FIELD): (BBL / 1e6, "MMstb"), ("liq", METRIC): (1e-6, "mln m³"),
    ("gas", FIELD): (SCF / 1e9, "Bscf"), ("gas", METRIC): (1e-9, "bln m³"),
}

# every plottable measure: label, kind, stream
MEASURES = {f"{k}_rate": (f"{v[0]} rate", "rate", k) for k, v in STREAMS.items()}
MEASURES["liq_rate"] = ("Liquid rate", "rate", "liq")
MEASURES |= {f"{k}_cum": (f"Cumulative {v[0].lower()}", "cum", k) for k, v in STREAMS.items()}
MEASURES |= {
    "wcut": ("Water cut", "ratio", None),
    "gor": ("Gas-oil ratio", "ratio", None),
    "bhp": ("Average BHP, flowing wells", "ratio", None),
    "thp": ("Average THP, flowing wells", "ratio", None),
    "n_prod": ("Active producers", "count", None),
    "n_wi": ("Active water injectors", "count", None),
    "n_gi": ("Active gas injectors", "count", None),
}


def unit_of(measure, system):
    """(factor from base unit, unit label)"""
    _, kind, s = MEASURES[measure]
    fluid = "liq" if s == "liq" else (STREAMS[s][3] if s else None)
    if kind == "rate":
        return RATE_U[(fluid, system)]
    if kind == "cum":
        return CUM_U[(fluid, system)]
    f = system == FIELD
    return {
        "wcut": (100.0, "%"),
        "gor": (GOR_F, "scf/stb") if f else (1.0, "m³/m³"),
        "bhp": (PSI, "psi") if f else (1.0, "bar"),
        "thp": (PSI, "psi") if f else (1.0, "bar"),
    }.get(measure, (1.0, "wells"))


# ------------------------------------------------------------- custom columns
GAS_UNITS = {"MMscf/d": SCF / 1e6, "Mscf/d": SCF / 1e3, "scf/d": SCF,
             "m³/d": 1.0, "thousand m³/d": 1e-3, "million m³/d": 1e-6}
LIQ_UNITS = {"MMstb/d": BBL / 1e6, "Mstb/d": BBL / 1e3, "stb/d": BBL,
             "m³/d": 1.0, "thousand m³/d": 1e-3}
RESULTS = ["Gas rate", "Liquid rate", "Other"]
FORMULA_NAMES = {
    "QOP": "oil rate", "QWP": "water rate", "QGP": "gas rate", "QWI": "water injection rate",
    "QGI": "gas injection rate", "QGLG": "gas lift rate", "COP": "cumulative oil", "CWP": "cumulative water",
    "CGP": "cumulative gas", "CWI": "cumulative water injection", "CGI": "cumulative gas injection",
    "CGLG": "cumulative gas lift", "WCUT": "water cut, fraction", "GOR": "gas unit / liquid unit",
    "BHP": "average BHP, bar", "THP": "average THP, bar", "NPROD": "active producers",
    "NWI": "active water injectors", "NGI": "active gas injectors", "YEAR": "calendar year"}
_BIN = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide, ast.Pow: np.power}
_CMP = {ast.Gt: np.greater, ast.GtE: np.greater_equal, ast.Lt: np.less, ast.LtE: np.less_equal}
_FUN = {"max": (np.maximum, 2), "min": (np.minimum, 2), "abs": (np.abs, 1), "sqrt": (np.sqrt, 1),
        "log": (np.log, 1), "exp": (np.exp, 1), "if": (np.where, 3)}


class FormulaError(ValueError):
    pass


def parse_formula(text):
    """Return (syntax tree, set of column names). Only arithmetic is accepted, nothing is executed."""
    t = str(text).strip().lstrip("=")
    for a, b in (("−", "-"), ("–", "-"), ("×", "*"), ("÷", "/"), ("^", "**"), ("[", ""), ("]", "")):
        t = t.replace(a, b)
    t = re.sub(r"\bif\s*\(", "IF_(", t, flags=re.I)     # 'if' is a reserved word in Python
    if not t:
        raise FormulaError("the formula is empty")
    if len(t) > 500:
        raise FormulaError("the formula is longer than 500 characters")
    try:
        tree = ast.parse(t, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        raise FormulaError("the formula is not complete. Use + - * / ( ) and a point for decimals") from None
    used = set()

    def check(n):
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            check(n.left), check(n.right)
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            check(n.operand)
        elif isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _CMP:
            check(n.left), check(n.comparators[0])
        elif isinstance(n, ast.Constant) and type(n.value) in (int, float):
            pass
        elif isinstance(n, ast.Name):
            if n.id.upper() not in FORMULA_NAMES:
                raise FormulaError(f"'{n.id}' is not a known column")
            used.add(n.id.upper())
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            f = n.func.id.lower().rstrip("_")
            if f not in _FUN:
                raise FormulaError(f"'{n.func.id}' is not a known function")
            if len(n.args) != _FUN[f][1]:
                raise FormulaError(f"{f}() needs {_FUN[f][1]} value(s)")
            [check(a) for a in n.args]
        else:
            raise FormulaError("only numbers, column names, + - * / ^ ( ) and the listed functions are allowed")
    check(tree)
    if not used:
        raise FormulaError("the formula uses no column")
    return tree, used


def formula_inputs(x, used, gas_unit, liq_unit):
    """Columns named in the formula, converted from base units to the units chosen for it."""
    g, l = GAS_UNITS[gas_unit], LIQ_UNITS[liq_unit]
    fac = {c: (g if fl == "gas" else l) for _, q, cum, fl in STREAMS.values() for c in (q, cum)}
    out = {}
    for n in used:
        if n in fac:
            out[n] = x[n] * fac[n]
        elif n == "WCUT":
            out[n] = x["QWP"] / (x["QOP"] + x["QWP"])
        elif n == "GOR":
            out[n] = x["QGP"] * g / (x["QOP"] * l)
        elif n in ("BHP", "THP"):
            out[n] = x["s_" + n] / x["c_" + n]
        elif n == "YEAR":
            out[n] = pd.Series((x.index - pd.Timedelta(days=1)).year.astype(float), index=x.index)
        else:
            out[n] = x[{"NPROD": "n_prod", "NWI": "n_wi", "NGI": "n_gi"}[n]]
    return {k: np.asarray(v, float) for k, v in out.items()}


def run_formula(tree, values):
    def ev(n):
        if isinstance(n, ast.BinOp):
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp):
            return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
        if isinstance(n, ast.Compare):
            return _CMP[type(n.ops[0])](ev(n.left), ev(n.comparators[0]))
        if isinstance(n, ast.Constant):
            return float(n.value)
        if isinstance(n, ast.Name):
            return values[n.id.upper()]
        return _FUN[n.func.id.lower().rstrip("_")][0](*[ev(a) for a in n.args])
    with np.errstate(all="ignore"):
        v = np.asarray(ev(tree), float)
    return np.where(np.isfinite(v), v, np.nan)


# a custom column is a plain tuple so that it can be a cache key
CUSTOM_FIELDS = ("name", "formula", "gas_unit", "liq_unit", "result", "unit", "no_negative")


def custom_key(name):
    return "cx_" + re.sub(r"\W+", "_", name.strip().lower())


def adds_up(c):
    """True if value x days is meaningful, so a cumulative exists."""
    return c[4] != "Other" or c[5].strip().lower().endswith("/d")


def eval_custom(c, x):
    """Value of a custom column in base units (m3/d for gas and liquid rates)."""
    tree, used = parse_formula(c[1])
    v = run_formula(tree, formula_inputs(x, used, c[2], c[3])) * np.ones(len(x))
    if c[6]:
        v = np.where(np.isnan(v), np.nan, np.maximum(v, 0.0))
    return v / {"Gas rate": GAS_UNITS[c[2]], "Liquid rate": LIQ_UNITS[c[3]]}.get(c[4], 1.0)


def has_constant(c):
    """True if the formula does not vanish when every rate is zero (fixed fuel, flare...)."""
    tree, used = parse_formula(c[1])
    v = run_formula(tree, {k: np.zeros(1) for k in used})
    return bool(np.nan_to_num(v).any())


# -------------------------------------------------------------------- reading
TYPE_WORDS = {"string", "real", "date", "integer", "int", "float", "double", "text", "number"}


class InputError(ValueError):
    pass


def _read_text(buf):
    """Read CSV-like text; tolerates a type row (String, Real...) under the header."""
    head = buf.read(20000)
    buf.seek(0)
    if isinstance(head, bytes):
        head = head.decode("utf-8-sig", "replace")
    lines = head.splitlines()
    if not lines:
        raise InputError("the file is empty")
    sep = max([",", ";", "\t"], key=lines[0].count)
    skip = None
    if len(lines) > 1:
        words = [w.strip().strip('"').lower() for w in lines[1].split(sep)]
        if words and all(w in TYPE_WORDS or w == "" for w in words):
            skip = [1]
    want = {"case", "class", "item", "source", "date", "bhp", "thp"} | {
        c.lower() for c in RATE_COLS + CUM_COLS}
    return pd.read_csv(buf, sep=sep, skiprows=skip, skipinitialspace=True,
                       usecols=lambda c: c.strip().lower() in want, encoding="utf-8-sig",
                       low_memory=False)


def read_tables(name, fileobj):
    """Yield (name, DataFrame) for .csv/.txt, .csv.gz, .zip and .parquet"""
    low = name.lower()
    fileobj.seek(0)
    if low.endswith(".parquet"):
        yield name, pd.read_parquet(fileobj)
    elif low.endswith(".gz"):
        import gzip
        with gzip.open(fileobj) as g:
            yield name, _read_text(io.BytesIO(g.read()))
    elif low.endswith(".zip"):
        with zipfile.ZipFile(fileobj) as z:
            members = [m for m in z.namelist() if m.lower().endswith((".csv", ".txt"))
                       and not m.startswith("__MACOSX")]
            if not members:
                raise InputError("no .csv inside the zip")
            for m in members:
                yield m.split("/")[-1], _read_text(io.BytesIO(z.read(m)))
    else:
        yield name, _read_text(fileobj)


def prepare(raw, name):
    """Standardise one table. Returns (frame, qc_rows).

    Output rates are m3/d. Each cumulative is stored as the volume added in the
    time step (m3), so any selection of wells can be summed and accumulated.
    """
    canon = {c.lower(): c for c in ["Case", "class", "item", "source", "DATE", "BHP", "THP"]
             + RATE_COLS + CUM_COLS}
    raw = raw.rename(columns={c: canon[c.strip().lower()] for c in raw.columns
                              if c.strip().lower() in canon})
    missing = [c for c in ("item", "DATE") if c not in raw]
    if missing:
        raise InputError(f"column {' and '.join(missing)} not found")
    if not any(c in raw for c in RATE_COLS):
        raise InputError("no rate column found (QOP, QWP, QGP, QWI, QGI, QGLG)")

    d = raw.copy()
    d["DATE"] = pd.to_datetime(d["DATE"], errors="coerce")
    bad_dates = int(d["DATE"].isna().sum())
    d = d[d["DATE"].notna() & d["item"].notna()]
    if "class" in d and d["class"].nunique() > 1 and (d["class"].astype(str).str.upper() == "WELL").any():
        d = d[d["class"].astype(str).str.upper() == "WELL"]   # field/group rows would double count
    if d.empty:
        raise InputError("no rows with a valid date and well name")
    stem = re.sub(r"\.(csv|txt|gz|zip|parquet)", "", name, flags=re.I)
    d["Case"] = d["Case"].fillna(stem).astype(str).str.strip() if "Case" in d else stem
    if "source" in d and d["source"].nunique() > 1:
        d["Case"] = d["Case"] + " | " + d["source"].astype(str)
    d["item"] = d["item"].astype(str).str.strip()

    has_cum = {c: c in d for c in CUM_COLS}
    absent = [k for k, v in STREAMS.items() if v[1] not in d]
    for c in RATE_COLS + CUM_COLS + ["BHP", "THP"]:
        d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0.0).astype("float64") if c in d else 0.0
    dup = int(d.duplicated(["Case", "item", "DATE"]).sum())
    d = d.drop_duplicates(["Case", "item", "DATE"], keep="last")
    d = d.sort_values(["Case", "item", "DATE"], ignore_index=True)

    # length of the step that ends on each date
    grid = d[["Case", "DATE"]].drop_duplicates().sort_values(["Case", "DATE"])
    grid["dt"] = grid.groupby("Case")["DATE"].diff().dt.total_seconds().div(86400).fillna(0.0)
    d = d.merge(grid, on=["Case", "DATE"], how="left")
    d["Case"], d["item"] = d["Case"].astype("category"), d["item"].astype("category")

    qc = []
    first = ~d.duplicated(["Case", "item"])
    for _, (label, q, c, _fluid) in STREAMS.items():
        calc = d[q] * d["dt"]
        if has_cum[c]:
            inc = d.groupby(["Case", "item"], observed=True)[c].diff()
            step = inc.notna()
            from_file, from_rate = inc[step].sum(), calc[step].sum()
            # find out whether the file reports m3, thousand m3 or million m3
            scale = 1.0
            if from_file > 0 and from_rate > 0:
                scale = min((1.0, 1e3, 1e6), key=lambda s: abs(np.log(from_file * s / from_rate)))
            elif from_file > 0 or d[c].max() > 0:
                scale = np.nan
            qc.append({"stream": label, "cum": c, "scale": scale, "file_m3": from_file,
                       "rate_m3": from_rate, "drops": int((inc < -1e-6 * d[c].abs().clip(lower=1)).sum())})
            d["hist_" + c] = d[c].where(first, 0.0)
            d["sim_" + c] = inc.fillna(0.0)
        else:
            qc.append({"stream": label, "cum": c, "scale": None, "file_m3": np.nan,
                       "rate_m3": calc.sum(), "drops": 0})
            d["hist_" + c] = 0.0
            d["sim_" + c] = calc
    known = [r["scale"] for r in qc if r["scale"] and np.isfinite(r["scale"])]
    fallback = max(set(known), key=known.count) if known else 1.0
    for r in qc:
        if r["scale"] is None:
            continue
        if not np.isfinite(r["scale"]):
            r["scale"] = fallback
        d["hist_" + r["cum"]] *= r["scale"]
        d["sim_" + r["cum"]] *= r["scale"]
        r["file_m3"] *= r["scale"]

    d["n_prod"] = ((d["QOP"] + d["QWP"] + d["QGP"]) > 0).astype("int8")
    d["n_wi"] = (d["QWI"] > 0).astype("int8")
    d["n_gi"] = (d["QGI"] > 0).astype("int8")
    flowing = (d["n_prod"] + d["n_wi"] + d["n_gi"]) > 0
    for p in ("BHP", "THP"):     # 0 = no value, 1000 bar and above = limit placeholder
        ok = flowing & (d[p] > 0) & (d[p] < 1000)
        d["s_" + p] = d[p].where(ok, 0.0)
        d["c_" + p] = ok.astype("int8")
    info = {"file": name, "rows": len(d), "bad_dates": bad_dates, "duplicates": dup, "absent": absent}
    keep = ["Case", "item", "DATE", "dt"] + RATE_COLS + ["hist_" + c for c in CUM_COLS] + \
           ["sim_" + c for c in CUM_COLS] + ["n_prod", "n_wi", "n_gi", "s_BHP", "c_BHP", "s_THP", "c_THP"]
    return d[keep], qc, info


def combine(parts):
    """parts: list of (frame, name, absent streams). Same case name in two files -> kept apart.

    Returns the data and {case: streams that its file does not hold}."""
    seen, out, absent = set(), [], {}
    for f, name, gone in parts:
        cats = list(f["Case"].cat.categories)
        ren = {}
        for c in cats:
            new, k = c, 2
            while new in seen:
                new = f"{c} [{name}]" if k == 2 else f"{c} [{name} {k}]"
                k += 1
            ren[c] = new
            seen.add(new)
            absent[new] = tuple(gone)
        if any(k != v for k, v in ren.items()):
            f = f.assign(Case=f["Case"].cat.rename_categories(ren))
        out.append(f)
    if len(out) == 1:
        return out[0], absent
    d = pd.concat([f.assign(Case=f["Case"].astype(str), item=f["item"].astype(str)) for f in out],
                  ignore_index=True)
    d["Case"], d["item"] = d["Case"].astype("category"), d["item"].astype("category")
    return d, absent


# ------------------------------------------------------------ well attributes
NAME_RE = re.compile(r"^([A-Za-z0-9]+)_([GPW])([A-Z])(.+)_([A-Za-z0-9]+)$")
TYPE_LETTER = {"P": "Producer", "W": "Water injector", "G": "Gas injector"}


def well_table(d):
    """One row per well: type from its volumes, the rest parsed from the name."""
    vol = d.groupby("item", observed=True)[["hist_" + c for c in CUM_COLS] + ["sim_" + c for c in CUM_COLS]].sum()
    tot = pd.DataFrame({c: vol["hist_" + c] + vol["sim_" + c] for c in CUM_COLS})
    t0 = d.groupby("Case", observed=True)["DATE"].min()
    at0 = d[d["DATE"] == d["Case"].map(t0).astype("datetime64[ns]")]
    old = at0.groupby("item", observed=True)[["hist_" + c for c in CUM_COLS] + RATE_COLS].sum().sum(axis=1)
    rows = []
    for w in tot.index:
        m, t = NAME_RE.match(w), tot.loc[w]
        prod, wi, gi = t["COP"] + t["CGP"] + t["CWP"] > 0, t["CWI"] > 0, t["CGI"] > 0
        if prod and (wi or gi):
            typ = "Producer then injector"
        elif wi and gi:
            typ = "Water and gas injector"
        elif prod or wi or gi:
            typ = "Producer" if prod else "Water injector" if wi else "Gas injector"
        else:
            typ = TYPE_LETTER.get(m.group(2), "Unknown") if m else "Unknown"
        active = prod or wi or gi
        rows.append({
            "item": w,
            "Reservoir": m.group(1) if m else "Not in name",
            "Well type": typ,
            "Platform": m.group(3) if m else "Not in name",
            "Name suffix": m.group(5) if m else "Not in name",
            "Status": "Existing" if old.get(w, 0) > 0 else "New" if active else "Never active",
        })
    return pd.DataFrame(rows).set_index("item")


# ---------------------------------------------------------------- aggregation
SUM_COLS = RATE_COLS + ["hist_" + c for c in CUM_COLS] + ["sim_" + c for c in CUM_COLS] + \
    ["n_prod", "n_wi", "n_gi", "s_BHP", "c_BHP", "s_THP", "c_THP"]


def aggregate(d, wells, cases, start, end, group=None, freq="As reported",
              cum_from_start=False, cum_source="Simulator", custom=()):
    """Sum selected wells per case (and group) on each case's full date grid.

    Rates belong to the step ENDING on the date, so a yearly average gives
    1 January to the previous year. Returns base units (m3/d, m3, bar, fraction).
    """
    out = []
    for case in cases:
        sub = d[d["Case"] == case]
        grid = sub[["DATE", "dt"]].drop_duplicates().sort_values("DATE").set_index("DATE")["dt"]
        sub = sub[sub["item"].isin(wells)]
        if sub.empty:
            continue
        labels = sub["item"].astype(str).map(group) if group is not None else pd.Series("All", index=sub.index)
        g = sub.groupby([labels.rename("group"), "DATE"], observed=True)[SUM_COLS].sum()
        for name in g.index.get_level_values(0).unique():
            x = g.loc[name].reindex(grid.index, fill_value=0.0).astype("float64")
            for c in CUM_COLS:
                q = RATE_COLS[CUM_COLS.index(c)]
                inc = x["sim_" + c] if cum_source == "Simulator" else x[q] * grid
                # hist_ on the first date is past production; on later dates it is the
                # first-step volume of a new well (already in rate x days)
                past = x["hist_" + c].where(x.index == x.index[0], 0.0)
                late = x["hist_" + c] - past if cum_source == "Simulator" else 0.0
                if cum_from_start:
                    x[c] = (inc + late + past).cumsum()
                else:
                    tot = (inc + late).cumsum()
                    before = tot[tot.index <= start]
                    x[c] = tot - (before.iloc[-1] if len(before) else 0.0)
            x["dt"] = grid
            for c in custom:
                k = custom_key(c[0])
                x[k + "_rate"] = eval_custom(c, x)
                if adds_up(c):
                    tot = (x[k + "_rate"].fillna(0.0) * grid).cumsum()
                    before = tot[tot.index <= start]
                    x[k + "_cum"] = tot - (0.0 if cum_from_start or before.empty else before.iloc[-1])
            x = x[(x.index >= start) & (x.index <= end)]
            if x.empty:
                continue
            if freq != "As reported":
                # the step that ends on the start date lies before the period
                x = _bucket(x[(x.index > start) | (x["dt"] == 0)], freq, custom)
            x = x.drop(columns=[c for c in x if c.startswith(("sim_", "hist_"))])
            x.insert(0, "group", name)
            x.insert(0, "Case", case)
            out.append(x.reset_index(names="DATE"))
    if not out:
        return pd.DataFrame(columns=["DATE", "Case", "group"] + RATE_COLS + CUM_COLS)
    r = pd.concat(out, ignore_index=True)
    liq = r["QOP"] + r["QWP"]
    r["wcut"] = (r["QWP"] / liq).where(liq > 0)
    r["gor"] = (r["QGP"] / r["QOP"]).where(r["QOP"] > 0)
    for p in ("BHP", "THP"):
        r[p.lower()] = (r["s_" + p] / r["c_" + p]).where(r["c_" + p] > 0)
    for k, (_, q, c, _f) in STREAMS.items():
        r[k + "_rate"], r[k + "_cum"] = r[q], r[c]
    r["liq_rate"] = liq
    return r


def _bucket(x, freq, custom=()):
    # a step ending 1 January belongs to December: shift back one day before bucketing
    day = x.index - pd.Timedelta(days=1)
    key = day.to_period("Y" if freq == "Yearly" else "M")
    rates = RATE_COLS + ["s_BHP", "c_BHP", "s_THP", "c_THP"]
    addable = [custom_key(c[0]) for c in custom if adds_up(c)]
    x = x.fillna({k + "_rate": 0.0 for k in addable})
    rates += [k + "_rate" for k in addable]
    w = x[rates].mul(x["dt"], axis=0).groupby(key).sum()
    days = x["dt"].groupby(key).sum()
    y = w.div(days.where(days > 0), axis=0)
    y = y.fillna(x[rates].groupby(key).mean())
    last = x.assign(_end=x.index).groupby(key).last()
    for c in CUM_COLS + ["n_prod", "n_wi", "n_gi"] + [k + "_cum" for k in addable]:
        y[c] = last[c]
    y["dt"] = days
    y.index = y.index.to_timestamp()
    for c in custom:                      # ratios: from the averaged columns, not an average of ratios
        if not adds_up(c):
            y[custom_key(c[0]) + "_rate"] = eval_custom(c, y.set_axis(last["_end"]))
    return y


def well_volumes(d, wells, cases, start, end, cum_source="Simulator"):
    """Volume of each well inside the period, m3. MultiIndex (Case, item)."""
    x = d[d["Case"].isin(cases) & d["item"].isin(wells) & (d["DATE"] > start) & (d["DATE"] <= end)]
    keys = [x["Case"].astype(str), x["item"].astype(str)]
    res = {}
    for k, (_, q, c, _f) in STREAMS.items():
        v = x["sim_" + c] + x["hist_" + c] if cum_source == "Simulator" else x[q] * x["dt"]
        res[k] = v.groupby(keys).sum()
        res[k + "_peak"] = x[q].groupby(keys).max()
    return pd.DataFrame(res)


def first_dates(d, wells, cases):
    """First date each well flows, per case (wide)."""
    x = d[d["Case"].isin(cases) & d["item"].isin(wells) & ((d["n_prod"] + d["n_wi"] + d["n_gi"]) > 0)]
    s = x.groupby([x["Case"].astype(str), x["item"].astype(str)])["DATE"].min()
    return s.unstack(0).reindex(columns=cases)
