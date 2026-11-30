"""Quick demo: a small version of both simulations, in well under a minute.

    python3 demo.py

Use it only if someone asks to see the code run. The full results on the
slides come from sim_airspace.py and sim_hub_layout.py (see README.md).
"""
import time

import numpy as np

import sim_airspace as sa
import sim_hub_layout as sh

t0 = time.time()

print("\n1) Airspace: 40 aircraft in a 10 km x 10 km area (one 30-minute run each)")
print(f"   {'rule':<24}{'flights':>8}{'too close':>12}{'extra time':>12}")
for pol, name in [("straight", "fly straight, no rules"), ("social", "two simple rules")]:
    r = sa.run(40, pol, seed=1)
    print(f"   {name:<24}{r['flights']:>8}{100 * r['p_intrusion']:>11.1f}%{100 * r['extra_time']:>11.1f}%")

print("\n2) Hub: 12 arrivals per hour, 2 pads, 6 stands (30 runs of 8 hours each)")
print(f"   {'layout':<24}{'jams per day':>14}{'divert':>10}")
for lay, name in [("mixed", "mixed pads"), ("buffer", "mixed + holding spot"),
                  ("rule", "mixed + stand rule"), ("segregated", "separate pads")]:
    rows = [sh.run(lay, 12, seed) for seed in range(30)]
    jams = np.mean([x["gridlocks_per_day"] for x in rows])
    div = np.mean([x["divert_pct"] for x in rows])
    print(f"   {name:<24}{jams:>14.1f}{div:>9.1f}%")

print(f"\nDone in {time.time() - t0:.0f} s. Small runs, so numbers differ a little from the slides.")
