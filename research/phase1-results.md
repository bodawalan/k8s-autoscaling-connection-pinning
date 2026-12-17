# Phase 1 results against pre-specified readings (analysed 2026-12-14)

Data: `paper/data/` (copied from the `results` branch). Figures and `paper/summary.json`: `python paper/make_figures.py`.

| Campaign | Pre-specified reading | Outcome |
|---|---|---|
| A | Lag-dominated (static16 >= HPA +20% in >=3/4) | Met: +132% to +145% in 4/4 |
| A | Capacity-dominated (+/-10%) | Not met |
| A | Replica-limited (static8 -> static16 >= +15% in >=3/4) | Not met (0-0.4%) |
| B | Cliff present (pool10 failures >=1% and >=5x pool4 in >=3/4, with slot errors) | Not met: >=1% in 2/4 (0.70-1.19%); slot errors in 4/4 |
| B | Proxy removes the cliff (<=1% in 4/4) | Met: 0% in 4/4 |
| C | Pinning supported (goodput ratio >=1.5 in >=3/4; HPA max/median CPU >=2 and no-reuse <=1.5 in >=3/4) | Met: ratio 2.39-2.51; CPU ratios 5.4-11.9 vs 1.05-1.14, 4/4 |
| C | No-reuse is cheap (static8-noreuse within 10% of 507.8) | Met: 507.8 in 4/4 |
| C | Higher floor mitigates (hpa-min8 >= 95% of static8) | Met: 507.3-507.8 in 4/4 |

Interpretation: campaign A's "lag-dominated" reading is superseded by campaign C. The HPA deficit is caused by client connection pinning after scale-out, not by autoscaler lag alone.

## Campaign D (amendment 4), analysed 2026-12-15

| Reading | Outcome |
|---|---|
| Robust to full latency (full-latency goodput ratio hpa-noreuse/hpa >= 1.5 in >=3/4; static8-noreuse within 10% of 507.8 in 4/4) | Met: ratio 2.31-2.43 in 4/4; static8-noreuse 507.7 in 4/4 |
| Not robust (ratio < 1.2 in >=3/4) | Not met |
| Replication of C readings (original definition) | Goodput ratio 2.31-2.43; CPU max/median 6.6-10.2 vs 1.07-1.11; floor 8 506.1-507.6. Initial two pods were the two busiest in 4/4 reuse runs (57-64% of CPU in the load window). |

Largest absolute change in goodput from adding connection setup: 0.121 req/s (D4, static8-pool4-noreuse). Deviations: D3 hpa-pool4-noreuse p99 531 ms (unexplained); D4 hpa-pool4-noreuse reached 97 sessions with 31 slot errors (likely carry-over from the preceding static-8 run).

Analysis correction (2026-12-14): draft v2 reported initial-pod CPU of 560-640 millicores and a 65-68% share by averaging samples that included the post-load tail. Restricted to the 240 s load window, the values are 885-924 millicores and 57-65% (A, C, D). The manuscript uses the load-window values.
