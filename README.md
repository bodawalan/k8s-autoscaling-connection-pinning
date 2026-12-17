# Scaling Out Is Not Load Balancing

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25316037.svg)](https://doi.org/10.5281/zenodo.25316037)

Code, pre-registered protocols, data and manuscript for:

> Nishit Bodawala. *Scaling Out Is Not Load Balancing: Client Connection Pinning Outweighs Database Connection Effects in Reactive Kubernetes Autoscaling.* Preprint, December 2026. [`paper/main.pdf`](paper/main.pdf)

## Summary

The study set out to test a common premise of database-aware autoscaling: that scaling a stateless service multiplies per-pod database connection pools and that this hurts users. It used 64 controlled runs in 16 independent AWS deployments (K3s, FastAPI/asyncpg, PostgreSQL 16, k6), with an open-loop load that peaks at 650 requests/s and a 400 ms SLO.

| Configuration (pool of 4 connections per pod) | Requests/s within the 400 ms SLO |
|---|---|
| Kubernetes HPA, 2 to 20 pods, client connection reuse | 203-220 |
| Pre-scaled, 8 / 16 / 20 pods | about 508 (the whole offered load) |
| HPA, client connection reuse disabled | about 500-508 |
| HPA with a floor of 8 pods | about 506-508 |
| 20 pods x 10 connections against a 100-connection PostgreSQL | about 503 (0.7-1.2% failures) |
| Same, through PgBouncer (transaction mode) | about 508 (no failures) |

After scale-out, the two pods that existed before the load began still ran near their CPU limit and carried 57-65% of application CPU, while added pods were mostly idle. Persistent client connections are the strongest explanation for the HPA deficit; database connection limits had a much smaller effect under this workload. Section 7 of the paper lists the threats to validity.

## Repository map

| Path | Contents |
|---|---|
| `paper/` | Manuscript (`main.tex`, `main.pdf`), figures, `make_figures.py`, and the compact data behind every number (`paper/data/<workflow run>-<group>/`) |
| `research/phase1-protocol.md` | Pre-registered protocol with dated, append-only amendments |
| `research/phase1-results.md` | Outcome of every pre-specified reading |
| `research/provenance.md` | Commit identifiers and timestamps showing that each protocol preceded its runs |
| `research/exploratory-stress-runs.csv` | Earlier exploratory campaign (pool 10, pool 4, PgBouncer, admission controller) cited in the paper's introduction and discussion |
| `src/app/` | FastAPI service with asyncpg pool (one Uvicorn process per pod) |
| `src/controller/` | Database-aware admission controller from the original research plan (exploratory; not part of the paper's main results) |
| `k8s/` | Kubernetes manifests (service, HPA, PgBouncer) |
| `workloads/k6/phase1.js` | Workload used in the paper (10 s window tags, full client-observed latency) |
| `experiments/aws_phase1.py` | Runs one four-treatment group on a fresh three-host AWS deployment |
| `experiments/phase1_summarize.py` | Turns raw evidence into `runs.csv`, `windows.csv`, `monitor.csv`, `pods.csv` |
| `.github/workflows/aws-phase1.yml` | Workflow that ran the paper's campaigns |
| other `experiments/`, `workloads/`, `.github/workflows/` files | Earlier pilot and exploratory campaigns, kept for completeness |

## Reproduce the paper's figures and tables (no cloud needed)

```bash
pip install matplotlib
python paper/make_figures.py       # writes paper/fig/*.pdf and paper/summary.json
cd paper && latexmk -pdf main.tex  # optional, needs a LaTeX installation
```

Data dictionary for `paper/data/*/`:

- `runs.csv`: one row per run. Goodput (`goodput_rps` = good requests / 240 s), failure rate, dropped arrivals, p99 latency, database sessions and CPU, connection-slot errors, and per-pod CPU imbalance. Campaign D adds `goodput_full_rps`, `p99_full_ms` and `connecting_p99_ms`.
- `windows.csv`: requests, good requests and p99 latency per 10 s window.
- `monitor.csv`: 2-3 s samples of ready pods, application CPU, database sessions and database host CPU.
- `pods.csv`: per-pod CPU at each sample (pods identified by name).

## Re-run the experiments

The AWS campaigns run from GitHub Actions in your own AWS account, using OIDC and no stored keys. See [`REPRODUCIBILITY.md`](REPRODUCIBILITY.md) for the repository variables to set and the measurement protocol. One four-treatment group takes about 30 minutes on three on-demand EC2 instances (c6i.2xlarge, m6i.large, c6i.large), roughly 0.35 USD at the time of the study. Hosts are created per group and verified deleted afterwards.

## Research integrity

- Protocols and their amendments were committed before the runs they govern. Every execution is reported, including failed groups, a harness bug that forced a rerun of Campaign B, and one unexplained high-latency run.
- With four deployments per treatment, no significance tests are reported; effects are described by per-group ranges.
- An AI assistant (Anthropic Claude) helped write experiment code, analyse data and draft the manuscript under the author's direction. The author is responsible for all content.

## Citation and license

Cite using [`CITATION.cff`](CITATION.cff) (GitHub shows a "Cite this repository" button) or the archived release: Nishit Bodawala (2026). *Scaling Out Is Not Load Balancing: code, pre-registered protocols, data and manuscript* (v1.0.1). Zenodo. https://doi.org/10.5281/zenodo.25316037

- Code: MIT License ([`LICENSE`](LICENSE)).
- Manuscript, figures and data (`paper/`, `research/`): Creative Commons Attribution 4.0 International ([`LICENSE-CC-BY-4.0.md`](LICENSE-CC-BY-4.0.md)).

Author: Nishit Bodawala, independent researcher. ORCID [0009-0004-5965-9499](https://orcid.org/0009-0004-5965-9499).
