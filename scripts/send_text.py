#!/usr/bin/env python3
"""テキストファイルの中身を、LINEで1通送る（文面の確認用テスト送信と、本番送信の両方に使う）。

  python3 scripts/send_text.py 文面1.txt [文面2.txt ...] --to-admin                 # 今川さんだけに送る（テスト）
  python3 scripts/send_text.py 文面1.txt [文面2.txt ...] --to 大谷 --confirm        # 指定した人に送る（--confirm が無いと送らない）

環境変数: DEAL_LINE_CHANNEL_ACCESS_TOKEN / ELP_SUPABASE_URL / ELP_SUPABASE_SERVICE_ROLE_KEY
"""
import argparse
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import construction_digest as CD  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--to-admin", action="store_true")
    ap.add_argument("--to", default="")
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args()
    CD.load_env()
    name = CD.ADMIN_NAME if a.to_admin else a.to
    if not name:
        sys.exit("--to-admin か --to 名前 を指定してください")
    if name != CD.ADMIN_NAME and not a.confirm:
        sys.exit("今川さん以外へ送るには --confirm が必要です。送っていません。")
    rows = CD.sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(name)}&select=line_user_id") or []
    if not rows:
        sys.exit(f"{name} のLINE登録が見つかりません")
    msgs = [{"type": "text", "text": open(f, encoding="utf-8").read().strip()[:4900]} for f in a.files]
    print(name, CD.line_push(rows[0]["line_user_id"], msgs))


if __name__ == "__main__":
    main()
