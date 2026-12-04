"""SubnetPulse CLI — one-shot scan: collect → analyze → print a summary.

Usage:
    python -m subnetpulse.cli scan [--network finney] [--limit N]
    python -m subnetpulse.cli analyze
    python -m subnetpulse.cli serve [--port 4322]
"""

from __future__ import annotations

import argparse
import json
import sys

from . import analyze as analyze_mod
from . import collect as collect_mod


def _print_scan_summary(collect_summary: dict, analysis: dict) -> None:
    print(f"\n=== SubnetPulse scan complete ===")
    print(f"network={collect_summary['network']}  block={collect_summary['block']}  "
          f"ts={collect_summary['ts']}")
    print(f"subnets snapshotted: {collect_summary['subnets_written']}")
    if collect_summary["metagraph_errors"]:
        print(f"metagraph errors: {len(collect_summary['metagraph_errors'])} "
              f"(first: {collect_summary['metagraph_errors'][0]})")
    print(f"snapshot rounds stored: {analysis['rounds']}")
    print(f"health bands: {analysis['bands']}")
    print(f"alerts in latest round: {analysis['alerts_total_latest_round']} "
          f"({analysis['alerts_newly_appended']} new)")

    # Show the five lowest-health subnets and any critical alerts.
    rounds = analyze_mod.load_rounds()
    if len(rounds) >= 1:
        prev = rounds[-2] if len(rounds) > 1 else None
        scores = analyze_mod.score_round(rounds[-1], prev)
        scored = sorted(
            (s for s in scores if s.get("score") is not None),
            key=lambda s: s["score"],
        )
        print("\nlowest health scores:")
        for s in scored[:5]:
            print(f"  netuid {s['netuid']:>4}  {s['score']:>5}  {s['band']:<9}  "
                  f"{s.get('name') or ''}")
        alerts = analyze_mod.detect_alerts(
            rounds[-1], prev, scores,
            {s["netuid"]: s for s in (analyze_mod.score_round(prev, None) if prev else [])},
        )
        crit = [a for a in alerts if a["severity"] == "critical"]
        if crit:
            print("\ncritical alerts:")
            for a in crit[:10]:
                print(f"  [{a['rule']}] netuid {a['netuid']}: {a['detail']}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="subnetpulse")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="collect a snapshot and analyze it")
    p_scan.add_argument("--network", default="finney")
    p_scan.add_argument("--limit", type=int, default=None)
    p_scan.add_argument("--no-metagraphs", action="store_true")

    sub.add_parser("analyze", help="re-run analysis over stored snapshots")

    p_serve = sub.add_parser("serve", help="run the dashboard")
    p_serve.add_argument("--port", type=int, default=4322)

    args = ap.parse_args(argv)

    if args.cmd == "scan":
        summary = collect_mod.collect(
            network=args.network, limit=args.limit,
            with_metagraphs=not args.no_metagraphs,
        )
        analysis = analyze_mod.run()
        _print_scan_summary(summary, analysis)
        return 0
    if args.cmd == "analyze":
        print(json.dumps(analyze_mod.run(), indent=2))
        return 0
    if args.cmd == "serve":
        from . import dashboard
        return dashboard.main(["--port", str(args.port)])
    return 2


if __name__ == "__main__":
    sys.exit(main())
