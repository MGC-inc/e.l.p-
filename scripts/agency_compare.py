#!/usr/bin/env python3
"""全代理店の比較表（今川さん指示 2026-12-30:「今後全社比較できるように集計」「ピタサチは催事アポを除いたアポからの商談数」）。

  python3 scripts/agency_compare.py                         # 直近3か月（今月を含む）
  python3 scripts/agency_compare.py --from 2026-10-01 --to 2026-12-31 --write   # 商談分析/代理店比較/ に保存

2つの見方を分けて出す（代理店によって持っているものが違うため）:
  A. クローザー側（商談を受ける側）… 商談DBに「クローザー」がいる代理店だけ。成約率・クーリングオフ率・客単価・クローザー1人の月純契約。
  B. アポインター側（アポを取る側）… アポを取っている全代理店。アポ/稼働日・商談化率（アポ→商談）・アポ起点の純契約率・アポ起点の取消率。

定義:
  商談 … 商談DBで結果が 契約／保留／失注／クーリングオフ／審査落ち のもの（AC・キャンセル・商談予定は除く）
  純契約 … 結果が「契約」のまま残っているもの。取消 … クーリングオフ＋審査落ち。クーリングオフ率 ＝ 取消 ÷（純契約＋取消）
  アポ … 実績DB（日報）のアポ数。商談化率 ＝ アポ起点の商談数 ÷ 日報アポ数
  ピタサチの催事アポ … アポインターが「催事」の商談（催事メンテ・催事追い焚き）は日報アポ数に入らないため、商談化率の分子から除く（別枠で件数だけ表示）
  代理店の所属 … 予算DBの代理店（無い人は ALIAS_MEMBER で補う）。クローザー側は商談DBの「代理店」列を優先
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import query_all  # noqa: E402

V = "2025-09-03"
DEAL_DS = "8958bbaf-2c24-4e94-97b2-4c801e60cb37"
PERF_DS = "f11afda4-a39d-4139-8e12-817d3f70267b"
BUDGET_DS = "b1809b1a-e82d-4032-ac86-a32d165d475d"
RES = ("契約", "保留", "失注", "クーリングオフ", "審査落ち")
CANCEL = ("クーリングオフ", "審査落ち")
ALIAS_AGENCY = {"NoMax株式会社": "NoMax", "株式会社meilo": "meilo", "株式会社未来VISION": "未来VISION", "未来VISION株式会社": "未来VISION",
                "チーム虎春": "チーム虎春", "虎春": "チーム虎春", "E.L.P": "自社E.L.P", "個人（業務委託）": "個人（業務委託）"}
ALIAS_MEMBER = {"鈴木": "ピタサチ", "下川": "wanny", "岩本": "TRYGROUP", "中井": "TRYGROUP", "松田": "TRYGROUP", "山下": "自社E.L.P"}   # 予算DBに行がない人
EVENT_APPOINTER = "催事"


def flat(r: dict) -> dict:
    o = {}
    for k, v in r["properties"].items():
        t = v["type"]
        if t == "title":
            o[k] = "".join(x["plain_text"] for x in v["title"])
        elif t == "rich_text":
            o[k] = "".join(x["plain_text"] for x in v["rich_text"])
        elif t == "number":
            o[k] = v["number"]
        elif t in ("select", "status"):
            o[k] = (v[t] or {}).get("name")
        elif t == "date":
            o[k] = (v["date"] or {}).get("start")
    return o


def norm_ag(a):
    return ALIAS_AGENCY.get(a, a) if a else None


def collect(frm: str, to: str):
    deals = [flat(r) for r in query_all(f"/data_sources/{DEAL_DS}/query", {"and": [{"property": "商談日時", "date": {"on_or_after": frm}}, {"property": "商談日時", "date": {"on_or_before": to}}]}, V)]
    perf = [flat(r) for r in query_all(f"/data_sources/{PERF_DS}/query", {"and": [{"property": "実績日", "date": {"on_or_after": frm}}, {"property": "実績日", "date": {"on_or_before": to}}]}, V)]
    budget = [flat(r) for r in query_all(f"/data_sources/{BUDGET_DS}/query", None, V)]
    return deals, perf, budget


def compute(deals, perf, budget):
    agmap = {}
    for r in sorted(budget, key=lambda r: r.get("年月（YYYY-MM）") or ""):
        if r.get("代理店") and r.get("メンバー"):
            agmap[r["メンバー"]] = norm_ag(r["代理店"])
    for k, v in ALIAS_MEMBER.items():
        agmap.setdefault(k, v)

    rows = [r for r in deals if r.get("結果") in RES]
    out = defaultdict(dict)

    # A. クローザー側
    cl = defaultdict(list)
    for r in rows:
        a = norm_ag(r.get("代理店")) or agmap.get(r.get("クローザー"))
        if a:
            cl[a].append(r)
    for a, rs in cl.items():
        net = [r for r in rs if r["結果"] == "契約"]
        can = [r for r in rs if r["結果"] in CANCEL]
        gross = len(net) + len(can)
        out[a]["closer"] = dict(
            n=len(rs), net=len(net), can=len(can), rate=len(net) / len(rs) if rs else None,
            co=len(can) / gross if gross else None,
            unit=sum(r.get("売上金額") or 0 for r in net) / 1e4 / len(net) if net else None,
            ncl=len({r.get("クローザー") for r in rs}),
        )

    # B. アポインター側
    apo = defaultdict(lambda: [0, 0, set()])   # アポ件数, アポのあった日数, 人
    for r in perf:
        n = r.get("アポ数") or 0
        a = agmap.get(r.get("メンバー"))
        if n > 0 and a:
            apo[a][0] += n; apo[a][1] += 1; apo[a][2].add(r["メンバー"])
    ap_deal = defaultdict(list)
    event = Counter()
    for r in rows:
        ap = r.get("アポインター")
        a = agmap.get(ap)
        if not a:
            continue
        if ap == EVENT_APPOINTER:
            event[a] += 1
            continue     # 催事アポは日報アポ数に入らないので、商談化率の分子から除く
        ap_deal[a].append(r)
    for a in set(apo) | set(ap_deal):
        rs = ap_deal.get(a, [])
        net = len([r for r in rs if r["結果"] == "契約"]); can = len([r for r in rs if r["結果"] in CANCEL])
        n_apo, days, ppl = apo[a][0], apo[a][1], apo[a][2]
        out[a]["appo"] = dict(
            apo=n_apo, days=days, ppl=len(ppl), per_day=n_apo / days if days else None,
            deals=len(rs), conv=(len(rs) / n_apo) if n_apo and len(rs) <= n_apo else None,   # 日報アポが商談より少ない（日報に書かれていない）代理店は出さない
            net_rate=(net / n_apo) if n_apo and len(rs) <= n_apo else None, can_rate=can / (net + can) if (net + can) else None,
            event=event.get(a, 0),
        )
    return out


def fmt(v, kind):
    if v is None:
        return "-"
    return {"pct": f"{v*100:.0f}%", "man": f"{v:.0f}万円", "f1": f"{v:.1f}", "int": f"{v:.0f}"}[kind]


def render(out, frm, to) -> str:
    ags = sorted(out, key=lambda a: -((out[a].get("appo") or {}).get("apo", 0) + (out[a].get("closer") or {}).get("n", 0)))
    L = [f"# 代理店比較（{frm}〜{to}）", "",
         "定義は scripts/agency_compare.py の冒頭。サンプルが少ない代理店は参考値（商談10件未満・アポ50件未満は※）。", "",
         "## A. クローザー側（商談を受ける側）", "",
         "| 代理店 | 商談(件) | 純契約(件) | 取消(件) | 成約率 | クーリングオフ率 | 客単価 | クローザー人数 | 1人の純契約(件/月) |", "|---|---|---|---|---|---|---|---|---|"]
    months = max(1, round((dt.date.fromisoformat(to) - dt.date.fromisoformat(frm)).days / 30.4))
    for a in ags:
        c = out[a].get("closer")
        if not c:
            continue
        mark = "※" if c["n"] < 10 else ""
        L.append(f"| {a}{mark} | {c['n']} | {c['net']} | {c['can']} | {fmt(c['rate'], 'pct')} | {fmt(c['co'], 'pct')} | {fmt(c['unit'], 'man')} | {c['ncl']} | {c['net']/months/c['ncl']:.1f} |")
    L += ["", "## B. アポインター側（アポを取る側）", "",
          "| 代理店 | アポ(件・日報) | アポ人数 | アポ/稼働日(件/日) | アポ起点の商談(件) | 商談化率 | アポ起点の純契約率 | アポ起点のクーリングオフ率 | 催事の商談(件・除外) |", "|---|---|---|---|---|---|---|---|---|"]
    for a in ags:
        p = out[a].get("appo")
        if not p:
            continue
        mark = "※" if p["apo"] < 50 else ""
        L.append(f"| {a}{mark} | {p['apo']} | {p['ppl']} | {fmt(p['per_day'], 'f1')} | {p['deals']} | {fmt(p['conv'], 'pct')} | {fmt(p['net_rate'], 'pct')} | {fmt(p['can_rate'], 'pct')} | {p['event'] or '-'} |")
    tot_apo = sum((out[a].get("appo") or {}).get("apo", 0) for a in out)
    tot_deal = sum((out[a].get("appo") or {}).get("deals", 0) for a in out)
    L += ["", f"全社（アポ側）：アポ {tot_apo}件 → 商談 {tot_deal}件（商談化率 {tot_deal/tot_apo*100:.1f}%）" if tot_apo else ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="")
    ap.add_argument("--to", default="")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    today = dt.date.today()
    to = a.to or today.isoformat()
    frm = a.frm or (today.replace(day=1) - dt.timedelta(days=62)).replace(day=1).isoformat()
    deals, perf, budget = collect(frm, to)
    text = render(compute(deals, perf, budget), frm, to)
    print(text)
    if a.write:
        d = os.path.join(HERE, "..", "商談分析", "代理店比較")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{frm[:7]}_{to[:7]}.md")
        open(path, "w", encoding="utf-8").write(text + "\n")
        print(f"\n保存: {os.path.relpath(path, os.path.join(HERE, '..'))}")


if __name__ == "__main__":
    main()
