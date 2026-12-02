"""Draw the README's animated graphics (SVG) from the pipeline's real table names.

    python scripts/make_readme_assets.py

- docs/assets/pipeline.svg   the medallion graph: landing -> bronze -> silver -> gold -> phone
- docs/assets/phone.svg      what lands on the phone (synthetic numbers, never real data)
- docs/assets/daily.svg      one morning, from the 7 AM run to the 9:07 check

The motion is CSS inside each SVG, so it plays in a GitHub README, where scripts
can't run; viewers who ask for reduced motion get the finished picture.
Standard library only. tests/test_readme_assets.py fails if a file goes stale.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets"
README = ROOT / "README.md"
SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
MONO = "ui-monospace, 'SF Mono', Menlo, Consolas, monospace"
BG, PANEL, LINE, TEXT, MUTED = "#0d1117", "#161b22", "#30363d", "#e6edf3", "#8b949e"
OK = "#3fb950"
LAYER = {"landing": "#8b949e", "bronze": "#cd7f32", "silver": "#c0c7d0", "gold": "#e3b341",
         "phone": "#bc8cff"}
# Reduced motion shows each picture in its finished state, not its first frame.
REDUCE = ("@media (prefers-reduced-motion: reduce) { * { animation: none !important; "
          "opacity: 1 !important; transform: none !important; } "
          ".flow { stroke-dasharray: none !important; } "
          ".ring { stroke-dasharray: 344 465 !important; } "
          ".seg { stroke-dashoffset: 0 !important; } }")

# The pipeline, as deployed: (column, layer, title, subtitle)
SILVER = ["silver_daily_summary", "silver_sleep", "silver_hrv", "silver_training_readiness",
          "silver_activities"]
NODE_W, NODE_H = 232, 52


def _svg(w: int, h: int, label: str, style: str, body: list[str]) -> str:
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" '
        f'height="{h}" role="img" aria-label="{escape(label)}">',
        f"<style>{style}\n{REDUCE}</style>",
        *body,
        "</svg>",
    ]) + "\n"


def _node(x: float, y: float, title: str, sub: str, layer: str, delay: float,
          check: bool = True) -> str:
    color = LAYER[layer]
    parts = [
        f'<g class="node" style="animation-delay:{delay:.2f}s">',
        f'<rect x="{x}" y="{y}" width="{NODE_W}" height="{NODE_H}" rx="10" fill="{PANEL}" '
        f'stroke="{LINE}"/>',
        f'<rect x="{x}" y="{y}" width="{NODE_W}" height="3" rx="1.5" fill="{color}"/>',
        f'<text class="t" x="{x + 14}" y="{y + 23}">{escape(title)}</text>',
        f'<text class="s" x="{x + 14}" y="{y + 40}">{escape(sub)}</text>',
    ]
    if check:
        cx, cy = x + NODE_W - 18, y + 19
        parts.append(
            f'<g class="ok" style="animation-delay:{delay + 1.6:.2f}s">'
            f'<circle cx="{cx}" cy="{cy}" r="7.5" fill="none" stroke="{OK}" stroke-width="1.6"/>'
            f'<path d="M{cx - 3.4} {cy + 0.2} l2.4 2.4 l4.4 -4.8" fill="none" stroke="{OK}" '
            f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></g>')
    parts.append("</g>")
    return "".join(parts)


def _edge(x1: float, y1: float, x2: float, y2: float, color: str, delay: float) -> str:
    mid = (x1 + x2) / 2
    d = f"M{x1} {y1} C{mid} {y1} {mid} {y2} {x2 - 6} {y2}"
    return (f'<path class="wire" d="{d}" style="animation-delay:{delay:.2f}s"/>'
            f'<path class="flow" d="{d}" stroke="{color}" style="animation-delay:{delay:.2f}s, '
            f'{delay + 0.6:.2f}s"/>'
            f'<path d="M{x2 - 7} {y2 - 4} L{x2} {y2} L{x2 - 7} {y2 + 4}" fill="none" '
            f'stroke="{LINE}" stroke-width="1.4"/>')


def pipeline() -> str:
    w, h = 1340, 580
    xs = [30, 310, 590, 880, 1160]  # landing, bronze, silver, gold, phone
    top, gap = 128, 74
    mid = top + 2 * gap  # the middle silver row
    style = "\n".join([
        f"  .t {{ font: 600 14px {SANS}; fill: {TEXT}; }}",
        f"  .s {{ font: 400 11.5px {MONO}; fill: {MUTED}; }}",
        f"  .h {{ font: 700 12px {SANS}; letter-spacing: .14em; }}",
        f"  .cap {{ font: 400 13px {SANS}; fill: {MUTED}; }}",
        f"  .lbl {{ font: 500 11px {MONO}; fill: {MUTED}; }}",
        f"  .wire {{ fill: none; stroke: {LINE}; stroke-width: 1.4; opacity: 0;",
        "           animation: show .4s ease-out forwards; }",
        "  .flow { fill: none; stroke-width: 2.2; stroke-linecap: round; opacity: 0;",
        "          stroke-dasharray: 2 16;",
        "          animation: show .4s ease-out forwards, run 1.6s linear infinite; }",
        "  .node { opacity: 0; animation: rise .7s cubic-bezier(.2,.8,.2,1) forwards; }",
        "  .ok { opacity: 0; transform-box: fill-box; transform-origin: center;",
        "        animation: pop .45s cubic-bezier(.3,1.6,.5,1) forwards; }",
        "  .pulse { transform-box: fill-box; transform-origin: center;",
        "           animation: pulse 2.4s ease-in-out 3s infinite; }",
        "  @keyframes show { to { opacity: 1; } }",
        "  @keyframes run { to { stroke-dashoffset: -36; } }",
        "  @keyframes rise { from { opacity: 0; transform: translateY(10px); }",
        "                    to { opacity: 1; transform: none; } }",
        "  @keyframes pop { from { opacity: 0; transform: scale(.3); }",
        "                   to { opacity: 1; transform: scale(1); } }",
        "  @keyframes pulse { 50% { transform: scale(1.06); } }",
    ])
    body = [f'<rect width="{w}" height="{h}" rx="16" fill="{BG}"/>']
    # grid dots, like a canvas
    body.append('<defs><pattern id="dots" width="22" height="22" patternUnits="userSpaceOnUse">'
                f'<circle cx="1" cy="1" r="1" fill="{LINE}" opacity=".55"/></pattern></defs>')
    body.append(f'<rect x="12" y="12" width="{w - 24}" height="{h - 24}" rx="12" '
                'fill="url(#dots)"/>')
    heads = [("LANDING", "landing", "JSON files from the 7 AM ingest"),
             ("BRONZE", "bronze", "Auto Loader · raw, append-only"),
             ("SILVER", "silver", "Auto CDC · typed, versioned"),
             ("GOLD", "gold", "materialized views"),
             ("ON YOUR PHONE", "phone", "notify task · Pushover")]
    for (label, layer, sub), x in zip(heads, xs, strict=True):
        body.append(f'<text class="h" x="{x}" y="52" fill="{LAYER[layer]}">{label}</text>')
        body.append(f'<text class="lbl" x="{x}" y="72">{sub}</text>')
    body.append(f'<line x1="30" y1="90" x2="{w - 30}" y2="90" stroke="{LINE}"/>')

    edges, nodes = [], []
    land_y, bronze_y = mid, mid
    nodes.append(_node(xs[0], land_y, "landing/", "UC Volume · JSON", "landing", 0.0,
                       check=False))
    nodes.append(_node(xs[1], bronze_y, "bronze_garmin_raw", "streaming · append-only",
                       "bronze", 0.15))
    edges.append(_edge(xs[0] + NODE_W, land_y + 26, xs[1], bronze_y + 26, LAYER["bronze"], 0.4))
    for i, name in enumerate(SILVER):
        y = top + i * gap
        nodes.append(_node(xs[2], y, name, "SCD type 2" if i < 4 else "SCD type 1",
                           "silver", 0.3 + 0.06 * i))
        edges.append(_edge(xs[1] + NODE_W, bronze_y + 26, xs[2], y + 26, LAYER["silver"],
                           0.6 + 0.06 * i))
        edges.append(_edge(xs[2] + NODE_W, y + 26, xs[3], mid + 26, LAYER["gold"],
                           0.9 + 0.06 * i))
    nodes.append(_node(xs[3], mid, "gold_daily_recovery", "materialized view", "gold", 0.6))
    score_y = mid - 2 * gap
    nodes.append(_node(xs[3], score_y, "gold_recovery_score", "score 1–99 · band",
                       "gold", 0.75))
    edges.append(f'<path class="wire" d="M{xs[3] + NODE_W / 2} {mid} L{xs[3] + NODE_W / 2} '
                 f'{score_y + NODE_H + 6}" style="animation-delay:1.1s"/>'
                 f'<path class="flow" d="M{xs[3] + NODE_W / 2} {mid} L{xs[3] + NODE_W / 2} '
                 f'{score_y + NODE_H + 6}" stroke="{LAYER["gold"]}" '
                 'style="animation-delay:1.1s, 1.7s"/>'
                 f'<path d="M{xs[3] + NODE_W / 2 - 4} {score_y + NODE_H + 13} '
                 f'L{xs[3] + NODE_W / 2} {score_y + NODE_H + 6} '
                 f'L{xs[3] + NODE_W / 2 + 4} {score_y + NODE_H + 13}" fill="none" '
                 f'stroke="{LINE}" stroke-width="1.4"/>')
    # phone: the notify task and the card
    px, py = xs[4] + 10, score_y - 20
    edges.append(_edge(xs[3] + NODE_W, score_y + 26, px, score_y + 26, LAYER["phone"], 1.3))
    nodes.append(
        f'<g class="node" style="animation-delay:1.0s"><g class="pulse">'
        f'<rect x="{px}" y="{py}" width="150" height="250" rx="24" fill="{PANEL}" '
        f'stroke="{LAYER["phone"]}" stroke-width="1.6"/>'
        f'<rect x="{px + 52}" y="{py + 10}" width="46" height="6" rx="3" fill="{LINE}"/>'
        f'<text class="s" x="{px + 75}" y="{py + 40}" text-anchor="middle">7:05 AM</text>'
        f'<circle cx="{px + 75}" cy="{py + 110}" r="40" fill="none" stroke="{LINE}" '
        'stroke-width="9"/>'
        f'<circle cx="{px + 75}" cy="{py + 110}" r="40" fill="none" stroke="{OK}" '
        f'stroke-width="9" stroke-linecap="round" stroke-dasharray="186 252" '
        f'transform="rotate(-90 {px + 75} {py + 110})"/>'
        f'<text x="{px + 75}" y="{py + 117}" text-anchor="middle" '
        f'style="font: 700 22px {SANS}; fill: {TEXT}">74%</text>'
        f'<text class="s" x="{px + 75}" y="{py + 176}" text-anchor="middle">recovery card</text>'
        f'<text class="s" x="{px + 75}" y="{py + 194}" text-anchor="middle">via Pushover</text>'
        "</g></g>")
    body += edges + nodes
    body.append(f'<text class="cap" x="30" y="{h - 26}">Lakeflow declarative pipeline · '
                'Databricks Asset Bundle · runs daily at 7:00 AM America/Chicago · '
                'phone card shows synthetic numbers</text>')
    return _svg(w, h, "The medallion pipeline: landing files flow into bronze, five silver "
                "tables, gold, the recovery score, and a card on the phone", style, body)


def phone() -> str:
    """A lock-screen notification and the card, with synthetic numbers."""
    w, h = 420, 760
    style = "\n".join([
        f"  .sans {{ font-family: {SANS}; }}",
        "  .in { opacity: 0; animation: drop .8s cubic-bezier(.2,.8,.2,1) .6s forwards; }",
        "  .card { opacity: 0; animation: show .7s ease-out 1.6s forwards; }",
        "  .ring { stroke-dasharray: 0 465; animation: fill 1.4s cubic-bezier(.2,.8,.2,1) 2.1s",
        "          forwards; }",
        "  .row { opacity: 0; animation: show .5s ease-out forwards; }",
        "  @keyframes drop { from { opacity: 0; transform: translateY(-24px); }",
        "                    to { opacity: 1; transform: none; } }",
        "  @keyframes show { to { opacity: 1; } }",
        "  @keyframes fill { to { stroke-dasharray: 344 465; } }",  # 74% of 2πr, r = 74
    ])
    green = "#16EC06"
    b = [f'<rect width="{w}" height="{h}" rx="54" fill="#000"/>',
         f'<rect x="10" y="10" width="{w - 20}" height="{h - 20}" rx="46" fill="{BG}" '
         f'stroke="#222" stroke-width="2"/>',
         f'<rect x="{w / 2 - 56}" y="24" width="112" height="30" rx="15" fill="#000"/>',
         f'<text class="sans" x="{w / 2}" y="112" text-anchor="middle" '
         f'style="font-size:58px;font-weight:300;fill:{TEXT}">7:05</text>',
         f'<text class="sans" x="{w / 2}" y="140" text-anchor="middle" '
         f'style="font-size:15px;fill:{MUTED}">Tuesday, a recovered morning</text>',
         # the notification banner
         '<g class="in">',
         f'<rect x="26" y="168" width="{w - 52}" height="118" rx="20" fill="#1c2128" '
         f'stroke="{LINE}"/>',
         '<rect x="42" y="184" width="26" height="26" rx="7" fill="#5b2bd6"/>',
         '<text class="sans" x="55" y="203" text-anchor="middle" '
         'style="font-size:15px;font-weight:700;fill:#fff">G</text>',
         f'<text class="sans" x="78" y="202" style="font-size:13px;fill:{MUTED}">'
         'GARMIN RECOVERY</text>',
         f'<text class="sans" x="{w - 42}" y="202" text-anchor="end" '
         f'style="font-size:13px;fill:{MUTED}">now</text>',
         f'<text class="sans" x="42" y="232" style="font-size:16px;font-weight:700;'
         f'fill:{TEXT}">Recovery 74% · Green</text>',
         f'<text class="sans" x="42" y="254" style="font-size:14px;fill:{TEXT}">'
         'HRV 67 ▲ · RHR 55 ▼ · Resp 14.5 · Sleep 86%</text>',
         f'<text class="sans" x="42" y="274" style="font-size:14px;fill:{MUTED}">'
         'Primed. Go hard: intervals or your long run/ride.</text>',
         "</g>",
         # the card
         '<g class="card">',
         f'<rect x="26" y="304" width="{w - 52}" height="420" rx="20" fill="#101518"/>',
         f'<circle cx="{w / 2}" cy="430" r="74" fill="none" stroke="#2a333a" '
         'stroke-width="16"/>',
         f'<circle class="ring" cx="{w / 2}" cy="430" r="74" fill="none" stroke="{green}" '
         f'stroke-width="16" stroke-linecap="round" transform="rotate(-90 {w / 2} 430)"/>',
         f'<text class="sans" x="{w / 2}" y="440" text-anchor="middle" '
         f'style="font-size:44px;font-weight:800;fill:#fff">74%</text>',
         f'<text class="sans" x="{w / 2}" y="466" text-anchor="middle" '
         f'style="font-size:12px;font-weight:700;letter-spacing:.12em;fill:#fff">RECOVERY</text>',
         "</g>"]
    rows = [("HEART RATE VARIABILITY", "67", "▲", green), ("RESTING HEART RATE", "55", "▼", green),
            ("RESPIRATORY RATE", "14.5", "", MUTED), ("SLEEP PERFORMANCE", "86%", "", MUTED)]
    for i, (label, value, arrow, color) in enumerate(rows):
        y = 540 + i * 34
        b.append(f'<g class="row" style="animation-delay:{2.4 + 0.15 * i:.2f}s">'
                 f'<text class="sans" x="48" y="{y}" style="font-size:12px;font-weight:700;'
                 f'fill:#fff">{label}</text>'
                 f'<text class="sans" x="{w - 76}" y="{y}" text-anchor="end" '
                 f'style="font-size:15px;font-weight:700;fill:#fff">{value}</text>'
                 f'<text class="sans" x="{w - 50}" y="{y}" text-anchor="middle" '
                 f'style="font-size:13px;fill:{color}">{arrow}</text></g>')
    b.append(f'<text class="sans" x="48" y="700" style="font-size:12px;font-weight:700;'
             f'fill:{green}">TODAY · Primed. Go hard.</text>')
    b.append(f'<text class="sans" x="{w / 2}" y="{h - 22}" text-anchor="middle" '
             f'style="font-size:11px;fill:{MUTED}">synthetic example</text>')
    return _svg(w, h, "A phone lock screen with the recovery notification and card: "
                "74 percent, green, synthetic numbers", style, b)


def daily() -> str:
    """One morning as a stepper: three steps a few minutes apart, then the 9:07 check."""
    w, h = 1280, 230
    xs = [170, 470, 770, 1110]  # evenly spaced steps; the gap before 9:07 is dashed
    steps = [
        ("7:00 AM", "Job starts", "ingest the last 7 days from Garmin", "#cd7f32"),
        ("~7:02", "Medallion refresh", "bronze → silver → gold → score", "#e3b341"),
        ("~7:05", "Card on your phone", "notify task → Pushover", "#bc8cff"),
        ("9:07 AM", "Keep-alive check", "starts the job if 7 AM was skipped", OK),
    ]
    style = "\n".join([
        f"  .time {{ font: 600 13px {MONO}; }}",
        f"  .ev {{ font: 600 16px {SANS}; fill: {TEXT}; }}",
        f"  .ds {{ font: 400 13px {SANS}; fill: {MUTED}; }}",
        f"  .gap {{ font: 400 12px {MONO}; fill: {MUTED}; }}",
        "  .seg { stroke-dasharray: 1; stroke-dashoffset: 1;",
        "         animation: draw .7s ease-out forwards; }",
        "  .step { opacity: 0; animation: show .5s ease-out forwards; }",
        "  .dot { transform-box: fill-box; transform-origin: center;",
        "         animation: ping 2.6s ease-out infinite; }",
        "  @keyframes draw { to { stroke-dashoffset: 0; } }",
        "  @keyframes show { to { opacity: 1; } }",
        "  @keyframes ping { 0% { opacity: .7; transform: scale(1); }",
        "                    80%, 100% { opacity: 0; transform: scale(2.6); } }",
    ])
    y = 104
    b = [f'<rect width="{w}" height="{h}" rx="16" fill="{BG}"/>']
    for i in range(3):
        x1, x2 = xs[i] + 12, xs[i + 1] - 12
        dashed = i == 2
        dash = ' stroke-dasharray="2 8"' if dashed else ""
        b.append(f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" stroke="{LINE}" '
                 f'stroke-width="3"{dash}/>')
        if not dashed:
            b.append(f'<line class="seg" pathLength="1" x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" '
                     f'stroke="{steps[i + 1][3]}" stroke-width="3" '
                     f'style="animation-delay:{0.6 + 0.8 * i:.1f}s"/>')
    b.append(f'<text class="gap" x="{(xs[2] + xs[3]) / 2}" y="{y - 12}" '
             'text-anchor="middle">… two hours later …</text>')
    for i, (clock, title, sub, color) in enumerate(steps):
        x = xs[i]
        delay = 0.3 + 0.8 * i
        b.append(f'<g class="step" style="animation-delay:{delay:.1f}s">'
                 f'<circle class="dot" cx="{x}" cy="{y}" r="9" fill="{color}" '
                 f'style="animation-delay:{delay + 0.6:.1f}s"/>'
                 f'<circle cx="{x}" cy="{y}" r="9" fill="{BG}" stroke="{color}" '
                 'stroke-width="3"/>'
                 f'<text class="time" x="{x}" y="{y - 30}" text-anchor="middle" '
                 f'style="fill:{color}">{clock}</text>'
                 f'<text class="ev" x="{x}" y="{y + 42}" text-anchor="middle">'
                 f'{escape(title)}</text>'
                 f'<text class="ds" x="{x}" y="{y + 64}" text-anchor="middle">'
                 f'{escape(sub)}</text></g>')
    b.append(f'<text class="ds" x="{w / 2}" y="{h - 16}" text-anchor="middle" '
             'style="font-size:12px">step times from a real run: ingest ~2 min, '
             'medallion ~2 min, notify under a minute</text>')
    return _svg(w, h, "One morning: the job starts at 7:00, the medallion refreshes, the card "
                "reaches the phone around 7:05, and a keep-alive check runs at 9:07", style, b)


def build() -> dict[str, str]:
    return {"pipeline.svg": pipeline(), "phone.svg": phone(), "daily.svg": daily()}


def fingerprint(text: str) -> str:
    """8 hex digits of the file's SHA-256: changes whenever the picture changes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def stamp(readme: str, files: dict[str, str]) -> str:
    """Point each README image at docs/assets/<name>?v=<fingerprint>.

    Browsers and GitHub's image proxy cache an image by its address, so a redrawn
    SVG at the same address keeps showing the old picture. A new fingerprint is a
    new address.
    """
    for name, text in files.items():
        readme = re.sub(rf"docs/assets/{re.escape(name)}(\?v=[0-9a-f]+)?",
                        f"docs/assets/{name}?v={fingerprint(text)}", readme)
    return readme


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    files = build()
    for name, text in files.items():
        (OUT / name).write_text(text, encoding="utf-8")
        print(f"wrote docs/assets/{name}")
    README.write_text(stamp(README.read_text(encoding="utf-8"), files), encoding="utf-8")
    print("stamped README image links")


if __name__ == "__main__":
    main()
