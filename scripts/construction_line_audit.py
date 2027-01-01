#!/usr/bin/env python3
"""施工グループ（G.L・AZ）のLINEの進み具合と、Notion「施工案件一覧」のズレを毎日点検して、今川さんだけに知らせる（2027-01-01 今川さん指示）。

  python3 scripts/construction_line_audit.py [--days 10] [--push]

やること:
  ・直近N日の施工グループの発言（処理済みも含む）を読み、案件ごとの最新の状況（日程の確定・変更・完工・中止・発送など）を Gemini で読み取る
  ・Notionの施工案件一覧の現在の値と違うものを「LINEではこう進んでいるが、Notionは違う」として並べる
  ・施工案件一覧に無い案件の連絡（LINEにあるが一覧にない）も並べる
  ・商談DB×施工案件の点検（scripts/construction_audit.py ①〜⑤）も一緒に出す
  ・前回と同じ内容なら送らない（--push のとき）。Notionは書き換えない（確認用）。
毎晩22:00の処理（report_digest.py --apply の後処理）から呼ばれる。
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
import construction_audit as CA  # noqa: E402
import group_extract as GE  # noqa: E402

STATE = "construction_line_audit_state"


def sb(path: str):
    base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(f"{base}/rest/v1/{path}", headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def load_msgs(days: int):
    labels = {r["line_user_id"]: json.loads(r["customer_name"]).get("shop", "")
              for r in sb("deal_recordings?storage_path=eq.group_label&select=line_user_id,customer_name")}
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    allm = {}
    for r in sb(f"deal_recordings?storage_path=eq.group_message&select=customer_name&order=received_at.asc&limit=5000"):
        d = json.loads(r["customer_name"])
        if d.get("mid"):
            allm[str(d["mid"])] = d
    rows = sb(f"deal_recordings?storage_path=eq.group_message&received_at=gte.{since}&select=customer_name&order=received_at.asc&limit=3000")
    msgs = []
    for r in rows:
        d = json.loads(r["customer_name"])
        if labels.get(d.get("group", "")) not in ("G.L", "AZ"):
            continue
        o = allm.get(str(d.get("qid") or ""))
        if o:
            d["reply_to"] = f"{o.get('name') or '不明'}「{(o.get('text') or '').replace(chr(10), ' ')[:120]}」"
        msgs.append(d)
    return msgs, labels


def line_gaps(today: dt.date, days: int) -> list[str]:
    msgs, labels = load_msgs(days)
    if not msgs:
        return []
    props, _, new = GE.build_proposals(msgs, today, labels)
    out = []
    for q in props:
        ch = q.get("changes") or {}
        bits = [f"{k}→{v[:16] if k == '施工日時' else v}" for k, v in ch.items()]
        if q.get("cancel_kind"):
            bits.append(f"キャンセル（{q['cancel_kind']}）")
        if not bits:
            continue
        out.append(f"⑥ {q['name']}：LINEでは［{'／'.join(bits)}］と進んでいるが、Notionは違う" + (f"（{q['summary']}）" if q.get("summary") else ""))
    for n in new:
        out.append(f"⑦ {n['name']}：施工グループに連絡があるが、施工案件一覧に無い" + (f"（{n['summary']}）" if n.get("summary") else ""))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=10)
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    A.load_env()
    today = dt.datetime.now(A.JST).date()
    issues = CA.collect(today)
    try:
        issues += line_gaps(today, a.days)
    except Exception as e:  # noqa: BLE001
        issues.append(f"（施工グループのLINEの読み取りに失敗しました：{str(e)[:80]}）")
    print("\n".join(issues) if issues else "ズレはありません。")
    if not a.push:
        return
    digest = hashlib.sha256("\n".join(sorted(issues)).encode()).hexdigest()[:16]
    base_url, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    hd = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "return=representation"}

    def req(method, path, body=None):
        r = urllib.request.Request(f"{base_url}/rest/v1/{path}", method=method, headers=hd, data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else None

    rows = req("GET", f"deal_recordings?storage_path=eq.{STATE}&select=id,customer_name&limit=1") or []
    last = json.loads(rows[0]["customer_name"]).get("digest") if rows else None
    if digest != last and issues:
        text = (f"🏗 施工の進み具合とNotionのズレ（{today.month}/{today.day}）\n"
                "⑥⑦は施工グループのLINE、①〜⑤は商談DBとの突き合わせです。\n" + "\n".join(issues)[:4200]
                + "\n\n※ 内容が変わったときだけお知らせします。")
        print("今川さんへ:", A.push(A.admin_id(), text))
    elif digest == last:
        print("前回と同じ内容のため、送りません。")
    payload = {"customer_name": json.dumps({"digest": digest})}
    if rows:
        req("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", payload)
    else:
        req("POST", "deal_recordings", dict(payload, storage_path=STATE, status="state", line_user_id="audit"))


if __name__ == "__main__":
    main()
