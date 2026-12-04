"""SubnetPulse dashboard — zero-dependency web UI (Python stdlib only).

Serves a sortable subnet health table, per-subnet detail pages, and the
alert feed, all rendered from logs/snapshots.jsonl + logs/scores.jsonl +
logs/alerts.jsonl. Everything is labelled as read-only mainnet chain data
with the snapshot timestamp it came from.

Usage:
    python -m subnetpulse.dashboard [--port 4322]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .analyze import load_rounds, score_round

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
SNAPSHOT_FILE = LOG_DIR / "snapshots.jsonl"
ALERT_FILE = LOG_DIR / "alerts.jsonl"

CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;background:#0b0f14;color:#dbe4ee}
header{padding:18px 24px;background:#101722;border-bottom:1px solid #1e2a3a}
h1{margin:0;font-size:22px} h1 span{color:#5eead4}
.sub{color:#8fa3b8;font-size:13px;margin-top:4px}
main{padding:20px 24px;max-width:1280px;margin:0 auto}
table{width:100%;border-collapse:collapse;font-size:13px;background:#101722;border:1px solid #1e2a3a}
th,td{padding:7px 9px;border-bottom:1px solid #1a2534;text-align:right;white-space:nowrap}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
th{cursor:pointer;color:#9fb4c9;user-select:none} th:hover{color:#fff}
a{color:#7dd3fc;text-decoration:none} a:hover{text-decoration:underline}
.band{padding:1px 8px;border-radius:9px;font-size:12px}
.healthy{background:#064e3b;color:#6ee7b7}.watch{background:#3f3003;color:#fcd34d}
.strained{background:#4a2403;color:#fdba74}.critical{background:#4c0519;color:#fda4af}
.no-data{background:#26303d;color:#9fb4c9}
.alerts{margin-top:26px} .alert{border:1px solid #1e2a3a;border-left:4px solid #f59e0b;background:#101722;
padding:9px 12px;margin-bottom:8px;font-size:13px;border-radius:4px}
.alert.critical{border-left-color:#f43f5e}.alert .rule{font-weight:600;color:#fda4af}
.alert.warning .rule{color:#fcd34d}.alert .meta{color:#8fa3b8;font-size:12px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.card{background:#101722;border:1px solid #1e2a3a;border-radius:8px;padding:12px 16px;min-width:130px}
.card .n{font-size:22px;font-weight:700}.card .l{color:#8fa3b8;font-size:12px}
.kv{display:grid;grid-template-columns:230px 1fr;gap:4px 14px;font-size:14px;max-width:760px}
.kv dt{color:#8fa3b8}.kv dd{margin:0}
footer{color:#63768c;font-size:12px;padding:16px 24px}
"""


def _esc(x) -> str:
    return html.escape("" if x is None else str(x))


def _fmt(x, digits=2, suffix=""):
    if x is None:
        return "—"
    try:
        return f"{float(x):,.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return _esc(x)


def _pct(x, digits=1):
    if x is None:
        return "—"
    return f"{float(x) * 100:.{digits}f}%"


def load_state():
    rounds = load_rounds(SNAPSHOT_FILE)
    if not rounds:
        return None
    latest = rounds[-1]
    prev = rounds[-2] if len(rounds) > 1 else None
    scores = {s["netuid"]: s for s in score_round(latest, prev)}
    # History of scores per subnet for the detail view.
    history: dict[int, list[dict]] = {}
    p = None
    for rnd in rounds:
        for s in score_round(rnd, p):
            history.setdefault(s["netuid"], []).append(s)
        p = rnd
    alerts = []
    if ALERT_FILE.exists():
        with open(ALERT_FILE, encoding="utf-8") as fh:
            alerts = [json.loads(l) for l in fh if l.strip()]
    alerts.sort(key=lambda a: a["ts"], reverse=True)
    return {"latest": latest, "rounds": rounds, "scores": scores,
            "history": history, "alerts": alerts}


def page_index(state) -> str:
    latest = state["latest"]
    scores = state["scores"]
    records = latest["records"]
    scored = [s for s in scores.values() if s.get("score") is not None]
    bands = {}
    for s in scores.values():
        bands[s["band"]] = bands.get(s["band"], 0) + 1
    avg = (sum(s["score"] for s in scored) / len(scored)) if scored else 0.0

    cards = "".join(
        f'<div class="card"><div class="n">{n}</div><div class="l">{label}</div></div>'
        for n, label in [
            (len(records), "subnets in snapshot"),
            (f"{avg:.1f}", "mean health score"),
            (bands.get("healthy", 0), "healthy (80+)"),
            (bands.get("watch", 0), "watch (60–79)"),
            (bands.get("strained", 0), "strained (40–59)"),
            (bands.get("critical", 0), "critical (<40)"),
            (len(state["alerts"]), "alerts logged"),
            (len(state["rounds"]), "snapshot rounds"),
        ]
    )

    rows = []
    for netuid, rec in sorted(records.items()):
        mg = rec.get("metagraph") or {}
        s = scores.get(netuid, {})
        score = s.get("score")
        rows.append(
            "<tr>"
            f"<td>{netuid}</td>"
            f'<td><a href="/subnet?netuid={netuid}">{_esc(rec.get("name") or "—")}</a></td>'
            f'<td data-v="{score if score is not None else -1}">'
            f'<span class="band {_esc(s.get("band", "no-data"))}">'
            f'{_fmt(score, 1) if score is not None else "no data"}</span></td>'
            f"<td>{_pct(s.get('emission_share'), 2)}</td>"
            f"<td>{mg.get('validators', '—')}</td>"
            f"<td>{mg.get('active_validators', '—')}</td>"
            f"<td>{mg.get('neurons', '—')}</td>"
            f"<td>{_pct(mg.get('top3_validator_stake_share'), 1)}</td>"
            f"<td>{_fmt(mg.get('total_stake_units'), 0)}</td>"
            f"<td>{_fmt(rec.get('burn_tao'), 4)}</td>"
            f"<td>{rec.get('tempo', '—')}</td>"
            "</tr>"
        )

    alert_html = "".join(
        f'<div class="alert {_esc(a["severity"])}"><span class="rule">{_esc(a["rule"])}</span> '
        f'netuid {a["netuid"]} — {_esc(a["detail"])} '
        f'<span class="meta">{_esc(a["ts"])}</span></div>'
        for a in state["alerts"][:40]
    ) or '<p class="sub">No alerts yet. Alerts appear once snapshots exist (some rules need two rounds).</p>'

    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>SubnetPulse — Bittensor subnet health</title><style>{CSS}</style></head>
<body><header><h1>Subnet<span>Pulse</span></h1>
<div class="sub">Bittensor subnet health &amp; anomaly monitoring · read-only mainnet
({ _esc(latest.get('network')) }) chain data · snapshot {_esc(latest['ts'])} ·
block {_esc(latest.get('block'))} · scores recomputed from stored snapshots</div></header>
<main><div class="cards">{cards}</div>
<table id="t"><thead><tr>
<th>NetUID</th><th>Name</th><th>Health</th><th>Emission share</th><th>Validators</th>
<th>Active val.</th><th>Neurons</th><th>Top-3 val. stake</th><th>Total stake (α/τ)</th>
<th>Burn (τ)</th><th>Tempo</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
<div class="alerts"><h2>Alert feed</h2>{alert_html}</div></main>
<footer>SubnetPulse is a read-only monitoring tool built for the 2026 Bittensor Global
Hackathon (Track 2). It never connects a wallet and never signs anything. Health score
formula is documented in the project README.</footer>
<script>
document.querySelectorAll('#t th').forEach((th,i)=>th.onclick=()=>{{
 const tb=th.closest('table').tBodies[0];const rows=[...tb.rows];
 const num=i>=2;const dir=th.dataset.d=-(th.dataset.d||-1);
 rows.sort((a,b)=>{{let x=a.cells[i].dataset.v??a.cells[i].innerText,
 y=b.cells[i].dataset.v??b.cells[i].innerText;
 return (num?parseFloat(x)-parseFloat(y):x.localeCompare(y))*dir}});
 rows.forEach(r=>tb.appendChild(r));}});
</script></body></html>"""


def page_subnet(state, netuid: int) -> str:
    rec = state["latest"]["records"].get(netuid)
    if rec is None:
        return "<h1>Unknown netuid</h1>"
    mg = rec.get("metagraph") or {}
    s = state["scores"].get(netuid, {})
    hist_rows = "".join(
        f"<tr><td>{_esc(h['ts'])}</td><td>{_fmt(h.get('score'), 1)}</td>"
        f"<td>{_esc(h.get('band'))}</td><td>{_pct(h.get('emission_share'), 2)}</td></tr>"
        for h in reversed(state["history"].get(netuid, []))
    )
    comp = s.get("components") or {}
    comp_rows = "".join(
        f"<dt>{_esc(k.replace('_', ' '))}</dt><dd>{_fmt(v, 1) if v is not None else 'insufficient data'}</dd>"
        for k, v in comp.items()
    )
    kv = [
        ("Name", rec.get("name") or "—"),
        ("Health score", f"{_fmt(s.get('score'), 1)} ({_esc(s.get('band'))})"),
        ("Emission share of network", _pct(s.get("emission_share"), 3)),
        ("Emission (τ / block)", _fmt(rec.get("emission_tao_per_block"), 6)),
        ("Registration burn (τ)", _fmt(rec.get("burn_tao"), 6)),
        ("Tempo (blocks)", rec.get("tempo")),
        ("Kappa (consensus threshold)", rec.get("kappa")),
        ("Immunity period (blocks)", rec.get("immunity_period")),
        ("Alpha price (τ)", _fmt(rec.get("alpha_price_tao"), 6)),
        ("TAO in pool (τ)", _fmt(rec.get("tao_in_pool_tao"), 2)),
        ("Neurons / validators / miners",
         f"{mg.get('neurons', '—')} / {mg.get('validators', '—')} / {mg.get('miners', '—')}"),
        ("Active validators", mg.get("active_validators", "—")),
        ("Active neurons", mg.get("active_neurons", "—")),
        ("Total stake (chain total_stake, α units; τ on root)",
         _fmt(mg.get("total_stake_units"), 2)),
        ("Top-1 / top-3 / top-10 stake share",
         f"{_pct(mg.get('top1_stake_share'))} / {_pct(mg.get('top3_stake_share'))} / {_pct(mg.get('top10_stake_share'))}"),
        ("Top-3 validator stake share", _pct(mg.get("top3_validator_stake_share"))),
        ("Stake HHI / effective stakers",
         f"{_fmt(mg.get('stake_hhi'), 4)} / {_fmt(mg.get('effective_stakers'), 1)}"),
    ]
    kv_html = "".join(f"<dt>{_esc(k)}</dt><dd>{_esc(v)}</dd>" for k, v in kv)
    alerts = [a for a in state["alerts"] if a["netuid"] == netuid]
    alert_html = "".join(
        f'<div class="alert {_esc(a["severity"])}"><span class="rule">{_esc(a["rule"])}</span> '
        f'{_esc(a["detail"])} <span class="meta">{_esc(a["ts"])}</span></div>'
        for a in alerts[:20]
    ) or '<p class="sub">No alerts for this subnet.</p>'
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Subnet {netuid} — SubnetPulse</title><style>{CSS}</style></head>
<body><header><h1>Subnet {netuid} · {_esc(rec.get('name') or '')}</h1>
<div class="sub"><a href="/">← all subnets</a> · read-only mainnet data ·
snapshot {_esc(state['latest']['ts'])}</div></header>
<main><h2>Health components</h2><dl class="kv">{comp_rows}</dl>
<h2>Latest snapshot</h2><dl class="kv">{kv_html}</dl>
<h2>Score history</h2><table><thead><tr><th>Snapshot</th><th>Health</th>
<th>Band</th><th>Emission share</th></tr></thead><tbody>{hist_rows}</tbody></table>
<div class="alerts"><h2>Alerts</h2>{alert_html}</div></main></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep stdout clean
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        state = load_state()
        if state is None:
            body = ("<h1>No snapshots yet</h1><p>Run "
                    "<code>python -m subnetpulse.cli scan</code> first.</p>")
            return self._send(body)
        if parsed.path == "/":
            return self._send(page_index(state))
        if parsed.path == "/subnet":
            netuid = int(parse_qs(parsed.query).get("netuid", ["-1"])[0])
            return self._send(page_subnet(state, netuid))
        if parsed.path == "/api/state":
            payload = {
                "snapshot_ts": state["latest"]["ts"],
                "network": state["latest"].get("network"),
                "block": state["latest"].get("block"),
                "scores": state["scores"],
                "alerts": state["alerts"][:100],
            }
            return self._send(json.dumps(payload, indent=2),
                              content_type="application/json")
        return self._send("<h1>404</h1>", status=404)

    def _send(self, body: str, status: int = 200,
              content_type: str = "text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="SubnetPulse dashboard")
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("SUBNETPULSE_PORT", "4322")))
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"SubnetPulse dashboard on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
