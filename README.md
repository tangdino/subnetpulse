# SubnetPulse — Bittensor Subnet Health & Anomaly Monitor

> Taostats shows you the network. **SubnetPulse tells you when something is wrong.**

SubnetPulse gives subnet owners, validators, and TAO holders a single health
view over **every** Bittensor subnet: validator/miner counts, stake
concentration, emission share, registration burn, tempo and pool state — plus
a computed **health score (0–100)** per subnet and an **anomaly alert feed**
that fires when a subnet's incentive structure starts to rot.

Built for the **2026 Bittensor Global Hackathon — Track 2 (Developer Tools &
Infrastructure)**. The project is brand new, built during the hackathon
window (from 4 Dec 2026); nothing in this repository predates the event.

**Read-only by design.** SubnetPulse queries public chain state through the
Python `bittensor` SDK. It never creates a wallet, never loads a key, and
never signs or sends a transaction. There is nothing to fund and nothing to
lose.

---

## Quick start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# One-shot scan: snapshot every subnet, score health, emit alerts
.venv/bin/python -m subnetpulse.cli scan

# Dashboard (sortable table, per-subnet detail, alert feed)
.venv/bin/python -m subnetpulse.cli serve        # http://localhost:4322

# Re-run analysis over stored snapshots at any time
.venv/bin/python -m subnetpulse.cli analyze
```

Individual pieces:

```bash
.venv/bin/python -m subnetpulse.collect [--network finney] [--limit N]
.venv/bin/python -m subnetpulse.analyze
.venv/bin/python -m subnetpulse.dashboard [--port 4322]
```

Snapshots accumulate in `logs/snapshots.jsonl` (one JSON line per subnet per
run), scores in `logs/scores.jsonl`, alerts in `logs/alerts.jsonl`. Run the
scan on a schedule (cron, systemd timer) and SubnetPulse becomes a time
series: the second and later rounds unlock emission-stability scoring,
emission-swing alerts, burn-spike alerts, and health-drop alerts.

**No API key is required.** If `TAOSTATS_API_KEY` is present in the
environment, SubnetPulse uses Taostats only to fill in subnet names the
chain itself doesn't provide (see `.env.example`). Every score and alert is
computed from chain data alone.

## What it collects (per subnet, per snapshot)

From the SDK v11 read registry (`subnets`, `metagraph`, `alpha_prices`)
against the public finney endpoint:

- Identity & lifecycle: name, symbol, lifecycle state, tempo, kappa,
  immunity period, registration open/closed, max UIDs
- Registration burn (the live cost of registering a neuron)
- dTAO pool state: alpha spot price, TAO in pool, alpha in pool
- Emission: TAO-denominated emission per block (see "Emission accounting"
  below) and the subnet's share of network emission
- Metagraph aggregates: neuron / validator / miner counts, chain-flagged
  active validators and neurons, total stake, top-1/3/10 stake shares,
  top-3 **validator** stake share, stake HHI and the effective number of
  stakers (1/HHI)

## The health score

Four components, each 0–100, weighted and combined. The full formula lives
in `subnetpulse/health.py` and is deliberately auditable — a score nobody
can recompute is worthless.

| Component | Weight | What it measures |
|---|---|---|
| Validator participation | 30% | active validators ÷ validators, scaled down when a subnet has very few validators at all (full breadth credit at ≥16) |
| Stake decentralization | 30% | top-3 validator stake share (calibrated: 0.50 → ~full marks, 0.97 → ~zero) blended with effective number of stakers |
| Emission stability | 20% | how much the subnet's share of network emission moved since the previous snapshot (needs ≥2 rounds; weights renormalise until then, and the output says so) |
| Network activity | 20% | share of registered neurons the chain flags active this epoch, on a square-root curve with full marks at 25% |

Bands: **80–100 healthy · 60–79 watch · 40–59 strained · 0–39 critical.**

### Calibration honesty

The first version of this formula scored almost every subnet "critical",
because Bittensor's real distribution is harsher than intuition suggests
(measured live, Dec 2026):

- Even major subnets run **top-3 validator stake shares of 0.75–0.95** — a
  handful of large staking providers dominate weight-setting stake almost
  everywhere. The decentralization leg is therefore anchored to that
  reality instead of to an imaginary uniform network.
- Registration is permissionless, so **UID squatting is endemic**: top
  subnets run only ~5–10% epoch-active UIDs. The activity leg uses a
  square-root curve so that a genuinely abandoned subnet (≈0%) still
  scores ≈0 while a normal subnet isn't buried.
- A long tail of subnets has **one validator, or none active**. Those
  score near zero — correctly. They are the deregistration candidates
  this tool exists to surface.

### How to read this — what each signal says about incentive health

- **Validator participation** is the subnet's heartbeat. Validators set the
  weights that decide who gets paid; if they stop showing up, the
  incentive mechanism is running on autopilot or not at all. A subnet can
  have hundreds of miners and still be brain-dead.
- **Stake decentralization** is capture risk. Weight-setting power follows
  stake; when three validators hold >90% of it, the subnet's "decentralized
  consensus" is three parties who can collude, censor miners, or simply
  all go offline at once. The effective-stakers number (1/HHI) translates
  the same idea into "how many equal-sized stakers would this be?".
- **Emission stability** is incentive predictability. Miners make
  capital decisions (GPUs, time) against expected emission; a subnet whose
  share of network emission whipsaws is telling miners their income is a
  lottery — and in dTAO, emission share follows price, so a swing is often
  the first visible symptom of a pool draining.
- **Network activity** is UID hygiene. Every squatted UID is a slot a
  productive miner can't use, and a subnet full of dead registrations is
  paying its registration burn into a void. Owners who prune and recruit
  keep this number up; abandoned subnets let it rot to zero.
- **Registration burn** is the subnet's admission price. A spiking burn
  means demand to enter (or an attack making entry expensive); a burn at
  the floor on a subnet with no active validators means nobody wants in
  at any price.

## Alerts

Appended to `logs/alerts.jsonl`, de-duplicated per round:

| Rule | Severity | Fires when |
|---|---|---|
| `NO_VALIDATORS` | critical | neurons exist but zero validator-permit neurons |
| `NO_ACTIVE_VALIDATORS` | critical | validators exist, none active |
| `TOP3_STAKE_CONCENTRATION` | warning ≥ 0.85, critical ≥ 0.95 | top-3 validators' share of validator stake |
| `LOW_PARTICIPATION` | warning | < 2% of registered neurons active |
| `EMISSION_SWING` | warning | emission share moved ≥ 0.5 pp or ≥ 25% relative between rounds |
| `BURN_SPIKE` | warning | registration burn up ≥ 50% between rounds |
| `HEALTH_DROP` | warning | health score fell ≥ 10 points between rounds |
| `HEALTH_CRITICAL` | critical | health score < 40 |

## Emission accounting

dTAO injects alpha into each subnet's pool (`alpha_in_emission`), pays
alpha out to neurons (`alpha_out_emission`), and moves a small direct TAO
flow (`tao_in_emission`). SubnetPulse values the alpha legs at the spot
alpha price so subnets are comparable in TAO terms:
`emission_τ/block = tao_in_emission + (alpha_in + alpha_out emission) × price`.
The root subnet has no pool; its emission is the sum of its neurons'
per-tempo emission (already TAO). A subnet's **emission share** is its
TAO-denominated emission divided by the network total for that round.

## Architecture

```
subnetpulse/
  collect.py    snapshot collector (SDK reads -> logs/snapshots.jsonl)
  health.py     the health-score formula (single source of truth)
  analyze.py    round scoring + alert rules (-> logs/scores.jsonl, logs/alerts.jsonl)
  dashboard.py  zero-dependency stdlib web UI on :4322 (table / detail / alert feed / JSON API)
  cli.py        scan | analyze | serve
```

The dashboard is pure Python stdlib (`http.server`) — if you can run the
collector, you can run the UI. `GET /api/state` exposes the latest scores
and alerts as JSON for downstream tooling.

## Limitations (stated plainly)

- Snapshots are point-in-time; between rounds the dashboard shows the
  latest stored round and labels it with its timestamp and block.
- `total_stake` is the chain's own per-neuron figure, denominated in TAO
  on the root subnet and in the subnet's alpha elsewhere (SDK v11
  unit-aware balances); shares computed from it are unit-consistent
  within a subnet, and the dashboard labels the unit.
- Emission stability, swings, spikes, and health drops need ≥2 snapshot
  rounds by construction.

## License

MIT — see `LICENSE`. Copyright (c) 2026 Dinglong Tang.
