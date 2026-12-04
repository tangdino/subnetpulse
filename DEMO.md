# SubnetPulse — demo script outline (≤ 3 minutes)

Target runtime ≈ 2:30. Screen: terminal + browser side by side.
Pre-stage before recording: venv installed, one snapshot round already in
`logs/` so the second (live) scan unlocks emission-stability scoring.

---

**0:00–0:20 — The problem (dashboard, full table)**
> "Bittensor has 130+ subnets, and every one of them is an incentive
> machine that can quietly break — validators stop showing up, stake
> concentrates into three hands, emission share whipsaws. Taostats shows
> you the network. SubnetPulse tells you when something is wrong."

**0:20–0:50 — One scan, whole network (terminal)**
Run `python -m subnetpulse.cli scan`.
> "One command snapshots every subnet straight from the chain — no
> wallet, no API key, read-only. Validators, stake concentration,
> emission share, registration burn — scored and stored as a time
> series."

Show the summary: subnets snapshotted, health band counts, lowest-health
subnets, critical alerts.

**0:50–1:40 — The health score (dashboard → a strained subnet's detail page)**
Click into a low-scoring subnet.
> "Every subnet gets a health score from four components: validator
> participation, stake decentralization, emission stability, and network
> activity. This one is critical — and here's exactly why: its top three
> validators hold over 95% of weight-setting stake, and only a handful
> of its 256 registered UIDs are actually active. That's not a chart,
> that's a capture risk with a number on it."

Show the component breakdown and the score history table.

**1:40–2:15 — Alerts (dashboard alert feed)**
> "And it doesn't just score — it watches. No active validators, stake
> concentration past 95%, emission share swinging between rounds, burn
> spikes, health dropping ten points — each one lands in the alert feed
> with the numbers attached, ready to pipe into whatever ops channel a
> subnet team already uses."

**2:15–2:30 — Close**
> "SubnetPulse: open-source, zero keys, zero funds at risk — a health
> monitor for the whole Bittensor network, built for the people who run
> it. Thank you."

---

Recording notes:
- Use real mainnet data throughout (no fixtures); the dashboard header
  shows the snapshot timestamp and block as provenance.
- If a second scan is run live, emission-stability components visibly
  populate — a good "it really works" beat; keep the terminal font large.
