#!/usr/bin/env python3
"""商談DBの「再訪予定」（書かれたままの文）から、再訪予定日・ハウクリ実施日・後追い履歴を埋める（既存分のバックフィル）。
  python3 scripts/revisit_backfill.py          # 確認だけ
  python3 scripts/revisit_backfill.py --apply  # 反映
"""
import datetime as dt
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monthly_budget_floor import notion, prop_text, query_all
import deal_reflect as R

apply = "--apply" in sys.argv
rows = query_all(f"/data_sources/{R.DEAL_DS}/query", {"property": "再訪予定", "rich_text": {"is_not_empty": True}}, R.V)
n = 0
for r in rows:
    txt = prop_text(r, "再訪予定")
    dd = ((r["properties"].get("商談日時") or {}).get("date") or {}).get("start", "")[:10]
    if not txt or not dd:
        continue
    base = dt.date.fromisoformat(dd)
    props = R.revisit_props(r["properties"], txt, base, prop_text(r, "後追い履歴"))
    name = prop_text(r, "お客様名")
    if not props:
        print(f"読めない: {name} {dd} 「{txt}」")
        continue
    n += 1
    print(f"{'反映' if apply else '予定'}: {name} {dd} 「{txt}」→ {props['再訪予定日']['date']['start']}")
    if apply:
        notion("PATCH", f"/pages/{r['id']}", {"properties": props}, R.V)
print(f"{n}件")
