"""使い方: python scripts/broadcast_pdf.py <公開URL> "<本文1行目>" [--dry-run]
closer_line_users に登録された全員へ（--roles closer,appointer で役割を絞れる。施工担当・管理者を除くときに使う）、資料リンクをLINEでpushする（一斉配信用）。
環境変数: DEAL_LINE_CHANNEL_ACCESS_TOKEN / ELP_SUPABASE_URL / ELP_SUPABASE_SERVICE_ROLE_KEY"""
import json, os, sys, urllib.request

url, head = sys.argv[1], sys.argv[2]
dry = "--dry-run" in sys.argv
base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
tok = os.environ.get("DEAL_LINE_CHANNEL_ACCESS_TOKEN", "")
roles = sys.argv[sys.argv.index("--roles") + 1] if "--roles" in sys.argv else ""
role_q = f"&role=in.({roles})" if roles else ""
rows = json.load(urllib.request.urlopen(urllib.request.Request(
    f"{base}/rest/v1/closer_line_users?select=closer_name,line_user_id,role{role_q}",
    headers={"apikey": key, "Authorization": f"Bearer {key}"}), timeout=30))
text = f"{head}\n{url}"
ok = ng = 0
for r in rows:
    if dry:
        print("[DRY]", r["closer_name"]); continue
    try:
        req = urllib.request.Request("https://api.line.me/v2/bot/message/push", method="POST",
            data=json.dumps({"to": r["line_user_id"], "messages": [{"type": "text", "text": text}]}).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
        urllib.request.urlopen(req, timeout=20); ok += 1
    except Exception as e:
        ng += 1; print("失敗", r["closer_name"], e)
print(f"送信 {ok}件／失敗 {ng}件／対象 {len(rows)}人")
