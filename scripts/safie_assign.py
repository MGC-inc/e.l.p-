#!/usr/bin/env python3
"""Safie（ウェアラブルカメラ）の担当日を、関東稼働のアポインターから日替わりで自動で決めて告知する。2026-12-16 今川さん指示。

背景: カメラは今は関東に1台だけ（関西・東海は年始から1台ずつ導入予定）。首にかけてアポを回ると、お客様とのやりとりが撮影され、アポの質が分かる。
      新しい人を中心に使い、スキル向上に活かす。

選び方: 関東稼働のアポインターのうち、直近2週間のアポ数（稼働日あたり）が低い方の半分から、直近2日の担当を除いて、ランダムに1人選ぶ。
流れ（JST）:
  夜 21:05  evening … 今日の担当に「Safieを使って稼働できたか」を確認（使えなかった→理由：充電不足／忘れた／その他＝コメント）
  朝 08:06  announce … 次の稼働日の担当を選び、前日の朝8時に「明日はカメラ担当です」と告知して準備（充電・持ち物）ができたかを確認（2026-12-18 変更。準備は朝8時ごろでないとできないため）
  朝 07:00  prepare … 今日の担当を決めておく（送らない）
  朝 08:03  morning … 今日の担当が未決なら（初日など）選んで本人に知らせる。今川さんには「今日のカメラは〇〇さん」だけ送る
  朝の定期配信（今日の任された数字カード）にも、担当の人にはその旨が載る（scripts/daily_mission.py）
ボタンの返事は line-webhook/api/webhook.py の handle_safie_button が受けて記録する（deal_recordings: storage_path=safie）。
月曜・火曜は定休日（祝日は営業）なので担当は付けない。

  python3 scripts/safie_assign.py --mode morning|evening [--dry-run]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import NOTION_VERSION_V2, PERFORMANCE_DB, load_env, prop_text, query_all  # noqa: E402

load_env()
JST = ZoneInfo("Asia/Tokyo")
PATH = "safie"
ADMIN = "今川"
# 関東稼働のアポインター（商談の訪問先が埼玉など関東の人。違うときはここを直す）。関西・東海の導入は年始から
KANTO_APPOINTERS = ["依田", "村田旭", "田村"]
# 期間限定で関東に来るメンバー（名前 → 最終日）。今週（〜12/20）は林さんも関東（2026-12-16 今川さん指示）
KANTO_TEMP = {"林": dt.date(2026, 12, 20)}


WEEKEND_ONLY = {"田村"}   # 平日は稼働しないので、担当は土日だけ（2026-12-18 今川さん指示）


def kanto_pool(day: dt.date) -> list[str]:
    pool = KANTO_APPOINTERS + [n for n, last in KANTO_TEMP.items() if day <= last]
    return [n for n in pool if not (n in WEEKEND_ONLY and day.weekday() < 5)]
RECENT_EXCLUDE_DAYS = 2


def sb(method: str, path: str, data=None):
    url = os.environ["ELP_SUPABASE_URL"].rstrip("/") + "/rest/v1/" + path
    key = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(url, method=method, data=json.dumps(data).encode() if data is not None else None,
                                 headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Prefer": "return=representation"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
        return json.loads(body) if body else None


def line_push(to: str, messages: list) -> None:
    req = urllib.request.Request("https://api.line.me/v2/bot/message/push", method="POST",
                                 data=json.dumps({"to": to, "messages": messages}).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"], "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30)


def is_workday(d: dt.date) -> bool:
    if d.weekday() not in (0, 1):
        return True
    try:
        import jpholiday
        return jpholiday.is_holiday(d)
    except ImportError:
        return False


def next_workday(d: dt.date) -> dt.date:
    n = d + dt.timedelta(days=1)
    while not is_workday(n):
        n += dt.timedelta(days=1)
    return n


def assignments(limit: int = 60) -> list[dict]:
    rows = sb("GET", f"deal_recordings?storage_path=eq.{PATH}&order=received_at.desc&limit={limit}&select=*") or []
    out = []
    for r in rows:
        try:
            d = json.loads(r.get("customer_name") or "{}")
        except json.JSONDecodeError:
            continue
        d["_row"] = r
        out.append(d)
    return out


def find(day: dt.date) -> dict | None:
    """その日の有効な担当（辞退された担当は除く）。"""
    for a in assignments():
        if a.get("date") == day.isoformat() and a["_row"].get("status") != "safie_declined":
            return a
    return None


def declined_names(day: dt.date) -> set[str]:
    return {a.get("name") for a in assignments() if a.get("date") == day.isoformat() and a["_row"].get("status") == "safie_declined"}


def activity_scores(names: list[str], today: dt.date) -> dict[str, float]:
    """直近2週間の、稼働日あたりのアポ数（低いほど優先）。稼働が見つからない人は0扱い。"""
    since = (today - dt.timedelta(days=14)).isoformat()
    rows = query_all(f"/data_sources/{PERFORMANCE_DB}/query", {"property": "実績日", "date": {"on_or_after": since}}, NOTION_VERSION_V2)
    agg = {n: [0.0, 0] for n in names}
    for r in rows:
        who = prop_text(r, "メンバー")
        if who in agg:
            vis = (r["properties"].get("訪問数") or {}).get("number") or 0
            if vis > 0:
                agg[who][0] += (r["properties"].get("アポ数") or {}).get("number") or 0
                agg[who][1] += 1
    return {n: (a / d if d else 0.0) for n, (a, d) in agg.items()}


def pick(day: dt.date, users: dict[str, str]) -> tuple[str, dict]:
    kp = kanto_pool(day)
    pool = [n for n in kp if n in users and n not in declined_names(day)] or [n for n in kp if n in users]
    scores = activity_scores(pool, day)
    ranked = sorted(pool, key=lambda n: (scores[n], random.random()))
    low = ranked[:max(1, (len(ranked) + 1) // 2)]
    recent = [a.get("name") for a in assignments(10) if a.get("date") and (day - dt.date.fromisoformat(a["date"])).days <= RECENT_EXCLUDE_DAYS]
    cand = [n for n in low if n not in recent] or [n for n in ranked if n not in recent] or low
    name = random.choice(cand)
    return name, {"scores": {n: round(scores[n], 2) for n in pool}, "low_pool": low}


def create(day: dt.date, users: dict[str, str], dry: bool) -> dict:
    name, why = pick(day, users)
    data = {"date": day.isoformat(), "name": name, "announced": False, **why}
    if dry:
        return {**data, "_row": {"id": 0, "line_user_id": users[name]}}
    row = sb("POST", "deal_recordings", {"line_user_id": users[name], "storage_path": PATH, "status": "safie_active",
                                         "customer_name": json.dumps(data, ensure_ascii=False)})[0]
    return {**data, "_row": row}


def update(a: dict, **kw) -> None:
    d = {k: v for k, v in a.items() if k != "_row"}
    d.update(kw)
    sb("PATCH", f"deal_recordings?id=eq.{a['_row']['id']}", {"customer_name": json.dumps(d, ensure_ascii=False)})


def qr(pairs: list[tuple[str, str]]) -> dict:
    return {"items": [{"type": "action", "action": {"type": "message", "label": l, "text": t}} for l, t in pairs]}


def NIGHT_CHOICES(rid) -> list[tuple[str, str]]:
    return [("承知しました！", f"safie 夜承知 {rid}"), ("待ってました！", f"safie 夜待ってた {rid}"),
            ("任せてください！", f"safie 夜任せて {rid}"), ("明日はできません。", f"safie 夜不可 {rid}")]


def MORNING_CHOICES(rid) -> list[tuple[str, str]]:
    return [("準備OK！", f"safie 朝OK {rid}"), ("準備してない", f"safie 朝未準備 {rid}"), ("使えない", f"safie 朝使えない {rid}")]


def md(d: dt.date) -> str:
    return f"{d.month}/{d.day}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["morning", "evening", "prepare", "announce"], required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    today = dt.datetime.now(JST).date()
    users = {u["closer_name"]: u["line_user_id"] for u in (sb("GET", "closer_line_users?role=eq.appointer&select=closer_name,line_user_id") or [])}
    admin = (sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN)}&select=line_user_id") or [{}])[0].get("line_user_id")
    send = (lambda to, m: print("DRY", to[:6], m[0].get("text", "")[:60])) if a.dry_run else line_push

    if a.mode == "prepare":   # 今日の担当を決めておくだけ（送らない）。朝の定期配信のカードが先に走っても載せられるように
        cur = find(today) if is_workday(today) else None
        if is_workday(today) and not cur:
            cur = create(today, users, a.dry_run)
        print(f"{today} の担当: {cur['name'] if cur else '（定休日）'}")
        return 0

    if a.mode == "morning":
        if not is_workday(today):
            print("定休日のため担当なし")
            return 0
        cur = find(today) or create(today, users, a.dry_run)
        name, rid = cur["name"], cur["_row"]["id"]
        print(f"{today} の担当: {name}")
        if not cur.get("morning_sent"):   # 朝は毎日、本人に「準備OK／準備してない／使えない」を選んでもらう
            send(users[name], [{"type": "text", "text": (
                f"🎥 おはようございます。今日（{md(today)}）はSafie（ウェアラブルカメラ）の担当です。\n"
                "首にかけてアポを回り、お客様とのやりとりを撮影してください。出発前に、充電と取り付けを確認して、下から選んでください。\n"
                "稼働の最後に「使えたか」を聞きます。"), "quickReply": qr(MORNING_CHOICES(rid))}])
            if not a.dry_run:
                update(cur, morning_sent=True)
        if admin:
            send(admin, [{"type": "text", "text": f"📷 今日のカメラは {name} さんです" + (f"（{'・'.join(sorted(dn))}さんの辞退で交代）。" if (dn := declined_names(today)) else "。")}])
        return 0

    if a.mode == "announce":   # 前日の朝8時に、次の稼働日の担当へ告知する（今川さん指示 2026-12-18: 準備は朝8時ごろでないとできないため）
        if not is_workday(today):
            print("定休日のため告知なし")
            return 0
        nd = next_workday(today)
        nxt = find(nd) or create(nd, users, a.dry_run)
        if not nxt.get("announced"):
            rid = nxt["_row"]["id"]
            send(users[nxt["name"]], [{"type": "text", "text": (
                f"🎥 {'明日' if nd == today + dt.timedelta(days=1) else '次の稼働日'}（{md(nd)}）はSafie（ウェアラブルカメラ）の担当です。\n"
                "前日のうちに、①充電する ②持ち物に入れる（忘れ物防止）を済ませてください。当日の朝8時にも、ここで準備の確認をします。\n"
                "下から選んでください（できない場合は「明日はできません。」を押すと、別の人に替えます）。"), "quickReply": qr(NIGHT_CHOICES(rid))}])
            if not a.dry_run:
                update(nxt, announced=True)
        print(f"次の稼働日（{nd}）の担当: {nxt['name']}")
        return 0

    # evening（使用確認だけ。告知は announce へ移した）
    cur = find(today)
    if cur and is_workday(today) and not cur.get("used") and not cur.get("usage_asked"):
        rid = cur["_row"]["id"]
        send(users[cur["name"]], [{"type": "text", "text": f"🎥 お疲れさまでした。今日はSafieを使って稼働できましたか？",
                                   "quickReply": qr([("使えた", f"safie 使えた {rid}"), ("使えなかった", f"safie 使えなかった {rid}")])}])
        if not a.dry_run:
            update(cur, usage_asked=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
