# Statistical analysis and figures

`analyze_results.py` derives tables and a figure only from raw artifacts produced by `experiments/run_experiment.py`. It excludes incomplete runs and runs whose recorded k6 return code is nonzero. Missing metrics remain missing; the script never fills them with synthetic values.

Run after collecting one or more experiments:

```bash
python analysis/analyze_results.py
```

By default it reads `results/raw/` and writes derived artifacts to `results/analysis/`:

- `runs.csv`: one row per successful measured run, including request rate, failure rate, and k6 request-latency statistics.
- `group-summary.csv`: groups runs by workload and configuration label and reports `n`, mean, median, sample standard deviation, minimum, and maximum for request rate, failure rate, and p95 latency. Standard deviation is blank when only one run exists.
- `p95-latency.svg`: p95 request latency by workload/configuration. Dots are individual runs and bars are arithmetic means, with sample counts shown explicitly.

The script deliberately does not calculate significance tests or confidence intervals from a single run. Repeated trials should be collected under the same workload and configuration label before drawing comparative conclusions. Derived output can be regenerated at any time; raw run directories should remain unchanged.

Custom paths are supported:

```bash
python analysis/analyze_results.py --raw-root /path/to/raw --output /path/to/analysis
```
