#!/usr/bin/env python3
"""契約案件・保留案件のアフターフォロー確認を、毎朝クローザーへLINEで配信する。2026-12-16 今川さん指示。

確認する内容（できていなければ、翌朝もう一度催促する。できたらボタンで記録して、その項目は催促をやめる）:
  ・契約案件（完工前）: 工事日は確定しているか（リスケ・完工済みのボタンあり）／サービス品の進捗をお客様に連絡したか（サービス品ありの案件のみ）／助成金の進捗をお客様に連絡したか（助成金ありの案件のみ）
  ・保留案件: お客様に契約を促す連絡ができているか（「契約になった」「失注になった」のボタンで経緯をNotionに残す）
ボタンの返事は line-webhook/api/webhook.py の handle_followup_button が受けて Notion（商談案件一覧）を更新する:
  契約後確認＝確認済み／サービス品手配連絡日／保留フォロー連絡日。メニューの「アフターフォロー確認」でもいつでも見られる。
今川さんには、誰が何件まだかの一覧を1通送る。営業マン以外（施工側・グループ）へは送らない。

  python3 scripts/followup_check.py --dry-run        # 誰に何件出るかだけ見る
  python3 scripts/followup_check.py                  # 配信（月曜・火曜の定休日は送らない。同じ日に同じ人へは1回だけ）
  python3 scripts/followup_check.py --only 宮腰 --force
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
from monthly_budget_floor import load_env  # noqa: E402

load_env()
# webhook.py の関数（案件の取り方・カード・文言）をそのまま使う。環境変数名だけ合わせる
os.environ.setdefault("DEAL_LINE_CHANNEL_SECRET", "unused")
os.environ.setdefault("DEAL_LINE_CHANNEL_ACCESS_TOKEN", os.environ.get("DEAL_LINE_CHANNEL_ACCESS_TOKEN", ""))
os.environ.setdefault("DEAL_SUPABASE_URL", os.environ["ELP_SUPABASE_URL"])
os.environ.setdefault("DEAL_SUPABASE_SERVICE_ROLE_KEY", os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"])
sys.path.insert(0, os.path.join(HERE, "..", "line-webhook", "api"))
import webhook as W  # noqa: E402

JST = ZoneInfo("Asia/Tokyo")
BUCKET = "weekly-pdca"


def is_off_day(d: dt.date) -> bool:
    """月曜・火曜は定休日（祝日は営業）。"""
    if d.weekday() not in (0, 1):
        return False
    try:
        import jpholiday
        return not jpholiday.is_holiday(d)
    except ImportError:
        return True


def _store(method: str, name: str, data: bytes | None = None):
    url = os.environ["ELP_SUPABASE_URL"].rstrip("/") + f"/storage/v1/object/{BUCKET}/{name}"
    key = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(url, data=data, method=method, headers={
        "apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json", "x-upsert": "true"})
    return urllib.request.urlopen(req, timeout=30)


def sent_today(day: dt.date) -> set[str]:
    try:
        return set(json.loads(_store("GET", f"followup_sent_{day:%Y%m%d}.json").read()))
    except Exception:  # noqa: BLE001
        return set()


def save_sent(day: dt.date, names: set[str]) -> None:
    try:
        _store("POST", f"followup_sent_{day:%Y%m%d}.json", json.dumps(sorted(names), ensure_ascii=False).encode())
    except Exception as e:  # noqa: BLE001
        print(f"送信済みの記録に失敗: {e}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--force", action="store_true", help="定休日・送信済みでも送る")
    a = ap.parse_args()
    today = dt.datetime.now(JST).date()
    if is_off_day(today) and not a.force:
        print(f"{today} は定休日のため送りません")
        return 0
    users = W.sb("GET", "closer_line_users?role=eq.closer&select=closer_name,line_user_id") or []
    done = set() if a.force else sent_today(today)
    sent, failed, summary = [], [], []
    for u in users:
        name = u["closer_name"]
        if a.only and name != a.only:
            continue
        if name in done:
            continue
        items = W.af_pending(name)
        if not items:
            continue
        n_work = sum(1 for _, k in items if "work" in k)
        n_svc = sum(1 for _, k in items if "service" in k or "service2" in k)
        n_sub = sum(1 for _, k in items if "subsidy" in k)
        n_hold = sum(1 for _, k in items if "hold" in k)
        summary.append(f"・{name}：工事日{n_work}／サービス品{n_svc}／助成金{n_sub}／保留{n_hold}（計{len(items)}案件）")
        print(summary[-1])
        if a.dry_run:
            continue
        head = (f"📞 おはようございます。{name}さんのアフターフォロー確認（{len(items)}案件）\n"
                f"契約案件：工事日の確定{n_work}件・サービス品の進捗連絡{n_svc}件・助成金の進捗連絡{n_sub}件／保留案件：契約を促す連絡{n_hold}件\n"
                "できたものは「できた」のボタン、まだのものは「まだ」を押してください（まだの案件は、明日の朝もう一度お知らせします）。\n"
                "工事日が変わったときは「工事日リスケ」、保留が契約・失注になったときはそのボタンを押してください。")
        try:
            W.line_push(u["line_user_id"], W.af_messages(name, items, head))
            sent.append(name)
            done.add(name)
            save_sent(today, done)
        except Exception as e:  # noqa: BLE001
            failed.append((name, str(e)))
    if a.dry_run:
        return 0
    print(f"送信 {len(sent)}名 / 失敗 {len(failed)}名")
    for n, e in failed:
        print(f"  ・{n}: {e}")
    if summary and not a.only and sent:
        admin = W.sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(W.ADMIN_NAME)}&select=line_user_id") or []
        if admin:
            W.line_push(admin[0]["line_user_id"], [{"type": "text", "text": (
                f"📞 {today.month}/{today.day} アフターフォロー確認を配信しました（まだの案件の一覧）\n" + "\n".join(summary))[:4500]}])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
