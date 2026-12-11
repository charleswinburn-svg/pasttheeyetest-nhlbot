#!/usr/bin/env python3
"""Past The Eye Test NHL bot (@pasttheeyetest).

What it does, each time GitHub runs it:
  1. Game summaries: for every final game on pasttheeyetest.com's game cards, one post
     per team with that team's summary and its game card image (rendered from the site's
     own "Save as PNG" button).
     In "watch" mode it runs around the clock: it checks the site every minute, so each team
     posts within about a minute of its card going final, and before GitHub's 6-hour limit it
     starts its own replacement. Scheduled starts in bot.yml are only a backup.
  2. Weekly leaders (Mondays, from 10am ET): a WAR leaderboard graphic (leaderboard_card.py)
     for the past Mon-Sun: top 5 forwards, defensemen and goalies.
  3. Monthly leaders (the 1st, from 10am ET): the same graphic for the past month.
  4. Daily leaders (every day, from 11am ET): the same graphic in GAR for the previous day's games.

Everything is idempotent: what has been posted is recorded in state.json, so running
it every 15 minutes never double-posts.

DRY_RUN (default true) builds everything, saves the images to previews/, and prints the
posts instead of sending them.
"""

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

# ---------------------------------------------------------------- settings
ET = ZoneInfo("America/New_York")
SITE = "https://www.pasttheeyetest.com"
SITE_DATA = f"{SITE}/nhl/game_cards"          # where the site keeps index.json and YYYY-MM-DD.json
CARD_PAGE = f"{SITE}/nhl/games?date={{date}}&game={{game}}&side={{side}}"
CARD_THEME = "light"                           # "light" or "dark" game card image
X_API = "https://api.x.com/2"

SITE_GAME_TYPES = {"02", "03"}  # from game_id (e.g. 2026020468): 01 preseason, 02 regular season, 03 playoffs
GOALS_PER_WIN = 6.04         # the site's GAR -> WAR conversion; leaderboards are in WAR
TOP_SKATERS = 10             # weekly / monthly skater leaders (fewer if it won't fit)
TOP_GOALIES = 5              # weekly / monthly goalie leaders
LEADERBOARD_HOUR_ET = 10     # weekly / monthly posts go out from this hour on
DAILY_HOUR_ET = 11           # the daily GAR leaders (previous day's games) go out from this hour on
MAX_LEN = 280                # X's limit for accounts without Premium
IMAGE_TRIES = 3              # after this many failed image renders, post the summary without the image
KEEPALIVE_DAYS = 14          # refresh the X sign-in at least this often, even with nothing to post
WATCH_EVERY_SECONDS = int(os.environ.get("WATCH_EVERY_SECONDS") or 60)  # watch mode: how often to check the site
WATCH_MINUTES = int(os.environ.get("WATCH_MINUTES") or 340)   # watch mode: hand off to a new run after this
NIGHT_STARTS_HOUR_ET = 10    # before this hour, "tonight" still means last night's games
NHL_SCORE_URL = "https://api-web.nhle.com/v1/score/{d}"

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.environ.get("STATE_FILE") or os.path.join(HERE, "state.json")
PREVIEW_DIR = os.environ.get("PREVIEW_DIR") or os.path.join(HERE, "previews")
# On your own server the newest X refresh token lives in this file (on GitHub it's a repo secret).
X_TOKEN_FILE = os.environ.get("X_TOKEN_FILE", "")
DRY_RUN = os.environ.get("DRY_RUN", "true").strip().lower() != "false"

HTTP = requests.Session()
HTTP.headers["User-Agent"] = "pasttheeyetest-nhlbot/1.0 (+https://www.pasttheeyetest.com)"
ERRORS = []


def log(*args):
    print(*args, flush=True)


# ---------------------------------------------------------------- helpers
def get_json(url, allow_missing=False, fresh=False):
    if fresh:   # skip any cached copy so new game cards show up right away
        url += ("&" if "?" in url else "?") + f"v={int(time.time())}"
        r = HTTP.get(url, timeout=30, headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
    else:
        r = HTTP.get(url, timeout=30)
    if allow_missing and r.status_code == 404:
        return None
    r.raise_for_status()
    try:
        return r.json()
    except ValueError:
        # The site answers unknown paths with its HTML app page, so "not JSON" = "not there".
        if allow_missing:
            return None
        raise RuntimeError(f"{url} didn't return data. Has the site moved its files? (SITE_DATA in bot.py)")


def x_len(text):
    """Characters as X counts them (most text 1, emoji and many symbols 2). Errs on the long side."""
    n = 0
    for ch in text:
        c = ord(ch)
        light = c <= 0x10FF or 0x2000 <= c <= 0x200D or 0x2010 <= c <= 0x201F or 0x2032 <= c <= 0x2037
        n += 1 if light else 2
    return n


def ordinal(n):
    n = int(n)
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def long_date(d):
    d = date.fromisoformat(d) if isinstance(d, str) else d
    return f"{d.strftime('%B')} {ordinal(d.day)}, {d.year}"


def short_range(start, end):
    if start.month == end.month:
        return f"{start.strftime('%b')} {start.day}–{end.day}"
    return f"{start.strftime('%b')} {start.day}–{end.strftime('%b')} {end.day}"


def fit(header, lines, footer=""):
    """Drop lines from the bottom until the post fits."""
    lines = list(lines)
    while lines:
        text = header + "\n" + "\n".join(lines) + footer
        if x_len(text) <= MAX_LEN:
            return text
        lines.pop()
    return None


def regular_or_playoff(game):
    return str(game.get("game_id", ""))[4:6] in SITE_GAME_TYPES


# ---------------------------------------------------------------- state
def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def save_state(state):
    if DRY_RUN:
        return
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
        f.write("\n")
    push_state()


def push_state():
    """On GitHub, commit state.json right away so a long watch run never loses track of a post."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    import subprocess
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    git("add", "state.json")
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("commit", "-q", "-m", "Update bot state")
    for _ in range(3):
        if git("push", "-q").returncode == 0:
            return
        git("pull", "-q", "--rebase")
    log("Warning: couldn't push state.json (will try again at the end of the run).")


# ---------------------------------------------------------------- X
def save_refresh_token(token):
    """X hands out a new refresh token on every sign-in; store it back in the repo's secrets."""
    import subprocess
    repo, pat = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GH_PAT")
    if not repo or not pat:
        raise RuntimeError("GH_PAT secret is missing, so the new X refresh token couldn't be saved.")
    res = subprocess.run(
        ["gh", "secret", "set", "X_REFRESH_TOKEN", "--repo", repo],
        input=token, text=True, capture_output=True, env=dict(os.environ, GH_TOKEN=pat),
    )
    if res.returncode != 0:
        raise RuntimeError(f"Couldn't save the new X refresh token: {res.stderr.strip()}")


class X:
    def __init__(self, state):
        self.state = state
        self.token = None
        self.token_at = 0
        # X replaces the refresh token every time it's used, so always keep the newest one here.
        self.refresh = os.environ.get("X_REFRESH_TOKEN", "")
        if X_TOKEN_FILE and os.path.exists(X_TOKEN_FILE):
            with open(X_TOKEN_FILE) as f:
                self.refresh = f.read().strip()

    def access_token(self):
        if self.token and time.time() - self.token_at < 90 * 60:   # X access tokens last 2 hours
            return self.token
        cid = os.environ.get("X_CLIENT_ID", "")
        secret = os.environ.get("X_CLIENT_SECRET", "")
        refresh = self.refresh
        if not (cid and secret and refresh):
            raise SystemExit("Missing X_CLIENT_ID, X_CLIENT_SECRET or the X refresh token.")
        r = HTTP.post(
            f"{X_API}/oauth2/token",
            auth=(cid, secret),
            data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": cid},
            timeout=30,
        )
        if r.status_code != 200:
            raise SystemExit(
                f"X sign-in refresh failed ({r.status_code}): {r.text[:300]}\n"
                "If the token is invalid, run the Colab notebook again and update the X_REFRESH_TOKEN secret."
            )
        tok = r.json()
        if tok.get("refresh_token"):
            self.refresh = tok["refresh_token"]
            try:
                if X_TOKEN_FILE:
                    tmp = X_TOKEN_FILE + ".tmp"
                    with open(tmp, "w") as f:
                        f.write(tok["refresh_token"])
                    os.chmod(tmp, 0o600)
                    os.replace(tmp, X_TOKEN_FILE)
                else:
                    save_refresh_token(tok["refresh_token"])
            except (RuntimeError, OSError) as e:
                # Keep going (the access token works for 2 hours) but fail the run so GitHub emails you.
                ERRORS.append(f"{e} Run the Colab notebook again and update X_REFRESH_TOKEN.")
                log("ERROR:", ERRORS[-1])
        self.state["last_refresh"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_state(self.state)
        self.token = tok["access_token"]
        self.token_at = time.time()
        return self.token

    def upload_image(self, path):
        if DRY_RUN:
            return "dry-media"
        mime = "image/jpeg" if path.lower().endswith((".jpg", ".jpeg")) else "image/png"
        with open(path, "rb") as f:
            r = HTTP.post(
                f"{X_API}/media/upload",
                headers={"Authorization": f"Bearer {self.access_token()}"},
                files={"media": (os.path.basename(path), f, mime)},
                data={"media_category": "tweet_image"},
                timeout=120,
            )
        if r.status_code not in (200, 201):
            raise RuntimeError(f"X rejected the image ({r.status_code}): {r.text[:500]}")
        return r.json()["data"]["id"]

    def post(self, text, reply_to=None, image=None):
        if DRY_RUN:
            extra = " (as a reply)" if reply_to else ""
            extra += f" + image {os.path.relpath(image, HERE)}" if image else ""
            log(f"\n----- DRY RUN: would post{extra} [{x_len(text)}/{MAX_LEN}] -----")
            log(text)
            log("-----")
            return f"dry-{abs(hash(text)) % 10**8}"
        body = {"text": text}
        if image:
            body["media"] = {"media_ids": [self.upload_image(image)]}
        if reply_to:
            body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
        r = HTTP.post(f"{X_API}/tweets", json=body,
                      headers={"Authorization": f"Bearer {self.access_token()}"}, timeout=30)
        if r.status_code not in (200, 201):
            raise RuntimeError(f"X rejected the post ({r.status_code}): {r.text[:500]}")
        tid = r.json()["data"]["id"]
        log(f"Posted https://x.com/pasttheeyetest/status/{tid}")
        time.sleep(3)
        return tid

    def thread(self, posts):
        first = reply_to = None
        for p in posts:
            reply_to = self.post(p, reply_to=reply_to)
            first = first or reply_to
        return first


# ---------------------------------------------------------------- game card images
class CardRenderer:
    """Opens the site's game card page in headless Chrome and clicks its "Save as PNG" button."""

    def __init__(self):
        self.pw = self.browser = self.ctx = None

    def _start(self):
        from playwright.sync_api import sync_playwright
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(channel="chrome")       # Chrome is preinstalled on GitHub
        except Exception:
            self.browser = self.pw.chromium.launch()
        self.ctx = self.browser.new_context(viewport={"width": 1600, "height": 1200}, accept_downloads=True)
        self.ctx.add_init_script(f"try{{localStorage.setItem('ptet-theme','{CARD_THEME}')}}catch(e){{}}")
        # Players without a headshot redirect to the NHL's default image on another site, which
        # browsers won't let the site's "Save as PNG" use. Serve those images as if they came from
        # pasttheeyetest.com itself so the card saves normally.
        self.ctx.route("**/nhl-assets/mugs/**", self._serve_same_site)

    @staticmethod
    def _serve_same_site(route):
        try:
            resp = route.fetch()          # follows the redirect
            if resp.ok:
                route.fulfill(status=200, body=resp.body(),
                              headers={"content-type": resp.headers.get("content-type", "image/png"),
                                       "access-control-allow-origin": "*"})
                return
        except Exception:
            pass
        route.continue_()

    def render(self, d, game_id, side, abbr):
        try:
            return self._render(d, game_id, side, abbr)
        except Exception as e:
            log(f"{abbr}: first try at the game card failed ({str(e).splitlines()[0]}); trying once more.")
            return self._render(d, game_id, side, abbr)

    def _render(self, d, game_id, side, abbr):
        if not self.ctx:
            self._start()
        os.makedirs(PREVIEW_DIR, exist_ok=True)
        out = os.path.join(PREVIEW_DIR, f"{d}_{abbr}_nhl_game_card.png")
        page = self.ctx.new_page()
        try:
            page.goto(CARD_PAGE.format(date=d, game=game_id, side=side), wait_until="networkidle", timeout=60000)
            button = page.get_by_role("button", name="Save as PNG")
            button.wait_for(timeout=30000)
            with page.expect_download(timeout=90000) as dl:
                button.click()
            dl.value.save_as(out)
        finally:
            page.close()
        return shrink_if_needed(out)

    def close(self):
        if self.browser:
            self.browser.close()
        if self.pw:
            self.pw.stop()


def shrink_if_needed(path, limit=4_800_000):
    """X takes images up to 5 MB. If the PNG is bigger, save a high-quality JPEG instead."""
    if os.path.getsize(path) <= limit:
        return path
    from PIL import Image
    jpg = path[:-4] + ".jpg"
    Image.open(path).convert("RGB").save(jpg, quality=92, optimize=True)
    return jpg


# ---------------------------------------------------------------- per-team game summary
GROUP_WORD = {"F": "forward", "D": "defenseman", "G": "goalie"}


def team_summary(game, side):
    """The post text for one team, using the same numbers as the site's game card."""
    other = "home" if side == "away" else "away"
    team, opp = game["teams"][side], game["teams"][other]
    goals, opp_goals = team.get("goals") or 0, opp.get("goals") or 0
    if goals > opp_goals:
        result = "W"
    else:
        result = "OTL" if game.get("last_period") in ("OT", "SO") else "L"

    xg = sum(s.get("xg") or 0 for s in game.get("shots", []) if s.get("side") == side)
    players = [p for p in game.get("players", []) if p.get("side") == side and p.get("gar") is not None]
    team_gar = sum(p["gar"] for p in players)
    # Player of the game, picked the same way the site does: highest percentile, then highest GAR.
    star = max(players, key=lambda p: (p["pct"] if p.get("pct") is not None else -1, p["gar"]), default=None)

    lines = [
        f"{team['name']} game summary: {long_date(game['date'])} ({result} vs. {opp['abbr']})",
        "",
        f"Goals: {goals}",
        f"Expected Goals: {xg:.1f}",
        f"Goals Above Expected: {goals - xg:.1f}",
        f"Team GAR: {team_gar:+.1f}",
    ]
    if star:
        potg = f"Player of the Game: {star['full']}: {star['gar']:+.2f} GAR"
        detail = ""
        if star.get("pct") is not None:
            group = GROUP_WORD.get(star.get("group"), "player")
            pct = min(100, max(0, round(star["pct"])))
            detail = f" ({ordinal(pct)} percentile among {game.get('season', '')} {group} games)"
        text = "\n".join(lines + [potg + detail])
        if x_len(text) > MAX_LEN:
            text = "\n".join(lines + [potg])
        return text
    return "\n".join(lines)


def do_games(d, state, x, renderer, forced=False, only_team=None, quiet=False):
    day = get_json(f"{SITE_DATA}/{d}.json", allow_missing=True, fresh=True)
    if not day:
        log(f"{d}: no game cards on the site yet.")
        return
    games = [g for g in day.get("games", []) if regular_or_playoff(g)]
    finals = [g for g in games if g.get("final")]
    if not quiet:
        log(f"{d}: {len(finals)}/{len(games)} game cards final.")
    posted = state.setdefault("games", {})
    for g in finals:
        for side in ("away", "home"):
            abbr = g["teams"][side]["abbr"]
            if only_team and abbr != only_team.upper():
                continue
            key = f"{g['game_id']}-{side}"
            rec = posted.get(key, {})
            if rec.get("id"):
                continue
            text = team_summary(g, side)
            image = None
            try:
                image = renderer.render(d, g["game_id"], side, abbr)
            except Exception as e:
                rec["image_fails"] = rec.get("image_fails", 0) + 1
                posted[key] = rec
                save_state(state)
                log(f"{abbr}: couldn't render the game card ({str(e).splitlines()[0]}).")
                if rec["image_fails"] < IMAGE_TRIES:
                    log(f"{abbr}: will try again next run.")
                    continue
                log(f"{abbr}: posting without the image after {IMAGE_TRIES} tries.")
            rec["id"] = x.post(text, image=image)
            posted[key] = rec
            save_state(state)


# ---------------------------------------------------------------- watch mode
def game_night(now):
    return now.date() if now.hour >= NIGHT_STARTS_HOUR_ET else now.date() - timedelta(days=1)


def night_finished(d, state):
    """True once every game that night is over (NHL feed) and both teams of each have been posted."""
    nhl = get_json(NHL_SCORE_URL.format(d=d))
    games = [g for g in nhl.get("games", []) if g.get("gameType") in (2, 3)]
    over = lambda g: g.get("gameState") in ("FINAL", "OFF") or g.get("gameScheduleState") in ("PPD", "CNCL", "SUSP")
    if not all(over(g) for g in games):
        return False
    played = {g["id"] for g in games if g.get("gameState") in ("FINAL", "OFF") and g.get("gameScheduleState", "OK") == "OK"}
    posted = state.get("games", {})
    return all(posted.get(f"{gid}-{side}", {}).get("id") for gid in played for side in ("away", "home"))


def hand_off():
    """Start a fresh watch run to carry on (GitHub stops a run after 6 hours)."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    import subprocess
    res = subprocess.run(
        ["gh", "workflow", "run", "bot.yml", "--repo", os.environ["GITHUB_REPOSITORY"],
         "-f", "task=watch", "-f", f"dry_run={'true' if DRY_RUN else 'false'}"],
        capture_output=True, text=True, env=dict(os.environ, GH_TOKEN=os.environ.get("GITHUB_TOKEN", "")),
    )
    log("Handed off to a new watch run." if res.returncode == 0 else f"Couldn't start the next watch run: {res.stderr.strip()}")


def watch(state, x, renderer):
    """Run until close to GitHub's 6-hour limit, then start the next run. Never needs a person."""
    stop_at = time.time() + WATCH_MINUTES * 60
    last_seen = None
    last_check = 0
    finished_logged = None
    log(f"Watching for final game cards every {WATCH_EVERY_SECONDS}s for up to {WATCH_MINUTES} min.")
    try:
        while time.time() + WATCH_EVERY_SECONDS < stop_at:
            now = datetime.now(ET)
            night = game_night(now)
            try:
                idx = get_json(f"{SITE_DATA}/index.json", fresh=True)
                stamp = idx.get("updated")
                if stamp != last_seen or time.time() - last_check > 10 * 60:
                    if stamp != last_seen and last_seen is not None:
                        log(f"{now:%H:%M} ET: site updated ({stamp}).")
                    for d in (night - timedelta(days=1), night):
                        if d.isoformat() >= state.get("since", ""):
                            do_games(d.isoformat(), state, x, renderer, quiet=stamp == last_seen)
                    last_seen, last_check = stamp, time.time()
                    if finished_logged != night and night_finished(night.isoformat(), state):
                        log(f"{now:%H:%M} ET: every game on {night} is final and posted.")
                        finished_logged = night
                leaderboards(now.date(), now, state, x)
            except SystemExit:
                raise
            except Exception as e:
                log(f"{now:%H:%M} ET: check failed ({str(e).splitlines()[0]}); trying again.")
            time.sleep(WATCH_EVERY_SECONDS)
    except SystemExit:
        raise           # e.g. the X sign-in is broken: stop rather than restart in a loop
    finally:
        ran = WATCH_MINUTES * 60 - (stop_at - time.time())
        if sys.exc_info()[0] is not SystemExit:
            if ran >= 20 * 60:
                hand_off()
            else:
                log("This run ended early, so it won't start another; the backup schedule will.")


# ---------------------------------------------------------------- weekly / monthly leaders
def gar_totals(start, end):
    """Sum each player's GAR over every game card dated start..end. None = site not caught up yet."""
    idx = get_json(f"{SITE_DATA}/index.json")
    lo, hi = start.isoformat(), end.isoformat()
    if any(lo <= p <= hi for p in idx.get("pending", [])):
        return None
    totals = {}
    for d in (d for d in idx.get("dates", []) if lo <= d <= hi):
        day = get_json(f"{SITE_DATA}/{d}.json", allow_missing=True) or {}
        for g in day.get("games", []):
            if not g.get("final") or not regular_or_playoff(g):
                continue
            for p in g.get("players", []):
                if p.get("gar") is None:
                    continue
                t = totals.setdefault(p["id"], {"full": p["full"], "pos": p.get("pos"), "gar": 0.0, "gp": 0})
                t["team"] = p["team"]          # latest team, in case of a trade
                t["gar"] += p["gar"]
                t["gp"] += 1
    return totals


def leader_posts(title, totals, unit="WAR"):
    skaters = sorted((t for t in totals.values() if t["pos"] != "G"), key=lambda t: t["gar"], reverse=True)
    goalies = sorted((t for t in totals.values() if t["pos"] == "G"), key=lambda t: t["gar"], reverse=True)
    per = GOALS_PER_WIN if unit == "WAR" else 1.0
    line = lambda i, t: f"{i}. {t['full']} ({t['team']}) {t['gar'] / per:+.2f} {unit} · {t['gp']} GP"
    long_name = "wins above replacement" if unit == "WAR" else "goals above replacement"
    s = fit(f"📊 {title}: skaters\nTotal {unit} ({long_name})\n",
            [line(i, t) for i, t in enumerate(skaters[:TOP_SKATERS], 1)])
    g = fit(f"📊 {title}: goalies\n", [line(i, t) for i, t in enumerate(goalies[:TOP_GOALIES], 1)])
    return [p for p in (s, g) if p]


def leaderboard_caption(kind, start, end, sections):
    """Two lines: "Daily GAR leaders" / "Dec 10", "Weekly WAR leaders" / "Nov 30 – Dec 6",
    or "Monthly WAR leaders" / "November 2026"."""
    if kind == "daily":
        return f"Daily GAR leaders\n{start.strftime('%b')} {start.day}"
    if kind == "weekly":
        return f"Weekly WAR leaders\n{short_range(start, end).replace('–', ' – ')}"
    return f"Monthly WAR leaders\n{start.strftime('%B %Y')}"


def do_leaderboard(kind, key, title, start, end, state, x):
    book = state.setdefault(kind, {})
    if key in book:
        return
    idx = get_json(f"{SITE_DATA}/index.json", fresh=True)
    if any(start.isoformat() <= p <= end.isoformat() for p in idx.get("pending", [])):
        log(f"{kind} {key}: site still has pending dates in {start}..{end}, waiting.")
        return

    # The graphic (leaderboard_card.py). If it can't be made, fall back to the text posts.
    try:
        import leaderboard_card
        os.makedirs(PREVIEW_DIR, exist_ok=True)
        out = os.path.join(PREVIEW_DIR, f"leaderboard_{kind}_{key}.png")
        png, sections = leaderboard_card.make(kind, start, end, out)
        if not png:
            log(f"{kind} {key}: no games in {start}..{end}, nothing to post.")
            book[key] = "none"
        else:
            book[key] = x.post(leaderboard_caption(kind, start, end, sections), image=shrink_if_needed(png))
        save_state(state)
        return
    except SystemExit:
        raise
    except Exception as e:
        log(f"{kind} {key}: couldn't make the leaderboard graphic ({str(e).splitlines()[0]}); posting text instead.")

    totals = gar_totals(start, end)
    posts = leader_posts(title, totals, "GAR" if kind == "daily" else "WAR") if totals else []
    if posts:
        book[key] = x.thread(posts)
    else:
        log(f"{kind} {key}: no games in {start}..{end}, nothing to post.")
        book[key] = "none"
    save_state(state)


def due_weekly(today, now):
    end = today - timedelta(days=today.weekday() + 1)     # most recent Sunday before today
    start = end - timedelta(days=6)
    ready = today > end + timedelta(days=1) or now.hour >= LEADERBOARD_HOUR_ET
    fresh = today.weekday() == 0          # Mondays only
    return (start, end) if ready and fresh else None


def due_monthly(today, now):
    end = today.replace(day=1) - timedelta(days=1)
    start = end.replace(day=1)
    ready = today.day > 1 or now.hour >= LEADERBOARD_HOUR_ET
    fresh = today.day == 1                # the 1st only
    return (start, end) if ready and fresh else None


def leaderboards(today, now, state, x, forced=False, kinds=("daily", "weekly", "monthly")):
    if "daily" in kinds:
        # Yesterday's games, from 11am ET. Only on the day itself, so a restart never posts a stale one.
        day = today - timedelta(days=1)
        due = forced or now.hour >= DAILY_HOUR_ET
        if due and (forced or day.isoformat() not in state.get("daily", {})):
            do_leaderboard("daily", day.isoformat(), f"Daily GAR leaders · {day.strftime('%b')} {day.day}",
                           day, day, state, x)
    if "weekly" in kinds:
        sunday = today - timedelta(days=today.weekday() + 1)
        w = (sunday - timedelta(days=6), sunday) if forced else due_weekly(today, now)
        if w and (forced or w[0].isoformat() not in state.get("weekly", {})):
            start, end = w
            do_leaderboard("weekly", start.isoformat(),
                           f"Weekly WAR leaders · {short_range(start, end)}", start, end, state, x)
    if "monthly" in kinds:
        last = today.replace(day=1) - timedelta(days=1)
        m = (last.replace(day=1), last) if forced else due_monthly(today, now)
        if m and (forced or m[0].strftime("%Y-%m") not in state.get("monthly", {})):
            start, end = m
            do_leaderboard("monthly", start.strftime("%Y-%m"),
                           f"{start.strftime('%B')} WAR leaders", start, end, state, x)


# ---------------------------------------------------------------- main
def run(task, date_override, only_team):
    state = load_state()
    x = X(state)
    renderer = CardRenderer()
    now = datetime.now(ET)
    today = date.fromisoformat(date_override) if date_override else now.date()
    forced = bool(date_override)
    if forced:
        now = datetime.combine(today, datetime.min.time(), ET).replace(hour=23, minute=59)
        if DRY_RUN:
            state = {}          # preview as if nothing had been posted
            x.state = state
    log(f"Mode: {'DRY RUN (nothing will be posted)' if DRY_RUN else 'LIVE'} · task={task} · {now:%Y-%m-%d %H:%M} ET")

    # The first live run only posts games from that day on, so going live doesn't post a backlog.
    if not DRY_RUN and "since" not in state:
        state["since"] = datetime.now(ET).date().isoformat()
        save_state(state)

    def attempt(label, fn, *args, **kw):
        try:
            fn(*args, **kw)
        except SystemExit:
            raise
        except Exception as e:      # one failure shouldn't stop the other tasks
            ERRORS.append(f"{label}: {e}")
            log(f"ERROR in {label}: {e}")

    try:
        if task == "watch":
            watch(state, x, renderer)

        if task in ("auto", "games"):
            dates = [today] if forced else [today - timedelta(days=1), today]
            for d in dates:
                if not forced and d.isoformat() < state.get("since", ""):
                    continue
                attempt(f"games {d}", do_games, d.isoformat(), state, x, renderer,
                        forced=forced, only_team=only_team)

        if task in ("auto", "daily", "weekly", "monthly"):
            attempt("leaderboards", leaderboards, today, now, state, x, forced=forced,
                    kinds=("daily", "weekly", "monthly") if task == "auto" else (task,))
    finally:
        renderer.close()

    # Keep the X sign-in fresh through quiet stretches (All-Star break, offseason).
    if not DRY_RUN and not x.token:
        last = state.get("last_refresh")
        stale = not last or datetime.now(timezone.utc) - datetime.fromisoformat(last) > timedelta(days=KEEPALIVE_DAYS)
        if stale:
            log("Refreshing the X sign-in (keep-alive).")
            x.access_token()

    if ERRORS:
        log("\nFinished with errors:\n- " + "\n- ".join(ERRORS))
        sys.exit(1)
    log("Done.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default=os.environ.get("TASK") or "auto",
                    choices=["auto", "games", "daily", "weekly", "monthly", "watch"])
    ap.add_argument("--date", default=os.environ.get("DATE_OVERRIDE") or "",
                    help="YYYY-MM-DD. games: that night's games. daily/weekly/monthly: treat this as today "
                         "(so daily shows the day before).")
    ap.add_argument("--team", default=os.environ.get("TEAM") or "",
                    help="Only this team's game summary, e.g. WSH (for testing).")
    args = ap.parse_args()
    run(args.task, args.date.strip(), args.team.strip() or None)
