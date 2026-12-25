#!/usr/bin/env python3
"""AZメンテナンスへの施工費の計算（2026-12-25 今川さん指示）。ハツリの有無と地域で、1件あたりの施工費（税抜）が変わる。

  関東          ：ハツリあり 80,000円 ／ ハツリなし 70,000円
  関西・東海    ：ハツリあり 70,000円 ／ ハツリなし 60,000円
  ※ エコキュート交換・ウォシュレット交換などの追加工事は、上の単価とは別に、案件の「施工費の内訳」に書いて足す

使い方:
  python3 scripts/az_cost.py report 2026-12          # 月ごとの請求の見込み（関東／関西・東海、税抜・消費税・税込）。ハツリ不明の案件も出す
  python3 scripts/az_cost.py apply                   # 完工したAZ案件のうち、ハツリが分かっていて施工費が空のものに、施工費を入れる
施工案件一覧の列：ハツリ（あり／なし／対象外／不明）・施工費（税抜）・施工金額（税込）・施工費の内訳。
"""
from __future__ import annotations

import sys
import datetime as dt
import os

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import accounting_notify as A  # noqa: E402

RATES = {("関東", True): 80_000, ("関東", False): 70_000, ("関西東海", True): 70_000, ("関西東海", False): 60_000}
TAX = 0.1


def group_of(region: str) -> str:
    return "関東" if region == "関東" else "関西東海"


def base_cost(region: str, hatsuri: str) -> int | None:
    """ハツリの有無から、基本の施工費（税抜）。あり・なし以外（不明・対象外）は None。"""
    if hatsuri not in ("あり", "なし"):
        return None
    return RATES[(group_of(region), hatsuri == "あり")]


def apply_one(page_id: str, region: str, hatsuri: str, extra: int = 0, memo: str = "") -> int | None:
    base = base_cost(region, hatsuri)
    if base is None:
        return None
    ex = base + extra
    props = {"ハツリ": {"select": {"name": hatsuri}}, "施工費（税抜）": {"number": ex},
             "施工金額（税込）": {"number": round(ex * (1 + TAX))},
             "施工費の内訳": {"rich_text": [{"type": "text", "text": {"content": f"{group_of(region)}・ハツリ{hatsuri} {base:,}円" + (f"＋{memo} {extra:,}円" if extra else "") + "（税抜）"}}]}}
    A.notion("PATCH", f"/pages/{page_id}", {"properties": props}, A.V)
    return ex


def month_rows(ym: str) -> list[dict]:
    rows = A.query_all(A.WORK_DS, {"filter": {"and": [{"property": "施工店", "select": {"equals": "AZ"}},
                                                      {"property": "進捗", "select": {"equals": "完工"}}]}})
    out = []
    for r in rows:
        deal = A.linked_deal(r)
        iso = A.done_iso(r, deal)
        if iso[:7] == ym:
            out.append({"row": r, "date": iso[:10], "name": A.txt(r, "案件"), "region": A.txt(r, "地域"), "hatsuri": A.txt(r, "ハツリ") or "不明",
                        "ex": A.num(r, "施工費（税抜）")})
    out.sort(key=lambda x: x["date"])
    return out


def report(ym: str) -> str:
    rows = month_rows(ym)
    lines = [f"【AZ施工費の見込み {ym}】"]
    for grp in ("関東", "関西東海"):
        items = [x for x in rows if group_of(x["region"]) == grp]
        known = [x for x in items if x["ex"]]
        unk = [x for x in items if not x["ex"]]
        sub = sum(int(x["ex"]) for x in known)
        lines.append(f"\n■ {grp}  {len(items)}件（確定{len(known)}件・ハツリ未確認{len(unk)}件）")
        for x in items:
            d = dt.date.fromisoformat(x["date"])
            lines.append(f"　{d.month}/{d.day} {x['name']}｜ハツリ{x['hatsuri']}｜" + (f"{int(x['ex']):,}円" if x["ex"] else "未確定"))
        lines.append(f"　小計（税抜）{sub:,}円／消費税{round(sub * TAX):,}円／税込{round(sub * (1 + TAX)):,}円")
    return "\n".join(lines)


def main() -> None:
    A.load_env()
    if len(sys.argv) >= 3 and sys.argv[1] == "report":
        print(report(sys.argv[2]))
    elif len(sys.argv) >= 2 and sys.argv[1] == "apply":
        rows = A.query_all(A.WORK_DS, {"filter": {"and": [{"property": "施工店", "select": {"equals": "AZ"}}, {"property": "進捗", "select": {"equals": "完工"}}]}})
        n = 0
        for r in rows:
            h = A.txt(r, "ハツリ")
            if h in ("あり", "なし") and not A.num(r, "施工費（税抜）"):
                if apply_one(r["id"], A.txt(r, "地域"), h):
                    n += 1
        print(f"施工費を入れた: {n}件")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
