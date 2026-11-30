# Centralised air-taxi scheduling (MILP)

The MILP approach from the [project plan](../docs/project-plan.md), with a greedy baseline for comparison. The formulation follows [the centralised air-taxi model](../docs/research/air-taxi-model-centralised.md).

One operator plans a fleet of electric air taxis (eVTOL) between an airport hub and city vertiports. A rolling-horizon MILP re-plans every 5 minutes over the next 50 minutes: which aircraft serves which request, when to reposition empty, and when to charge so that grid CO2 stays low. It is compared with a greedy dispatcher in the same minute-by-minute simulator.

## Files

| File | What it holds |
|---|---|
| `synth_data.py` | Data generator (v2 of the root `synth_data.py`): sites, fleet, routes, requests (pre-booked schedule plus random same-day requests), carbon profile. Writes `data/*.csv`. Changes from v1: one seat per aircraft, Poisson same-day demand on top of the pre-booked schedule, mild time-of-day direction split, one service class, stands, charging and carbon values added. |
| `airtaxi_model.py` | Parameters, demand, simulator, greedy baseline and the centralised MILP (constraints C1 to C14, weighted or two-step objective). |
| `experiments.py` | Evaluation days, mu and epsilon sweeps, hindsight bound, figures, interactive replay page. |
| `tests.py` | Validation checklist: every constraint checked on a solved plan, small cases with known answers, planner and simulator agree. |
| `replay_template.html` | Template for the interactive replay page. |

## Setup

Run everything from this folder (`cd centralised-milp`).

```
python3 -m venv .venv
.venv/bin/pip install numpy matplotlib highspy pandas
```

## Run

```
.venv/bin/python synth_data.py              # write data/*.csv
.venv/bin/python airtaxi_model.py           # parameter checks and one day of each controller
.venv/bin/python tests.py                   # validation checklist
.venv/bin/python experiments.py eval        # 10 days + actual day, greedy vs centralised
.venv/bin/python experiments.py sweep       # weighted objective, mu sweep
.venv/bin/python experiments.py eps         # two-step objective, epsilon sweep
.venv/bin/python experiments.py replay      # results/air_taxi_replay.html
.venv/bin/python experiments.py all         # everything
```

Outputs go to `results/`. The carbon intensity in `data/carbon.csv` is a placeholder profile until real grid data is added.
