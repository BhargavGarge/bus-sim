"""
Bus Charging Scheduler — Core Engine

Approach: event-driven simulation with a weighted priority queue.

Design goals (from spec):
  - Changing a weight: edit scenario JSON weights block. One value, one place.
  - Adding a new rule: define a new scoring component, add it to serve_queue().
  - Growing the world (more buses/stations/routes): add to scenario JSON; no code changes.

Priority score when a charger becomes free (higher score = served first):
  individual  <- total wait accumulated by this bus (incl. current station wait)
  operator    <- fleet-average accumulated wait for this bus's operator
  overall     <- FIFO sequence number (earlier arrival = lower seq = more priority)
"""

import heapq
from collections import defaultdict
from typing import List, Dict


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_time(time_str: str) -> float:
    h, m = map(int, time_str.split(":"))
    return h * 60.0 + m


def fmt_time(minutes: float) -> str:
    total = int(round(minutes))
    h = (total // 60) % 24
    m = total % 60
    return f"{h:02d}:{m:02d}"


def build_cumulative(segments: list, direction: str) -> dict:
    """Cumulative km from origin for every waypoint in the given travel direction."""
    cum = {}
    dist = 0.0
    if direction == "BK":
        for seg in segments:
            cum[seg["from"]] = dist
            dist += seg["distance_km"]
        cum[segments[-1]["to"]] = dist
    else:  # KB — walk segments in reverse
        for seg in reversed(segments):
            cum[seg["to"]] = dist
            dist += seg["distance_km"]
        cum[segments[0]["from"]] = dist
    return cum


def enumerate_feasible_plans(
    stations_in_order: List[str],
    cum: dict,
    origin: str,
    destination: str,
    max_range: float,
) -> List[List[str]]:
    """All subsets of charging stations (in route order) that satisfy the range constraint."""
    n = len(stations_in_order)
    feasible = []
    for mask in range(1, 1 << n):
        plan = [stations_in_order[i] for i in range(n) if mask & (1 << i)]
        waypoints = [origin] + plan + [destination]
        valid = all(
            cum[waypoints[i + 1]] - cum[waypoints[i]] <= max_range
            for i in range(len(waypoints) - 1)
        )
        if valid:
            feasible.append(plan)
    return feasible


def select_plan(
    feasible_plans: List[List[str]],
    station_loads: dict,
    last_plan: List[str] = None,
) -> List[str]:
    """
    Greedy plan selection per direction:
      1. Strongly prefer fewer stops.
      2. Minimise the worst bottleneck station (minimax load).
      3. Minimise total load as tiebreaker.
      4. Add a tiny recency penalty when the same plan was just assigned — this
         creates natural alternation among equal-cost plans (e.g. [A,C] ↔ [B,D])
         so departure-ordered buses spread evenly across all feasible plans.
    """
    best, best_score = None, float("inf")
    last_key = tuple(last_plan) if last_plan else None
    for plan in feasible_plans:
        n_stops = len(plan)
        max_load = max(station_loads[s] for s in plan)
        total_load = sum(station_loads[s] for s in plan)
        recency = 1 if (last_key and tuple(plan) == last_key) else 0
        score = n_stops * 10_000 + max_load * 100 + total_load + recency
        if score < best_score:
            best_score, best = score, plan
    return best


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class ChargingScheduler:
    def __init__(self, scenario: dict):
        self.scenario = scenario
        self.route = scenario["route"]
        self.physical = scenario["physical"]
        self.weights = scenario["weights"]

        segs = self.route["segments"]
        self.cum_bk = build_cumulative(segs, "BK")
        self.cum_kb = build_cumulative(segs, "KB")

        all_stations = self.route["charging_stations"]
        self.stations_bk = all_stations
        self.stations_kb = list(reversed(all_stations))

    def run(self) -> dict:
        buses = self.scenario["buses"]
        phys = self.physical
        origin_bk = self.route["origin"]
        dest_bk = self.route["destination"]
        origin_kb = self.route["destination"]
        dest_kb = self.route["origin"]

        feasible_bk = enumerate_feasible_plans(
            self.stations_bk, self.cum_bk, origin_bk, dest_bk, phys["battery_range_km"]
        )
        feasible_kb = enumerate_feasible_plans(
            self.stations_kb, self.cum_kb, origin_kb, dest_kb, phys["battery_range_km"]
        )

        # Per-direction load counters + last-assigned plan — keeps BK/KB from
        # "filling each other's gaps" and forcing unintentional ties.
        dir_loads: Dict[str, Dict[str, int]] = {
            "BK": defaultdict(int), "KB": defaultdict(int)
        }
        dir_last_plan: Dict[str, List[str]] = {"BK": None, "KB": None}
        bus_plans = {}
        for bus in sorted(buses, key=lambda b: parse_time(b["departure_time"])):
            d = bus["direction"]
            feasible = feasible_bk if d == "BK" else feasible_kb
            plan = select_plan(feasible, dir_loads[d], dir_last_plan[d])
            bus_plans[bus["id"]] = plan
            dir_last_plan[d] = plan
            for s in plan:
                dir_loads[d][s] += 1

        return self._simulate(buses, bus_plans)

    def _simulate(self, buses: list, bus_plans: dict) -> dict:
        phys = self.physical
        speed = phys["speed_kmh"]
        charge_time = phys["charge_time_min"]
        charging_stations = self.route["charging_stations"]

        charger_free: Dict[str, int] = {
            s: self.scenario["stations"][s]["charger_count"]
            for s in charging_stations
        }
        # queue entry: (seq_num, arrival_time, bus_id)
        station_queue: Dict[str, list] = {s: [] for s in charging_stations}
        station_seq: Dict[str, int] = {s: 0 for s in charging_stations}

        op_total_wait: Dict[str, float] = defaultdict(float)
        op_bus_count: Dict[str, int] = defaultdict(int)

        bus_recs = {}
        for bus in buses:
            dep = parse_time(bus["departure_time"])
            origin = (
                self.route["origin"]
                if bus["direction"] == "BK"
                else self.route["destination"]
            )
            op_bus_count[bus["operator"]] += 1
            bus_recs[bus["id"]] = {
                "id": bus["id"],
                "operator": bus["operator"],
                "direction": bus["direction"],
                "departure_time": dep,
                "plan": bus_plans[bus["id"]],
                "plan_idx": 0,
                "total_wait": 0.0,
                "last_pos": origin,
                "last_time": dep,
                "timeline": [{"event": "depart", "location": origin, "time": dep}],
            }

        event_queue = []
        _ctr = [0]

        def push(t, etype, bus_id, loc):
            heapq.heappush(event_queue, (t, _ctr[0], etype, bus_id, loc))
            _ctr[0] += 1

        def schedule_next(rec):
            cum = self.cum_bk if rec["direction"] == "BK" else self.cum_kb
            dest = (
                self.route["destination"]
                if rec["direction"] == "BK"
                else self.route["origin"]
            )
            plan, idx = rec["plan"], rec["plan_idx"]
            if idx < len(plan):
                nxt = plan[idx]
                dist = cum[nxt] - cum[rec["last_pos"]]
                t = rec["last_time"] + dist / speed * 60.0
                push(t, "arrive", rec["id"], nxt)
            else:
                dist = cum[dest] - cum[rec["last_pos"]]
                t = rec["last_time"] + dist / speed * 60.0
                rec["timeline"].append({"event": "arrive_dest", "location": dest, "time": t})

        def serve_queue(station, now):
            """Pick highest-priority waiting bus and start it charging."""
            while charger_free[station] > 0 and station_queue[station]:
                best_i, best_score = None, -float("inf")
                for i, (seq, arr_time, bid) in enumerate(station_queue[station]):
                    rec = bus_recs[bid]
                    current_wait = now - arr_time
                    total_wait = rec["total_wait"] + current_wait
                    op = rec["operator"]
                    op_avg = (
                        op_total_wait[op] / op_bus_count[op]
                        if op_bus_count[op]
                        else 0.0
                    )
                    w = self.weights
                    # To add a new rule: add a new term here with its own weight key.
                    score = (
                        w["individual"] * total_wait
                        + w["operator"] * op_avg
                        - w["overall"] * seq  # lower seq = earlier arrival = more urgent
                    )
                    if score > best_score:
                        best_score, best_i = score, i

                seq, arr_time, bid = station_queue[station].pop(best_i)
                rec = bus_recs[bid]
                wait = now - arr_time
                rec["total_wait"] += wait
                op_total_wait[rec["operator"]] += wait

                charger_free[station] -= 1
                rec["timeline"].append({
                    "event": "charge_start",
                    "location": station,
                    "time": now,
                    "wait": wait,
                })
                push(now + charge_time, "done", bid, station)

        for rec in bus_recs.values():
            schedule_next(rec)

        while event_queue:
            time, _, etype, bus_id, location = heapq.heappop(event_queue)
            rec = bus_recs[bus_id]

            if etype == "arrive":
                rec["timeline"].append(
                    {"event": "arrive_station", "location": location, "time": time}
                )
                if charger_free[location] > 0:
                    charger_free[location] -= 1
                    rec["timeline"].append({
                        "event": "charge_start",
                        "location": location,
                        "time": time,
                        "wait": 0,
                    })
                    push(time + charge_time, "done", bus_id, location)
                else:
                    seq = station_seq[location]
                    station_seq[location] += 1
                    station_queue[location].append((seq, time, bus_id))

            elif etype == "done":
                rec["timeline"].append(
                    {"event": "charge_done", "location": location, "time": time}
                )
                rec["plan_idx"] += 1
                rec["last_pos"] = location
                rec["last_time"] = time
                charger_free[location] += 1
                schedule_next(rec)
                serve_queue(location, time)

        # Build results
        results: dict = {
            "buses": {},
            "stations": {s: [] for s in charging_stations},
        }

        for bus_id, rec in bus_recs.items():
            arrival = next(
                (ev["time"] for ev in rec["timeline"] if ev["event"] == "arrive_dest"),
                None,
            )
            results["buses"][bus_id] = {
                "id": bus_id,
                "operator": rec["operator"],
                "direction": rec["direction"],
                "departure_time": rec["departure_time"],
                "arrival_time": arrival,
                "total_wait": rec["total_wait"],
                "charging_plan": rec["plan"],
                "timeline": rec["timeline"],
            }

        for bus_id, br in results["buses"].items():
            last_start: dict = {}
            for ev in br["timeline"]:
                if ev["event"] == "charge_start":
                    last_start[ev["location"]] = ev
                elif ev["event"] == "charge_done":
                    cs = last_start.get(ev["location"])
                    if cs:
                        arrive_ev = next(
                            (e for e in br["timeline"]
                             if e["event"] == "arrive_station"
                             and e["location"] == ev["location"]),
                            None,
                        )
                        results["stations"][ev["location"]].append({
                            "bus_id": bus_id,
                            "operator": br["operator"],
                            "direction": br["direction"],
                            "arrive_station": arrive_ev["time"] if arrive_ev else cs["time"],
                            "charge_start": cs["time"],
                            "charge_end": ev["time"],
                            "wait": cs["wait"],
                        })

        for s in results["stations"]:
            results["stations"][s].sort(key=lambda x: x["charge_start"])

        return results
