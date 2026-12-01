#!/usr/bin/env python3
"""
Profile card generator.

Renders every animated SVG card into profile/cards/ and writes README.md.

  GITHUB_TOKEN=...  python profile/render.py      # live data
  STATIC=1          python profile/render.py      # final frame only, no motion

Cards are built for GitHub's image sandbox: no JavaScript, one inline <style>
with CSS keyframes, SMIL for motion paths and 3D rings, fonts subset to the
exact characters of each card and embedded as base64 WOFF, and every animation
switched off under prefers-reduced-motion.
"""
import base64
import datetime as dt
import io
import json
import math
import os
import random
import re
import sys
import urllib.error
import urllib.request
from collections import defaultdict

from fontTools import subset as ftsubset
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
CARDS = os.path.join(HERE, "cards")
FONTS = os.path.join(HERE, "fonts")
STATIC = os.environ.get("STATIC") == "1"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
ICON_SLUGS = sorted({s for r in CFG["stack"] for s in r["items"]} | set(CFG["orbit"])
                    | {s for p in CFG["projects"] for s in p.get("tech", [])}
                    | {p["icon"] for p in CFG["platforms"]} | {l["icon"] for l in CFG["links"]})
LINKEDIN = {"title": "LinkedIn", "hex": "0A66C2", "evenodd": True,
            "path": "M3 1h18a2 2 0 0 1 2 2v18a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V3a2 2 0 0 1 2-2zM5.4 6.6a1.7 1.7 0 1 0 3.4 0a1.7 1.7 0 1 0-3.4 0z"
                    "M5.5 9.3h3.2V19H5.5zM10.6 9.3h3v1.4c.5-.9 1.7-1.7 3.2-1.7 2.7 0 3.5 1.7 3.5 4.3V19h-3.2v-5.2c0-1.3-.3-2.3-1.6-2.3"
                    "s-1.8 1-1.8 2.3V19h-3.1z"}


def load_icons():
    """profile/icons.json holds simple-icons path data; missing slugs are fetched from the npm package."""
    path = os.path.join(HERE, "icons.json")
    icons = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    missing = [s for s in ICON_SLUGS if s not in icons and s != "linkedin"]
    if missing:
        base = "https://cdn.jsdelivr.net/npm/simple-icons@16"
        try:
            meta = {m["slug"]: m for m in json.loads(urllib.request.urlopen(base + "/data/simple-icons.json", timeout=30).read())}
            for s in missing:
                svg = urllib.request.urlopen(f"{base}/icons/{s}.svg", timeout=30).read().decode()
                icons[s] = {"title": meta[s]["title"], "hex": meta[s]["hex"], "path": re.search(r' d="([^"]+)"', svg).group(1)}
        except Exception as e:
            print("  icons: could not fetch", missing, e)
    icons.setdefault("linkedin", LINKEDIN)
    with open(path, "w", encoding="utf-8") as o:
        json.dump(icons, o, indent=0, sort_keys=True)
    return icons


ICONS = load_icons()

# ---------------------------------------------------------------- palette
BG, BORDER, RADIUS = "#0F1012", "#26292E", 18
TEXT, MUTED = "#F3EEE6", "#A29C94"
TAN, BUT, SAGE, BLUSH = "#FF8A3D", "#FFD45C", "#8FD694", "#FF9EB1"
HEAT = ["#1C1E22", "#2E4429", "#4C7A38", "#8FD694", "#FFD45C", "#FF8A3D"]
INK = "#1A1410"          # dark text on solid cards
FULL, HALF = 1280, 630

# ---------------------------------------------------------------- helpers
def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def f1(v):
    return ("%.2f" % v).rstrip("0").rstrip(".")


def hex_rgb(h):
    h = h.lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_hex(c):
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(v)))) for v in c)


def lum(h):
    r, g, b = [v / 255 for v in hex_rgb(h)]
    r, g, b = [(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4) for v in (r, g, b)]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def mix(a, b, t):
    a, b = hex_rgb(a), hex_rgb(b)
    return rgb_hex([a[i] + (b[i] - a[i]) * t for i in range(3)])


def on_light(h):
    """Brand colour readable on a cream surface: darken very light colours."""
    h = "#" + h.lstrip("#")
    k = 0
    while lum(h) > 0.32 and k < 12:
        h = mix(h, "#000000", 0.12)
        k += 1
    return h


def on_dark(h):
    """Brand colour readable on charcoal: very dark brand colours turn cream."""
    h = "#" + h.lstrip("#")
    if lum(h) < 0.06:
        return TEXT
    return mix(h, "#FFFFFF", .35) if lum(h) < 0.2 else h


def fmt(n):
    n = int(n)
    if n >= 10000:
        return f1(n / 1000) + "k"
    return f"{n:,}"


# ---------------------------------------------------------------- fonts
FONT_FILES = {
    "b5": "bricolage-grotesque-latin-500-normal.woff",
    "b7": "bricolage-grotesque-latin-700-normal.woff",
    "b8": "bricolage-grotesque-latin-800-normal.woff",
    "fm": "fragment-mono-latin-400-normal.woff",
}
FONT_PKG = {"b5": "bricolage-grotesque", "b7": "bricolage-grotesque",
            "b8": "bricolage-grotesque", "fm": "fragment-mono"}


def font_path(key):
    p = os.path.join(FONTS, FONT_FILES[key])
    if not os.path.exists(p):  # fetch from the @fontsource npm package
        os.makedirs(FONTS, exist_ok=True)
        url = f"https://cdn.jsdelivr.net/npm/@fontsource/{FONT_PKG[key]}@5/files/{FONT_FILES[key]}"
        with urllib.request.urlopen(url, timeout=30) as r, open(p, "wb") as o:
            o.write(r.read())
    return p


class Metrics:
    def __init__(self, key):
        f = TTFont(font_path(key))
        self.cmap = f.getBestCmap()
        self.hmtx = f["hmtx"].metrics
        self.upem = f["head"].unitsPerEm
        self.fallback = self.hmtx.get(".notdef", (self.upem // 2, 0))[0]

    def width(self, s, size):
        tot = 0
        for ch in s:
            g = self.cmap.get(ord(ch))
            tot += self.hmtx[g][0] if g else self.fallback
        return tot * size / self.upem


_M = {}


def W(s, f, size):
    if f not in _M:
        _M[f] = Metrics(f)
    return _M[f].width(s, size)


def wrap(s, f, size, maxw):
    lines, cur = [], ""
    for word in s.split():
        t = (cur + " " + word).strip()
        if W(t, f, size) <= maxw or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def fit(s, f, size, maxw, minsize=8):
    while size > minsize and W(s, f, size) > maxw:
        size -= 1
    return size


def woff_b64(key, chars):
    font = TTFont(font_path(key))
    opts = ftsubset.Options()
    opts.flavor = "woff"
    opts.layout_features = []
    opts.hinting = False
    opts.desubroutinize = True
    opts.name_IDs = []
    opts.notdef_outline = True
    sub = ftsubset.Subsetter(opts)
    sub.populate(text="".join(sorted(chars)) or " ")
    sub.subset(font)
    font.flavor = "woff"
    buf = io.BytesIO()
    font.save(buf)
    return base64.b64encode(buf.getvalue()).decode()


# ---------------------------------------------------------------- card
BASE_CSS = """
text{font-kerning:none}
.fb{transform-box:fill-box;transform-origin:center}
.s{display:none}
"""
STILL_CSS = "*{animation:none!important}.m{display:none!important}.s{display:inline!important}"


class Card:
    def __init__(self, name, w, h, frame=True, fill=BG, stroke=BORDER, radius=RADIUS, title=None, sub=None, sample=False):
        self.name, self.w, self.h = name, w, h
        self.used = defaultdict(set)
        self.parts, self.defs_, self.css_ = [], [], []
        self.frame = frame
        self.fill, self.stroke, self.radius = fill, stroke, radius
        if title:
            self.add(self.t(40, 58, title, "b7", 26))
            if sub:
                self.add(self.t(40 + W(title, "b7", 26) + 16, 58, sub, "fm", 13, MUTED))
        if sample:
            self.sample_chip()

    def sample_chip(self, x=None, y=30):
        label = "SAMPLE DATA"
        w = W(label, "fm", 11) + 20
        x = (self.w - 28 - w) if x is None else x
        self.add(f'<g><rect x="{f1(x)}" y="{y}" width="{f1(w)}" height="22" rx="11" fill="none" stroke="{BUT}" stroke-opacity=".6"/>'
                 + self.t(x + w / 2, y + 15, label, "fm", 11, BUT, "middle") + "</g>")

    def t(self, x, y, s, f="fm", size=14, fill=TEXT, anchor="start", attrs=""):
        s = str(s)
        self.used[f].update(s)
        a = "" if anchor == "start" else f' text-anchor="{anchor}"'
        cls = f
        m = re.search(r'class="([^"]*)"', attrs)
        if m:
            cls = " ".join(dict.fromkeys([f] + m.group(1).split()))
            attrs = (attrs[:m.start()] + attrs[m.end():]).strip()
        return f'<text x="{f1(x)}" y="{f1(y)}" class="{cls}" font-size="{size}" fill="{fill}"{a}{(" " + attrs) if attrs else ""}>{esc(s)}</text>'

    def add(self, *p):
        self.parts.extend(p)

    def defs(self, *d):
        self.defs_.extend(d)

    def css(self, *c):
        self.css_.extend(c)

    def svg(self):
        faces = []
        for k in ("b5", "b7", "b8", "fm"):
            if self.used.get(k):
                faces.append(f"@font-face{{font-family:{k};src:url(data:font/woff;base64,{woff_b64(k, self.used[k])}) format('woff')}}.{k}{{font-family:{k}}}")
        style = "".join(faces) + BASE_CSS + "".join(self.css_)
        style += STILL_CSS if STATIC else "@media (prefers-reduced-motion:reduce){" + STILL_CSS + "}"
        frame = ""
        if self.frame:
            frame = (f'<rect x=".5" y=".5" width="{self.w - 1}" height="{self.h - 1}" rx="{self.radius}" '
                     f'fill="{self.fill}" stroke="{self.stroke}"/>')
        return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{esc(self.name)}">'
                f"<style>{style}</style><defs>{''.join(self.defs_)}</defs>{frame}{''.join(self.parts)}</svg>")

    def save(self):
        os.makedirs(CARDS, exist_ok=True)
        p = os.path.join(CARDS, self.name + ".svg")
        with open(p, "w", encoding="utf-8") as o:
            o.write(self.svg())
        print(f"  {self.name}.svg  {os.path.getsize(p) / 1024:.0f} KB")


def icon(slug, x, y, size, color=None, attrs=""):
    """Simple-icons path centred on (x, y)."""
    ic = ICONS.get(slug)
    if not ic:
        return ""
    c = color or "#" + ic["hex"]
    s = size / 24
    rule = ' fill-rule="evenodd"' if ic.get("evenodd") else ""
    return (f'<path transform="translate({f1(x - size / 2)} {f1(y - size / 2)}) scale({f1(s)})" '
            f'd="{ic["path"]}" fill="{c}"{rule} {attrs}/>')


def icon_hex(slug):
    return "#" + ICONS.get(slug, {"hex": "A29C94"})["hex"]


# ---------------------------------------------------------------- data
def http(url, data=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "profile-cards", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def gql(query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    out = json.loads(http("https://api.github.com/graphql", body,
                          {"Authorization": f"bearer {TOKEN}", "Content-Type": "application/json"}))
    if out.get("errors"):
        raise RuntimeError(out["errors"])
    return out["data"]


Q_USER = """
query($login:String!){ user(login:$login){
  name login location createdAt
  followers{totalCount}
  repositories(first:100, ownerAffiliations:OWNER, isFork:false, orderBy:{field:STARGAZERS,direction:DESC}){
    totalCount nodes{ stargazerCount languages(first:10, orderBy:{field:SIZE,direction:DESC}){ edges{ size node{name} } } } }
  repositoriesContributedTo(contributionTypes:[COMMIT,PULL_REQUEST,ISSUE,REPOSITORY]){totalCount}
  pullRequests{totalCount} issues{totalCount}
}}"""

Q_YEAR = """
query($login:String!,$from:DateTime!,$to:DateTime!){ user(login:$login){
  contributionsCollection(from:$from,to:$to){
    totalCommitContributions restrictedContributionsCount
    contributionCalendar{ totalContributions weeks{ contributionDays{ date contributionCount } } } } }}"""


def fetch_live(login):
    u = gql(Q_USER, {"login": login})["user"]
    created = dt.datetime.fromisoformat(u["createdAt"].replace("Z", "+00:00"))
    now = dt.datetime.now(dt.timezone.utc)
    days, commits = {}, 0
    start = created
    while start < now:
        end = min(start + dt.timedelta(days=365), now)
        c = gql(Q_YEAR, {"login": login, "from": start.isoformat(), "to": end.isoformat()})["user"]["contributionsCollection"]
        commits += c["totalCommitContributions"] + c["restrictedContributionsCount"]
        for w in c["contributionCalendar"]["weeks"]:
            for d in w["contributionDays"]:
                days[d["date"]] = d["contributionCount"]
        start = end
    langs = defaultdict(int)
    for r in u["repositories"]["nodes"]:
        for e in r["languages"]["edges"]:
            langs[e["node"]["name"]] += e["size"]
    return {
        "sample": False,
        "name": u["name"] or "",
        "login": u["login"],
        "location": u["location"] or "",
        "created": created.date(),
        "followers": u["followers"]["totalCount"],
        "stars": sum(r["stargazerCount"] for r in u["repositories"]["nodes"]),
        "repos": u["repositories"]["totalCount"],
        "contributed": u["repositoriesContributedTo"]["totalCount"],
        "prs": u["pullRequests"]["totalCount"],
        "issues": u["issues"]["totalCount"],
        "commits": commits,
        "days": days,
        "langs": sorted(langs.items(), key=lambda kv: -kv[1]),
    }


def fetch_achievements(login):
    try:
        html = http(f"https://github.com/{login}?tab=achievements",
                    headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
                             "Accept": "text/html"}).decode("utf-8", "replace")
    except Exception as e:
        print("  achievements: unavailable", e)
        return None
    out, seen = [], set()
    for chunk in html.split('alt="Achievement: ')[1:]:
        name = chunk.split('"', 1)[0].strip()
        if not name or name in seen:
            continue
        seen.add(name)
        tier = re.search(r"achievement-tier-label[^>]*>\s*(x\d)\s*<", chunk[:2500])
        out.append((name, tier.group(1) if tier else ""))
    return out or None


def fetch_avatar(login):
    try:
        return Image.open(io.BytesIO(http(f"https://avatars.githubusercontent.com/{login}?s=460"))).convert("RGB")
    except Exception as e:
        print("  avatar: unavailable", e)
        return None


def sample_data(login):
    rnd = random.Random(login)
    today = dt.date.today()
    created = today.replace(year=today.year - 3) - dt.timedelta(days=97)
    days = {}
    d = created
    while d <= today:
        busy = 0.55 + 0.35 * math.sin(d.toordinal() / 23.0)
        if d.weekday() >= 5:
            busy *= 0.55
        n = 0 if rnd.random() > busy else int(rnd.expovariate(1 / 4.5)) + 1
        days[d.isoformat()] = n
        d += dt.timedelta(days=1)
    for k in range(9):  # a current streak, so the flame has something to show
        days[(today - dt.timedelta(days=k)).isoformat()] = max(1, days[(today - dt.timedelta(days=k)).isoformat()])
    return {
        "sample": True, "name": "", "login": login, "location": "", "created": created,
        "followers": 48, "stars": 61, "repos": 34, "contributed": 9, "prs": 57, "issues": 21,
        "commits": sum(days.values()),
        "days": days,
        "langs": [("Python", 420000), ("TypeScript", 310000), ("JavaScript", 240000), ("Dart", 150000),
                  ("HTML", 60000), ("CSS", 42000), ("Shell", 9000)],
    }


SAMPLE_ACH = [("Pull Shark", "x2"), ("YOLO", ""), ("Quickdraw", ""), ("Pair Extraordinaire", ""), ("Starstruck", "")]


def load_data():
    login = CFG["username"]
    data = None
    if TOKEN:
        try:
            data = fetch_live(login)
            print("  data: live GitHub GraphQL")
        except Exception as e:
            print("  data: GraphQL failed, using sample data:", e)
    else:
        print("  data: no GITHUB_TOKEN, using sample data")
    if data is None:
        data = sample_data(login)
    ach = fetch_achievements(login)
    data["ach_sample"] = ach is None
    data["achievements"] = ach or SAMPLE_ACH
    data["avatar"] = fetch_avatar(login)
    data["display_name"] = CFG.get("name") or data["name"] or CFG.get("fallback_name") or login
    derive(data)
    return data


def derive(d):
    today = dt.date.today()
    days = d["days"]
    # last-year grid: 53 columns, Sunday-first like GitHub
    end = today
    start = end - dt.timedelta(days=(end.weekday() + 1) % 7) - dt.timedelta(weeks=52)
    grid = []
    x = start
    while x <= end:
        grid.append((x, days.get(x.isoformat(), 0)))
        x += dt.timedelta(days=1)
    d["grid"] = grid
    d["year_total"] = sum(c for _, c in grid if _ > today - dt.timedelta(days=365))
    nz = sorted(c for _, c in grid if c > 0)

    def q(p):
        return nz[min(len(nz) - 1, int(p * len(nz)))] if nz else 1
    th = [q(.25), q(.5), q(.75), q(.92)]
    d["level"] = lambda c: 0 if c <= 0 else 1 + sum(c > t for t in th)
    # weekly sums for the avatar halo (last 52 weeks)
    weeks = [sum(days.get((today - dt.timedelta(days=7 * w + k)).isoformat(), 0) for k in range(7)) for w in range(52)]
    d["weeks"] = list(reversed(weeks))
    # streaks over full history
    allk = sorted(days)
    run, best, best_rng, cur_start = 0, 0, None, None
    prev = None
    for k in allk:
        day = dt.date.fromisoformat(k)
        if days[k] > 0:
            if prev and (day - prev).days == 1 and run:
                run += 1
            else:
                run, cur_start = 1, day
            if run > best:
                best, best_rng = run, (cur_start, day)
        else:
            run = 0
        prev = day
    cur, k = 0, today
    if days.get(k.isoformat(), 0) == 0:
        k -= dt.timedelta(days=1)
    while days.get(k.isoformat(), 0) > 0:
        cur += 1
        k -= dt.timedelta(days=1)
    d["streak_cur"] = cur
    d["streak_cur_rng"] = (k + dt.timedelta(days=1), k + dt.timedelta(days=cur)) if cur else None
    d["streak_best"] = best
    d["streak_best_rng"] = best_rng
    d["total_all"] = sum(days.values())
    first = next((dt.date.fromisoformat(k) for k in allk if days[k] > 0), d["created"])
    d["first_day"] = first
    d["years"] = max(0, (today - d["created"]).days / 365.25)
    d["last60"] = [(today - dt.timedelta(days=59 - i), days.get((today - dt.timedelta(days=59 - i)).isoformat(), 0)) for i in range(60)]


def avatar_image(d):
    img = d["avatar"]
    if img is None:  # placeholder portrait: warm gradient with initials-free monogram ring
        img = Image.new("RGB", (460, 460), BG)
        dr = ImageDraw.Draw(img)
        for i in range(460):
            dr.line([(0, i), (460, i)], fill=mix(TAN, "#5A2A12", i / 460))
        dr.ellipse([140, 90, 320, 270], fill=mix(BUT, TAN, .3))
        dr.ellipse([70, 290, 390, 620], fill=mix(BUT, TAN, .55))
    s = min(img.size)
    img = img.crop(((img.width - s) // 2, (img.height - s) // 2, (img.width - s) // 2 + s, (img.height - s) // 2 + s))
    return img


def b64img(img, size):
    buf = io.BytesIO()
    img.resize((size, size), Image.LANCZOS).save(buf, "JPEG", quality=84)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def fdate(x, year=True):
    return x.strftime("%b %-d, %Y") if year else x.strftime("%b %-d")


# ================================================================ 1 HEADER
def card_header(d):
    c = Card("header", FULL, 470, sample=d["sample"])
    cx, cy, R = 238, 235, 112
    img = avatar_image(d)
    photo = b64img(img, 240)
    c.defs(
        f'<clipPath id="av"><circle cx="{cx}" cy="{cy}" r="{R}"/></clipPath>',
        f'<linearGradient id="ring" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{TAN}"/>'
        f'<stop offset=".5" stop-color="{BUT}"/><stop offset="1" stop-color="{SAGE}"/></linearGradient>',
        '<linearGradient id="scan" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
        '<stop offset=".5" stop-color="#fff" stop-opacity=".55"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>',
        f'<radialGradient id="glow"><stop offset=".6" stop-color="{TAN}" stop-opacity=".18"/><stop offset="1" stop-color="{TAN}" stop-opacity="0"/></radialGradient>',
    )
    c.add(f'<circle cx="{cx}" cy="{cy}" r="200" fill="url(#glow)"/>')
    # halo of 52 weekly bars
    mx = max(d["weeks"]) or 1
    bars = []
    for i, v in enumerate(d["weeks"]):
        a = -math.pi / 2 + 2 * math.pi * i / 52
        ln = 6 + 26 * math.sqrt(v / mx)
        r0 = 134
        lvl = 0 if v == 0 else min(5, 1 + int(4.999 * v / mx))
        col = HEAT[max(1, lvl)] if v else HEAT[0]
        x0, y0 = cx + r0 * math.cos(a), cy + r0 * math.sin(a)
        x1, y1 = cx + (r0 + ln) * math.cos(a), cy + (r0 + ln) * math.sin(a)
        bars.append(f'<line class="hb" x1="{f1(x0)}" y1="{f1(y0)}" x2="{f1(x1)}" y2="{f1(y1)}" stroke="{col}" '
                    f'stroke-width="5" stroke-linecap="round" style="animation-delay:{f1(i * 0.03)}s"/>')
    c.add('<g>' + "".join(bars) + "</g>")
    c.css(".hb{animation:hb 3.2s ease-in-out infinite alternate}@keyframes hb{0%{opacity:.45}100%{opacity:1}}")
    # spinning gradient ring
    c.add(f'<g class="spin" style="transform-origin:{cx}px {cy}px"><circle cx="{cx}" cy="{cy}" r="{R + 9}" fill="none" '
          f'stroke="url(#ring)" stroke-width="5" stroke-dasharray="520 60" stroke-linecap="round"/></g>')
    c.css(".spin{animation:spin 9s linear infinite}@keyframes spin{to{transform:rotate(360deg)}}")
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{R + 1}" fill="#1C1E22"/>')
    # real photo + tiles
    c.add(f'<g clip-path="url(#av)"><image class="ph" href="{photo}" x="{cx - R}" y="{cy - R}" width="{2 * R}" height="{2 * R}"/>'
          f'<rect class="scan" x="{cx - R - 80}" y="{cy - R}" width="80" height="{2 * R}" fill="url(#scan)"/></g>')
    small = img.resize((2 * R, 2 * R), Image.LANCZOS)
    rnd = random.Random(7)
    step = 9.4
    tiles = []
    n = int(2 * R / step) + 1
    for gy in range(n):
        for gx in range(n):
            x, y = gx * step + step / 2, gy * step + step / 2
            if (x - R) ** 2 + (y - R) ** 2 > (R - 1) ** 2:
                continue
            px = small.getpixel((min(2 * R - 1, int(x)), min(2 * R - 1, int(y))))
            ang = math.atan2(y - R, x - R) + rnd.uniform(-.6, .6)
            dist = rnd.uniform(120, 260)
            tiles.append(f'<rect x="{f1(cx - R + x - step / 2)}" y="{f1(cy - R + y - step / 2)}" width="{f1(step - .6)}" '
                         f'height="{f1(step - .6)}" rx="1.5" fill="{rgb_hex(px)}" class="tl fb" style="--dx:{int(dist * math.cos(ang))}px;'
                         f'--dy:{int(dist * math.sin(ang))}px;--r:{rnd.randint(-180, 180)}deg;animation-delay:{f1(rnd.uniform(0, 1.1))}s"/>')
    c.add('<g clip-path="url(#avbig)">' + "".join(tiles) + "</g>")
    c.defs(f'<clipPath id="avbig"><circle cx="{cx}" cy="{cy}" r="{R + 300}"/></clipPath>')
    print(f"  header tiles: {len(tiles)}")
    c.css(
        ".tl{opacity:0;animation:tl 14s cubic-bezier(.2,.8,.2,1) infinite}"
        "@keyframes tl{0%{opacity:0;transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.4)}"
        "14%{opacity:1;transform:none}30%{opacity:1;transform:none}38%{opacity:0;transform:none}"
        "78%{opacity:0;transform:none}82%{opacity:1;transform:none}"
        "96%{opacity:0;transform:translate(var(--dx),var(--dy)) rotate(var(--r)) scale(.4)}100%{opacity:0}}",
        ".ph{animation:ph 14s ease-in-out infinite}@keyframes ph{0%,28%{opacity:0}38%,80%{opacity:1}86%,100%{opacity:0}}",
        f".scan{{opacity:0;animation:scan 14s ease-in-out infinite}}@keyframes scan{{0%,42%{{opacity:0;transform:translateX(0)}}"
        f"43%{{opacity:1}}58%{{opacity:1;transform:translateX({2 * R + 80}px)}}59%,100%{{opacity:0;transform:translateX({2 * R + 80}px)}}}}",
    )
    # orbit of 8 logos
    OR = 196
    c.add(f'<circle cx="{cx}" cy="{cy}" r="{OR}" fill="none" stroke="{BORDER}" stroke-width="1.5" stroke-dasharray="3 7"/>')
    orb = []
    for i, slug in enumerate(CFG["orbit"][:8]):
        a = -math.pi / 2 + 2 * math.pi * i / 8
        x, y = cx + OR * math.cos(a), cy + OR * math.sin(a)
        orb.append(f'<g class="cr" style="transform-origin:{f1(x)}px {f1(y)}px"><circle cx="{f1(x)}" cy="{f1(y)}" r="18" fill="#17191C" '
                   f'stroke="{BORDER}"/>{icon(slug, x, y, 19, on_dark(icon_hex(slug)))}</g>')
    c.add(f'<g class="orb" style="transform-origin:{cx}px {cy}px">' + "".join(orb) + "</g>")
    c.css(".orb{animation:spin 48s linear infinite}.cr{animation:spin 48s linear infinite reverse}")
    # status bubble
    st = CFG.get("status", "")
    if st:
        bw = W(st, "fm", 12) + 38
        bx, by = cx + 52, cy + 92
        c.add(f'<g class="bob"><rect x="{f1(bx)}" y="{by}" width="{f1(bw)}" height="28" rx="14" fill="#17191C" stroke="{BORDER}"/>'
              f'<circle cx="{f1(bx + 15)}" cy="{by + 14}" r="4.5" fill="{SAGE}" class="pulse fb"/>'
              + c.t(bx + 26, by + 18.5, st, "fm", 12, TEXT) + "</g>")
        c.css(".bob{animation:bob 4s ease-in-out infinite}@keyframes bob{50%{transform:translateY(-4px)}}"
              ".pulse{animation:pulse 1.6s ease-in-out infinite}@keyframes pulse{50%{opacity:.35;transform:scale(1.5)}}")
    # right column
    X = 500
    c.add(c.t(X, 92, "~/github", "fm", 16, SAGE) + c.t(X + W("~/github ", "fm", 16), 92, "$", "fm", 16, TAN)
          + c.t(X + W("~/github $ ", "fm", 16), 92, "whoami", "fm", 16, MUTED))
    name = d["display_name"]
    ns = fit(name, "b8", 70, FULL - X - 60, 40)
    c.add(c.t(X - 3, 164, name, "b8", ns, TEXT, attrs='class="b8 rise"'))
    c.css(".rise{animation:rise 1s cubic-bezier(.2,.8,.2,1) both}@keyframes rise{from{opacity:0;transform:translateY(14px)}}")
    # typewriter roles
    roles = CFG["roles"][:4]
    P = 4 * 4.0
    ty = 208
    c.add(c.t(X, ty, ">", "fm", 22, TAN))
    tx = X + W("> ", "fm", 22)
    for i, r in enumerate(roles):
        w = W(r, "fm", 22)
        n = len(r)
        cid = f"tw{i}"
        c.defs(f'<clipPath id="{cid}c"><rect class="{cid}k" x="{f1(tx)}" y="{ty - 24}" width="{f1(w + 2)}" height="32"/></clipPath>')
        base = "" if i == 0 else ' style="opacity:0"'
        c.add(f'<g class="{cid}"{base}><g clip-path="url(#{cid}c)">{c.t(tx, ty, r, "fm", 22, TEXT)}</g>'
              f'<rect class="{cid}u" x="{f1(tx + w + 3)}" y="{ty - 19}" width="11" height="23" fill="{TAN}"/></g>')
        dl = i * 4 - P
        c.css(
            f".{cid}{{animation:{cid} {P}s linear infinite;animation-delay:{dl}s}}"
            f"@keyframes {cid}{{0%,24.9%{{opacity:1}}25%,100%{{opacity:0}}}}",
            f".{cid}k{{transform-box:fill-box;transform-origin:left;animation:{cid}k {P}s infinite;animation-delay:{dl}s}}"
            f"@keyframes {cid}k{{0%{{transform:scaleX(0);animation-timing-function:steps({n})}}10%{{transform:scaleX(1)}}"
            f"19%{{transform:scaleX(1);animation-timing-function:steps({n})}}24%,100%{{transform:scaleX(0)}}}}",
            f".{cid}u{{animation:{cid}u {P}s infinite;animation-delay:{dl}s}}"
            f"@keyframes {cid}u{{0%{{transform:translateX(-{f1(w + 3)}px);animation-timing-function:steps({n})}}"
            f"10%{{transform:none}}19%{{transform:none;animation-timing-function:steps({n})}}24%,100%{{transform:translateX(-{f1(w + 3)}px)}}}}",
        )
    # info lines with drawn icons
    def pin(x, y):
        return (f'<path d="M{x} {y - 8}a6 6 0 0 1 6 6c0 4.5-6 10-6 10s-6-5.5-6-10a6 6 0 0 1 6-6z" fill="none" stroke="{TAN}" stroke-width="1.8"/>'
                f'<circle cx="{x}" cy="{y - 2}" r="2" fill="{TAN}"/>')

    def cap(x, y):
        return (f'<path d="M{x - 9} {y - 3}l9-5 9 5-9 5z" fill="none" stroke="{BUT}" stroke-width="1.8" stroke-linejoin="round"/>'
                f'<path d="M{x - 5} {y}v4.5c2.6 2 7.4 2 10 0V{y}" fill="none" stroke="{BUT}" stroke-width="1.8"/>')

    def book(x, y):
        return (f'<path d="M{x - 9} {y - 7}h6a3 3 0 0 1 3 3v11a2.5 2.5 0 0 0-2.5-2.5H{x - 9}z M{x + 9} {y - 7}h-6a3 3 0 0 0-3 3v11'
                f'a2.5 2.5 0 0 1 2.5-2.5H{x + 9}z" fill="none" stroke="{SAGE}" stroke-width="1.8" stroke-linejoin="round"/>')
    loc = CFG.get("location") or d["location"]
    col = CFG.get("college", "") + (f" · {CFG['college_years']}" if CFG.get("college_years") else "")
    lines = [(pin, loc), (cap, col), (book, "Learning " + CFG.get("learning", ""))]
    for i, (ic, s) in enumerate(lines):
        y = 256 + i * 32
        s = s if W(s, "fm", 15) < FULL - X - 90 else s[: int(len(s) * (FULL - X - 90) / W(s, "fm", 15)) - 1] + "…"
        c.add(f'<g class="fi" style="animation-delay:{.3 + i * .15}s">{ic(X + 9, y - 4)}{c.t(X + 30, y, s, "fm", 15, MUTED)}</g>')
    c.css(".fi{animation:fi .8s ease-out both}@keyframes fi{from{opacity:0;transform:translateX(-10px)}}")
    # stats row
    stats = [(fmt(d["followers"]), "followers", TAN), (fmt(d["stars"]), "stars earned", BUT),
             (fmt(d["repos"]), "repositories", SAGE), (fmt(d["year_total"]), "contributions / yr", BLUSH)]
    sx = X
    for i, (v, lab, colr) in enumerate(stats):
        bw = max(W(v, "b7", 34), W(lab, "fm", 12)) + 34
        c.add(f'<g class="fi" style="animation-delay:{.7 + i * .12}s"><rect x="{f1(sx)}" y="372" width="3" height="50" rx="1.5" fill="{colr}"/>'
              + c.t(sx + 14, 404, v, "b7", 34, TEXT) + c.t(sx + 14, 422, lab, "fm", 12, MUTED) + "</g>")
        sx += bw
    return c


# ================================================================ 2 ABOUT CHAT
def card_about(d):
    name = d["display_name"]
    pairs = CFG["about"][:4]
    msgs = []
    for q, a in pairs:
        msgs.append(("q", q))
        msgs.append(("a", a.replace("{name}", name)))
    fs, lh, padx, pady, maxw = 17, 25, 18, 13, 600
    layout = []
    y = 118
    for side, s in msgs:
        lines = wrap(s, "b5", fs, maxw - 2 * padx)
        w = max(W(l, "b5", fs) for l in lines) + 2 * padx
        h = len(lines) * lh + 2 * pady - 6
        layout.append((side, lines, w, h, y))
        y += h + 16
    H = y + 22
    c = Card("about", FULL, H)
    img = avatar_image(d)
    c.defs('<clipPath id="ma"><circle cx="62" cy="50" r="22"/></clipPath>')
    c.add(f'<line x1="0" y1="92" x2="{FULL}" y2="92" stroke="{BORDER}"/>',
          f'<image href="{b64img(img, 64)}" x="40" y="28" width="44" height="44" clip-path="url(#ma)"/>',
          f'<circle cx="79" cy="66" r="7" fill="{SAGE}" stroke="{BG}" stroke-width="3"/>',
          c.t(100, 46, name, "b7", 20), c.t(100, 68, "online · usually replies in a commit", "fm", 13, MUTED))
    # window dots right
    for i, colr in enumerate((TAN, BUT, SAGE)):
        c.add(f'<circle cx="{FULL - 90 + i * 22}" cy="50" r="6" fill="{colr}" opacity=".85"/>')
    P, step = 22.0, 2.3
    for i, (side, lines, w, h, y) in enumerate(layout):
        left = side == "q"
        x = 40 if left else FULL - 40 - w
        fill = "#24272C" if left else TAN
        tc = TEXT if left else INK
        t0 = 0.4 + i * step
        ty = t0 + 1.0  # typing indicator shows for 1s
        p = lambda t: f1(100 * t / P)
        # typing indicator
        tw = 64
        tx = 40 if left else FULL - 40 - tw
        dots = "".join(f'<circle class="dt" cx="{tx + 20 + k * 12}" cy="{y + 19}" r="4" fill="{MUTED if left else INK}" style="animation-delay:{k * .15}s"/>' for k in range(3))
        c.add(f'<g class="ty{i}" style="opacity:0"><rect x="{tx}" y="{y}" width="{tw}" height="38" rx="19" fill="{fill}"/>{dots}</g>')
        c.css(f".ty{i}{{animation:ty{i} {P}s infinite}}@keyframes ty{i}{{0%,{p(t0)}%{{opacity:0}}{p(t0 + .15)}%,{p(ty - .1)}%{{opacity:1}}{p(ty)}%,100%{{opacity:0}}}}")
        # bubble
        r = 18
        if left:
            shape = f'<path d="M{x + 6} {y}h{f1(w - 6 - r)}a{r} {r} 0 0 1 {r} {r}v{f1(h - 2 * r)}a{r} {r} 0 0 1-{r} {r}h-{f1(w - 6 - r)}a6 6 0 0 1-6-6V{y + 6}a6 6 0 0 1 6-6z" fill="{fill}"/>'
        else:
            shape = f'<path d="M{f1(x + r)} {y}h{f1(w - r - 6)}a6 6 0 0 1 6 6v{f1(h - 6 - r)}a{r} {r} 0 0 1-{r} {r}h-{f1(w - 2 * r)}a{r} {r} 0 0 1-{r}-{r}v-{f1(h - 2 * r)}a{r} {r} 0 0 1 {r}-{r}z" fill="{fill}"/>'
        txt = "".join(c.t(x + padx, y + pady + 15 + k * lh, l, "b5", fs, tc) for k, l in enumerate(lines))
        org = f"{x}px {y}px" if left else f"{x + w}px {y}px"
        c.add(f'<g class="bb{i}" style="transform-origin:{org}">{shape}{txt}</g>')
        c.css(f".bb{i}{{animation:bb{i} {P}s infinite}}@keyframes bb{i}{{0%,{p(ty)}%{{opacity:0;transform:scale(.6)}}"
              f"{p(ty + .3)}%{{opacity:1;transform:scale(1.03)}}{p(ty + .45)}%,{p(P - 1)}%{{opacity:1;transform:none}}100%{{opacity:0;transform:none}}}}")
    c.css(".dt{animation:dt .9s ease-in-out infinite}@keyframes dt{0%,100%{transform:none;opacity:.5}40%{transform:translateY(-5px);opacity:1}}")
    return c


# ================================================================ 3 TECH STACK
def ball(c, slug, r=26):
    """Glossy cream 3D ball with brand logo, centred at 0,0."""
    return (f'<ellipse cx="0" cy="{r + 6}" rx="{r * .8}" ry="{r * .22}" fill="url(#shd)"/>'
            f'<circle r="{r}" fill="url(#cream)"/><circle r="{r - .8}" fill="url(#rim)"/>'
            + icon(slug, 0, 1, r * 1.0, on_light(icon_hex(slug)))
            + f'<ellipse cx="{-r * .34}" cy="{-r * .48}" rx="{r * .36}" ry="{r * .2}" fill="#fff" opacity=".75" transform="rotate(-28 {-r * .34} {-r * .48})"/>')


def ball_defs(c):
    c.defs('<radialGradient id="cream" cx=".36" cy=".3" r=".8"><stop offset="0" stop-color="#FFFFFF"/><stop offset=".45" stop-color="#F3EEE6"/>'
           '<stop offset="1" stop-color="#B7AD9E"/></radialGradient>',
           '<radialGradient id="rim" cx=".5" cy=".5" r=".5"><stop offset=".78" stop-color="#000" stop-opacity="0"/>'
           '<stop offset="1" stop-color="#5E554A" stop-opacity=".45"/></radialGradient>',
           '<radialGradient id="shd"><stop offset="0" stop-color="#000" stop-opacity=".55"/><stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>')


def card_stack(d):
    rings = CFG["stack"][:3]
    c = Card("stack", FULL, 470, title="Tech Stack", sub=f"{sum(len(r['items']) for r in rings)} tools I build with")
    ball_defs(c)
    centers = [FULL / 6 + 6, FULL / 2, FULL * 5 / 6 - 6]
    rx, ry, cyr = 172, 82, 280
    tilts = [-9, 0, 9]
    T = [26, 30, 26]
    N = 72
    for ri, ring in enumerate(rings):
        cx = centers[ri]
        items = ring["items"][:12]
        col = ring["color"]
        dirn = 1 if ri % 2 == 0 else -1
        c.add(c.t(cx, 128, ring["title"], "fm", 13, col, "middle"))
        c.add(f'<rect x="{f1(cx - 18)}" y="138" width="36" height="2" rx="1" fill="{col}" opacity=".6"/>')
        c.defs(f'<clipPath id="bk{ri}"><rect x="{-rx - 60}" y="{-ry - 80}" width="{2 * rx + 120}" height="{ry + 80}"/></clipPath>'
               f'<clipPath id="ft{ri}"><rect x="{-rx - 60}" y="0" width="{2 * rx + 120}" height="{ry + 90}"/></clipPath>'
               f'<radialGradient id="hub{ri}"><stop offset="0" stop-color="{col}" stop-opacity=".35"/><stop offset="1" stop-color="{col}" stop-opacity="0"/></radialGradient>')

        def layer(clip):
            out = []
            for k, slug in enumerate(items):
                ph = 2 * math.pi * k / len(items)
                pts, scs, ops = [], [], []
                for s in range(N + 1):
                    th = ph + dirn * 2 * math.pi * s / N
                    x, y = rx * math.cos(th), ry * math.sin(th)
                    depth = (math.sin(th) + 1) / 2
                    pts.append(f"{f1(x)} {f1(y)}")
                    scs.append(f1(.58 + .5 * depth))
                    ops.append(f1(.38 + .62 * depth))
                x0, y0 = pts[0].split()
                inner = f'<g transform="rotate({-tilts[ri]})">{ball(c, slug)}</g>'
                anim = (f'<g class="m"><g><animateTransform attributeName="transform" type="translate" dur="{T[ri]}s" repeatCount="indefinite" values="{";".join(pts)}"/>'
                        f'<g><animateTransform attributeName="transform" type="scale" dur="{T[ri]}s" repeatCount="indefinite" values="{";".join(scs)}"/>'
                        f'<g><animate attributeName="opacity" dur="{T[ri]}s" repeatCount="indefinite" values="{";".join(ops)}"/>{inner}</g></g></g></g>')
                still = f'<g class="s" transform="translate({x0} {y0}) scale({scs[0]})" opacity="{ops[0]}">{inner}</g>'
                out.append(anim + still)
            return f'<g clip-path="url(#{clip})">' + "".join(out) + "</g>"

        g = [f'<g transform="translate({f1(cx)} {cyr}) rotate({tilts[ri]})">',
             f'<ellipse rx="{rx}" ry="{ry}" fill="none" stroke="{BORDER}" stroke-width="10"/>',
             f'<ellipse rx="{rx}" ry="{ry}" fill="none" stroke="{col}" stroke-opacity=".35" stroke-width="1.5" stroke-dasharray="4 8"/>',
             layer(f"bk{ri}"),
             f'<ellipse rx="{rx * .55}" ry="{ry * .9}" fill="url(#hub{ri})"/>',
             f'<path d="M{-rx} 0A{rx} {ry} 0 0 0 {rx} 0" fill="none" stroke="{col}" stroke-opacity=".55" stroke-width="2"/>',
             f'<g transform="rotate({-tilts[ri]})">' + c.t(0, 6, str(len(items)), "b8", 26, col, "middle") + "</g>",
             layer(f"ft{ri}"), "</g>"]
        c.add("".join(g))
    return c


# ================================================================ 4a STATS
def rank_of(d):
    def cdf(x, m):
        return 1 - 2 ** (-x / m)
    w = [(2, cdf(d["commits"], 250)), (3, cdf(d["prs"], 50)), (1, cdf(d["issues"], 25)),
         (4, cdf(d["stars"], 50)), (1, cdf(d["followers"], 10))]
    z = sum(a * b for a, b in w) / sum(a for a, _ in w)
    pct = 100 * (1 - z)
    for lim, lab in ((1, "S"), (12.5, "A+"), (25, "A"), (37.5, "A-"), (50, "B+")):
        if pct <= lim:
            return lab, pct
    return "B", pct


def card_stats(d):
    c = Card("stats", HALF, 380, title="GitHub Stats", sample=d["sample"])
    if d["sample"]:
        pass
    metrics = [("Commits", d["commits"], TAN), ("PRs", d["prs"], BUT), ("Issues", d["issues"], BLUSH),
               ("Stars", d["stars"], SAGE), ("Contrib.", d["contributed"], "#E8D5B5")]
    base, x0, bw, gap = 300, 44, 38, 28
    dx, dy = 13, -8
    mx = max(math.log10(v + 1) for _, v, _ in metrics) or 1
    # iso floor
    c.add(f'<path d="M{x0 - 14} {base}h{len(metrics) * (bw + gap) + 4}l{dx + 4} {dy - 3}h-{len(metrics) * (bw + gap) + 4}z" fill="#17191C" stroke="{BORDER}"/>')
    for i, (lab, v, col) in enumerate(metrics):
        x = x0 + i * (bw + gap)
        h = 18 + 172 * math.log10(v + 1) / mx
        top, side = mix(col, "#FFFFFF", .25), mix(col, "#000000", .35)
        bar = (f'<path d="M{x + bw} {f1(base - h)}l{dx} {dy}v{f1(h)}l-{dx} {-dy}z" fill="{side}"/>'
               f'<rect x="{x}" y="{f1(base - h)}" width="{bw}" height="{f1(h)}" fill="{col}"/>'
               f'<path d="M{x} {f1(base - h)}l{dx} {dy}h{bw}l-{dx} {-dy}z" fill="{top}"/>')
        c.add(f'<g class="gb" style="animation-delay:{f1(.15 * i)}s">{bar}</g>')
        c.add(f'<g class="pv" style="animation-delay:{f1(.9 + .15 * i)}s">' + c.t(x + bw / 2 + dx / 2, base - h + dy - 10, fmt(v), "b7", 17, TEXT, "middle") + "</g>")
        c.add(c.t(x + bw / 2, base + 26, lab, "fm", 12, MUTED, "middle"))
    c.css(".gb{transform-box:fill-box;transform-origin:50% 100%;animation:gb 1.2s cubic-bezier(.2,.8,.2,1) both}@keyframes gb{from{transform:scaleY(0)}}",
          ".pv{transform-box:fill-box;transform-origin:center;animation:pv .5s cubic-bezier(.3,1.6,.5,1) both}@keyframes pv{from{opacity:0;transform:scale(.3)}}")
    # rank coin
    rank, pct = rank_of(d)
    cx, cy, r = 510, 205, 62
    c.defs('<radialGradient id="gold" cx=".35" cy=".3" r=".85"><stop offset="0" stop-color="#FFF3C4"/><stop offset=".45" stop-color="#FFD45C"/>'
           '<stop offset="1" stop-color="#B7791F"/></radialGradient>')
    coin = (f'<ellipse cx="{cx}" cy="{cy + 6}" rx="{r}" ry="{r}" fill="#8A5A14"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#gold)"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r - 9}" fill="none" stroke="#B7791F" stroke-width="2" stroke-dasharray="2 4"/>'
            + c.t(cx, cy + 15, rank, "b8", 44 if len(rank) == 1 else 38, "#5A3A08", "middle"))
    c.add(f'<ellipse cx="{cx}" cy="{cy + r + 26}" rx="{r * .8}" ry="8" fill="#000" opacity=".35"/>')
    c.add(f'<g class="coin" style="transform-origin:{cx}px {cy}px">{coin}</g>')
    c.css(".coin{animation:coin 6s ease-in-out infinite}@keyframes coin{0%,78%{transform:scaleX(1)}86%{transform:scaleX(.04)}94%,100%{transform:scaleX(1)}}")
    c.add(c.t(cx, cy + r + 58, "RANK", "fm", 12, MUTED, "middle"),
          c.t(cx, cy + r + 76, f"top {f1(max(pct, .1))}%", "fm", 12, BUT, "middle"))
    return c


# ================================================================ 4b LANGUAGES
LANG_COLORS = [TAN, BUT, SAGE, BLUSH, "#E8D5B5", "#C9784F", "#6E6A64"]


def card_langs(d):
    c = Card("langs", HALF, 380, title="Most Used Languages")
    langs = d["langs"][:6]
    tot = sum(b for _, b in d["langs"]) or 1
    rest = tot - sum(b for _, b in langs)
    items = [(n, b / tot) for n, b in langs]
    if rest > 0:
        items.append(("Other", rest / tot))
    cx, cy, rx, ry, irx, iry, dep = 175, 210, 128, 74, 66, 38, 24
    a = -math.pi / 2
    slices = []
    for i, (n, p) in enumerate(items):
        slices.append((n, p, a, a + 2 * math.pi * p, LANG_COLORS[i % len(LANG_COLORS)]))
        a += 2 * math.pi * p

    def pt(rx_, ry_, th, dyy=0):
        return f"{f1(cx + rx_ * math.cos(th))} {f1(cy + ry_ * math.sin(th) + dyy)}"

    def samples(a0, a1):
        n = max(2, int(abs(a1 - a0) / .05))
        return [a0 + (a1 - a0) * k / n for k in range(n + 1)]

    def runs(a0, a1, front):
        out, cur = [], []
        for th in samples(a0, a1):
            ok = (math.sin(th) >= 0) == front
            if ok:
                cur.append(th)
            elif cur:
                out.append(cur)
                cur = []
        if cur:
            out.append(cur)
        return [r for r in out if len(r) > 1]

    groups = []
    for i, (n, p, a0, a1, col) in enumerate(slices):
        parts = []
        for run in runs(a0, a1, False):  # inner back wall, seen through the hole
            parts.append('<path d="M' + "L".join(pt(irx, iry, t) for t in run) + "L" + "L".join(pt(irx, iry, t, dep) for t in reversed(run))
                         + f'z" fill="{mix(col, "#000", .55)}"/>')
        for run in runs(a0, a1, True):  # outer front wall
            parts.append('<path d="M' + "L".join(pt(rx, ry, t) for t in run) + "L" + "L".join(pt(rx, ry, t, dep) for t in reversed(run))
                         + f'z" fill="{mix(col, "#000", .35)}"/>')
        ss = samples(a0, a1)
        parts.append('<path d="M' + "L".join(pt(rx, ry, t) for t in ss) + "L" + "L".join(pt(irx, iry, t) for t in reversed(ss))
                     + f'z" fill="{col}" stroke="{BG}" stroke-width="1.5" stroke-linejoin="round"/>')
        cls = "sl lift" if i == 0 else "sl"
        groups.append(f'<g class="{cls}" style="animation-delay:{f1(.12 * i)}s">' + "".join(parts) + "</g>")
    # draw back-to-front: slices whose mid-angle is further back first
    order = sorted(range(len(slices)), key=lambda i: math.sin((slices[i][2] + slices[i][3]) / 2))
    c.add(f'<ellipse cx="{cx}" cy="{cy + dep + 14}" rx="{rx + 8}" ry="{ry * .55}" fill="#000" opacity=".35"/>')
    c.add("".join(groups[i] for i in order))
    c.css(".sl{animation:sl .9s cubic-bezier(.3,1.4,.5,1) both}@keyframes sl{from{opacity:0;transform:translateY(-40px)}}",
          ".lift{animation:sl .9s cubic-bezier(.3,1.4,.5,1) both,lift 4s ease-in-out 1.4s infinite}@keyframes lift{0%,100%{transform:none}50%{transform:translateY(-9px)}}")
    # legend
    lx, ly = 345, 120
    for i, (n, p, _, _, col) in enumerate(slices):
        y = ly + i * 31
        nm = n if W(n, "b5", 16) < 150 else n[:12] + "…"
        c.add(f'<g class="fi" style="animation-delay:{f1(.3 + .1 * i)}s"><rect x="{lx}" y="{y - 12}" width="14" height="14" rx="4" fill="{col}"/>'
              + c.t(lx + 24, y, nm, "b5", 16, TEXT) + c.t(HALF - 40, y, f"{p * 100:.1f}%", "fm", 14, MUTED, "end") + "</g>")
    c.css(".fi{animation:fi .8s ease-out both}@keyframes fi{from{opacity:0;transform:translateX(-10px)}}")
    if d["sample"]:
        c.sample_chip(y=338, x=40)
    return c


# ================================================================ 5 STREAK
def card_streak(d):
    c = Card("streak", FULL, 270, sample=d["sample"])
    cols = [FULL / 6, FULL / 2, FULL * 5 / 6]
    for x in (FULL / 3, FULL * 2 / 3):
        c.add(f'<line x1="{f1(x)}" y1="50" x2="{f1(x)}" y2="220" stroke="{BORDER}"/>')
    today = dt.date.today()
    # total
    x = cols[0]
    c.add(c.t(x, 128, fmt(d["total_all"]), "b8", 52, TEXT, "middle", 'class="b8 rise"'),
          c.t(x, 166, "Total Contributions", "b7", 18, TAN, "middle"),
          c.t(x, 194, f"{fdate(d['first_day'])} - Present", "fm", 13, MUTED, "middle"))
    # current streak ring
    x, cy, r = cols[1], 112, 58
    frac = min(1, d["streak_cur"] / max(1, d["streak_best"]))
    circ = 2 * math.pi * r
    c.defs(f'<linearGradient id="fl" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="{TAN}"/><stop offset="1" stop-color="{BUT}"/></linearGradient>')
    c.add(f'<circle cx="{f1(x)}" cy="{cy}" r="{r}" fill="none" stroke="#1C1E22" stroke-width="9"/>',
          f'<circle class="pr" cx="{f1(x)}" cy="{cy}" r="{r}" fill="none" stroke="url(#fl)" stroke-width="9" stroke-linecap="round" '
          f'stroke-dasharray="{f1(circ * frac)} {f1(circ)}" transform="rotate(-90 {f1(x)} {cy})"/>')
    c.css(f".pr{{animation:pr 1.6s cubic-bezier(.2,.8,.2,1) both}}@keyframes pr{{from{{stroke-dasharray:0 {f1(circ)}}}}}")
    fx, fy = x, cy - r
    flame = (f'<path d="M0-24C9-13 15-5 12 6C10 14-10 14-12 6C-15-4-5-8 0-24Z" fill="url(#fl)"/>'
             f'<path d="M0-9C4-4 6 0 5 5C4 9-4 9-5 5C-6 1-2-2 0-9Z" fill="#FFF1C9"/>')
    c.add(f'<circle cx="{f1(fx)}" cy="{fy}" r="19" fill="{BG}"/><g transform="translate({f1(fx)} {fy + 6})"><g class="flame">{flame}</g></g>')
    c.css(".flame{transform-origin:0 12px;animation:flame 1.1s ease-in-out infinite alternate}"
          "@keyframes flame{0%{transform:scale(1,1) skewX(0)}50%{transform:scale(.94,1.08) skewX(4deg)}100%{transform:scale(1.04,.95) skewX(-3deg)}}")
    c.add(c.t(x, cy + 15, str(d["streak_cur"]), "b8", 44, TEXT, "middle"),
          c.t(x, 210, "Current Streak", "b7", 18, BUT, "middle"))
    rng = d["streak_cur_rng"]
    c.add(c.t(x, 236, f"{fdate(rng[0], False)} - {fdate(rng[1], False)}" if rng else "start one today", "fm", 13, MUTED, "middle"))
    # longest
    x = cols[2]
    rng = d["streak_best_rng"]
    c.add(c.t(x, 128, str(d["streak_best"]), "b8", 52, TEXT, "middle", 'class="b8 rise"'),
          c.t(x, 166, "Longest Streak", "b7", 18, SAGE, "middle"),
          c.t(x, 194, f"{fdate(rng[0])} - {fdate(rng[1])}" if rng else "-", "fm", 13, MUTED, "middle"))
    c.css(".rise{animation:rise 1s cubic-bezier(.2,.8,.2,1) both}@keyframes rise{from{opacity:0;transform:translateY(14px)}}")
    return c


# ================================================================ 6 CONTRIBUTION TETRIS
def card_tetris(d):
    grid = d["grid"]
    ncol = (len(grid) + 6) // 7
    cs, gp = 15, 4
    st = cs + gp
    gw = ncol * st - gp
    x0 = (FULL - gw) / 2 + 14
    gy0 = 200
    H = gy0 + 7 * st + 70
    c = Card("tetris", FULL, H, title="Contribution Tetris", sub=f"{fmt(d['year_total'])} contributions in the last year", sample=d["sample"])
    P = 16.0
    drop_end = 9.0
    dt_col = drop_end / max(1, ncol - 1)
    rail_y, claw_y = 104, 150
    # rail
    c.add(f'<rect x="{f1(x0 - 30)}" y="{rail_y - 3}" width="{f1(gw + 60)}" height="6" rx="3" fill="#2A2D33"/>',
          f'<rect x="{f1(x0 - 34)}" y="{rail_y - 8}" width="8" height="16" rx="2" fill="#3A3E45"/>',
          f'<rect x="{f1(x0 + gw + 26)}" y="{rail_y - 8}" width="8" height="16" rx="2" fill="#3A3E45"/>')
    # month labels
    last_m, last_i = None, -9
    for i in range(ncol):
        day = grid[i * 7][0]
        if day.month != last_m:
            if i - last_i >= 3 and i < ncol - 2:
                c.add(c.t(x0 + i * st, gy0 - 12, day.strftime("%b"), "fm", 11, MUTED))
                last_i = i
            last_m = day.month
    for r, lab in ((1, "Mon"), (3, "Wed"), (5, "Fri")):
        c.add(c.t(x0 - 10, gy0 + r * st + 11.5, lab, "fm", 11, MUTED, "end"))
    # empty slots
    slots, cells, glints = [], [], []
    best = max(grid, key=lambda g: g[1])
    p = lambda t: f1(100 * t / P)
    kf = []
    for i, (day, n) in enumerate(grid):
        col, row = divmod(i, 7)
        x, y = x0 + col * st, gy0 + row * st
        slots.append(f'<rect x="{f1(x)}" y="{y}" width="{cs}" height="{cs}" rx="3.5" fill="none" stroke="#1C1E22"/>')
        lvl = d["level"](n)
        cells.append(f'<rect class="k{col} fb" style="--h:{claw_y + 14 - y}px" x="{f1(x)}" y="{y}" width="{cs}" height="{cs}" rx="3.5" fill="{HEAT[lvl]}"/>')
        glints.append(f'<rect x="{f1(x)}" y="{y}" width="{cs}" height="{cs}" rx="3.5" fill="#fff"/>')
    for col in range(ncol):
        t0 = col * dt_col
        land = t0 + .32
        clr = 12.6 + col * .012
        kf.append(f".k{col}{{animation:k{col} {P}s infinite}}@keyframes k{col}{{0%,{p(t0)}%{{opacity:0;transform:translateY(var(--h))}}"
                  f"{p(t0 + .04)}%{{opacity:1}}{p(land)}%{{transform:translateY(0);animation-timing-function:ease-out}}"
                  f"{p(land + .1)}%{{transform:translateY(-4px)}}{p(land + .2)}%,{p(clr)}%{{opacity:1;transform:none}}"
                  f"{p(clr + .45)}%{{opacity:.9;transform:scale(1.55)}}{p(clr + .8)}%,100%{{opacity:0;transform:scale(.2)}}}}")
    c.css("".join(kf))
    c.add("".join(slots), "<g>" + "".join(cells) + "</g>")
    # light sweep through the squares via a mask
    c.defs('<linearGradient id="sw" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#000"/><stop offset=".5" stop-color="#fff"/><stop offset="1" stop-color="#000"/></linearGradient>',
           f'<mask id="swm" maskUnits="userSpaceOnUse" x="0" y="0" width="{FULL}" height="{H}"><rect class="swb" x="{f1(x0 - 140)}" y="{gy0 - 10}" width="140" height="{7 * st + 20}" fill="url(#sw)"/></mask>')
    c.add(f'<g mask="url(#swm)" opacity=".28" class="m">' + "".join(glints) + "</g>")
    c.css(f".swb{{animation:swb {P}s linear infinite}}@keyframes swb{{0%,{p(9.6)}%{{transform:translateX(0)}}{p(12.2)}%,100%{{transform:translateX({f1(gw + 160)}px)}}}}")
    # today pulse
    ti = len(grid) - 1
    tc, tr = divmod(ti, 7)
    tx, ty = x0 + tc * st + cs / 2, gy0 + tr * st + cs / 2
    c.add(f'<circle class="tp fb" cx="{f1(tx)}" cy="{f1(ty)}" r="10" fill="none" stroke="{TEXT}" stroke-width="1.5"/>')
    c.css(".tp{animation:tp 1.8s ease-out infinite}@keyframes tp{0%{opacity:.9;transform:scale(.6)}100%{opacity:0;transform:scale(1.4)}}")
    # busiest-day tooltip
    bi = grid.index(best)
    bc, br = divmod(bi, 7)
    bx, by = x0 + bc * st + cs / 2, gy0 + br * st
    lab = f"{best[1]} on {best[0].strftime('%a, %b %-d')}"
    tw = W(lab, "fm", 12) + 22
    tx0 = min(max(bx - tw / 2, 20), FULL - 20 - tw)
    c.add(f'<g class="tip"><path d="M{f1(bx - 6)} {by - 8}l6 7 6-7z" fill="{TEXT}"/><rect x="{f1(tx0)}" y="{by - 36}" width="{f1(tw)}" height="28" rx="8" fill="{TEXT}"/>'
          + c.t(tx0 + tw / 2, by - 17.5, lab, "fm", 12, INK, "middle") + "</g>")
    c.css(f".tip{{animation:tip {P}s infinite}}@keyframes tip{{0%,{p(9.4)}%{{opacity:0;transform:translateY(6px)}}{p(9.9)}%,{p(12.4)}%{{opacity:1;transform:none}}{p(12.7)}%,100%{{opacity:0}}}}")
    # gantry crane, synced with the drops
    tro = (f'<line x1="0" y1="{rail_y + 6}" x2="0" y2="{claw_y - 6}" stroke="#7A746C" stroke-width="2" class="cab"/>'
           f'<rect x="-17" y="{rail_y - 11}" width="34" height="16" rx="3" fill="{BUT}"/>'
           f'<rect x="-17" y="{rail_y - 11}" width="34" height="5" rx="2" fill="#FFE9A3"/>'
           f'<circle cx="-9" cy="{rail_y + 6}" r="3.5" fill="#3A3E45"/><circle cx="9" cy="{rail_y + 6}" r="3.5" fill="#3A3E45"/>'
           f'<g class="claw"><path d="M-11 {claw_y - 8}h22M-11 {claw_y - 8}l-3 10M11 {claw_y - 8}l3 10" stroke="#C9C2B8" stroke-width="2.5" fill="none" stroke-linecap="round"/>'
           f'<rect x="{-cs / 2}" y="{claw_y - 5}" width="{cs}" height="{cs}" rx="3.5" fill="{TAN}"/></g>')
    cx0, cx1 = x0 + cs / 2, x0 + (ncol - 1) * st + cs / 2
    c.add(f'<g class="crane" style="transform:translateX({f1(cx1)}px)">{tro}</g>')
    c.css(f".crane{{animation:crane {P}s infinite}}@keyframes crane{{0%{{transform:translateX({f1(cx0)}px);animation-timing-function:linear}}"
          f"{p(drop_end)}%,{p(12.6)}%{{transform:translateX({f1(cx1)}px);animation-timing-function:ease-in-out}}100%{{transform:translateX({f1(cx0)}px)}}}}",
          f".claw{{animation:claw {f1(dt_col)}s ease-in-out infinite}}@keyframes claw{{50%{{transform:translateY(3px)}}}}")
    # legend
    ly = gy0 + 7 * st + 34
    lx = x0 + gw - 6 * 19 - 40
    c.add(c.t(lx - 10, ly + 11.5, "Less", "fm", 11, MUTED, "end"))
    for k, h in enumerate(HEAT):
        c.add(f'<rect x="{f1(lx + k * 19)}" y="{ly}" width="15" height="15" rx="3.5" fill="{h}"/>')
    c.add(c.t(lx + 6 * 19 + 4, ly + 11.5, "More", "fm", 11, MUTED))
    c.add(c.t(x0, ly + 11.5, f"busiest day: {best[1]} · today pulses", "fm", 11, MUTED))
    return c


# ================================================================ 7 ACTIVITY RIBBON
def card_activity(d):
    c = Card("activity", FULL, 400, title="Contribution Activity", sub="last 60 days", sample=d["sample"])
    vals = [n for _, n in d["last60"]]
    mx = max(vals) or 1
    left, right, base, top = 80, FULL - 90, 330, 120
    dx, dy = 22, -16
    span = (right - left - dx)
    xs = [left + span * i / 59 for i in range(60)]
    hs = [(base - top - 30) * v / mx for v in vals]
    # floor grid (isometric)
    g = []
    for k in range(0, 61, 5):
        x = left + span * k / 60
        g.append(f'<line x1="{f1(x)}" y1="{base}" x2="{f1(x + dx)}" y2="{base + dy}"/>')
    for k in range(3):
        y = base + dy * k / 2
        g.append(f'<line x1="{f1(left + dx * k / 2)}" y1="{f1(y)}" x2="{f1(left + span + dx * k / 2)}" y2="{f1(y)}"/>')
    c.add(f'<g stroke="#23262B" stroke-width="1">' + "".join(g) + "</g>")
    for k in range(5):  # value guides
        v = mx * k / 4
        y = base - (base - top - 30) * k / 4
        c.add(f'<line x1="{left}" y1="{f1(y)}" x2="{f1(left + span)}" y2="{f1(y)}" stroke="#1A1C20" stroke-dasharray="2 6"/>')
        c.add(c.t(left - 12, y + 4, str(int(round(v))), "fm", 11, "#6E6A64", "end"))
    # roof quads
    roof = []
    for i in range(59):
        x1, x2 = xs[i], xs[i + 1]
        y1, y2 = base - hs[i], base - hs[i + 1]
        t = ((hs[i] + hs[i + 1]) / 2) / (base - top - 30)
        colr = mix(mix(BUT, TAN, t), "#000", .1 * (1 - t))
        roof.append(f'<path d="M{f1(x1)} {f1(y1)}L{f1(x2)} {f1(y2)}l{dx} {dy}L{f1(x1 + dx)} {f1(y1 + dy)}z" fill="{colr}" stroke="{colr}" stroke-width=".6"/>')
    front = f"M{f1(xs[0])} {base}" + "".join(f"L{f1(x)} {f1(base - h)}" for x, h in zip(xs, hs)) + f"L{f1(xs[-1])} {base}z"
    side = f'<path d="M{f1(xs[-1])} {base}L{f1(xs[-1])} {f1(base - hs[-1])}l{dx} {dy}V{base + dy}z" fill="{mix(TAN, "#000", .55)}"/>'
    c.defs(f'<linearGradient id="ff" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{TAN}" stop-opacity=".95"/>'
           f'<stop offset="1" stop-color="#5A2A12" stop-opacity=".35"/></linearGradient>')
    c.add(f'<g class="rb">{"".join(roof)}{side}<path d="{front}" fill="url(#ff)"/>'
          f'<path d="M{f1(xs[0])} {f1(base - hs[0])}' + "".join(f"L{f1(x)} {f1(base - h)}" for x, h in zip(xs, hs)) + f'" fill="none" stroke="{BUT}" stroke-width="1.6" stroke-linejoin="round"/></g>')
    c.css(".rb{transform-box:fill-box;transform-origin:50% 100%;animation:rb 1.6s cubic-bezier(.2,.8,.2,1) both}@keyframes rb{from{transform:scaleY(0)}}")
    # rider on the ridge
    ridge = "M" + " L".join(f"{f1(x + dx / 2)} {f1(base - h + dy / 2)}" for x, h in zip(xs, hs))
    c.add(f'<g class="m"><circle r="6" fill="{TEXT}" stroke="{TAN}" stroke-width="3"><animateMotion dur="9s" begin="1.6s" repeatCount="indefinite" path="{ridge}"/></circle></g>')
    # peak tag
    pi_ = vals.index(mx)
    px, py = xs[pi_] + dx / 2, base - hs[pi_] + dy / 2
    lab = f"peak · {mx} on {d['last60'][pi_][0].strftime('%b %-d')}"
    tw = W(lab, "fm", 12) + 22
    tx0 = min(max(px - tw / 2, 30), FULL - 30 - tw)
    c.add(f'<g class="pk"><line x1="{f1(px)}" y1="{f1(py - 8)}" x2="{f1(px)}" y2="{f1(py - 26)}" stroke="{TEXT}" stroke-width="1.2"/>'
          f'<rect x="{f1(tx0)}" y="{f1(py - 54)}" width="{f1(tw)}" height="28" rx="8" fill="{TEXT}"/>'
          + c.t(tx0 + tw / 2, py - 35.5, lab, "fm", 12, INK, "middle") + "</g>")
    c.css(".pk{animation:pk .6s ease-out 1.5s both}@keyframes pk{from{opacity:0;transform:translateY(8px)}}")
    for k in range(0, 60, 10):
        c.add(c.t(xs[k], base + 26, d["last60"][k][0].strftime("%b %-d"), "fm", 11, MUTED, "middle"))
    c.add(c.t(xs[-1], base + 26, "today", "fm", 11, TAN, "middle"))
    return c


# ================================================================ 8 TROPHIES
TIERS = {"commits": (100, 500, 1500), "stars": (10, 50, 200), "prs": (10, 50, 150), "repos": (10, 30, 60),
         "followers": (10, 50, 200), "issues": (5, 25, 100), "years": (1, 3, 5)}
METALS = {3: ("Gold", "#FFF3C4", "#FFD45C", "#9C6A12", "S"), 2: ("Silver", "#FFFFFF", "#CFCAC2", "#6E6A64", "A"),
          1: ("Bronze", "#FFD9B8", "#D98A4E", "#6B3714", "B"), 0: ("Locked", "#5A5650", "#3A3733", "#24221F", "C")}


def card_trophies(d):
    c = Card("trophies", FULL, 400, title="Trophy Cabinet", sub="auto-ranked from live stats", sample=d["sample"])
    vals = {"commits": d["commits"], "stars": d["stars"], "prs": d["prs"], "repos": d["repos"],
            "followers": d["followers"], "issues": d["issues"], "years": int(d["years"])}
    names = {"commits": "Commits", "stars": "Stars", "prs": "Pull Requests", "repos": "Repositories",
             "followers": "Followers", "issues": "Issues", "years": "Years on GitHub"}
    rows = []
    for k, v in vals.items():
        th = TIERS[k]
        tier = sum(v >= t for t in th)
        nxt = th[tier] if tier < 3 else th[-1]
        prev = th[tier - 1] if tier > 0 else 0
        prog = 1.0 if tier == 3 else (v - prev) / max(1, nxt - prev)
        rows.append((tier, prog, k, v, nxt))
    rows.sort(key=lambda r: (-r[0], -r[1]))
    for t, (_, hi, mid, lo, _) in METALS.items():
        c.defs(f'<linearGradient id="mt{t}" x1="0" y1="0" x2=".5" y2="0" spreadMethod="repeat">'
               f'<stop offset="0" stop-color="{lo}"/><stop offset=".3" stop-color="{mid}"/><stop offset=".5" stop-color="{hi}"/>'
               f'<stop offset=".7" stop-color="{mid}"/><stop offset="1" stop-color="{lo}"/>'
               + ("" if STATIC else '<animateTransform attributeName="gradientTransform" type="translate" values="0 0;.5 0" dur="3.5s" repeatCount="indefinite"/>')
               + "</linearGradient>")
    c.defs('<linearGradient id="spot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#FFF6E0" stop-opacity=".16"/><stop offset="1" stop-color="#FFF6E0" stop-opacity="0"/></linearGradient>',
           '<linearGradient id="ped" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#24272C"/><stop offset="1" stop-color="#17191C"/></linearGradient>')
    sp = (FULL - 80) / 7
    for i, (tier, prog, k, v, nxt) in enumerate(rows):
        x = 40 + sp * (i + .5)
        name, hi, mid, lo, letter = METALS[tier]
        c.add(f'<path class="spt" style="animation-delay:{f1(i * .4)}s" d="M{f1(x - 10)} 80h20l58 220h-136z" fill="url(#spot)"/>')
        cup = (f'<path d="M-24 -66C-44 -66 -44 -36 -18 -32M24 -66C44 -66 44 -36 18 -32" fill="none" stroke="url(#mt{tier})" stroke-width="6" stroke-linecap="round"/>'
               f'<path d="M-30 -72H30C30 -40 18 -22 0 -20C-18 -22 -30 -40 -30 -72Z" fill="url(#mt{tier})"/>'
               f'<ellipse cx="0" cy="-72" rx="30" ry="6" fill="{lo}"/><ellipse cx="0" cy="-72" rx="26" ry="4" fill="{mix(lo, "#000", .3)}"/>'
               f'<rect x="-5" y="-20" width="10" height="16" fill="url(#mt{tier})"/>'
               f'<path d="M-20 -4H20L24 8H-24Z" fill="url(#mt{tier})"/>'
               + c.t(1, -39, letter, "b8", 22, mix(lo, "#fff", .25), "middle")
               + c.t(0, -40, letter, "b8", 22, mix(lo, "#000", .35), "middle"))
        op = "" if tier else ' opacity=".55"'
        c.add(f'<g transform="translate({f1(x)} 208)"{op}><g class="fl" style="animation-delay:{f1(i * .35)}s">{cup}</g></g>')
        c.add(f'<ellipse cx="{f1(x)}" cy="236" rx="30" ry="5" fill="#000" opacity=".4"/>')
        # pedestal
        pw = 128
        c.add(f'<path d="M{f1(x - pw / 2)} 248L{f1(x - pw / 2 + 10)} 238H{f1(x + pw / 2 - 10)}L{f1(x + pw / 2)} 248Z" fill="#2E3238"/>',
              f'<rect x="{f1(x - pw / 2)}" y="248" width="{pw}" height="58" fill="url(#ped)" stroke="{BORDER}"/>')
        lab = names[k]
        c.add(c.t(x, 270, lab, "fm", fit(lab, "fm", 12, pw - 14), MUTED, "middle"),
              c.t(x, 296, fmt(v), "b7", 20, TEXT, "middle"))
        # progress
        bw = pw - 20
        c.add(f'<rect x="{f1(x - bw / 2)}" y="320" width="{bw}" height="5" rx="2.5" fill="#1C1E22"/>',
              f'<rect class="pg" x="{f1(x - bw / 2)}" y="320" width="{f1(max(4, bw * prog))}" height="5" rx="2.5" fill="{mid if tier else MUTED}"/>')
        cap = f"{name.upper()} · max" if tier == 3 else f"{name.upper()} · next {fmt(nxt)}"
        c.add(c.t(x, 344, cap, "fm", 10, mid if tier else "#6E6A64", "middle"))
    c.css(".fl{animation:fl 3.6s ease-in-out infinite}@keyframes fl{50%{transform:translateY(-8px)}}",
          ".spt{animation:spt 5s ease-in-out infinite}@keyframes spt{50%{opacity:.55}}",
          ".pg{transform-box:fill-box;transform-origin:left;animation:pg 1.4s cubic-bezier(.2,.8,.2,1) both}@keyframes pg{from{transform:scaleX(0)}}")
    return c


# ================================================================ 9 ACHIEVEMENTS
def glyph(name):
    n = name.lower()
    S = f'fill="none" stroke="{TEXT}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"'
    F = f'fill="{TEXT}"'
    if "shark" in n:
        return f'<path d="M-16 8C-6 6 2-6 3-17C9-7 12 2 17 8Z" {F}/><path d="M-18 14q4.5-4 9 0t9 0 9 0 9 0" {S}/>'
    if "yolo" in n:
        return f'<path d="M0-18V4" {S}/><circle cx="0" cy="13" r="3" {F}/><path d="M-12-6l12-12 12 12" {S}/>'
    if "quickdraw" in n:
        return f'<path d="M3-19L-10 3h9L-3 19 11-4H2z" {F}/>'
    if "starstruck" in n:
        pts = " ".join(f"{f1(17 * (1 if k % 2 == 0 else .45) * math.cos(-math.pi / 2 + k * math.pi / 5))},{f1(17 * (1 if k % 2 == 0 else .45) * math.sin(-math.pi / 2 + k * math.pi / 5))}" for k in range(10))
        return f'<polygon points="{pts}" {F}/>'
    if "pair" in n:
        return f'<circle cx="-7" cy="-7" r="6" {S}/><circle cx="8" cy="-7" r="6" {S}/><path d="M-18 15c1-8 7-11 11-11s6 2 7 4c1-2 3-4 7-4s10 3 11 11" {S}/>'
    if "galaxy" in n:
        return f'<circle r="5" {F}/><ellipse rx="17" ry="7" {S} transform="rotate(-25)"/><circle cx="14" cy="-10" r="2.5" {F}/>'
    if "arctic" in n:
        return "".join(f'<path d="M0 0V-17M0-10l-5-5M0-10l5-5" {S} transform="rotate({a})"/>' for a in range(0, 360, 60))
    if "heart" in n or "sponsor" in n:
        extra = f'<path d="M0-6v10M-5-1h10" stroke="{BG}" stroke-width="3" stroke-linecap="round"/>' if "sponsor" in n else ""
        return f'<path d="M0 16C-22 2-16-16-6-14c3 .5 5 3 6 5 1-2 3-4.5 6-5C16-16 22 2 0 16Z" {F}/>' + extra
    if "sourcerer" in n:
        return f'<circle cx="-9" cy="-12" r="4" {S}/><circle cx="-9" cy="13" r="4" {S}/><circle cx="10" cy="-3" r="4" {S}/><path d="M-9-8V9M10 1c0 6-9 5-17 9" {S}/>'
    return f'<path d="M0-16L4-4 16-4 6 4 10 16 0 8-10 16-6 4-16-4-4-4Z" {F}/>'


def card_achievements(d):
    ach = d["achievements"][:16]
    per = min(8, max(1, len(ach)))
    rows = (len(ach) + per - 1) // per
    H = 110 + rows * 170
    c = Card("achievements", FULL, H, title="GitHub Achievements", sub=f"{len(ach)} unlocked", sample=d["ach_sample"])
    cols = [TAN, BUT, SAGE, BLUSH]
    sp = min(150, (FULL - 80) / per)
    for i, (name, tier) in enumerate(ach):
        r_, k = divmod(i, per)
        n_in_row = min(per, len(ach) - r_ * per)
        x = FULL / 2 + (k - (n_in_row - 1) / 2) * sp
        y = 165 + r_ * 170
        col = cols[i % 4]
        hexp = lambda R: " ".join(f"{f1(R * math.cos(math.pi / 6 + a * math.pi / 3))},{f1(R * math.sin(math.pi / 6 + a * math.pi / 3))}" for a in range(6))
        badge = (f'<polygon points="{hexp(50)}" fill="{mix(col, "#000", .45)}" transform="translate(0 5)"/>'
                 f'<polygon points="{hexp(50)}" fill="{col}"/><polygon points="{hexp(41)}" fill="{mix(col, BG, .55)}"/>'
                 f'<polygon points="{hexp(41)}" fill="none" stroke="{mix(col, "#fff", .4)}" stroke-opacity=".5" stroke-width="1.5"/>'
                 + glyph(name))
        if tier:
            tw = W(tier, "b8", 14) + 16
            badge += (f'<rect x="{f1(26)}" y="22" width="{f1(tw)}" height="22" rx="11" fill="{TEXT}" stroke="{BG}" stroke-width="3"/>'
                      + c.t(26 + tw / 2, 38, tier, "b8", 14, INK, "middle"))
        c.add(f'<g transform="translate({f1(x)} {y})"><g class="hx" style="animation-delay:{f1(i * .15)}s,{f1(4 + i * 1.7)}s">{badge}</g></g>')
        nm = name if W(name, "fm", 12) < sp - 8 else name[:14] + "…"
        c.add(c.t(x, y + 80, nm, "fm", 12, MUTED, "middle"))
    c.css(".hx{animation:hx 1s cubic-bezier(.3,1.5,.5,1) both,flip 12s ease-in-out infinite}"
          "@keyframes hx{from{opacity:0;transform:rotate(-200deg) scale(.2)}}"
          "@keyframes flip{0%,90%{transform:scaleX(1)}95%{transform:scaleX(-1)}100%{transform:scaleX(1)}}")
    return c


# ================================================================ 10 COMPETITIVE PROGRAMMING
def card_cp(d):
    plats = CFG["platforms"][:4]
    c = Card("cp", FULL, 330, title="Competitive Programming", sample=CFG.get("platforms_sample", False))
    cols = [TAN, BLUSH, SAGE, BUT]
    gap = 20
    cw = (FULL - 80 - 3 * gap) / 4
    ch = 200
    c.defs('<linearGradient id="shine" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
           '<stop offset=".5" stop-color="#fff" stop-opacity=".45"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>')
    for i, p in enumerate(plats):
        x, y = 40 + i * (cw + gap), 96
        col = cols[i]
        c.defs(f'<clipPath id="cpc{i}"><rect x="{f1(x)}" y="{y}" width="{f1(cw)}" height="{ch}" rx="16"/></clipPath>')
        inner = [f'<rect x="{f1(x)}" y="{y}" width="{f1(cw)}" height="{ch}" rx="16" fill="{col}"/>',
                 f'<g clip-path="url(#cpc{i})">{icon(p["icon"], x + cw - 40, y + ch - 46, 150, INK, "opacity=\".1\"")}'
                 f'<rect class="sh" style="animation-delay:{f1(i * .8)}s" x="{f1(x - 120)}" y="{y - 20}" width="90" height="{ch + 40}" fill="url(#shine)" transform="skewX(-18)"/></g>',
                 icon(p["icon"], x + 34, y + 36, 24, INK),
                 c.t(x + 56, y + 43, p["name"], "b8", fit(p["name"], "b8", 21, cw - 76), INK),
                 c.t(x + 22, y + 116, fmt(p["value"]), "b8", 52, INK),
                 c.t(x + 26 + W(fmt(p["value"]), "b8", 52), y + 116, p["unit"], "b7", 18, mix(INK, col, .3)),
                 c.t(x + 22, y + 146, p["detail"], "fm", fit(p["detail"], "fm", 12, cw - 44), mix(INK, col, .25))]
        prog = min(1, p["value"] / max(1, p.get("goal", p["value"] or 1)))
        bw = cw - 44
        inner += [f'<rect x="{f1(x + 22)}" y="{y + 166}" width="{f1(bw)}" height="8" rx="4" fill="{INK}" opacity=".15"/>',
                  f'<rect class="pg" x="{f1(x + 22)}" y="{y + 166}" width="{f1(max(8, bw * prog))}" height="8" rx="4" fill="{INK}"/>',
                  c.t(x + cw - 22, y + 190, f"goal {fmt(p.get('goal', 0))}", "fm", 10, mix(INK, col, .3), "end")]
        c.add(f'<g class="flo" style="animation-delay:{f1(-i * .9)}s">' + "".join(inner) + "</g>")
    c.css(".flo{animation:flo 4s ease-in-out infinite}@keyframes flo{50%{transform:translateY(-5px)}}",
          ".sh{animation:sh 5s ease-in-out infinite}@keyframes sh{0%,60%{transform:skewX(-18deg) translateX(0)}100%{transform:skewX(-18deg) translateX(520px)}}",
          ".pg{transform-box:fill-box;transform-origin:left;animation:pg 1.4s cubic-bezier(.2,.8,.2,1) both}@keyframes pg{from{transform:scaleX(0)}}")
    return c


# ================================================================ 11 PROJECTS
LANG_DOT = {"Python": "#3572A5", "TypeScript": "#3178C6", "JavaScript": "#F1E05A", "Dart": "#00B4AB", "Kotlin": "#A97BFF"}


def card_project(i, p):
    cols = [TAN, BLUSH, SAGE, BUT]
    col = cols[i % 4]
    c = Card(f"project-{i + 1}", HALF, 214, fill=col, stroke=mix(col, "#000", .2))
    c.defs('<linearGradient id="shine" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/>'
           '<stop offset=".5" stop-color="#fff" stop-opacity=".4"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>',
           f'<clipPath id="pc"><rect width="{HALF}" height="214" rx="{RADIUS}"/></clipPath>')
    c.add(f'<g clip-path="url(#pc)"><rect class="sh" x="-140" y="-20" width="100" height="260" fill="url(#shine)" transform="skewX(-18)"/></g>')
    # repo glyph
    c.add(f'<path d="M34 30h14a3 3 0 0 1 3 3v19H37a3 3 0 0 0-3 3zM34 55a3 3 0 0 0 3 3h3M44 58h7" fill="none" stroke="{INK}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>')
    ns = fit(p["name"], "b8", 28, HALF - 200)
    c.add(c.t(64, 52, p["name"], "b8", ns, INK))
    px = 64 + W(p["name"], "b8", ns) + 14
    c.add(f'<rect x="{f1(px)}" y="33" width="{f1(W("Public", "fm", 12) + 20)}" height="24" rx="12" fill="none" stroke="{INK}" stroke-opacity=".55"/>'
          + c.t(px + 10, 49.5, "Public", "fm", 12, mix(INK, col, .2)))
    lines = wrap(p["desc"], "b5", 17, HALF - 70)[:2]
    for k, l in enumerate(lines):
        c.add(c.t(34, 98 + k * 25, l, "b5", 17, mix(INK, col, .12)))
    # language pill
    lang = p.get("lang", "")
    lw = W(lang, "fm", 13) + 36
    c.add(f'<rect x="34" y="160" width="{f1(lw)}" height="30" rx="15" fill="{INK}"/>'
          f'<circle cx="51" cy="175" r="5.5" fill="{LANG_DOT.get(lang, col)}"/>' + c.t(62, 179.5, lang, "fm", 13, TEXT))
    # tech chips (right aligned)
    for k, slug in enumerate(reversed(p.get("tech", [])[:5])):
        cx = HALF - 50 - k * 44
        c.add(f'<g class="chip" style="animation-delay:{f1(-k * .5)}s"><circle cx="{cx}" cy="175" r="18" fill="#FFF8EE" stroke="{INK}" stroke-opacity=".2"/>'
              + icon(slug, cx, 175, 19, on_light(icon_hex(slug))) + "</g>")
    c.css(".sh{animation:sh 6s ease-in-out infinite}@keyframes sh{0%,55%{transform:skewX(-18deg) translateX(0)}100%{transform:skewX(-18deg) translateX(900px)}}",
          ".chip{animation:chip 3.6s ease-in-out infinite}@keyframes chip{50%{transform:translateY(-3px)}}")
    return c


# ================================================================ 12 BUTTONS + FOOTER
def card_button(i, l):
    c = Card(f"btn-{l['label'].lower()}", 200, 64, radius=14)
    accents = [TAN, BUT, SAGE, BLUSH]
    acc = accents[i % 4]
    lw = W(l["label"], "b7", 17)
    tot = 24 + 10 + lw
    x0 = (200 - tot) / 2
    c.add(icon(l["icon"], x0 + 12, 30, 22, on_dark(icon_hex(l["icon"]))), c.t(x0 + 34, 36, l["label"], "b7", 17, TEXT))
    c.defs(f'<filter id="gl" x="-20%" y="-300%" width="140%" height="700%"><feGaussianBlur stdDeviation="3"/></filter>')
    c.add(f'<g class="ul"><rect x="40" y="51" width="120" height="3" rx="1.5" fill="{acc}" filter="url(#gl)"/>'
          f'<rect x="40" y="51" width="120" height="3" rx="1.5" fill="{acc}"/></g>')
    c.css(f".ul{{transform-box:fill-box;transform-origin:center;animation:ul 3s ease-in-out infinite;animation-delay:{f1(-i * .43)}s}}"
          "@keyframes ul{0%,100%{transform:scaleX(.35);opacity:.55}50%{transform:scaleX(1);opacity:1}}")
    return c


def card_footer():
    s = CFG.get("footer", "")
    c = Card("footer", FULL, 84)
    w = W(s, "fm", 18)
    pre = "$ "
    pw = W(pre, "fm", 18)
    x0 = (FULL - w - pw) / 2
    n = len(s)
    P = 10
    c.defs(f'<clipPath id="tc"><rect class="tk" x="{f1(x0 + pw)}" y="20" width="{f1(w + 2)}" height="40"/></clipPath>')
    c.add(c.t(x0, 48, pre, "fm", 18, TAN), f'<g clip-path="url(#tc)">{c.t(x0 + pw, 48, s, "fm", 18, TEXT)}</g>',
          f'<rect class="cu" x="{f1(x0 + pw + w + 3)}" y="31" width="10" height="21" fill="{TAN}"/>')
    c.css(f".tk{{transform-box:fill-box;transform-origin:left;animation:tk {P}s infinite}}"
          f"@keyframes tk{{0%{{transform:scaleX(0);animation-timing-function:steps({n})}}45%,100%{{transform:scaleX(1)}}}}",
          f".cu{{animation:cu {P}s infinite,bl 1s steps(1) infinite}}"
          f"@keyframes cu{{0%{{transform:translateX(-{f1(w + 3)}px);animation-timing-function:steps({n})}}45%,100%{{transform:none}}}}"
          "@keyframes bl{50%{opacity:0}}")
    return c


# ================================================================ README
def readme(cards):
    u = CFG["username"]
    img = lambda n, w="100%": f'<img src="profile/cards/{n}.svg" width="{w}" alt="{n}"/>'
    out = ["<!-- generated by profile/render.py - edit profile/config.json instead -->",
           f'<p align="center">{img("header")}</p>',
           f'<p align="center"><img src="https://komarev.com/ghpvc/?username={u}&amp;label=profile%20views&amp;color=FF8A3D&amp;style=flat-square" alt="profile views"/></p>',
           f'<p align="center">{img("about")}</p>',
           f'<p align="center">{img("stack")}</p>',
           f'<p align="center">{img("stats", "49%")} {img("langs", "49%")}</p>',
           f'<p align="center">{img("streak")}</p>',
           f'<p align="center">{img("tetris")}</p>',
           f'<p align="center">{img("activity")}</p>',
           f'<p align="center">{img("trophies")}</p>',
           f'<p align="center">{img("achievements")}</p>',
           f'<p align="center">{img("cp")}</p>']
    projs = CFG["projects"][:4]
    for k in range(0, len(projs), 2):
        row = " ".join(f'<a href="{esc(p["url"])}">{img(f"project-{k + j + 1}", "49%")}</a>' for j, p in enumerate(projs[k:k + 2]))
        out.append(f'<p align="center">{row}</p>')
    btns = " ".join(f'<a href="{esc(l["url"])}">{img("btn-" + l["label"].lower(), "13.4%")}</a>' for l in CFG["links"][:7])
    out.append(f'<p align="center">{btns}</p>')
    out.append(f'<p align="center">{img("footer")}</p>')
    with open(os.path.join(REPO, "README.md"), "w", encoding="utf-8") as o:
        o.write("\n\n".join(out) + "\n")


def main():
    print("rendering profile cards" + (" (STATIC)" if STATIC else ""))
    d = load_data()
    cards = [card_header(d), card_about(d), card_stack(d), card_stats(d), card_langs(d), card_streak(d),
             card_tetris(d), card_activity(d), card_trophies(d), card_achievements(d), card_cp(d)]
    cards += [card_project(i, p) for i, p in enumerate(CFG["projects"][:4])]
    cards += [card_button(i, l) for i, l in enumerate(CFG["links"][:7])]
    cards.append(card_footer())
    for c in cards:
        c.save()
    readme(cards)
    print("done")


if __name__ == "__main__":
    main()
