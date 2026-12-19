#!/usr/bin/env python3
"""日次の録音分析（アポ録音＋商談録音）を、モデル（Claude）を使わずに行う。2026-12-08 今川さん指示（トークン削減）。

  python3 scripts/deal_batch.py           # 実行
  python3 scripts/deal_batch.py --dry-run # 対象だけ表示

A. scripts/apo_recording_analyze.py（アポ録音の分析・本人へのフィードバック）を実行する。
B. deal_recordings の status='ready' の商談録音を、deal_analysis.py（Gemini）で分析 → register_analysis.py でNotionに登録 →
   status='done' に更新 → 担当クローザーへ結果をLINE（1人1通）。失敗は今川さんへ知らせ、ready のまま残して次回やり直す。
スキル「商談録音分析」の手順1〜5・7の置き換え。ゴールマップの画像・失注理由の急増チェック（手順6のゴールマップ部分・8）は行わない。
環境変数: GEMINI_API_KEY, NOTION_TOKEN, ELP_SUPABASE_URL, ELP_SUPABASE_SERVICE_ROLE_KEY, DEAL_LINE_CHANNEL_ACCESS_TOKEN
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from hold_transition_retry import download, line_id, line_push, sb  # noqa: E402
from monthly_budget_floor import load_env  # noqa: E402


def run(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], capture_output=True, text=True, timeout=timeout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    load_env()

    if not a.dry_run:   # A. アポ録音
        res = run([os.path.join(HERE, "apo_recording_analyze.py")], 3000)
        print((res.stdout or "").strip() or "アポ録音: 対象なし", (res.stderr or "")[-300:] if res.returncode else "")

    rows = sb("GET", "deal_recordings?status=eq.ready&select=*&order=received_at.asc") or []
    if not rows:
        print("商談録音: 分析対象はありません。")
        return
    print(f"商談録音: {len(rows)}件")
    if a.dry_run:
        for r in rows:
            print(" -", r.get("customer_name"), r.get("closer_name"), r.get("result"))
        return
    if not os.environ.get("GEMINI_API_KEY"):
        sys.exit("GEMINI_API_KEY がありません（分析できません。ready のまま残します）")

    done: dict[str, list[str]] = {}
    failed: list[str] = []
    for r in rows:
        cust, closer = r.get("customer_name") or "", r.get("closer_name") or ""
        try:
            with tempfile.TemporaryDirectory() as td:
                audio = download(r["storage_path"], td)
                cmd = [os.path.join(HERE, "deal_analysis.py"), audio, "--closer", closer, "--customer", cust,
                       "--result", r.get("result") or "", "--date", (r.get("received_at") or "")[:10]]
                if r.get("appointer"):
                    cmd += ["--appointer", r["appointer"]]
                res = run(cmd, 3600)
                if res.returncode != 0 or not res.stdout.strip():
                    raise RuntimeError((res.stderr or "分析の出力が空")[-200:])
                out = os.path.join(td, "analysis.json")
                open(out, "w", encoding="utf-8").write(res.stdout.strip().splitlines()[-1])
                reg = run([os.path.join(HERE, "register_analysis.py"), out], 600)
                if reg.returncode != 0 or not reg.stdout.strip():
                    raise RuntimeError((reg.stderr or "Notion登録の出力が空")[-200:])
                url = reg.stdout.strip().splitlines()[-1]
            sb("PATCH", f"deal_recordings?id=eq.{r['id']}", {"status": "done", "notion_url": url})
            done.setdefault(r.get("line_user_id") or "", []).append(f"{cust}（{r.get('result') or ''}）{url}")
            print("登録:", cust, closer, url)
        except Exception as e:  # noqa: BLE001
            failed.append(f"{cust}（{closer}）: {e}")
            print("失敗:", cust, closer, e)

    for uid, items in done.items():
        if uid:
            print("クローザーへ:", line_push(uid, "商談の分析が完了しました。\n" + "\n".join(items)))
    admin = line_id("今川")
    if failed and admin:
        print("今川さんへ:", line_push(admin, "商談録音の分析に失敗した録音があります（ready のまま残し、次回やり直します）。\n" + "\n".join(failed)))
    print(f"完了 {sum(len(v) for v in done.values())}件 / 失敗 {len(failed)}件")


if __name__ == "__main__":
    main()
