#!/usr/bin/env python3
"""LINE報告（アポ報告・商談報告グループ）の生の発言を読み直して、Notionの数字と食い違っていないかを機械的に点検する。
AIの読み取り（report_digest）とは別に、正規表現だけで「報告にある商談・アポ」を数えて突き合わせる（取りこぼしの検出用。2026-12-21 今川さん指示）。

  python3 scripts/report_audit.py --since 2026-12-19 [--until 2026-12-20] [--push]

点検の内容:
  A. 商談: 報告にある（クローザー, 日, お客様名）が商談案件一覧にあるか／結果が報告の最後の結果と合っているか／Notionにあって報告に無いもの
  B. アポ: 報告したお客様名の数と、実績DBのアポ数（と日報のアポ数）が合っているか
  C. 商談一覧と実績DBの突き合わせ（tools/shuuji/verify_numbers.py）
食い違いが1件でもあれば、一覧を出す（--push で今川さんのLINEにも送る）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "tools", "shuuji"))
import construction_digest as CD  # noqa: E402
import deal_reflect as DR  # noqa: E402
import report_digest as RD  # noqa: E402
import report_parse as RP  # noqa: E402
from monthly_budget_floor import NOTION_VERSION_V2, PERFORMANCE_DB, prop_text, query_all  # noqa: E402

KW = [("契約", "契約"), ("クーリングオフ", "クーリングオフ"), ("審査落ち", "審査落ち"), ("キャンセル", "キャンセル"), ("失注", "失注"),
      ("CLO", "失注"), ("CL", "失注"), ("保留", "保留"), ("リスケ", "商談予定"), ("AC", "AC")]
CUST = re.compile(r"([^\s/／@＠、。,，:：]{1,10}?邸)")
FINAL_AFTER = ("クーリングオフ", "審査落ち", "キャンセル")


def result_of(text: str) -> str:
    for ln in text.splitlines():
        s = RP.norm(ln)
        if not s or len(s) > 30:
            continue
        for k, v in KW:
            if s.startswith(k) and not re.match(r"契約(?:の|は|書|予定|まで|でき|後|前|日|金|内容)", s):   # 「契約の意向」「契約書後日」などは結果ではない
                return v
    return ""


def base(n: str) -> str:
    return re.sub(r"[（(].*?[）)]", "", RP.norm(n or "")).replace("邸", "")


def reported_deals(msgs: list[dict], labels: dict) -> dict:
    out: dict = {}
    for m in sorted(msgs, key=lambda x: x.get("ts") or 0):
        if RD.label_of(m.get("group", ""), labels) != RD.LABEL_SHODAN or not m.get("ts"):
            continue
        closer, st = RP.member(m.get("name", ""))
        if st != "ok":
            continue
        lines = [ln for ln in (m.get("text") or "").splitlines() if ln.strip()]
        head = " ".join(lines[:3])
        mm = CUST.search(head)
        if not mm or len(lines) > 60:
            continue
        if re.search(r"邸\s*[💧🛁]+\s*\d", lines[0]) or re.fullmatch(r"[^\s]{1,10}邸\s*(?:追い?焚き)?\s*\d+", RP.norm(lines[0]) or ""):
            continue   # 「〇〇邸💧2」はアポ報告（商談報告グループに重ねて送られたもの）。商談としては数えない
        key = (RP.jst_date(m["ts"]), closer, base(mm.group(1)))
        rec = out.setdefault(key, {"customer": mm.group(1), "result": "", "n": 0})
        rec["n"] += 1
        r = result_of(m.get("text") or "")
        if r:
            rec["result"] = r
    return out


def check_result(issues: list, day, closer: str, rec: dict, hit: dict) -> None:
    exp, cur = rec["result"], hit["res"]
    if exp and cur != exp and not (exp == "契約" and cur in FINAL_AFTER):
        issues.append(f"商談 {day.month}/{day.day} {rec['customer']}（{closer}）：結果が違う（報告 {exp}／Notion {cur or '空'}）")


def audit(since: dt.date, until: dt.date) -> list[str]:
    issues: list[str] = []
    rows = CD.sb("GET", f"deal_recordings?storage_path=eq.group_message&received_at=gte.{since.isoformat()}T00:00:00%2B09:00"
                        "&order=received_at.asc&limit=5000&select=customer_name") or []
    labels = {r["line_user_id"]: json.loads(r["customer_name"]).get("shop", "")
              for r in (CD.sb("GET", "deal_recordings?storage_path=eq.group_label&select=line_user_id,customer_name") or [])}
    msgs = [json.loads(r["customer_name"]) for r in rows]
    msgs = [m for m in msgs if m.get("ts") and since <= RP.jst_date(m["ts"]) <= until]
    # A. 商談
    rep = reported_deals(msgs, labels)
    deals = query_all(f"/data_sources/{DR.DEAL_DS}/query",
                      {"and": [{"property": "商談日時", "date": {"on_or_after": since.isoformat()}},
                               {"property": "商談日時", "date": {"on_or_before": until.isoformat()}}]}, DR.V)
    notion = []
    for p in deals:
        d = (((p["properties"].get("商談日時") or {}).get("date") or {}).get("start") or "")[:10]
        notion.append({"day": d, "closer": prop_text(p, "クローザー"), "cust": prop_text(p, "お客様名"), "res": prop_text(p, "結果"), "used": False})
    unmatched: list = []
    for (day, closer, b), rec in sorted(rep.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
        cands = [n for n in notion if n["day"] == day.isoformat() and n["closer"] == closer]
        hit = next((n for n in cands if base(n["cust"]) == b and not n["used"]), None) or \
            next((n for n in cands if not n["used"] and difflib.SequenceMatcher(None, base(n["cust"]), b).ratio() >= 0.7), None)
        if not hit:
            unmatched.append((day, closer, b, rec))
            continue
        hit["used"] = True
        check_result(issues, day, closer, rec, hit)
    # ひらがな・表記ゆれ（うえさか邸＝上坂邸）は、同じ日・同じクローザーで残りが1対1ならその行と見なす
    for day, closer, b, rec in unmatched:
        left_rep = [u for u in unmatched if u[0] == day and u[1] == closer]
        left_n = [n for n in notion if n["day"] == day.isoformat() and n["closer"] == closer and not n["used"]]
        if len(left_rep) == 1 and len(left_n) == 1:
            left_n[0]["used"] = True
            check_result(issues, day, closer, rec, left_n[0])
            continue
        if not rec["result"]:
            continue   # 「入ります」だけで結果の報告がない商談は、Notionに入れない決まり（結果が出たら登録される）
        alt = [n for n in notion if base(n["cust"]) == b]
        issues.append(f"商談 {day.month}/{day.day} {rec['customer']}（{closer}）：報告にあるがNotionに無い（報告の結果: {rec['result'] or '書かれていない'}）"
                      + (f"／同名の行: " + "・".join(f"{n['day'][5:]}{n['closer']}{n['res']}" for n in alt[:3]) if alt else ""))
    for n in notion:
        if not n["used"] and n["res"] not in ("商談予定",) and n["day"] and (n["day"], n["closer"], base(n["cust"])) not in {(d.isoformat(), c, b) for d, c, b in rep}:
            issues.append(f"商談 {n['day'][5:].replace('-', '/')} {n['cust']}（{n['closer']}）：Notionにあるが報告が見つからない（{n['res']}）")
    # B. アポ
    apo_msgs = [m for m in msgs if RD.label_of(m.get("group", ""), labels) == RD.LABEL_APO]
    apo = RP.parse_apo_reports(apo_msgs)
    perf = query_all(f"/data_sources/{PERFORMANCE_DB}/query",
                     {"and": [{"property": "実績日", "date": {"on_or_after": since.isoformat()}}, {"property": "実績日", "date": {"on_or_before": until.isoformat()}}]},
                     NOTION_VERSION_V2)
    pm = {}
    for r in perf:
        d = (((r["properties"].get("実績日") or {}).get("date")) or {}).get("start", "")[:10]
        pm[(prop_text(r, "メンバー"), d)] = (r["properties"].get("アポ数") or {}).get("number")
    for (name, day), v in sorted(apo.items(), key=lambda kv: (str(kv[0][1]), str(kv[0][0]))):
        if str(name).startswith("?") or day is None:
            issues.append(f"アポ {name}：変換表にない表示名（{RP.apo_count(v)}件）")
            continue
        n_rep = RP.apo_count(v)
        nip = (v.get("nippo") or {}).get("アポ数")
        cur = pm.get((name, day.isoformat()))
        if cur is None:
            if n_rep or nip:
                issues.append(f"アポ {day.month}/{day.day} {name}：実績DBに行が無い（報告 {n_rep}件／日報 {nip}）")
        elif cur != n_rep and cur != nip:
            issues.append(f"アポ {day.month}/{day.day} {name}：実績DB {cur:g}件／報告 {n_rep}件／日報 {nip}")
        elif nip is not None and nip != n_rep and cur != nip:
            issues.append(f"アポ {day.month}/{day.day} {name}：報告 {n_rep}件と日報 {nip}件が違う（実績DB {cur:g}）")
    # C. 商談一覧と実績DB
    try:
        import verify_numbers
        for lbl, (a, b) in (("今回の範囲", (since, until)),):
            bad = verify_numbers.compare(a, b)
            for b_ in bad or []:
                issues.append(f"数字チェック（{lbl}）：{b_}")
    except Exception as e:  # noqa: BLE001
        issues.append(f"数字チェックを実行できませんでした: {e}")
    return issues


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--until")
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    CD.load_env()
    since = dt.date.fromisoformat(a.since)
    until = dt.date.fromisoformat(a.until) if a.until else dt.datetime.now(CD.JST).date()
    issues = audit(since, until)
    ign = os.path.join(HERE, "..", "tools", "shuuji", "audit_ignore.txt")
    if os.path.exists(ign):   # 今川さんが確認済みの例外（行頭が一致する点検結果は出さない）
        keys = [ln.strip() for ln in open(ign, encoding="utf-8") if ln.strip() and not ln.startswith("#")]
        issues = [i for i in issues if not any(i.startswith(k) for k in keys)]
    if not issues:
        print(f"【自動点検 {since}〜{until}】食い違いはありません。")
        return
    text = f"【自動点検 {since.month}/{since.day}〜{until.month}/{until.day}】確認が必要な点が{len(issues)}件あります。\n" + "\n".join("・" + i for i in issues)
    print(text)
    if a.push:
        adm = CD.sb("GET", f"closer_line_users?closer_name=eq.{CD.urllib.parse.quote(CD.ADMIN_NAME)}&select=line_user_id") or []
        if adm:
            CD.line_push(adm[0]["line_user_id"], [{"type": "text", "text": text[:4800]}])


if __name__ == "__main__":
    main()
