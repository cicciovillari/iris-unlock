#!/usr/bin/env python3
"""Summarize real unlock times from the irface score log.

Every real authentication (lock screen, sudo, polkit) adds one JSON line to
the score log (paths.score_log in config.yaml). This script turns that log
into a small benchmark you can share: it prints only statistics, never user
names or timestamps.

Usage:
  sudo scripts/benchmark-log.py [--config /etc/irface/config.yaml] [--log FILE]
"""
import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict

import yaml

DEFAULT_CONFIG = "/etc/irface/config.yaml"
MS_PER_S = 1000


def percentile(values, p):
    """Nearest-rank percentile (p in 0..100)."""
    ordered = sorted(values)
    rank = max(1, round(p / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def load(path):
    records = []
    with open(path) as f:
        for line in f:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    return records


def time_row(label, times, percentiles):
    cells = [f"{statistics.median(times) * MS_PER_S:.0f} ms"]
    cells += [f"{percentile(times, p) * MS_PER_S:.0f} ms" for p in percentiles]
    cells += [f"{min(times) * MS_PER_S:.0f} ms", str(len(times))]
    return f"| {label} | " + " | ".join(cells) + " |"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--log", help="score log (default: paths.score_log from the config)")
    args = ap.parse_args()

    with open(args.config) as f:
        cfg = yaml.safe_load(f)
    log = args.log or cfg["paths"]["score_log"]
    percentiles = cfg.get("benchmark", {}).get("percentiles", [])

    records = load(log)
    ok = [r for r in records if r.get("ok")]
    if not ok:
        sys.exit(f"no successful authentications in {log}")

    times = [r["dt"] for r in ok]
    by_service = defaultdict(list)
    for r in ok:
        by_service[r.get("service", "?")].append(r["dt"])
    frames = Counter(r["frames"] for r in ok)

    header = ["", "Median"] + [f"p{p}" for p in percentiles] + ["Fastest", "Unlocks"]
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    print(time_row("**All**", times, percentiles))
    for service, t in sorted(by_service.items(), key=lambda kv: -len(kv[1])):
        print(time_row(f"`{service}`", t, percentiles))

    print()
    print("| Frames needed | Share of unlocks |")
    print("|---|---|")
    for n, count in sorted(frames.items()):
        print(f"| {n} | {count / len(ok):.0%} |")

    print()
    reasons = Counter(r.get("reason", "?") for r in records if not r.get("ok"))
    print(f"Successful: {len(ok)} of {len(records)} attempts. "
          f"Not unlocked: " + (", ".join(f"{k} {v}" for k, v in reasons.most_common()) or "none"))
    print(f"Owner score: median {statistics.median(r['best'] for r in ok):.2f}")


if __name__ == "__main__":
    main()
