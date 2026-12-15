"""Build all manuscript figures and tables from paper/data (compact CSVs from the results branch)."""
import collections, csv, datetime as dt, glob, json, pathlib, statistics as st
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = pathlib.Path(__file__).parent
DATA, FIG = HERE / "data", HERE / "fig"
FIG.mkdir(exist_ok=True)
C = ["#257de0", "#f47230", "#00b894", "#f2a600"]
INK, INK2, GRID = "#1f1f1f", "#6b6b6b", "#e6e6e6"
plt.rcParams.update({"font.family": "serif", "font.size": 8, "axes.edgecolor": INK2, "axes.labelcolor": INK,
                     "xtick.color": INK2, "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "legend.frameon": False})

def rows(name):
    out = []
    for f in sorted(DATA.glob(f"*/{name}.csv")):
        out += list(csv.DictReader(open(f)))
    return out

runs = rows("runs")
def num(x):
    try: return float(x)
    except (TypeError, ValueError): return None

# ---- Table data (JSON for the manuscript) ----
summary = {}
for r in runs:
    k = r["group"][0] + ":" + r["treatment"]
    summary.setdefault(k, []).append(r)
table = {}
for k, rs in sorted(summary.items()):
    def agg(c):
        v = [num(r[c]) for r in rs if num(r.get(c)) is not None]
        return {"mean": st.mean(v), "min": min(v), "max": max(v)} if v else None
    table[k] = {"n": len(rs), **{c: agg(c) for c in ["goodput_rps", "failure_rate", "p99_success_ms", "peak_sessions",
                "peak_active", "peak_ready_pods", "db_cpu_max", "pg_slot_errors", "pod_cpu_max_over_median_busy", "goodput_full_rps", "p99_full_ms", "connecting_p99_ms", "dropped_fraction"]}}
(HERE / "summary.json").write_text(json.dumps(table, indent=1))

# ---- Figure 1: goodput per treatment, all campaigns, one dot per group ----
order = [("A", "hpa-pool4", "HPA (2-20)"), ("A", "static8-pool4", "Static 8"), ("A", "static16-pool4", "Static 16"),
         ("A", "static20-pool4", "Static 20"), ("B", "static20-pool4", "Static 20, pool 4"),
         ("B", "static20-pool6", "Static 20, pool 6"), ("B", "static20-pool10", "Static 20, pool 10"),
         ("B", "static20-pool10-proxy", "Static 20, pool 10, proxy"), ("C", "hpa-pool4", "HPA, reuse"),
         ("C", "hpa-pool4-noreuse", "HPA, no reuse"), ("C", "hpa-min8-pool4", "HPA (8-20), reuse"),
         ("C", "static8-pool4-noreuse", "Static 8, no reuse"), ("D", "hpa-pool4", "HPA, reuse"),
         ("D", "hpa-pool4-noreuse", "HPA, no reuse"), ("D", "hpa-min8-pool4", "HPA (8-20), reuse"),
         ("D", "static8-pool4-noreuse", "Static 8, no reuse")]
fig, ax = plt.subplots(figsize=(3.4, 4.0))
for i, (camp, t, lab) in enumerate(order):
    v = [num(r["goodput_rps"]) for r in summary[camp + ":" + t]]
    y = len(order) - 1 - i
    ax.scatter(v, [y] * len(v), s=18, color=C[0] if "hpa" in t else C[2], edgecolor="white", linewidth=0.8, zorder=3)
ax.axvline(507.8, color=INK2, linewidth=0.8, linestyle=(0, (3, 2)))
ax.text(507.8, len(order) - 0.4, "offered load", ha="right", va="bottom", color=INK2, fontsize=7)
ax.set_yticks(range(len(order)))
ax.set_yticklabels([f"{c}: {l}" for c, _, l in order][::-1], fontsize=7)
ax.set_xlabel("SLO goodput (req/s within 400 ms)")
ax.set_xlim(150, 540)
ax.grid(axis="y", visible=False)
fig.tight_layout(); fig.savefig(FIG / "goodput.pdf", bbox_inches="tight"); plt.close(fig)

# ---- Figure 2: good fraction per 10 s window, Campaign C (mean of 4 groups) + ready pods ----
win = rows("windows"); mon = rows("monitor")
series = [("hpa-pool4", "HPA, connection reuse", C[0]), ("hpa-pool4-noreuse", "HPA, no reuse", C[1]),
          ("hpa-min8-pool4", "HPA floor 8, reuse", C[2]), ("static8-pool4-noreuse", "Static 8, no reuse", C[3])]
fig, (a1, a2) = plt.subplots(2, 1, figsize=(3.4, 3.6), sharex=True)
for t, lab, col in series[::-1]:
    byw = collections.defaultdict(list)
    for r in win:
        if r["group"].startswith("C") and r["treatment"] == t and num(r["reqs"]):
            byw[int(r["window"])].append(num(r["good"]) / num(r["reqs"]))
    xs = sorted(w for w in byw if w < 24)
    a1.plot([w * 10 + 5 for w in xs], [st.mean(byw[w]) for w in xs], color=col, linewidth=2, label=lab)
    if t.startswith("hpa"):
        pts = collections.defaultdict(list)
        for g in ("C1", "C2", "C3", "C4"):
            m = [r for r in mon if r["group"] == g and r["treatment"] == t and r["source"] == "k8s"]
            if not m: continue
            t0 = dt.datetime.fromisoformat(m[0]["t"].rstrip("Z"))
            for r in m:
                s = (dt.datetime.fromisoformat(r["t"].rstrip("Z")) - t0).total_seconds()
                pts[int(s // 10)].append(int(r["ready_pods"]))
        xs2 = sorted(b for b in pts if b < 24)
        a2.plot([b * 10 + 5 for b in xs2], [st.mean(pts[b]) for b in xs2], color=col, linewidth=2, label=lab)
a1.set_ylabel("Share of requests\nwithin 400 ms"); a1.set_ylim(0, 1.12)
a1.text(232, 0.6, "HPA,\nreuse", color=C[0], fontsize=6.5, ha="right")
a1.text(5, 0.9, "No reuse, floor 8 and static 8 overlap at 0.99-1.0", color=INK2, fontsize=6.5, va="top")
a2.set_ylabel("Ready app pods"); a2.set_xlabel("Time since load start (s)")
for a in (a1, a2):
    for x in (45, 90, 210):
        a.axvline(x, color=INK2, linewidth=0.5, linestyle=(0, (1, 2)))
a1.text(150, 1.04, "650 req/s hold", ha="center", va="bottom", fontsize=6.5, color=INK2)
a2.legend(fontsize=6.5, loc="lower right")
fig.tight_layout(); fig.savefig(FIG / "timeseries.pdf"); plt.close(fig)

# ---- Figure 3: initial vs added pods over time (HPA, Campaign C; pods identified by name) ----
pods = rows("pods")
fig, ax = plt.subplots(figsize=(3.4, 2.2))
conc = {}
for t, lab, col in series[:2]:
    init_ts, added_ts, shares = collections.defaultdict(list), collections.defaultdict(list), []
    for g in ("C1", "C2", "C3", "C4"):
        m = [r for r in mon if r["group"] == g and r["treatment"] == t and r["source"] == "k8s"]
        P = [p for p in pods if p["group"] == g and p["treatment"] == t]
        if not m or not P: continue
        t0 = dt.datetime.fromisoformat(m[0]["t"].rstrip("Z"))
        when = {r["i"]: (dt.datetime.fromisoformat(r["t"].rstrip("Z")) - t0).total_seconds() for r in m}
        first = min(int(p["i"]) for p in P)
        init = {p["pod"] for p in P if int(p["i"]) == first}
        bysample = collections.defaultdict(dict)
        for p in P:
            bysample[p["i"]][p["pod"]] = int(p["cpu_m"])
        scaled = {r["i"] for r in m if int(r["ready_pods"]) >= 16}
        tot_i = tot_all = 0
        for i, d in bysample.items():
            b = int(when.get(i, -1) // 10)
            if b < 0 or b >= 24: continue
            iv = [v for k, v in d.items() if k in init]; av = [v for k, v in d.items() if k not in init]
            if iv: init_ts[b].append(st.mean(iv))
            if av: added_ts[b].append(st.mean(av))
            if i in scaled:
                tot_i += sum(iv); tot_all += sum(iv) + sum(av)
        shares.append(tot_i / tot_all if tot_all else None)
    conc[t] = shares
    for ts, style, who in ((init_ts, "-", "initial 2 pods"), (added_ts, (0, (3, 2)), "added pods")):
        xs = sorted(ts)
        ax.plot([b * 10 + 5 for b in xs], [st.mean(ts[b]) for b in xs], color=col, linewidth=2, linestyle=style, label=f"{lab}: {who}")
ax.set_xlabel("Time since load start (s)"); ax.set_ylabel("Mean CPU per pod (millicores)")
ax.legend(fontsize=6, loc="upper left")
fig.tight_layout(); fig.savefig(FIG / "podcpu.pdf"); plt.close(fig)
(HERE / "concentration.json").write_text(json.dumps(conc, indent=1))
print("ok", {k: [round(x, 2) for x in v] for k, v in conc.items()})
