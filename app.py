"""Simulation forecast dashboard. Run: streamlit run app.py"""
import gzip
import html
import io
import json
import os
import re

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import data_model as dm
from data_model import FIELD, METRIC, STREAMS

MEASURES = dict(dm.MEASURES)      # custom columns of this session are added below

st.set_page_config(page_title="Forecast Dashboard", page_icon="🛢️", layout="wide")

# ---------------------------------------------------------------- look & feel
NAVY, TEXT, GREEN, RED, BLUE = "#12324A", "#4A5B6A", "#14784F", "#C93A30", "#1F5F8B"
BG, BAND, GRID = "#F5F6F1", "#E0EDE5", "#E6EAE6"
# order checked for colour-blind separation; colour stays with the case/group
SERIES = ["#1F6FA8", "#B3126B", "#D98E04", "#2A9D6F", "#7A5BC4", "#C2561A"]
OTHER = "#9AA5AD"

st.markdown(f"""<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Space+Grotesk:wght@500;700&display=swap');
.stApp, [data-testid="stHeader"] {{background:{BG};}}
.stApp p, .stApp label, .stApp input, .stApp button, .stApp li, .stApp td, .stApp th,
.stApp [data-baseweb] {{font-family:'Inter',sans-serif;}}
.stApp {{color:{TEXT};}}
.note,.csub,.kpi,.legend,.msg,.foot {{font-family:'Inter',sans-serif;}}
.block-container {{padding-top:4rem; max-width:1500px;}}
[data-testid="stSidebar"] {{background:#fff; border-right:1px solid {GRID};}}
.topline {{font-family:'Space Grotesk',sans-serif; font-weight:700; font-size:12.5pt; letter-spacing:.16em;
  text-transform:uppercase; color:{GREEN}; margin:0;}}
.bigtitle {{font-family:'Space Grotesk',sans-serif; font-weight:700; font-size:28pt; line-height:1.15; color:{NAVY}; margin:.15rem 0 .2rem;}}
.note {{font-size:11pt; color:{TEXT}; margin:0 0 .6rem;}}
[class*="st-key-card_"] {{background:#fff; border-radius:16px; padding:16px 18px 10px; box-shadow:0 2px 12px rgba(18,50,74,.07);}}
.ctitle {{font-family:'Space Grotesk',sans-serif; font-weight:700; font-size:14pt; color:{NAVY}; line-height:1.25;}}
.csub {{font-size:10.5pt; color:{TEXT};}}
.kpis {{display:grid; grid-template-columns:repeat(auto-fit,minmax(165px,1fr)); gap:14px; margin:.3rem 0 1rem;}}
.kpi {{background:#fff; border-radius:16px; padding:14px 16px; box-shadow:0 2px 12px rgba(18,50,74,.07);}}
.kpi .l {{font-size:11pt; font-weight:600; color:{TEXT}; margin-bottom:6px;}}
.kpi .r {{display:grid; grid-template-columns:12px 1fr; column-gap:8px; margin-bottom:8px;}}
.kpi .d {{width:10px; height:10px; border-radius:50%; margin-top:10px;}}
.kpi .n {{font-family:'Space Grotesk',sans-serif; font-weight:700; font-size:20pt; color:{NAVY}; line-height:1.2;}}
.kpi .n small {{font-size:10.5pt; font-weight:500; color:{TEXT};}}
.kpi .s {{font-size:9.5pt; color:{TEXT};}}
.pill {{display:inline-block; border-radius:99px; padding:1px 9px; font-size:9.5pt; font-weight:600; color:#fff; white-space:nowrap;}}
.legend {{background:{BAND}; border-radius:12px; padding:9px 16px; font-size:10.5pt; color:{NAVY}; display:flex; flex-wrap:wrap; gap:6px 22px; margin:.2rem 0 1rem;}}
.legend i {{display:inline-block; width:18px; height:4px; border-radius:2px; vertical-align:middle; margin-right:7px;}}
.msg {{font-weight:700; color:{NAVY}; font-size:12pt; margin:.4rem 0 .5rem;}}
.foot {{border-top:1px solid {GRID}; margin-top:1.6rem; padding-top:.5rem; font-size:9.5pt; color:{TEXT}; display:flex; justify-content:space-between;}}
</style>""", unsafe_allow_html=True)

esc = html.escape
# label, chart, table, Excel, text
DATE_FORMATS = {
    "auto": ("Automatic", None, None, None, None),
    "y": ("2026 (year)", "%Y", "YYYY", "yyyy", "%Y"),
    "my": ("Jan 2026", "%b %Y", "MMM YYYY", "mmm yyyy", "%b %Y"),
    "m/y": ("01/2026", "%m/%Y", "MM/YYYY", "mm/yyyy", "%m/%Y"),
    "dmy": ("31.01.2026", "%d.%m.%Y", "DD.MM.YYYY", "dd.mm.yyyy", "%d.%m.%Y"),
    "d/m/y": ("31/01/2026", "%d/%m/%Y", "DD/MM/YYYY", "dd/mm/yyyy", "%d/%m/%Y"),
    "dby": ("31 Jan 2026", "%d %b %Y", "DD MMM YYYY", "dd mmm yyyy", "%d %b %Y"),
    "mdy": ("01/31/2026 (month first)", "%m/%d/%Y", "MM/DD/YYYY", "mm/dd/yyyy", "%m/%d/%Y"),
    "iso": ("2026-01-31", "%Y-%m-%d", "YYYY-MM-DD", "yyyy-mm-dd", "%Y-%m-%d"),
}


def date_fmt(i):
    """Date pattern for charts (1), tables (2), Excel (3) or text (4)."""
    auto = {"Yearly": "y", "Monthly": "my"}.get(FREQ, "dby")
    return DATE_FORMATS[auto if DFMT == "auto" else DFMT][i]


CONFIG = {"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d"],
          "toImageButtonOptions": {"format": "png", "scale": 3}}


def num(v, signed=False):
    if v is None or not np.isfinite(v):
        return "–"
    a = abs(v)
    p = 0 if a >= 1000 else 1 if a >= 100 else 2 if a >= 1 else 3
    if a == 0:
        p = 0
    return f"{v:{'+' if signed else ''},.{p}f}"


def header(top, title, note=""):
    st.markdown(f'<div class="topline">{esc(top)}</div><div class="bigtitle">{esc(title)}</div>'
                f'<div class="note">{esc(note)}</div>', unsafe_allow_html=True)


def card_title(t, sub=""):
    st.markdown(f'<div class="ctitle">{esc(t)}</div><div class="csub">{esc(sub)}</div>', unsafe_allow_html=True)


def legend_band(items):
    st.markdown('<div class="legend">' + "".join(
        f'<span><i style="background:{c}"></i>{esc(n)}</span>' for n, c in items) + "</div>",
        unsafe_allow_html=True)


def style(fig, h=300, unified=True, legend=False):
    fig.update_layout(
        height=h, margin=dict(l=8, r=16, t=10, b=8), paper_bgcolor="#fff", plot_bgcolor="#fff",
        font=dict(family="Inter, sans-serif", size=12, color=TEXT), showlegend=legend,
        legend=dict(orientation="h", y=-0.14, x=0, title=None),
        hovermode="x unified" if unified else "closest",
        hoverlabel=dict(bgcolor="#fff", bordercolor=GRID, font=dict(family="Inter, sans-serif", color=NAVY, size=12)))
    fig.update_xaxes(showgrid=False, linecolor="#C9D1CC", ticks="", automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, automargin=True)
    return fig


def show(fig, key, dates=True):
    if dates:
        hover = date_fmt(1)
        fig.update_xaxes(tickformat=None if DFMT == "auto" else hover, hoverformat=hover)
    st.plotly_chart(fig, theme=None, key=key, config=CONFIG)


def unit_of(m, system):
    c = CUSTOM_BY_MEASURE.get(m)
    if c is None:
        return dm.unit_of(m, system)
    cum = m.endswith("_cum")
    if c[4] != "Other":
        return (dm.CUM_U if cum else dm.RATE_U)[("gas" if c[4] == "Gas rate" else "liq", system)]
    return 1.0, (c[5].strip()[:-2].strip() if cum else c[5].strip()) or "value"


def dual(values, m):
    """Values in the chosen system plus hover text carrying both systems."""
    f, u = unit_of(m, SYS)
    f2, u2 = unit_of(m, METRIC if SYS == FIELD else FIELD)
    v = np.asarray(values, float)
    same = u == u2
    txt = [f"{num(a * f)} {u}" + ("" if same else f"  ({num(a * f2)} {u2})") for a in v]
    return v * f, txt, u


# --------------------------------------------------------------------- inputs
@st.cache_resource(show_spinner="Reading the file…", max_entries=8)
def load_file(file_id, name, _f):
    return [dm.prepare(t, n) + (n,) for n, t in dm.read_tables(name, _f)]


@st.cache_resource(show_spinner="Combining the files…", max_entries=3)
def load_all(ids, _parts):
    d, absent = dm.combine(_parts)
    return d, dm.well_table(d), absent


with st.sidebar:
    st.markdown('<div class="topline">Input</div>', unsafe_allow_html=True)
    files = st.file_uploader("Simulation results (one or more files)", accept_multiple_files=True,
                             type=["csv", "txt", "gz", "zip", "parquet"], max_upload_size=1000,
                             help="CSV as exported from the simulator, or the same CSV compressed as .zip / .gz. "
                                  "Every Case found in the files becomes one line on the charts.")
    attr_file = st.file_uploader("Well groups (optional)", type=["csv"],
                                 help="CSV with a first column 'item' (well name) and any other columns, for example "
                                      "Area, Sector, Pattern. Each column becomes a filter and a grouping.")

if not files:
    header("Simulation forecast dashboard", "Load the simulation files to start",
           "Use the Input box on the left. You can load several files at once; every case is compared.")
    with st.container(key="card_start"):
        card_title("What the file needs")
        st.markdown(
            "- **item** (well name) and **DATE**, plus **Case** if one file holds several cases\n"
            "- Rates in m³/d: **QOP** oil, **QWP** water, **QGP** gas, **QWI** water injection, "
            "**QGI** gas injection, **QGLG** gas lift\n"
            "- Optional: cumulatives **COP, CWP, CGP, CWI, CGI, CGLG**, and **BHP, THP** in bar\n"
            "- Missing cumulatives are calculated as rate × days\n\n"
            "Large file? Compress it to .zip first: it loads the same way and uploads much faster.")
    st.stop()

parts, qc_all, info_all = [], [], []
for f in files:
    try:
        for frame, qc, info, nm in load_file(f.file_id, f.name, f):
            parts.append((frame, nm, info["absent"]))
            info_all.append(info)
            qc_all += [dict(r, file=nm) for r in qc]
    except Exception as e:  # show the reason, keep the other files
        st.error(f"{f.name} was not loaded: {e}")
if not parts:
    st.stop()
DATA, WELLS, ABSENT = load_all(tuple(f.file_id for f in files), parts)
ALL_CASES = list(DATA["Case"].cat.categories)
WELLS = WELLS.copy()
if attr_file is not None:
    try:
        extra = pd.read_csv(attr_file, sep=None, engine="python", dtype=str)
        extra = extra.rename(columns={extra.columns[0]: "item"}).drop_duplicates("item").set_index("item")
        extra.index = extra.index.str.strip()
        hit = extra.index.isin(WELLS.index).sum()
        for c in extra.columns:
            WELLS[c] = extra[c].reindex(WELLS.index).fillna("Not assigned")
        st.sidebar.caption(f"Well groups: {hit} of {len(WELLS)} wells matched")
    except Exception as e:
        st.sidebar.error(f"Well groups file was not read: {e}")
GROUPS = list(WELLS.columns)


def short_names(cases):
    pre = os.path.commonprefix(cases) if len(cases) > 1 else ""
    pre = pre[:pre.rfind("_") + 1]
    return {c: c[len(pre):] or c for c in cases}


# -------------------------------------------------------------------- filters
with st.sidebar:
    st.markdown('<div class="topline">Units</div>', unsafe_allow_html=True)
    SYS = st.segmented_control("Units", [FIELD, METRIC], default=FIELD, required=True, label_visibility="collapsed",
                               help="The other unit is always shown in the cards and when you hover on a chart.")
    st.markdown('<div class="topline">Cases</div>', unsafe_allow_html=True)
    cases_raw = st.multiselect("Cases", ALL_CASES, default=ALL_CASES[:6], max_selections=6)
    if not cases_raw:
        st.info("Select at least one case.")
        st.stop()
    base_raw = st.selectbox("Base case", cases_raw, help="Differences are measured against this case.")
    default_short = short_names(ALL_CASES)
    LABEL = {}
    with st.expander("Rename cases"):
        for c in ALL_CASES:
            LABEL[c] = st.text_input(c, default_short[c], key="name_" + c).strip() or c
    if len(set(LABEL.values())) < len(LABEL):
        st.warning("Two cases have the same name; the full names are used.")
        LABEL = {c: c for c in ALL_CASES}
    COLOR = {c: SERIES[i % len(SERIES)] for i, c in enumerate(ALL_CASES)}
    if len({COLOR[c] for c in cases_raw}) < len(cases_raw):   # more than six cases loaded
        COLOR.update({c: SERIES[i] for i, c in enumerate(cases_raw)})
    CASES = [base_raw] + [c for c in cases_raw if c != base_raw]

    st.markdown('<div class="topline">Period</div>', unsafe_allow_html=True)
    cd = DATA[DATA["Case"].isin(CASES)]["DATE"]
    d0, d1 = cd.min(), cd.max()
    per = st.selectbox("Period", ["Full forecast", "Common to all cases", "First 5 years", "First 10 years", "First 20 years", "Custom"],
                       label_visibility="collapsed")
    START, END = d0, d1
    span = DATA[DATA["Case"].isin(CASES)].groupby("Case", observed=True)["DATE"].agg(["min", "max"])
    if per.startswith("Common"):
        START, END = span["min"].max(), span["max"].min()
    elif per.startswith("First"):
        END = min(d1, d0 + pd.DateOffset(years=int(per.split()[1])))
    elif per == "Custom" and d0 < d1:
        a, b = st.slider("Dates", d0.to_pydatetime(), d1.to_pydatetime(),
                         (d0.to_pydatetime(), d1.to_pydatetime()), format="MMM YYYY")
        START, END = pd.Timestamp(a), pd.Timestamp(b)
    FREQ = st.selectbox("Time step", ["As reported", "Monthly", "Yearly"],
                        help="Monthly and yearly rates are averages weighted by days.")

    DFMT = st.selectbox("Date format", list(DATE_FORMATS), format_func=lambda k: DATE_FORMATS[k][0],
                        help="Used on the chart axes, in the tables and in the downloads.")

    st.markdown('<div class="topline">Wells</div>', unsafe_allow_html=True)
    pool = WELLS[WELLS["Status"] != "Never active"] if (WELLS["Status"] != "Never active").any() else WELLS
    for col in GROUPS:
        opts = sorted(pool[col].unique())
        if len(opts) < 2 and not st.session_state.get("f_" + col):
            continue
        pick = st.multiselect(col, opts, key="f_" + col, placeholder="All")
        if pick:
            pool = pool[pool[col].isin(pick)]
    text = st.text_input("Well name contains", placeholder="e.g. PB02, WC")
    if text.strip():
        keys = [k.strip().upper() for k in text.split(",") if k.strip()]
        pool = pool[[any(k in w.upper() for k in keys) for w in pool.index]]
    picked = st.multiselect("Wells", list(pool.index), placeholder="All")
    if picked:
        pool = pool.loc[picked]
    st.caption(f"{len(pool)} of {len(WELLS)} wells selected")

    st.markdown('<div class="topline">Cumulatives</div>', unsafe_allow_html=True)
    CUM0 = st.radio("Count from", ["Start of the period", "Start of field life"],
                    help="Start of field life includes the production already in the file on its first date.")
    CUMSRC = st.radio("Source", ["Simulator", "Calculated (rate × days)"],
                      help="Simulator uses the cumulative columns of the file; if they are missing, rate × days is used.")
FROM0, CUMSRC = CUM0 == "Start of field life", "Simulator" if CUMSRC == "Simulator" else "Calculated"

if pool.empty:
    header("Simulation forecast dashboard", "No well matches the filters", "Widen the well filters on the left.")
    st.stop()
SEL = tuple(pool.index)
if START >= END:
    st.warning("The period is empty. Move the date slider.")
    st.stop()
DKEY = tuple(f.file_id for f in files)


for _k in ("pb_x", "pb_y", "pb_look", "pb_log", "pb_delta"):   # keep the plot when another page is open
    if _k in st.session_state:
        st.session_state[_k] = st.session_state[_k]
CUSTOM = tuple(st.session_state.setdefault("custom", []))
CUSTOM_BY_MEASURE = {}
for _c in CUSTOM:
    _k = dm.custom_key(_c[0])
    MEASURES[_k + "_rate"] = (_c[0], "ratio" if _c[4] == "Other" else "rate", None)
    CUSTOM_BY_MEASURE[_k + "_rate"] = _c
    if dm.adds_up(_c):
        MEASURES[_k + "_cum"] = (f"Cumulative {_c[0][0].lower() + _c[0][1:] if _c[0][1:2].islower() else _c[0]}", "cum", None)
        CUSTOM_BY_MEASURE[_k + "_cum"] = _c


@st.cache_data(show_spinner=False, max_entries=60)
def agg(key, wells, cases, start, end, gcol, gmap, freq, from0, src, custom):
    group = pd.Series(dict(gmap)) if gmap else None
    r = dm.aggregate(DATA, wells, cases, start, end, group, freq, from0, src, custom)
    for c in cases:                      # a stream missing from the file is not zero
        for k in ABSENT[c]:
            r.loc[r["Case"] == c, [k + "_rate", k + "_cum"]] = np.nan
        if {"oil", "wat"} & set(ABSENT[c]):
            r.loc[r["Case"] == c, ["liq_rate", "wcut"]] = np.nan
        if {"oil", "gas"} & set(ABSENT[c]):
            r.loc[r["Case"] == c, "gor"] = np.nan
        for cc in custom:
            need = dm.parse_formula(cc[1])[1]
            need |= {"QWP", "QOP"} if "WCUT" in need else set()
            need |= {"QGP", "QOP"} if "GOR" in need else set()
            if any(set(STREAMS[k][1:3]) & need for k in ABSENT[c]):
                kk = dm.custom_key(cc[0])
                r.loc[r["Case"] == c, [q for q in (kk + "_rate", kk + "_cum") if q in r]] = np.nan
    return r


@st.cache_data(show_spinner=False, max_entries=30)
def volumes(key, wells, cases, start, end, src):
    return dm.well_volumes(DATA, wells, cases, start, end, src)


@st.cache_data(show_spinner=False, max_entries=30)
def starts(key, wells, cases):
    return dm.first_dates(DATA, wells, cases)


def A(gcol=None, freq=None, wells=None, cases=None, gmap=None):
    w = wells or SEL
    if gcol and gmap is None:
        gmap = tuple((i, WELLS.at[i, gcol]) for i in w)
    return agg(DKEY, tuple(w), tuple(cases or CASES), START, END, gcol, gmap, freq or FREQ, FROM0, CUMSRC, CUSTOM)


TOT = A()
if TOT.empty:
    header("Simulation forecast dashboard", "No data for this selection", "Change the period or the wells.")
    st.stop()
CASES = [c for c in CASES if (TOT["Case"] == c).any()]
if base_raw not in CASES:
    st.warning(f"The base case has none of the selected wells; {LABEL[CASES[0]]} is used instead.")
BASE = CASES[0]
VOL = volumes(DKEY, SEL, tuple(CASES), START, END, CUMSRC)
SPAN = f"{START:%b %Y} to {END:%b %Y}"
CUMTXT = "since start of field life" if FROM0 else f"from {START:%b %Y}"
CASE_LEGEND = [(LABEL[c] + (" (base)" if c == BASE and len(CASES) > 1 else ""), COLOR[c]) for c in CASES]


def period_volume(c, s):
    if s in ABSENT[c]:
        return np.nan
    return VOL.loc[c, s].sum() if c in VOL.index.get_level_values(0) else 0.0


def line_chart(m, frame=TOT, h=270):
    fig = go.Figure()
    u = unit_of(m, SYS)[1]
    for c in CASES:
        x = frame[frame["Case"] == c]
        y, t, u = dual(x[m], m)
        fig.add_scatter(x=x["DATE"], y=y, name=LABEL[c], mode="lines", line=dict(color=COLOR[c], width=2),
                        text=t, hovertemplate="%{text}")
    style(fig, h)
    fig.update_yaxes(rangemode="tozero")
    return fig, u


short = span[(span["min"] > START) | (span["max"] < END)]
if len(short) and len(CASES) > 1:
    st.warning("Period totals are not like for like: " + "; ".join(
        f"{LABEL[c]} covers {t['min']:%b %Y} to {t['max']:%b %Y}" for c, t in short.iterrows())
        + ". Choose Period: Common to all cases.")

NAV = ["Overview", "Explorer", "Plot builder", "Case comparison", "Wells", "Data and checks"]
page = st.segmented_control("Page", NAV, default=NAV[0], required=True, label_visibility="collapsed")

# ------------------------------------------------------------------- overview
if page == "Overview":
    f, u = unit_of("oil_cum", SYS)
    v0 = period_volume(BASE, "oil") * f
    others = [(period_volume(c, "oil") * f, c) for c in CASES[1:] if "oil" not in ABSENT[c]]
    if others and v0 > 0:
        v, c = max(others, key=lambda t: abs(t[0] - v0))
        dv = v - v0
        same = abs(dv) < 5e-4 * v0
        title = (f"{LABEL[c]} and {LABEL[BASE]} recover almost the same oil" if same else
                 f"{LABEL[c]} recovers {num(abs(dv))} {u} {'more' if dv > 0 else 'less'} oil than {LABEL[BASE]}")
    elif v0 > 0:
        title = f"{LABEL[BASE]} recovers {num(v0)} {u} of oil in the period"
    else:
        title = "The selected wells produce no oil in this period"
    header("Forecast overview", title, f"{SPAN}, {len(SEL)} wells. The cards show totals for this period.")

    cards = []
    for s in ["oil", "wat", "gas", "wi", "gi", "gl"]:
        f, u = unit_of(s + "_cum", SYS)
        f2, u2 = unit_of(s + "_cum", METRIC if SYS == FIELD else FIELD)
        rows, ref = "", period_volume(BASE, s)
        for c in CASES:
            v = period_volume(c, s)
            pill = ""
            if s in ABSENT[c]:
                rows += (f'<div class="r"><div class="d" style="background:{COLOR[c]}"></div>'
                         f'<div class="s" style="padding-top:7px">not in the file</div></div>')
                continue
            if c != BASE and np.isfinite(ref) and (v or ref):
                d = v - ref
                col = BLUE if d > 0 else RED if d < 0 else TEXT
                p = d / ref * 100 if ref > 0 else 0
                pct = f" ({p:+.{1 if abs(p) >= .05 else 2}f}%)" if ref > 0 else ""
                pill = f'<span class="pill" style="background:{col}">{num(d * f, True)}{pct}</span>'
            rows += (f'<div class="r"><div class="d" style="background:{COLOR[c]}"></div><div>'
                     f'<div class="n">{num(v * f)} <small>{u}</small></div>'
                     f'<div class="s">{num(v * f2)} {u2}</div>{pill}</div></div>')
        cards.append(f'<div class="kpi"><div class="l">{STREAMS[s][0]}</div>{rows}</div>')
    st.markdown('<div class="kpis">' + "".join(cards) + "</div>", unsafe_allow_html=True)
    tail = [] if len(CASES) < 2 else [("more than base", BLUE), ("less than base", RED)]
    legend_band(CASE_LEGEND + tail)

    kind = st.segmented_control("Show", ["Rates", "Cumulatives", "Water cut, GOR, pressure, wells"], default="Rates",
                                required=True, label_visibility="collapsed")
    ms = ([s + "_rate" for s in STREAMS] if kind == "Rates" else [s + "_cum" for s in STREAMS]
          if kind == "Cumulatives" else ["wcut", "gor", "bhp", "n_prod", "n_wi", "n_gi"])
    empty = [m for m in ms if not (TOT[m].fillna(0) != 0).any()]
    ms = [m for m in ms if m not in empty]
    if empty:
        st.caption("Zero for this selection, not drawn: " + ", ".join(MEASURES[m][0].lower() for m in empty))
    for i in range(0, len(ms), 3):
        for col, m in zip(st.columns(3), ms[i:i + 3]):
            with col, st.container(key="card_ov_" + m):
                fig, u = line_chart(m)
                card_title(MEASURES[m][0], u + (f", {CUMTXT}" if m.endswith("_cum") else ""))
                show(fig, "ov_" + m)

# ------------------------------------------------------------------- explorer
elif page == "Explorer":
    c1, c2, c3 = st.columns([3, 1.4, 1.4])
    ms = c1.multiselect("Measures", list(MEASURES), default=["oil_rate", "oil_cum"], max_selections=6,
                        format_func=lambda m: MEASURES[m][0])
    by = c2.selectbox("Split by", ["Nothing"] + GROUPS + ["Well"])
    look = c3.selectbox("Chart", ["Lines", "Stacked areas"], disabled=by == "Nothing")
    if not ms:
        st.info("Select at least one measure.")
        st.stop()
    if by == "Nothing":
        header("Explorer", "Field totals by case", f"{SPAN}, {len(SEL)} wells")
        legend_band(CASE_LEGEND)
        for i in range(0, len(ms), 2):
            for col, m in zip(st.columns(2 if len(ms) > 1 else 1), ms[i:i + 2]):
                with col, st.container(key="card_ex_" + m):
                    fig, u = line_chart(m, h=360)
                    card_title(MEASURES[m][0], u + (f", {CUMTXT}" if m.endswith("_cum") else ""))
                    show(fig, "ex_" + m)
    else:
        names = list(SEL) if by == "Well" else [WELLS.at[w, by] for w in SEL]
        labels = pd.Series(names, index=SEL)
        # biggest five groups keep a colour, the rest become "Other"
        size = VOL[list(STREAMS)].div(VOL[list(STREAMS)].sum().replace(0, np.nan)).sum(axis=1)
        size = size.groupby(size.index.get_level_values(1)).sum().reindex(SEL).fillna(0).groupby(labels).sum()
        top = list(size.sort_values(ascending=False).index)
        if len(top) > 6:
            labels = labels.where(labels.isin(top[:5]), "Other")
            top = top[:5] + ["Other"]
        order = sorted(t for t in top if t != "Other") + (["Other"] if "Other" in top else [])
        cmap = {g: OTHER if g == "Other" else SERIES[i] for i, g in enumerate(order)}
        g = A(by, gmap=tuple(labels.items()))
        header("Explorer", f"Totals by {by.lower()}", f"{SPAN}, {len(SEL)} wells")
        legend_band([(n, c) for n, c in cmap.items()
                     if not (n == "Other" and by == "Well" and look == "Lines")])
        if by == "Well" and "Other" in order:
            st.caption("The five largest wells of the selection" +
                       (". Use the well filters on the left to see others." if look == "Lines" else
                        "; the rest are summed as Other."))
        if any(m in CUSTOM_BY_MEASURE and dm.has_constant(CUSTOM_BY_MEASURE[m]) for m in ms):
            st.warning("Fixed numbers in your formula are applied to every group in full, "
                       "so the groups do not add up to the field total.")
        for m in ms:
            stack = look == "Stacked areas" and MEASURES[m][1] != "ratio"
            with st.container(key="card_exg_" + m):
                fig = make_subplots(1, len(CASES), shared_yaxes=True, horizontal_spacing=.02,
                                    subplot_titles=[LABEL[c] for c in CASES])
                for k, c in enumerate(CASES, 1):
                    for gname in order:
                        if gname == "Other" and by == "Well" and not stack:
                            continue
                        x = g[(g["Case"] == c) & (g["group"] == gname)]
                        if x.empty:
                            continue
                        y, t, u = dual(x[m], m)
                        kw = dict(stackgroup=str(k), line=dict(width=0.8, color="#fff"), fillcolor=cmap[gname]) \
                            if stack else dict(line=dict(color=cmap[gname], width=2))
                        fig.add_scatter(x=x["DATE"], y=y, name=gname, mode="lines", text=t,
                                        hovertemplate="%{text}", row=1, col=k, **kw)
                style(fig, 400).update_layout(margin_t=34)
                fig.update_yaxes(rangemode="tozero")
                note = ". Ratios are not stacked." if look == "Stacked areas" and not stack else ""
                card_title(MEASURES[m][0], unit_of(m, SYS)[1] + (f", {CUMTXT}" if m.endswith("_cum") else "") + note)
                show(fig, "exg_" + m)

# --------------------------------------------------------------- plot builder
elif page == "Plot builder":
    header("Plot builder", "Add your own column and plot it", f"{SPAN}, {len(SEL)} wells")

    def store(new):
        keep = [c for c in st.session_state["custom"] if dm.custom_key(c[0]) != dm.custom_key(new[0])]
        st.session_state["custom"] = keep + [new]

    def save_column(new):
        store(new)
        k = dm.custom_key(new[0])
        st.session_state["pb_y"] = [k + "_rate"] + ([k + "_cum"] if dm.adds_up(new) else [])

    def read_columns():
        up = st.session_state.get("cx_file")
        if up is None:
            return
        try:
            for item in json.loads(up.getvalue().decode("utf-8-sig")):
                c = tuple(item[f] for f in dm.CUSTOM_FIELDS)
                dm.parse_formula(c[1])
                if not (isinstance(c[0], str) and c[0].strip() and c[2] in dm.GAS_UNITS and c[3] in dm.LIQ_UNITS
                        and c[4] in dm.RESULTS and isinstance(c[5], str)):
                    raise ValueError("a name or a unit is not valid")
                save_column(c[:6] + (bool(c[6]),))
            st.session_state["cx_msg"] = None
        except Exception as e:
            st.session_state["cx_msg"] = f"The columns file was not read: {e}"

    def drop(k):
        st.session_state["custom"] = [c for c in st.session_state["custom"] if dm.custom_key(c[0]) != k]

    with st.container(key="card_pb_new"):
        card_title("New column", "Calculated on the total of the selected wells, separately for each case")
        a, b = st.columns([1, 3])
        name = a.text_input("Column name", "Gas export", max_chars=40)
        formula = b.text_input("Formula", "QGP - QGI", help="You can use + - * / ^ ( ), max(a, b), min(a, b), "
                               "abs, sqrt, log, exp and if(QOP > 0, a, b). Press Enter to update the check below.")
        a, b, c, d = st.columns(4)
        gu = a.selectbox("Gas columns in", list(dm.GAS_UNITS))
        lu = b.selectbox("Oil and water columns in", list(dm.LIQ_UNITS),
                         help="With gas in MMscf/d and oil in MMstb/d, a factor in scf/stb needs no conversion: "
                              "QOP * 64 is then in MMscf/d.")
        res = c.selectbox("The result is", dm.RESULTS, help="Gas and liquid rates are converted between field and "
                          "metric units and get a cumulative automatically.")
        if res == "Other":
            unit = d.text_input("Result unit", "", placeholder="e.g. %, USD/d",
                                help="A unit that ends with /d also gets a cumulative (value × days).")
        else:
            unit = gu if res == "Gas rate" else lu
            d.text_input("Result unit", unit, disabled=True, key="unit_shown_" + unit)
        floor = st.checkbox("Show zero when the result is negative",
                            help="Useful when fixed fuel or flare is larger than the gas left late in field life.")
        new, err = (name.strip(), formula, gu, lu, res, unit, floor), None
        try:
            tree, used = dm.parse_formula(formula)
            if not name.strip():
                raise dm.FormulaError("give the column a name")
            if not re.search(r"\w", name):
                raise dm.FormulaError("the name needs at least one letter")
        except dm.FormulaError as e:
            err = str(e)
        if err:
            st.error(f"Formula check: {err}.")
        else:
            x = TOT[TOT["Case"] == BASE].set_index("DATE")
            vals = dm.formula_inputs(x, used, gu, lu)
            raw = dm.run_formula(tree, vals) * np.ones(len(x))
            i = min(len(x) - 1, max(1, len(x) // 10))
            gas_c = {v for t in STREAMS.values() if t[3] == "gas" for v in t[1:3]}
            liq_c = {v for t in STREAMS.values() if t[3] == "liq" for v in t[1:3]}

            def shown(n):
                un = gu if n in gas_c else lu if n in liq_c else ""
                return f"{n} = {vals[n][i]:,.4g} {un[:-2] if n[0] == 'C' else un}".strip()
            st.markdown(f'<div class="msg">Check, {LABEL[BASE]}, {x.index[i]:{date_fmt(4)}}: '
                        + esc("; ".join(shown(n) for n in sorted(used)))
                        + f" → result = {raw[i]:,.4g} {esc(unit)}</div>", unsafe_allow_html=True)
            if res != "Other" and np.nanmedian(raw) < 0:
                st.warning("The result is negative most of the time. Check that all terms are in the same unit: "
                           "for example, a factor in scf/stb needs oil in MMstb/d when gas is in MMscf/d.")
        b1, b2, b3 = st.columns([1, 1, 2])
        b1.button("Add or update the column", type="primary", disabled=bool(err), on_click=save_column, args=(new,),
                  width="stretch")
        with b2.popover("Column names", width="stretch"):
            st.markdown("\n".join(f"- **{k}**: {v}" for k, v in dm.FORMULA_NAMES.items()))
        with b3.popover("Save or load my columns", width="stretch"):
            st.caption("Columns are kept until the page is reloaded. Save them to a file to use them again.")
            st.download_button("Save to a file", json.dumps([dict(zip(dm.CUSTOM_FIELDS, c)) for c in CUSTOM],
                                                            ensure_ascii=False, indent=1),
                               "custom_columns.json", disabled=not CUSTOM, on_click="ignore")
            st.file_uploader("Load from a file", type=["json"], key="cx_file", on_change=read_columns)
        if st.session_state.get("cx_msg"):
            st.error(st.session_state["cx_msg"])
        for c in CUSTOM:
            k = dm.custom_key(c[0])
            l, rgt = st.columns([6, 1])
            l.markdown(f"**{esc(c[0])}** = `{c[1]}`  \n"
                       f"gas in {c[2]}, oil and water in {c[3]}" + (", negatives as zero" if c[6] else ""))
            rgt.button("Remove", key="rm_" + k, on_click=drop, args=(k,), width="stretch")

    st.session_state["pb_y"] = [m for m in st.session_state.get("pb_y", ["oil_rate"]) if m in MEASURES]
    if st.session_state.get("pb_x", "Date") not in ["Date"] + list(MEASURES):
        st.session_state["pb_x"] = "Date"
    a, b, c, d = st.columns([1.4, 2.6, 1, 1])
    xm = a.selectbox("X axis", ["Date"] + list(MEASURES), key="pb_x",
                     format_func=lambda m: MEASURES[m][0] if m in MEASURES else m)
    ys = b.multiselect("Y axis", list(MEASURES), key="pb_y", max_selections=6, format_func=lambda m: MEASURES[m][0])
    if xm != "Date" and st.session_state.get("pb_look") == "Columns":
        st.session_state["pb_look"] = "Lines"
    look = c.selectbox("Chart", ["Lines", "Points", "Columns"] if xm == "Date" else ["Lines", "Points"], key="pb_look")
    logy = d.selectbox("Y scale", ["Linear", "Logarithmic"], key="pb_log") == "Logarithmic"
    delta = len(CASES) > 1 and xm == "Date" and st.toggle(f"Show the difference from {LABEL[BASE]}", key="pb_delta")
    st.caption("The time step (as reported, monthly, yearly), the period and the date format are set on the left.")
    if not ys:
        st.info("Select at least one measure for the Y axis.")
        st.stop()
    legend_band([q for q, cs in zip(CASE_LEGEND, CASES) if not (delta and cs == BASE)])
    if CUSTOM and len(SEL) < (WELLS["Status"] != "Never active").sum() and \
            any(dm.has_constant(CUSTOM_BY_MEASURE[m]) for m in ys if m in CUSTOM_BY_MEASURE):
        st.warning("A well filter is on, but fixed numbers in the formula (for example fuel gas) are still "
                   "subtracted in full.")
    ref = TOT[TOT["Case"] == BASE].set_index("DATE")
    for i in range(0, len(ys), 2):
        for col, m in zip(st.columns(2 if len(ys) > 1 else 1), ys[i:i + 2]):
            with col, st.container(key="card_pb_" + m):
                fig = go.Figure()
                for cs in CASES:
                    if delta and cs == BASE:
                        continue
                    x = TOT[TOT["Case"] == cs]
                    v = x[m] - x["DATE"].map(ref[m]) if delta else x[m]
                    if logy:
                        v = v.where(v > 0)
                    y, t, u = dual(v, m)
                    if xm == "Date":
                        xv, hov = x["DATE"], "%{text}"
                    else:
                        xv, xt, xu = dual(x[xm], xm)
                        t = [f"{dd:{date_fmt(4)}}<br>{MEASURES[xm][0]}: {p}<br>{MEASURES[m][0]}: {q}"
                             for dd, p, q in zip(x["DATE"], xt, t)]
                        hov = "%{text}"
                    if look == "Columns":
                        fig.add_bar(x=xv, y=y, name=LABEL[cs], marker=dict(color=COLOR[cs], cornerradius=4),
                                    customdata=t, hovertemplate="%{customdata}")
                    else:
                        fig.add_scatter(x=xv, y=y, name=LABEL[cs], text=t, hovertemplate=hov,
                                        mode="lines" if look == "Lines" else "markers",
                                        line=dict(color=COLOR[cs], width=2),
                                        marker=dict(color=COLOR[cs], size=8, line=dict(color="#fff", width=1)))
                style(fig, 380, unified=xm == "Date")
                if logy:
                    fig.update_yaxes(type="log", dtick=1)
                elif not delta:
                    fig.update_yaxes(rangemode="tozero")
                else:
                    fig.add_hline(y=0, line_color=TEXT, line_width=1)
                if xm != "Date":
                    fig.update_xaxes(title=f"{MEASURES[xm][0]}, {unit_of(xm, SYS)[1]}", showgrid=True, gridcolor=GRID)
                since = f", from {DATA['DATE'].min() if FROM0 else START:%b %Y}" \
                    if m in CUSTOM_BY_MEASURE and m.endswith("_cum") else f", {CUMTXT}" if m.endswith("_cum") else ""
                card_title(("Difference in " + MEASURES[m][0].lower()) if delta else MEASURES[m][0],
                           unit_of(m, SYS)[1] + since)
                show(fig, "pb_" + m, dates=xm == "Date")
                if logy and (TOT[m] <= 0).any():
                    st.caption("Zero and negative values cannot be drawn on a logarithmic scale.")

    cums = [m for m in ys if m.endswith("_cum")]
    if cums:
        with st.container(key="card_pb_tot"):
            card_title("Cumulative at the end of the period", f"{END:%b %Y}")
            rows = []
            for m in cums:
                e = {cs: TOT.loc[TOT["Case"] == cs, m].iloc[-1] for cs in CASES}
                for cs in CASES:
                    row = {"Column": MEASURES[m][0], "Case": LABEL[cs]}
                    for sy in (FIELD, METRIC):
                        fk, uk = unit_of(m, sy)
                        row[sy] = f"{num(e[cs] * fk)} {uk}"
                    fk, uk = unit_of(m, SYS)
                    row["Difference from base"] = "" if cs == BASE else f"{num((e[cs] - e[BASE]) * fk, True)} {uk}"
                    rows.append(row)
            st.dataframe(pd.DataFrame(rows), hide_index=True)

# ----------------------------------------------------------------- comparison
elif page == "Case comparison":
    if len(CASES) < 2:
        header("Case comparison", "Select two cases to compare", "Load another file or add a case on the left.")
        st.stop()
    c1, c2, c3 = st.columns([1.4, 1.4, 1.4])
    s = c1.selectbox("Stream", list(STREAMS), format_func=lambda k: STREAMS[k][0])
    other = c2.selectbox(f"Compare with {LABEL[BASE]}", CASES[1:], format_func=LABEL.get)
    by = c3.selectbox("Split the difference by", GROUPS)
    f, u = unit_of(s + "_cum", SYS)
    f2, u2 = unit_of(s + "_cum", METRIC if SYS == FIELD else FIELD)
    gone = [c for c in (BASE, other) if s in ABSENT[c]]
    if gone:
        header("Case comparison", f"{STREAMS[s][0]} is not in the file of {LABEL[gone[0]]}", "Choose another stream.")
        st.stop()
    va, vb = period_volume(BASE, s), period_volume(other, s)
    dv = vb - va
    nm = STREAMS[s][0].lower()
    title = (f"No difference in {nm} between the cases" if dv == 0 else
             f"{LABEL[other]}: {num(abs(dv) * f)} {u} {'more' if dv > 0 else 'less'} {nm} than {LABEL[BASE]}")
    header("Case comparison", title, f"{SPAN}, {len(SEL)} wells. Difference = {LABEL[other]} minus {LABEL[BASE]}.")
    legend_band([(f"{LABEL[other]} higher", BLUE), (f"{LABEL[other]} lower", RED)])

    w = TOT[TOT["Case"].isin([BASE, other])].pivot(index="DATE", columns="Case")
    # different report dates: compare on the dates both cases have
    common = w[s + "_rate"].dropna().index
    if len(common) < 2:
        st.warning("The two cases share no report dates. Choose Monthly or Yearly as the time step.")
        st.stop()
    for col, m in zip(st.columns(2), [s + "_rate", s + "_cum"]):
        with col, st.container(key="card_cmp_" + m):
            diff = (w[m][other] - w[m][BASE]).loc[common]
            y, t, um = dual(diff, m)
            fig = go.Figure()
            fig.add_scatter(x=common, y=np.maximum(y, 0), mode="lines", line=dict(width=0), fill="tozeroy",
                            fillcolor="rgba(31,95,139,.30)", hoverinfo="skip")
            fig.add_scatter(x=common, y=np.minimum(y, 0), mode="lines", line=dict(width=0), fill="tozeroy",
                            fillcolor="rgba(201,58,48,.30)", hoverinfo="skip")
            fig.add_scatter(x=common, y=y, mode="lines", line=dict(color=NAVY, width=1.6), text=t,
                            name="Difference", hovertemplate="%{text}")
            style(fig, 320).add_hline(y=0, line_color=TEXT, line_width=1)
            card_title("Difference in " + MEASURES[m][0].lower(), um)
            show(fig, "cmp_" + m)

    def diverging(ser, m, key, h=None):
        ser = ser.iloc[::-1]
        y, t, um = dual(ser.values, m)
        fig = go.Figure(go.Bar(y=[str(i) for i in ser.index], x=y, orientation="h", customdata=t,
                               marker=dict(color=[BLUE if q > 0 else RED for q in y], cornerradius=4),
                               text=[num(q, True) for q in y], textposition="outside", cliponaxis=False,
                               hovertemplate="%{y}<br>%{customdata}<extra></extra>"))
        style(fig, h or 80 + 27 * len(ser), unified=False).update_layout(bargap=.35)
        lo, hi = min(y.min(), 0), max(y.max(), 0)
        pad = (hi - lo) * .16 or 1
        fig.update_xaxes(range=[lo - pad, hi + pad], showgrid=True, gridcolor=GRID, zeroline=True, zerolinecolor=TEXT)
        fig.update_yaxes(showgrid=False, type="category")
        show(fig, key, dates=False)

    pv = VOL[s].unstack(0).reindex(columns=[BASE, other]).fillna(0.0)
    delta = pv[other] - pv[BASE]
    left, right = st.columns(2)
    with left, st.container(key="card_cmp_group"):
        card_title(f"Where the difference is, by {by.lower()}", f"{u}, period total")
        gd = delta.groupby(WELLS[by].reindex(delta.index)).sum()
        gd = gd[gd.abs() * f > 1e-9]
        gd = gd.loc[gd.abs().sort_values(ascending=False).index][:15]
        if gd.empty:
            st.caption("No difference in this stream.")
        else:
            diverging(gd, s + "_cum", "cmp_g")
    with right, st.container(key="card_cmp_well"):
        card_title("Wells with the largest change", f"{u}, period total")
        wd = delta[delta.abs() * f > 1e-9]
        up, dn = wd[wd > 0].nlargest(8), wd[wd < 0].nsmallest(8)
        both = pd.concat([up, dn.iloc[::-1]])
        if both.empty:
            st.caption("No well changes in this stream.")
        else:
            diverging(both, s + "_cum", "cmp_w")
    if len(wd):
        st.markdown(f'<div class="msg">{len(wd[wd > 0])} wells are higher by {num(wd[wd > 0].sum() * f)} {u}, '
                    f'{len(wd[wd < 0])} wells are lower by {num(-wd[wd < 0].sum() * f)} {u}.</div>', unsafe_allow_html=True)

    with st.container(key="card_cmp_all"):
        card_title("All streams side by side", f"Period total, {SPAN}")
        rows = []
        for k in STREAMS:
            a, b = period_volume(BASE, k), period_volume(other, k)
            r = {"Stream": STREAMS[k][0]}
            for sy in (FIELD, METRIC):
                fk, uk = unit_of(k + "_cum", sy)
                r |= {f"{LABEL[BASE]} ({sy})": f"{num(a * fk)} {uk}", f"{LABEL[other]} ({sy})": f"{num(b * fk)} {uk}",
                      f"Difference ({sy})": f"{num((b - a) * fk, True)} {uk}" if a != b else "0"}
            r["Difference, %"] = f"{(b - a) / a * 100:+.2f}%" if a > 0 else "–"
            rows.append(r)
        st.dataframe(pd.DataFrame(rows), hide_index=True)

    fd = starts(DKEY, SEL, tuple(CASES))[[BASE, other]]
    fd = fd.where(fd <= END)
    fd = fd[fd.notna().any(axis=1)]
    fd["days"] = (fd[other] - fd[BASE]).dt.days
    moved = fd[(fd["days"] != 0) | fd["days"].isna()]
    with st.container(key="card_cmp_start"):
        card_title("Wells that start on a different date", f"First date with flow. Empty = no flow in that case by {END:%b %Y}.")
        if moved.empty:
            st.caption("Every selected well starts on the same date in both cases.")
        else:
            tab = moved.reset_index(names="Well").sort_values("days", key=lambda x: x.abs(), ascending=False)
            tab.columns = ["Well", LABEL[BASE], LABEL[other], "Shift, days"]
            st.dataframe(tab, hide_index=True, height=min(420, 40 + 35 * len(tab)), column_config={
                LABEL[k]: st.column_config.DateColumn(format="DD MMM YYYY" if DFMT == "auto" else date_fmt(2)) for k in (BASE, other)})

# ---------------------------------------------------------------------- wells
elif page == "Wells":
    c1, c2, c3 = st.columns([1.4, 1.4, 1])
    s = c1.selectbox("Rank by", list(STREAMS), format_func=lambda k: STREAMS[k][0] + ", period total")
    cs = c2.selectbox("Case", CASES, format_func=LABEL.get)
    n = c3.slider("Number of wells", 5, 40, 15)
    f, u = unit_of(s + "_cum", SYS)
    rk = VOL.loc[cs, s] if cs in VOL.index.get_level_values(0) else pd.Series(dtype=float)
    rk = rk[rk > 0].sort_values(ascending=False)
    if rk.empty:
        header("Wells", f"No {STREAMS[s][0].lower()} from the selected wells", SPAN)
    else:
        top = rk.head(n)
        header("Wells", f"{len(top)} wells give {top.sum() / rk.sum() * 100:.0f}% of the {STREAMS[s][0].lower()} "
                        f"in {LABEL[cs]}", f"{SPAN}, {len(rk)} wells contribute")
        with st.container(key="card_w_rank"):
            card_title(f"Top wells, {STREAMS[s][0].lower()}", f"{u}, period total")
            y, t, _ = dual(top.values[::-1], s + "_cum")
            fig = go.Figure(go.Bar(y=list(top.index[::-1]), x=y, orientation="h", customdata=t,
                                   marker=dict(color=COLOR[cs], cornerradius=4), text=[num(q) for q in y],
                                   textposition="outside", cliponaxis=False,
                                   hovertemplate="%{y}<br>%{customdata}<extra></extra>"))
            style(fig, 70 + 25 * len(top), unified=False).update_layout(bargap=.35)
            fig.update_xaxes(range=[0, y.max() * 1.1], showgrid=True, gridcolor=GRID)
            fig.update_yaxes(showgrid=False)
            show(fig, "w_rank", dates=False)

    well = st.selectbox("Well in detail", list(rk.index) + [w for w in SEL if w not in rk.index])
    x = A(wells=(well,))
    a = WELLS.loc[well]
    typ = a["Well type"]
    st.markdown(f'<div class="msg">{esc(well)}: ' + esc(", ".join(f"{k.lower()} {v}" for k, v in a.items())) + "</div>",
                unsafe_allow_html=True)
    legend_band(CASE_LEGEND)
    ms = {"Water injector": ["wi_rate", "wi_cum", "bhp"], "Gas injector": ["gi_rate", "gi_cum", "bhp"]}.get(
        typ, ["oil_rate", "wat_rate", "gas_rate", "wcut", "gor", "bhp", "oil_cum", "gl_rate", "thp"])
    for i in range(0, len(ms), 3):
        for col, m in zip(st.columns(3), ms[i:i + 3]):
            with col, st.container(key="card_wd_" + m):
                fig, um = line_chart(m, x, 240)
                card_title(MEASURES[m][0].replace("Average ", "").replace(", flowing wells", ""),
                           um + (f", {CUMTXT}" if m.endswith("_cum") else ""))
                show(fig, "wd_" + m)

# ----------------------------------------------------------------------- data
else:
    header("Data and checks", "Tables in both unit systems, ready to download", f"{SPAN}, {len(SEL)} wells")

    def both_units(frame, measures):
        t = pd.DataFrame({"Date": frame["DATE"], "Case": frame["Case"].map(LABEL)})
        for m in measures:
            us = [unit_of(m, FIELD), unit_of(m, METRIC)]
            for fk, uk in (us if us[0][1] != us[1][1] else us[:1]):
                t[f"{MEASURES[m][0]}, {uk}"] = frame[m].values * fk
        return t

    with st.container(key="card_d_table"):
        card_title("Profiles", f"{FREQ}, cumulatives {CUMTXT}. Change the time step on the left.")
        ms = st.multiselect("Columns", list(MEASURES), format_func=lambda m: MEASURES[m][0],
                            default=[k + "_rate" for k in STREAMS] + [k + "_cum" for k in STREAMS] + list(CUSTOM_BY_MEASURE),
                            key="cols_" + "_".join(CUSTOM_BY_MEASURE))
        tab = both_units(TOT, ms)
        if date_fmt(2) == "YYYY" and FREQ != "Yearly":
            st.caption("The dates show the year only, but the rows are still "
                       f"{FREQ.lower()}. For one row per year set Time step to Yearly.")
        st.dataframe(tab, hide_index=True, height=380, column_config={
            "Date": st.column_config.DateColumn(format=date_fmt(2)),
            **{c: st.column_config.NumberColumn(format="%,.3f") for c in tab.columns[2:]}})

    wt = VOL.reset_index(names=["Case", "Well"])
    wells_out = pd.DataFrame({"Case": wt["Case"].map(LABEL), "Well": wt["Well"]})
    for g in GROUPS:
        wells_out[g] = wt["Well"].map(WELLS[g])
    for k in STREAMS:
        for sy in (FIELD, METRIC):
            fk, uk = unit_of(k + "_cum", sy)
            wells_out[f"{STREAMS[k][0]}, {uk}"] = wt[k] * fk
        fk, uk = unit_of(k + "_rate", SYS)
        wells_out[f"Peak {STREAMS[k][0].lower()} rate, {uk}"] = wt[k + "_peak"] * fk

    def excel():
        b = io.BytesIO()
        note = pd.DataFrame({"Item": ["Period", "Time step", "Cumulatives", "Cumulative source", "Wells",
                                      "bbl per m³", "scf per m³"],
                             "Value": [SPAN, FREQ, CUMTXT, CUMSRC, len(SEL), dm.BBL, dm.SCF]})
        with pd.ExcelWriter(b, engine="openpyxl", datetime_format="YYYY-MM-DD") as xl:
            for name, t in [("Notes", note), ("Profiles", tab), ("Wells", wells_out)]:
                t.to_excel(xl, sheet_name=name, index=False)
                ws = xl.sheets[name]
                ws.freeze_panes = "A2"
                if name == "Profiles":
                    for cell in ws["A"][1:]:
                        cell.number_format = date_fmt(3)
                for i, c in enumerate(t.columns, 1):
                    ws.column_dimensions[ws.cell(1, i).column_letter].width = max(13, min(38, len(str(c)) + 2))
        return b.getvalue()

    b1, b2, b3 = st.columns(3)
    b1.download_button("Excel: profiles and wells", excel, "forecast_dashboard.xlsx", on_click="ignore", width="stretch")
    b2.download_button("CSV: profiles", lambda: tab.to_csv(index=False, date_format=date_fmt(4)).encode("utf-8-sig"), "profiles.csv",
                       on_click="ignore", width="stretch")
    b3.download_button("CSV: wells", lambda: wells_out.to_csv(index=False).encode("utf-8-sig"), "wells.csv",
                       on_click="ignore", width="stretch")

    with st.container(key="card_d_wells"):
        card_title("Wells", f"Period total per well, {SPAN}")
        st.dataframe(wells_out, hide_index=True, height=340, column_config={
            c: st.column_config.NumberColumn(format="%,.3f") for c in wells_out.columns[2 + len(GROUPS):]})

    with st.container(key="card_d_qc"):
        card_title("Cumulative check", "Cumulative columns of the file against rate × days, all wells, whole file")
        q = pd.DataFrame(qc_all)
        out = pd.DataFrame({"File": q["file"], "Stream": q["stream"], "Column": q["cum"]})
        out["Unit found in the file"] = [
            {1.0: "m³", 1e3: "thousand m³", 1e6: "million m³"}.get(v, "not in the file, calculated") for v in q["scale"]]
        out["File, mln m³"] = q["file_m3"] / 1e6
        out["Rate × days, mln m³"] = q["rate_m3"] / 1e6
        out["Difference, %"] = (q["file_m3"] / q["rate_m3"].where(q["rate_m3"] > 0) - 1) * 100
        out["Decreasing steps"] = q["drops"]
        st.dataframe(out, hide_index=True, column_config={
            c: st.column_config.NumberColumn(format=p) for c, p in
            [("File, mln m³", "%,.1f"), ("Rate × days, mln m³", "%,.1f"), ("Difference, %", "%.2f")]})
        for i in info_all:
            st.caption(f"{i['file']}: {i['rows']:,} rows, {i['duplicates']} duplicate rows removed, "
                       f"{i['bad_dates']} rows without a valid date skipped")
    with st.expander("Make a smaller copy of an input file"):
        fl = st.selectbox("File", files, format_func=lambda k: k.name)
        if fl.name.lower().endswith((".csv", ".txt")):
            st.caption(f"{fl.name} is {fl.size / 1e6:.0f} MB. The .gz copy loads here the same way and uploads faster.")
            st.download_button("Compress and download", lambda: gzip.compress(fl.getvalue(), 6), fl.name + ".gz",
                               on_click="ignore")
        else:
            st.caption("This file is already compressed.")

st.markdown(f'<div class="foot"><span>Rates belong to the step ending on each date. 1 m³ = {dm.BBL} bbl = {dm.SCF} scf'
            f'</span><span>{esc(page)}, {NAV.index(page) + 1} of {len(NAV)}</span></div>', unsafe_allow_html=True)
