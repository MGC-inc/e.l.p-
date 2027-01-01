#!/usr/bin/env python3
"""商談案件一覧（DB 商談分析＆アポ分析）の結果を、実績DBの契約・失注などの列に反映する。2026-12-16 今川さん指示（週次配信の売上が合うように）。

実績DBは「報告日×メンバー」の行。クローザーの行に 契約・失注・保留・AC数・クーリン・審査落・契約金額、
アポインターが別の人なら、その人の行に 契約（アポ）・失注（アポ）・保留（アポ）・契約金額（アポ側は半額ずつ）。
アポとクローザーが同じ人なら、金額は全額でどちらの列にも入れる。
審査落ち・クーリングオフは、契約もキャンセル金額も商談日の行に入れる（契約金額はそのまま、同じ配分でキャンセル金額にも入れる）。
すでに数字がある列は上書きしない（違うときは「要確認」）。空欄・0の列だけ埋める。
  python3 scripts/perf_from_deals.py --from 2026-12-07 [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import DEAL_DB, JST, NOTION_VERSION_V2, PERFORMANCE_DB, load_env, notion, prop_text, query_all  # noqa: E402
import deal_reflect as DR  # noqa: E402

MANAGED = ["契約", "契約（アポ）", "失注", "失注（アポ）", "保留", "保留（アポ）", "AC数", "クーリン", "審査落", "契約金額（万円）", "キャンセル金額（万円）",
           "片面数", "片面数（アポ）", "ケツアリ数", "ケツアリ数（アポ）"]
OWN = {"契約": ("契約", "契約（アポ）"), "失注": ("失注", "失注（アポ）"), "保留": ("保留", "保留（アポ）"), "AC": ("AC数", None)}


def _num(p, k):
    return ((p["properties"].get(k) or {}).get("number")) or 0


def _date(p, k="商談日時"):
    return ((((p["properties"].get(k) or {}).get("date")) or {}).get("start") or "")[:10]


def _status(p, k="結果"):
    x = (p["properties"].get(k) or {}).get("status") or (p["properties"].get(k) or {}).get("select") or {}
    return x.get("name", "")


def desired(frm: dt.date) -> tuple[dict, list[str]]:
    deals = query_all(f"/data_sources/{DEAL_DB}/query", {"property": "商談日時", "date": {"on_or_after": frm.isoformat()}}, NOTION_VERSION_V2)
    want = defaultdict(lambda: defaultdict(float))
    memo = defaultdict(list)
    todo = []
    for p in deals:
        cust, closer, appo, res = prop_text(p, "お客様名"), prop_text(p, "クローザー"), prop_text(p, "アポインター"), _status(p)
        d = _date(p)
        if not d or not closer or res in ("", "商談予定"):
            continue
        amt = _num(p, "売上金額") / 10000
        same = (not appo) or appo == closer
        half = amt if same else amt / 2

        def add(day, who, key, v=1.0):
            want[(day, who)][key] += v

        memo_t = prop_text(p, "備考")
        inv = "ケツアリ" if "ケツアリ" in memo_t else ("片面" if "片面" in memo_t else "")
        if inv:   # 有効商談にならないアポ。クローザー側は「片面数／ケツアリ数」、アポインター側は「（アポ）」付きの列
            add(d, closer, "片面数" if inv == "片面" else "ケツアリ数")
            if appo and not same:
                add(d, appo, "片面数（アポ）" if inv == "片面" else "ケツアリ数（アポ）")
            elif appo:
                add(d, closer, "片面数（アポ）" if inv == "片面" else "ケツアリ数（アポ）")
        base_res = "契約" if res in ("契約", "クーリングオフ", "審査落ち") else res
        if base_res in OWN:
            c_key, a_key = OWN[base_res]
            add(d, closer, c_key)
            if a_key:   # アポインターが空の商談は自アポ（クローザー本人）として（アポ）列にも数える（2026-12-18 山下邸で、数字チェックが止まった）
                add(d, appo or closer, a_key)
            if base_res == "契約":
                if amt <= 0:
                    if res == "契約":   # クーリングオフ・審査落ちで終わった案件は、金額が空でも毎晩の要確認には出さない（贄田邸 2026-12-26）
                        todo.append(f"{cust}（{closer}）{d}：契約ですが売上金額が空のため、実績DBの金額は入れていません")
                else:
                    add(d, closer, "契約金額（万円）", half)
                    if appo and not same:
                        add(d, appo, "契約金額（万円）", half)
            memo[(d, closer)].append(f"{cust}（クローザー・{res}）")
            if appo and not same:
                memo[(d, appo)].append(f"{cust}（アポ・{res}）")
        if res in ("クーリングオフ", "審査落ち"):
            # 週次の数字チェック（tools/shuuji/verify_numbers.py）と同じ決まり：取消も商談日の行に、契約金額と同じ配分でキャンセル金額を入れる
            add(d, closer, "クーリン" if res == "クーリングオフ" else "審査落")
            if amt > 0:
                add(d, closer, "キャンセル金額（万円）", half)
                if appo and not same:
                    add(d, appo, "キャンセル金額（万円）", half)
    return want, memo, todo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", required=True)
    ap.add_argument("--apply-from", default="", help="この日以降の行だけ実績DBに反映する（--from より前の商談の取消などを拾うため）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--overwrite", action="store_true", help="商談DBを正として、--apply-from 以降の結果系の列（契約・失注・保留・金額など）を上書きする（商談の取消・訂正で実績DBに古い数字が残らないように。毎晩の処理で使う）")
    a = ap.parse_args()
    load_env()
    frm = dt.date.fromisoformat(a.frm)
    want, memo, todo = desired(frm)
    if a.apply_from:
        want = {k: v for k, v in want.items() if k[0] >= a.apply_from}
    ds = notion("GET", f"/data_sources/{PERFORMANCE_DB}", None, NOTION_VERSION_V2)
    opts = {o["name"] for o in ds["properties"]["メンバー"]["select"]["options"]}
    rows = query_all(f"/data_sources/{PERFORMANCE_DB}/query", {"property": "実績日", "date": {"on_or_after": frm.isoformat()}}, NOTION_VERSION_V2)
    by = {}
    rel_of = {}
    for r in rows:
        who = prop_text(r, "メンバー")
        d = _date(r, "実績日")
        by.setdefault((d, who), r)
        rel = r["properties"]["予算マスタ"]["relation"]
        if rel:
            rel_of.setdefault(who, rel[:1])
    done = []
    for (d, who), vals in sorted(want.items()):
        if who not in opts:
            todo.append(f"{who} {d}：実績DBのメンバー選択肢にありません")
            continue
        vals = {k: round(v, 2) for k, v in vals.items()}
        note = "商談報告反映：" + "、".join(memo.get((d, who), [])) if memo.get((d, who)) else ""
        row = by.get((d, who))
        if row:
            patch, diff = {}, []
            for k, v in vals.items():
                cur = _num(row, k)
                if cur == 0:
                    patch[k] = {"number": v}
                elif abs(cur - v) > 0.01 and a.overwrite:
                    patch[k] = {"number": v}
                elif abs(cur - v) > 0.01:
                    diff.append(f"{k}（実績DB{cur:g}／商談DB{v:g}）")
            if a.overwrite:
                for k in MANAGED:
                    if k not in vals and _num(row, k):
                        patch[k] = {"number": 0}
            if diff:
                todo.append(f"{who} {d}：実績DBの既存の数字と違うため上書きしていません → " + "、".join(diff))
            if patch:
                if note and note not in prop_text(row, "備考"):
                    old = prop_text(row, "備考")
                    patch["備考"] = {"rich_text": DR.rt((old + "\n" if old else "") + note)}
                if not a.dry_run:
                    notion("PATCH", f"/pages/{row['id']}", {"properties": patch}, NOTION_VERSION_V2)
                done.append(f"更新 {who} {d}：" + "・".join(f"{k}{vals[k]:g}" for k in vals if k in patch))
        else:
            props = {"日付": {"title": DR.rt(d)}, "実績日": {"date": {"start": d}}, "メンバー": {"select": {"name": who}},
                     "出勤状況": {"select": {"name": "出勤"}}, "報告反映済み": {"checkbox": True},
                     "備考": {"rich_text": DR.rt("個別商談報告に基づく結果のみ。アポ数・訪問等は未報告のため空欄。" + note)}}
            props.update({k: {"number": v} for k, v in vals.items()})
            if rel_of.get(who):
                props["予算マスタ"] = {"relation": rel_of[who]}
            if not a.dry_run:
                notion("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": PERFORMANCE_DB}, "properties": props}, NOTION_VERSION_V2)
            done.append(f"新規 {who} {d}：" + "・".join(f"{k}{vals[k]:g}" for k in vals))
    if a.overwrite and a.apply_from:   # 商談DBに無くなった（取消・訂正された）結果は、実績DBの該当列を0に戻す
        for (d, who), row in sorted(by.items()):
            if d < a.apply_from or (d, who) in want:
                continue
            zero = {k: {"number": 0} for k in MANAGED if _num(row, k)}
            if zero:
                if not a.dry_run:
                    notion("PATCH", f"/pages/{row['id']}", {"properties": zero}, NOTION_VERSION_V2)
                done.append(f"訂正 {who} {d}：商談DBに無い結果を0に戻しました（" + "・".join(zero) + "）")
    print("\n".join(done) or "反映なし")
    for t in todo:
        print("要確認:", t)


if __name__ == "__main__":
    main()
