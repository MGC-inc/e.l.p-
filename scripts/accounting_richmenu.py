#!/usr/bin/env python3
"""経理（role=accounting。臼井さん）専用のリッチメニュー（2ボタン）を作り、経理の人だけにリンクする（2026-12-25 今川さん指示）。
  ・案件管理ビュー … Notionの「💴 経理用 案件管理」ビューを開く（Notionには招待制。公開リンクにはしない）
  ・工事予定案件一覧 … 今日以降に工事が入っている案件をテキストで返す（webhook.py の handle_accounting）
他のメニューは変えない。使い方: python3 scripts/accounting_richmenu.py
"""
from __future__ import annotations

import deal_bot_richmenu as base

MENU_NAME = "営業分析BOT 経理用"
IMG_PATH = "/tmp/deal_bot_richmenu_accounting.jpg"
VIEW_URL = "https://app.notion.com/p/1a7095ef589d460ba27657614691698f?v=441da09499998193a3d5000c095f99ef"
CELLS = [("案件管理\nビュー", "案件管理ビュー"), ("工事予定\n案件一覧", "工事予定案件一覧")]


def main() -> None:
    env = base.load_env()
    token = env["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]
    base.make_grid_image(2, CELLS, IMG_PATH)
    for rm in base.api(token, "GET", "richmenu/list").get("richmenus", []):
        if rm.get("name") == MENU_NAME:
            base.api(token, "DELETE", f"richmenu/{rm['richMenuId']}")
    areas = base.grid_areas(2, CELLS)
    areas[0]["action"] = {"type": "uri", "label": "案件管理ビュー", "uri": VIEW_URL}
    rid = base.register_menu(token, MENU_NAME, "メニュー", areas, IMG_PATH)
    for u in base.sb_get(env, "closer_line_users?role=eq.accounting&select=line_user_id,closer_name"):
        base.api(token, "POST", f"user/{u['line_user_id']}/richmenu/{rid}")
        print(f"linked: {u['closer_name']}")


if __name__ == "__main__":
    main()
