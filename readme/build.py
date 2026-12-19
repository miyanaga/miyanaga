# /// script
# requires-python = ">=3.11"
# dependencies = ["fonttools>=4.50", "brotli>=1.1", "pillow>=10"]
# ///
"""Build the profile README and its SVG images from readme/content.json and public GitHub data.

  uv run readme/build.py            # needs GITHUB_TOKEN (or `gh auth token`)
  uv run readme/build.py --offline  # reuse readme/.cache/github.json

Text in the SVGs uses Noto Sans JP / JetBrains Mono, subset and embedded per image,
so every viewer sees the same thing. Each image comes in a light and a dark variant.
"""

from __future__ import annotations

import base64
import datetime as dt
import html
import io
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

from fontTools import subset as ftsubset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "readme"
ASSETS = ROOT / "assets"
CACHE = HERE / ".cache"
FONT_URLS = {
    "NotoSansJP.ttf": "https://github.com/google/fonts/raw/main/ofl/notosansjp/NotoSansJP%5Bwght%5D.ttf",
    "JetBrainsMono.ttf": "https://github.com/google/fonts/raw/main/ofl/jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf",
}
W = 880  # every image is 880 wide (tiles are 440) so the README lines up at any width

THEMES = {
    "light": {
        "bg": "#ffffff", "card": "#f6f8fa", "fg": "#1f2328", "mute": "#59636e", "dim": "#818b98",
        "line": "#d1d9e0", "accent": "#4f46e5", "accent2": "#0891b2", "chip": "#eef0ff",
        "heat": ["#ebedf0", "#c7d2fe", "#818cf8", "#4f46e5", "#312e81"],
    },
    "dark": {
        "bg": "#0d1117", "card": "#151b23", "fg": "#e6edf3", "mute": "#9198a1", "dim": "#656c76",
        "line": "#30363d", "accent": "#a5b4fc", "accent2": "#67e8f9", "chip": "#1e1b4b",
        "heat": ["#161b22", "#312e81", "#4f46e5", "#818cf8", "#c7d2fe"],
    },
}


# ---------------------------------------------------------------- fonts

class Fonts:
    """Static instances of the variable fonts, for measuring and for embedding subsets."""

    def __init__(self) -> None:
        fdir = HERE / "fonts"
        fdir.mkdir(exist_ok=True)
        self.fonts: dict[tuple[str, int], TTFont] = {}
        self.blobs: dict[tuple[str, int], bytes] = {}
        for family, fname in (("sans", "NotoSansJP.ttf"), ("mono", "JetBrainsMono.ttf")):
            src = fdir / fname
            if not src.exists():
                print(f"downloading {fname}", file=sys.stderr)
                urllib.request.urlretrieve(FONT_URLS[fname], src)
            for weight in (400, 700):
                static = CACHE / f"{src.stem}-{weight}.ttf"
                if not static.exists():
                    CACHE.mkdir(exist_ok=True)
                    vf = TTFont(src)
                    instancer.instantiateVariableFont(vf, {"wght": weight}, inplace=True)
                    vf.save(static)
                self.blobs[(family, weight)] = static.read_bytes()
                self.fonts[(family, weight)] = TTFont(io.BytesIO(self.blobs[(family, weight)]))
        self._adv: dict[tuple[str, int], tuple[dict, dict, int]] = {}
        for key, f in self.fonts.items():
            self._adv[key] = (f.getBestCmap(), f["hmtx"].metrics, f["head"].unitsPerEm)

    def width(self, s: str, size: float, family: str = "sans", weight: int = 400) -> float:
        cmap, hmtx, upm = self._adv[(family, weight)]
        total = 0
        for ch in s:
            g = cmap.get(ord(ch))
            total += hmtx[g][0] if g else upm * 0.6
        return total * size / upm

    def face(self, family: str, weight: int, chars: str) -> str:
        opts = ftsubset.Options()
        opts.flavor = "woff2"
        opts.layout_features = ["kern", "liga", "palt"] if family == "sans" else ["kern"]
        opts.name_IDs = []
        opts.hinting = False
        f = TTFont(io.BytesIO(self.blobs[(family, weight)]), recalcTimestamp=False)
        sub = ftsubset.Subsetter(opts)
        sub.populate(text=chars)
        sub.subset(f)
        out = io.BytesIO()
        f.flavor = "woff2"
        f.save(out)
        b64 = base64.b64encode(out.getvalue()).decode()
        return (f"@font-face{{font-family:p-{family};font-weight:{weight};"
                f"src:url(data:font/woff2;base64,{b64}) format('woff2')}}")


# ---------------------------------------------------------------- svg canvas

def esc(s: str) -> str:
    return html.escape(s, quote=True)


def is_wide(ch: str) -> bool:
    return ord(ch) >= 0x2E80


class Canvas:
    def __init__(self, fonts: Fonts, w: int, h: int, theme: dict) -> None:
        self.f, self.w, self.h, self.t = fonts, w, h, theme
        self.parts: list[str] = []
        self.used: dict[tuple[str, int], set[str]] = {}

    def raw(self, s: str) -> None:
        self.parts.append(s)

    def rect(self, x, y, w, h, fill, rx=0, stroke=None, sw=1) -> None:
        st = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
        self.raw(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" fill="{fill}"{st}/>')

    def card(self, x=4.5, y=4.5, w=None, h=None, rx=14) -> None:
        self.rect(x, y, (w or self.w - 9), (h or self.h - 9), self.t["bg"], rx, self.t["line"])

    def text(self, x, y, s, size=14, weight=400, family="sans", fill=None, anchor="start", ls=0) -> float:
        self.used.setdefault((family, weight), set()).update(s)
        a = f' text-anchor="{anchor}"' if anchor != "start" else ""
        l = f' letter-spacing="{ls}"' if ls else ""
        self.raw(f'<text x="{x:.1f}" y="{y:.1f}" font-family="p-{family}" font-weight="{weight}" '
                 f'font-size="{size}" fill="{fill or self.t["fg"]}"{a}{l}>{esc(s)}</text>')
        return self.f.width(s, size, family, weight) + ls * len(s)

    def wrap(self, s: str, maxw: float, size=14, weight=400, family="sans") -> list[str]:
        lines, cur = [], ""
        tokens, buf = [], ""
        for ch in s:  # words for latin, single characters for CJK
            if is_wide(ch):
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(ch)
            elif ch == " ":
                tokens.append(buf + " ")
                buf = ""
            else:
                buf += ch
        if buf:
            tokens.append(buf)
        for tok in tokens:
            if self.f.width((cur + tok).rstrip(), size, family, weight) > maxw and cur:
                lines.append(cur.rstrip())
                cur = tok.lstrip()
            else:
                cur += tok
        if cur.strip():
            lines.append(cur.rstrip())
        return lines

    def paragraph(self, x, y, s, maxw, size=14, lh=1.6, max_lines=0, **kw) -> float:
        lines = self.wrap(s, maxw, size, kw.get("weight", 400), kw.get("family", "sans"))
        if max_lines and len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while last and self.f.width(last + "…", size) > maxw:
                last = last[:-1]
            lines[-1] = last.rstrip() + "…"
        for i, ln in enumerate(lines):
            self.text(x, y + i * size * lh, ln, size, **kw)
        return y + len(lines) * size * lh

    def chip(self, x, y, s, size=12, family="mono", fill=None, bg=None) -> float:
        w = self.f.width(s, size, family) + 20
        self.rect(x, y, w, size + 12, bg or self.t["chip"], (size + 12) / 2)
        self.text(x + 10, y + size + 3.5, s, size, family=family, fill=fill or self.t["accent"])
        return w

    def svg(self, title: str) -> str:
        css = "".join(self.f.face(fam, wt, "".join(sorted(chars))) for (fam, wt), chars in self.used.items())
        return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                f'width="{self.w}" height="{self.h}" viewBox="0 0 {self.w} {self.h}" role="img">'
                f'<title>{esc(title)}</title><style>{css}</style>' + "".join(self.parts) + "</svg>")


# ---------------------------------------------------------------- data

def token() -> str:
    t = os.environ.get("GITHUB_TOKEN")
    if t:
        return t
    return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()


def gql(query: str, variables: dict) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {token()}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = json.load(r)
    if body.get("errors"):
        raise SystemExit(f"GraphQL error: {body['errors']}")
    return body["data"]


REPOS_Q = """
query($login: String!, $after: String) {
  repositoryOwner(login: $login) {
    repositories(first: 100, after: $after, privacy: PUBLIC, isFork: false, orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        name url description createdAt pushedAt isArchived stargazerCount
        owner { login }
        primaryLanguage { name color }
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) { edges { size node { name color } } }
      }
    }
  }
}"""

USER_Q = """
query($login: String!) {
  user(login: $login) {
    followers { totalCount }
    contributionsCollection {
      totalCommitContributions totalPullRequestContributions totalIssueContributions
      restrictedContributionsCount
      contributionCalendar { totalContributions weeks { contributionDays { contributionCount date } } }
    }
  }
}"""


def fetch(content: dict, offline: bool) -> dict:
    path = CACHE / "github.json"
    if offline:
        return json.loads(path.read_text())
    data = {"user": gql(USER_Q, {"login": content["login"]})["user"], "owners": {}}
    for owner in content["owners"]:
        nodes, after = [], None
        while True:
            page = gql(REPOS_Q, {"login": owner, "after": after})["repositoryOwner"]["repositories"]
            nodes += page["nodes"]
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
        data["owners"][owner] = {"totalCount": page["totalCount"], "nodes": nodes}
    CACHE.mkdir(exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    return data


def english(desc: str | None) -> str:
    """Repo descriptions are often 'English / 日本語'. Keep the English half."""
    if not desc:
        return ""
    if " / " in desc:
        head, tail = desc.rsplit(" / ", 1)
        if any(is_wide(c) for c in tail) and not any(is_wide(c) for c in head):
            return head.strip()
    return desc.strip()


# ---------------------------------------------------------------- images

def signature(theme: dict) -> tuple[str, int, int]:
    """Ink to the theme's foreground on a transparent ground; the red seals keep their colour."""
    im = Image.open(HERE / "miyanaga-signature.webp").convert("RGBA")
    fg = tuple(int(theme["fg"][i:i + 2], 16) for i in (1, 3, 5))
    out = Image.new("RGBA", im.size)
    px, po = im.load(), out.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            if a < 8:
                continue
            po[x, y] = (r, g, b, a) if max(r, g, b) - min(r, g, b) > 60 else (*fg, a)
    buf = io.BytesIO()
    out.save(buf, "WEBP", quality=90)
    return base64.b64encode(buf.getvalue()).decode(), im.width, im.height


def photo() -> str:
    im = Image.open(HERE / "miyanaga.webp").convert("RGB").resize((480, 480), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


def hero(fonts: Fonts, c: dict, theme: dict) -> Canvas:
    """Photo | calligraphy name | profile text."""
    h = c["hero"]
    cv = Canvas(fonts, W, 360, theme)
    cv.card()
    # photo fills the left of the card, clipped to its rounded corners
    pw, ph = 250, cv.h - 9
    cv.raw(f'<clipPath id="ph"><rect x="4.5" y="4.5" width="{W - 9}" height="{ph}" rx="14"/></clipPath>'
           f'<image x="4.5" y="4.5" width="{pw}" height="{ph}" preserveAspectRatio="xMidYMid slice" '
           f'clip-path="url(#ph)" href="data:image/webp;base64,{photo()}"/>')
    cv.rect(4.5 + pw, 4.5, 0.8, ph, theme["line"])

    # calligraphy, smaller, to the left of the profile text
    sig, sw, sh = signature(theme)
    iw = 180
    ih = iw * sh / sw
    sx = 4.5 + pw + 24
    cv.raw(f'<image x="{sx}" y="{(cv.h - ih) / 2 - 10:.1f}" width="{iw}" height="{ih:.1f}" '
           f'href="data:image/webp;base64,{sig}"/>')
    for i, line in enumerate(h["credit"].split(" · ")):
        cv.text(sx + 6, cv.h - 36 + i * 14, line, 9.5, fill=theme["dim"])

    x = sx + iw + 28
    maxw = W - x - 30
    cv.text(x, 46, h["eyebrow"].upper(), 10.5, 700, "mono", theme["accent"], ls=1)
    cv.text(x, 80, h["name"], 24, 700)
    cv.text(x, 104, h["role"], 13, fill=theme["mute"])
    y = 134
    for para in h["bio"]:
        y = cv.paragraph(x, y, para, maxw, 12.5, 1.55, fill=theme["fg"]) + 5
    cx, cy = x, max(y + 6, cv.h - 84)
    for chip in h["chips"]:
        w = fonts.width(chip, 11, "mono") + 20
        if cx + w > W - 30:
            cx, cy = x, cy + 30
        cx += cv.chip(cx, cy, chip, 11) + 6
    return cv


def section(fonts: Fonts, title: str, sub: str, theme: dict) -> Canvas:
    cv = Canvas(fonts, W, 64, theme)
    cv.rect(6, 30, 4, 22, theme["accent"], 2)
    cv.text(20, 48, title, 20, 700)
    tw = fonts.width(title, 20, weight=700)
    cv.text(20 + tw + 14, 48, sub, 12, fill=theme["mute"])
    return cv


def stats(fonts: Fonts, c: dict, data: dict, theme: dict) -> Canvas:
    cv = Canvas(fonts, W, 268, theme)
    cv.card()
    cc = data["user"]["contributionsCollection"]
    cal = cc["contributionCalendar"]
    owners = data["owners"]
    public = sum(o["totalCount"] for o in owners.values())

    nums = [
        (f"{cal['totalContributions']:,}", "contributions", "last 12 months"),
        (f"{cc['totalCommitContributions']:,}", "commits", "last 12 months"),
        (f"{public:,}", "public repos", " + ".join(owners)),
    ]
    for i, (n, label, sub) in enumerate(nums):
        y = 62 + i * 62
        cv.text(32, y, n, 28, 700, "mono", theme["accent"] if i == 0 else theme["fg"])
        nw = fonts.width(n, 28, "mono", 700)
        cv.text(32 + nw + 10, y - 2, label, 13, 700)
        cv.text(32, y + 20, sub, 11, fill=theme["mute"])

    # heatmap of the contribution calendar
    weeks = cal["weeks"]
    cell, gap = 9, 3
    hx = W - 32 - len(weeks) * (cell + gap) + gap
    hy = 34
    mx = max((d["contributionCount"] for wk in weeks for d in wk["contributionDays"]), default=1) or 1
    month_seen = None
    for wi, wk in enumerate(weeks):
        for d in wk["contributionDays"]:
            day = dt.date.fromisoformat(d["date"])
            n = d["contributionCount"]
            lvl = 0 if n == 0 else min(4, 1 + int(3 * (n / mx) ** 0.5))
            cv.rect(hx + wi * (cell + gap), hy + ((day.weekday() + 1) % 7) * (cell + gap), cell, cell,
                    theme["heat"][lvl], 2)
        first = dt.date.fromisoformat(wk["contributionDays"][0]["date"])
        if first.month != month_seen and first.day <= 7 and wi < len(weeks) - 2:
            month_seen = first.month
            cv.text(hx + wi * (cell + gap), hy + 7 * (cell + gap) + 14, first.strftime("%b"), 10,
                    fill=theme["dim"])

    # language bar: bytes of public repos pushed in the last 12 months
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=365)
    langs: dict[str, list] = {}
    for o in owners.values():
        for r in o["nodes"]:
            if r["isArchived"] or dt.datetime.fromisoformat(r["pushedAt"]) < since:
                continue
            for e in r["languages"]["edges"]:
                v = langs.setdefault(e["node"]["name"], [0, e["node"]["color"] or theme["dim"]])
                v[0] += e["size"]
    top = sorted(langs.items(), key=lambda kv: -kv[1][0])
    total = sum(v[0] for _, v in top) or 1
    shown = top[:6]
    rest = total - sum(v[0] for _, v in shown)
    by = 212
    bx, bw = hx, W - 32 - hx
    cv.text(bx, by - 12, "Languages · public repos pushed in the last 12 months", 11, fill=theme["mute"])
    cv.raw(f'<clipPath id="bar"><rect x="{bx}" y="{by}" width="{bw}" height="8" rx="4"/></clipPath><g clip-path="url(#bar)">')
    x = bx
    for name, (size, color) in shown + ([("Other", [rest, theme["dim"]])] if rest else []):
        w = bw * size / total
        cv.rect(x, by, w + 0.5, 8, color)
        x += w
    cv.raw("</g>")
    lx = bx
    for name, (size, color) in shown:
        label = f"{name} {100 * size / total:.0f}%"
        cv.raw(f'<circle cx="{lx + 4}" cy="{by + 26}" r="4" fill="{color}"/>')
        lx += 12 + cv.text(lx + 12, by + 30, label, 11, fill=theme["fg"]) + 14
    return cv


def all_repos(data: dict) -> list[dict]:
    return [r for o in data["owners"].values() for r in o["nodes"] if not r["isArchived"]]


def featured(c: dict, data: dict) -> list[dict]:
    """The hand-picked repositories, most stars first (ties: most recently pushed)."""
    by_id = {f"{r['owner']['login']}/{r['name']}": r for r in all_repos(data)}
    picked = [by_id[k] for k in c["featured"]["repos"] if k in by_id]
    missing = [k for k in c["featured"]["repos"] if k not in by_id]
    if missing:
        print(f"warning: not public or not found: {', '.join(missing)}", file=sys.stderr)
    picked.sort(key=lambda r: r["pushedAt"], reverse=True)
    return sorted(picked, key=lambda r: r["stargazerCount"], reverse=True)


def recent(c: dict, data: dict, skip: list[dict]) -> list[dict]:
    f = c["recent"]
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=f["within_days"])
    repos = [r for r in all_repos(data)
             if r["name"] not in f["exclude"] and r not in skip
             and dt.datetime.fromisoformat(r["createdAt"]) >= since]
    return sorted(repos, key=lambda r: r["createdAt"], reverse=True)[: f["count"]]


def tile(fonts: Fonts, c: dict, r: dict, theme: dict, show_new: bool = True, show_stars: bool = False) -> Canvas:
    cv = Canvas(fonts, W // 2, 182, theme)
    cv.card(x=4.5, y=4.5, w=cv.w - 13, h=cv.h - 13)
    x, maxw = 26, cv.w - 13 - 44
    created = dt.datetime.fromisoformat(r["createdAt"])
    age = (dt.datetime.now(dt.timezone.utc) - created).days
    cv.text(x, 36, f"{r['owner']['login']} /", 11, family="mono", fill=theme["mute"])
    name_size = 18
    while fonts.width(r["name"], name_size, "mono", 700) > maxw - (52 if show_new and age <= 30 else 0) and name_size > 12:
        name_size -= 1
    nw = cv.text(x, 60, r["name"], name_size, 700, "mono")
    if show_new and age <= 30:
        cv.chip(x + nw + 10, 45, "NEW", 10, fill=theme["bg"], bg=theme["accent"])
    desc = c["descriptions"].get(r["name"]) or english(r["description"])
    cv.paragraph(x, 88, desc, maxw, 12.5, 1.6, max_lines=3, fill=theme["fg"])
    fy = cv.h - 30
    lx = x
    if r["primaryLanguage"]:
        cv.raw(f'<circle cx="{lx + 5}" cy="{fy - 4}" r="5" fill="{r["primaryLanguage"]["color"] or theme["dim"]}"/>')
        lx += 16 + cv.text(lx + 16, fy, r["primaryLanguage"]["name"], 11, fill=theme["mute"]) + 14
    if r["stargazerCount"] or show_stars:
        cv.text(lx, fy, f"★ {r['stargazerCount']}", 11, fill=theme["mute"])
    cv.text(cv.w - 13 - 22, fy, created.strftime("%b %Y"), 11, family="mono", fill=theme["dim"], anchor="end")
    return cv


def series(fonts: Fonts, c: dict, data: dict, theme: dict) -> tuple[Canvas, int]:
    s = c["series"]
    names = sorted((r["name"] for r in data["owners"][s["owner"]]["nodes"]
                    if not r["isArchived"] and (r["name"].endswith(s["suffix"]) or r["name"] in s["extra"])),
                   key=str.lower)
    cv = Canvas(fonts, W, 0, theme)
    x, maxw = 32, W - 64
    cv.text(x, 48, s["title"], 18, 700)
    tw = fonts.width(s["title"], 18, weight=700)
    cv.text(x + tw + 12, 48, f"{len(names)} tools", 12, 700, "mono", theme["accent"])
    y = cv.paragraph(x, 76, s["text"], maxw, 13, 1.6, fill=theme["mute"]) + 4
    cx = x
    for n in names:
        w = fonts.width(n, 11, "mono") + 20
        if cx + w > x + maxw:
            cx, y = x, y + 30
        cx += cv.chip(cx, y, n, 11) + 6
    cv.h = int(y + 23 + 28)
    cv.parts.insert(0, f'<rect x="4.5" y="4.5" width="{W - 9}" height="{cv.h - 9}" rx="14" '
                       f'fill="{theme["bg"]}" stroke="{theme["line"]}"/>')
    return cv, len(names)


def recognition(fonts: Fonts, c: dict, theme: dict) -> Canvas:
    rc = c["recognition"]
    rows = max(len(rc["patents"]), (len(rc["certifications"]) + 1) // 2)
    cv = Canvas(fonts, W, 76 + rows * 52 + 16, theme)
    cv.card()
    cols = [(32, "PATENTS", rc["patents"], 1), (32 + 290, "CERTIFICATIONS", rc["certifications"], 2)]
    for x0, head, items, ncol in cols:
        cv.text(x0, 44, head, 11, 700, "mono", theme["accent"], ls=1.2)
        colw = 290 if ncol == 1 else (W - 32 - x0) / 2
        for i, it in enumerate(items):
            col, row = (i % ncol, i // ncol)
            x, y = x0 + col * colw, 64 + row * 52
            cv.rect(x, y, colw - 18, 0.8, theme["line"])
            cv.text(x, y + 22, it["title"], 13, 700)
            sub = it["subtitle"]
            while fonts.width(sub, 11) > colw - 24:
                sub = sub[:-2] + "…"
            cv.text(x, y + 40, sub, 11, fill=theme["mute"])
    return cv


def timeline(fonts: Fonts, c: dict, theme: dict) -> Canvas:
    items = c["timeline"]
    half = (len(items) + 1) // 2
    cv = Canvas(fonts, W, 40 + half * 34 + 20, theme)
    cv.card()
    colw = (W - 64) / 2
    for i, it in enumerate(items):
        col, row = divmod(i, half)
        x, y = 32 + col * (colw + 16), 32 + row * 34
        cv.raw(f'<circle cx="{x + 4}" cy="{y + 13}" r="3.5" fill="{theme["accent"]}"/>')
        if row < half - 1 and i < len(items) - 1:
            cv.rect(x + 3.4, y + 19, 1.2, 28, theme["line"])
        cv.text(x + 18, y + 17, it["year"], 12, 700, "mono", theme["accent"])
        event = it["event"]
        maxw = colw - 70
        while fonts.width(event, 12) > maxw:
            event = event[:-2] + "…"
        cv.text(x + 62, y + 17, event, 12)
    return cv


# ---------------------------------------------------------------- readme

def picture(name: str, alt: str, width: str = "100%") -> str:
    return (f'<picture><source media="(prefers-color-scheme: dark)" srcset="assets/{name}-dark.svg">'
            f'<img src="assets/{name}-light.svg" width="{width}" alt="{esc(alt)}"></picture>')


def main() -> None:
    content = json.loads((HERE / "content.json").read_text())
    data = fetch(content, "--offline" in sys.argv)
    fonts = Fonts()
    ASSETS.mkdir(exist_ok=True)
    for old in ASSETS.glob("*.svg"):
        old.unlink()

    def save(name: str, build, alt: str) -> None:
        for mode, theme in THEMES.items():
            cv = build(theme)
            (ASSETS / f"{name}-{mode}.svg").write_text(cv.svg(alt))

    h = content["hero"]
    save("hero", lambda t: hero(fonts, content, t), f"{h['name_ja']} ({h['name']}) — {h['eyebrow']} — {h['role']}")

    cc = data["user"]["contributionsCollection"]
    save("stats", lambda t: stats(fonts, content, data, t),
         f"GitHub activity: {cc['contributionCalendar']['totalContributions']:,} contributions and "
         f"{cc['totalCommitContributions']:,} commits in the last 12 months")

    def tiles_for(repos: list[dict], **kw) -> str:
        out = []
        for r in repos:
            slug = f"tile-{r['owner']['login']}-{r['name']}".lower()
            desc = content["descriptions"].get(r["name"]) or english(r["description"])
            lang = r["primaryLanguage"]["name"] if r["primaryLanguage"] else ""
            alt = f"{r['owner']['login']}/{r['name']} — {desc} {lang} ★{r['stargazerCount']}"
            save(slug, lambda t, r=r: tile(fonts, content, r, t, **kw), alt)
            out.append(f'<a href="{r["url"]}">{picture(slug, alt, "50%")}</a>')
        return "".join(out)

    fe, rc_ = content["featured"], content["recent"]
    save("section-featured", lambda t: section(fonts, fe["title"], fe["subtitle"], t), fe["title"])
    save("section-recent", lambda t: section(fonts, rc_["title"], rc_["subtitle"], t), rc_["title"])
    feat = featured(content, data)
    featured_tiles = tiles_for(feat, show_new=False, show_stars=True)
    rec = recent(content, data, feat)
    recent_tiles = tiles_for(rec)
    repos = feat + rec

    s = content["series"]
    n_cli = [0]

    def build_series(t):
        cv, n = series(fonts, content, data, t)
        n_cli[0] = n
        return cv
    save("series-cli", build_series, f"{s['title']} — {s['text']}")

    save("section-recognition", lambda t: section(fonts, "Recognition", "Patents and certifications", t), "Recognition")
    rc = content["recognition"]
    save("recognition", lambda t: recognition(fonts, content, t),
         "Patents: " + "; ".join(p["title"] for p in rc["patents"]) +
         ". Certifications: " + "; ".join(c["title"] for c in rc["certifications"]))
    save("section-timeline", lambda t: section(fonts, "Timeline", "From a self-taught kid to ideaman's Inc.", t), "Timeline")
    save("timeline", lambda t: timeline(fonts, content, t),
         "; ".join(f"{i['year']} {i['event']}" for i in content["timeline"]))

    links = " · ".join(f'<a href="{l["url"]}">{esc(l["label"])}</a>' for l in content["links"])
    readme = "\n\n".join([
        f'<a href="{h["link"]}">{picture("hero", f"{h['name_ja']} ({h['name']}) — {h['eyebrow']} — {h['role']}")}</a>',
        picture("stats", "GitHub activity"),
        picture("section-featured", fe["title"]) + "\n" + featured_tiles,
        picture("section-recent", rc_["title"]) + "\n" + recent_tiles,
        f'<a href="{s["link"]}">{picture("series-cli", s["title"])}</a>',
        picture("section-recognition", "Recognition") + "\n" + picture("recognition", "Patents and certifications"),
        picture("section-timeline", "Timeline") + "\n" + picture("timeline", "Timeline"),
        f'<p align="center">{links}</p>',
    ]) + "\n"
    (ROOT / "README.md").write_text(readme)
    print(f"built {len(list(ASSETS.glob('*.svg')))} images, {len(feat)} featured + {len(rec)} recent repos, {n_cli[0]} CLIs")


if __name__ == "__main__":
    main()
