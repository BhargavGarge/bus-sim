# Architecture

## Scheduling approach

**Event-driven simulation with a weighted priority queue.**

The scheduler processes discrete events in chronological order:
- `arrive`: bus reaches a charging station
- `done`: a bus finishes charging

When a charger becomes free and multiple buses are queued, it picks the highest-priority bus by evaluating a scoring function in real time (not at queue-join time, so scores reflect actual accumulated waits):

```python
score = (
    weights["individual"] * total_wait          # this bus's accumulated wait
    + weights["operator"]  * operator_avg_wait  # operator fleet-average wait
    - weights["overall"]   * arrival_seq_num    # FIFO: earlier arrival = lower seq = more urgent
)
```

Why this approach:
- **Correctness**: naturally handles arbitrary station sequences, charger counts, and bus counts without special-casing.
- **Extensibility**: adding a new soft rule = adding one term to the scoring expression. Adding a new hard rule (e.g. time-of-use blackout) = rejecting events during that window before they reach the queue.
- **Weight tunability**: the weight keys are read directly from the scenario JSON; changing a scenario file is the only touch point.
- **Scalability**: O(n) per queue-service event; n is bounded by the number of buses at a station at any given moment, not total buses in the system.

Alternatives considered:
- **Integer programming / MILP**: optimal but opaque, slow to modify, hard to add soft rules incrementally.
- **Genetic/metaheuristic**: good for global optima but non-deterministic, hard to explain, overkill for the stated scale.
- **Rule-based FSM**: simple but every new rule requires new state transitions; doesn't compose.

## Data structure design

A single JSON file per scenario. The schema captures:

```jsonc
{
  "route": {
    "origin": "Bengaluru",
    "destination": "Kochi",
    "segments": [            // ordered list of road segments
      {"from": "X", "to": "Y", "distance_km": N}
    ],
    "charging_stations": ["A", "B", "C", "D"]  // subset of waypoints that have chargers
  },
  "physical": {
    "battery_range_km": 240,
    "charge_time_min": 25,
    "speed_kmh": 60
  },
  "stations": {              // per-station configuration
    "A": {"charger_count": 1}
  },
  "weights": {               // soft-rule weights — the ONE place to tune them
    "individual": 1.0,
    "operator": 1.0,
    "overall": 1.0
  },
  "buses": [
    {"id": "bus-BK-01", "operator": "kpn", "direction": "BK", "departure_time": "19:00"}
  ]
}
```

## Anticipated changes and how the design handles them

| Change | How it's handled |
|--------|------------------|
| **Add a new station** (e.g. station E between D and Kochi) | Add a segment to `route.segments` and an entry to `stations`. The feasibility check and cumulative-distance map are recomputed from segments at runtime; no code changes. |
| **More chargers at a station** (e.g. station B gets 2 chargers) | Change `stations.B.charger_count` to `2`. The simulator initialises `charger_free` from this value; no code changes. |
| **New operator** | Add buses with the new operator name string. `op_total_wait` and `op_bus_count` are built dynamically from bus records; no registration step needed. |
| **More buses or longer routes** | Add entries to `buses`. The scheduler is O(n log n) in events; the only real limit is memory. |
| **Different segment distances** | Edit `distance_km` values in `segments`. All travel-time and feasibility calculations derive from these at runtime. |
| **Different bus speed** | Edit `physical.speed_kmh`. One value, one place. |
| **Time-of-use electricity pricing** | Add `{"hour": H, "cost_per_kwh": X}` blocks under each station. Add a soft rule term to the scoring function: `- weights["cost"] * cost_at_time(station, now)`. |
| **Priority buses** | Add `"priority": true` to a bus entry. Add `+ weights["priority"] * rec.get("priority", 0) * large_constant` to the scoring function. |
| **Driver shift constraints** | Add `"shift_end": "06:00"` to a bus entry. In `schedule_next()`, check if the next leg would violate the shift; if so, flag the bus as unable to proceed. |
| **Multiple routes sharing a station** | Route is already first-class in the schema. Add a second route object; the station queue is keyed by station name, so buses from any route share the same physical queue automatically. |
| **Partial charges** (e.g. charge to 80%) | Add `"charge_to_pct": 0.8` to a bus or station. Adjust `charge_time_min` and effective range accordingly before simulation. |
| **Bidirectional contention** (tunable priority direction) | Add `"direction_priority": {"BK": 1.2, "KB": 1.0}` to weights and multiply in the scoring function. |
| **Changing a weight** | Edit the `weights` block in the scenario JSON. Example: change `"operator": 1.0` to `"operator": 2.0` to make operator fairness twice as important. |

## Adding a new rule — code example

Suppose we want to add time-of-use pricing as a soft rule (prefer charging when electricity is cheap):

**1. Schema addition (scenario JSON):**
```json
"weights": {
  "individual": 1.0,
  "operator":   1.0,
  "overall":    1.0,
  "cost":       0.5
},
"stations": {
  "B": {
    "charger_count": 1,
    "pricing": [
      {"from_hour": 22, "to_hour": 6, "cost": 1.0},
      {"from_hour": 6,  "to_hour": 22, "cost": 2.5}
    ]
  }
}
```

**2. Scoring function change (scheduler.py — one new term):**
```python
def cost_at(station, now_minutes):
    hour = (int(now_minutes) // 60) % 24
    for band in scenario["stations"][station].get("pricing", []):
        if band["from_hour"] <= hour < band["to_hour"]:
            return band["cost"]
    return 1.0   # default

score = (
    w["individual"] * total_wait
    + w["operator"]  * op_avg
    - w["overall"]   * seq
    - w["cost"]      * cost_at(station, now)   # ← new rule, one line
)
```

## Assumptions

- All buses start with a full 240 km charge at their origin terminal (per spec).
- Kochi and Bengaluru endpoint chargers are not modelled; only A–D are scheduling stations.
- All buses travel at the same constant speed (`speed_kmh`). Travel time = distance / speed.
- Charging always fills the battery to 100%; `charge_time_min` is fixed regardless of remaining charge.
- The scheduler assigns charging plans before simulation (greedy, per direction, minimax bottleneck). Plans are fixed for the duration of the simulation. Dynamic re-routing during the trip is not implemented but can be added by hooking into the `arrive` event handler.
- When multiple buses have identical priority scores, the one with the lower arrival sequence number (earlier physical arrival) is served first.
