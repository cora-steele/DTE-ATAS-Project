# experiments.py
# Everything that runs the model and makes results/ (figures, tables, the replay page).
#   python experiments.py demand    requests per hour for the actual day and 3 generated days
#   python experiments.py greedy    greedy on 3 tuning days
#   python experiments.py eval      10 evaluation days + the actual day, greedy vs central, hindsight bound, plots
#   python experiments.py sweep     weighted objective: mu in [0, 1, 2, 5]
#   python experiments.py eps       two-step objective: epsilon sweep (service vs carbon)
#   python experiments.py replay    interactive replay page results/air_taxi_replay.html (11 days)
#   python experiments.py all       all of the above
# Days run in parallel (one process per day, HiGHS threads = 1 inside each).

import json
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from airtaxi_model import (make_params, generate_requests, demand_rates, direction, run_day, print_metrics,
                           Greedy, Central, new_model, add_var, add_row, solve_model, INF, KAPPA_HOURLY,
                           EVAL_SEEDS, TUNING_SEEDS, ACTUAL_SEED)


# ==============================================================================================================
# RUNNING DAYS, TABLES, HINDSIGHT BOUND
# ==============================================================================================================


CENTRAL_CFG = {"dt": 5, "H": 50, "replan": 5, "mu": 2.0}
MU_SWEEP = [0.0, 1.0, 2.0, 5.0]
EPS_SWEEP = [0.0, 10.0, 30.0, 60.0]   # two-step: service slack per plan (waiting-min) allowed to save carbon
WORKERS = 5                     # = performance cores on this Mac; more workers slow each solve (3 s wall-clock limit)

# (key, label, format) for the metrics table
TABLE = [
    ("served_pct", "served %", "%.1f"),
    ("pre_served_pct", "pre-booked served %", "%.1f"),
    ("od_served_pct", "same-day served %", "%.1f"),
    ("avg_wait_min", "average wait (min)", "%.2f"),
    ("S", "service cost S (waiting-min)", "%.0f"),
    ("empty_flights", "empty flights per day", "%.1f"),
    ("empty_km_share", "empty km share", "%.3f"),
    ("grid_kwh", "grid kWh per day", "%.0f"),
    ("grid_kwh_per_pax", "grid kWh per passenger", "%.1f"),
    ("kg_co2", "kg CO2 per day", "%.1f"),
    ("kg_co2_per_pax", "kg CO2 per passenger", "%.2f"),
    ("kg_co2_adj_per_pax", "kg CO2 per pax (battery-adjusted)", "%.2f"),
    ("kg_co2_per_kwh", "kg CO2 per kWh (charge timing)", "%.3f"),
    ("end_battery_mean_kwh", "mean battery at end (kWh)", "%.0f"),
    ("holding_min", "holding minutes", "%.1f"),
    ("diversions", "diversions", "%.1f"),
    ("landings_below_floor", "landings below floor", "%.1f"),
    ("min_landing_margin_kwh", "lowest landing margin (kWh)", "%.1f"),
    ("refused_battery", "departures refused (battery)", "%.1f"),
    ("solve_time_mean_s", "solve time per plan, mean (s)", "%.2f"),
    ("solve_time_max_s", "solve time per plan, max (s)", "%.2f"),
    ("gap_mean", "MIP gap per plan, mean", "%.4f"),
    ("gap_over_5pct", "plans with gap > 5%", "%.1f"),
    ("n_time_limit", "plans hitting time limit", "%.1f"),
    ("n_failures", "solver failures (no solution)", "%.1f"),
]


def to_json(x):
    if isinstance(x, dict):
        return {str(k): to_json(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [to_json(v) for v in x]
    if isinstance(x, (np.floating, np.integer)):
        return x.item()
    return x


def run_job(job):
    # job = (controller name, seed, mu) or (controller name, seed, mu, extra settings such as objective / eps);
    # returns metrics and the 5-minute log
    name, seed, mu = job[:3]
    extra = job[3] if len(job) > 3 else {}
    P = make_params()
    reqs = generate_requests(P, seed)
    t0 = time.time()
    if name == "greedy":
        ctrl = Greedy(P)
    else:
        ctrl = Central(P, dict(CENTRAL_CFG, mu=mu, **extra))
    M, L = run_day(P, reqs, ctrl)
    M["wall_s"] = time.time() - t0
    M["seed"], M["controller"], M["mu"] = seed, name, mu
    M["objective"] = extra.get("objective", "weighted") if name != "greedy" else "-"
    M["eps"] = extra.get("eps")
    # day objective as in the weighted MILP, battery-adjusted CO2: J = S + mu * kg CO2
    M["J"] = M["S"] + CENTRAL_CFG["mu"] * M["kg_co2_adj"]
    return to_json({"M": M, "log": L["log"]})


def hindsight_bound(P, reqs):
    # Optimistic bound: whole-day fleet model with perfect hindsight (every request known at 07:00)
    # and no battery, pad, stand or charger limits. Counts of aircraft per vertiport per minute.
    # Integer counts; the solver's dual bound is a valid upper bound on requests served.
    T, nV, tau, Tt = P["sim_minutes"], P["nV"], P["tau"], P["T_turn"]
    m = new_model()
    f = {}
    for (i, j) in P["pairs"]:
        for t in range(T):
            f[(i, j, t)] = add_var(m, "f", 0.0, 0.0, INF, True)       # aircraft leaving i for j at minute t
    n = {(v, t): add_var(m, "n", 0.0, 0.0, INF, True) for v in range(nV) for t in range(T)}   # idle at v
    x_on = {}
    x_of = {}
    for r in reqs:
        for t in range(r["rho"], min(r["deadline"], T - 1) + 1):
            col = add_var(m, "x", -1.0, 0.0, 1.0, False)              # serve r leaving at t (maximise served)
            x_on.setdefault((r["o"], r["d"], t), []).append(col)
            x_of.setdefault(r["id"], []).append(col)
    for cols in x_of.values():
        add_row(m, "serve", cols, [1.0] * len(cols), -INF, 1.0)
    for key, cols in x_on.items():
        add_row(m, "seat", cols + [f[key]], [1.0] * len(cols) + [-1.0], -INF, 0.0)
    start = [0] * nV
    for v in P["start_loc"]:
        start[v] += 1
    for v in range(nV):
        for t in range(T):
            idx, val = [n[(v, t)]], [1.0]
            if t > 0:
                idx.append(n[(v, t - 1)])
                val.append(-1.0)
            for i in range(nV):
                tt = t - tau[i, v] - Tt          # ready again after flight + turnaround
                if (i, v, tt) in f:
                    idx.append(f[(i, v, tt)])
                    val.append(-1.0)
            for j in range(nV):
                if (v, j, t) in f:
                    idx.append(f[(v, j, t)])
                    val.append(1.0)
            rhs = float(start[v]) if t == 0 else 0.0
            add_row(m, "flow", idx, val, rhs, rhs)
    res = solve_model(m, {"time_limit": 60.0, "mip_gap": 0.0, "threads": 1})
    return {"served_lb": -res["obj"] if res["obj"] is not None else None,
            "served_ub": -res["dual_bound"], "status": res["status"]}


def bound_job(seed):
    P = make_params()
    reqs = generate_requests(P, seed)
    b = hindsight_bound(P, reqs)
    b["seed"], b["n_req"] = seed, len(reqs)
    b["served_pct_ub"] = 100.0 * b["served_ub"] / max(len(reqs), 1)
    return to_json(b)


def mean_sd(rows, key):
    vals = np.array([r[key] for r in rows if r.get(key) is not None], dtype=float)
    vals = vals[~np.isnan(vals)]
    if len(vals) == 0:
        return float("nan"), float("nan")
    return float(vals.mean()), float(vals.std(ddof=1)) if len(vals) > 1 else 0.0


def print_table(cols):
    # cols: list of (column title, list of metric dicts)
    head = "%-36s" % "metric (mean +/- sd over days)" + "".join("%26s" % c for c, _ in cols)
    print(head)
    print("-" * len(head))
    for key, label, fmt in TABLE:
        line = "%-36s" % label
        for _, rows in cols:
            if not any(key in r for r in rows):
                line += "%26s" % "-"
                continue
            mu_, sd_ = mean_sd(rows, key)
            line += "%26s" % ((fmt % mu_) + " +/- " + (fmt % sd_))
        print(line)


def main_eval():
    os.makedirs("results", exist_ok=True)
    days = EVAL_SEEDS + [ACTUAL_SEED]
    jobs = [("greedy", s, 0.0) for s in days] + [("central", s, CENTRAL_CFG["mu"]) for s in days]
    t0 = time.time()
    with Pool(WORKERS) as pool:
        bounds_async = pool.map_async(bound_job, days)
        out = pool.map(run_job, jobs)
        bounds = bounds_async.get()
    print("ran %d days x 2 controllers in %.0f s" % (len(EVAL_SEEDS), time.time() - t0))
    # the table is over the generated evaluation days; the actual day is reported on its own below
    greedy = [o["M"] for o in out if o["M"]["controller"] == "greedy" and o["M"]["seed"] != ACTUAL_SEED]
    central = [o["M"] for o in out if o["M"]["controller"] == "central" and o["M"]["seed"] != ACTUAL_SEED]
    actual = {o["M"]["controller"]: o["M"] for o in out if o["M"]["seed"] == ACTUAL_SEED}
    print()
    print_table([("greedy", greedy), ("central (mu=%g)" % CENTRAL_CFG["mu"], central)])
    print()
    ub = [b["served_pct_ub"] for b in bounds if b["seed"] != ACTUAL_SEED]
    print("Hindsight bound (perfect knowledge, no battery/pad/stand/charger limits): served %% <= %.1f +/- %.1f" % (
        np.mean(ub), np.std(ub, ddof=1)))
    print()
    print("per day: seed, requests, greedy served %, central served %, bound %, central plans / time-limit / failures")
    for s in EVAL_SEEDS:
        g = [r for r in greedy if r["seed"] == s][0]
        c = [r for r in central if r["seed"] == s][0]
        b = [r for r in bounds if r["seed"] == s][0]
        print("  %d  %3d  %5.1f  %5.1f  %5.1f   %d / %d / %d" % (
            s, g["n_req"], g["served_pct"], c["served_pct"], b["served_pct_ub"],
            c["n_plans"], c["n_time_limit"], c["n_failures"]))
    b = [r for r in bounds if r["seed"] == ACTUAL_SEED][0]
    print()
    print("Actual day (data/requests.csv, %d requests):" % actual["greedy"]["n_req"])
    print_table([("greedy", [actual["greedy"]]), ("central (mu=%g)" % CENTRAL_CFG["mu"], [actual["central"]])])
    print("  hindsight bound: served %% <= %.1f" % b["served_pct_ub"])
    print()
    wins = sum(1 for s in EVAL_SEEDS if [r for r in central if r["seed"] == s][0]["served"]
               >= [r for r in greedy if r["seed"] == s][0]["served"])
    print("central serves at least as many as greedy on %d of %d days" % (wins, len(EVAL_SEEDS)))
    logs = {o["M"]["controller"]: o["log"] for o in out if o["M"]["seed"] == ACTUAL_SEED}
    with open("results/eval.json", "w") as fh:
        json.dump({"cfg": CENTRAL_CFG, "seeds": EVAL_SEEDS, "greedy": greedy, "central": central,
                   "actual": actual, "bounds": [r for r in bounds if r["seed"] != ACTUAL_SEED],
                   "actual_bound": b, "timeline_seed": ACTUAL_SEED, "timeline": logs}, fh, indent=1)
    print("saved results/eval.json")
    plot_eval("results/eval.json")


def main_sweep():
    os.makedirs("results", exist_ok=True)
    jobs = [("central", s, mu) for mu in MU_SWEEP for s in EVAL_SEEDS]
    t0 = time.time()
    with Pool(WORKERS) as pool:
        out = pool.map(run_job, jobs)
    print("ran %d central days in %.0f s" % (len(jobs), time.time() - t0))
    rows = [o["M"] for o in out]
    print()
    print_table([("mu=%g" % mu, [r for r in rows if r["mu"] == mu]) for mu in MU_SWEEP])
    with open("results/mu_sweep.json", "w") as fh:
        json.dump({"mu": MU_SWEEP, "seeds": EVAL_SEEDS, "rows": rows}, fh, indent=1)
    print("saved results/mu_sweep.json")
    plot_sweep("results/mu_sweep.json")


def main_eps():
    # Two-step objective (the formulation's version): in every plan, min S -> S*, then min CO2 with S <= S* + eps.
    # Sweeping eps draws the service vs carbon trade-off; compared with the weighted objective at mu = 2.
    os.makedirs("results", exist_ok=True)
    jobs = [("central", s, CENTRAL_CFG["mu"], {"objective": "two_step", "eps": e}) for e in EPS_SWEEP for s in EVAL_SEEDS]
    jobs += [("central", s, CENTRAL_CFG["mu"]) for s in EVAL_SEEDS]
    t0 = time.time()
    with Pool(WORKERS) as pool:
        out = pool.map(run_job, jobs)
    print("ran %d central days in %.0f s" % (len(jobs), time.time() - t0))
    rows = [o["M"] for o in out]
    cols = [("two-step eps=%g" % e, [r for r in rows if r["objective"] == "two_step" and r["eps"] == e]) for e in EPS_SWEEP]
    cols.append(("weighted mu=%g" % CENTRAL_CFG["mu"], [r for r in rows if r["objective"] == "weighted"]))
    print()
    print_table(cols)
    print("%-36s" % "objective J = S + 2 kg CO2 (adj.)" + "".join(
        "%26s" % ("%.0f +/- %.0f" % mean_sd(c, "J")) for _, c in cols))
    with open("results/eps_sweep.json", "w") as fh:
        json.dump({"eps": EPS_SWEEP, "seeds": EVAL_SEEDS, "rows": rows}, fh, indent=1)
    print("saved results/eps_sweep.json")
    plot_eps("results/eps_sweep.json")


# ==============================================================================================================
# FIGURES
# ==============================================================================================================


# validated categorical palette (fixed order) and recessive chrome
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
SURFACE, TEXT, TEXT2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
C_GREEDY, C_CENTRAL = SERIES[0], SERIES[1]

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
    "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2, "ytick.color": TEXT2,
    "text.color": TEXT, "axes.titlecolor": TEXT, "axes.titlesize": 10, "axes.labelsize": 9,
    "xtick.labelsize": 8, "ytick.labelsize": 8, "legend.fontsize": 8, "legend.frameon": False,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.6, "axes.axisbelow": True, "lines.linewidth": 2,
})


def plot_eval(path="results/eval.json"):
    d = json.load(open(path))
    g, c = d["greedy"], d["central"]
    panels = [("served_pct", "Requests served (%)", "%.1f"),
              ("od_served_pct", "Same-day requests served (%)", "%.1f"),
              ("avg_wait_min", "Average wait of served (min)", "%.1f"),
              ("empty_flights", "Empty flights per day", "%.1f"),
              ("kg_co2_adj_per_pax", "kg CO2 per passenger (battery-adjusted)", "%.2f"),
              ("kg_co2_per_kwh", "kg CO2 per grid kWh (charge timing)", "%.3f")]
    fig, axes = plt.subplots(2, 3, figsize=(11, 6.2))
    for ax, (key, title, fmt) in zip(axes.ravel(), panels):
        for k, (rows, col, lab) in enumerate([(g, C_GREEDY, "greedy"), (c, C_CENTRAL, "centralised")]):
            m, s = mean_sd(rows, key)
            ax.bar(k, m, width=0.6, color=col, edgecolor=SURFACE, linewidth=2, label=lab)
            ax.errorbar(k, m, yerr=s, color=TEXT2, capsize=4, lw=1)
            ax.text(k, m + s, " " + fmt % m, ha="center", va="bottom", fontsize=8, color=TEXT)
        if key == "served_pct":
            ub = np.mean([b["served_pct_ub"] for b in d["bounds"]])
            ax.axhline(ub, color=TEXT2, lw=1, ls="--")
            ax.text(1.45, ub, "hindsight bound %.0f%%" % ub, ha="right", va="bottom", fontsize=7, color=TEXT2)
        ax.set_xticks([0, 1])
        ax.set_xticklabels(["greedy", "centralised"])
        ax.set_xlim(-0.6, 1.6)
        ax.set_title(title, loc="left")
        ax.grid(axis="x", visible=False)
        top = ax.get_ylim()[1]
        ax.set_ylim(0, top * 1.12)
    fig.suptitle("Greedy vs centralised MILP, mean and sd over %d evaluation days" % len(g),
                 x=0.01, ha="left", fontsize=11)
    fig.tight_layout()
    fig.savefig("results/eval_metrics.png", dpi=140)
    plt.close(fig)
    print("saved results/eval_metrics.png")
    plot_timeline(d)


def plot_timeline(d):
    P = make_params()
    names = P["names"]
    fig, axes = plt.subplots(2, 2, figsize=(11, 6.2), sharex=True)
    for col, name in enumerate(["greedy", "central"]):
        log = d["timeline"][name]
        hrs = np.array([s["minute"] for s in log]) / 60.0 + 7
        parked = np.array([s["parked"] for s in log]).T
        queue = np.array([s["queue"] for s in log]).T
        air = np.array([s["airborne"] for s in log])
        ax = axes[0, col]
        ax.stackplot(hrs, parked, colors=SERIES[:len(names)], labels=names, edgecolor=SURFACE, linewidth=0.5)
        ax.plot(hrs, parked.sum(axis=0) + air, color=TEXT, lw=1, label="+ airborne")
        ax.set_title("%s: aircraft parked per vertiport (actual day)" % (
            "Greedy" if name == "greedy" else "Centralised"), loc="left")
        ax.set_ylabel("aircraft")
        ax = axes[1, col]
        ax.stackplot(hrs, queue, colors=SERIES[:len(names)], labels=names, edgecolor=SURFACE, linewidth=0.5)
        ax.set_title("Ready requests waiting, by origin", loc="left")
        ax.set_ylabel("requests")
        ax.set_xlabel("hour of day")
    ymax = max(axes[1, 0].get_ylim()[1], axes[1, 1].get_ylim()[1])
    for ax in axes[1]:
        ax.set_ylim(0, ymax)
    axes[0, 1].legend(loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.tight_layout()
    fig.savefig("results/timeline_day.png", dpi=140)
    plt.close(fig)
    print("saved results/timeline_day.png")


def plot_sweep(path="results/mu_sweep.json"):
    d = json.load(open(path))
    rows, mus = d["rows"], d["mu"]
    fig, axes = plt.subplots(1, 3, figsize=(12, 3.8))
    pts = []
    for mu in mus:
        rr = [r for r in rows if r["mu"] == mu]
        pts.append((mu, mean_sd(rr, "served_pct"), mean_sd(rr, "kg_co2_adj_per_pax"),
                    mean_sd(rr, "kg_co2_per_kwh"), mean_sd(rr, "S")))
    x = [p[2][0] for p in pts]
    y = [p[1][0] for p in pts]
    ax = axes[0]
    ax.plot(x, y, color=C_CENTRAL, lw=2, marker="o", ms=8, markeredgecolor=SURFACE, markeredgewidth=2)
    ax.errorbar(x, y, xerr=[p[2][1] for p in pts], yerr=[p[1][1] for p in pts], fmt="none", ecolor=TEXT2, lw=1,
                capsize=3)
    for mu, xx, yy in zip(mus, x, y):
        ax.annotate("mu=%g" % mu, (xx, yy), textcoords="offset points", xytext=(6, 6), fontsize=8, color=TEXT)
    ax.set_xlabel("kg CO2 per passenger (battery-adjusted)")
    ax.set_ylabel("requests served (%)")
    ax.set_title("Service vs carbon", loc="left")
    for ax, k, lab in [(axes[1], 3, "kg CO2 per grid kWh"), (axes[2], 4, "service cost S (waiting-min)")]:
        ax.bar(range(len(mus)), [p[k][0] for p in pts], width=0.6, color=C_CENTRAL, edgecolor=SURFACE, linewidth=2)
        ax.errorbar(range(len(mus)), [p[k][0] for p in pts], yerr=[p[k][1] for p in pts], fmt="none",
                    ecolor=TEXT2, capsize=4, lw=1)
        ax.set_xticks(range(len(mus)))
        ax.set_xticklabels(["mu=%g" % m for m in mus])
        ax.set_title(lab, loc="left")
        ax.grid(axis="x", visible=False)
    fig.suptitle("Centralised MILP, mu sweep (waiting-min per kg CO2), mean and sd over %d days" % len(d["seeds"]),
                 x=0.01, ha="left", fontsize=11)
    fig.tight_layout()
    fig.savefig("results/mu_sweep.png", dpi=140)
    plt.close(fig)
    print("saved results/mu_sweep.png")



def plot_eps(path="results/eps_sweep.json"):
    # two-step objective: service vs carbon over eps, with the weighted (mu = 2) result for comparison
    d = json.load(open(path))
    rows, eps = d["rows"], d["eps"]
    fig, axes = plt.subplots(1, 2, figsize=(11, 3.9))
    pts = []
    for e in eps:
        rr = [r for r in rows if r["objective"] == "two_step" and r["eps"] == e]
        pts.append((e, mean_sd(rr, "served_pct"), mean_sd(rr, "kg_co2_adj_per_pax"), mean_sd(rr, "J")))
    ww = [r for r in rows if r["objective"] == "weighted"]
    ax = axes[0]
    x = [p[2][0] for p in pts]
    y = [p[1][0] for p in pts]
    ax.plot(x, y, color=C_CENTRAL, lw=2, marker="o", ms=8, markeredgecolor=SURFACE, markeredgewidth=2, label="two-step")
    ax.errorbar(x, y, xerr=[p[2][1] for p in pts], yerr=[p[1][1] for p in pts], fmt="none", ecolor=TEXT2, lw=1, capsize=3)
    for e, xx, yy in zip(eps, x, y):
        ax.annotate("eps=%g" % e, (xx, yy), textcoords="offset points", xytext=(6, 6), fontsize=8, color=TEXT)
    wx, wy = mean_sd(ww, "kg_co2_adj_per_pax")[0], mean_sd(ww, "served_pct")[0]
    ax.plot([wx], [wy], marker="s", ms=8, color=C_GREEDY, linestyle="none", markeredgecolor=SURFACE, markeredgewidth=2,
            label="weighted, mu=%g" % CENTRAL_CFG["mu"])
    ax.set_xlabel("kg CO2 per passenger (battery-adjusted)")
    ax.set_ylabel("requests served (%)")
    ax.set_title("Two-step objective: service vs carbon", loc="left")
    ax.legend(loc="lower right")
    ax = axes[1]
    labels = ["eps=%g" % e for e in eps] + ["weighted"]
    vals = [p[3] for p in pts] + [mean_sd(ww, "J")]
    ax.bar(range(len(vals)), [v[0] for v in vals], width=0.6, color=[C_CENTRAL] * len(eps) + [C_GREEDY],
           edgecolor=SURFACE, linewidth=2)
    ax.errorbar(range(len(vals)), [v[0] for v in vals], yerr=[v[1] for v in vals], fmt="none", ecolor=TEXT2, capsize=4, lw=1)
    ax.set_xticks(range(len(vals)))
    ax.set_xticklabels(labels)
    ax.set_title("Day objective J = S + %g kg CO2 (lower is better)" % CENTRAL_CFG["mu"], loc="left")
    ax.grid(axis="x", visible=False)
    fig.suptitle("Centralised MILP, two-step objective, mean and sd over %d days" % len(d["seeds"]),
                 x=0.01, ha="left", fontsize=11)
    fig.tight_layout()
    fig.savefig("results/eps_sweep.png", dpi=140)
    plt.close(fig)
    print("saved results/eps_sweep.png")


# ==============================================================================================================
# DEMAND FIGURE
# ==============================================================================================================
def plot_days(P, seeds, path):
    dirs = ["hub->city", "city->hub", "city<->city"]
    colors = {"hub->city": "#2a78d6", "city->hub": "#eb6834", "city<->city": "#1baf7a"}
    hours = np.arange(P["day_minutes"] // 60)
    lam = demand_rates(P)
    fig, axes = plt.subplots(1, len(seeds), figsize=(4.5 * len(seeds), 3.6), sharey=True)
    for ax, seed in zip(axes, seeds):
        reqs = generate_requests(P, seed)
        bottom = np.zeros(len(hours))
        for dname in dirs:
            cnt = np.zeros(len(hours))
            for r in reqs:
                if direction(P, r["o"], r["d"]) == dname:
                    cnt[min(r["rho"] // 60, len(hours) - 1)] += 1
            ax.bar(hours + 7, cnt, bottom=bottom, color=colors[dname], label=dname, width=0.85,
                   edgecolor="#fcfcfb", linewidth=1)
            bottom += cnt
        exp_h = lam.sum(axis=(0, 1)).reshape(-1, 60).sum(axis=1)
        ax.plot(hours + 7, exp_h, "--", color="#52514e", lw=1, label="expected")
        n_pre = sum(1 for r in reqs if r["booking"] == "pre")
        title = "actual day (data)" if seed == ACTUAL_SEED else "generated, seed %d" % seed
        ax.set_title("%s: %d pre-booked + %d same-day" % (title, n_pre, len(reqs) - n_pre), fontsize=9)
        ax.set_xlabel("hour of day")
        ax.set_xticks(hours + 7)
        ax.tick_params(axis="x", labelsize=7)
    axes[0].set_ylabel("requests per hour (by ready time)")
    axes[-1].legend(fontsize=7, loc="upper center")
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


# ==============================================================================================================
# REPLAY PAGE
# ==============================================================================================================
METRIC_KEYS = ["served", "served_pct", "n_req", "S", "kg_co2", "kg_co2_adj", "kg_co2_per_pax", "empty_flights",
               "holding_min", "diversions", "grid_kwh", "avg_wait_min", "end_battery_mean_kwh"]


def trace_job(job):
    name, seed = job
    P = make_params()
    reqs = generate_requests(P, seed)
    controller = Greedy(P) if name == "greedy" else Central(P, dict(CENTRAL_CFG))
    M, L = run_day(P, reqs, controller, trace=True)
    metrics = {k: M[k] for k in METRIC_KEYS}
    # day objective, as in the weighted MILP: J = S + mu * kg CO2 (battery-adjusted at the end of the day)
    metrics["J"] = M["S"] + CENTRAL_CFG["mu"] * M["kg_co2_adj"]
    return to_json({"name": name, "seed": seed, "frames": L["frames"], "events": L["events"], "metrics": metrics,
                    "n_requests": len(reqs), "n_pre": sum(1 for r in reqs if r["booking"] == "pre")})


def main_replay():
    # greedy and central on the actual day + the 10 evaluation days, with the per-minute trace, into one page
    P = make_params()
    seeds = [ACTUAL_SEED] + EVAL_SEEDS
    jobs = [(name, s) for s in seeds for name in ["central", "greedy"]]
    with Pool(WORKERS) as pool:
        out = pool.map(trace_job, jobs)
    days = []
    for s in seeds:
        runs = {o["name"]: o for o in out if o["seed"] == s}
        days.append({"id": s, "label": "Actual day" if s == ACTUAL_SEED else "Day %d" % (s - 100),
                     "n_requests": runs["greedy"]["n_requests"], "n_pre": runs["greedy"]["n_pre"],
                     "ctrl": {k: {"frames": runs[k]["frames"], "events": runs[k]["events"],
                                  "metrics": runs[k]["metrics"]} for k in ["greedy", "central"]}})
        g, c = runs["greedy"]["metrics"], runs["central"]["metrics"]
        print("%-10s greedy J %6.0f (served %2d)   central J %6.0f (served %2d)" % (
            days[-1]["label"], g["J"], g["served"], c["J"], c["served"]))
    sites = [{"name": P["names"][k], "x": float(P["xy"][k, 0]), "y": float(P["xy"][k, 1]), "hub": bool(P["is_hub"][k]),
              "pads": P["pads"][k], "chargers": P["chargers"][k], "stands": P["stands"][k]} for k in range(P["nV"])]
    routes = [{"i": i, "j": j, "km": float(P["dist"][i, j]), "tau": int(P["tau"][i, j]), "e": float(P["E"][i, j])}
              for i in range(P["nV"]) for j in range(i + 1, P["nV"])]
    data = {"sites": sites, "routes": routes, "carbon": KAPPA_HOURLY, "battery_kwh": P["C"], "b_min": P["B_min"],
            "day_minutes": P["day_minutes"], "sim_minutes": P["sim_minutes"], "n_aircraft": P["n_aircraft"],
            "max_wait": P["W"], "w": P["w"], "D": P["D"], "mu": CENTRAL_CFG["mu"], "days": days}
    template = open("replay_template.html").read()
    page = template.replace("__REPLAY_DATA__", json.dumps(to_json(data), separators=(",", ":")))
    os.makedirs("results", exist_ok=True)
    with open("results/air_taxi_replay.html", "w") as fh:
        fh.write(page)
    print("saved results/air_taxi_replay.html (%.0f kB)" % (len(page) / 1024))


def main_demand():
    P = make_params()
    lam = demand_rates(P)
    print("Expected requests per day: %.1f (%.1f pre-booked + %.1f same-day), W = %d min for all" % (
        lam.sum(), demand_rates(P, "pre").sum(), demand_rates(P, "sameday").sum(), P["W"]))
    hub = P["names"].index("HUB")
    am, pm = slice(60, 120), slice(570, 630)
    print("Expected hub->city share of airport trips: 08:00-09:00 %.2f, 16:30-17:30 %.2f, whole day %.2f" % tuple(
        lam[hub, :, sl].sum() / (lam[hub, :, sl].sum() + lam[:, hub, sl].sum()) for sl in [am, pm, slice(None)]))
    for seed in [ACTUAL_SEED] + TUNING_SEEDS:
        reqs = generate_requests(P, seed)
        by_dir = {}
        for r in reqs:
            k = direction(P, r["o"], r["d"])
            by_dir[k] = by_dir.get(k, 0) + 1
        n_pre = sum(1 for r in reqs if r["booking"] == "pre")
        print("%s: %d requests, %d pre-booked, by direction %s" % (
            "actual day" if seed == ACTUAL_SEED else "seed %d" % seed, len(reqs), n_pre, by_dir))
    os.makedirs("results", exist_ok=True)
    plot_days(P, [ACTUAL_SEED] + TUNING_SEEDS, "results/demand_per_hour.png")
    print("saved results/demand_per_hour.png")


def main_greedy():
    P = make_params()
    for seed in TUNING_SEEDS:
        M, _ = run_day(P, generate_requests(P, seed), Greedy(P))
        print_metrics(M, "greedy seed %d:" % seed)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))   # run from this folder, so results/ lands here
    steps = {"demand": main_demand, "greedy": main_greedy, "eval": main_eval, "sweep": main_sweep,
             "eps": main_eps, "replay": main_replay}
    what = sys.argv[1] if len(sys.argv) > 1 else "eval"
    if what == "all":
        for name in ["demand", "greedy", "eval", "sweep", "eps", "replay"]:
            print("=" * 20, name)
            steps[name]()
    elif what in steps:
        steps[what]()
    else:
        print("usage: python experiments.py [demand | greedy | eval | sweep | eps | replay | all]")
