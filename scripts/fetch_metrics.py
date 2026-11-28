#!/usr/bin/env python3
"""Collect GitHub repository metrics into CSV, a shields.io badge and an SVG chart.

Stdlib only, no third-party dependencies.

Environment variables:
  GH_TOKEN      optional token with read access (GITHUB_TOKEN works in Actions).
                Without it, public repositories still work but the traffic
                endpoints are skipped and the API rate limit is 60 req/hour.
  REPO          "owner/name"
  METRICS_DIR   output directory, default "metrics"
"""

from __future__ import annotations

import csv
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.github.com"
FIELDS = [
    "date",
    "total_downloads",
    "releases",
    "stars",
    "forks",
    "watchers",
    "open_issues",
    "views_14d",
    "clones_14d",
]
UA = "repo-metrics-script/1.0"


def api_get(path: str, token: str) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": UA,
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(API + path, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_downloads(repo: str, token: str) -> tuple[int, int]:
    """Return (total download count, number of releases)."""
    total = 0
    releases = 0
    page = 1
    while page <= 20:
        batch = api_get(f"/repos/{repo}/releases?per_page=100&page={page}", token)
        if not batch:
            break
        for rel in batch:
            releases += 1
            for asset in rel.get("assets") or []:
                total += int(asset.get("download_count") or 0)
        if len(batch) < 100:
            break
        page += 1
    return total, releases


def fetch_traffic(repo: str, token: str) -> tuple[int, int]:
    """Return (14-day view count, 14-day clone count). Missing permission degrades to 0."""
    if not token:
        print("warn: no token, traffic endpoints skipped", file=sys.stderr)
        return 0, 0
    try:
        views = api_get(f"/repos/{repo}/traffic/views?per=day", token)
        clones = api_get(f"/repos/{repo}/traffic/clones?per=day", token)
        return int(views.get("count") or 0), int(clones.get("count") or 0)
    except (urllib.error.HTTPError, urllib.error.URLError) as exc:
        print(f"warn: traffic API unavailable ({exc})", file=sys.stderr)
        return 0, 0


def upsert_row(path: Path, row: dict) -> list[dict]:
    """Append row, replacing any existing row with the same date."""
    rows: list[dict] = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as fh:
            for existing in csv.DictReader(fh):
                if existing.get("date") and existing["date"] != row["date"]:
                    rows.append(existing)
    rows.append(row)
    rows.sort(key=lambda item: item["date"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return rows


def write_badge(path: Path, message: str, label: str = "downloads") -> None:
    payload = {
        "schemaVersion": 1,
        "label": label,
        "message": message,
        "color": "blue",
    }
    path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def _fmt(value: int) -> str:
    return f"{value:,}"


def write_chart(path: Path, rows: list[dict], title: str = "下载量趋势") -> bool:
    series = [(r["date"], int(r.get("total_downloads") or 0)) for r in rows]
    if not series:
        return False

    single = len(series) == 1
    width, height = 680, 240
    pad_l, pad_r, pad_t, pad_b = 60, 28, 34, 44
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    peak = max(v for _, v in series)
    if peak <= 0:
        # 全部为 0 时给出 0..4 的刻度，避免出现 0/0/1/1/1 的重复轴标签
        peak = 4
    last_index = len(series) - 1
    font = "ui-sans-serif,system-ui,-apple-system,Segoe UI,sans-serif"
    grid = "#8b949e"
    text = "#57606a"
    accent = "#2f81f7"

    def px(i: int) -> float:
        if single:
            return pad_l + plot_w / 2
        return pad_l + plot_w * i / last_index

    def py(v: int) -> float:
        return pad_t + plot_h - plot_h * v / peak

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{title}">',
        f"<title>{title}</title>",
    ]

    for k in range(5):
        frac = k / 4
        gy = pad_t + plot_h - plot_h * frac
        value = int(round(peak * frac))
        out.append(
            f'<line x1="{pad_l}" y1="{gy:.1f}" x2="{pad_l + plot_w}" y2="{gy:.1f}" '
            f'stroke="{grid}" stroke-opacity="0.25" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{pad_l - 10}" y="{gy + 4:.1f}" text-anchor="end" font-family="{font}" '
            f'font-size="11" fill="{text}">{_fmt(value)}</text>'
        )

    points = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, (_, v) in enumerate(series))
    if not single:
        baseline = f"{px(0):.1f},{py(0):.1f}"
        area = baseline + " " + points + f" {px(last_index):.1f},{py(0):.1f}"
        out.append(f'<polygon points="{area}" fill="{accent}" fill-opacity="0.12"/>')
        out.append(
            f'<polyline points="{points}" fill="none" stroke="{accent}" stroke-width="2" '
            'stroke-linejoin="round" stroke-linecap="round"/>'
        )

    if len(series) <= 40:
        for i, (_, v) in enumerate(series):
            out.append(f'<circle cx="{px(i):.1f}" cy="{py(v):.1f}" r="2.5" fill="{accent}"/>')

    last_value = series[-1][1]
    # 末点数值与峰值重合时省略标注，避免与顶部刻度重复
    if last_value < peak:
        out.append(
            f'<text x="{px(last_index) - 2:.1f}" y="{py(last_value) - 12:.1f}" text-anchor="end" '
            f'font-family="{font}" font-size="12" font-weight="500" fill="{accent}">{_fmt(last_value)}</text>'
        )

    for idx in sorted({0, last_index // 2, last_index}):
        out.append(
            f'<text x="{px(idx):.1f}" y="{pad_t + plot_h + 22}" text-anchor="middle" '
            f'font-family="{font}" font-size="11" fill="{text}">{series[idx][0]}</text>'
        )

    out.append(
        f'<text x="{pad_l}" y="{pad_t - 12}" font-family="{font}" font-size="13" '
        f'font-weight="500" fill="{text}">{title}</text>'
    )
    out.append("</svg>")

    path.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    return True


def main() -> int:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    repo = os.environ.get("REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
    if "/" not in repo:
        print("error: REPO must be in owner/name form", file=sys.stderr)
        return 1
    if not token:
        print("warn: running unauthenticated (public repos only, 60 req/hour)", file=sys.stderr)

    out_dir = Path(os.environ.get("METRICS_DIR", "metrics"))
    out_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    try:
        info = api_get(f"/repos/{repo}", token)
        downloads, release_count = fetch_downloads(repo, token)
    except urllib.error.HTTPError as exc:
        hint = "private repo or wrong name" if exc.code in (401, 403, 404) else "upstream error"
        print(f"error: cannot read {repo} (HTTP {exc.code}, {hint})", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"error: network failure ({exc})", file=sys.stderr)
        return 1
    views, clones = fetch_traffic(repo, token)

    row = {
        "date": today,
        "total_downloads": downloads,
        "releases": release_count,
        "stars": int(info.get("stargazers_count") or 0),
        "forks": int(info.get("forks_count") or 0),
        "watchers": int(info.get("subscribers_count") or 0),
        "open_issues": int(info.get("open_issues_count") or 0),
        "views_14d": views,
        "clones_14d": clones,
    }

    rows = upsert_row(out_dir / "downloads.csv", row)
    write_badge(out_dir / "badge.json", _fmt(downloads))
    charted = write_chart(out_dir / "downloads.svg", rows)

    print(f"repo={repo} date={today}")
    print(f"downloads={downloads} releases={release_count} stars={row['stars']} rows={len(rows)}")
    print(f"chart={'written' if charted else 'skipped (needs 2+ days of data)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
