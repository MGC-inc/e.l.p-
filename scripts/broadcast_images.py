#!/usr/bin/env python3
"""画像（PNG）をLINEの画像メッセージで送る。Supabase Storage（weekly-pdca・公開）に推測されにくい名前でアップロードして使う。

  python3 scripts/broadcast_images.py --upload 画像1.png 画像2.png --text "前置き"  --to-admin       # 今川さんだけ（テスト）
  python3 scripts/broadcast_images.py --urls urls.json --text "前置き" --confirm                      # 営業メンバー全員（closer/appointer）
  --upload は URL一覧を urls.json（--urls-out）に保存する。送信は --confirm が無いと全員には送らない。
環境変数: DEAL_LINE_CHANNEL_ACCESS_TOKEN / ELP_SUPABASE_URL / ELP_SUPABASE_SERVICE_ROLE_KEY"""
import argparse, json, os, secrets, sys, urllib.parse, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--upload", nargs="*", default=[])
ap.add_argument("--urls", default="")
ap.add_argument("--urls-out", default="")
ap.add_argument("--text", default="")
ap.add_argument("--roles", default="closer,appointer")
ap.add_argument("--to-admin", action="store_true")
ap.add_argument("--confirm", action="store_true")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
tok = os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]
H = {"apikey": key, "Authorization": f"Bearer {key}"}
urls = json.load(open(a.urls)) if a.urls else []
for f in a.upload:
    name = f"images/{secrets.token_hex(10)}.png"
    req = urllib.request.Request(f"{base}/storage/v1/object/weekly-pdca/{name}", method="POST", data=open(f, "rb").read(),
                                 headers={**H, "Content-Type": "image/png", "x-upsert": "true"})
    urllib.request.urlopen(req, timeout=60)
    urls.append(f"{base}/storage/v1/object/public/weekly-pdca/{name}")
    print("アップロード", f)
if a.urls_out:
    json.dump(urls, open(a.urls_out, "w"))
if not urls:
    sys.exit("画像がありません")
q = "closer_name=eq." + urllib.parse.quote("今川") if a.to_admin else f"role=in.({a.roles})"
rows = json.load(urllib.request.urlopen(urllib.request.Request(
    f"{base}/rest/v1/closer_line_users?select=closer_name,line_user_id&{q}", headers=H), timeout=30))
if not a.to_admin and not a.dry_run and not a.confirm:
    sys.exit(f"全員（{len(rows)}人）に送るには --confirm が必要です。送っていません。")
msgs = ([{"type": "text", "text": a.text}] if a.text else []) + [{"type": "image", "originalContentUrl": u, "previewImageUrl": u} for u in urls]
ok = ng = 0
for r in rows:
    if a.dry_run:
        print("[DRY]", r["closer_name"]); continue
    try:
        urllib.request.urlopen(urllib.request.Request("https://api.line.me/v2/bot/message/push", method="POST",
            data=json.dumps({"to": r["line_user_id"], "messages": msgs}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"}), timeout=20); ok += 1
    except Exception as e:
        ng += 1; print("失敗", r["closer_name"], e)
print(f"送信 {ok}件／失敗 {ng}件／対象 {len(rows)}人")
