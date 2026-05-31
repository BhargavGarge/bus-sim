# Bus Charging Scheduler

A Streamlit app that schedules electric bus charging along the Bengaluru–Kochi route.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Open http://localhost:8501 in your browser. Use the dropdown to pick any of the 5 scenarios.

## Change a weight

Open the relevant `scenarios/scenario_N.json` and edit the `weights` block:

```json
"weights": {
  "individual": 1.0,   // ← raise to prioritise buses that have waited longest
  "operator":   1.0,   // ← raise to equalise wait times across operators
  "overall":    1.0    // ← raise to enforce FIFO (earlier arrival = served first)
}
```

No code change needed. The scheduler reads weights at runtime and applies them inside `serve_queue()` in `scheduler.py`.

## Add a new rule

All contention-resolution logic lives in the `serve_queue()` closure inside `ChargingScheduler._simulate()`. To add a rule (e.g., priority buses):

1. Add the rule's data to the scenario JSON (e.g., `"priority": true` on a bus object).
2. Add a corresponding scoring term in `serve_queue()`:
   ```python
   priority_bonus = 50 if bus_recs[bid].get("priority") else 0
   score = (
       w["individual"] * total_wait
       + w["operator"] * op_avg
       - w["overall"] * seq
       + priority_bonus           # ← new rule, one line
   )
   ```
3. Optionally add a weight key to the scenario JSON and reference it with `w["priority_weight"]`.

## Add a new scenario

Copy any `scenarios/scenario_N.json`, edit the `buses` list (and optionally route/stations/weights), and it appears automatically in the dropdown on next launch.

## Project layout

```
app.py            Streamlit UI
scheduler.py      Core scheduling engine (event-driven simulation)
scenarios/        One JSON file per scenario
requirements.txt
README.md
ARCHITECTURE.md   Design decisions and anticipated extensions
```
