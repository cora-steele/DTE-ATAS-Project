"""Draw the figures from the saved results in results/ into figures/.

    python3 make_figures.py

fig1_sky.png and fig2_hub.png are the two simple charts used on the slides.
The detail_*.png files are fuller versions for backup questions.
"""
import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

import sim_airspace as sa

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
FIG = os.path.join(HERE, "figures")
os.makedirs(FIG, exist_ok=True)

# colours: reference categorical palette, light mode
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
INK, INK2, GRID, BAND = "#191919", "#666666", "#e6e6e6", "#f1f1f1"

plt.rcParams.update({
    "font.size": 14, "axes.edgecolor": "#bbbbbb", "axes.labelcolor": INK,
    "xtick.color": INK2, "ytick.color": INK2, "axes.titlesize": 15,
    "axes.titleweight": "bold", "axes.titlecolor": INK, "axes.titlelocation": "left",
})


def tidy(ax, grid_axis="y"):
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.grid(axis=grid_axis, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.tick_params(length=0)


def save(fig, name):
    path = os.path.join(FIG, name)
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    print("saved", path)


sky = json.load(open(os.path.join(RES, "airspace_results.json")))
hub = json.load(open(os.path.join(RES, "hub_results.json")))


def sky_series(pol, key):
    rows = sorted([r for r in sky if r["policy"] == pol], key=lambda r: r["N"])
    return np.array([r["N"] for r in rows]), np.array([100 * r[key] for r in rows])


def hub_series(lay, key):
    rows = sorted([r for r in hub if r["layout"] == lay], key=lambda r: r["rate"])
    return np.array([r["rate"] for r in rows]), np.array([r[key] for r in rows])


def hub_at(lay, rate, key):
    return next(r[key] for r in hub if r["layout"] == lay and r["rate"] == rate)


# ---------- fig1_sky: one simple chart for the slide ----------
fig, ax = plt.subplots(figsize=(12, 4.4), dpi=200)
x, ys = sky_series("straight", "p_intrusion")
_, yf = sky_series("social", "p_intrusion")
ax.axvspan(60, 120, color=BAND, zorder=0)
ax.text(90, 104, "breaking point", ha="center", va="bottom", color=INK2, fontsize=13)
ax.plot(x, ys, color=ORANGE, lw=2.2, marker="o", ms=6)
ax.plot(x, yf, color=BLUE, lw=2.2, marker="s", ms=6)
ax.text(x[-1] + 8, ys[-1], "No rules:\nfly straight", color=INK, va="center", fontsize=13)
ax.text(x[-1] + 8, yf[-1], "Two simple\nrules", color=INK, va="center", fontsize=13)
ax.set_xlim(0, 400)
ax.set_ylim(0, 112)
ax.set_yticks([0, 25, 50, 75, 100])
ax.set_xlabel("Number of aircraft in a 10 km x 10 km area")
ax.set_title("Flights that come too close to another aircraft (%)", pad=14)
tidy(ax)
fig.tight_layout()
save(fig, "fig1_sky.png")

# ---------- fig2_hub: one simple chart for the slide ----------
RATE = 12.0
order = [("mixed", "Mixed pads", ORANGE),
         ("buffer", "Mixed + 1 holding spot", YELLOW),
         ("rule", "Mixed + rule:\nland only if a stand is free", AQUA),
         ("segregated", "Separate pads:\n1 landing, 1 take-off", BLUE)]
fig, ax = plt.subplots(figsize=(12, 4.4), dpi=200)
ypos = np.arange(len(order))[::-1]
for yy, (lay, lab, col) in zip(ypos, order):
    jams = hub_at(lay, RATE, "gridlocks_per_day")
    div = hub_at(lay, RATE, "divert_pct")
    ax.barh(yy, jams, height=0.56, color=col)
    words = "never stuck" if jams < 0.05 else f"{jams:.0f} times a day"
    ax.text(max(jams, 0) + 0.4, yy + 0.06, words, va="center", fontsize=14, color=INK, fontweight="bold")
    ax.text(max(jams, 0) + 0.4, yy - 0.22, f"{div:.0f}% of aircraft divert", va="center", fontsize=12, color=INK2)
ax.set_yticks(ypos)
ax.set_yticklabels([o[1] for o in order], fontsize=13, color=INK)
ax.set_xlim(0, 26)
ax.set_xlabel("Times the hub gets stuck per 16-hour day")
ax.set_title(f"Hub gridlocks at {RATE:.0f} arrivals per hour (2 pads, 6 stands)", pad=14)
tidy(ax, grid_axis="x")
fig.tight_layout()
save(fig, "fig2_hub.png")

# ---------- detail_sky: two panels ----------
fig, axes = plt.subplots(1, 2, figsize=(13, 5.0), dpi=200)
for ax, key, title in [(axes[0], "p_intrusion", "Flights that came too close to another aircraft (%)"),
                       (axes[1], "extra_time", "Extra flight time from going around others (%)")]:
    x, ys = sky_series("straight", key)
    _, yf = sky_series("social", key)
    ax.axvspan(60, 120, color=BAND, zorder=0)
    ax.plot(x, ys, color=ORANGE, lw=2, marker="o", ms=6)
    ax.plot(x, yf, color=BLUE, lw=2, marker="s", ms=6)
    ax.text(x[-1] + 6, ys[-1], "Fly straight", color=INK, va="center", fontsize=12)
    ax.text(x[-1] + 6, yf[-1], "Two simple\nrules", color=INK, va="center", fontsize=12)
    ax.set_xlim(0, 390)
    ax.set_ylim(-3, 110)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.set_xlabel("Aircraft in a 10 km x 10 km area")
    ax.set_title(title, pad=12, fontsize=14)
    tidy(ax)
fig.tight_layout(w_pad=3)
save(fig, "detail_sky.png")

# ---------- detail_hub: two panels across arrival rates ----------
names = {"segregated": ("Separate pads", BLUE, "s"), "mixed": ("Mixed pads", ORANGE, "o"),
         "rule": ("Stand rule", AQUA, "^"), "buffer": ("Holding spot", YELLOW, "D")}
fig, axes = plt.subplots(1, 2, figsize=(13, 5.0), dpi=200)
for ax, key, title in [(axes[0], "divert_pct", "Aircraft that must divert (%)"),
                       (axes[1], "gridlocks_per_day", "Gridlocks per 16-hour day")]:
    ax.axvline(18, color="#999999", lw=1.2, ls=(0, (4, 3)))
    ax.text(17.8, 0.98, "stand limit", transform=ax.get_xaxis_transform(), ha="right", va="top",
            color=INK2, fontsize=11)
    for lay in ["mixed", "buffer", "rule", "segregated"]:
        lab, col, mk = names[lay]
        xx, yy = hub_series(lay, key)
        ax.plot(xx, yy, color=col, lw=2, marker=mk, ms=6, label=lab)
    ax.set_xlabel("Aircraft arriving per hour")
    ax.set_title(title, pad=12, fontsize=14)
    tidy(ax)
axes[0].legend(frameon=False, fontsize=12, loc="upper left")
fig.tight_layout(w_pad=3)
save(fig, "detail_hub.png")

# ---------- detail_paths: what the sky looks like ----------
fig, axes = plt.subplots(1, 2, figsize=(11, 5.4), dpi=200)
for ax, N, title in [(axes[0], 20, "20 aircraft: paths stay almost straight"),
                     (axes[1], 160, "160 aircraft: paths bend everywhere")]:
    r = sa.run(N, "social", seed=7, t_end=700.0, t_warm=600.0, record=(600.0, 700.0))
    fr = np.array(r["frames"]) / 1000.0
    for i in range(N):
        tr = fr[:, i, :]
        jump = np.linalg.norm(np.diff(tr, axis=0), axis=1) > 0.5
        for seg in np.split(tr, np.nonzero(jump)[0] + 1):
            ax.plot(seg[:, 0], seg[:, 1], color=BLUE, lw=1.1, alpha=0.55)
    ax.scatter(fr[-1][:, 0], fr[-1][:, 1], s=14, color=BLUE, zorder=3)
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 10)
    ax.set_aspect("equal")
    ax.set_xticks([0, 5, 10])
    ax.set_yticks([0, 5, 10])
    ax.set_xlabel("km")
    ax.set_title(title, pad=10, fontsize=13)
    for sp in ax.spines.values():
        sp.set_color("#cccccc")
    ax.tick_params(length=0)
fig.text(0.5, 0.01, "Each line = the last 100 seconds of one aircraft's path", ha="center", color=INK2, fontsize=11)
fig.tight_layout(rect=(0, 0.04, 1, 1), w_pad=3)
save(fig, "detail_paths.png")
