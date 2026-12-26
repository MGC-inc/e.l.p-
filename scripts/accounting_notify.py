#!/usr/bin/env python3
"""経理（role=accounting。臼井さん）への連絡。それ以外の配信は一切しない（2026-12-25 今川さん指示）。

  python3 scripts/accounting_notify.py completed --to-admin   # 完工連絡の文面を今川さんにだけ送る（テスト）
  python3 scripts/accounting_notify.py completed --dry-run    # 文面だけ出す（誰にも送らない）
  python3 scripts/accounting_notify.py completed --confirm    # 経理へ送る（平日の朝、完工の翌営業日にまとめて）
  python3 scripts/accounting_notify.py upcoming               # 工事予定案件一覧の文面を出す（確認用）

完工連絡: 施工案件一覧で進捗が「完工」になり、まだ経理に知らせていない（経理通知済みがOFF）案件のうち、
完工した日が「今日より前」のもの（＝完工の翌営業日にまとめて）。送ったら「経理通知済み」をONにする。
キャンセル連絡: 施工グループで担当営業マンからクーリングオフ・審査落ちの連絡が入った案件を、scripts/construction_digest.py から
notify_cancel() で経理へ知らせる。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import load_env, notion  # noqa: E402

JST = ZoneInfo("Asia/Tokyo")
V = "2025-09-03"
WORK_DS = "387d697b-920f-4baf-8e68-a20e5ac69d00"   # 施工案件一覧
WD = "月火水木金土日"


def sb(path: str):
    base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(f"{base}/rest/v1/{path}", headers={"apikey": key, "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def push(to: str, text: str) -> int | str:
    req = urllib.request.Request("https://api.line.me/v2/bot/message/push", method="POST",
                                 data=json.dumps({"to": to, "messages": [{"type": "text", "text": text[:4900]}]}).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except Exception as e:  # noqa: BLE001
        return str(e)


def accounting_ids() -> list[str]:
    return [r["line_user_id"] for r in sb("closer_line_users?role=eq.accounting&select=line_user_id")]


def admin_id() -> str:
    r = sb("closer_line_users?closer_name=eq." + urllib.parse.quote("今川") + "&select=line_user_id")
    return r[0]["line_user_id"] if r else ""


def txt(page: dict, k: str) -> str:
    p = (page.get("properties") or {}).get(k) or {}
    t = p.get("type")
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in p.get(t) or [])
    if t in ("select", "status"):
        return (p.get(t) or {}).get("name", "")
    if t == "multi_select":
        return "・".join(x["name"] for x in p.get(t) or [])
    return ""


def num(page: dict, k: str):
    p = (page.get("properties") or {}).get(k) or {}
    if p.get("type") == "number":
        return p.get("number")
    return None


def dstart(page: dict, k: str) -> str:
    return ((((page.get("properties") or {}).get(k) or {}).get("date")) or {}).get("start") or ""


def fmt_when(iso: str) -> str:
    """「12/26(土) 11:40」。時刻が無ければ日付だけ。"""
    if not iso:
        return "日時不明"
    d = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")) if "T" in iso else dt.datetime.fromisoformat(iso)
    if "T" in iso:
        d = d.astimezone(JST)
        return f"{d.month}/{d.day}({WD[d.weekday()]}) {d:%H:%M}"
    return f"{d.month}/{d.day}({WD[d.weekday()]})"


def yen(v) -> str:
    return f"{int(v):,}円（税込）" if v else "金額未入力"


def short(name: str) -> str:
    return (name or "").split(" ")[0]


def query_all(ds: str, body: dict) -> list[dict]:
    out, cur = [], None
    while True:
        b = dict(body, page_size=100)
        if cur:
            b["start_cursor"] = cur
        r = notion("POST", f"/data_sources/{ds}/query", b, V)
        out += r.get("results", [])
        if not r.get("has_more"):
            return out
        cur = r.get("next_cursor")


def linked_deal(row: dict) -> dict | None:
    rel = [x["id"] for x in ((row.get("properties") or {}).get("商談案件") or {}).get("relation") or []]
    return notion("GET", f"/pages/{rel[0]}", None, V) if rel else None


def done_iso(row: dict, deal: dict | None) -> str:
    return dstart(row, "完工日時") or (dstart(deal, "完工日") if deal else "") or dstart(row, "施工日時")


def completed_rows(today: dt.date) -> list[tuple[dict, dict | None, str]]:
    """完工していて、まだ経理に知らせていない案件。完工した日が今日より前のものだけ（翌営業日にまとめて知らせる）。"""
    rows = query_all(WORK_DS, {"filter": {"and": [{"property": "進捗", "select": {"equals": "完工"}},
                                                  {"property": "経理通知済み", "checkbox": {"equals": False}}]}})
    out = []
    for r in rows:
        deal = linked_deal(r)
        iso = done_iso(r, deal)
        day = iso[:10]
        if day and day < today.isoformat():
            out.append((r, deal, iso))
    out.sort(key=lambda x: x[2])
    return out


def completed_text(items: list[tuple[dict, dict | None, str]], today: dt.date) -> str:
    lines = [f"【完工のご連絡】{today.month}/{today.day}({WD[today.weekday()]}) 時点で、新しく完工した案件 {len(items)}件"]
    for r, deal, iso in items:
        name = txt(r, "案件")
        city = txt(r, "市区町村")
        who = short(txt(r, "営業担当"))
        amount = num(deal, "売上金額") if deal else None
        bits = [f"■ {name}" + (f"（{city}）" if city and city not in name else ""),
                f"　完工：{fmt_when(iso)}", f"　施工内容：{txt(r, '施工内容') or '未記入'}／営業：{who or '不明'}／施工店：{txt(r, '施工店') or '未定'}",
                f"　契約金額：{yen(amount)}"]
        if txt(r, "施工店") == "AZ":   # AZへの施工費（ハツリの有無と地域で変わる。scripts/az_cost.py）
            h = txt(r, "ハツリ") or "不明"
            ex = num(r, "施工費（税抜）")
            bits.append(f"　AZ施工費：ハツリ{h}／" + (f"{int(ex):,}円（税抜）" if ex else "未確定（ハツリの有無を確認してください）"))
        if deal:
            pay, st = txt(deal, "支払方法"), txt(deal, "入金状況")
            if pay or st:
                bits.append(f"　支払方法：{pay or '未入力'}／入金状況：{st or '未入力'}")
        lines.append("\n".join(bits))
    lines.append("\n案件の詳細は、メニューの「案件管理ビュー」から見られます。")
    return "\n\n".join(lines)


def upcoming(today: dt.date) -> list[dict]:
    """今日以降に工事が入っている案件。施工案件一覧（完工・中止以外）を正にして、施工案件にまだ無い契約済みの商談も足す。"""
    def base(n: str) -> str:
        return n.split("（")[0].split("(")[0].replace("邸", "").strip()

    items, seen = [], set()
    active = query_all(WORK_DS, {"filter": {"and": [{"property": "進捗", "select": {"does_not_equal": "完工"}},
                                                    {"property": "進捗", "select": {"does_not_equal": "中止"}}]}})
    for r in active:
        deal = linked_deal(r)
        res = txt(deal, "結果") if deal else ""
        if res and res != "契約":
            continue   # クーリングオフ・審査落ちなどは載せない
        when = dstart(r, "施工日時") or (dstart(deal, "工事予定日") if deal else "")
        if not when or when[:10] < today.isoformat():
            continue   # 日時がまだ無い（候補だけ）案件・過去の日付は、ここでは載せない
        items.append({"when": when, "name": txt(r, "案件"), "city": txt(r, "市区町村"), "who": short(txt(r, "営業担当")),
                      "content": txt(r, "施工内容"), "amount": num(deal, "売上金額") if deal else None, "progress": txt(r, "進捗")})
        seen.add(base(txt(r, "案件")))
    deals = query_all("8958bbaf-2c24-4e94-97b2-4c801e60cb37",
                      {"filter": {"and": [{"property": "結果", "status": {"equals": "契約"}},
                                          {"property": "工事予定日", "date": {"on_or_after": today.isoformat()}}]}})
    for d in deals:
        nm = txt(d, "お客様名")
        if base(nm) in seen:
            continue
        items.append({"when": dstart(d, "工事予定日"), "name": nm, "city": "", "who": txt(d, "クローザー"),
                      "content": txt(d, "商材"), "amount": num(d, "売上金額"), "progress": "施工案件に未登録"})
    items.sort(key=lambda x: x["when"])
    return items


def upcoming_text(items: list[dict], today: dt.date) -> str:
    if not items:
        return f"{today.month}/{today.day}以降に工事が入っている案件は、ありません。"
    lines = [f"🏗 工事予定の案件（{today.month}/{today.day}以降） {len(items)}件"]
    for it in items:
        lines.append(f"・{fmt_when(it['when'])} {it['name']}" + (f"（{it['city']}）" if it["city"] and it["city"] not in it["name"] else "")
                     + f"｜{it['who'] or '担当不明'}｜{it['content'] or '内容未記入'}｜{yen(it['amount'])}｜{it['progress']}")
    lines.append("\n※「日程調整中」は、まだ日時が確定していない案件です。")
    return "\n".join(lines)


def notify_cancel(name: str, kind: str, reason: str, who: str = "") -> None:
    """施工グループで、担当営業マンからクーリングオフ・審査落ちの連絡が入った案件を、経理にだけ知らせる。"""
    ids = accounting_ids()
    text = f"⚠ {kind}の連絡がありました\n案件：{name}" + (f"\n営業：{who}" if who else "") + (f"\n理由：{reason}" if reason else "") + "\n工事は中止として扱います。"
    for to in ids:
        push(to, text)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["completed", "upcoming"])
    ap.add_argument("--to-admin", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    ap.add_argument("--force", action="store_true", help="土日でも送る（テスト用）")
    a = ap.parse_args()
    load_env()
    today = dt.datetime.now(JST).date()
    if a.kind == "upcoming":
        print(upcoming_text(upcoming(today), today))
        return
    if today.weekday() >= 5 and not a.force:
        print("土日は経理の出勤日ではないので送りません。")
        return
    items = completed_rows(today)
    if not items:
        print("新しく完工した案件はありません（何も送りません）。")
        return
    text = completed_text(items, today)
    print(text)
    if a.dry_run:
        return
    if a.to_admin:
        print("今川さんへ:", push(admin_id(), "【テスト送信】\n" + text))
        return
    if not a.confirm:
        sys.exit("経理へ送るには --confirm が必要です。送っていません。")
    ids = accounting_ids()
    ok = [push(t, text) == 200 for t in ids]
    print("経理へ:", ok)
    if ids and all(ok):
        for r, _, _ in items:
            notion("PATCH", f"/pages/{r['id']}", {"properties": {"経理通知済み": {"checkbox": True}}}, V)
        print(f"経理通知済みに更新: {len(items)}件")


if __name__ == "__main__":
    main()
