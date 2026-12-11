#!/usr/bin/env python3
"""Daily (GAR) / weekly / monthly (WAR) leaderboard graphic in pasttheeyetest.com's style.

Python gathers the numbers and fills an HTML template; headless Chrome (Playwright) renders
it to a PNG at 2x. Fonts, colors, the Ice -> Fire percentile scale and the WAR breakdown
colors are copied from the site so the graphic matches the game cards.

    python leaderboard_card.py weekly 2026-11-30 2026-12-06   -> leaderboard_weekly_2026-11-30.png
    python leaderboard_card.py monthly 2026-11-01 2026-11-30  -> leaderboard_monthly_2026-11.png
    python leaderboard_card.py daily 2026-12-10               -> leaderboard_daily_2026-12-10.png
"""

import html
import sys
from datetime import date

import requests

SITE = "https://www.pasttheeyetest.com"
SITE_DATA = f"{SITE}/nhl/game_cards"

# ---------------------------------------------------------------- site styling (light theme)
THEME = {
    "bg": "#f0f4f8", "card": "#ffffff", "border": "#c7d2fe", "rowA": "#ffffff", "rowB": "#f8fafc",
    "rule": "#e2e8f0", "text": "#0f172a", "muted": "#475569", "faint": "#64748b",
    "brand": "#ea580c", "accent": "#0284C7",
}
FONTS = ("https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Inter:wght@400;500;600;700;800"
         "&family=Pliant:wght@100..900&display=block")
# "Ice -> Fire" percentile scale, light-mode stops (0 = worst, 100 = best).
ICE_FIRE = [(0, "#1E94B8"), (18, "#35B4D4"), (36, "#81D0E4"), (50, "#CDD6DD"),
            (64, "#FFB061"), (80, "#FF8A14"), (100, "#EE6A00")]
# GAR breakdown colors and stacking order, same as the game cards.
PART_COLORS = {"off": "#2d66cf", "shoot": "#62a3f4", "ast": "#b3d4fa", "def": "#13865b", "pp": "#d4621c",
               "pk": "#f0a35e", "pen": "#ffd23f", "qot": "#8b95a7", "qoc": "#e070b8", "save_5v5": "#e8432c",
               "save_pk": "#ff7b61", "save_other": "#ffb3a1", "base": "#b07cff"}
PART_ORDER = ["base", "qot", "qoc", "off", "shoot", "ast", "pp", "def", "pk", "pen", "save_5v5", "save_pk", "save_other"]
PART_NAMES = {"off": "EV offense", "shoot": "Shooting", "ast": "Playmaking", "def": "EV defense", "pp": "Power play",
              "pk": "Penalty kill", "pen": "Penalties", "qot": "Teammates", "qoc": "Competition",
              "save_5v5": "5v5 GSAx", "save_pk": "Shorthanded GSAx", "save_other": "Other GSAx", "base": "Replacement"}
POS = {"L": "LW", "R": "RW"}

# Heat-cell columns: (group label, part key, short header)
# Same top-to-bottom order as the skater cards on the site; Replacement isn't on the card, so it goes last.
SKATER_COLS = [("", "off", "EV OFFENSE"), ("", "def", "EV DEFENSE"), ("", "pp", "POWER PLAY"),
               ("", "pk", "PENALTY KILL"), ("", "shoot", "SHOOTING"), ("", "ast", "PLAYMAKING"),
               ("", "pen", "PENALTIES"), ("", "qoc", "COMPETITION"), ("", "qot", "TEAMMATES"),
               ("", "base", "REPLACEMENT")]
# Defensemen get no Shooting value in the site's model, so that column is left off for them.
DEFENSE_COLS = [c for c in SKATER_COLS if c[1] != "shoot"]
GOALIE_COLS = [("GOALTENDING", "save_5v5", "5V5 GSAX"), ("GOALTENDING", "save_pk", "SHORTHANDED GSAX"),
               ("GOALTENDING", "save_other", "OTHER GSAX"), ("CONTEXT", "base", "REPLACEMENT")]
WIDTH = 1780

GOALS_PER_WIN = 6.04          # the site's GAR -> WAR conversion (WAR = GAR / 6.04)

TOP_FORWARDS = 5
TOP_DEFENSE = 5
TOP_GOALIES = 5
BAR_W = 200


# ---------------------------------------------------------------- colors
def _rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def pct_rgb(p):
    p = max(0.0, min(100.0, p))
    for (a, ca), (b, cb) in zip(ICE_FIRE, ICE_FIRE[1:]):
        if p <= b:
            k = (p - a) / (b - a)
            return [round(x + (y - x) * k) for x, y in zip(_rgb(ca), _rgb(cb))]
    return _rgb(ICE_FIRE[-1][1])


def ink_for(rgb):
    lin = [(c / 255) / 12.92 if c / 255 <= 0.03928 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in rgb]
    return "#111111" if 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2] > 0.3 else "#ffffff"


def pill_style(p):
    rgb = pct_rgb(p)
    return f"background:rgb({','.join(map(str, rgb))});color:{ink_for(rgb)}"


def cell_style(p):
    """Tinted table cell, same rule as the site: no tint near the middle, stronger toward the ends."""
    if p is None or abs(p - 50) < 4:
        return ""
    w = 0.22 + (0.86 - 0.22) * min(1, (abs(p - 50) - 4) / 46)
    rgb = pct_rgb(p)
    mixed = [round(c * w + 255 * (1 - w)) for c in rgb]
    return f"background:rgba({','.join(map(str, rgb))},{w:.2f});color:{ink_for(mixed)}"


def percentile(value, population):
    if not population:
        return None
    below = sum(v < value for v in population)
    equal = sum(v == value for v in population)
    return 100 * (below + 0.5 * equal) / len(population)


# ---------------------------------------------------------------- data
def collect(start, end):
    """Totals per player over every final regular-season / playoff game card dated start..end."""
    idx = requests.get(f"{SITE_DATA}/index.json", timeout=30).json()
    lo, hi = start.isoformat(), end.isoformat()
    players, season = {}, None
    for d in (d for d in idx.get("dates", []) if lo <= d <= hi):
        day = requests.get(f"{SITE_DATA}/{d}.json", timeout=30).json()
        for g in day.get("games", []):
            if not g.get("final") or str(g.get("game_id", ""))[4:6] not in ("02", "03"):
                continue
            season = g.get("season", season)
            for p in g.get("players", []):
                if p.get("gar") is None:
                    continue
                t = players.setdefault(p["id"], {
                    "id": p["id"], "full": p["full"], "pos": p.get("pos"), "group": p.get("group"),
                    "gp": 0, "gar": 0.0, "goals": 0, "ast": 0, "toi": 0.0, "xgf": 0.0, "xga": 0.0,
                    "gsax": 0.0, "saves": 0, "sa": 0, "parts": {}})
                t["team"] = p["team"]
                t["gp"] += 1
                t["gar"] += p["gar"]
                t["goals"] += p.get("goals") or 0
                t["ast"] += (p.get("a1") or 0) + (p.get("a2") or 0)
                t["toi"] += p.get("toi") or 0
                t["xgf"] += p.get("xgf") or 0
                t["xga"] += p.get("xga") or 0
                t["gsax"] += p.get("gsax") or 0
                t["saves"] += p.get("saves") or 0
                t["sa"] += p.get("shots_against") or 0
                for k, v in (p.get("parts") or {}).items():
                    t["parts"][k] = t["parts"].get(k, 0) + (v or 0)
    for t in players.values():
        t["season"] = season
        t["xgf_pct"] = 100 * t["xgf"] / (t["xgf"] + t["xga"]) if t["xgf"] + t["xga"] > 0 else None
        t["sv_pct"] = t["saves"] / t["sa"] if t["sa"] else None
    return list(players.values()), season


def rank(players, min_gp):
    """Top forwards, defensemen and goalies by total WAR. Colors and percentiles compare each player
    only with qualified players at his own position (forwards with forwards, and so on)."""
    sections = []
    for group, cols, top in (("F", SKATER_COLS, TOP_FORWARDS), ("D", DEFENSE_COLS, TOP_DEFENSE),
                             ("G", GOALIE_COLS, TOP_GOALIES)):
        pool = [p for p in players if p["group"] == group and p["gp"] >= min_gp]
        for p in pool:
            p["war"] = p["gar"] / UNIT["per"]
            for _, k, _ in cols:
                p[f"part_{k}"] = p["parts"].get(k, 0.0) / UNIT["per"]
        for k in ["war", "gsax", "xgf_pct"] + [f"part_{k}" for _, k, _ in cols]:
            vals = [p[k] for p in pool if p.get(k) is not None]
            for p in pool:
                p[f"{k}_p"] = percentile(p[k], vals) if p.get(k) is not None else None
        pool.sort(key=lambda p: p["war"], reverse=True)
        sections.append((pool[:top], len(pool)))
    return sections


# ---------------------------------------------------------------- HTML
def esc(s):
    return html.escape(str(s))


def headshot(p, season):
    s = f"{season}{season + 1}"
    return f"{SITE}/nhl-assets/mugs/nhl/{s}/{p['team']}/{p['id']}.png"


def logo(team):
    return f"{SITE}/nhl-assets/logos/nhl/svg/{team}_light.svg"


def who(p, pos):
    return f"""<div class="who">
            <div class="mug"><img src="{headshot(p, p['season'])}" onerror="this.style.visibility='hidden'"></div>
            <div><div class="nm"{' style="font-size:18px"' if len(p['full']) > 18 else ''}>{esc(p['full'])}</div>
              <div class="sub"><img class="lg" src="{logo(p['team'])}">{esc(p['team'])} · {pos}</div></div>
          </div>"""


SHOW_GAMES = {"on": True}      # the daily graphic hides the GAMES column (it's always 1)
DIGITS = {"value": 2}          # decimals in the component cells (3 for weekly, where values are small)
UNIT = {"name": "WAR", "per": 6.04}   # daily uses GAR (per = 1); weekly / monthly use WAR (GAR / 6.04)


def signed2(v):
    return "0.00" if abs(v) < 0.005 else f"{v:+.2f}"


def signed(v):
    d = DIGITS["value"]
    return f"{0:.{d}f}" if abs(v) < 0.5 * 10 ** -d else f"{v:+.{d}f}"


def heat(p, cols):
    return "".join(
        f'<div class="hc" style="{cell_style(p[f"part_{k}_p"])}">{signed(p[f"part_{k}"])}</div>' for _, k, _ in cols)


def rows_html(rows, cols, goalie):
    out = []
    for i, p in enumerate(rows, 1):
        if goalie:
            stat = signed2(p["gsax"])          # overall goals saved above expected
            stat_p = p["gsax_p"]
        else:
            stat = f"{p['xgf_pct']:.0f}%" if p["xgf_pct"] is not None else "–"
            stat_p = p["xgf_pct_p"]
        out.append(f"""
        <div class="row" style="{grid(cols)}">
          <div class="rk">{i}</div>
          {who(p, "G" if goalie else POS.get(p['pos'], p['pos']))}
          {f'<div class="num">{p["gp"]}</div>' if SHOW_GAMES["on"] else ""}
          <div class="{'hc' if goalie else 'num cell'}" style="{cell_style(stat_p)}">{stat}</div>
          {heat(p, cols)}
          <div class="gar">{p['war']:+.2f}</div>
        </div>""")
    return "".join(out)


CELL_W, GAP = 102, 6
HEAT_W = len(SKATER_COLS) * CELL_W + (len(SKATER_COLS) - 1) * GAP   # goalie cells stretch to the same total width


def grid(cols):
    heat_w = HEAT_W + (0 if SHOW_GAMES["on"] else 72 + GAP)   # without GAMES, the cells take its space
    games = "72px " if SHOW_GAMES["on"] else ""
    if cols is GOALIE_COLS:
        # Goalies: the GSAX cell and the component cells all share the space equally.
        n = len(cols) + 1
        cw = (76 + GAP + heat_w - (n - 1) * GAP) / n
        return f"grid-template-columns:40px 290px {games}repeat({n},{cw:.1f}px) 104px"
    cw = (heat_w - (len(cols) - 1) * GAP) / len(cols)
    return f"grid-template-columns:40px 290px {games}76px repeat({len(cols)},{cw:.1f}px) 104px"


def col_heads(cols, stat_label):
    """The spelled-out column labels."""
    games = "<div>GAMES</div>" if SHOW_GAMES["on"] else ""
    heads = (f'<div>#</div><div class="l">PLAYER</div>{games}<div>{stat_label}</div>'
             + "".join(f"<div>{h}</div>" for _, _, h in cols) + f"<div>{UNIT['name']}</div>")
    return f'<div class="grid colhead" style="{grid(cols)}">{heads}</div>'


def section(name, noun, rows, n, cols, stat_label, goalie, first=False):
    return f"""{'' if first else '<div class="gap"></div>'}
    <div class="sec"><h2>{name}</h2></div>
    {col_heads(cols, stat_label)}
    {rows_html(rows, cols, goalie)}"""


def page(kind, title, period, sections, season):
    (fw, n_fw), (dm, n_dm), (gl, n_gl) = sections
    t = THEME
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="{FONTS}">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{background:{t['bg']};font-family:'Pliant',sans-serif;color:{t['text']};width:{WIDTH}px}}
#card{{margin:0;background:{t['card']};width:{WIDTH}px;overflow:hidden}}
.head{{display:flex;align-items:center;justify-content:space-between;padding:30px 40px 26px;
  background:linear-gradient(90deg,#1303FA 0%,#FC9F06 100%);color:#fff}}
.kick{{font:800 17px 'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;letter-spacing:.12em;color:#fdba74;text-transform:uppercase}}
.title{{font:800 56px 'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;letter-spacing:-.02em;line-height:1.05}}
.period{{font-weight:600;font-size:22px;color:rgba(255,255,255,.88);margin-top:8px;font-style:italic}}
.brandlogo{{width:84px;height:84px;border-radius:18px;overflow:hidden;border:2.5px solid rgba(255,255,255,.9);box-shadow:0 2px 10px rgba(0,0,0,.18)}}
.brandlogo img{{width:100%;height:100%;object-fit:cover}}
.body{{padding:22px 34px 8px}}
.sec{{display:flex;align-items:baseline;justify-content:space-between;margin:10px 6px 8px}}
.sec h2{{font:800 30px 'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;letter-spacing:-.01em;border-left:5px solid {t['brand']};padding-left:12px}}
.sec span{{font-weight:700;font-size:17px;color:{t['muted']}}}
.grid,.row{{display:grid;align-items:center;column-gap:{GAP}px}}
.colhead .l{{text-align:left}}
.hc{{font-weight:800;font-size:{16 if DIGITS["value"] == 3 else 17}px;text-align:center;border-radius:8px;padding:8px 0;letter-spacing:-.01em}}
.pc{{text-align:center}}
.colhead{{font:800 14px 'Inter',-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:{t['muted']};letter-spacing:-.01em;line-height:1.2;
  padding:6px 0 10px;border-bottom:1.5px solid {t['rule']};text-align:center;align-items:end}}
.row{{padding:7px 0;border-bottom:1px solid {t['rule']}}}
.row:nth-child(even){{background:{t['rowB']}}}
.rk{{font-weight:900;font-size:24px;text-align:center;color:{t['muted']}}}
.who{{display:flex;align-items:center;gap:12px}}
.mug{{width:52px;height:52px;border-radius:50%;overflow:hidden;background:#e2e8f0;flex:none;border:2px solid #fff;box-shadow:0 0 0 1.5px {t['rule']}}}
.mug img{{width:100%;height:100%;object-fit:cover}}
.nm{{font-weight:800;font-size:20px;letter-spacing:-.015em;line-height:1.1;white-space:nowrap}}
.sub{{display:flex;align-items:center;gap:6px;font-weight:600;font-size:14px;color:{t['muted']};margin-top:3px}}
.lg{{width:20px;height:20px;object-fit:contain}}
.num{{font-weight:800;font-size:19px;text-align:center}}
.cell{{border-radius:8px;padding:6px 0}}
.gar{{font-weight:900;font-size:25px;text-align:center;letter-spacing:-.01em}}
.pill{{display:inline-block;min-width:66px;text-align:center;padding:5px 11px;border-radius:999px;font-weight:900;font-size:17px}}
.bar{{position:relative;width:{BAR_W}px;height:22px;margin:0 auto}}
.seg{{border-radius:1px}}
.seg{{position:absolute;top:2px;height:18px}}
.zero{{position:absolute;top:-3px;bottom:-3px;width:1.5px;background:{t['text']};z-index:2}}
.gap{{height:10px}}
.legend{{display:flex;flex-wrap:wrap;gap:8px 22px;padding:16px 40px 6px;border-top:1.5px solid {t['rule']};margin-top:14px}}
.lgrp{{display:flex;align-items:center;gap:10px;font-size:13.5px;font-weight:600}}
.lgrp b{{font:500 11.5px 'DM Mono',monospace;color:{t['muted']};letter-spacing:.08em}}
.chip{{display:inline-flex;align-items:center;gap:5px}}
.chip i{{display:inline-block;width:12px;height:12px;border-radius:3px}}
.scale{{display:flex;align-items:center;gap:10px;padding:18px 40px 0;font-weight:600;font-size:15px;color:{t['muted']}}}
.scale .ramp{{width:220px;height:12px;border-radius:6px;background:linear-gradient(90deg,{','.join(c for _, c in ICE_FIRE)})}}
.foot{{display:flex;justify-content:space-between;padding:14px 40px 18px;font-weight:600;font-size:14px;color:{t['faint']}}}
.foot span:last-child{{font-style:italic}}
</style></head><body><div id="card">
  <div class="head">
    <div>
      <div class="title">{esc(title)}</div>
      <div class="period">{esc(period)}</div>
    </div>
    <div class="brandlogo"><img src="{SITE}/logo.jpg"></div>
  </div>
  <div class="body">
    {section("Forwards", "forwards", fw, n_fw, SKATER_COLS, "xGF%", False, first=True)}
    {section("Defensemen", "defensemen", dm, n_dm, DEFENSE_COLS, "xGF%", False)}
    {section("Goalies", "goalies", gl, n_gl, GOALIE_COLS, "GSAX", True)}

  </div>
  <div class="scale">Worse <div class="ramp"></div> Better · each cell is a {UNIT['name']} component, in {"goals" if UNIT['name'] == "GAR" else "wins"}, colored against every qualified player at the same position</div>
  <div class="foot"><span>Created by: @PastTheEyeTest on X</span><span>Data: NHL API · {"goals" if UNIT['name'] == "GAR" else "wins"} above replacement · expected goals</span></div>
</div></body></html>"""


# ---------------------------------------------------------------- render
def render(html_text, out_png):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(channel="chrome")
        except Exception:
            browser = pw.chromium.launch()
        page_ = browser.new_page(viewport={"width": WIDTH, "height": 900}, device_scale_factor=2)
        page_.set_content(html_text, wait_until="networkidle")
        page_.evaluate("document.fonts.ready")
        page_.wait_for_timeout(300)
        page_.locator("#card").screenshot(path=out_png)
        browser.close()
    return out_png


def make(kind, start, end, out_png=None):
    players, season = collect(start, end)
    min_gp = {"daily": 1, "weekly": 2, "monthly": 5}[kind]
    SHOW_GAMES["on"] = kind != "daily"
    if kind == "daily":
        UNIT.update(name="GAR", per=1.0)
        DIGITS["value"] = 2
        title = "Daily GAR Leaders"
        period = f"{start.strftime('%A, %B')} {start.day}, {start.year}"
    else:
        UNIT.update(name="WAR", per=GOALS_PER_WIN)
        DIGITS["value"] = 3 if kind == "weekly" else 2
        if kind == "weekly":
            title = "Weekly WAR Leaders"
            period = f"{start.strftime('%b')} {start.day} – {end.strftime('%b')} {end.day}, {end.year}"
        else:
            title = f"{start.strftime('%B')} WAR Leaders"
            period = f"{start.strftime('%B %Y')}"
    sections = rank(players, min_gp)
    out_png = out_png or f"leaderboard_{kind}_{start.strftime('%Y-%m') if kind == 'monthly' else start.isoformat()}.png"
    if not any(rows for rows, _ in sections):
        return None, sections
    return render(page(kind.title(), title, period, sections, season), out_png), sections


if __name__ == "__main__":
    kind, a = sys.argv[1], date.fromisoformat(sys.argv[2])
    b = date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else a
    print(make(kind, a, b)[0])
