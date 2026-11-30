# airtaxi_model.py
# Centralised air-taxi (eVTOL) scheduling: everything the model needs, in one file.
#   1 PARAMETERS   from synth_data.py and the CSVs it writes to data/ (plus derived tau, E, R)
#   2 DEMAND       actual day, more generated days, expected rates of not-yet-booked requests
#   3 SIMULATOR    minute-by-minute world shared by every controller
#   4 GREEDY       baseline controller: no planning
#   5 CENTRAL MILP rolling-horizon MILP (constraints C1 ... C14), weighted or two-step objective
# Units: minutes, km, kW, kWh, kg CO2. Objective in waiting-minutes.
# Setup once:  python3 -m venv .venv && .venv/bin/pip install numpy matplotlib highspy pandas
# Run "python airtaxi_model.py" for the parameter sanity check, tau / E / R tables and one day of each controller.

import csv
import math
import os
import time

import numpy as np
import pandas as pd
import highspy

from synth_data import PARAMS as DATA, make_all, make_requests


# ==============================================================================================================
# 1 PARAMETERS
# ==============================================================================================================


HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")

# ---------------------------------------------------------------- from the data (synth_data.PARAMS)
DAY_MINUTES = DATA["day_length_min"]                    # 07:00 to 19:00 = 720 min
SPEED_KM_PER_MIN = DATA["cruise_speed_kmh"] / 60.0      # 240 km/h = 4 km/min
SEATS = DATA["seats"]                                   # 1: one passenger per flight (not used in the maths)
T_TAXI_MIN = DATA["t_taxi_min"]                         # taxi time each end (min)
T_VERT_MIN = DATA["t_vert_min"]                         # vertical take-off / landing time each end (min)
T_TURN_MIN = DATA["turnaround_min"]                     # turnaround (min)
P_HOVER_KW = float(DATA["hover_kw"])
P_CRUISE_KW = float(DATA["cruise_kw"])
BATTERY_KWH = float(DATA["battery_kwh"])                # capacity C
B_MIN_FRAC = DATA["min_charge_frac"]                    # floor B_min = 10% of C
P_CH_KW = float(DATA["charger_kw"])                     # charger power up to 80% (kW)
MAX_WAIT_MIN = DATA["max_wait_min"]                     # W = 15 min for every request (one service class)
WAIT_WEIGHT = DATA["wait_weight"]                       # w: cost per waiting minute
DECLINE_PENALTY = DATA["decline_penalty"]               # D: cost of declining, in waiting-min (assumption in data)
RESERVE_CRUISE_MIN = DATA["reserve_cruise_min"]         # reserve: 20 min of cruise plus reaching the alternate
P_TAIL_KW = float(DATA["charger_tail_kw"])              # charger power at 100% (kW), linear taper above 80%
TAPER_START_FRAC = DATA["taper_start_frac"]
ETA = DATA["charge_efficiency"]                         # battery kWh / grid kWh

# ---------------------------------------------------------------- model setting
SIM_EXTRA_MINUTES = 40      # keep simulating after 19:00 so late requests and flights finish


def ensure_data():
    # the CSVs come from synth_data.py; write them if any is missing
    need = ["sites.csv", "fleet.csv", "routes.csv", "requests.csv", "carbon.csv"]
    if all(os.path.exists(os.path.join(DATA_DIR, f)) for f in need):
        return
    tables = make_all(DATA)
    os.makedirs(DATA_DIR, exist_ok=True)
    for name, df in zip(need, tables):
        df.to_csv(os.path.join(DATA_DIR, name), index=False)


def read_csv(name):
    ensure_data()
    with open(os.path.join(DATA_DIR, name)) as fh:
        return list(csv.DictReader(fh))


# grid intensity (kg CO2 / kWh) for hours 07, 08, ..., 19, from data/carbon.csv
# (currently the placeholder profile written by synth_data.py; replace the file with real data)
_carbon = sorted(read_csv("carbon.csv"), key=lambda row: int(row["hour"]))
KAPPA_HOURLY = [float(row["kg_co2_per_kwh"]) for row in _carbon]
CARBON_SOURCE = _carbon[0].get("source", "unknown")


def kappa_at(minute):
    # carbon intensity (kg CO2 / kWh) at a simulation minute (0 = 07:00)
    h = int(minute // 60)
    h = max(0, min(h, len(KAPPA_HOURLY) - 1))
    return KAPPA_HOURLY[h]


def charge_rate_kw(b_kwh, P):
    # charger power (kW) drawn at battery level b: flat to 80%, then linear taper to P_tail at full
    if b_kwh <= P["taper_start_kwh"]:
        return P["P_ch"]
    return max(P["P_tail"], P["P_ch"] - P["k_taper"] * (b_kwh - P["taper_start_kwh"]))


def make_params(vertiports=None, n_aircraft=None, pads=None, stands=None, chargers=None):
    # Build the parameter dict P used by every other file.
    # vertiports: subset of site ids (for small test cases); n_aircraft: first n aircraft of the fleet.
    sites = read_csv("sites.csv")
    if vertiports is not None:
        sites = [s for name in vertiports for s in sites if s["site_id"] == name]
    names = [s["site_id"] for s in sites]
    nV = len(names)
    xy = np.array([[float(s["x_km"]), float(s["y_km"])] for s in sites])
    is_hub = [s["site_type"] == "hub" for s in sites]

    # distances d_ij (km), Euclidean
    dist = np.zeros((nV, nV))
    for i in range(nV):
        for j in range(nV):
            dist[i, j] = math.hypot(xy[i, 0] - xy[j, 0], xy[i, 1] - xy[j, 1])

    # flight time tau_ij = ceil(2 t_taxi + 2 t_vert + d_ij / v)   (min)
    # flight energy E_ij = 2 P_hover t_vert / 60 + P_cruise (d_ij / v) / 60   (kWh)
    tau = np.zeros((nV, nV), dtype=int)
    E = np.zeros((nV, nV))
    for i in range(nV):
        for j in range(nV):
            if i == j:
                continue
            cruise_min = dist[i, j] / SPEED_KM_PER_MIN
            tau[i, j] = int(math.ceil(2 * T_TAXI_MIN + 2 * T_VERT_MIN + cruise_min - 1e-9))
            E[i, j] = 2 * P_HOVER_KW * T_VERT_MIN / 60.0 + P_CRUISE_KW * cruise_min / 60.0

    # alternate alt(j) = nearest other vertiport; reserve R_j = 20 min cruise + E_{j,alt(j)}   (kWh)
    alt = []
    R = np.zeros(nV)
    for j in range(nV):
        others = [k for k in range(nV) if k != j]
        a = min(others, key=lambda k: dist[j, k])
        alt.append(a)
        R[j] = P_CRUISE_KW * RESERVE_CRUISE_MIN / 60.0 + E[j, a]

    B_min = B_MIN_FRAC * BATTERY_KWH
    # range pre-filter: drop (i, j) with E_ij + R_j + B_min > C
    pairs = []
    for i in range(nV):
        for j in range(nV):
            if i != j and E[i, j] + R[j] + B_min <= BATTERY_KWH:
                pairs.append((i, j))

    if pads is None:
        pads = [int(s["n_pads"]) for s in sites]                 # from sites.csv
    if chargers is None:
        chargers = [int(s["n_chargers"]) for s in sites]         # from sites.csv
    if stands is None:
        stands = [int(s["n_stands"]) for s in sites]             # from sites.csv (assumed values in the data)

    # fleet: start site and start charge per aircraft from fleet.csv
    fleet = read_csv("fleet.csv")
    if n_aircraft is None:
        n_aircraft = len(fleet)
    start_loc, start_battery = [], []
    for a in range(n_aircraft):
        row = fleet[a % len(fleet)]
        site = row["start_site"]
        start_loc.append(names.index(site) if site in names else 0)   # subset networks: start at the first site
        start_battery.append(float(row["start_charge"]) * float(row["battery_kwh"]))   # kWh

    P = {
        "names": names,
        "nV": nV,
        "xy": xy,
        "is_hub": is_hub,
        "dist": dist,          # km
        "tau": tau,            # min
        "E": E,                # kWh
        "alt": alt,
        "R": R,                # kWh
        "pairs": pairs,
        "pads": pads,
        "stands": stands,
        "chargers": chargers,
        "n_aircraft": n_aircraft,
        "start_loc": start_loc,
        "start_battery": start_battery,   # kWh, one per aircraft
        "C": BATTERY_KWH,      # kWh
        "B_min": B_min,        # kWh
        "P_ch": P_CH_KW,       # kW
        "P_tail": P_TAIL_KW,   # kW
        "taper_start_kwh": TAPER_START_FRAC * BATTERY_KWH,
        # taper slope k = (P_ch - P_tail) / (0.2 C)   (kW per kWh)
        "k_taper": (P_CH_KW - P_TAIL_KW) / ((1 - TAPER_START_FRAC) * BATTERY_KWH),
        "eta": ETA,
        "P_cruise": P_CRUISE_KW,
        "T_turn": T_TURN_MIN,  # min
        "day_minutes": DAY_MINUTES,
        "sim_minutes": DAY_MINUTES + SIM_EXTRA_MINUTES,
        "W": MAX_WAIT_MIN,     # min
        "w": WAIT_WEIGHT,
        "D": DECLINE_PENALTY,  # waiting-min
    }
    return P


def check_against_routes(P):
    # tau and E computed here must match data/routes.csv (same formulas, different rounding)
    worst_t, worst_e = 0, 0.0
    for row in read_csv("routes.csv"):
        if row["origin"] not in P["names"] or row["destination"] not in P["names"]:
            continue
        i, j = P["names"].index(row["origin"]), P["names"].index(row["destination"])
        worst_t = max(worst_t, abs(P["tau"][i, j] - int(row["flight_time_min"])))
        worst_e = max(worst_e, abs(P["E"][i, j] - float(row["energy_kwh"])))
    return worst_t, worst_e


def sanity_check():
    # 20 km trip: tau about 9 min, E about 22 kWh (12 hover + 10 cruise), about 5 min to recharge
    d = 20.0
    cruise_min = d / SPEED_KM_PER_MIN
    tau20 = math.ceil(2 * T_TAXI_MIN + 2 * T_VERT_MIN + cruise_min)
    hover_kwh = 2 * P_HOVER_KW * T_VERT_MIN / 60.0
    cruise_kwh = P_CRUISE_KW * cruise_min / 60.0
    E20 = hover_kwh + cruise_kwh
    charge_min = E20 / (ETA * P_CH_KW / 60.0)
    print("Sanity check, 20 km trip:")
    print("  flight time tau = %d min (expect about 9)" % tau20)
    print("  energy E = %.1f kWh = %.1f hover + %.1f cruise (expect about 22 = 12 + 10)" % (E20, hover_kwh, cruise_kwh))
    print("  recharge time at %.0f kW x eta %.2f = %.1f min (expect about 5)" % (P_CH_KW, ETA, charge_min))
    assert tau20 == 9 and abs(E20 - 22.0) < 0.01 and 4.0 < charge_min < 6.0
    print("  OK")


def print_table(title, M, names, fmt):
    print(title)
    print("%8s" % "" + "".join("%8s" % n for n in names))
    for i, n in enumerate(names):
        print("%8s" % n + "".join(fmt % M[i, j] if i != j else "%8s" % "-" for j in range(len(names))))


# ==============================================================================================================
# 2 DEMAND
# ==============================================================================================================


ACTUAL_SEED = 42                     # the seed synth_data.py used for data/requests.csv
TUNING_SEEDS = [1, 2, 3]
EVAL_SEEDS = [101, 102, 103, 104, 105, 106, 107, 108, 109, 110]


def to_request_dicts(P, rows):
    # rows: dicts with origin, destination, ready_time_min, booked_time_min, booking_type (strings ok)
    reqs = []
    for row in rows:
        if row["origin"] not in P["names"] or row["destination"] not in P["names"]:
            continue                                   # small test networks keep only their own trips
        rho = int(row["ready_time_min"])
        W = int(row.get("max_wait_min", P["W"]))
        reqs.append({
            "id": len(reqs),
            "o": P["names"].index(row["origin"]),
            "d": P["names"].index(row["destination"]),
            "rho": rho,                                # ready time (min)
            "booked": int(row["booked_time_min"]),     # minute the operator learns about it
            "booking": row["booking_type"],            # "pre" or "on_demand"
            "W": W,                                    # max wait (min)
            "w": P["w"],                               # weight per waiting minute
            "D": P["D"],                               # decline penalty (waiting-min)
            "deadline": rho + W,                       # last allowed departure minute
        })
    return reqs


def load_actual_day(P):
    return to_request_dicts(P, read_csv("requests.csv"))


def generate_requests(P, seed):
    # same generator and same sites as the data, different seed
    if seed == ACTUAL_SEED:
        return load_actual_day(P)
    sites = pd.read_csv(os.path.join(DATA_DIR, "sites.csv"))
    rng = np.random.default_rng(seed)
    df = make_requests(sites, DATA, rng)
    return to_request_dicts(P, df.to_dict("records"))


def _norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def demand_rates(P, which="all"):
    # lam[i, j, m] = expected requests per minute from i to j with ready time m (0 = 07:00), following
    # synth_data.make_requests exactly:
    #   count:  prebooked_per_aircraft * n_aircraft (fixed) + Poisson(sameday_per_aircraft * n_aircraft)
    #   time:   group 0 / 1 = Gaussian peaks, group 2 = uniform; clipped to [0, day] and rounded
    #   place:  hub trips (city uniform, hub -> city with the group's hub_to_city_share), else city-city
    # which = "all", "pre" or "sameday"
    T = P["day_minutes"]
    n_pre = DATA["prebooked_per_aircraft"] * DATA["n_aircraft"]
    n_same = DATA["sameday_per_aircraft"] * DATA["n_aircraft"]
    n_total = {"all": n_pre + n_same, "pre": n_pre, "sameday": n_same}[which]

    edges = np.append(np.arange(T + 1) - 0.5, T + 0.5)    # minute m collects t in [m - 0.5, m + 0.5)
    p_group_time = []                                     # P(group g and ready minute m)
    for g, (mu, share) in enumerate(zip(DATA["peak_times_min"], DATA["peak_share"])):
        cdf = np.array([_norm_cdf((e - mu) / DATA["peak_sd_min"]) for e in edges])
        cdf[0], cdf[-1] = 0.0, 1.0                        # clipping puts the tails on minutes 0 and T
        p_group_time.append(share * np.diff(cdf)[:T])
    p_group_time.append((1 - sum(DATA["peak_share"])) * np.diff(np.clip(edges, 0, T))[:T] / T)

    all_sites = read_csv("sites.csv")
    cities = [s["site_id"] for s in all_sites if s["site_type"] == "city"]
    nc = len(cities)
    nV = P["nV"]
    lam = np.zeros((nV, nV, T))
    for i, a in enumerate(P["names"]):
        for j, b in enumerate(P["names"]):
            if i == j:
                continue
            for g in range(3):
                if a == "HUB":
                    p_pair = DATA["hub_trip_share"] / nc * DATA["hub_to_city_share"][g]
                elif b == "HUB":
                    p_pair = DATA["hub_trip_share"] / nc * (1 - DATA["hub_to_city_share"][g])
                else:
                    p_pair = (1 - DATA["hub_trip_share"]) / (nc * (nc - 1))
                lam[i, j, :] += n_total * p_pair * p_group_time[g]
    return lam


def unbooked_share(delta_min):
    # Same-day requests are booked notice minutes ahead, notice uniform on {0, ..., 30}.
    # A request ready delta minutes from now is still unknown if its notice < delta.
    lo, hi = DATA["sameday_notice_min_min"], DATA["sameday_notice_max_min"]
    n = hi - lo + 1
    return sum(1 for k in range(lo, hi + 1) if k < delta_min) / n


def unbooked_rates(lam_sameday, now, t0, t1):
    # expected same-day requests on each (i, j) with ready time in [t0, t1) not yet known at minute now
    # (pre-booked requests are all known at 07:00, so they never count here)
    T = lam_sameday.shape[2]
    out = np.zeros(lam_sameday.shape[:2])
    for m in range(max(t0, 0), min(t1, T)):
        out += unbooked_share(m - now) * lam_sameday[:, :, m]
    return out


def direction(P, i, j):
    h_i, h_j = P["is_hub"][i], P["is_hub"][j]
    if h_i and not h_j:
        return "hub->city"
    if not h_i and h_j:
        return "city->hub"
    return "city<->city"


# ==============================================================================================================
# 3 SIMULATOR
# ==============================================================================================================


def make_aircraft(P, start_battery=None):
    fleet = []
    for a in range(P["n_aircraft"]):
        fleet.append({
            "id": a,
            "loc": P["start_loc"][a],     # vertiport index if parked, None if flying
            "dest": None,                 # destination while flying
            "orig": None,                 # origin of the current flight
            "arr_time": None,             # scheduled landing minute
            "dep_time": None,             # take-off minute of the current flight
            "battery": P["start_battery"][a] if start_battery is None else start_battery,  # kWh (from fleet.csv)
            "turn_end": 0,                # minute the turnaround ends (can depart at or after it)
            "req": None,                  # request id on board
        })
    return fleet


def run_day(P, requests, controller, start_battery=None, verbose=False, trace=False):
    # trace=True also records every aircraft every minute (for the replay visualisation)
    nV = P["nV"]
    E, R, tau, dist = P["E"], P["R"], P["tau"], P["dist"]
    B_min, C, eta = P["B_min"], P["C"], P["eta"]
    burn_per_min = P["P_cruise"] / 60.0          # kWh per minute of holding

    aircraft = make_aircraft(P, start_battery)
    reqs = sorted(requests, key=lambda r: (r["booked"], r["rho"], r["id"]))
    req_by_id = {r["id"]: r for r in reqs}
    nxt = 0
    open_reqs = {}                                # id -> request

    M = {   # metrics
        "n_req": len(reqs), "served": 0, "n_pre": sum(1 for r in reqs if r["booking"] == "pre"),
        "pre_served": 0, "od_served": 0, "wait_sum": 0.0, "S": 0.0,
        "flights": 0, "empty_flights": 0, "km": 0.0, "empty_km": 0.0,
        "grid_kwh": 0.0, "kg_co2": 0.0, "holding_min": 0, "diversions": 0,
        "landings_below_floor": 0, "min_landing_margin_kwh": float("inf"),
        "refused_battery": 0, "refused_pad": 0, "refused_turn": 0, "refused_other": 0,
    }
    served_ids, lost_ids = [], []
    log = []    # every 5 min snapshot
    frames = []  # trace: one entry per minute (see below)
    events = []  # trace: (minute, kind, aircraft, origin, destination, wait) kind = "served" / "lost"
    flights = []  # (dep_minute, aircraft, orig, dest, request id or None)
    refusals = []  # departures refused for battery: (minute, aircraft, orig, dest, rid, battery kWh, needed kWh)

    for minute in range(P["sim_minutes"]):
        # ---------------------------------------------------------- 1 NEW REQUESTS
        while nxt < len(reqs) and reqs[nxt]["booked"] <= minute:
            open_reqs[reqs[nxt]["id"]] = reqs[nxt]
            nxt += 1

        pad_ops = [0] * nV
        parked = [0] * nV
        for a in aircraft:
            if a["loc"] is not None:
                parked[a["loc"]] += 1

        # ---------------------------------------------------------- 2 ARRIVALS
        due = [a for a in aircraft if a["loc"] is None and a["arr_time"] <= minute]
        due.sort(key=lambda a: (a["arr_time"] >= minute, a["arr_time"]))   # holding ones first
        for a in due:
            v = a["dest"]
            if pad_ops[v] < P["pads"][v] and parked[v] < P["stands"][v]:
                a["loc"], a["dest"], a["arr_time"], a["req"] = v, None, None, None
                a["turn_end"] = minute + P["T_turn"]
                pad_ops[v] += 1
                parked[v] += 1
                margin = a["battery"] - B_min
                M["min_landing_margin_kwh"] = min(M["min_landing_margin_kwh"], margin)
                if margin < -1e-6:
                    M["landings_below_floor"] += 1
                continue
            # cannot land: hold, or divert if the battery is getting low
            free = [k for k in range(nV) if k != v and parked[k] < P["stands"][k]]
            if free:
                k = min(free, key=lambda k: dist[v, k])
                if a["battery"] - burn_per_min < B_min + E[v, k]:
                    a["battery"] -= E[v, k]
                    a["orig"], a["dest"], a["arr_time"] = v, k, minute + tau[v, k]
                    a["dep_time"] = minute
                    M["diversions"] += 1
                    M["km"] += dist[v, k]
                    M["empty_km"] += dist[v, k]
                    continue
            a["battery"] -= burn_per_min
            M["holding_min"] += 1

        # ---------------------------------------------------------- 3 CONTROLLER
        deps, plug = controller.step(minute, aircraft, open_reqs)

        # ---------------------------------------------------------- 4 DEPARTURES
        departed = set()
        for (aid, dest, rid) in deps:
            a = aircraft[aid]
            if a["loc"] is None or aid in departed or dest == a["loc"]:
                M["refused_other"] += 1
                continue
            v = a["loc"]
            if minute < a["turn_end"]:
                M["refused_turn"] += 1
                continue
            if pad_ops[v] >= P["pads"][v]:
                M["refused_pad"] += 1
                continue
            if a["battery"] - E[v, dest] < B_min + R[dest] - 1e-6:   # independent safety check
                M["refused_battery"] += 1
                refusals.append((minute, aid, v, dest, rid, a["battery"], E[v, dest] + B_min + R[dest]))
                continue
            if rid is not None:
                r = open_reqs.get(rid)
                if r is None or r["o"] != v or r["d"] != dest or minute < r["rho"]:
                    M["refused_other"] += 1
                    continue
            # take off
            pad_ops[v] += 1
            parked[v] -= 1
            departed.add(aid)
            a["battery"] -= E[v, dest]
            a["orig"], a["dest"], a["loc"] = v, dest, None
            a["arr_time"] = minute + tau[v, dest]
            a["dep_time"] = minute
            a["req"] = rid
            M["flights"] += 1
            M["km"] += dist[v, dest]
            flights.append((minute, aid, v, dest, rid))
            if rid is None:
                M["empty_flights"] += 1
                M["empty_km"] += dist[v, dest]
            else:
                r = open_reqs.pop(rid)
                wait = minute - r["rho"]
                M["served"] += 1
                M["wait_sum"] += wait
                events.append((minute, "served", aid, v, dest, wait))
                M["S"] += r["w"] * wait
                if r["booking"] == "pre":
                    M["pre_served"] += 1
                else:
                    M["od_served"] += 1
                served_ids.append(rid)

        # ---------------------------------------------------------- 5 CHARGING
        used = [0] * nV
        plugged_now = set()
        for aid in plug:
            a = aircraft[aid]
            if aid in plugged_now or a["loc"] is None:
                continue
            v = a["loc"]
            if used[v] >= P["chargers"][v]:
                continue
            used[v] += 1
            plugged_now.add(aid)
            add = min(eta * charge_rate_kw(a["battery"], P) / 60.0, C - a["battery"])   # kWh into battery
            add = max(add, 0.0)
            a["battery"] += add
            grid = add / eta                                                             # kWh from grid
            M["grid_kwh"] += grid
            M["kg_co2"] += kappa_at(minute) * grid

        # ---------------------------------------------------------- 6 EXPIRE
        for rid in [rid for rid, r in open_reqs.items() if r["deadline"] <= minute]:
            r = open_reqs.pop(rid)
            M["S"] += r["D"]
            lost_ids.append(rid)
            events.append((minute, "lost", -1, r["o"], r["d"], r["W"]))

        # ---------------------------------------------------------- trace (replay)
        if trace:
            # aircraft state: [status, site, orig, dest, progress 0..1, battery kWh, carrying 0/1]
            # status 0 parked, 1 charging, 2 turnaround, 3 flying, 4 holding
            ac_state = []
            for a in aircraft:
                if a["loc"] is not None:
                    st = 1 if a["id"] in plugged_now else (2 if minute < a["turn_end"] else 0)
                    ac_state.append([st, a["loc"], -1, -1, 0.0, round(a["battery"], 1), 0])
                else:
                    span = max(a["arr_time"] - a["dep_time"], 1)
                    prog = min(1.0, (minute + 1 - a["dep_time"]) / span)     # end of this minute
                    st = 4 if minute + 1 > a["arr_time"] else 3
                    ac_state.append([st, -1, a["orig"], a["dest"], round(prog, 3), round(a["battery"], 1),
                                     0 if a["req"] is None else 1])
            frames.append({
                "ac": ac_state,
                "queue": [sum(1 for r in open_reqs.values() if r["o"] == v and r["rho"] <= minute) for v in range(nV)],
                "ahead": sum(1 for r in open_reqs.values() if r["rho"] > minute),
                "served": M["served"], "lost": len(lost_ids),
                "kg_co2": round(M["kg_co2"], 2), "grid_kwh": round(M["grid_kwh"], 1),
                "S": round(M["S"], 1),          # service cost so far: sum w * wait + D * missed (waiting-min)
            })

        # ---------------------------------------------------------- log every 5 min
        if minute % 5 == 0:
            snap = {"minute": minute,
                    "parked": [sum(1 for a in aircraft if a["loc"] == v) for v in range(nV)],
                    "queue": [sum(1 for r in open_reqs.values() if r["o"] == v and r["rho"] <= minute)
                              for v in range(nV)],                      # ready and waiting
                    "booked_ahead": sum(1 for r in open_reqs.values() if r["rho"] > minute),
                    "mean_battery": float(np.mean([a["battery"] for a in aircraft])),
                    "airborne": sum(1 for a in aircraft if a["loc"] is None),
                    "charging": len(plugged_now)}
            log.append(snap)
            if verbose and minute % 60 == 0:
                print("  %02d:00 parked %s queue %s airborne %d mean battery %.0f kWh" % (
                    7 + minute // 60, snap["parked"], snap["queue"], snap["airborne"], snap["mean_battery"]))

    # requests never seen as open (should not happen) are lost too
    lost_ids += [r["id"] for r in reqs[nxt:]]
    M["S"] += sum(req_by_id[i]["D"] for i in [r["id"] for r in reqs[nxt:]])

    # ---------------------------------------------------------- summary metrics
    n = max(M["n_req"], 1)
    M["served_pct"] = 100.0 * M["served"] / n
    M["pre_served_pct"] = 100.0 * M["pre_served"] / max(M["n_pre"], 1)
    M["od_served_pct"] = 100.0 * M["od_served"] / max(M["n_req"] - M["n_pre"], 1)
    M["avg_wait_min"] = M["wait_sum"] / max(M["served"], 1)
    M["empty_km_share"] = M["empty_km"] / max(M["km"], 1e-9)
    M["grid_kwh_per_pax"] = M["grid_kwh"] / max(M["served"], 1)
    M["kg_co2_per_pax"] = M["kg_co2"] / max(M["served"], 1)
    M["kg_co2_per_kwh"] = M["kg_co2"] / max(M["grid_kwh"], 1e-9)
    M["end_battery_mean_kwh"] = float(np.mean([a["battery"] for a in aircraft]))
    if M["min_landing_margin_kwh"] == float("inf"):
        M["min_landing_margin_kwh"] = float("nan")
    # energy-neutral carbon: charge back to the start level at the day's mean intensity
    start_total = sum(a_start for a_start in P["start_battery"]) if start_battery is None else start_battery * P["n_aircraft"]
    deficit = max(0.0, start_total - sum(a["battery"] for a in aircraft))
    M["kg_co2_adj"] = M["kg_co2"] + deficit / eta * float(np.mean([kappa_at(m) for m in range(P["day_minutes"])]))
    M["kg_co2_adj_per_pax"] = M["kg_co2_adj"] / max(M["served"], 1)
    if hasattr(controller, "stats"):
        M.update(controller.stats())
    return M, {"log": log, "flights": flights, "served_ids": served_ids, "lost_ids": lost_ids,
                "refusals": refusals, "frames": frames, "events": events}


def print_metrics(M, title=""):
    print("%s served %d/%d (%.1f%%), pre-booked %.1f%%, on-demand %.1f%%, avg wait %.1f min, S %.0f, empty flights %d (%.0f%% of km), "
          "grid %.0f kWh, %.1f kg CO2 (%.2f kg/pax, %.3f kg/kWh), holding %d min, diversions %d, "
          "min landing margin %.1f kWh, refused batt/pad/turn/other %d/%d/%d/%d, end battery %.0f kWh" % (
              title, M["served"], M["n_req"], M["served_pct"], M["pre_served_pct"], M["od_served_pct"],
              M["avg_wait_min"], M["S"],
              M["empty_flights"], 100 * M["empty_km_share"], M["grid_kwh"], M["kg_co2"], M["kg_co2_per_pax"],
              M["kg_co2_per_kwh"], M["holding_min"], M["diversions"], M["min_landing_margin_kwh"],
              M["refused_battery"], M["refused_pad"], M["refused_turn"], M["refused_other"],
              M["end_battery_mean_kwh"]))


# ==============================================================================================================
# 4 GREEDY
# ==============================================================================================================
class Greedy:
    def __init__(self, P):
        self.P = P

    def step(self, minute, aircraft, open_reqs):
        P = self.P
        reqs = sorted([r for r in open_reqs.values() if r["rho"] <= minute], key=lambda r: (r["rho"], r["id"]))
        used = set()
        deps = []
        for r in reqs:
            o, d = r["o"], r["d"]
            need = P["E"][o, d] + P["B_min"] + P["R"][d]      # kWh needed to take off safely
            cands = [a for a in aircraft
                     if a["loc"] == o and a["id"] not in used
                     and minute >= a["turn_end"] and a["battery"] >= need - 1e-6]
            if not cands:
                continue
            a = max(cands, key=lambda a: a["battery"])
            used.add(a["id"])
            deps.append((a["id"], d, r["id"]))
        idle = [a for a in aircraft if a["loc"] is not None and a["id"] not in used]
        idle.sort(key=lambda a: a["battery"])
        plug = [a["id"] for a in idle]
        return deps, plug


# ==============================================================================================================
# 5 CENTRAL MILP
# ==============================================================================================================


INF = highspy.kHighsInf

SLACK_PENALTY = 40.0                 # waiting-min per unit of stand / pad slack
D_BAR = DECLINE_PENALTY              # decline penalty of one (not yet booked) request = 60 waiting-min
TIE_BREAK_PER_KWH = 0.01             # tiny cost per kWh charged (and 2x value per kWh left at the end),
                                     # so mu = 0 is still well posed (no free empty flights, still charges)

DEFAULT_CFG = {
    "dt": 5,             # planning slot (min)
    "H": 50,             # horizon (min)
    "replan": 5,         # re-plan every (min); actions of the first replan minutes are carried out
    "objective": "weighted",   # "weighted": min S + mu * CO2 in one solve
                               # "two_step": min S -> S*, then min CO2 subject to S <= S* + eps (the PDF's version)
    "mu": 2.0,           # weighted only: waiting-min per kg CO2
    "eps": 10.0,         # two_step only: service slack per plan (waiting-min) allowed to save carbon
    "gamma": 0.5,        # weight on expected (not yet booked) demand
    "use_expected": True,
    "h_binary": True,    # charger use h binary (literal) or continuous in [0, 1]
    "time_limit": 3.0,   # s per solve
    "mip_gap": 0.02,
    "threads": 1,
}


# ====================================================================== tiny sparse model builder
def new_model():
    return {"cost": [], "lb": [], "ub": [], "is_int": [], "vname": [],
            "start": [0], "index": [], "value": [], "rlb": [], "rub": [], "rname": []}


def add_var(m, name, cost, lb, ub, is_int=False):
    m["cost"].append(cost)
    m["lb"].append(lb)
    m["ub"].append(ub)
    m["is_int"].append(is_int)
    m["vname"].append(name)
    return len(m["cost"]) - 1


def add_row(m, name, idx, val, lb, ub):
    # merge repeated columns so HiGHS gets a clean row
    coef = {}
    for i, v in zip(idx, val):
        coef[i] = coef.get(i, 0.0) + v
    for i, v in coef.items():
        if v != 0.0:
            m["index"].append(i)
            m["value"].append(v)
    m["start"].append(len(m["index"]))
    m["rlb"].append(lb)
    m["rub"].append(ub)
    m["rname"].append(name)


def solve_model(m, cfg, start=None):
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("time_limit", float(cfg["time_limit"]))
    h.setOptionValue("mip_rel_gap", float(cfg["mip_gap"]))
    h.setOptionValue("threads", int(cfg["threads"]))
    h.setOptionValue("random_seed", 0)
    n, nr = len(m["cost"]), len(m["rlb"])
    lp = highspy.HighsLp()
    lp.num_col_ = n
    lp.num_row_ = nr
    lp.col_cost_ = np.array(m["cost"], dtype=float)
    lp.col_lower_ = np.array(m["lb"], dtype=float)
    lp.col_upper_ = np.array(m["ub"], dtype=float)
    lp.row_lower_ = np.array(m["rlb"], dtype=float)
    lp.row_upper_ = np.array(m["rub"], dtype=float)
    lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
    lp.a_matrix_.start_ = np.array(m["start"], dtype=np.int32)
    lp.a_matrix_.index_ = np.array(m["index"], dtype=np.int32)
    lp.a_matrix_.value_ = np.array(m["value"], dtype=float)
    lp.a_matrix_.num_col_ = n
    lp.a_matrix_.num_row_ = nr
    lp.integrality_ = [highspy.HighsVarType.kInteger if k else highspy.HighsVarType.kContinuous for k in m["is_int"]]
    h.passModel(lp)
    if start is not None:
        s = highspy.HighsSolution()
        s.col_value = list(start)
        s.value_valid = True
        h.setSolution(s)
    t0 = time.time()
    h.run()
    wall = time.time() - t0
    info = h.getInfo()
    status = h.modelStatusToString(h.getModelStatus())
    has_sol = info.primal_solution_status == 2
    out = {"status": status, "has_sol": has_sol, "time": wall,
           "obj": info.objective_function_value if has_sol else None,
           "gap": info.mip_gap if has_sol else None,
           "dual_bound": info.mip_dual_bound if any(m["is_int"]) else (info.objective_function_value if has_sol else None),
           "x": np.array(h.getSolution().col_value) if has_sol else None,
           "n_var": n, "n_int": int(sum(m["is_int"])), "n_row": nr}
    return out


# ====================================================================== the MILP
def build_model(P, now, aircraft, open_reqs, cfg, lam=None):
    # now: current minute; aircraft: simulator aircraft dicts; open_reqs: dict id -> request
    dt = cfg["dt"]
    nT = cfg["H"] // dt
    nV, nA = P["nV"], len(aircraft)
    E, R, tau = P["E"], P["R"], P["tau"]
    B_min, C, eta = P["B_min"], P["C"], P["eta"]
    pairs = P["pairs"]
    slot_min = [now + t * dt for t in range(nT + 1)]                       # minute each slot starts
    tau_s = {(i, j): int(math.ceil(tau[i, j] / dt)) for (i, j) in pairs}   # flight time in slots, rounded up
    n_turn = int(math.ceil(P["T_turn"] / dt))                              # turnaround in slots, rounded up
    kappa_mean = float(np.mean([kappa_at(mm) for mm in range(P["day_minutes"])]))
    # known requests (pre-booked and same-day already booked) whose ready time falls inside the horizon;
    # later ones are left for a later plan
    reqs = sorted([r for r in open_reqs.values() if r["rho"] < slot_min[nT]], key=lambda r: r["id"])

    m = new_model()

    # ------------------------------------------------------------------ C14 commitments (initial state)
    # parked aircraft: g0 = 1 at its vertiport; in turnaround: cannot leave before turn_end
    # flying aircraft: fixed arrival at its destination in slot ta (constant term in C4 and C11)
    g0 = [[0] * nV for _ in range(nA)]
    arr_const = {}                   # (a, v, t) -> 1 for committed landings
    first_dep = [0] * nA             # first slot in which aircraft a may take off
    b_lb = [0.0] * nA                # battery lower bound: min(B_min, current battery)
    for a, ac in enumerate(aircraft):
        b_lb[a] = min(B_min, ac["battery"])
        if ac["loc"] is not None:
            g0[a][ac["loc"]] = 1
            first_dep[a] = max(0, int(math.ceil((ac["turn_end"] - now) / dt)))    # C14 turnaround in progress
        else:
            ta = max(1, int(math.ceil((ac["arr_time"] - now) / dt)))              # C14 fixed arrival slot
            if ta < nT:
                arr_const[(a, ac["dest"], ta)] = 1
            first_dep[a] = ta + n_turn                                            # (C5 would force this anyway)

    # ------------------------------------------------------------------ variables
    F = {}       # F[a,i,j,t] binary: any flight i -> j starting slot t (with or without passengers)
    for a in range(nA):
        for t in range(first_dep[a], nT):
            for (i, j) in pairs:
                F[(a, i, j, t)] = add_var(m, "F", 0.0, 0.0, 1.0, True)
    X = {}       # x[a,r,t] binary: aircraft a takes request r leaving in slot t
    x_on = {}    # (a,i,j,t) -> list of x columns riding on that flight
    Z = {}       # z[r] binary: request r declined
    for r in reqs:
        for a in range(nA):
            for t in range(nT):
                # C2 waiting window: x exists only if rho_r <= departure <= rho_r + W_r,
                # with the departure at the start of slot t (a booked request cannot leave before it is ready)
                dep_min = slot_min[t]
                if dep_min < r["rho"] or dep_min > r["deadline"]:
                    continue
                key = (a, r["o"], r["d"], t)
                if key not in F:
                    continue
                X[(a, r["id"], t)] = add_var(m, "x", r["w"] * (dep_min - r["rho"]), 0.0, 1.0, True)
                x_on.setdefault(key, []).append(X[(a, r["id"], t)])
        Z[r["id"]] = add_var(m, "z", r["D"], 0.0, 1.0, True)
    G = {}       # g[a,v,t] in [0,1]: parked at v during slot t (integral once F is)
    Hc = {}      # h[a,v,t]: plugged in at v during slot t
    for a in range(nA):
        for v in range(nV):
            for t in range(nT):
                G[(a, v, t)] = add_var(m, "g", 0.0, 0.0, 1.0, False)
                Hc[(a, v, t)] = add_var(m, "h", 0.0, 0.0, 1.0, cfg["h_binary"])
    Bv = {}      # b[a,t] kWh: battery at start of slot t (t = 0 .. nT)
    Cv = {}      # c[a,t] kWh: energy into the battery during slot t
    for a, ac in enumerate(aircraft):
        b_now = min(ac["battery"], C)
        for t in range(nT + 1):
            # C9 battery limits B_min <= b <= C (lower bound relaxed to current level if already low)
            if t == 0:
                Bv[(a, t)] = add_var(m, "b", 0.0, b_now, b_now)
            elif t == nT:
                # terminal battery value: stops "never charge"
                Bv[(a, t)] = add_var(m, "b", -(cfg["mu"] * kappa_mean + 2 * TIE_BREAK_PER_KWH) / eta, b_lb[a], C)
            else:
                Bv[(a, t)] = add_var(m, "b", 0.0, b_lb[a], C)
        for t in range(nT):
            Cv[(a, t)] = add_var(m, "c", (cfg["mu"] * kappa_at(slot_min[t]) + TIE_BREAK_PER_KWH) / eta, 0.0, INF)
    Ev = {}      # e[i,j,t] >= 0: expected (not yet booked) requests carried on (i,j) in slot t >= 1
    if cfg["use_expected"] and lam is not None and cfg["gamma"] > 0:
        for (i, j) in pairs:
            for t in range(1, nT):
                Ev[(i, j, t)] = add_var(m, "e", -cfg["gamma"] * D_BAR, 0.0, INF)
    SS = {}      # stand slack, SP pad slack (soft, keep the model always feasible)
    SP = {}
    for v in range(nV):
        for t in range(nT):
            SS[(v, t)] = add_var(m, "s_stand", SLACK_PENALTY, 0.0, INF)
            SP[(v, t)] = add_var(m, "s_pad", SLACK_PENALTY, 0.0, INF)

    # index flights for quick lookup of dep / arr / per-slot flights
    dep_cols = {}    # (a,v,t) -> F columns leaving v in slot t
    arr_cols = {}    # (a,v,t) -> F columns landing at v in slot t
    fly_cols = {}    # (a,t) -> [(col, i, j)]
    for (a, i, j, t), col in F.items():
        dep_cols.setdefault((a, i, t), []).append(col)
        ta = t + tau_s[(i, j)]
        if ta < nT:
            arr_cols.setdefault((a, j, ta), []).append(col)
        fly_cols.setdefault((a, t), []).append((col, i, j))

    # ------------------------------------------------------------------ constraints
    # C1 serve or decline: sum_{a,t} x[a,r,t] + z[r] = 1
    for r in reqs:
        cols = [X[k] for k in X if k[1] == r["id"]] + [Z[r["id"]]]
        add_row(m, "C1", cols, [1.0] * len(cols), 1.0, 1.0)

    # C2 waiting window: enforced above by only creating x inside [rho_r, rho_r + W_r]

    # C3 one request per flight: sum_{r on (i,j)} x[a,r,t] <= F[a,i,j,t]
    for key, xs in x_on.items():
        add_row(m, "C3", xs + [F[key]], [1.0] * len(xs) + [-1.0], -INF, 0.0)

    # C4 aircraft movement: g[a,v,t] = g[a,v,t-1] + arr[a,v,t] - dep[a,v,t]   (g[a,v,-1] = g0)
    for a in range(nA):
        for v in range(nV):
            for t in range(nT):
                idx, val = [G[(a, v, t)]], [1.0]
                if t > 0:
                    idx.append(G[(a, v, t - 1)])
                    val.append(-1.0)
                for col in arr_cols.get((a, v, t), []):
                    idx.append(col)
                    val.append(-1.0)
                for col in dep_cols.get((a, v, t), []):
                    idx.append(col)
                    val.append(1.0)
                rhs = arr_const.get((a, v, t), 0) + (g0[a][v] if t == 0 else 0)
                add_row(m, "C4", idx, val, rhs, rhs)

    # C5 turnaround: dep[a,v,t] <= g[a,v,t-s] for s = 1 .. T_turn (in slots)
    for (a, v, t), cols in dep_cols.items():
        for s in range(1, n_turn + 1):
            if t - s >= 0:
                add_row(m, "C5", cols + [G[(a, v, t - s)]], [1.0] * len(cols) + [-1.0], -INF, 0.0)
            else:
                add_row(m, "C5", cols, [1.0] * len(cols), -INF, float(g0[a][v]))   # before horizon: g = g0

    # C6 battery balance: b[a,t+1] = b[a,t] + c[a,t] - sum_{i,j} E_ij f[a,i,j,t]
    for a in range(nA):
        for t in range(nT):
            idx = [Bv[(a, t + 1)], Bv[(a, t)], Cv[(a, t)]]
            val = [1.0, -1.0, -1.0]
            for col, i, j in fly_cols.get((a, t), []):
                idx.append(col)
                val.append(E[i, j])
            add_row(m, "C6", idx, val, 0.0, 0.0)

    # C7 charging speed:
    #   c[a,t] <= eta P_ch dt/60 * sum_v h[a,v,t]
    #   c[a,t] <= eta dt/60 * (P_ch - k (b[a,t] - 0.8 C))      (only bites above 80%)
    cap = P["eta"] * P["P_ch"] * dt / 60.0
    tap = P["eta"] * dt / 60.0
    for a in range(nA):
        for t in range(nT):
            idx = [Cv[(a, t)]] + [Hc[(a, v, t)] for v in range(nV)]
            add_row(m, "C7", idx, [1.0] + [-cap] * nV, -INF, 0.0)
            add_row(m, "C7", [Cv[(a, t)], Bv[(a, t)]], [1.0, tap * P["k_taper"]],
                    -INF, tap * (P["P_ch"] + P["k_taper"] * P["taper_start_kwh"]))

    # C8 charge only when parked: h[a,v,t] <= g[a,v,t]
    for a in range(nA):
        for v in range(nV):
            for t in range(nT):
                add_row(m, "C8", [Hc[(a, v, t)], G[(a, v, t)]], [1.0, -1.0], -INF, 0.0)

    # C9 battery limits: variable bounds on b (see above)

    # C10 safety reserve: b[a,t] - sum_{i,j} (E_ij + R_j) f[a,i,j,t] >= B_min  when a flight starts.
    # Written as b[a,t] - sum (E_ij + R_j + B_min) f[a,i,j,t] >= 0 so it is slack when no flight starts
    # (at most one flight per aircraft per slot, so the two forms agree whenever a flight starts).
    for (a, t), lst in fly_cols.items():
        idx = [Bv[(a, t)]] + [col for col, i, j in lst]
        val = [1.0] + [-(E[i, j] + R[j] + B_min) for col, i, j in lst]
        add_row(m, "C10", idx, val, 0.0, INF)

    # C11 pads: sum_a (dep[a,v,t] + arr[a,v,t]) <= Pads_v * dt  (committed landings moved to the RHS, soft)
    for v in range(nV):
        for t in range(nT):
            idx = []
            forced = 0
            for a in range(nA):
                idx += dep_cols.get((a, v, t), []) + arr_cols.get((a, v, t), [])
                forced += arr_const.get((a, v, t), 0)
            idx.append(SP[(v, t)])
            add_row(m, "C11", idx, [1.0] * (len(idx) - 1) + [-1.0], -INF, P["pads"][v] * dt - forced)

    # C12 stands: sum_a g[a,v,t] <= Stands_v   (soft: arrivals already in the air cannot be stopped)
    # With dt > 1 a flight counted as landing in slot t+1 really touches down during slot t (flight times
    # are rounded up to slots), so it already needs its stand in slot t:
    #   sum_a (g[a,v,t] + arr[a,v,t+1]) <= Stands_v
    # Without this the plan can free a stand "later in the same slot" and the arriving aircraft holds.
    for v in range(nV):
        for t in range(nT):
            idx = [G[(a, v, t)] for a in range(nA)] + [SS[(v, t)]]
            val = [1.0] * nA + [-1.0]
            rhs = float(P["stands"][v])
            if dt > 1 and t + 1 < nT:
                for a in range(nA):
                    for col in arr_cols.get((a, v, t + 1), []):
                        idx.append(col)
                        val.append(1.0)
                    rhs -= arr_const.get((a, v, t + 1), 0)
            add_row(m, "C12", idx, val, -INF, rhs)

    # C13 chargers: sum_a h[a,v,t] <= Chargers_v
    for v in range(nV):
        for t in range(nT):
            idx = [Hc[(a, v, t)] for a in range(nA)]
            add_row(m, "C13", idx, [1.0] * nA, -INF, float(P["chargers"][v]))

    # Expected demand (section 8):
    #   e[i,j,t] + sum x on (i,j,t) <= sum_a F[a,i,j,t]                  a planned flight can carry it
    #   sum_{t' <= t} e[i,j,t'] <= expected requests ready in [now, now + t dt)   only as many as built up so far
    #                              that are not booked yet (same-day only; the pre-booked schedule is known)
    if Ev:
        built = [None] + [unbooked_rates(lam, now, now, slot_min[t]) for t in range(1, nT)]
        for (i, j) in pairs:
            for t in range(1, nT):
                idx, val = [Ev[(i, j, t)]], [1.0]
                for a in range(nA):
                    key = (a, i, j, t)
                    if key in F:
                        idx += x_on.get(key, [])
                        val += [1.0] * len(x_on.get(key, []))
                        idx.append(F[key])
                        val.append(-1.0)
                add_row(m, "EXP1", idx, val, -INF, 0.0)
                built_up = float(built[t][i, j])
                cols = [Ev[(i, j, tt)] for tt in range(1, t + 1)]
                add_row(m, "EXP2", cols, [1.0] * len(cols), -INF, built_up)

    # do-nothing start: decline all, everyone stays parked, no charging (always feasible)
    start = [0.0] * len(m["cost"])
    for r in reqs:
        start[Z[r["id"]]] = 1.0
    for a, ac in enumerate(aircraft):
        for t in range(nT + 1):
            start[Bv[(a, t)]] = min(ac["battery"], C)
        for v in range(nV):
            here = g0[a][v]
            for t in range(nT):
                here += arr_const.get((a, v, t), 0)
                start[G[(a, v, t)]] = here
    for v in range(nV):
        for t in range(nT):
            soon = sum(arr_const.get((a, v, t + 1), 0) for a in range(nA)) if (dt > 1 and t + 1 < nT) else 0
            start[SS[(v, t)]] = max(0.0, sum(start[G[(a, v, t)]] for a in range(nA)) + soon - P["stands"][v])
            forced = sum(arr_const.get((a, v, t), 0) for a in range(nA))
            start[SP[(v, t)]] = max(0.0, forced - P["pads"][v] * dt)

    # The objective split into its parts (used by the two-step version):
    #   cost_S   service cost S: w * wait on x, D on z, - gamma * D_bar on e, slack penalties (waiting-min)
    #   cost_K   carbon: kappa_t / eta on c, - kappa_mean / eta on the battery left at the end (kg CO2)
    #   cost_tie tiny tie-break on charging (see TIE_BREAK_PER_KWH)
    # The weighted objective built above is exactly cost_S + mu * cost_K + cost_tie.
    n = len(m["cost"])
    cost_S, cost_K, cost_tie = np.zeros(n), np.zeros(n), np.zeros(n)
    for group in [X, Z, Ev, SS, SP]:
        for col in group.values():
            cost_S[col] = m["cost"][col]
    for (a, t), col in Cv.items():
        cost_K[col] = kappa_at(slot_min[t]) / eta
        cost_tie[col] = TIE_BREAK_PER_KWH / eta
    for a in range(nA):
        cost_K[Bv[(a, nT)]] = -kappa_mean / eta
        cost_tie[Bv[(a, nT)]] = -2 * TIE_BREAK_PER_KWH / eta

    idx = {"F": F, "X": X, "Z": Z, "G": G, "H": Hc, "B": Bv, "C": Cv, "E": Ev, "SS": SS, "SP": SP,
           "nT": nT, "slot_min": slot_min, "tau_s": tau_s, "n_turn": n_turn, "g0": g0,
           "arr_const": arr_const, "first_dep": first_dep, "b_lb": b_lb,
           "cost_S": cost_S, "cost_K": cost_K, "cost_tie": cost_tie}
    return m, idx, start


def decode(idx, sol):
    # turn the solver vector into readable plan dicts
    val = lambda col: float(sol[col])
    plan = {
        "F": {k: 1 for k, col in idx["F"].items() if val(col) > 0.5},
        "x": {k: 1 for k, col in idx["X"].items() if val(col) > 0.5},
        "z": {k: 1 for k, col in idx["Z"].items() if val(col) > 0.5},
        "g": {k: val(col) for k, col in idx["G"].items()},
        "h": {k: val(col) for k, col in idx["H"].items()},
        "b": {k: val(col) for k, col in idx["B"].items()},
        "c": {k: val(col) for k, col in idx["C"].items()},
        "e": {k: val(col) for k, col in idx["E"].items()},
        "s_stand": {k: val(col) for k, col in idx["SS"].items()},
        "s_pad": {k: val(col) for k, col in idx["SP"].items()},
    }
    return plan


def solve_two_step(m, idx, start, cfg):
    # Two-step objective from the formulation, solved in every plan:
    #   step 1: minimise S                                   -> best service S* (the incumbent's S)
    #   step 2: minimise carbon  subject to  S <= S* + eps   (warm-started from step 1, which is feasible)
    cost_S, cost_K, cost_tie = idx["cost_S"], idx["cost_K"], idx["cost_tie"]
    # step 1: service only (the tiny tie-break keeps charging and empty flights from being arbitrary)
    m["cost"] = list(cost_S + cost_tie)
    r1 = solve_model(m, cfg, start)
    if not r1["has_sol"]:
        r1["S_star"] = None
        r1["time_step1"], r1["time_step2"] = r1["time"], 0.0
        return r1
    S_star = float(np.sum(cost_S * np.asarray(r1["x"])))    # element-wise (avoids a BLAS matmul quirk on macOS)
    # step 2: carbon, keeping service within eps of the best found
    cols = [int(k) for k in np.nonzero(cost_S)[0]]
    add_row(m, "TWO_STEP", cols, [float(cost_S[k]) for k in cols], -INF, S_star + cfg["eps"])
    m["cost"] = list(cost_K + 0.01 * cost_tie)
    r2 = solve_model(m, cfg, list(r1["x"]))
    if not r2["has_sol"]:
        r1["S_star"] = S_star
        r1["time_step1"], r1["time_step2"] = r1["time"], r2["time"]
        r1["time"] = r1["time"] + r2["time"]
        return r1                                    # keep the step-1 plan
    r2["S_star"] = S_star
    r2["time_step1"], r2["time_step2"] = r1["time"], r2["time"]
    r2["time"] = r1["time"] + r2["time"]
    r2["status"] = r1["status"] + " / " + r2["status"]
    r2["gap"] = max(r1["gap"] or 0.0, r2["gap"] or 0.0)
    return r2


def solve_plan(P, now, aircraft, open_reqs, cfg, lam=None):
    t0 = time.time()
    m, idx, start = build_model(P, now, aircraft, open_reqs, cfg, lam)
    build_s = time.time() - t0
    if cfg.get("objective", "weighted") == "two_step":
        res = solve_two_step(m, idx, start, cfg)
    else:
        res = solve_model(m, cfg, start)
    res["build_time"] = build_s
    res["plan"] = decode(idx, res["x"]) if res["has_sol"] else None
    res["idx"] = idx
    res["rows_by_id"] = {}
    for name in m["rname"]:
        res["rows_by_id"][name] = res["rows_by_id"].get(name, 0) + 1
    return res


# ====================================================================== rolling-horizon controller
class Central:
    def __init__(self, P, cfg=None, verbose=False):
        self.P = P
        self.cfg = dict(DEFAULT_CFG)
        if cfg:
            self.cfg.update(cfg)
        self.lam = demand_rates(P, "sameday") if self.cfg["use_expected"] else None   # same-day rate only
        self.greedy = Greedy(P)
        self.verbose = verbose
        self.pending = []          # planned departures: dicts aid, dest, rid, not_before, expected_only
        self.charge_left = {}      # aid -> kWh still to put in this re-plan period (planned c)
        self.plug_slots = {}       # aid -> list of (from_minute, to_minute) with h = 1
        self.fallback_until = -1   # use greedy until this minute if the solver gave no solution
        self.log = []              # one entry per solve

    def plan(self, minute, aircraft, open_reqs):
        cfg, P = self.cfg, self.P
        res = solve_plan(P, minute, aircraft, open_reqs, cfg, self.lam)
        entry = {"minute": minute, "status": res["status"], "has_sol": res["has_sol"], "time": res["time"],
                 "build_time": res["build_time"], "gap": res["gap"], "n_var": res["n_var"], "n_int": res["n_int"],
                 "n_row": res["n_row"], "n_open": len(open_reqs),
                 "time_step1": res.get("time_step1", res["time"]), "time_step2": res.get("time_step2", 0.0)}
        self.log.append(entry)
        self.pending = []
        self.charge_left = {}
        self.plug_slots = {}
        if not res["has_sol"]:
            # no solution within the time limit: fall back to greedy until the next re-plan, log it
            self.fallback_until = minute + cfg["replan"]
            if self.verbose:
                print("  minute %d: solver %s, falling back to greedy" % (minute, res["status"]))
            return
        plan, idx = res["plan"], res["idx"]
        dt = cfg["dt"]
        n_exec = max(1, cfg["replan"] // dt)        # slots carried out before the next re-plan
        slot_min = idx["slot_min"]
        # departures
        for t in range(n_exec):
            empty_on = {}
            for (a, i, j, tt) in plan["F"]:
                if tt != t:
                    continue
                rid = None
                for (aa, r, t3) in plan["x"]:
                    if aa == a and t3 == t:
                        rid = r
                empty_on.setdefault((i, j), [])
                if rid is None:
                    empty_on[(i, j)].append(a)
                self.pending.append({"aid": a, "dest": j, "rid": rid, "not_before": slot_min[t],
                                     "expected_only": False})
            # flights planned only for expected demand fly only if a matching request appears
            for (i, j), lst in empty_on.items():
                n_exp = int(round(plan["e"].get((i, j, t), 0.0)))
                for a in lst[:n_exp]:
                    for p in self.pending:
                        if p["aid"] == a and p["not_before"] == slot_min[t]:
                            p["expected_only"] = True
        # charging: plug aircraft with h = 1, only until the planned energy c is delivered
        for t in range(n_exec):
            for a in range(len(aircraft)):
                hv = sum(plan["h"].get((a, v, t), 0.0) for v in range(P["nV"]))
                if hv > 0.01 and plan["c"].get((a, t), 0.0) > 1e-3:
                    self.plug_slots.setdefault(a, []).append((slot_min[t], slot_min[t] + dt))
                    self.charge_left[a] = self.charge_left.get(a, 0.0) + plan["c"][(a, t)]

    def step(self, minute, aircraft, open_reqs):
        P, cfg = self.P, self.cfg
        if minute % cfg["replan"] == 0:
            self.plan(minute, aircraft, open_reqs)
        if minute < self.fallback_until:
            return self.greedy.step(minute, aircraft, open_reqs)

        # pad operations already used by landings this minute (simulator lands before departures)
        pad_left = list(P["pads"])
        for a in aircraft:
            if a["loc"] is not None and a["turn_end"] == minute + P["T_turn"]:
                pad_left[a["loc"]] -= 1
        taken = set(p["rid"] for p in self.pending if p["rid"] is not None)
        deps, keep = [], []
        # requests first, then repositioning flights; stagger so a 1-pad vertiport launches one per minute
        for p in sorted(self.pending, key=lambda p: (p["rid"] is None, p["not_before"])):
            a = aircraft[p["aid"]]
            if a["loc"] is None or a["loc"] == p["dest"]:
                continue                                   # already gone (or nothing to do)
            if minute < p["not_before"] or minute < a["turn_end"]:
                keep.append(p)
                continue
            v = a["loc"]
            if p["rid"] is not None and p["rid"] not in open_reqs:
                taken.discard(p["rid"])
                p["rid"] = None
                p["expected_only"] = True                  # its passenger is gone: fly only for a new one
            if p["rid"] is None:
                match = [r for r in open_reqs.values()
                         if r["o"] == v and r["d"] == p["dest"] and r["id"] not in taken and r["rho"] <= minute]
                if match:
                    match.sort(key=lambda r: (r["rho"], r["id"]))
                    p["rid"] = match[0]["id"]
                    taken.add(p["rid"])
            if p["rid"] is None and p["expected_only"]:
                keep.append(p)
                continue
            if pad_left[v] <= 0:
                keep.append(p)                             # pad busy: retry next minute
                continue
            pad_left[v] -= 1
            deps.append((p["aid"], p["dest"], p["rid"]))
            keep.append(p)                                 # dropped next minute once airborne
        self.pending = keep

        departing = set(d[0] for d in deps)
        plug = []
        for aid, slots in self.plug_slots.items():
            a = aircraft[aid]
            if aid in departing or a["loc"] is None:
                continue
            if any(s <= minute < e for (s, e) in slots) and self.charge_left.get(aid, 0.0) > 1e-3:
                plug.append(aid)
        # expected energy delivered this minute, so plugging stops once the planned c is reached
        plug.sort(key=lambda aid: aircraft[aid]["battery"])
        for aid in plug:
            b = aircraft[aid]["battery"]
            add = min(P["eta"] * charge_rate_kw(b, P) / 60.0, P["C"] - b)
            self.charge_left[aid] = self.charge_left.get(aid, 0.0) - add
        return deps, plug

    def stats(self):
        times = [e["time"] for e in self.log]
        gaps = [e["gap"] for e in self.log if e["gap"] is not None]
        return {
            "n_plans": len(self.log),
            "solve_time_mean_s": float(np.mean(times)) if times else 0.0,
            "solve_time_max_s": float(np.max(times)) if times else 0.0,
            "gap_mean": float(np.mean(gaps)) if gaps else 0.0,
            "gap_over_5pct": sum(1 for g in gaps if g > 0.05),
            "n_time_limit": sum(1 for e in self.log if "Time limit" in e["status"]),
            "solve_time_step1_mean_s": float(np.mean([e["time_step1"] for e in self.log])) if self.log else 0.0,
            "solve_time_step2_mean_s": float(np.mean([e["time_step2"] for e in self.log])) if self.log else 0.0,
            "n_failures": sum(1 for e in self.log if not e["has_sol"]),
            "n_int_mean": float(np.mean([e["n_int"] for e in self.log])) if self.log else 0.0,
        }


# ==============================================================================================================
# MAIN: parameter sanity check, tables, and the actual day with each controller
# ==============================================================================================================
if __name__ == "__main__":
    os.chdir(HERE)
    sanity_check()
    P = make_params()
    names = P["names"]
    print()
    print_table("Distance d_ij (km)", P["dist"], names, "%8.1f")
    print()
    print_table("Flight time tau_ij (min)", P["tau"], names, "%8d")
    print()
    print_table("Flight energy E_ij (kWh)", P["E"], names, "%8.1f")
    print()
    print("Reserve R_j (kWh) = 20 min cruise (%.0f kWh) + E to alternate" % (P_CRUISE_KW * RESERVE_CRUISE_MIN / 60))
    for j, n in enumerate(names):
        print("  %-4s alt = %-4s R = %.1f kWh   pads %d, stands %d, chargers %d" % (
            n, names[P["alt"][j]], P["R"][j], P["pads"][j], P["stands"][j], P["chargers"][j]))
    dt_, de_ = check_against_routes(P)
    print("Check against data/routes.csv: max |tau diff| = %d min, max |E diff| = %.3f kWh" % (dt_, de_))
    print("Carbon (kg CO2/kWh, hours 07..19, source %s):" % CARBON_SOURCE, KAPPA_HOURLY)
    print("Fleet:", ", ".join("%s %.0f kWh" % (names[v], b) for v, b in zip(P["start_loc"], P["start_battery"])))
    print()
    reqs = load_actual_day(P)
    print("Actual day: %d requests (%d pre-booked)" % (len(reqs), sum(1 for r in reqs if r["booking"] == "pre")))
    M, _ = run_day(P, reqs, Greedy(P))
    print_metrics(M, "greedy:")
    for obj in ["weighted", "two_step"]:
        ctrl = Central(P, {"objective": obj})
        M, _ = run_day(P, reqs, ctrl)
        print_metrics(M, "central %s:" % obj)
        print("  solver: %d plans, mean %.2f s (step 1 %.2f s, step 2 %.2f s), time-limit hits %d, failures %d" % (
            M["n_plans"], M["solve_time_mean_s"], M["solve_time_step1_mean_s"], M["solve_time_step2_mean_s"],
            M["n_time_limit"], M["n_failures"]))
