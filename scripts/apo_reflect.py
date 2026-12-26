#!/usr/bin/env python3
"""アポ報告グループ（💧の行・日報）を、Notion「📉 営業部 実績DB」に確認なしで反映する。2026-12-14 今川さん指示。

決まり（今川さんと擦り合わせ済み）:
  ・日報あり: 日報の数字（訪問・在宅・対面・対象・対話・アポ）で登録。日報のアポ数と💧の件数が食い違う日は登録せず「要確認」。
  ・日報なし（💧だけ）: アポ数だけ入れて登録（訪問数などは空欄）。日報が来たら、その夜に数字を追記する。
  ・同じ日・同じ人の行が既にある場合: 空欄だけ埋める。既にある数字と違うときは上書きせず「要確認」。
  ・変換表にない表示名・実績DBのメンバー選択肢にない名前は「要確認」。
"""
from __future__ import annotations

import datetime as dt
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import PERFORMANCE_DB, notion, prop_text, query_all, NOTION_VERSION_V2  # noqa: E402
import deal_reflect as DR  # noqa: E402
import report_parse as RP  # noqa: E402

NUM_KEYS = ("訪問数", "在宅数", "対面数", "対象数", "対話数", "アポ数")


def _num(r: dict, k: str):
    return r["properties"].get(k, {}).get("number")


def _member_options() -> set[str]:
    ds = notion("GET", f"/data_sources/{PERFORMANCE_DB}", None, NOTION_VERSION_V2)
    return {o["name"] for o in ds["properties"]["メンバー"]["select"]["options"]}


def _nippo_override() -> set[tuple[str, str]]:
    """アポ報告と日報のアポ数が食い違った日のうち、「日報ベースで登録」と決めたもの（名前 YYYY-MM-DD を1行ずつ）。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "shuuji", "apo_nippo_override.txt")
    out = set()
    if os.path.exists(path):
        for ln in open(path, encoding="utf-8"):
            parts = ln.split("#")[0].split()
            if len(parts) == 2:
                out.add((parts[0], parts[1]))
    return out


def reflect_apo(apo: dict, day: dt.date, dry: bool = False) -> tuple[list[str], list[str]]:
    done, todo = [], []
    items = [(k[0], v) for k, v in apo.items() if k[1] == day]
    if not items:
        return done, todo
    opts = _member_options()
    month = day.strftime("%Y-%m")
    rows = query_all(f"/data_sources/{PERFORMANCE_DB}/query",
                     {"and": [{"property": "実績日", "date": {"on_or_after": month + "-01"}},
                              {"property": "実績日", "date": {"on_or_before": day.isoformat()}}]}, NOTION_VERSION_V2)
    by_key, rel_of = {}, {}
    for r in rows:
        who = prop_text(r, "メンバー")
        d = r["properties"]["実績日"]["date"]
        if d:
            by_key.setdefault((who, d["start"][:10]), r)
        rel = r["properties"]["予算マスタ"]["relation"]
        if rel and prop_text(r, "年月（YYYY-MM）") == month:
            rel_of.setdefault(who, rel[:1])
    for raw, v in sorted(items, key=lambda kv: str(kv[0])):
        if str(raw).startswith("?"):
            todo.append(f"表示名「{raw[1:]}」が変換表にありません（アポ{RP.apo_count(v)}件）。実績DBには入れていません")
            continue
        name = DR.pick_option("メンバー", raw) if raw not in opts else raw
        if name not in opts:
            todo.append(f"{raw}：実績DBのメンバー選択肢にありません（登録していません）")
            continue
        n_lines = RP.apo_count(v)
        nip = v["nippo"]
        if nip and nip.get("アポ数") is not None and nip["アポ数"] != n_lines and (name, day.isoformat()) in _nippo_override():
            n_lines = nip["アポ数"]   # 今川さんが「日報ベースで」と決めた日は、日報のアポ数を使う（tools/shuuji/apo_nippo_override.txt）
        if nip and nip.get("アポ数") is not None and nip["アポ数"] != n_lines:
            todo.append(f"{name}：お客様名は{n_lines}件、日報は{nip['アポ数']}件で食い違うため登録していません")
            continue
        vals = {k: nip[k] for k in NUM_KEYS if nip and nip.get(k) is not None}
        vals["アポ数"] = n_lines
        lines = " / ".join(f"{t} {c}" for t, c, n, _ in v["lines"])
        memo = ("最終日報。" if nip else "日報なし（アポ報告のみ）。") + f"アポ報告{n_lines}件。" + (f"LINE速報：{lines}" if lines else "")
        cur = by_key.get((name, day.isoformat()))
        label = f"{name} {day.month}/{day.day}：" + "・".join(f"{k}{vals[k]}" for k in NUM_KEYS if k in vals)
        if cur:
            patch, diff = {}, []
            for k, x in vals.items():
                old = _num(cur, k)
                if old is None:
                    patch[k] = {"number": x}
                elif old != x:
                    diff.append(f"{k}（実績DB{old}／報告{x}）")
            if diff:
                todo.append(f"{name} {day.month}/{day.day}：実績DBの既存の数字と違うため上書きしていません → " + "、".join(diff))
            if patch:
                patch["報告反映済み"] = {"checkbox": True}
                old_memo = prop_text(cur, "備考")
                if memo not in old_memo:
                    patch["備考"] = {"rich_text": DR.rt((old_memo + "\n" if old_memo else "") + memo)}
                if not dry:
                    notion("PATCH", f"/pages/{cur['id']}", {"properties": patch}, NOTION_VERSION_V2)
                done.append(f"更新 {label}（空欄を補完）")
            continue
        props = {"日付": {"title": DR.rt(day.isoformat())}, "実績日": {"date": {"start": day.isoformat()}},
                 "メンバー": {"select": {"name": name}}, "出勤状況": {"select": {"name": "出勤"}},
                 "報告反映済み": {"checkbox": True}, "備考": {"rich_text": DR.rt(memo)}}
        props.update({k: {"number": x} for k, x in vals.items()})
        if rel_of.get(name):
            props["予算マスタ"] = {"relation": rel_of[name]}
        if not dry:
            notion("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": PERFORMANCE_DB}, "properties": props}, NOTION_VERSION_V2)
        done.append(f"新規 {label}")
    return done, todo
