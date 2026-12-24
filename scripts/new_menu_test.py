#!/usr/bin/env python3
"""新しいリッチメニュー（アポ登録・編集系のボタン＋残すボタン）を作り、今川さんだけにリンクする（テスト。2026-12-24 今川さん指示）。
他の人のメニューは変えない。元に戻すときは scripts/admin_richmenu.py を実行する（今川さんは管理者用メニューに戻る）。

使い方: python3 scripts/new_menu_test.py
"""
from __future__ import annotations

import deal_bot_richmenu as base

MENU_NAME = "営業分析BOT 新メニュー（今川テスト）"
IMG_PATH = "/tmp/deal_bot_richmenu_newtest.jpg"
# 今までのメニューと併用（2026-12-24 今川さん指示）。外したもの：今月の進み具合・困ったメモ（見返すも）・うまくいったトーク
CELLS = [("アポ登録", "アポ登録"), ("アポ案件\n編集", "アポ案件編集"), ("商談案件\n編集", "商談案件編集"), ("みんなの録音\nを聞く", "ベスト録音"),
         ("契約後の\n案件確認", "契約後の案件確認"), ("アフター\nフォロー確認", "アフターフォロー確認"), ("入金確認", "入金確認"), ("全員の数字", "全員の数字 日次")]


def main() -> None:
    env = base.load_env()
    token = env["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]
    base.make_grid_image(4, CELLS, IMG_PATH)
    for rm in base.api(token, "GET", "richmenu/list").get("richmenus", []):
        if rm.get("name") == MENU_NAME:
            base.api(token, "DELETE", f"richmenu/{rm['richMenuId']}")
    rid = base.register_menu(token, MENU_NAME, "メニュー", base.grid_areas(4, CELLS), IMG_PATH)
    users = base.sb_get(env, "closer_line_users?closer_name=eq.%E4%BB%8A%E5%B7%9D&select=line_user_id,closer_name")
    for u in users:
        base.api(token, "POST", f"user/{u['line_user_id']}/richmenu/{rid}")
        print(f"linked: {u['closer_name']}")


if __name__ == "__main__":
    main()
