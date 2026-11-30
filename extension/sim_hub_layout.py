"""
Simulation B: does the hub LAYOUT change the flow?

Idea from crowd research (Helbing et al. 2005): the shape of a space changes how
well people flow, and small design changes can stop jams. Here we test four
layouts / rules for one air-taxi hub with 2 landing pads and a few parking stands.

  mixed      : 2 pads, both used for landing and take-off. An aircraft lands
               whenever a pad is free. If no stand is free, it waits ON the pad.
  segregated : 1 pad for landing only, 1 pad for take-off only (like Heathrow's
               runways in segregated mode).
  buffer     : like "mixed", plus 1 small holding spot next to the pads, where
               a landed aircraft can wait for a stand without blocking a pad.
  rule       : like "mixed", but an aircraft may only land if a stand is free
               for it (a rule, no new concrete).

Gridlock (deadlock): every pad is blocked by a landed aircraft waiting for a
stand, the holding spot (if any) is full, and every stand is taken. Then nobody
on a stand can take off, so no stand ever frees: the hub is stuck.
We count how often this happens. To keep the day going we assume ground staff
clear one pad after 15 minutes (towing the aircraft away by hand), and the next
pad slot then goes to a take-off so the hub can recover.

Aircraft arrive at random (Poisson) and hold in the air while they wait. Each has
a battery reserve (8-15 minutes of holding). If it waits longer, it must divert
to another hub.

All numbers are illustrative assumptions, not data.
"""
import argparse
import json
import os

import numpy as np

DT = 0.1            # minutes per step
T_END = 8 * 60.0    # one 8-hour operating period
T_WARM = 60.0       # ignore the first hour (hub starts empty)
T_LAND = 1.0        # pad busy per landing, incl. moving off, min
T_TAKEOFF = 1.0     # pad busy per take-off, incl. moving on, min
TURN_MEAN = 20.0    # time on stand: passengers + charging, min (lognormal)
TURN_SD = 6.0
RESERVE = (8.0, 15.0)  # battery reserve for holding, min (uniform)
CLEAR_AFTER = 15.0  # ground staff clear a gridlocked pad after this, min
BUFFER_SPOTS = 1    # size of the holding spot area in the "buffer" layout


def _lognormal(rng, mean, sd):
    s2 = np.log(1 + (sd / mean) ** 2)
    return rng.lognormal(np.log(mean) - s2 / 2, np.sqrt(s2))


def run(layout, rate_per_hour, seed, n_stands=6):
    rng = np.random.default_rng(seed)
    n_pads = 2
    buf_cap = BUFFER_SPOTS if layout == "buffer" else 0

    air = []                       # list of (arrival_time, deadline)
    pads = [None] * n_pads         # None | ("land", until) | ("off", until) | ("blocked", since)
    buffer = 0
    stands = [None] * n_stands     # None | ready_time
    stand_reserved = 0             # for "rule": stands promised to landing aircraft

    m = dict(arrivals=0, diverted=0, landed=0, departed=0,
             gridlocks=0, gridlock_min=0.0, hold_total=0.0)
    in_gridlock = False
    gridlock_since = None
    recovering = False             # after clearing a gridlock, let a take-off go first

    t = 0.0
    while t < T_END:
        measure = t >= T_WARM

        # 1. new arrivals
        k = rng.poisson(rate_per_hour * DT / 60.0)
        for _ in range(k):
            air.append((t, t + rng.uniform(*RESERVE)))
            if measure:
                m["arrivals"] += 1

        # 2. finish pad operations
        for p in range(n_pads):
            op = pads[p]
            if op is None or op[0] == "blocked":
                continue
            kind, until = op
            if until > t:
                continue
            if kind == "off":
                pads[p] = None
                if measure:
                    m["departed"] += 1
            else:  # landing finished: go to a stand, the holding spot, or wait on pad
                if layout == "rule":
                    stand_reserved -= 1
                free = [i for i, s in enumerate(stands) if s is None]
                if free:
                    stands[free[0]] = t + _lognormal(rng, TURN_MEAN, TURN_SD)
                    pads[p] = None
                elif buffer < buf_cap:
                    buffer += 1
                    pads[p] = None
                else:
                    pads[p] = ("blocked", t)

        # 3. waiting aircraft (blocked pads first, then holding spot) take free stands
        for p in range(n_pads):
            if pads[p] is not None and pads[p][0] == "blocked":
                free = [i for i, s in enumerate(stands) if s is None]
                if free:
                    stands[free[0]] = t + _lognormal(rng, TURN_MEAN, TURN_SD)
                    pads[p] = None
        while buffer > 0:
            free = [i for i, s in enumerate(stands) if s is None]
            if not free:
                break
            stands[free[0]] = t + _lognormal(rng, TURN_MEAN, TURN_SD)
            buffer -= 1

        # 4. diversions: battery reserve used up while holding
        keep = []
        for a in air:
            if t >= a[1]:
                if measure and a[0] >= T_WARM:
                    m["diverted"] += 1
            else:
                keep.append(a)
        air = keep

        # 5. give free pads to take-offs or landings
        air.sort(key=lambda a: a[1])          # most urgent (lowest battery) first
        ready = [i for i, s in enumerate(stands) if s is not None and s <= t]
        for p in range(n_pads):
            if pads[p] is not None:
                continue
            can_land = layout != "segregated" or p == 0
            can_off = layout != "segregated" or p == 1
            if layout == "rule":
                n_free = sum(1 for s in stands if s is None)
                can_land = can_land and (n_free - stand_reserved) > 0
            if recovering and can_off and ready:
                s = ready.pop(0)
                stands[s] = None
                pads[p] = ("off", t + T_TAKEOFF)
                recovering = False
            elif can_land and air:            # landings first: their battery runs down
                a = air.pop(0)
                pads[p] = ("land", t + T_LAND)
                if layout == "rule":
                    stand_reserved += 1
                if measure and a[0] >= T_WARM:
                    m["landed"] += 1
                    m["hold_total"] += t - a[0]
            elif can_off and ready:
                s = ready.pop(0)
                stands[s] = None              # aircraft leaves the stand for the pad
                pads[p] = ("off", t + T_TAKEOFF)

        # 6. gridlock check
        all_blocked = all(op is not None and op[0] == "blocked" for op in pads)
        stuck = all_blocked and buffer >= buf_cap and all(s is not None for s in stands)
        if stuck and not in_gridlock:
            in_gridlock, gridlock_since = True, t
            if measure:
                m["gridlocks"] += 1
        if stuck and measure:
            m["gridlock_min"] += DT
        if stuck and t - gridlock_since >= CLEAR_AFTER:
            pads[0] = None                    # staff tow one aircraft away by hand
            recovering = True
        if not stuck:
            in_gridlock = False

        t += DT

    hours = (T_END - T_WARM) / 60.0
    return {
        "arrivals": m["arrivals"],
        "divert_pct": 100.0 * m["diverted"] / max(m["arrivals"], 1),
        "gridlocks_per_day": m["gridlocks"] / hours * 16,   # 16-hour operating day
        "gridlock_pct_time": 100.0 * m["gridlock_min"] / (T_END - T_WARM),
        "mean_hold": m["hold_total"] / max(m["landed"], 1),
        "landings_per_hour": m["landed"] / hours,
    }


def sweep(layouts, rates, reps, n_stands=6):
    out = []
    for lay in layouts:
        for r in rates:
            rows = [run(lay, r, seed, n_stands) for seed in range(reps)]
            agg = {k: float(np.mean([x[k] for x in rows])) for k in rows[0]}
            agg["gridlock_runs_pct"] = 100.0 * np.mean([x["gridlocks_per_day"] > 0 for x in rows])
            agg.update(layout=lay, rate=r, reps=reps, n_stands=n_stands)
            out.append(agg)
            print(json.dumps(agg), flush=True)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--rates", default="6,8,10,12,14,16,18,20")
    ap.add_argument("--reps", type=int, default=150)
    ap.add_argument("--stands", type=int, default=6)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "hub_results.json"))
    a = ap.parse_args()
    rates = [float(x) for x in a.rates.split(",")]
    res = sweep(["mixed", "segregated", "buffer", "rule"], rates, a.reps, a.stands)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1)
    print("saved", a.out)
