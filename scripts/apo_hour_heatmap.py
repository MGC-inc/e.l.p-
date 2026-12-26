#!/usr/bin/env python3
"""誰が何時台にアポを取ることが多いか（個人×時間帯のヒートマップ）。アポ報告グループの投稿時刻を、アポを取った時刻として数える。

  python3 scripts/apo_hour_heatmap.py [--since 2026-11-21] [--out /path/heatmap.png]

注意：時間帯別の「取得率」（アポ÷訪問）は、訪問数が1日単位でしか記録されないため出せない。ここでは時間帯別のアポ件数と、
その人のアポ全体に占める割合を出す。LINEの発言は保存期間の都合で 2026-11-21 以降。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import load_env  # noqa: E402
import report_parse as RP  # noqa: E402
import urllib.request


def sb(path: str) -> list:
    base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(f"{base}/rest/v1/{path}", headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def collect(since: str, until: str | None = None) -> dict:
    """{名前: {時: 件数}}。同じ日に同じお客様を2回報告したものは、早いほうだけ数える。"""
    rows, off = [], 0
    while True:
        b = sb(f"deal_recordings?storage_path=like.group_message*&received_at=gte.{since}T00:00:00Z&select=customer_name&order=received_at.asc&limit=1000&offset={off}")
        rows += b
        if len(b) < 1000:
            break
        off += 1000
    msgs = []
    for r in rows:
        try:
            d = json.loads(r["customer_name"])
        except (TypeError, json.JSONDecodeError):
            continue
        if d.get("group", "").startswith("C44c81") and d.get("ts"):   # アポ報告グループ
            msgs.append(d)
    parsed = RP.parse_apo_reports(msgs)
    out: dict = defaultdict(lambda: defaultdict(int))
    for (name, day), v in parsed.items():
        if not name or name.startswith("?"):
            continue
        if until and day and day.isoformat() > until:
            continue
        seen = set()
        for hhmm, cust, n, goal in v["lines"]:
            k = RP.norm(cust)
            if k in seen or not hhmm:
                continue
            seen.add(k)
            out[name][int(hhmm[:2])] += 1
    return out


def draw(ax, people: list, data: dict, hours: list, fs: float = 10):
    """行＝人、列＝時間帯。色は件数そのもの（多いほど濃い）。その人のピークは太字。"""
    import numpy as np
    grid = [[data[p].get(h, 0) for h in hours] for p in people]
    arr = np.array(grid, dtype=float)
    vmax = max(float(arr.max()), 1.0) if arr.size else 1.0
    ax.imshow(arr, cmap="Reds", aspect="auto", vmin=0, vmax=vmax)
    ax.set_xticks(range(len(hours)), [f"{h}時" for h in hours], fontsize=fs)
    ax.set_yticks(range(len(people)), [f"{p}（計{int(sum(r))}件）" for p, r in zip(people, grid)], fontsize=fs)
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    for i, row in enumerate(grid):
        top = max(row) if row else 0
        for j, v in enumerate(row):
            if v:
                ax.text(j, i, str(v), ha="center", va="center", fontsize=fs, fontweight="bold" if v == top else "normal",
                        color="white" if v >= vmax * 0.5 else "#222")
    for sp in ax.spines.values():
        sp.set_visible(False)
    return grid


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-21")
    ap.add_argument("--out", default="/tmp/apo_hour_heatmap.png")
    a = ap.parse_args()
    load_env()
    data = collect(a.since)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = "IPAGothic"
    hours = list(range(9, 21))
    people = sorted(data, key=lambda n: -sum(data[n].values()))
    people = [p for p in people if sum(data[p].values()) >= 3]
    fig_h = max(4, 0.42 * len(people) + 2.2)
    fig, ax = plt.subplots(figsize=(13, fig_h))
    grid = draw(ax, people, data, hours)
    tot = [sum(r) for r in grid]
    team = [sum(r[j] for r in grid) for j in range(len(hours))]
    ax.set_title(f"時間帯別のアポ件数（個人別）  {a.since}〜　色が濃いほど件数が多い、太字＝その人のピーク", fontsize=12, pad=30)
    fig.text(0.5, 0.005, "全体： " + "　".join(f"{h}時 {t}件" for h, t in zip(hours, team) if t), ha="center", fontsize=10)
    plt.tight_layout(rect=(0, 0.02, 1, 1))
    plt.savefig(a.out, dpi=140)
    print(a.out)
    for p, row, t in zip(people, grid, tot):
        peak = hours[row.index(max(row))]
        print(f"{p}: 計{t}件 ピーク{peak}時台({max(row)}件) " + " ".join(f"{h}:{v}" for h, v in zip(hours, row) if v))


if __name__ == "__main__":
    main()
