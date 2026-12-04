"""Analyzer for SubnetPulse.

Reads ``logs/snapshots.jsonl``, groups rows into snapshot rounds (one round
= one collector run, identified by its timestamp), scores every subnet with
:mod:`subnetpulse.health`, and appends anomaly alerts to
``logs/alerts.jsonl``.

Alert rules (thresholds are constants below, deliberately conservative):
- NO_ACTIVE_VALIDATORS (critical): a subnet has validator-permit neurons
  but none of them are active — weights are not being set.
- NO_VALIDATORS (critical): a subnet has no validator-permit neurons.
- TOP3_STAKE_CONCENTRATION (warning >= 0.85, critical >= 0.95): the top-3
  validator-permit stakers control an outsized share of weight-setting
  stake. Thresholds sit at the extreme tail of the network's real
  distribution (median top-3 share is ~0.8, measured Dec 2026).
- LOW_PARTICIPATION (warning): < 2% of registered neurons are active —
  near-total abandonment, not the (endemic) ordinary UID squatting.
- EMISSION_SWING (warning): a subnet's share of network emission moved by
  >= 0.5 percentage points, or >= 25% relative, between the last two rounds.
- BURN_SPIKE (warning): registration burn rose >= 50% round-over-round.
- HEALTH_DROP (warning): health score fell >= 10 points round-over-round.
- HEALTH_CRITICAL (critical): health score below 40.

Alerts are de-duplicated against the alerts already in alerts.jsonl for the
same (rule, netuid, round timestamp) so re-running the analyzer is safe.

Usage:
    python -m subnetpulse.analyze
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import health as health_mod

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
SNAPSHOT_FILE = LOG_DIR / "snapshots.jsonl"
ALERT_FILE = LOG_DIR / "alerts.jsonl"
SCORES_FILE = LOG_DIR / "scores.jsonl"

TOP3_WARN = 0.85
TOP3_CRIT = 0.95
LOW_PARTICIPATION = 0.02
EMISSION_SWING_PP = 0.005      # 0.5 percentage points of network emission
EMISSION_SWING_REL = 0.25       # or 25% relative move
BURN_SPIKE_REL = 0.50
HEALTH_DROP = 10.0
HEALTH_CRITICAL = 40.0


def load_rounds(path: Path = SNAPSHOT_FILE) -> list[dict]:
    """Return [{ts, network, block, records: {netuid: record}}] oldest→newest."""
    rounds: dict[str, dict] = {}
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            rnd = rounds.setdefault(rec["ts"], {
                "ts": rec["ts"],
                "network": rec.get("network"),
                "block": rec.get("block"),
                "records": {},
            })
            rnd["records"][rec["netuid"]] = rec
    return [rounds[k] for k in sorted(rounds)]


def emission_shares(rnd: dict) -> dict[int, float]:
    total = sum((r.get("emission_tao_per_block") or 0.0) for r in rnd["records"].values())
    if total <= 0:
        return {}
    return {
        netuid: (rec.get("emission_tao_per_block") or 0.0) / total
        for netuid, rec in rnd["records"].items()
    }


def score_round(rnd: dict, prev_rnd: dict | None) -> list[dict]:
    shares = emission_shares(rnd)
    prev_shares = emission_shares(prev_rnd) if prev_rnd else {}
    out = []
    for netuid, rec in sorted(rnd["records"].items()):
        prev_rec = prev_rnd["records"].get(netuid) if prev_rnd else None
        scored = health_mod.score_subnet(
            rec, prev_rec,
            shares.get(netuid), prev_shares.get(netuid),
        )
        scored["ts"] = rnd["ts"]
        scored["name"] = rec.get("name")
        scored["emission_share"] = (
            round(shares[netuid], 6) if netuid in shares else None
        )
        out.append(scored)
    return out


def detect_alerts(rnd: dict, prev_rnd: dict | None,
                  scores: list[dict], prev_scores: dict[int, dict]) -> list[dict]:
    shares = emission_shares(rnd)
    prev_shares = emission_shares(prev_rnd) if prev_rnd else {}
    score_by_netuid = {s["netuid"]: s for s in scores}
    alerts = []

    def add(rule, severity, netuid, detail):
        alerts.append({
            "ts": rnd["ts"],
            "rule": rule,
            "severity": severity,
            "netuid": netuid,
            "name": rnd["records"][netuid].get("name"),
            "detail": detail,
        })

    for netuid, rec in sorted(rnd["records"].items()):
        mg = rec.get("metagraph") or {}
        prev_rec = prev_rnd["records"].get(netuid) if prev_rnd else None
        prev_mg = (prev_rec or {}).get("metagraph") or {}

        if mg:
            if mg.get("validators", 0) == 0 and mg.get("neurons", 0) > 0:
                add("NO_VALIDATORS", "critical", netuid,
                    "subnet has registered neurons but zero validator-permit neurons")
            elif mg.get("active_validators", 0) == 0 and mg.get("validators", 0) > 0:
                add("NO_ACTIVE_VALIDATORS", "critical", netuid,
                    f"0 of {mg['validators']} validators are active — weights are not being set")

            top3v = mg.get("top3_validator_stake_share", 0.0)
            if top3v >= TOP3_CRIT:
                add("TOP3_STAKE_CONCENTRATION", "critical", netuid,
                    f"top-3 validators hold {top3v:.1%} of validator stake")
            elif top3v >= TOP3_WARN:
                add("TOP3_STAKE_CONCENTRATION", "warning", netuid,
                    f"top-3 validators hold {top3v:.1%} of validator stake")

            neurons = mg.get("neurons", 0)
            if neurons >= 8:
                frac = mg.get("active_neurons", 0) / neurons
                if frac < LOW_PARTICIPATION:
                    add("LOW_PARTICIPATION", "warning", netuid,
                        f"only {frac:.0%} of {neurons} registered neurons are active")

        if prev_rec is not None:
            cur_share, prev_share = shares.get(netuid), prev_shares.get(netuid)
            if cur_share is not None and prev_share is not None:
                d_pp = abs(cur_share - prev_share)
                rel = (abs(cur_share - prev_share) / prev_share) if prev_share > 0 else 0.0
                if d_pp >= EMISSION_SWING_PP or rel >= EMISSION_SWING_REL:
                    add("EMISSION_SWING", "warning", netuid,
                        f"emission share moved {prev_share:.2%} → {cur_share:.2%} round-over-round")
            prev_burn = prev_rec.get("burn_tao") or 0.0
            cur_burn = rec.get("burn_tao") or 0.0
            if prev_burn > 0 and cur_burn >= prev_burn * (1 + BURN_SPIKE_REL):
                add("BURN_SPIKE", "warning", netuid,
                    f"registration burn rose {prev_burn:.4f} → {cur_burn:.4f} TAO (+{(cur_burn/prev_burn-1):.0%})")

        scored = score_by_netuid.get(netuid)
        if scored and scored.get("score") is not None:
            if scored["score"] < HEALTH_CRITICAL:
                add("HEALTH_CRITICAL", "critical", netuid,
                    f"health score {scored['score']} ({scored['band']})")
            prev_scored = prev_scores.get(netuid)
            if prev_scored and prev_scored.get("score") is not None:
                drop = prev_scored["score"] - scored["score"]
                if drop >= HEALTH_DROP:
                    add("HEALTH_DROP", "warning", netuid,
                        f"health score fell {prev_scored['score']} → {scored['score']} (-{drop:.1f})")
    return alerts


def _existing_alert_keys(path: Path) -> set:
    keys = set()
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                a = json.loads(line)
                keys.add((a["ts"], a["rule"], a["netuid"]))
    return keys


def run(snapshot_file: Path = SNAPSHOT_FILE, alert_file: Path = ALERT_FILE,
        scores_file: Path = SCORES_FILE) -> dict:
    rounds = load_rounds(snapshot_file)
    if not rounds:
        return {"rounds": 0, "note": "no snapshots yet — run the collector first"}

    # Score every round (history feeds the dashboard detail view).
    all_scores: list[dict] = []
    prev_rnd = None
    prev_scores: dict[int, dict] = {}
    latest_scores: list[dict] = []
    latest_alerts: list[dict] = []
    for rnd in rounds:
        scores = score_round(rnd, prev_rnd)
        all_scores.extend(scores)
        latest_alerts = detect_alerts(rnd, prev_rnd, scores, prev_scores)
        latest_scores = scores
        prev_scores = {s["netuid"]: s for s in scores}
        prev_rnd = rnd

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(scores_file, "w", encoding="utf-8") as fh:
        for s in all_scores:
            fh.write(json.dumps(s) + "\n")

    seen = _existing_alert_keys(alert_file)
    new_alerts = [
        a for a in latest_alerts
        if (a["ts"], a["rule"], a["netuid"]) not in seen
    ]
    # Alerts from earlier rounds were already appended by previous runs; only
    # the latest round's alerts are candidates here (older rounds are stable).
    with open(alert_file, "a", encoding="utf-8") as fh:
        for a in new_alerts:
            fh.write(json.dumps(a) + "\n")

    bands: dict[str, int] = {}
    for s in latest_scores:
        bands[s["band"]] = bands.get(s["band"], 0) + 1
    return {
        "rounds": len(rounds),
        "latest_ts": rounds[-1]["ts"],
        "subnets_scored": len(latest_scores),
        "bands": bands,
        "alerts_total_latest_round": len(latest_alerts),
        "alerts_newly_appended": len(new_alerts),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="SubnetPulse analyzer")
    ap.parse_args(argv)
    print(json.dumps(run(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
