#!/usr/bin/env python3
"""契約・工事まわりの機械的な点検（2026-12-26 今川さん指示: 確認ミスが起きない仕組み）。
Notionの商談DBと施工案件一覧を突き合わせて、食い違いを見つけ、今川さんにだけ知らせる（前回と同じ内容なら送らない）。

  python3 scripts/construction_audit.py            # 画面に出すだけ
  python3 scripts/construction_audit.py --push     # 前回と違う点検結果があれば今川さんへLINE

点検項目:
  ① 契約で工事予定日が近い（今日の前後）のに、施工案件一覧に行が無い
  ② 商談の工事予定日と、施工案件の施工日時の日付が違う
  ③ 工事が2日以内なのに、施工案件の進捗が「日程調整中」のまま
  ④ 商談がクーリングオフ・審査落ち・失注なのに、施工案件が進行中（完工・中止以外）
  ⑤ 契約なのに売上金額が空（何日前の契約かも出す）
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import accounting_notify as A  # noqa: E402

DEAL_DS = "8958bbaf-2c24-4e94-97b2-4c801e60cb37"
STATE = "construction_audit_state"


def base(n: str) -> str:
    return n.split("（")[0].split("(")[0].replace("邸", "").strip()


def collect(today: dt.date) -> list[str]:
    issues: list[str] = []
    since = (today - dt.timedelta(days=60)).isoformat()
    deals = A.query_all(DEAL_DS, {"filter": {"property": "商談日時", "date": {"on_or_after": since}}})
    works = A.query_all(A.WORK_DS, {"filter": {"and": [{"property": "進捗", "select": {"does_not_equal": "完工"}},
                                                      {"property": "進捗", "select": {"does_not_equal": "中止"}}]}})
    work_by_deal: dict[str, dict] = {}
    work_by_name: dict[str, dict] = {}
    for w in works:
        for x in ((w.get("properties") or {}).get("商談案件") or {}).get("relation") or []:
            work_by_deal[x["id"]] = w
        work_by_name.setdefault(base(A.txt(w, "案件")), w)
    for d in deals:
        res, name = A.txt(d, "結果"), A.txt(d, "お客様名")
        who = A.txt(d, "クローザー")
        w = work_by_deal.get(d["id"]) or work_by_name.get(base(name))
        koji = A.dstart(d, "工事予定日")[:10]
        if res == "契約":
            day = (A.dstart(d, "商談日時") or "")[:10]
            if A.num(d, "売上金額") in (None, 0) and day:
                age = (today - dt.date.fromisoformat(day)).days
                issues.append(f"⑤ {name}（{who}）{day}の契約で売上金額が空（{age}日前から）")
            if koji and not A.dstart(d, "完工日") and koji >= (today - dt.timedelta(days=1)).isoformat():
                if not w:
                    if koji <= (today + dt.timedelta(days=7)).isoformat():   # 近い工事だけ（先の日付はまだ依頼前でよい）
                        issues.append(f"① {name}（{who}）工事予定 {koji}：施工案件一覧に行がありません（施工店への依頼を確認）")
                else:
                    wd = A.dstart(w, "施工日時")[:10]
                    if wd and wd != koji:
                        issues.append(f"② {name}（{who}）工事予定日が食い違い：商談 {koji}／施工案件 {wd}")
                    if A.txt(w, "進捗") == "日程調整中" and 0 <= (dt.date.fromisoformat(koji) - today).days <= 2:
                        issues.append(f"③ {name}（{who}）工事は {koji} ですが、施工案件は「日程調整中」のままです")
        elif res in ("クーリングオフ", "審査落ち", "失注", "キャンセル") and w:
            issues.append(f"④ {name}（{who}）商談は「{res}」ですが、施工案件が「{A.txt(w, '進捗')}」で進行中です")
    return sorted(set(issues))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    A.load_env()
    today = dt.datetime.now(A.JST).date()
    issues = collect(today)
    print("\n".join(issues) if issues else "食い違いはありません。")
    if not a.push:
        return
    digest = hashlib.sha256("\n".join(issues).encode()).hexdigest()[:16]
    base_url, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    hd = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "return=representation"}

    def req(method, path, body=None):
        r = urllib.request.Request(f"{base_url}/rest/v1/{path}", method=method, headers=hd, data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    rows = req("GET", f"deal_recordings?storage_path=eq.{STATE}&select=id,customer_name&limit=1") or []
    last = json.loads(rows[0]["customer_name"]).get("digest") if rows else None
    if digest == last:
        print("前回と同じ内容のため、送りません。")
        return
    if issues:
        text = f"🔎 契約・工事の自動点検（{today.month}/{today.day}）\n" + "\n".join(issues)[:4300] + "\n\n※ 前回と内容が変わったときだけお知らせします。"
        print("今川さんへ:", A.push(A.admin_id(), text))
    payload = {"customer_name": json.dumps({"digest": digest})}
    if rows:
        req("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", payload)
    else:
        req("POST", "deal_recordings", dict(payload, storage_path=STATE, status="state", line_user_id="audit"))


if __name__ == "__main__":
    main()
