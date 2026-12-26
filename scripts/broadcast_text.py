#!/usr/bin/env python3
"""テキストファイルの中身を、営業メンバー（closer・appointer）全員にLINEで一斉に送る。

  python3 scripts/broadcast_text.py 文面.txt --to-admin                 # 今川さんだけに送る（テスト）
  python3 scripts/broadcast_text.py 文面.txt --dry-run                  # 対象者の一覧だけ出す
  python3 scripts/broadcast_text.py 文面.txt --confirm                  # 全員に送る（--confirm が無いと送らない）
  --quick "ボタン名"   文面の下に、押すと同じ文言を送るボタンを付ける（Bot側が受け取る文言と一致させる）
  --roles closer,appointer  対象の役割（既定）。施工担当・管理者は含めない

環境変数: DEAL_LINE_CHANNEL_ACCESS_TOKEN / ELP_SUPABASE_URL / ELP_SUPABASE_SERVICE_ROLE_KEY"""
import argparse, json, os, sys, urllib.parse, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("file")
ap.add_argument("--roles", default="closer,appointer")
ap.add_argument("--quick", default="")
ap.add_argument("--to-admin", action="store_true")
ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--confirm", action="store_true")
a = ap.parse_args()
base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
tok = os.environ.get("DEAL_LINE_CHANNEL_ACCESS_TOKEN", "")
if a.to_admin:
    q = "closer_name=eq." + urllib.parse.quote("今川")
else:
    q = f"role=in.({a.roles})"
rows = json.load(urllib.request.urlopen(urllib.request.Request(
    f"{base}/rest/v1/closer_line_users?select=closer_name,line_user_id,role&{q}",
    headers={"apikey": key, "Authorization": f"Bearer {key}"}), timeout=30))
if not a.to_admin and not a.dry_run and not a.confirm:
    sys.exit(f"全員（{len(rows)}人）に送るには --confirm が必要です。送っていません。")
msg = {"type": "text", "text": open(a.file, encoding="utf-8").read().strip()[:4900]}
if a.quick:
    msg["quickReply"] = {"items": [{"type": "action", "action": {"type": "message", "label": a.quick[:20], "text": a.quick}}]}
ok = ng = 0
for r in rows:
    if a.dry_run:
        print("[DRY]", r["closer_name"], r["role"]); continue
    try:
        req = urllib.request.Request("https://api.line.me/v2/bot/message/push", method="POST",
            data=json.dumps({"to": r["line_user_id"], "messages": [msg]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
        urllib.request.urlopen(req, timeout=20); ok += 1
    except Exception as e:
        ng += 1; print("失敗", r["closer_name"], e)
print(f"送信 {ok}件／失敗 {ng}件／対象 {len(rows)}人")
