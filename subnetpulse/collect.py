"""Snapshot collector for SubnetPulse.

Queries the Bittensor chain (finney mainnet by default) through the Python
`bittensor` SDK (v11 read registry: ``subnets``, ``metagraph``,
``alpha_prices``) and appends one JSON line per subnet per run to
``logs/snapshots.jsonl``.

Everything here is read-only chain state: no wallet is created, no key is
loaded, and no transaction is ever signed or sent.

Usage:
    python -m subnetpulse.collect [--network finney] [--limit N]
                                  [--no-metagraphs]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
SNAPSHOT_FILE = LOG_DIR / "snapshots.jsonl"

RAO_PER_TAO = 1_000_000_000


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rao(value) -> float:
    """rao (or a rao-denominated Balance) -> TAO float."""
    try:
        return float(value) / RAO_PER_TAO
    except (TypeError, ValueError):
        return 0.0


def _balance_tao(value) -> float:
    """A bittensor Balance -> its TAO float (Balance.__float__ is TAO)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def summarize_metagraph(mg: dict, block: int, netuid: int = -1) -> dict:
    """Reduce a v11 metagraph dict to the aggregates SubnetPulse scores on.

    Stake concentration is computed on the chain's per-neuron ``total_stake``
    array — the same figure the chain weights dividends by — so all shares
    are internally consistent within a subnet.
    """
    import numpy as np

    def arr(name, dtype=float):
        v = mg.get(name) or []
        return np.asarray(v, dtype=dtype).reshape(-1)

    stakes = arr("total_stake") / RAO_PER_TAO  # rao -> TAO
    active = arr("active", dtype=bool)
    vpermit = arr("validator_permit", dtype=bool)
    n = int(stakes.shape[0])
    if active.shape[0] != n:
        active = np.zeros(n, dtype=bool)
    if vpermit.shape[0] != n:
        vpermit = np.zeros(n, dtype=bool)

    total_stake = float(stakes.sum()) if n else 0.0
    if n and total_stake > 0:
        shares = np.sort(stakes / total_stake)[::-1]
        top1 = float(shares[:1].sum())
        top3 = float(shares[:3].sum())
        top10 = float(shares[:10].sum())
        hhi = float((shares ** 2).sum())
        eff_stakers = float(1.0 / hhi) if hhi > 0 else 0.0
    else:
        top1 = top3 = top10 = hhi = eff_stakers = 0.0

    is_validator = vpermit
    is_active = active
    n_validators = int(is_validator.sum())
    n_active_validators = int((is_validator & is_active).sum())
    validator_stake = float(stakes[is_validator].sum()) if n else 0.0
    if n_validators and validator_stake > 0:
        vshares = np.sort(stakes[is_validator] / validator_stake)[::-1]
        v_top3 = float(vshares[:3].sum())
    else:
        v_top3 = 0.0

    return {
        "neurons": n,
        "validators": n_validators,
        "active_validators": n_active_validators,
        "miners": int(n - n_validators),
        "active_neurons": int(is_active.sum()),
        # The chain's per-neuron total_stake is denominated in TAO on the
        # root subnet and in the subnet's own alpha elsewhere (unit-aware
        # Balance in SDK v11) — hence the neutral name + explicit unit.
        "total_stake_units": round(total_stake, 4),
        "validator_stake_units": round(validator_stake, 4),
        "top1_stake_share": round(top1, 6),
        "top3_stake_share": round(top3, 6),
        "top10_stake_share": round(top10, 6),
        "top3_validator_stake_share": round(v_top3, 6),
        "stake_hhi": round(hhi, 6),
        "effective_stakers": round(eff_stakers, 2),
    }


def emission_tao_per_block(mg: dict, price: float | None) -> float:
    """TAO-denominated emission flowing to a subnet per block.

    dTAO injects alpha into each subnet's pool (``alpha_in_emission``) and
    pays alpha out to neurons (``alpha_out_emission``), plus a small direct
    TAO flow (``tao_in_emission``). Valuing the alpha legs at the spot
    price makes subnets comparable. The root subnet (netuid 0) has no pool;
    its emission is the sum of its neurons' per-tempo emission, in TAO.
    """
    tao_in_em = _rao(mg.get("tao_in_emission", 0))
    alpha_em = _rao(mg.get("alpha_in_emission", 0)) + _rao(mg.get("alpha_out_emission", 0))
    if mg.get("netuid") == 0:
        tempo = max(int(mg.get("tempo") or 1), 1)
        neuron_em = sum(float(x) for x in (mg.get("emission") or [])) / RAO_PER_TAO
        return round(neuron_em / tempo, 9)
    return round(tao_in_em + alpha_em * (price or 0.0), 9)


def taostats_names() -> dict:
    """Optional enrichment: subnet names from the Taostats API.

    Only used when TAOSTATS_API_KEY is present in the environment, and only
    to fill names the chain itself does not provide. Any failure is
    swallowed — the tool is fully functional keyless.
    """
    key = os.environ.get("TAOSTATS_API_KEY")
    if not key:
        return {}
    try:
        import urllib.request

        req = urllib.request.Request(
            "https://api.taostats.io/api/subnet/latest/v1?limit=200",
            headers={"Authorization": key, "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        names = {}
        for row in rows or []:
            netuid = row.get("netuid")
            name = row.get("subnet_name") or row.get("name")
            if netuid is not None and name:
                names[int(netuid)] = str(name)
        return names
    except Exception:
        return {}


def collect(network: str = "finney", limit: int | None = None,
            with_metagraphs: bool = True, out_file: Path = SNAPSHOT_FILE) -> dict:
    """Run one snapshot. Returns a small summary dict."""
    import bittensor as bt

    ts = _now_iso()
    client = bt.SyncClient(network=network)
    block = int(client.block)

    infos = client.read("subnets")
    try:
        prices = client.read("alpha_prices") or {}
    except Exception:
        prices = {}
    if limit:
        infos = infos[:limit]

    names = taostats_names()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    errors = []
    with open(out_file, "a", encoding="utf-8") as fh:
        for info in infos:
            netuid = int(info.netuid)
            rec = {
                "ts": ts,
                "network": network,
                "block": block,
                "netuid": netuid,
                "name": names.get(netuid),
                "tempo": getattr(info, "tempo", None),
                "burn_tao": round(_balance_tao(getattr(info, "burn", 0)), 6),
                "lifecycle_state": str(
                    getattr(getattr(info, "state", ""), "value",
                            getattr(info, "state", ""))
                ),
                "pool_emission_enabled": bool(
                    getattr(info, "pool_emission_enabled", False)
                ),
                "emission_tao_per_block": None,
                "alpha_price_tao": None,
                "tao_in_pool_tao": None,
                "alpha_in_pool": None,
                "metagraph": None,
            }
            if with_metagraphs:
                try:
                    mg = client.read("metagraph", netuid=netuid)
                    if mg is not None:
                        price = prices.get(netuid)
                        if price is None and mg.get("alpha_in"):
                            price = (mg["tao_in"] / mg["alpha_in"])
                        rec.update({
                            "name": mg.get("name") or rec["name"],
                            "symbol": mg.get("symbol"),
                            "tempo": mg.get("tempo", rec["tempo"]),
                            "kappa": mg.get("kappa"),
                            "immunity_period": mg.get("immunity_period"),
                            "max_n": mg.get("max_uids"),
                            "registration_allowed": mg.get("registration_allowed"),
                            # Metagraph burn is the live registration burn (rao).
                            "burn_tao": round(_rao(mg.get("burn", 0)), 6),
                            "alpha_price_tao": (
                                round(float(price), 9) if price is not None else None
                            ),
                            "tao_in_pool_tao": round(_rao(mg.get("tao_in", 0)), 4),
                            "alpha_in_pool": round(_rao(mg.get("alpha_in", 0)), 4),
                            "emission_tao_per_block": emission_tao_per_block(
                                mg, float(price) if price is not None else None
                            ),
                            "blocks_since_last_step": mg.get("blocks_since_last_step"),
                        })
                        rec["metagraph"] = summarize_metagraph(mg, block, netuid)
                        rec["metagraph"]["stake_unit"] = (
                            "TAO" if netuid == 0 else "alpha"
                        )
                except Exception as exc:  # one bad subnet must not kill the run
                    errors.append({"netuid": netuid, "error": str(exc)[:200]})
            fh.write(json.dumps(rec) + "\n")
            written += 1

    return {
        "ts": ts,
        "network": network,
        "block": block,
        "subnets_written": written,
        "metagraph_errors": errors,
        "file": str(out_file),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="SubnetPulse snapshot collector")
    ap.add_argument("--network", default=os.environ.get("SUBTENSOR_NETWORK", "finney"),
                    help="finney (mainnet, default), test, or local")
    ap.add_argument("--limit", type=int, default=None,
                    help="only snapshot the first N subnets (testing)")
    ap.add_argument("--no-metagraphs", action="store_true",
                    help="skip per-subnet metagraph aggregation (faster, thinner)")
    args = ap.parse_args(argv)

    t0 = time.time()
    summary = collect(network=args.network, limit=args.limit,
                      with_metagraphs=not args.no_metagraphs)
    summary["elapsed_s"] = round(time.time() - t0, 1)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
