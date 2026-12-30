#!/usr/bin/env python3
"""Regenerate assets/language-evidence.svg from live GitHub data.

Stdlib only. Works locally (uses GITHUB_TOKEN / GH_TOKEN when present) and in
GitHub Actions (uses the automatic GITHUB_TOKEN). All data is read-only.
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

USER = os.environ.get("PROFILE_USER", "jeromexiong")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "language-evidence.svg"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
API = "https://api.github.com"

# ── Visual constants (keep in sync with dashboard.html) ─────────────────────
SANS = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC', 'Segoe UI', sans-serif"
MONO = "'SF Mono', ui-monospace, Menlo, Consolas, 'Liberation Mono', monospace"

COLORS = {
    "Dart": "#00B4AB", "C++": "#F34B7D", "CMake": "#DA3434", "C": "#8B949E", "Ruby": "#CC342D",
    "Swift": "#F05138", "HTML": "#E34C26", "JavaScript": "#F1E05A", "Rust": "#DEA584", "Shell": "#89E051",
    "Python": "#4B8BBE", "MoonBit": "#6CB6FF", "TypeScript": "#4F9CF9", "CSS": "#BC8CFF",
    "Objective-C": "#438EFF", "Vue": "#41B883", "Go": "#00ADD8", "Kotlin": "#A97BFF",
    "Astro": "#FF5A03", "PLpgSQL": "#336790", "PowerShell": "#5391FE", "Batchfile": "#C1F12E",
    "Java": "#B07219", "C#": "#178600", "Jupyter Notebook": "#DA5B0B", "R": "#198CE7",
    "SCSS": "#C6538C", "Svelte": "#FF3E00", "PHP": "#4F5D95", "Lua": "#000080", "Zig": "#EC915C",
}
FALLBACK_COLORS = ["#A78BFA", "#F472B6", "#38BDF8", "#FBBF24", "#34D399", "#FB7185", "#818CF8"]

# Representative repositories shown in the left card. Order is intentional:
# three classic starred projects, then five current projects.
REPO_ROWS = [
    {"name": "audio_manager", "desc": "跨端 Flutter 音频插件"},
    {"name": "cover-moments", "desc": "高帧率仿朋友圈滑动"},
    {"name": "vue-video-demo", "desc": "Vue 实时流 RTMP / HLS 播放"},
    {"name": "sm-crypto-x", "desc": "uni-app x · 单一 Rust 核心"},
    {"name": "sm_crypto_flutter", "desc": "纯 Dart 国密实现"},
    {"name": "sm-crypto-mbt", "desc": "纯 MoonBit 国密实现"},
    {"name": "gmssl-fast", "desc": "基于 GmSSL 的 Python 扩展"},
    {"name": "hbuilderv-custom-endpoint", "desc": "HBuilderX 扩展 · 自定义端点"},
]
ROW_Y = [80.4, 157.5, 234.7, 311.8, 389.0, 466.2, 543.3, 620.5]
BAR_Y = [117.6, 194.8, 272.0, 349.1, 426.3, 503.4, 580.6, 657.7]
DESC_X = [135.5, 135.5, 143.1, 120.4, 165.8, 135.5, 112.8, 226.5]
BAR_X, BAR_W, BAR_H = 27.0, 494.3, 9.0
CONTENT_RIGHT = 521.3

# Tier chips (static editorial guidance; x/y/w/h measured from dashboard.html).
TIERS = [
    {
        "label": ["Bio", "五个位置"], "label_color": "#79C0FF", "top": 360.6,
        "chips": [
            ("Flutter / Dart", 693.3, 360.6, 104.3, "#00B4AB", "hero"),
            ("Rust", 803.5, 360.6, 56.5, "#DEA584", "hero"),
            ("Swift", 693.3, 393.3, 60.2, "#F05138", "hero"),
            ("MoonBit", 759.5, 393.3, 78.2, "#6CB6FF", "hero"),
            ("TypeScript / JS", 693.3, 426.0, 118.4, "#F1E05A", "hero"),
        ],
    },
    {
        "label": ["README", "徽章补充"], "label_color": "#8FA3B8", "top": 466.7,
        "chips": [
            ("Python", 693.3, 466.7, 70.8, "#4B8BBE", "normal"),
            ("Go", 770.0, 466.7, 46.1, "#00ADD8", "normal"),
            ("C / C++", 822.1, 466.7, 72.8, "#8B949E", "normal"),
            ("Kotlin", 693.3, 499.3, 62.9, "#A97BFF", "normal"),
            ("Vue", 762.2, 499.3, 52.1, "#41B883", "normal"),
        ],
    },
    {
        "label": ["构建物", "不算主力"], "label_color": "#8FA3B8", "top": 540.0,
        "chips": [
            ("HTML", 693.3, 540.0, 64.1, "#64788E", "dim"),
            ("CSS", 763.3, 540.0, 54.1, "#64788E", "dim"),
            ("CMake", 823.5, 540.0, 69.3, "#64788E", "dim"),
            ("Shell", 693.3, 572.7, 58.4, "#64788E", "dim"),
        ],
    },
]
TIER_FOOT_LINES = [
    "排序依据是识别度与作品证据，不是仓库数量。Swift 代表",
    "早期星标作品，Rust / MoonBit 代表 2026 年的新投入。",
]


# ── GitHub data ──────────────────────────────────────────────────────────────
def esc(value) -> str:
    return html.escape(str(value), quote=True)


def fetch_json_with_curl(url: str):
    """Fallback for networks where Python's TLS stack drops GitHub connections."""
    curl = shutil.which("curl")
    if not curl:
        raise RuntimeError("curl not available")
    lines = [
        f'url = "{url}"',
        'header = "Accept: application/vnd.github+json"',
        f'header = "User-Agent: {USER}-profile-stats-generator"',
        'header = "X-GitHub-Api-Version: 2022-11-28"',
    ]
    if TOKEN:
        lines.append(f'header = "Authorization: Bearer {TOKEN}"')
    result = subprocess.run(
        [curl, "-fsSL", "--retry", "4", "--retry-all-errors", "--retry-delay", "1",
         "--connect-timeout", "10", "--max-time", "40", "-K", "-"],
        input="\n".join(lines) + "\n", text=True, capture_output=True, timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"curl failed for {url}: {result.stderr.strip()[:200]}")
    return json.loads(result.stdout)


def fetch_json(url: str):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USER}-profile-stats-generator",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    last_error = None
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (403, 429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(1.5 * (attempt + 1))
                continue
            body = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"GitHub API {exc.code} for {url}: {body}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
            try:
                return fetch_json_with_curl(url)
            except Exception as curl_exc:
                last_error = curl_exc
            if attempt < 4:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"GitHub API unreachable for {url}: {last_error}") from exc
    raise RuntimeError(str(last_error))


def collect_data():
    repos = []
    page = 1
    while True:
        batch = fetch_json(f"{API}/users/{USER}/repos?type=owner&sort=pushed&per_page=100&page={page}")
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    owned = [r for r in repos if not r.get("fork")]

    def with_languages(repo):
        return repo, fetch_json(f"{API}/repos/{repo['full_name']}/languages")

    with ThreadPoolExecutor(max_workers=2) as pool:
        pairs = list(pool.map(with_languages, owned))

    data = {}
    for repo, languages in pairs:
        data[repo["name"]] = {
            "stars": int(repo.get("stargazers_count", 0)),
            "year": (repo.get("created_at") or "")[:4],
            "language": repo.get("language") or "",
            "languages": languages,
        }
    return owned, data


# ── SVG helpers ──────────────────────────────────────────────────────────────
def text(x, y, value, size=12, fill="#E6EDF3", weight=400, anchor="start", mono=False, extra=""):
    family = MONO if mono else SANS
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{(" " + extra) if extra else ""}>{esc(value)}</text>'
    )


def rect(x, y, w, h, fill, rx=0, stroke=None, sw=1, fill_opacity=None, stroke_opacity=None, extra=""):
    attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"', f'width="{w:.2f}"', f'height="{h:.2f}"', f'rx="{rx}"', f'fill="{fill}"']
    if fill_opacity is not None:
        attrs.append(f'fill-opacity="{fill_opacity}"')
    if stroke:
        attrs += [f'stroke="{stroke}"', f'stroke-width="{sw}"']
        if stroke_opacity is not None:
            attrs.append(f'stroke-opacity="{stroke_opacity}"')
    if extra:
        attrs.append(extra)
    return "<rect " + " ".join(attrs) + "/>"


def line(x1, y1, x2, y2, stroke="#FFFFFF", opacity=0.06, sw=1, extra=""):
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{stroke}" stroke-opacity="{opacity}" stroke-width="{sw}"{(" " + extra) if extra else ""}/>'
    )


def circle(cx, cy, r, fill="none", stroke=None, sw=1, stroke_opacity=None, fill_opacity=None, extra=""):
    attrs = [f'cx="{cx:.2f}"', f'cy="{cy:.2f}"', f'r="{r:.2f}"', f'fill="{fill}"']
    if fill_opacity is not None:
        attrs.append(f'fill-opacity="{fill_opacity}"')
    if stroke:
        attrs += [f'stroke="{stroke}"', f'stroke-width="{sw}"']
        if stroke_opacity is not None:
            attrs.append(f'stroke-opacity="{stroke_opacity}"')
    if extra:
        attrs.append(extra)
    return "<circle " + " ".join(attrs) + "/>"


def color_for(language: str, idx: int = 0) -> str:
    return COLORS.get(language) or FALLBACK_COLORS[idx % len(FALLBACK_COLORS)]


def round_int(value: float) -> int:
    return int(math.floor(value + 0.5))


def char_width(ch: str, size: float) -> float:
    """Cheap width estimate for wrapping mixed Chinese/Latin text in SVG."""
    o = ord(ch)
    if o >= 0x2E80 or ch in "（）、，。；：":
        return size * 1.0
    if ch in " ilI.,:;|!'`":
        return size * 0.28
    if ch in "mwMW@":
        return size * 0.86
    if ch.isupper():
        return size * 0.66
    if ch.isdigit():
        return size * 0.56
    if ch == "·":
        return size * 0.5
    return size * 0.54


def wrap_tokens(value: str, size: float, max_width: float) -> list[str]:
    """Wrap without splitting Latin identifiers; CJK may break per character."""
    tokens = re.findall(r"[A-Za-z0-9_.\-]+|\s+|[^\s]", value)
    lines, current, width = [], "", 0.0
    for token in tokens:
        tw = sum(char_width(c, size) for c in token)
        if current and width + tw > max_width:
            lines.append(current.rstrip())
            current, width = "", 0.0
            if token.isspace():
                continue
        current += token
        width += tw
    if current.strip():
        lines.append(current.rstrip())
    return lines


# ── SVG sections ─────────────────────────────────────────────────────────────
def build_svg(owned, data) -> str:
    total_stars = sum(d["stars"] for d in data.values())
    parts: list[str] = []
    defs: list[str] = []

    defs.append(
        '<linearGradient id="cardBg" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0" stop-color="#151D2B"/><stop offset="1" stop-color="#0C121D"/>'
        "</linearGradient>"
    )

    # ── backgrounds ──
    parts.append(rect(0, 0, 548.3, 711.6, "url(#cardBg)", rx=20, stroke="#FFFFFF", stroke_opacity=0.075))
    parts.append(rect(566.3, 0, 353.7, 282.6, "url(#cardBg)", rx=20, stroke="#FFFFFF", stroke_opacity=0.075))
    parts.append(rect(566.3, 300.6, 353.7, 385.7, "url(#cardBg)", rx=20, stroke="#FFFFFF", stroke_opacity=0.075))

    # ── left card: heading ──
    parts.append(rect(27.0, 32.5, 7.0, 7.0, "#58A6FF", rx=2.0))
    parts.append(text(42.0, 41.5, "代表仓库 · 语言构成", size=16, fill="#EEF4FA", weight=650))
    parts.append(text(27.0, 66.2, "前三行是经典星标项目，后五行是当前在做的事。", size=12.5, fill="#8597AB"))
    parts.append(text(CONTENT_RIGHT, 39.0, "色带 = 仓库内字节占比", size=11.5, fill="#7088A1", anchor="end"))

    # ── left card: repo rows ──
    for i, cfg in enumerate(REPO_ROWS):
        name = cfg["name"]
        info = data.get(name, {"stars": 0, "year": "", "languages": {}})
        ry = ROW_Y[i]
        by = BAR_Y[i]
        langs = info["languages"] or {}
        total = sum(langs.values())
        ranked = sorted(langs.items(), key=lambda kv: (-kv[1], kv[0]))

        # separator under every row except the last
        if i < len(REPO_ROWS) - 1:
            parts.append(line(27.0, ROW_Y[i + 1], CONTENT_RIGHT, ROW_Y[i + 1], opacity=0.045))

        # name + description
        parts.append(text(27.0, ry + 24.9, name, size=12.8, fill="#E9F1F9", weight=650, mono=True))
        parts.append(text(DESC_X[i], ry + 25.0, cfg["desc"], size=12.0, fill="#8194A9"))

        # right chips: year fixed at right, stars right-aligned before it
        chip_y = ry + 9.0
        parts.append(rect(480.0, chip_y, 41.3, 21.3, "#FFFFFF", rx=10.65, stroke="#FFFFFF", fill_opacity=0.04, stroke_opacity=0.08))
        parts.append(text(500.65, chip_y + 14.3, info["year"] or "—", size=10.5, fill="#8EA2B8", weight=600, anchor="middle", mono=True))
        if info["stars"] > 0:
            star_text = f"★ {info['stars']}"
            chip_w = 35.0 + (len(star_text) - 3) * 6.3
            chip_x = 474.0 - chip_w
            parts.append(rect(chip_x, chip_y, chip_w, 21.3, "#E3B341", rx=10.65, stroke="#E3B341", fill_opacity=0.10, stroke_opacity=0.22))
            parts.append(text(chip_x + chip_w / 2, chip_y + 14.3, star_text, size=10.5, fill="#E8BD55", weight=600, anchor="middle", mono=True))

        # stacked language bar
        clip_id = f"barClip{i}"
        defs.append(f'<clipPath id="{clip_id}"><rect x="{BAR_X:.1f}" y="{by:.1f}" width="{BAR_W:.1f}" height="{BAR_H:.1f}" rx="{BAR_H / 2:.1f}"/></clipPath>')
        parts.append(rect(BAR_X, by, BAR_W, BAR_H, "#FFFFFF", rx=BAR_H / 2, fill_opacity=0.05))
        if total > 0:
            segs = []
            cursor = BAR_X
            for j, (lang, nbytes) in enumerate(ranked):
                pct = nbytes / total * 100
                if pct < 0.05:
                    continue
                seg_w = BAR_W * nbytes / total
                segs.append(rect(cursor, by, seg_w + 0.25, BAR_H, color_for(lang, j)))
                cursor += seg_w
            parts.append(f'<g clip-path="url(#{clip_id})">' + "".join(segs) + "</g>")

        # legend: top four languages with >= 0.5 %, then +N
        legend_data = [(lang, nbytes / total * 100 if total else 0.0) for lang, nbytes in ranked if total and nbytes / total * 100 >= 0.5]
        legend_data = legend_data[:4]
        lx = 27.0
        ly = ry + 63.4
        for lang, pct in legend_data:
            label = f"{lang} {round_int(pct)}%"
            parts.append(rect(lx, ry + 57.3, 6.0, 6.0, color_for(lang), rx=1.6))
            parts.append(text(lx + 11.0, ly, label, size=10.6, fill="#8EA2B8", mono=True))
            lx += 11.0 + len(label) * 6.4 + 13.0
        extra = len([1 for lang, nbytes in ranked if total and nbytes / total * 100 >= 0.5]) - 4
        if extra > 0:
            parts.append(text(lx, ly, f"+{extra}", size=10.6, fill="#64788E", mono=True))

    # ── donut card ──
    parts.append(rect(591.3, 30.5, 7.0, 7.0, "#E3B341", rx=2.0))
    parts.append(text(606.3, 39.0, "Star 分布：认可度在哪", size=16, fill="#EEF4FA", weight=650))

    by_lang: dict[str, int] = {}
    for d in data.values():
        if d["stars"] > 0 and d["language"]:
            by_lang[d["language"]] = by_lang.get(d["language"], 0) + d["stars"]
    ranked_stars = sorted(by_lang.items(), key=lambda kv: (-kv[1], kv[0]))
    top = ranked_stars[:3]
    rest = ranked_stars[3:]
    if len(rest) == 1:
        slices = top + [(rest[0][0], rest[0][1], color_for(rest[0][0], 3), rest[0][0])]
    else:
        rest_stars = sum(v for _, v in rest)
        rest_count = len(rest)
        slices = [(lang, stars, color_for(lang, i), lang) for i, (lang, stars) in enumerate(top)]
        if rest_stars > 0:
            slices.append(("其他", rest_stars, "#8B949E", f"其他 {rest_count} 种"))

    cx, cy, r = 80.0, 80.0, 60.0
    circumference = 2 * math.pi * r
    donut = [
        f'<g transform="translate(591.3,56.0) scale(0.925)">',
        f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#FFFFFF" stroke-opacity="0.06" stroke-width="15"/>',
    ]
    offset = 0.0
    for _, stars, color, _ in slices:
        seg_len = circumference * stars / total_stars if total_stars else 0.0
        donut.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="15" '
            f'stroke-dasharray="{seg_len:.2f} {circumference - seg_len:.2f}" stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 80 80)"/>'
        )
        offset += seg_len
    total_label = str(total_stars)
    total_font = 31 if len(total_label) <= 3 else (26 if len(total_label) == 4 else 22)
    donut.append(
        f'<text x="{cx}" y="{cy - 4}" text-anchor="middle" fill="#F2F7FC" font-family="{MONO}" '
        f'font-size="{total_font}" font-weight="700" letter-spacing="-1">{esc(total_label)}</text>'
    )
    donut.append(
        f'<text x="{cx}" y="{cy + 16}" text-anchor="middle" fill="#8FA3B8" font-family="{MONO}" '
        f'font-size="9.5" font-weight="600" letter-spacing="1.8">STARS</text>'
    )
    donut.append("</g>")
    parts.append("".join(donut))

    legend_rows = [(label, stars, color) for _, stars, color, label in slices]
    for idx, (label, stars, color) in enumerate(legend_rows):
        top_y = 80.5 + idx * 27.0
        parts.append(circle(761.3, top_y + 9.0, 4.0, fill=color))
        parts.append(text(772.3, top_y + 14.0, label, size=12.0, fill="#B7C4D3"))
        parts.append(text(854.0, top_y + 14.0, str(stars), size=12.0, fill="#EDF4FA", weight=650, anchor="end", mono=True))
        parts.append(text(895.0, top_y + 13.8, f"{round_int(stars / total_stars * 100) if total_stars else 0}%", size=11.0, fill="#7D92A9", anchor="end", mono=True))

    # donut note (dynamic: top three repositories by stars)
    parts.append(line(591.3, 212.0, 895.0, 212.0, opacity=0.055))
    top_repos = sorted(((d["stars"], name) for name, d in data.items()), key=lambda t: (-t[0], t[1]))[:3]
    if total_stars > 0 and top_repos and top_repos[0][0] > 0:
        note = f"Star 主要来自 {top_repos[0][1]}（{top_repos[0][0]}）、{top_repos[1][1]}（{top_repos[1][0]}）与 {top_repos[2][1]}（{top_repos[2][0]}）。"
    else:
        note = "Star 数据来自 GitHub REST API。"
    for idx, ln in enumerate(wrap_tokens(note, 12.0, 303.7)[:2]):
        parts.append(text(591.3, 238.4 + idx * 19.8, ln, size=12.0, fill="#8497AC"))

    # ── tiers card ──
    parts.append(rect(591.3, 331.1, 7.0, 7.0, "#2DD4BF", rx=2.0))
    parts.append(text(606.3, 339.6, "语言定位：什么放哪里", size=16, fill="#EEF4FA", weight=650))
    for tier in TIERS:
        ly1 = tier["top"] + 13.8
        parts.append(text(591.3, ly1, tier["label"][0], size=11.5, fill=tier["label_color"], weight=600))
        parts.append(text(591.3, ly1 + 17.25, tier["label"][1], size=11.5, fill=tier["label_color"], weight=600))
        for label, x, y, w, dot, kind in tier["chips"]:
            if kind == "hero":
                fill, fo, stroke, so, color, weight = "#FFFFFF", 0.055, "#FFFFFF", 0.13, "#F0F6FC", 600
            elif kind == "dim":
                fill, fo, stroke, so, color, weight = "#FFFFFF", 0.02, "#FFFFFF", 0.055, "#7F93A8", 550
            else:
                fill, fo, stroke, so, color, weight = "#FFFFFF", 0.035, "#FFFFFF", 0.075, "#B9C7D6", 550
            parts.append(rect(x, y, w, 26.7, fill, rx=8.0, stroke=stroke, fill_opacity=fo, stroke_opacity=so))
            parts.append(circle(x + 11.0, y + 13.35, 3.0, fill=dot))
            parts.append(text(x + 20.0, y + 17.55, label, size=11.8, fill=color, weight=weight))

    parts.append(line(591.3, 614.4, 895.0, 614.4, opacity=0.055))
    for idx, ln in enumerate(TIER_FOOT_LINES):
        parts.append(text(591.3, 639.9 + idx * 19.47, ln, size=11.8, fill="#7F93A8"))

    header = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" width="920" height="712" viewBox="0 0 920 712" role="img" aria-labelledby="title desc">\n'
        '<title id="title">语言与代表作品 · jeromexiong</title>\n'
        '<desc id="desc">代表仓库的语言构成、Star 按主语言分布，以及语言定位建议。数据自动从 GitHub API 生成。</desc>\n'
    )
    return header + "<defs>" + "".join(defs) + "</defs>\n" + "\n".join(parts) + "\n</svg>\n"


def main() -> int:
    owned, data = collect_data()
    svg = build_svg(owned, data)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".svg.tmp")
    tmp.write_text(svg, encoding="utf-8")
    tmp.replace(OUT)
    print(f"Wrote {OUT} ({len(svg.encode('utf-8'))} bytes) from {len(owned)} owned repositories, {sum(d['stars'] for d in data.values())} stars.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
