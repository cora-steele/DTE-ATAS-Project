"""
Simulation A: free-flight airspace with "social force" avoidance.

Question (Eddie): with no central control, aircraft fly straight to their goal and
only avoid others locally. At what traffic density does this stop working?

Model (after Helbing & Molnar's social force model for pedestrians):
  * each aircraft is pulled towards its destination at cruise speed v0
    (driving term, relaxation time tau);
  * each aircraft is pushed away from nearby aircraft (exponential repulsion,
    stronger for aircraft in front: anisotropy weight lam);
  * a small "keep right" turn is added to the push (like the rules of the air),
    so head-on pairs do not just brake into each other;
  * acceleration is capped (a_max) and speed stays in [vmin, vmax]:
    unlike a person, an aircraft cannot stop and wait for free.

Baseline: "fly straight" - no avoidance at all.

Safety measure: loss of separation = two aircraft closer than r_sep.
Efficiency measure: extra flight time compared with a direct flight.

All numbers are illustrative assumptions, not data.
"""
import argparse
import json
import math
import os

import numpy as np

L = 10_000.0          # square airspace side, m (10 km x 10 km = 100 km^2)
V0 = 50.0             # cruise speed, m/s (180 km/h)
R_SEP = 150.0         # separation bubble, m
DT = 0.5              # time step, s
MIN_TRIP = 3_000.0    # minimum trip length, m
ARRIVE_R = 500.0      # hand-over radius: inside this the hub takes over, m

# social-force parameters
TAU = 20.0            # s
A_REP = 4.0           # m/s^2 at distance R_SEP
B_REP = 150.0         # m, decay length
LOOK = 1_500.0        # m, ignore aircraft further than this
LAM = 0.3             # weight for aircraft behind (1 = isotropic)
A_MAX = 3.0           # m/s^2, max acceleration (about 0.3 g)
VMIN = 0.5 * V0
VMAX = 1.1 * V0
KEEP_RIGHT = math.radians(20)  # rotate the push so both aircraft turn right
HORIZON = 40.0        # s, look-ahead for the social force


def _new_trip(rng, pos_all, active_mask):
    """Random origin away from other aircraft, random destination >= MIN_TRIP away."""
    for _ in range(200):
        o = rng.uniform(0, L, 2)
        if active_mask.any():
            d = np.linalg.norm(pos_all[active_mask] - o, axis=1)
            if d.min() < 2 * R_SEP:
                continue
        break
    while True:
        dst = rng.uniform(0, L, 2)
        if np.linalg.norm(dst - o) >= MIN_TRIP:
            return o, dst


def run(n_aircraft, policy, seed, t_end=1_800.0, t_warm=300.0, record=None):
    rng = np.random.default_rng(seed)
    N = n_aircraft
    pos = np.zeros((N, 2))
    dst = np.zeros((N, 2))
    active = np.zeros(N, dtype=bool)
    for i in range(N):
        o, d = _new_trip(rng, pos, active)
        pos[i], dst[i] = o, d
        active[i] = True
    e = dst - pos
    e /= np.linalg.norm(e, axis=1, keepdims=True)
    vel = V0 * e

    t_start = np.zeros(N)
    direct = np.linalg.norm(dst - pos, axis=1)
    n_intr = np.zeros(N, dtype=int)
    inside = np.zeros((N, N), dtype=bool)   # pair currently in loss of separation

    done_flights = []      # (had_intrusion, extra_time_frac)
    intr_events = 0
    flight_time_measured = 0.0
    c, s = math.cos(KEEP_RIGHT), math.sin(KEEP_RIGHT)
    rot = np.array([[c, -s], [s, c]])
    frames = []

    t = 0.0
    iu = np.triu_indices(N, 1)
    while t < t_end:
        to_goal = dst - pos
        dist_goal = np.linalg.norm(to_goal, axis=1)
        e = to_goal / np.maximum(dist_goal, 1e-9)[:, None]

        diff = pos[:, None, :] - pos[None, :, :]          # i - j
        dist = np.linalg.norm(diff, axis=2)
        np.fill_diagonal(dist, np.inf)

        if policy == "straight":
            vel = V0 * e
        elif policy == "social_position":
            # pure position-based social force, as for pedestrians
            n = diff / dist[:, :, None]                    # unit vector j -> i
            speed = np.linalg.norm(vel, axis=1)
            head = vel / np.maximum(speed, 1e-9)[:, None]
            cosphi = -(head[:, None, :] * n).sum(axis=2)   # >0 when j is ahead of i
            w = LAM + (1 - LAM) * (1 + cosphi) / 2
            mag = A_REP * np.exp((R_SEP - dist) / B_REP) * w
            mag[dist > LOOK] = 0.0
            push = (mag[:, :, None] * n).sum(axis=1)
        else:
            # social force with a short look-ahead: push away from where the
            # other aircraft WILL be at closest approach (within HORIZON seconds)
            rel_v = vel[:, None, :] - vel[None, :, :]       # v_i - v_j
            uu = (rel_v ** 2).sum(axis=2)
            t_cpa = -(diff * rel_v).sum(axis=2) / np.maximum(uu, 1e-9)
            t_cpa = np.clip(t_cpa, 0.0, HORIZON)
            r_cpa = diff + rel_v * t_cpa[:, :, None]
            d_cpa = np.linalg.norm(r_cpa, axis=2)
            np.fill_diagonal(d_cpa, np.inf)
            n_now = diff / dist[:, :, None]
            n = np.where((d_cpa > 1.0)[:, :, None],
                         r_cpa / np.maximum(d_cpa, 1e-9)[:, :, None], n_now)
            urgency = 1.0 - t_cpa / HORIZON
            mag = A_REP * np.exp((R_SEP - d_cpa) / B_REP) * urgency
            mag[d_cpa > 3 * R_SEP] = 0.0
            push = (mag[:, :, None] * n).sum(axis=1)
            push = push @ rot.T                            # keep-right bias
            acc = (V0 * e - vel) / TAU + push
            amag = np.linalg.norm(acc, axis=1)
            acc *= np.minimum(1.0, A_MAX / np.maximum(amag, 1e-9))[:, None]
            vel = vel + acc * DT
            sp = np.linalg.norm(vel, axis=1)
            vel *= (np.clip(sp, VMIN, VMAX) / np.maximum(sp, 1e-9))[:, None]

        pos = pos + vel * DT
        t += DT

        # loss-of-separation events (pair enters the bubble)
        diff = pos[:, None, :] - pos[None, :, :]
        dist = np.linalg.norm(diff, axis=2)
        now_in = dist < R_SEP
        np.fill_diagonal(now_in, False)
        new = now_in & ~inside
        if t > t_warm:
            ii, jj = np.nonzero(np.triu(new, 1))
            intr_events += len(ii)
            np.add.at(n_intr, ii, 1)
            np.add.at(n_intr, jj, 1)
            flight_time_measured += N * DT
        inside = now_in

        if record is not None and record[0] <= t < record[1]:
            frames.append(pos.copy())

        # arrivals -> new flights
        arrived = np.linalg.norm(dst - pos, axis=1) < ARRIVE_R
        for i in np.nonzero(arrived)[0]:
            if t_start[i] >= t_warm:
                actual = t - t_start[i]
                done_flights.append((n_intr[i] > 0, actual / ((direct[i] - ARRIVE_R) / V0) - 1.0))
            mask = np.ones(N, dtype=bool)
            mask[i] = False
            o, d = _new_trip(rng, pos, mask)
            pos[i], dst[i] = o, d
            v = d - o
            vel[i] = V0 * v / np.linalg.norm(v)
            direct[i] = np.linalg.norm(v)
            t_start[i] = t
            n_intr[i] = 0
            inside[i, :] = False
            inside[:, i] = False

    out = {
        "flights": len(done_flights),
        "p_intrusion": float(np.mean([f[0] for f in done_flights])) if done_flights else float("nan"),
        "extra_time": float(np.mean([f[1] for f in done_flights])) if done_flights else float("nan"),
        "intr_per_hour": intr_events * 2 / (flight_time_measured / 3600) if flight_time_measured else float("nan"),
    }
    if record is not None:
        out["frames"] = frames
        out["dst"] = dst
    return out


def sweep(levels, policies, min_flights=1_200, seed0=1):
    res = []
    for N in levels:
        for pol in policies:
            flights, p_sum, x_sum, ih = 0, 0.0, 0.0, []
            seed = seed0
            pw, xw = [], []
            while flights < min_flights:
                r = run(N, pol, seed)
                seed += 1
                if r["flights"] == 0:
                    continue
                flights += r["flights"]
                pw.append((r["p_intrusion"], r["flights"]))
                xw.append((r["extra_time"], r["flights"]))
                ih.append(r["intr_per_hour"])
            p = sum(a * b for a, b in pw) / flights
            x = sum(a * b for a, b in xw) / flights
            se = math.sqrt(p * (1 - p) / flights)
            res.append({"N": N, "policy": pol, "flights": flights, "runs": seed - seed0,
                        "p_intrusion": p, "p_se": se, "extra_time": x,
                        "intr_per_hour": float(np.mean(ih))})
            print(json.dumps(res[-1]), flush=True)
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", default="5,10,20,40,60,80,120,160,240,320")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "airspace_results.json"))
    ap.add_argument("--min-flights", type=int, default=1_200)
    a = ap.parse_args()
    levels = [int(x) for x in a.levels.split(",")]
    res = sweep(levels, ["straight", "social"], a.min_flights)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(res, f, indent=1)
    print("saved", a.out)
