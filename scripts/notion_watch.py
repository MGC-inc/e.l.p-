#!/usr/bin/env python3
"""Notion「DB 商談分析＆アポ分析」の日次の検知を、モデル（Claude／Notion MCP）を使わずに行う。2026-12-08 今川さん指示（トークン削減）。

  python3 scripts/notion_watch.py cooling_off          # クーリングオフ検知（商談分析運用.md 6-4）
  python3 scripts/notion_watch.py hold_transition      # 保留→契約／失注の検知（同 6-5）
  どちらも --dry-run で、送信・書き込みをせず対象だけ表示する。

・Notion REST（NOTION_TOKEN）で行を探し、録音があって GEMINI_API_KEY があれば原因・要因の分析をページ末尾に追記する。
・録音が無い／キーが無いときは、分析なしで検知の通知だけ送る（保留転換は経過日数だけ書き、録音待ちに登録する）。
・LINE通知は今川さんだけ（保留転換で録音分析ができたときは担当クローザーにも）。送信が成功した行だけ「通知済み」にする。
環境変数: NOTION_TOKEN, ELP_SUPABASE_URL, ELP_SUPABASE_SERVICE_ROLE_KEY, DEAL_LINE_CHANNEL_ACCESS_TOKEN, （任意）GEMINI_API_KEY
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from hold_transition_retry import KIND, download, find_recording, line_id, line_push, page_id_of, sb  # noqa: E402
from monthly_budget_floor import load_env, notion, prop_num, prop_text, query_all  # noqa: E402
from register_analysis import DEAL_DS, V, blocks_of  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

RESULT_DB = "f11afda4-a39d-4139-8e12-817d3f70267b"   # 📉 営業部 実績DB
JST = ZoneInfo("Asia/Tokyo")


def page_date(p: dict, name: str) -> str:
    d = ((p["properties"].get(name) or {}).get("date") or {}).get("start") or ""
    return d[:10]


def checkbox_on(page_id: str, name: str) -> None:
    notion("PATCH", f"/pages/{page_id}", {"properties": {name: {"checkbox": True}}}, V)


def append(page_id: str, body: str) -> None:
    blocks = blocks_of(body)
    for i in range(0, len(blocks), 90):
        notion("PATCH", f"/blocks/{page_id}/children", {"children": blocks[i:i + 90]}, "2022-06-28")


def analyze(script: str, rec: dict, extra: list[str]) -> str | None:
    """録音を取り出して Gemini 分析スクリプトを実行する。失敗・キー無しなら None。"""
    if not os.environ.get("GEMINI_API_KEY"):
        print("  GEMINI_API_KEY が無いため、分析は行いません")
        return None
    with tempfile.TemporaryDirectory() as td:
        audio = download(rec["storage_path"], td)
        res = subprocess.run([sys.executable, os.path.join(HERE, script), audio, *extra], capture_output=True, text=True, timeout=1500)
    if res.returncode != 0 or not res.stdout.strip():
        print("  分析に失敗:", (res.stderr or "")[-200:])
        return None
    return res.stdout.strip()


def cooling_off(dry: bool) -> None:
    rows = query_all(f"/data_sources/{DEAL_DS}/query", {"and": [
        {"property": "結果", "status": {"equals": "クーリングオフ"}},
        {"property": "クーリングオフ通知済み", "checkbox": {"equals": False}}]}, V)
    if not rows:
        print("クーリングオフの未通知はありません。")
        return
    lines = []
    for p in rows:
        name, closer, day = prop_text(p, "お客様名"), prop_text(p, "クローザー"), page_date(p, "商談日時")
        print(f"対象: {name}（{closer} {day}）")
        line = f"{name}（クローザー: {closer}、{day}）"
        rec = find_recording(name, closer)
        if rec and not dry:
            text = analyze("cooling_off_analysis.py", rec, ["--closer", closer, "--customer", name])
            if text:
                append(p["id"], "---\n\n■クーリングオフ原因分析（自動生成）\n\n" + text)
                line += "\n原因分析をNotionページに追記しました。"
        lines.append((p["id"], line))
    if dry:
        return
    admin = line_id("今川")
    if not admin:
        print("今川さんのLINE IDが見つかりません。")
        return
    msg = "⚠ クーリングオフが発生しました\n" + "\n".join(l for _, l in lines) + "\n次回の分析実行時に優先的に処理してください。"
    st = line_push(admin, msg)
    print("今川さんへ:", st)
    if st == 200:
        for pid, _ in lines:
            checkbox_on(pid, "クーリングオフ通知済み")


def switch_date(closer: str, final: str, since: str) -> tuple[str, bool]:
    """結果が切り替わったと推測される日を実績DBから求める。無ければ None 相当（空文字）を返す。"""
    col = "契約" if final == "契約" else "失注"
    rows = query_all(f"/data_sources/{RESULT_DB}/query", {"and": [
        {"property": "実績日", "date": {"on_or_after": since}},
        {"property": col, "number": {"greater_than_or_equal_to": 1}}]}, V)
    days = sorted(page_date(r, "実績日") for r in rows if prop_text(r, "メンバー") == closer)
    return (days[0], False) if days else ("", True)


def hold_transition(dry: bool) -> None:
    rows = query_all(f"/data_sources/{DEAL_DS}/query", {"and": [
        {"property": "初回登録時_保留", "checkbox": {"equals": True}},
        {"property": "結果", "status": {"does_not_equal": "保留"}},
        {"property": "保留転換分析済み", "checkbox": {"equals": False}}]}, V)
    rows = [p for p in rows if prop_text(p, "結果") in ("契約", "失注")]
    if not rows:
        print("保留転換の未通知はありません。")
        return
    admin = line_id("今川")
    notes = []
    for p in rows:
        name, closer, final = prop_text(p, "お客様名"), prop_text(p, "クローザー"), prop_text(p, "結果")
        pend = page_date(p, "商談日時")
        sw, approx = switch_date(closer, final, pend)
        if approx:
            sw = (p.get("last_edited_time") or "")[:10]
        days = (dt.date.fromisoformat(sw) - dt.date.fromisoformat(pend)).days if sw and pend else None
        print(f"対象: {name}（{closer}）保留→{final} 保留日 {pend} 転換日 {sw}{'（概算）' if approx else ''} {days}日")
        url, pid = p.get("url", ""), p["id"]
        rec = find_recording(name, closer)
        analyzed = False
        if dry:
            continue
        if rec:
            text = analyze("pending_transition_analysis.py", rec, [
                "--closer", closer, "--customer", name, "--final-result", final, "--pending-date", pend, "--transition-date", sw])
            if text is None:
                print("  → 分析できなかったため、今回は見送り（次回やり直し）")
                continue
            append(pid, "---\n\n■保留転換分析（自動生成）\n\n" + text)
            analyzed = True
        else:
            body = (f"## ■0. 保留→{final}の経緯\n- 保留となった商談日: {pend}\n"
                    f"- {final}が確定した日（{'Notion更新日時ベース' if approx else '実績DB日次報告ベース'}）: {sw}\n- 経過日数: 約{days}日\n\n"
                    "（元の商談録音が見つからなかったため、要因分析は実施できませんでした）")
            append(pid, "---\n\n■保留転換分析（自動生成）\n\n" + body)
            sb("POST", "deal_recordings", {"line_user_id": admin or "hold_wait", "storage_path": KIND, "status": KIND,
                                           "customer_name": __import__("json").dumps({
                                               "customer": name, "closer": closer, "final": final, "pending_date": pend,
                                               "transition_date": sw, "url": url}, ensure_ascii=False)})
        t = f"{name}が保留→{final}になりました（保留から約{days}日、クローザー: {closer}）。"
        t += "要因分析をNotionページに追記しました。" if analyzed else "（元の商談録音が見つからず要因分析は未実施。経過日数のみ記録済み。録音が届いたら自動で分析します）"
        if approx:
            t += "（経過日数は実績DB未反映のため概算です）"
        if analyzed:
            mine = line_id(closer)
            if mine:
                print("  クローザーへ:", line_push(mine, f"{name}の商談が保留→{final}になったため、商談を分析し直しました。\n{url}"))
        notes.append((pid, t))
    if dry or not notes:
        return
    st = line_push(admin, "\n\n".join(t for _, t in notes)) if admin else "今川さんのLINE IDなし"
    print("今川さんへ:", st)
    if st == 200:
        for pid, _ in notes:
            checkbox_on(pid, "保留転換分析済み")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("job", choices=["cooling_off", "hold_transition"])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    load_env()
    print("GEMINI_API_KEY:", "あり" if os.environ.get("GEMINI_API_KEY") else "なし")
    {"cooling_off": cooling_off, "hold_transition": hold_transition}[a.job](a.dry_run)
    if a.job == "hold_transition" and not a.dry_run:   # 録音待ちに、録音が届いていれば分析する
        subprocess.run([sys.executable, os.path.join(HERE, "hold_transition_retry.py")], check=False)


if __name__ == "__main__":
    main()
