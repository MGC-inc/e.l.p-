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


import re as _re


def ckey(s: str) -> str:
    return RP.norm(_re.sub(r"[（(].*?[）)]", "", s or "").replace("邸", "").replace("様", "").strip())


LOG = "apo_hour_log"   # 保存期間を過ぎてもさかのぼれるように、アポ報告の時刻を1件ずつ残す（deal_recordings）


def _sb_write(method: str, path: str, body):
    base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(f"{base}/rest/v1/{path}", method=method, data=json.dumps(body).encode(),
                                 headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "return=minimal"})
    urllib.request.urlopen(req, timeout=60).read()


def message_entries(since: str) -> list[dict]:
    """LINEの保存してある発言から、アポ報告1件ずつ（名前・日・時刻・お客様名）。同じ日に同じお客様を2回報告したものは、早いほうだけ。"""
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
    out = []
    for (name, day), v in RP.parse_apo_reports(msgs).items():
        if not name or name.startswith("?") or not day:
            continue
        seen = set()
        for hhmm, cust, n, goal in v["lines"]:
            k = RP.norm(cust)
            if k in seen or not hhmm:
                continue
            seen.add(k)
            out.append({"name": name, "day": day.isoformat(), "hh": hhmm, "cust": cust})
    return out


def sync_log(since: str = "2026-11-01") -> int:
    """アポ報告の時刻を、ログに追記する（毎晩の処理から呼ぶ。すでにあるものは足さない）。"""
    have = set()
    off = 0
    while True:
        b = sb(f"deal_recordings?storage_path=eq.{LOG}&select=customer_name&limit=1000&offset={off}")
        for r in b:
            d = json.loads(r["customer_name"])
            have.add((d["name"], d["day"], RP.norm(d["cust"])))
        if len(b) < 1000:
            break
        off += 1000
    new = [e for e in message_entries(since) if (e["name"], e["day"], RP.norm(e["cust"])) not in have]
    for i in range(0, len(new), 100):
        _sb_write("POST", "deal_recordings", [{"storage_path": LOG, "status": "log", "line_user_id": "apo_hour",
                                               "customer_name": json.dumps(e, ensure_ascii=False)} for e in new[i:i + 100]])
    return len(new)


def entries(since: str, until: str | None = None) -> list[dict]:
    """ログ（過去ぶん）と、保存してある発言（直近ぶん）を合わせて、期間内のアポ報告を返す。"""
    seen, out = set(), []
    off = 0
    allrows = []
    while True:
        b = sb(f"deal_recordings?storage_path=eq.{LOG}&select=customer_name&limit=1000&offset={off}")
        allrows += [json.loads(r["customer_name"]) for r in b]
        if len(b) < 1000:
            break
        off += 1000
    for e in allrows + message_entries(max(since, "2026-11-21")):
        k = (e["name"], e["day"], RP.norm(e["cust"]))
        if k in seen or e["day"] < since or (until and e["day"] > until):
            continue
        seen.add(k)
        out.append(e)
    return out


def contract_set(since: str) -> set[tuple[str, str]]:
    """（アポを取った人, お客様名の基本形）のうち、のちに契約になったもの（クーリングオフ・審査落ちは含めない）。"""
    import deal_reflect as DR
    out = set()
    for p in DR.query_all(f"/data_sources/{DR.DEAL_DS}/query", {"property": "商談日時", "date": {"on_or_after": since}}, DR.V):
        if DR.prop_text(p, "結果") != "契約":
            continue
        cl, ap = DR.prop_text(p, "クローザー"), DR.prop_text(p, "アポインター")
        nm = ckey(DR.prop_text(p, "お客様名"))
        for who in {ap or cl, cl if (not ap or ap == cl) else ""}:
            if who:
                out.add((who, nm))
    return out


def tally(es: list[dict], contracts: set, weekend: bool | None) -> tuple[dict, dict]:
    """({名前:{時:件数}}, {名前:{時:うち契約件数}})。weekend=True 土日のみ／False 平日のみ／None 全部。"""
    import datetime as dt
    cnt: dict = defaultdict(lambda: defaultdict(int))
    con: dict = defaultdict(lambda: defaultdict(int))
    for e in es:
        wd = dt.date.fromisoformat(e["day"]).weekday() >= 5
        if weekend is not None and wd != weekend:
            continue
        h = int(e["hh"][:2])
        cnt[e["name"]][h] += 1
        if (e["name"], ckey(e["cust"])) in contracts:
            con[e["name"]][h] += 1
    return cnt, con


def draw(ax, people: list, data: dict, hours: list, fs: float = 10, con: dict | None = None):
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
                c = (con or {}).get(people[i], {}).get(hours[j], 0)
                col = "white" if v >= vmax * 0.5 else "#222"
                if c:   # うち契約につながったアポ
                    ax.text(j, i - 0.12, str(v), ha="center", va="center", fontsize=fs, fontweight="bold" if v == top else "normal", color=col)
                    ax.text(j, i + 0.27, f"契{c}", ha="center", va="center", fontsize=fs - 2.5, fontweight="bold", color="#0B5CAD" if v < vmax * 0.5 else "#BFE0FF")
                else:
                    ax.text(j, i, str(v), ha="center", va="center", fontsize=fs, fontweight="bold" if v == top else "normal", color=col)
    for sp in ax.spines.values():
        sp.set_visible(False)
    return grid


def figs(es: list[dict], contracts: set, since: str, until: str):
    """平日と土日で2枚。土日は、土日にアポ報告が無い人を除く。"""
    import datetime as dt
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = "IPAGothic"
    hours = list(range(9, 21))
    out = []
    for label, wk in (("平日（月〜金）", False), ("土日", True)):
        cnt, con = tally(es, contracts, wk)
        days = {e["day"] for e in es if (dt.date.fromisoformat(e["day"]).weekday() >= 5) == wk}
        people = [p for p in sorted(cnt, key=lambda n: -sum(cnt[n].values())) if sum(cnt[p].values()) >= (1 if wk else 3)]
        if not people:
            continue
        fig_h = max(4, 0.42 * len(people) + 2.6)
        fig, ax = plt.subplots(figsize=(13, fig_h))
        grid = draw(ax, people, cnt, hours, con=con)
        tot = sum(sum(r) for r in grid)
        ctot = sum(sum(con[p].values()) for p in people)
        team = [sum(r[j] for r in grid) for j in range(len(hours))]
        d0, d1 = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
        ax.set_title(f"時間帯別のアポ件数【{label}】　対象期間：{d0.year}/{d0.month}/{d0.day}〜{d1.month}/{d1.day}（{label}の稼働 {len(days)}日・アポ報告 {tot}件・うち契約につながった {ctot}件）\n"
                     "色が濃いほど件数が多い／太字＝その人のピーク／青字「契」＝のちに契約になったアポ", fontsize=11, pad=36)
        fig.text(0.5, 0.025, "全体： " + "　".join(f"{h}時 {t}件" for h, t in zip(hours, team) if t), ha="center", fontsize=10)
        fig.text(0.5, 0.004, "※ アポ報告が上がった時間をもとに算出しています（実際にアポを取った時刻とは、ずれる場合があります）。契約＝クーリングオフ・審査落ちを除く。"
                 + ("土日にアポ報告が無い人は除いています。" if wk else ""), ha="center", fontsize=8.5, color="#B3261E")
        plt.tight_layout(rect=(0, 0.04, 1, 1))
        out.append((label, fig, people, grid))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-10-26", help="この日から（LINEの発言は11/21以降しか残っていない。毎晩ログに残すので、これからは過去にさかのぼれる）")
    ap.add_argument("--until")
    ap.add_argument("--out", default="/tmp/apo_hour")
    ap.add_argument("--sync", action="store_true", help="アポ報告の時刻をログに追記するだけ")
    a = ap.parse_args()
    load_env()
    if a.sync:
        print(f"ログに追記: {sync_log()}件")
        return
    import datetime as dt
    until = a.until or dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).date().isoformat()
    es = entries(a.since, until)
    first = min(e["day"] for e in es)
    print(f"アポ報告 {len(es)}件（実際にデータがある期間：{first}〜{until}）")
    contracts = contract_set((__import__('datetime').date.fromisoformat(a.since) - __import__('datetime').timedelta(days=5)).isoformat())
    for label, fig, people, grid in figs(es, contracts, first if first > a.since else a.since, until):
        path = f"{a.out}_{'土日' if '土日' in label else '平日'}.png"
        fig.savefig(path, dpi=140)
        print(path)
        for pn, row in zip(people, grid):
            hrs = list(range(9, 21))
            print(f"  {label} {pn}: 計{sum(row)}件 ピーク{hrs[row.index(max(row))]}時台({max(row)}件)")


if __name__ == "__main__":
    main()
