# Extension: lessons from crowds for air-taxi traffic

Two small simulations for the extension part of our presentation.
Both use ideas from research on crowds of people walking.

1. **No central control in the sky** (`sim_airspace.py`).
   Each aircraft follows two simple rules, like people in a crowd
   (Helbing & Molnár, 1995): go to your goal, and keep away from others.
   We add more and more aircraft and count flights that come too close.
2. **Hub layout** (`sim_hub_layout.py`).
   One hub with 2 landing pads and 6 parking stands. We compare four set-ups:
   mixed pads, separate pads (one for landing, one for take-off),
   mixed + 1 holding spot, and mixed + the rule "land only if a stand is free".
   Idea from Helbing et al. (2005): the layout of a space changes how well people flow.

All numbers in the models are assumptions, not real data.

## Main results

| | Result |
| --- | --- |
| Sky | With the two rules, under 3% of flights come too close up to about 60 aircraft in 100 km². At 160 aircraft it is 1 in 3. Flying straight with no rules: 40% already at 20 aircraft. |
| Hub | At 12 arrivals per hour, mixed pads get stuck 18 times a day and 16% of aircraft divert. Separate pads: never stuck, 1% divert. One holding spot only cuts jams by a third. |

Figures: `figures/fig1_sky.png`, `figures/fig2_hub.png` (slides) and `figures/detail_*.png` (backup).

## Quick start

Needs Python 3.9 or newer, with numpy and matplotlib.
First time only, in a terminal inside this folder (Mac / Linux):

```
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

(Windows: `py -m venv .venv`, then `.venv\Scripts\activate`, then `pip install -r requirements.txt`.)
In VS Code, pick this environment once: Cmd/Ctrl+Shift+P → "Python: Select Interpreter" → `.venv`.

Then:

```
python3 demo.py                 # small version of both, about 5 seconds
python3 tests/test_quick.py     # 5 quick checks, about 2 seconds
```

Error `No module named 'numpy'` means the Python you are using does not have the
packages yet: activate `.venv` (or select it in VS Code) and try again.

To make all results and figures again (same seeds, so the same numbers):

```
python3 sim_hub_layout.py       # about 1 minute  -> results/hub_results.json
python3 sim_airspace.py         # about 5 minutes -> results/airspace_results.json
python3 make_figures.py         # -> figures/
```

## Files

| File | What it does |
| --- | --- |
| `sim_airspace.py` | Simulation 1: aircraft with social-force rules vs flying straight |
| `sim_hub_layout.py` | Simulation 2: four hub layouts, counts jams (gridlocks) and diversions |
| `make_figures.py` | Draws the figures from `results/` into `figures/` |
| `demo.py` | Fast small run of both, prints two tables |
| `tests/test_quick.py` | Checks: aircraft turn right head-on, rules beat flying straight, separate pads never jam |
| `results/*.json` | The results used on the slides |

## Assumptions

| Model | Assumption | Value |
| --- | --- | --- |
| Sky | Area | 10 km x 10 km, flat (2D) |
| Sky | Cruise speed | 50 m/s (180 km/h) |
| Sky | "Too close" (safety bubble) | 150 m |
| Sky | Look-ahead | 40 s |
| Sky | Max acceleration | 3 m/s² |
| Sky | Speed range | 0.5 to 1.1 x cruise speed (an aircraft cannot stop) |
| Sky | Turn | push is turned 20° so both aircraft go right |
| Hub | Pad time per landing / take-off | 1 min each |
| Hub | Time on stand (passengers + charging) | random, mean 20 min |
| Hub | Battery reserve for waiting in the air | 8–15 min, then divert |
| Hub | When stuck | staff clear one pad after 15 min |
| Hub | Runs | 150 runs of 8 hours for each point, first hour ignored |

## Changes from the original social force model

The pedestrian model reacts to where others are now. At 180 km/h this is too late,
so each aircraft looks 40 seconds ahead (where the others will be). We also add a
small turn to the right, like the rules of the air, and a minimum speed.

## References

- D. Helbing and P. Molnár (1995). Social force model for pedestrian dynamics. Physical Review E 51, 4282. arXiv: cond-mat/9805244
- D. Helbing, L. Buzna, A. Johansson and T. Werner (2005). Self-organized pedestrian crowd dynamics: experiments, simulations, and design solutions. Transportation Science 39(1), 1–24. doi: 10.1287/trsc.1040.0108
