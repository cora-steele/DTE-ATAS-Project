# tests.py
# Validation checklist (section 15) for the literal centralised MILP on the tiny case:
# 3 vertiports (HUB = airport, C1, C4), 3 aircraft, 1-min slots, 30-min horizon.
#   T0  every constraint ID C1 ... C14 appears in airtaxi_model.py
#   T1  tau, E, R sanity check
#   T2  one solved snapshot checked constraint by constraint by an independent checker
#   T3  demand = 0: no flights, batteries never go down, no errors
#   T4  1 aircraft, 1 request: served at the earliest feasible minute (4 cases)
#   T5  rolling horizon over a tiny day: planner and simulator agree (no refused departures for
#       battery, no diversions, no landings below floor), every plan has a solution
# Run "python tests.py".

import math
import os
import re

import numpy as np

from airtaxi_model import (make_params, sanity_check, charge_rate_kw, generate_requests, run_day, print_metrics,
                           Greedy, Central, solve_plan, DEFAULT_CFG, demand_rates)

TOL = 1e-5
TINY = ["HUB", "C1", "C4"]
LITERAL = {"dt": 1, "H": 30, "replan": 5, "h_binary": True}

results = []


def report(name, ok, detail=""):
    results.append((name, ok))
    print("  [%s] %s %s" % ("PASS" if ok else "FAIL", name, detail))


# ---------------------------------------------------------------------- independent plan checker
def check_plan(P, now, aircraft, open_reqs, cfg, res):
    # Re-derive every quantity from the decoded plan in plain Python and test C1 ... C14 one by one.
    plan, idx = res["plan"], res["idx"]
    dt, nT = cfg["dt"], idx["nT"]
    slot_min, tau_s, n_turn = idx["slot_min"], idx["tau_s"], idx["n_turn"]
    nV, nA = P["nV"], len(aircraft)
    E, R, B_min, C = P["E"], P["R"], P["B_min"], P["C"]
    F, X, Z, g, h, b, c = plan["F"], plan["x"], plan["z"], plan["g"], plan["h"], plan["b"], plan["c"]
    ok = {k: True for k in ["C%d" % i for i in range(1, 15)]}
    why = {}

    def fail(cid, msg):
        ok[cid] = False
        why.setdefault(cid, msg)

    in_model = [rid for rid, r in open_reqs.items() if r["rho"] < slot_min[nT]]
    # C1 serve or decline (requests ready inside the horizon)
    for rid in in_model:
        n = sum(1 for (a, r, t) in X if r == rid) + Z.get(rid, 0)
        if n != 1:
            fail("C1", "request %d served %d times" % (rid, n))
    # C2 waiting window
    for (a, rid, t) in X:
        r = open_reqs[rid]
        dep = slot_min[t]
        if not (r["rho"] <= dep <= r["deadline"]):
            fail("C2", "request %d leaves at %d outside [%d, %d]" % (rid, dep, r["rho"], r["deadline"]))
    # C3 one request per flight, and it rides on a real flight
    per_flight = {}
    for (a, rid, t) in X:
        r = open_reqs[rid]
        key = (a, r["o"], r["d"], t)
        per_flight[key] = per_flight.get(key, 0) + 1
        if key not in F:
            fail("C3", "request %d has no flight" % rid)
    if any(n > 1 for n in per_flight.values()):
        fail("C3", "two requests on one flight")

    # replay positions: pos[a][t] = vertiport parked at during slot t (None = flying)
    pos = []
    for a, ac in enumerate(aircraft):
        p = [None] * nT
        here = ac["loc"]
        land = {}
        if ac["loc"] is None:
            ta = max(1, int(math.ceil((ac["arr_time"] - now) / dt)))
            land[ta] = ac["dest"]
        for (aa, i, j, t) in F:
            if aa == a and t + tau_s[(i, j)] < nT:
                land[t + tau_s[(i, j)]] = j
        deps_a = {t: (i, j) for (aa, i, j, t) in F if aa == a}
        for t in range(nT):
            if t in land:
                if here is not None:
                    fail("C4", "aircraft %d lands while parked" % a)
                here = land[t]
            if t in deps_a:
                i, j = deps_a[t]
                if here != i:
                    fail("C4", "aircraft %d leaves %d but is at %s" % (a, i, here))
                here = None
            p[t] = here
        pos.append(p)
    # C4 aircraft movement: g matches the replayed positions
    for (a, v, t), gv in g.items():
        if abs(gv - (1.0 if pos[a][t] == v else 0.0)) > TOL:
            fail("C4", "g[%d,%d,%d] = %.2f but replay says %s" % (a, v, t, gv, pos[a][t]))
    # C5 turnaround: parked at i for n_turn slots before each departure
    for (a, i, j, t) in F:
        for s in range(1, n_turn + 1):
            prev = pos[a][t - s] if t - s >= 0 else aircraft[a]["loc"]
            if prev != i:
                fail("C5", "aircraft %d leaves %d at slot %d without full turnaround" % (a, i, t))
    # C6 battery balance
    for a in range(nA):
        for t in range(nT):
            e_out = sum(E[i, j] for (aa, i, j, tt) in F if aa == a and tt == t)
            if abs(b[(a, t + 1)] - (b[(a, t)] + c[(a, t)] - e_out)) > 1e-4:
                fail("C6", "battery balance broken for aircraft %d slot %d" % (a, t))
    # C7 charging speed (both pieces)
    cap = P["eta"] * P["P_ch"] * dt / 60.0
    for a in range(nA):
        for t in range(nT):
            hs = sum(h[(a, v, t)] for v in range(nV))
            if c[(a, t)] > cap * hs + 1e-4:
                fail("C7", "charging without enough charger time")
            lim = P["eta"] * dt / 60.0 * (P["P_ch"] - P["k_taper"] * (b[(a, t)] - P["taper_start_kwh"]))
            if c[(a, t)] > lim + 1e-4:
                fail("C7", "charging faster than the taper allows")
    # C8 charge only when parked there
    for (a, v, t), hv in h.items():
        if hv > TOL and pos[a][t] != v:
            fail("C8", "aircraft %d plugged at %d while not parked there" % (a, v))
    # C9 battery limits
    for (a, t), bv in b.items():
        if bv < idx["b_lb"][a] - 1e-4 or bv > C + 1e-4:
            fail("C9", "battery %.1f out of bounds" % bv)
    # C10 safety reserve after the flight
    for (a, i, j, t) in F:
        if b[(a, t)] - E[i, j] < B_min + R[j] - 1e-4:
            fail("C10", "aircraft %d takes off %d->%d with %.1f kWh" % (a, i, j, b[(a, t)]))
    # C11 pads (slack allowed only for forced landings)
    for v in range(nV):
        for t in range(nT):
            ops = sum(1 for (a, i, j, tt) in F if tt == t and i == v)
            ops += sum(1 for a in range(nA) if pos[a][t] == v and (t == 0 and aircraft[a]["loc"] != v or t > 0 and pos[a][t - 1] != v))
            if ops > P["pads"][v] * dt + plan["s_pad"][(v, t)] + TOL:
                fail("C11", "too many pad operations at %d slot %d" % (v, t))
    # C12 stands
    for v in range(nV):
        for t in range(nT):
            n = sum(1 for a in range(nA) if pos[a][t] == v)
            if n > P["stands"][v] + plan["s_stand"][(v, t)] + TOL:
                fail("C12", "too many aircraft parked at %d" % v)
    # C13 chargers
    for v in range(nV):
        for t in range(nT):
            if sum(h[(a, v, t)] for a in range(nA)) > P["chargers"][v] + TOL:
                fail("C13", "too many chargers used at %d" % v)
    # C14 commitments: flying aircraft land as scheduled, nobody leaves before turnaround ends
    for a, ac in enumerate(aircraft):
        if ac["loc"] is None:
            ta = max(1, int(math.ceil((ac["arr_time"] - now) / dt)))
            if ta < nT and pos[a][ta] != ac["dest"]:
                fail("C14", "aircraft %d did not land at its committed slot" % a)
        else:
            for (aa, i, j, t) in F:
                if aa == a and slot_min[t] < ac["turn_end"]:
                    fail("C14", "aircraft %d leaves before its turnaround ends" % a)
    return ok, why


def ac_state(aid, loc, battery, turn_end=0, dest=None, arr_time=None):
    return {"id": aid, "loc": loc, "dest": dest, "orig": None, "arr_time": arr_time,
            "battery": battery, "turn_end": turn_end, "req": None}


def req(rid, o, d, rho, booked=None):
    # one service class: W = 15 min, w = 1, D = 60; booked = minute it becomes known (default: when ready)
    P0 = make_params(TINY)
    booked = rho if booked is None else booked
    return {"id": rid, "o": o, "d": d, "rho": rho, "booked": booked,
            "booking": "pre" if booked == 0 else "on_demand",
            "W": P0["W"], "w": P0["w"], "D": P0["D"], "deadline": rho + P0["W"]}


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # run from this folder, so results/ and data/ land here
    # ------------------------------------------------------------------ T0
    print("T0 constraint IDs in airtaxi_model.py")
    src = open("airtaxi_model.py").read()
    for k in range(1, 15):
        n = len(re.findall(r"#\s*C%d\b" % k, src))
        report("C%d present in a comment" % k, n > 0, "(%d mentions)" % n)

    # ------------------------------------------------------------------ T1
    print("T1 sanity check")
    try:
        sanity_check()
        report("tau, E, R sanity", True)
    except AssertionError:
        report("tau, E, R sanity", False)

    # ------------------------------------------------------------------ T2
    print("T2 one literal snapshot (now = 60), checked constraint by constraint")
    P = make_params(TINY, n_aircraft=3)
    HUB, C1, C4 = 0, 1, 2
    now = 60
    aircraft = [
        ac_state(0, HUB, 140.0),                                    # parked, ready
        ac_state(1, None, 70.0, dest=C1, arr_time=now + 4),         # flying, lands at C1 in 4 min
        ac_state(2, C1, 50.0, turn_end=now + 6),                    # in turnaround, low battery
    ]
    open_reqs = {r["id"]: r for r in [
        req(0, HUB, C1, now),
        req(1, C1, HUB, now - 3),
        req(2, C1, C4, now),
        req(3, HUB, C4, now - 1),
        req(4, C4, HUB, now + 22, booked=0),                        # pre-booked, ready in 22 min
        req(5, HUB, C1, now + 45, booked=0),                        # pre-booked, beyond the horizon
    ]}
    cfg = dict(DEFAULT_CFG)
    cfg.update(LITERAL)
    res = solve_plan(P, now, aircraft, open_reqs, cfg, demand_rates(P))
    print("  status %s, %.2f s, gap %.4f, %d vars (%d integer), %d rows" % (
        res["status"], res["time"], res["gap"], res["n_var"], res["n_int"], res["n_row"]))
    print("  rows per constraint:", res["rows_by_id"])
    plan = res["plan"]
    for (a, i, j, t) in sorted(plan["F"], key=lambda k: k[3]):
        rid = [r for (aa, r, tt) in plan["x"] if aa == a and tt == t]
        print("    aircraft %d flies %s -> %s at minute %d, battery %.1f kWh, carrying %s" % (
            a, P["names"][i], P["names"][j], now + t, plan["b"][(a, t)], rid if rid else "nobody"))
    print("    declined:", sorted(plan["z"]))
    ok, why = check_plan(P, now, aircraft, open_reqs, cfg, res)
    for cid in ["C%d" % i for i in range(1, 15)]:
        report("snapshot %s" % cid, ok[cid], why.get(cid, ""))
    early = [t for (a, r, t) in plan["x"] if r == 4 and now + t < now + 22]
    report("snapshot: pre-booked request 4 never planned before it is ready", not early)
    report("snapshot: request 5 (ready after the horizon) left for a later plan", 5 not in plan["z"] and
           all(r != 5 for (a, r, t) in plan["x"]))

    # crowded variant: 3 aircraft at C1 (1 pad, 1 charger), stands cut to 2 at C4, all low battery
    P2 = make_params(TINY, n_aircraft=3, stands=[8, 3, 2])
    aircraft2 = [ac_state(0, C1, 60.0), ac_state(1, C1, 62.0), ac_state(2, C1, 64.0)]
    open2 = {r["id"]: r for r in [req(0, C1, C4, now), req(1, C1, C4, now),
                                  req(2, C1, C4, now), req(3, C1, HUB, now)]}
    res2 = solve_plan(P2, now, aircraft2, open2, cfg, demand_rates(P2))
    ok2, why2 = check_plan(P2, now, aircraft2, open2, cfg, res2)
    deps = sorted((now + t, a, P2["names"][j]) for (a, i, j, t) in res2["plan"]["F"])
    print("  crowded C1: status %s, departures (minute, aircraft, to) %s, declined %s" % (
        res2["status"], deps, sorted(res2["plan"]["z"])))
    for cid in ["C%d" % i for i in range(1, 15)]:
        report("crowded %s" % cid, ok2[cid], why2.get(cid, ""))
    times = [now + t for (a, i, j, t) in res2["plan"]["F"] if i == C1]
    report("crowded: 1-pad C1 launches at most one per minute", len(set(times)) == len(times), str(sorted(times)))
    hsum = max(sum(res2["plan"]["h"][(a, C1, t)] for a in range(3)) for t in range(res2["idx"]["nT"]))
    report("crowded: at most 1 aircraft on the C1 charger", hsum <= 1 + TOL, "(max %.2f)" % hsum)

    # ------------------------------------------------------------------ T3
    print("T3 demand = 0 (60 min, start battery 60 kWh)")
    P3 = make_params(TINY, n_aircraft=3)
    P3["sim_minutes"] = 60
    for mu in [2.0, 0.0]:
        c3 = dict(LITERAL, use_expected=False, mu=mu)
        ctrl = Central(P3, c3)
        battery_trace = []

        class Watch:      # wrap the controller to record batteries each minute
            def step(self, minute, aircraft, open_reqs):
                battery_trace.append([a["battery"] for a in aircraft])
                return ctrl.step(minute, aircraft, open_reqs)

            def stats(self):
                return ctrl.stats()
        M3, _ = run_day(P3, [], Watch(), start_battery=60.0)
        bt = np.array(battery_trace)
        never_down = bool(np.all(np.diff(bt, axis=0) >= -1e-9))
        report("mu=%g: no flights" % mu, M3["flights"] == 0, "(%d flights)" % M3["flights"])
        report("mu=%g: batteries never go down" % mu, never_down,
               "(charged %.1f kWh, end mean %.1f kWh)" % (M3["grid_kwh"] * P3["eta"], M3["end_battery_mean_kwh"]))
        report("mu=%g: every plan solved" % mu, M3["n_failures"] == 0, "(%d plans)" % M3["n_plans"])

    # ------------------------------------------------------------------ T4
    print("T4 one aircraft, one request (re-plan every minute)")
    Pq = make_params(TINY, n_aircraft=1)
    rep_min = int(Pq["tau"][C1, HUB]) + Pq["T_turn"]                 # reposition C1 -> HUB, then turnaround
    need = Pq["E"][HUB, C1] + Pq["R"][C1] + Pq["B_min"]               # kWh to take off HUB -> C1 safely
    b, k = 70.0, 0
    while b < need - 1e-9:                                            # minutes of charging needed from 70 kWh
        b += min(Pq["eta"] * charge_rate_kw(b, Pq) / 60.0, Pq["C"] - b)
        k += 1
    cases = [
        # name, start vertiport, start battery, request, expected departure minute (None = declined)
        ("aircraft already at origin", HUB, 135.0, req(0, HUB, C1, 3), 3),
        ("pre-booked, must reposition first (%d min flight + turnaround)" % Pq["tau"][C1, HUB], C1, 135.0,
         req(0, HUB, C1, 15, booked=0), max(15, rep_min)),
        ("same-day 'go now', no aircraft there: %d min > W -> declined" % rep_min, C1, 135.0,
         req(0, HUB, C1, 3), None),
        ("same-day booked 25 min ahead: repositions in time", C1, 135.0,
         req(0, HUB, C1, 30, booked=5), max(30, 5 + rep_min)),
        ("low battery: charge %d min first (70 kWh -> %.1f needed)" % (k, need), HUB, 70.0,
         req(0, HUB, C1, 0), k),
    ]
    for name, loc, bat, r, expect in cases:
        P4 = make_params(TINY, n_aircraft=1)
        P4["start_loc"] = [loc]
        P4["sim_minutes"] = 45
        ctrl = Central(P4, dict(LITERAL, replan=1, use_expected=False))
        M4, L4 = run_day(P4, [r], ctrl, start_battery=bat)
        dep = [f[0] for f in L4["flights"] if f[4] == 0]
        got = dep[0] if dep else None
        report(name, got == expect and M4["refused_battery"] == 0,
               "(departs %s, expected %s, flights %d)" % (got, expect, M4["flights"]))

    # ------------------------------------------------------------------ T5
    print("T5 tiny day, literal model (dt 1, H 30, re-plan 5) vs greedy")
    P5 = make_params(TINY, n_aircraft=3)
    for seed in [1, 2]:
        reqs = generate_requests(P5, seed)
        Mg, _ = run_day(P5, reqs, Greedy(P5))
        ctrl = Central(P5, LITERAL)
        Mc, _ = run_day(P5, reqs, ctrl)
        print_metrics(Mg, "  greedy  seed %d:" % seed)
        print_metrics(Mc, "  central seed %d:" % seed)
        print("  central solver: %d plans, mean %.2f s, max %.2f s, mean gap %.4f, gap > 5%%: %d, time limit hits %d, "
              "failures %d" % (Mc["n_plans"], Mc["solve_time_mean_s"], Mc["solve_time_max_s"], Mc["gap_mean"],
                               Mc["gap_over_5pct"], Mc["n_time_limit"], Mc["n_failures"]))
        report("seed %d: no departure refused for battery / reserve" % seed, Mc["refused_battery"] == 0)
        report("seed %d: zero diversions, zero landings below floor" % seed,
               Mc["diversions"] == 0 and Mc["landings_below_floor"] == 0)
        report("seed %d: every plan has a solution" % seed, Mc["n_failures"] == 0)
        report("seed %d: central serves at least as many as greedy" % seed, Mc["served"] >= Mg["served"],
               "(%d vs %d)" % (Mc["served"], Mg["served"]))

    print()
    n_fail = sum(1 for _, ok in results if not ok)
    print("%d checks, %d failed" % (len(results), n_fail))
    for name, ok in results:
        if not ok:
            print("  FAILED:", name)
