#!/usr/bin/env python3
"""月次カード（個人予算・月のKPIの現在地・今日やるべき数字）を作って、LINEで配信する。2026-12-03 今川さん指示。

■ねらい
  会社の月の予算と、個人の予算・KPIを「日々必達」するものとして伝える。現在地を何％達成かで見せ、
  訪問販売で歩いて訪問している小さなマスコットが、左のスタートから右のゴールへ進む絵で、ゴールへ向かう意識を促す。
  あわせて、本人の達成率から逆算した「今日やるべき数字」（訪問・アポ・商談・契約）と、
  本人がLINEで送った反省文（📚学び・共有ログ）から、先日の反省点・最優先課題・今日やるべきアクションを出す。
  今週のアクションプラン（宣言）が未登録なら、ボタンからその場で登録に進める。

■配信
  LINEのFlexメッセージ1通（上にカード画像、下に文章とボタン）。1人1通。
  --test で、今川さん1人分のカードを今川さんにだけ送る（テスト）。

使い方:
  python3 scripts/monthly_card.py --plan supabase --out /tmp/mc --dry-run [--only 今川]
  python3 scripts/monthly_card.py --plan supabase --test --pdf <PDFのURL>   # 今川さんの分を今川さんだけに送る
  python3 scripts/monthly_card.py --plan supabase --pdf <PDFのURL>           # 全員に送る（--dry-runで宛先確認）
"""
from __future__ import annotations

import argparse
import calendar
import collections
import datetime as dt
import json
import math
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import daily_mission as DM  # noqa: E402
import monthly_plan as MP  # noqa: E402
from monthly_budget_floor import JST, PERFORMANCE_DB, NOTION_VERSION_V1, NOTION_VERSION_V2, load_env, prop_text, query_all  # noqa: E402

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.patheffects as pe  # noqa: E402
from matplotlib.patches import Arc, Circle, FancyBboxPatch, Polygon, Rectangle, Wedge  # noqa: E402
from matplotlib.text import Text  # noqa: E402

plt.rcParams["font.family"] = "IPAGothic"
NAVY, BLUE, GOLD, INK, SUB = DM.NAVY, DM.BLUE, DM.GOLD, DM.INK, DM.SUB
GREEN, RED, AMBER = DM.GREEN, DM.RED, DM.AMBER
FOLDER = "monthly-card"
NO_CARD = {"藤江", "野間", "催事"}   # 配信しない枠・人
LEARN_DB = "1390f330-7195-4624-a22f-a2af7361e179"   # 📚 学び・共有ログDB（line-webhook/api/webhook.py の LEARN_DB と同じ）
AP_VIEW = "今週のアクションプランを見る"           # webhook.py の AP_VIEW_TEXT と同じ文言
HW_BUTTON = "宣言を登録する"
DEFAULT_RATES = {"対面率": 0.33, "対話率": 0.58, "アポ率": 0.29, "商談→契約率": 0.35}


def man(v: float) -> str:
    return f"{v:,.0f}万" if abs(v - round(v)) < 0.05 else f"{v:,.1f}万"


# ------------------------------------------------------------------ 実績・逆算
def month_actuals(month: str, upto: dt.date) -> dict[str, dict]:
    first = dt.date.fromisoformat(month + "-01")
    rows = query_all(f"/data_sources/{PERFORMANCE_DB}/query",
                     {"and": [{"property": "実績日", "date": {"on_or_after": first.isoformat()}},
                              {"property": "実績日", "date": {"on_or_before": upto.isoformat()}}]}, NOTION_VERSION_V2)
    out: dict[str, dict] = {}
    for r in rows:
        n = prop_text(r, "メンバー")
        a = out.setdefault(n, collections.defaultdict(float))
        for k, f in (("sales", "実質売上（万円）"), ("contract", "契約"), ("apo", "アポ数"),
                     ("visit", "訪問数"), ("deal", "有効商談数")):
            a[k] += MP.num(r, f)
    return out


def days_left(m: dict, month: str, today: dt.date) -> int:
    """今日を含めて月末までの、その人の稼働見込み日数（会社の暦×本人の出勤率）。"""
    first = dt.date.fromisoformat(month + "-01")
    last = dt.date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    total = MP.company_days(first, last)
    left = MP.company_days(today, last)
    tot_n, left_n = total["heavy"] + total["light"], left["heavy"] + left["light"]
    if m["days"]["total"] and tot_n:
        return max(1, round(m["days"]["total"] * left_n / tot_n))
    return max(1, left_n)


def today_numbers(m: dict, act: dict, plan: dict, month: str, today: dt.date) -> list[tuple[str, int, str]]:
    """本人の達成率から逆算した、今日やるべき数字。[(名前, 件数, 補足)]"""
    n_days = days_left(m, month, today)
    bench = plan.get("benchmarks") or {}
    rates = {k: (m["rates"].get(k) or bench.get(k) or DEFAULT_RATES.get(k)) for k in ("対面率", "対話率", "アポ率", "商談→契約率")}
    tg = m["targets"]
    out: list[tuple[str, int, str]] = []

    def per_day(goal: float, done: float) -> int:
        rem = max(0.0, goal - done)
        return int(math.ceil(rem / n_days - 1e-9)) if rem > 0 else 0

    if m["is_closer"]:
        c_goal = tg.get("契約数", 1)
        rem_c = max(0.0, c_goal - act["contract"])
        deals = int(math.ceil(rem_c / (rates["商談→契約率"] or 0.35) / n_days - 1e-9)) if rem_c > 0 else 0
        out.append(("商談", deals, f"契約{c_goal:.0f}件まであと{rem_c:.0f}件"))
        apo = per_day(tg.get("アポ数", 0), act["apo"])
        if tg.get("アポ数", 0):
            out.append(("アポ", apo, f"月のアポ{tg['アポ数']:.0f}件まであと{max(0, tg['アポ数'] - act['apo']):.0f}件"))
        vis = per_day(tg.get("訪問数", 0), act["visit"])
        if tg.get("訪問数", 0) >= 20:
            out.append(("訪問", vis, f"月の訪問{tg['訪問数']:.0f}件まであと{max(0, tg['訪問数'] - act['visit']):.0f}件"))
    else:
        a_goal = tg.get("アポ数", 0)
        apo = per_day(a_goal, act["apo"])
        conv = (rates["対面率"] or 0.33) * (rates["対話率"] or 0.58) * (rates["アポ率"] or 0.29)
        vis = int(math.ceil(apo / conv)) if apo > 0 and conv > 0 else per_day(tg.get("訪問数", 0), act["visit"])
        out.append(("訪問", vis, f"アポ1件に約{1 / conv:.0f}軒の訪問"))
        out.append(("アポ", apo, f"月のアポ{a_goal:.0f}件まであと{max(0, a_goal - act['apo']):.0f}件"))
    return out


# ------------------------------------------------------------------ 本人の反省文（📚学び・共有ログ）
def _notion(path: str, body: dict) -> dict:
    req = urllib.request.Request("https://api.notion.com/v1" + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                                          "Notion-Version": NOTION_VERSION_V1, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def reflections(name: str, today: dt.date, days: int = 14) -> dict:
    """本人の報告から、課題・反省(②)／次にやること(⑨)／気づき(⑩)を拾う。新しい順。"""
    since = (today - dt.timedelta(days=days)).isoformat()
    rows = []
    try:
        res = _notion(f"/databases/{LEARN_DB}/query", {"filter": {"and": [
            {"property": "報告者", "select": {"equals": name}}, {"property": "報告日", "date": {"on_or_after": since}}]},
            "sorts": [{"property": "報告日", "direction": "descending"}], "page_size": 100})
        rows = res.get("results", [])
    except Exception as e:  # noqa: BLE001
        print("学びDBの取得に失敗:", e)
    issues, actions, tags = [], [], collections.Counter()
    for p in rows:
        pr = p["properties"]
        title = "".join(t.get("plain_text", "") for t in (pr.get("学び（一文要約）") or {}).get("title", [])).lstrip("🚨 ").strip()
        day = ((pr.get("報告日") or {}).get("date") or {}).get("start", "")[:10]
        types = [x["name"] for x in (pr.get("共有タイプ") or {}).get("multi_select", [])]
        tg = [x["name"] for x in (pr.get("タグ") or {}).get("multi_select", [])]
        if not title:
            continue
        heads = {t.strip()[:1] for t in types}
        if "②" in heads:
            issues.append((day, title))
        if "⑨" in heads:
            actions.append((day, title))
        if heads & {"②", "⑨", "⑩"}:
            tags.update(tg)
    top_tag = next(((t, c) for t, c in tags.most_common(1) if c >= 2), None)
    return {"issues": issues, "actions": actions, "top_tag": top_tag}


def clip(s: str, n: int = 60) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def priorities(m: dict, refl: dict, homework: str | None) -> tuple[list[str], str, list[str]]:
    """(先日の反省点, 最優先課題, 今日やるべきアクション)"""
    def md(d: str) -> str:
        return f"{int(d[5:7])}/{int(d[8:10])}" if len(d) >= 10 else ""

    issues = [f"{md(d)} {clip(t)}".strip() for d, t in refl["issues"][:2]]
    if refl["top_tag"]:
        top = f"「{refl['top_tag'][0]}」（直近2週間で{refl['top_tag'][1]}回、課題・気づきに出ています）"
    elif refl["issues"]:
        top = clip(refl["issues"][0][1], 70)
    elif m.get("levers"):
        lv = m["levers"][0]
        top = f"{lv['key']} {lv['now'] * 100:.0f}% → {lv['bench'] * 100:.0f}%（上げると実質売上+{lv['gain_sales']:.0f}万）"
    else:
        top = "まず今日の数字をやり切る"
    acts = [clip(t, 70) for _, t in refl["actions"][:2]]
    if homework:
        acts.append("📝 今週の宣言：" + clip(homework.replace("\n", " "), 70))
    if not acts:
        acts.append("今日の数字を午前中に1つ入れる。入ったら次のお客様へ")
    return issues, top, acts


# ------------------------------------------------------------------ 絵
def draw_walker(ax, x: float, y: float, s: float = 0.55) -> None:
    """歩いて訪問している、かわいい小さなマスコット。x,yは足元の中心。"""
    c = NAVY
    # 脚（歩き）
    ax.plot([x, x + 3.2 * s], [y + 5 * s, y + 0.4 * s], color=c, lw=3.2, solid_capstyle="round", zorder=5)
    ax.plot([x, x - 3.0 * s], [y + 5 * s, y + 0.8 * s], color=c, lw=3.2, solid_capstyle="round", zorder=5)
    ax.add_patch(FancyBboxPatch((x + 2.4 * s, y), 2.8 * s, 1.0 * s, boxstyle="round,pad=0,rounding_size=0.4", fc=INK, ec="none", zorder=5))
    ax.add_patch(FancyBboxPatch((x - 4.4 * s, y + 0.3 * s), 2.8 * s, 1.0 * s, boxstyle="round,pad=0,rounding_size=0.4", fc=INK, ec="none", zorder=5))
    # 体（シャツ）とカバン
    ax.add_patch(FancyBboxPatch((x - 3.0 * s, y + 4.6 * s), 6.0 * s, 6.2 * s, boxstyle="round,pad=0,rounding_size=1.6", fc=BLUE, ec=c, lw=1.6, zorder=6))
    ax.plot([x + 2.4 * s, x + 5.2 * s], [y + 8.6 * s, y + 6.6 * s], color=c, lw=3, solid_capstyle="round", zorder=7)   # 前の腕
    ax.add_patch(FancyBboxPatch((x + 4.0 * s, y + 3.6 * s), 4.6 * s, 3.4 * s, boxstyle="round,pad=0,rounding_size=0.5", fc="#8B5A2B", ec=c, lw=1.2, zorder=7))  # カバン
    ax.plot([x - 2.4 * s, x - 4.6 * s], [y + 8.6 * s, y + 6.8 * s], color=c, lw=3, solid_capstyle="round", zorder=4)   # 後ろの腕
    # 頭
    ax.add_patch(Circle((x, y + 14.0 * s), 3.9 * s, fc="#FFE2C4", ec=c, lw=1.8, zorder=8))
    ax.add_patch(Wedge((x, y + 14.8 * s), 4.0 * s, 0, 180, fc=GOLD, ec=c, lw=1.4, zorder=9))          # 帽子
    ax.add_patch(Rectangle((x - 0.2 * s, y + 14.5 * s), 5.0 * s, 0.9 * s, fc=GOLD, ec=c, lw=1.2, zorder=9))   # つば
    ax.add_patch(Circle((x - 1.2 * s, y + 13.2 * s), 0.45 * s, fc=INK, ec="none", zorder=10))
    ax.add_patch(Circle((x + 1.3 * s, y + 13.2 * s), 0.45 * s, fc=INK, ec="none", zorder=10))
    ax.add_patch(Arc((x + 0.1 * s, y + 12.3 * s), 2.2 * s, 1.6 * s, theta1=200, theta2=340, color=INK, lw=1.4, zorder=10))   # にっこり
    ax.add_patch(Circle((x - 2.4 * s, y + 12.3 * s), 0.6 * s, fc="#FFB3B3", ec="none", zorder=9))
    ax.add_patch(Circle((x + 2.6 * s, y + 12.3 * s), 0.6 * s, fc="#FFB3B3", ec="none", zorder=9))


def draw_goal(ax, x: float, y: float) -> None:
    ax.plot([x, x], [y, y + 8], color=INK, lw=2.4, zorder=4)
    ax.add_patch(Polygon([(x, y + 8), (x + 5.2, y + 6.4), (x, y + 4.8)], fc=RED, ec=INK, lw=1.2, zorder=4))


def render(name: str, m: dict, act: dict, team: dict, total: float, month: str, today: dt.date,
           tnums: list, path: str) -> None:
    H = 95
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

    box(0, H - 14, 100, 14, NAVY, r=0)
    ax.text(5, H - 5.2, f"{name}さん", color="white", fontsize=30, fontweight="bold", va="center")
    ax.text(95, H - 5.2, f"{mon}月の目標　{today.month}/{today.day}時点", color="#C9D6E8", fontsize=19, ha="right", va="center")
    ax.text(5, H - 10.8, f"{mon}月 全社予算 {man(total)}円　／　チーム現在地 {team['sales'] / total * 100:.0f}%",
            color=GOLD, fontsize=18, fontweight="bold", va="center")

    y = H - 17.5
    ax.text(5, y - 2.5, f"あなたの{mon}月の予算", color=SUB, fontsize=16, va="center")
    ax.text(5, y - 8.5, man(budget), color=NAVY, fontsize=40, fontweight="bold", va="center")
    ax.text(95, y - 6.0, f"現在地 {man(act['sales'])}", color=INK, fontsize=19, ha="right", va="center")
    ax.text(95, y - 10.4, f"{pct * 100:.0f}% 達成", color=GREEN if pct >= 1 else (AMBER if pct > 0 else RED),
            fontsize=23, fontweight="bold", ha="right", va="center")

    by, bh = y - 27, 4.6
    x0, x1 = 6, 90
    box(x0, by, x1 - x0, bh, "#E6EAF0", r=2.2)
    fx = x0 + (x1 - x0) * min(1.0, pct)
    if pct > 0:
        box(x0, by, max(fx - x0, 2.4), bh, GREEN if pct >= 1 else BLUE, r=2.2)
    draw_goal(ax, x1 + 2.2, by)
    ax.text(x1 + 4.8, by + 10.2, "GOAL", color=RED, fontsize=12, fontweight="bold", ha="center", va="center")
    draw_walker(ax, min(max(fx, x0 + 3), x1 - 2), by + bh + 0.4, 0.55)
    ax.text(x0, by - 2.6, "スタート", color=SUB, fontsize=11, va="center")

    ky = by - 10
    ax.text(5, ky + 3.4, f"月のKPI：{kpi_name} {kpi_goal:.0f}件", color=NAVY, fontsize=20, fontweight="bold", va="center")
    ax.text(95, ky + 3.4, f"現在 {kpi_now:.0f}件（{kpi_pct * 100:.0f}%）", color=INK, fontsize=18, ha="right", va="center")
    box(5, ky - 1.6, 90, 2.6, "#E6EAF0", r=1.2)
    if kpi_pct > 0:
        box(5, ky - 1.6, max(90 * min(1, kpi_pct), 1.4), 2.6, GREEN if kpi_pct >= 1 else GOLD, r=1.2)

    # 今日やるべき数字（達成率から逆算）
    ty = ky - 8
    ax.text(5, ty, "今日やるべき数字", color=NAVY, fontsize=22, fontweight="bold", va="center")
    ax.text(95, ty, "あなたの達成率から逆算", color=SUB, fontsize=14, ha="right", va="center")
    n = max(1, len(tnums))
    gap = 2.5
    w = (90 - gap * (n - 1)) / n
    for i, (label, num, note) in enumerate(tnums):
        bx = 5 + i * (w + gap)
        box(bx, ty - 22.5, w, 19, "#FFF6DD", r=2.2)
        ax.text(bx + w / 2, ty - 7, label, color=SUB, fontsize=17, ha="center", va="center")
        ax.text(bx + w / 2, ty - 13.8, f"{num}件" if label != "訪問" else f"{num}軒", color=RED if num else GREEN, fontsize=36,
                fontweight="bold", ha="center", va="center")
        ax.text(bx + w / 2, ty - 19.5, clip(note, 18), color=SUB, fontsize=10, ha="center", va="center")

    box(3, 1.5, 94, 7.5, NAVY, r=1.8)
    ax.text(50, 5.2, "個人予算・月のKPIは「日々必達」　今日の積み上げがゴールへ進む", color="white", fontsize=15,
            fontweight="bold", ha="center", va="center")

    for t in fig.findobj(Text):
        if t.get_fontweight() in ("bold", 700) and t.get_text():
            t.set_path_effects([pe.withStroke(linewidth=t.get_fontsize() / 22, foreground=t.get_color())])
    fig.savefig(path, format="png", dpi=100, facecolor="white")
    plt.close(fig)


# ------------------------------------------------------------------ LINE
def flex(name: str, url: str, pdf_url: str | None, pct: float, budget: float, month: str, tnums: list,
         issues: list[str], top: str, acts: list[str], registered: bool) -> dict:
    mon = int(month[5:])

    def sec(title: str, color: str, lines: list[str]) -> list:
        out = [{"type": "text", "text": title, "weight": "bold", "size": "sm", "color": color, "margin": "md"}]
        out += [{"type": "text", "text": "・" + ln, "size": "sm", "wrap": True, "color": "#333333"} for ln in lines]
        return out

    body = [{"type": "text", "wrap": True, "size": "md", "weight": "bold", "color": "#1F3A5F",
             "text": "今日やること：" + "、".join(f"{l}{n}{'軒' if l == '訪問' else '件'}" for l, n, _ in tnums)}]
    body += sec("⚠ 先日の反省点（あなたの報告から）", "#B3261E", issues or ["まだ報告がありません。終礼の報告で今日の反省を送ってください"])
    body += sec("🎯 最優先課題", "#E08A00", [top])
    body += sec("✅ 今日やるべきアクション", "#2E8B57", acts)
    if not registered:
        body.append({"type": "text", "wrap": True, "size": "sm", "weight": "bold", "color": "#C0392B", "margin": "md",
                     "text": "📝 今週のアクションプランがまだ登録されていません。下のボタンから、今すぐ登録しましょう"})
    footer = [{"type": "button", "style": "primary", "color": "#C0392B" if not registered else "#1F3A5F",
               "action": {"type": "message", "label": AP_VIEW, "text": AP_VIEW}}]
    if pdf_url:
        footer.append({"type": "button", "style": "secondary",
                       "action": {"type": "uri", "label": f"{mon}月の月次資料（PDF）", "uri": pdf_url}})
    bubble = {"type": "bubble", "size": "giga",
              "hero": {"type": "image", "url": url, "size": "full", "aspectMode": "fit", "aspectRatio": "1040:988"},
              "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
              "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": footer}}
    return {"type": "flex", "altText": f"【{mon}月の目標】{name}さん、今日やること：" + "・".join(f"{l}{n}" for l, n, _ in tnums),
            "contents": bubble}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--month", default="2026-12", help="--plan supabase のときの月")
    ap.add_argument("--out", default="/tmp/monthly_card")
    ap.add_argument("--only", default="")
    ap.add_argument("--pdf", default="", help="月次資料PDFのURL（ボタンにする）")
    ap.add_argument("--test", action="store_true", help="今川さんの分を今川さんだけに送る")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--demo-unregistered", action="store_true", help="テスト用：宣言が未登録の見た目にする")
    args = ap.parse_args()
    load_env()
    if args.plan == "supabase":   # monthly_plan.py --publish が置いた計画（非公開バケット）
        u = os.environ["ELP_SUPABASE_URL"].rstrip("/") + f"/storage/v1/object/deal-recordings/plans/{args.month}.json"
        k = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
        plan = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"apikey": k, "Authorization": f"Bearer {k}"}), timeout=30))
    else:
        plan = json.load(open(args.plan, encoding="utf-8"))
    month, total = plan["month"], float(plan["total"])
    today = dt.datetime.now(JST).date()
    acts = month_actuals(month, today)
    team = {"sales": sum(a["sales"] for a in acts.values())}
    homeworks = DM.week_homework(today)
    users = {u["closer_name"]: u["line_user_id"] for u in DM.sb_get(
        "closer_line_users?select=closer_name,line_user_id,role&role=in.(closer,appointer)") if u.get("closer_name")}
    os.makedirs(args.out, exist_ok=True)
    members = {m["name"]: m for m in plan["members"]}
    names = [args.only] if args.only else (["今川"] if args.test else sorted(n for n in members if n not in NO_CARD))
    for n in names:
        m = members.get(n)
        if not m:
            print("プランにいません:", n); continue
        act = acts.get(n) or collections.defaultdict(float)
        tnums = today_numbers(m, act, plan, month, today)
        refl = reflections(n, today)
        hw = None if args.demo_unregistered else homeworks.get(n)
        issues, top, todo = priorities(m, refl, hw)
        path = os.path.join(args.out, f"{n}.png")
        render(n, m, act, team, total, month, today, tnums, path)
        pct = act["sales"] / m["budget"] if m["budget"] else 0
        to = users.get(n)
        print(f"{n}: 今日{[(l, c) for l, c, _ in tnums]} 反省{issues} 課題{top} 登録{'済' if hw else '未'}")
        if args.dry_run or not to:
            print(("DRY " if args.dry_run else "宛先なし ") + n, path); continue
        url = DM.supabase_upload(path, f"{FOLDER}/{month}/{os.urandom(9).hex()}.png")
        res = DM.line_push(to, [flex(n, url, args.pdf or None, pct, m["budget"], month, tnums, issues, top, todo, bool(hw) or (n in DM.NO_HOMEWORK and not args.demo_unregistered))])
        print(n, res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
