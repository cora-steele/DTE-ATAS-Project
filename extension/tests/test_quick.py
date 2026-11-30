"""Quick checks that the two simulations behave as expected.

Run from the extension folder:
    python3 tests/test_quick.py
(or: python3 -m pytest tests)
"""
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sim_airspace as sa      # noqa: E402
import sim_hub_layout as sh    # noqa: E402


def test_head_on_both_turn_right():
    """Two aircraft flying straight at each other both move to their right and stay apart."""
    pos = np.array([[2000.0, 5000.0], [6000.0, 5000.0]])
    dst = np.array([[9000.0, 5000.0], [0.0, 5000.0]])
    vel = np.array([[sa.V0, 0.0], [-sa.V0, 0.0]])
    c, s = math.cos(sa.KEEP_RIGHT), math.sin(sa.KEEP_RIGHT)
    rot = np.array([[c, -s], [s, c]])
    min_sep = np.inf
    for _ in range(200):
        e = (dst - pos) / np.linalg.norm(dst - pos, axis=1)[:, None]
        diff = pos[:, None, :] - pos[None, :, :]
        dist = np.linalg.norm(diff, axis=2)
        np.fill_diagonal(dist, np.inf)
        rel = vel[:, None, :] - vel[None, :, :]
        t = np.clip(-(diff * rel).sum(2) / np.maximum((rel ** 2).sum(2), 1e-9), 0, sa.HORIZON)
        r = diff + rel * t[:, :, None]
        d = np.linalg.norm(r, axis=2)
        np.fill_diagonal(d, np.inf)
        n = np.where((d > 1)[:, :, None], r / np.maximum(d, 1e-9)[:, :, None], diff / dist[:, :, None])
        mag = sa.A_REP * np.exp((sa.R_SEP - d) / sa.B_REP) * (1 - t / sa.HORIZON)
        mag[d > 3 * sa.R_SEP] = 0
        push = (mag[:, :, None] * n).sum(1) @ rot.T
        acc = (sa.V0 * e - vel) / sa.TAU + push
        am = np.linalg.norm(acc, axis=1)
        acc *= np.minimum(1, sa.A_MAX / np.maximum(am, 1e-9))[:, None]
        vel = vel + acc * sa.DT
        sp = np.linalg.norm(vel, axis=1)
        vel *= (np.clip(sp, sa.VMIN, sa.VMAX) / sp)[:, None]
        pos = pos + vel * sa.DT
        min_sep = min(min_sep, np.linalg.norm(pos[0] - pos[1]))
    assert pos[0, 1] < 5000, "aircraft flying east should move south (its right)"
    assert pos[1, 1] > 5000, "aircraft flying west should move north (its right)"
    assert min_sep > sa.R_SEP, f"they came too close: {min_sep:.0f} m"


def test_rules_beat_flying_straight():
    straight = sa.run(40, "straight", seed=1, t_end=900.0)
    social = sa.run(40, "social", seed=1, t_end=900.0)
    assert social["p_intrusion"] < straight["p_intrusion"] / 5


def test_separate_pads_and_rule_never_jam():
    for lay in ["segregated", "rule"]:
        jams = [sh.run(lay, 12, seed)["gridlocks_per_day"] for seed in range(20)]
        assert max(jams) == 0, f"{lay} should never gridlock"


def test_mixed_pads_do_jam():
    jams = [sh.run("mixed", 12, seed)["gridlocks_per_day"] for seed in range(20)]
    assert np.mean(jams) > 1


def test_same_seed_same_result():
    assert sh.run("mixed", 12, 3) == sh.run("mixed", 12, 3)


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print("PASS", fn.__name__)
    print(f"All {len(tests)} checks passed.")
