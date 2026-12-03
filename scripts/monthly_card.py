#!/usr/bin/env python3
"""月次カード（個人予算＋月のKPIの現在地）を作って、LINEで配信する。2026-12-03 今川さん指示。

■ねらい
  会社の月の予算と、個人の予算・KPIを「日々必達」するものとして伝える。現在地を何％達成かで見せ、
  左から右のゴールへ人のマスコットが進む絵で、ゴールへ向かう意識を促す。

■カードに入れるもの
  ・会社の月の全体予算と、チームの現在地（％）
  ・あなたの月の予算（個人予算）と、実質売上の現在地（％）＝マスコットがゴールへ進む
  ・月のKPI（クローザーは契約件数、アポインターはアポ数）の目標と現在地（％）
  ・日々必達の呼びかけ（月の目標は毎日の積み上げで必ず達成する）

■配信
  LINEのFlexメッセージ1通（上にカード画像、下に月次資料PDFのボタン）。1人1通。
  --test で、今川さん1人分のカードを今川さんにだけ送る（テスト）。

使い方:
  python3 scripts/monthly_card.py --plan plan.json --out /tmp/mc --dry-run [--only 今川]
  python3 scripts/monthly_card.py --plan plan.json --test            # 今川さんの分を今川さんだけに送る
  python3 scripts/monthly_card.py --plan plan.json --pdf <PDFのURL>  # 全員に送る（--dry-runで宛先確認）
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import daily_mission as DM  # noqa: E402
import monthly_plan as MP  # noqa: E402
from monthly_budget_floor import JST, PERFORMANCE_DB, NOTION_VERSION_V2, load_env, prop_text, query_all  # noqa: E402

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.patheffects as pe  # noqa: E402
from matplotlib.patches import Circle, FancyBboxPatch, Polygon  # noqa: E402
from matplotlib.text import Text  # noqa: E402

plt.rcParams["font.family"] = "IPAGothic"
NAVY, BLUE, GOLD, INK, SUB = DM.NAVY, DM.BLUE, DM.GOLD, DM.INK, DM.SUB
GREEN, RED, AMBER = DM.GREEN, DM.RED, DM.AMBER
FOLDER = "monthly-card"
NO_CARD = {"藤江", "野間", "催事", "今川_test"}   # 配信しない枠・人（藤江は催事・野間は非稼働）
LAUNCH_NOTE = "月の予算とKPIは、毎日の積み上げで必ず達成する数字です。"


def man(v: float) -> str:
    return f"{v:,.0f}万" if abs(v - round(v)) < 0.05 else f"{v:,.1f}万"


def month_actuals(month: str, upto: dt.date) -> dict[str, dict]:
    first = dt.date.fromisoformat(month + "-01")
    rows = query_all(f"/data_sources/{PERFORMANCE_DB}/query",
                     {"and": [{"property": "実績日", "date": {"on_or_after": first.isoformat()}},
                              {"property": "実績日", "date": {"on_or_before": upto.isoformat()}}]}, NOTION_VERSION_V2)
    out: dict[str, dict] = {}
    for r in rows:
        n = prop_text(r, "メンバー")
        a = out.setdefault(n, {"sales": 0.0, "contract": 0.0, "apo": 0.0})
        a["sales"] += MP.num(r, "実質売上（万円）")
        a["contract"] += MP.num(r, "契約")
        a["apo"] += MP.num(r, "アポ数")
    return out


def draw_mascot(ax, x: float, y: float, s: float = 1.0) -> None:
    """走っている人のマスコット（左から右へ進む）。x,yは足元の中心。"""
    c = NAVY
    ax.add_patch(Circle((x + 0.6 * s, y + 9.2 * s), 2.3 * s, fc="#FFD9B3", ec=c, lw=2.2, zorder=6))        # 頭
    ax.add_patch(Polygon([(x - 1.8 * s, y + 10.0 * s), (x + 3.0 * s, y + 10.4 * s), (x + 3.0 * s, y + 11.4 * s),
                          (x - 1.0 * s, y + 11.3 * s)], fc=GOLD, ec=c, lw=1.6, zorder=7))                    # ハチマキ
    ax.plot([x - 2.6 * s, x - 4.8 * s], [y + 10.6 * s, y + 9.6 * s], color=GOLD, lw=3, zorder=5)            # ハチマキの尾
    ax.plot([x + 1.2 * s, x - 0.2 * s], [y + 6.9 * s, y + 3.6 * s], color=c, lw=5, solid_capstyle="round", zorder=5)   # 体
    ax.plot([x + 1.0 * s, x + 3.6 * s, x + 4.6 * s], [y + 6.2 * s, y + 5.0 * s, y + 6.4 * s], color=c, lw=3.5, solid_capstyle="round", zorder=5)  # 前の腕
    ax.plot([x + 1.0 * s, x - 1.8 * s, x - 3.0 * s], [y + 6.2 * s, y + 5.0 * s, y + 6.6 * s], color=c, lw=3.5, solid_capstyle="round", zorder=5)  # 後ろの腕
    ax.plot([x - 0.2 * s, x + 2.6 * s, x + 3.6 * s], [y + 3.6 * s, y + 2.2 * s, y + 0.2 * s], color=c, lw=4, solid_capstyle="round", zorder=5)    # 前の脚
    ax.plot([x - 0.2 * s, x - 2.6 * s, x - 4.2 * s], [y + 3.6 * s, y + 2.0 * s, y + 0.4 * s], color=c, lw=4, solid_capstyle="round", zorder=5)    # 後ろの脚


def draw_goal(ax, x: float, y: float) -> None:
    ax.plot([x, x], [y, y + 11], color=INK, lw=3, zorder=4)
    ax.add_patch(Polygon([(x, y + 11), (x + 7, y + 8.8), (x, y + 6.6)], fc=RED, ec=INK, lw=1.5, zorder=4))


def render(name: str, m: dict, act: dict, team: dict, total: float, month: str, today: dt.date, path: str) -> None:
    H = 96
    fig = plt.figure(figsize=(10.4, H * 0.104), dpi=100, facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 100); ax.set_ylim(0, H); ax.axis("off")

    def box(x, y, w, h, fc, r=1.6):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", fc=fc, ec="none"))

    mon = int(month[5:])
    budget = m["budget"]
    pct = act["sales"] / budget if budget else 0.0
    is_closer = m["is_closer"]
    kpi_name, kpi_goal, kpi_now = ("契約", m["targets"].get("契約数", 1), act["contract"]) if is_closer else \
                                  ("アポ", m["targets"].get("アポ数", 0), act["apo"])
    kpi_pct = kpi_now / kpi_goal if kpi_goal else 0.0

    # ヘッダー
    box(0, H - 15, 100, 15, NAVY, r=0)
    ax.text(5, H - 5.5, f"{name}さん", color="white", fontsize=30, fontweight="bold", va="center")
    ax.text(95, H - 5.5, f"{mon}月の目標　{today.month}/{today.day}時点", color="#C9D6E8", fontsize=19, ha="right", va="center")
    ax.text(5, H - 11.4, f"{mon}月 全社予算 {man(total)}円", color=GOLD, fontsize=21, fontweight="bold", va="center")

    # 個人予算
    y = H - 18.5
    ax.text(5, y - 3, f"あなたの{mon}月の予算", color=SUB, fontsize=17, va="center")
    ax.text(5, y - 9.5, man(budget), color=NAVY, fontsize=44, fontweight="bold", va="center")
    ax.text(95, y - 7.2, f"現在地 {man(act['sales'])}", color=INK, fontsize=20, ha="right", va="center")
    ax.text(95, y - 11.6, f"{pct * 100:.0f}% 達成", color=GREEN if pct >= 1 else (AMBER if pct > 0 else RED),
            fontsize=24, fontweight="bold", ha="right", va="center")

    # 進みバー＋マスコット（左→右のゴールへ）
    by, bh = y - 31, 5.5
    x0, x1 = 6, 88
    box(x0, by, x1 - x0, bh, "#E6EAF0", r=2.4)
    fx = x0 + (x1 - x0) * min(1.0, pct)
    if pct > 0:
        box(x0, by, max(fx - x0, 2.6), bh, GREEN if pct >= 1 else BLUE, r=2.4)
    draw_goal(ax, x1 + 1.5, by - 0.5)
    ax.text(x1 + 4.2, by + 14.3, "GOAL", color=RED, fontsize=15, fontweight="bold", ha="center", va="center")
    draw_mascot(ax, min(max(fx, x0 + 6), x1 - 1), by + bh + 0.6, 1.0)
    ax.text(x0, by - 3.2, "スタート", color=SUB, fontsize=12, va="center")
    ax.text(x1, by - 3.2, f"予算 {man(budget)}", color=SUB, fontsize=12, ha="right", va="center")

    # 月のKPI
    ky = by - 15
    ax.text(5, ky + 5.5, f"月のKPI：{kpi_name} {kpi_goal:.0f}件", color=NAVY, fontsize=22, fontweight="bold", va="center")
    ax.text(95, ky + 5.5, f"現在 {kpi_now:.0f}件（{kpi_pct * 100:.0f}%）", color=INK, fontsize=20, ha="right", va="center")
    box(5, ky - 1.5, 90, 3.6, "#E6EAF0", r=1.4)
    if kpi_pct > 0:
        box(5, ky - 1.5, max(90 * min(1, kpi_pct), 1.8), 3.6, GREEN if kpi_pct >= 1 else GOLD, r=1.4)

    # チーム
    ty = ky - 8.5
    tp = team["sales"] / total if total else 0
    ax.text(5, ty, f"チーム全体 {man(team['sales'])} ／ {man(total)}（{tp * 100:.0f}%）", color=SUB, fontsize=16, va="center")

    # 必達メッセージ
    box(3, 3, 94, 14.5, NAVY, r=2)
    ax.text(50, 12.2, "個人予算・月のKPIは「日々必達」", color="white", fontsize=22, fontweight="bold", ha="center", va="center")
    ax.text(50, 7, "毎日の積み上げで、必ずゴールへ。今日の1件が、現在地を進める。", color="#C9D6E8", fontsize=15, ha="center", va="center")

    for t in fig.findobj(Text):
        if t.get_fontweight() in ("bold", 700) and t.get_text():
            t.set_path_effects([pe.withStroke(linewidth=t.get_fontsize() / 22, foreground=t.get_color())])
    fig.savefig(path, format="png", dpi=100, facecolor="white")
    plt.close(fig)


def flex(name: str, url: str, pdf_url: str | None, pct: float, budget: float, month: str) -> dict:
    mon = int(month[5:])
    body = [{"type": "text", "wrap": True, "size": "sm", "color": "#1F3A5F", "weight": "bold",
             "text": f"{mon}月のあなたの予算は{man(budget)}。個人予算とKPIは、毎日の積み上げで必ず達成しよう。"}]
    footer = []
    if pdf_url:
        footer.append({"type": "button", "style": "primary", "color": "#1F3A5F",
                       "action": {"type": "uri", "label": f"{mon}月の月次資料（PDF）を開く", "uri": pdf_url}})
    bubble = {"type": "bubble", "size": "giga",
              "hero": {"type": "image", "url": url, "size": "full", "aspectMode": "fit", "aspectRatio": "1040:998"},
              "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body}}
    if footer:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": footer}
    return {"type": "flex", "altText": f"【{mon}月の目標】{name}さんの予算{man(budget)}・現在地{pct * 100:.0f}%", "contents": bubble}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--out", default="/tmp/monthly_card")
    ap.add_argument("--month", default="2026-12", help="--plan supabase のときの月")
    ap.add_argument("--only", default="")
    ap.add_argument("--pdf", default="", help="月次資料PDFのURL（ボタンにする）")
    ap.add_argument("--test", action="store_true", help="今川さんの分を今川さんだけに送る")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    load_env()
    if args.plan == "supabase":   # monthly_plan.py --publish が置いた計画（非公開バケット）を読む
        import urllib.request
        u = os.environ["ELP_SUPABASE_URL"].rstrip("/") + f"/storage/v1/object/deal-recordings/plans/{args.month}.json"
        k = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
        plan = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"apikey": k, "Authorization": f"Bearer {k}"}), timeout=30))
    else:
        plan = json.load(open(args.plan, encoding="utf-8"))
    month, total = plan["month"], float(plan["total"])
    today = dt.datetime.now(JST).date()
    acts = month_actuals(month, today)
    team = {"sales": sum(a["sales"] for a in acts.values())}
    users = {u["closer_name"]: u["line_user_id"] for u in DM.sb_get(
        "closer_line_users?select=closer_name,line_user_id,role&role=in.(closer,appointer)") if u.get("closer_name")}
    os.makedirs(args.out, exist_ok=True)
    members = {m["name"]: m for m in plan["members"]}
    names = [args.only] if args.only else (["今川"] if args.test else sorted(n for n in members if n not in NO_CARD))
    sent = []
    for n in names:
        m = members.get(n)
        if not m:
            print("プランにいません:", n); continue
        act = acts.get(n, {"sales": 0.0, "contract": 0.0, "apo": 0.0})
        path = os.path.join(args.out, f"{n}.png")
        render(n, m, act, team, total, month, today, path)
        to = users.get(n)
        if args.dry_run or not to:
            print(("DRY " if args.dry_run else "宛先なし ") + n, path); continue
        url = DM.supabase_upload(path, f"{FOLDER}/{month}/{os.urandom(9).hex()}.png")
        res = DM.line_push(to, [flex(n, url, args.pdf or None, act["sales"] / m["budget"] if m["budget"] else 0, m["budget"], month)])
        print(n, res); sent.append(n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
