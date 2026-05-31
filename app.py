"""Bus Charging Sched
 — Streamlit UI"""

import json
import os
from datetime import datetime, timedelta

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from scheduler import ChargingScheduler, fmt_time, parse_time

# ─────────────────────────────────────────────────────────────────────────────
# Page config
# ─────────────────────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Bus Charging Scheduler",
    page_icon="🚌",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ─────────────────────────────────────────────────────────────────────────────
# CSS — styles st.metric cards and adds tab animation.
# We do NOT inject any <div> blocks via st.markdown; we use native components.
# ─────────────────────────────────────────────────────────────────────────────
st.markdown("""
<style>
/* ── KPI: style native st.metric cards ── */
[data-testid="metric-container"] {
    border: 1px solid rgba(128,128,128,0.18);
    border-radius: 14px;
    padding: 18px 20px 14px !important;
    box-shadow: 0 2px 10px rgba(0,0,0,0.06);
    transition: transform .15s ease, box-shadow .15s ease;
}
[data-testid="metric-container"]:hover {
    transform: translateY(-3px);
    box-shadow: 0 6px 20px rgba(0,0,0,0.13);
}
/* Coloured top-stripe per column (1-4) */
div[data-testid="column"]:nth-child(1) [data-testid="metric-container"]
    { border-top: 4px solid #4895ef; }
div[data-testid="column"]:nth-child(2) [data-testid="metric-container"]
    { border-top: 4px solid #06d6a0; }
div[data-testid="column"]:nth-child(3) [data-testid="metric-container"]
    { border-top: 4px solid #f77f00; }
div[data-testid="column"]:nth-child(4) [data-testid="metric-container"]
    { border-top: 4px solid #ef233c; }
[data-testid="stMetricValue"] { font-size: 2rem !important; font-weight: 700 !important; }
[data-testid="stMetricLabel"] {
    font-size: .72rem !important; font-weight: 600 !important;
    text-transform: uppercase; letter-spacing: .07em; opacity: .6;
}

/* ── Tab fade-in animation ── */
div[data-testid="stTabs"] { animation: fadeIn .25s ease; }
@keyframes fadeIn { from { opacity:0; transform:translateY(4px) } to { opacity:1; transform:none } }
</style>
""", unsafe_allow_html=True)

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────
SCENARIO_DIR = os.path.join(os.path.dirname(__file__), "scenarios")

OP_COLORS_UPPER = {"KPN": "#0077b6", "FRESHBUS": "#2d6a4f", "FLIXBUS": "#7b2d8b"}
PHASE_COLORS    = {"Travel": "#4895ef", "Charge": "#06d6a0", "Wait": "#f77f00"}
DIR_LABEL       = {"BK": "Bengaluru → Kochi", "KB": "Kochi → Bengaluru"}
BASE_DT         = datetime(2024, 1, 1)


def to_dt(minutes: float) -> datetime:
    return BASE_DT + timedelta(minutes=float(minutes))


def hhmm(dt: datetime) -> str:
    suffix = " (+1d)" if dt.date() > BASE_DT.date() else ""
    return dt.strftime("%H:%M") + suffix


# ─────────────────────────────────────────────────────────────────────────────
# Data (cached)
# ─────────────────────────────────────────────────────────────────────────────
@st.cache_data
def load_scenarios() -> dict:
    out = {}
    for fname in sorted(os.listdir(SCENARIO_DIR)):
        if fname.endswith(".json"):
            with open(os.path.join(SCENARIO_DIR, fname), encoding="utf-8") as f:
                s = json.load(f)
            out[s["id"]] = s
    return out


@st.cache_data
def run_scenario(scenario_id: str) -> dict:
    s = load_scenarios()[scenario_id]
    return ChargingScheduler(s).run()


# ─────────────────────────────────────────────────────────────────────────────
# Chart helpers
# ─────────────────────────────────────────────────────────────────────────────
def _chart_layout(fig: go.Figure, height: int) -> go.Figure:
    fig.update_layout(
        height=height,
        margin=dict(l=0, r=0, t=10, b=0),
        xaxis=dict(tickformat="%H:%M\n%b %d"),
        xaxis_title="", yaxis_title="",
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        font=dict(size=12),
    )
    return fig


def make_station_gantt(results: dict, scenario: dict) -> go.Figure:
    """All 4 stations × all charging events, coloured by operator."""
    rows = []
    for station in scenario["route"]["charging_stations"]:
        for e in results["stations"].get(station, []):
            rows.append({
                "Station":   f"Station {station}",
                "Bus":       e["bus_id"],
                "Operator":  e["operator"].upper(),
                "Direction": DIR_LABEL[e["direction"]],
                "Start":     to_dt(e["charge_start"]),
                "Finish":    to_dt(e["charge_end"]),
                "Wait":      f"{int(round(e['wait']))} min",
            })
    if not rows:
        return go.Figure()
    df = pd.DataFrame(rows)
    fig = px.timeline(
        df,
        x_start="Start", x_end="Finish",
        y="Station", color="Operator",
        color_discrete_map=OP_COLORS_UPPER,
        hover_name="Bus",
        hover_data={"Operator": True, "Direction": True, "Wait": True,
                    "Start": False, "Finish": False, "Station": False},
        category_orders={
            "Station": [f"Station {s}" for s in
                        reversed(scenario["route"]["charging_stations"])]
        },
    )
    fig.update_traces(
        hovertemplate=(
            "<b>%{hover_name}</b><br>"
            "Operator: %{customdata[0]}<br>"
            "Direction: %{customdata[1]}<br>"
            "Waited: %{customdata[2]}<extra></extra>"
        )
    )
    return _chart_layout(fig, 260)


def extract_journey_segments(bus_id: str, timeline: list) -> list:
    """Turn raw timeline events into Travel / Wait / Charge segments for px.timeline."""
    rows = []
    for i, ev in enumerate(timeline):
        rest = timeline[i + 1:]

        if ev["event"] in ("depart", "charge_done"):
            nxt = next(
                (e for e in rest if e["event"] in ("arrive_station", "arrive_dest")), None
            )
            if nxt:
                rows.append({
                    "Bus": bus_id, "Phase": "Travel",
                    "Detail": f"{ev['location']} → {nxt['location']}",
                    "Start": to_dt(ev["time"]), "Finish": to_dt(nxt["time"]),
                })

        elif ev["event"] == "arrive_station":
            cs = next(
                (e for e in rest
                 if e["event"] == "charge_start" and e["location"] == ev["location"]), None
            )
            if cs and cs["wait"] > 0:
                rows.append({
                    "Bus": bus_id, "Phase": "Wait",
                    "Detail": f"Waiting at {ev['location']} ({int(round(cs['wait']))} min)",
                    "Start": to_dt(ev["time"]), "Finish": to_dt(cs["time"]),
                })

        elif ev["event"] == "charge_start":
            cd = next(
                (e for e in rest
                 if e["event"] == "charge_done" and e["location"] == ev["location"]), None
            )
            if cd:
                rows.append({
                    "Bus": bus_id, "Phase": "Charge",
                    "Detail": f"Charging at {ev['location']}",
                    "Start": to_dt(ev["time"]), "Finish": to_dt(cd["time"]),
                })
    return rows


def make_journey_fig(buses_data: dict, bus_ids: list) -> go.Figure:
    """One swimlane row per bus; blocks = Travel / Charge / Wait."""
    segs = []
    for bid in bus_ids:
        segs.extend(extract_journey_segments(bid, buses_data[bid]["timeline"]))
    if not segs:
        return go.Figure()
    df = pd.DataFrame(segs)
    fig = px.timeline(
        df,
        x_start="Start", x_end="Finish",
        y="Bus", color="Phase",
        color_discrete_map=PHASE_COLORS,
        hover_name="Phase",
        hover_data={"Detail": True, "Start": False, "Finish": False,
                    "Bus": False, "Phase": False},
        category_orders={"Bus": list(reversed(bus_ids))},
    )
    fig.update_traces(
        hovertemplate="<b>%{hover_name}</b><br>%{customdata[0]}<extra></extra>",
    )
    return _chart_layout(fig, max(360, len(bus_ids) * 32 + 80))


# ─────────────────────────────────────────────────────────────────────────────
# App
# ─────────────────────────────────────────────────────────────────────────────
st.markdown("## \U0001f68c Bus Charging Scheduler")

scenarios   = load_scenarios()
labels      = {s["name"]: sid for sid, s in scenarios.items()}
selected_id = labels[st.selectbox("", list(labels.keys()), label_visibility="collapsed")]
scenario    = scenarios[selected_id]
results     = run_scenario(selected_id)

# ── KPI cards — native st.metric (no HTML injection) ─────────────────────────
waits    = [br["total_wait"] for br in results["buses"].values()]
n_buses  = len(waits)
avg_wait = sum(waits) / n_buses if n_buses else 0
max_wait = max(waits) if waits else 0
on_time  = sum(1 for w in waits if w == 0)

c1, c2, c3, c4 = st.columns(4)
c1.metric("Total Buses",      n_buses,                f"{len(scenario['buses'])} scheduled")
c2.metric("Avg Wait",         f"{avg_wait:.0f} min",  "per bus across all stops")
c3.metric("Max Wait",         f"{max_wait:.0f} min",  "worst single bus")
c4.metric("Zero-Wait Buses",  on_time,                f"{on_time/n_buses*100:.0f}% of fleet")

st.divider()

# ── Tabs ──────────────────────────────────────────────────────────────────────
tab_overview, tab_journey, tab_stations = st.tabs(
    ["\U0001f4cb  Scenario Overview", "\U0001f6e3️  Bus Journey", "⚡  Station Detail"]
)

# ══════════════════════════════════════════════════════════════════════════════
# Tab 1 — Scenario Overview
# ══════════════════════════════════════════════════════════════════════════════
with tab_overview:
    st.info(scenario.get("description", ""))

    # Station Gantt (full width)
    st.caption("CHARGER OCCUPANCY — ALL STATIONS  (hover for bus info)")
    st.plotly_chart(make_station_gantt(results, scenario), use_container_width=True)

    col_route, col_weights, col_fleet = st.columns([1, 1, 2])

    with col_route:
        st.caption("ROUTE SEGMENTS")
        st.dataframe(
            pd.DataFrame([
                {"From": s["from"], "To": s["to"], "km": s["distance_km"]}
                for s in scenario["route"]["segments"]
            ]),
            hide_index=True, use_container_width=True,
        )
        st.caption("STATIONS")
        sts = scenario["stations"]
        st.dataframe(
            pd.DataFrame([
                {"Station": s, "Chargers": sts[s]["charger_count"]}
                for s in scenario["route"]["charging_stations"]
            ]),
            hide_index=True, use_container_width=True,
        )

    with col_weights:
        st.caption("PHYSICAL CONSTANTS")
        phys = scenario["physical"]
        st.dataframe(
            pd.DataFrame([
                {"Parameter": "Battery range",  "Value": f"{phys['battery_range_km']} km"},
                {"Parameter": "Charge time",    "Value": f"{phys['charge_time_min']} min"},
                {"Parameter": "Speed",          "Value": f"{phys['speed_kmh']} km/h"},
            ]),
            hide_index=True, use_container_width=True,
        )
        st.caption("OPTIMISATION WEIGHTS")
        wts = scenario["weights"]
        st.dataframe(
            pd.DataFrame([
                {"Weight": "individual", "Value": wts["individual"],
                 "Effect": "penalise long individual waits"},
                {"Weight": "operator",   "Value": wts["operator"],
                 "Effect": "penalise operator fleet delay"},
                {"Weight": "overall",    "Value": wts["overall"],
                 "Effect": "FIFO — earlier arrival first"},
            ]),
            hide_index=True, use_container_width=True,
        )

    with col_fleet:
        st.caption("FLEET — DEPARTURE SCHEDULE")
        st.dataframe(
            pd.DataFrame([
                {
                    "Bus ID":    b["id"],
                    "Operator":  b["operator"].upper(),
                    "Direction": DIR_LABEL[b["direction"]],
                    "Departs":   b["departure_time"],
                }
                for b in scenario["buses"]
            ]),
            hide_index=True, use_container_width=True, height=360,
        )

# ══════════════════════════════════════════════════════════════════════════════
# Tab 2 — Bus Journey swimlane
# ══════════════════════════════════════════════════════════════════════════════
with tab_journey:
    flt_col1, flt_col2 = st.columns([1, 2])
    with flt_col1:
        dir_filter = st.radio(
            "Direction",
            ["All", "Bengaluru → Kochi", "Kochi → Bengaluru"],
            horizontal=True,
        )
    with flt_col2:
        all_ops   = sorted({b["operator"].upper() for b in scenario["buses"]})
        op_filter = st.multiselect("Operators", all_ops, default=all_ops)

    dir_code_map = {
        "All": None,
        "Bengaluru → Kochi": "BK",
        "Kochi → Bengaluru": "KB",
    }
    dir_code = dir_code_map[dir_filter]

    filtered_ids = sorted(
        [
            bid for bid, br in results["buses"].items()
            if (dir_code is None or br["direction"] == dir_code)
            and br["operator"].upper() in op_filter
        ],
        key=lambda bid: results["buses"][bid]["departure_time"],
    )

    if not filtered_ids:
        st.info("No buses match the selected filters.")
    else:
        st.caption("JOURNEY TIMELINE — drag to zoom, hover for detail")
        st.plotly_chart(
            make_journey_fig(results["buses"], filtered_ids),
            use_container_width=True,
        )

        st.caption("BUS SUMMARY")
        summary_rows = []
        for bid in filtered_ids:
            br  = results["buses"][bid]
            dep = fmt_time(br["departure_time"])
            arr = fmt_time(br["arrival_time"]) if br["arrival_time"] else "—"
            if br["arrival_time"] and br["arrival_time"] < br["departure_time"]:
                arr += " (+1d)"
            summary_rows.append({
                "Bus ID":        bid,
                "Operator":      br["operator"].upper(),
                "Direction":     DIR_LABEL[br["direction"]],
                "Departs":       dep,
                "Arrives":       arr,
                "Charging Plan": " → ".join(br["charging_plan"]),
                "Total Wait":    f"{int(round(br['total_wait']))} min",
            })
        st.dataframe(pd.DataFrame(summary_rows), hide_index=True, use_container_width=True)

# ══════════════════════════════════════════════════════════════════════════════
# Tab 3 — Station Detail
# ══════════════════════════════════════════════════════════════════════════════
with tab_stations:
    for station in scenario["route"]["charging_stations"]:
        entries  = results["stations"].get(station, [])
        n_served = len(entries)
        avg_w    = sum(e["wait"] for e in entries) / n_served if n_served else 0

        hdr_col, met_col = st.columns([3, 1])
        hdr_col.markdown(f"### Station {station}")
        met_col.metric("Buses served", n_served,
                       f"Avg wait {avg_w:.0f} min" if n_served else "—")

        if not entries:
            st.info("No buses charged here in this scenario.")
            st.divider()
            continue

        # Mini Gantt for this station
        df_s = pd.DataFrame([
            {
                "Charger":   "Charger 1",
                "Bus":       e["bus_id"],
                "Operator":  e["operator"].upper(),
                "Direction": DIR_LABEL[e["direction"]],
                "Start":     to_dt(e["charge_start"]),
                "Finish":    to_dt(e["charge_end"]),
                "Wait":      f"{int(round(e['wait']))} min",
            }
            for e in entries
        ])
        fig_s = px.timeline(
            df_s,
            x_start="Start", x_end="Finish",
            y="Charger", color="Operator",
            color_discrete_map=OP_COLORS_UPPER,
            hover_name="Bus",
            hover_data={"Operator": True, "Direction": True, "Wait": True,
                        "Start": False, "Finish": False, "Charger": False},
            text="Bus",
        )
        fig_s.update_traces(
            textposition="inside",
            insidetextanchor="middle",
            hovertemplate=(
                "<b>%{hover_name}</b><br>%{customdata[1]}<br>"
                "Waited: %{customdata[2]}<extra></extra>"
            ),
        )
        fig_s.update_layout(
            height=100, showlegend=False,
            margin=dict(l=0, r=0, t=4, b=0),
            xaxis=dict(tickformat="%H:%M\n%b %d"),
            xaxis_title="", yaxis_title="",
            plot_bgcolor="rgba(0,0,0,0)",
            paper_bgcolor="rgba(0,0,0,0)",
        )
        st.plotly_chart(fig_s, use_container_width=True)

        # Queue-order detail table
        st.dataframe(
            pd.DataFrame([
                {
                    "#":            i,
                    "Bus ID":       e["bus_id"],
                    "Operator":     e["operator"].upper(),
                    "Direction":    DIR_LABEL[e["direction"]],
                    "Arrived":      hhmm(to_dt(e["arrive_station"])),
                    "Waited (min)": int(round(e["wait"])),
                    "Charge Start": hhmm(to_dt(e["charge_start"])),
                    "Charge End":   hhmm(to_dt(e["charge_end"])),
                }
                for i, e in enumerate(entries, 1)
            ]),
            hide_index=True, use_container_width=True,
        )
        st.divider()
