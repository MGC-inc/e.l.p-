#!/usr/bin/env python3
"""月次カード（個人予算・月のKPIの現在地・今日やるべき数字）を作って、LINEで配信する。2026-12-03 今川さん指示。

■ねらい
  会社の月の予算と、個人の予算・KPIを「日々必達」するものとして伝える。現在地を何％達成かで見せ、
  走っている棒人間が、左のスタートから右のゴールへ進む。10％ごとにレベルが上がって輝きが増す（育てる感覚）。
  あわせて、月間→今週→今日の順に「何件やるべきか」を出す。
  ・最終週は更新週なので、第3週の最終日までに月の目標を取り切る前提で計算する（第3週＝月の最初の水曜から3週間）。
  ・平日はアポインター同様に訪問数とアポ数（クローザーも）。土日祝のクローザーは、今週中に取り切るべき契約数と商談数。
  ・本人がLINEで送った反省文（📚学び・共有ログ）から、先日の反省点・最優先課題・今日やるべきアクションを出す。
  ・今週のアクションプラン（宣言）が未登録なら、ボタンからその場で登録に進める。

■配信
  LINEのFlexメッセージ1通（上にカード画像、下に文章とボタン）。1人1通。
  --test で、今川さん1人分のカードを今川さんにだけ送る（テスト）。
  --guide を付けると、先に「Botの使い方」のテキストを1通送る（新メンバー向け）。

使い方:
  python3 scripts/monthly_card.py --plan supabase --out /tmp/mc --dry-run [--only 今川]
  python3 scripts/monthly_card.py --plan supabase --test --pdf <PDFのURL>
  python3 scripts/monthly_card.py --plan supabase --pdf <PDFのURL> [--guide-for 松浦,宮原] [--skip 名前,…]
"""
from __future__ import annotations

import argparse
import calendar
import collections
import datetime as dt
import json
import time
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
from matplotlib.patches import Circle, FancyBboxPatch, Polygon  # noqa: E402
from matplotlib.text import Text  # noqa: E402

plt.rcParams["font.family"] = "IPAGothic"
NAVY, BLUE, GOLD, INK, SUB = DM.NAVY, DM.BLUE, DM.GOLD, DM.INK, DM.SUB
GREEN, RED, AMBER = DM.GREEN, DM.RED, DM.AMBER
FOLDER = "monthly-card"
NO_CARD = {"藤江", "野間", "催事"}   # 配信しない枠・人
LEARN_DB = "1390f330-7195-4624-a22f-a2af7361e179"   # 📚 学び・共有ログDB（line-webhook/api/webhook.py の LEARN_DB と同じ）
AP_VIEW = "今週のアクションプランを見る"           # webhook.py の AP_VIEW_TEXT と同じ文言
DEFAULT_RATES = {"対面率": 0.33, "対話率": 0.58, "アポ率": 0.29, "商談→契約率": 0.35}
# 10％ごとのレベルと称号（育てる感覚）。0〜9%=Lv.0 … 100%以上=Lv.10
GRADES = ["見習い", "駆け出し", "ルーキー", "新人エース", "一人前", "中堅", "頼れる営業", "エース", "スーパーエース", "トップ営業", "伝説の営業"]

GUIDE_TEXT = (
    "ようこそ！ E.L.P 営業分析BOTの使い方です👇\n\n"
    "■ あなたの「任された数字」\n"
    "毎日グループLINEに報告した数字をもとに、あなたのKPI・達成状況・最優先課題が、いつでもこのBOTで見られます。"
    "稼働日の朝には「今日の任された数字」カードが届きます（今月の予算と、今日・今週やるべき件数）。\n\n"
    "■ はじめはアポインターからスタート\n"
    "・毎日の報告：訪問・アポの数字を、グループLINEに毎日あげる\n"
    "・録音を送る：アポの録音（30分以内）や商談の録音ファイルをこのトークに送ると、AIが分析してフィードバックします。"
    "送ったあとの質問（誰のアポか・お客様名・結果）に答えるだけでOK\n"
    "・毎週の宣言：「宣言を登録する」で、今週やることを決める。毎朝のカードに出ます\n"
    "・困ったとき：「困ったメモ」で今川さんに相談できます\n\n"
    "■ 慣れたらクローザーへ\n"
    "商談の録音も同じように送れば、商談の分析が返ってきます。\n\n"
    "まずは今日の1件から。分からないことは、このトークでそのまま聞いてください。"
)


def man(v: float) -> str:
    return f"{v:,.0f}万" if abs(v - round(v)) < 0.05 else f"{v:,.1f}万"


def level_of(pct: float) -> int:
    return max(0, min(10, int(pct * 10 + 1e-9)))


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


def schedule(month: str, today: dt.date) -> dict:
    """達成期限（第3週の最終日）と、今週の最終日。週は水曜始まり。最終週は更新週なので第3週までに取り切る。"""
    first = dt.date.fromisoformat(month + "-01")
    last = dt.date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    first_wed = first + dt.timedelta(days=(2 - first.weekday()) % 7)
    deadline = min(first_wed + dt.timedelta(days=20), last)
    renewal = today > deadline          # 第4週以降＝更新週。月末までの残りで計算する
    target_end = last if renewal else deadline
    week_end = min(today + dt.timedelta(days=(1 - today.weekday()) % 7), target_end)   # 火曜が週の最終日
    return {"last": last, "deadline": deadline, "renewal": renewal, "target_end": target_end, "week_end": week_end,
            "is_heavy": MP.is_heavy(today)}


def _n_days(a: dt.date, b: dt.date) -> int:
    if b < a:
        return 0
    d = MP.company_days(a, b)
    return d["heavy"] + d["light"]


def member_days(m: dict, month: str, a: dt.date, b: dt.date) -> float:
    """aからbまでのその人の稼働見込み日数（会社の暦×本人の出勤率）。"""
    first = dt.date.fromisoformat(month + "-01")
    last = dt.date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    tot = _n_days(first, last)
    n = _n_days(a, b)
    if m["days"]["total"] and tot:
        return n * m["days"]["total"] / tot
    return float(n)


def build_rows(m: dict, act: dict, plan: dict, month: str, today: dt.date, sch: dict) -> list[dict]:
    """月間→今週→今日。行: {label, unit, goal, done, week, day, note}"""
    bench = plan.get("benchmarks") or {}
    rates = {k: (m["rates"].get(k) or bench.get(k) or DEFAULT_RATES.get(k)) for k in DEFAULT_RATES}
    conv = rates["対面率"] * rates["対話率"] * rates["アポ率"]
    tg = m["targets"]
    d_left = max(member_days(m, month, today, sch["target_end"]), 0.5)
    d_week = min(max(member_days(m, month, today, sch["week_end"]), 0.5), d_left)

    def split(goal: float, done: float) -> tuple[float, int, int]:
        rem = max(0.0, goal - done)
        per = rem / d_left
        dy = int(math.ceil(per - 1e-9)) if rem > 0 else 0
        wk = int(math.ceil(per * d_week - 1e-9)) if rem > 0 else 0
        return rem, max(wk, dy), dy   # 今週は今日より少なくならない

    rows: list[dict] = []

    def add(label, unit, goal, done, note=""):
        rem, wk, dy = split(goal, done)
        rows.append({"label": label, "unit": unit, "goal": goal, "done": done, "rem": rem, "week": wk, "day": dy, "note": note})

    if m["is_closer"] and sch["is_heavy"]:
        # 土日祝のクローザー：今週中に取り切るべき契約数と、そのための商談数
        c_goal = tg.get("契約数", 1)
        rem, wk, dy = split(c_goal, act["contract"])
        wk_c = max(wk, 1) if rem > 0 else 0
        rows.append({"label": "契約", "unit": "件", "goal": c_goal, "done": act["contract"], "rem": rem, "week": wk_c,
                     "day": wk_c, "note": "今週中に取り切る"})
        deals = int(math.ceil(wk_c / (rates["商談→契約率"] or 0.35) - 1e-9)) if wk_c else 0
        rows.append({"label": "商談", "unit": "件", "goal": tg.get("有効商談数", 0), "done": act["deal"], "rem": 0,
                     "week": deals, "day": deals, "note": "契約のために今週中に必要"})
        return rows
    # 平日（と、アポインター）：訪問数とアポ数
    apo_goal = tg.get("アポ数", 0)
    vis_goal = max(tg.get("訪問数", 0), int(round(apo_goal / conv)) if apo_goal and conv else 0)
    if m["is_closer"] and not apo_goal and not tg.get("訪問数", 0):
        c_goal = tg.get("契約数", 1)
        rem, wk, dy = split(c_goal, act["contract"])
        rows.append({"label": "契約", "unit": "件", "goal": c_goal, "done": act["contract"], "rem": rem, "week": max(wk, 1) if rem else 0,
                     "day": 0, "note": "平日は商談なし。土日に取り切る"})
        return rows
    if vis_goal >= 10:
        add("訪問", "軒", vis_goal, act["visit"], f"アポ1件に約{1 / conv:.0f}軒")
    if apo_goal:
        add("アポ", "件", apo_goal, act["apo"])
    return rows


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


def priorities(m: dict, refl: dict, homework: str | None, new_member: bool) -> tuple[list[str], str, list[str]]:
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
    elif new_member:
        top = "まずは毎日、訪問とアポの数字をグループLINEに報告する（報告が溜まると、ここに最優先課題が出ます）"
    else:
        top = "まず今日の数字をやり切る"
    acts = [clip(t, 70) for _, t in refl["actions"][:2]]
    if homework:
        acts.append("📝 今週の宣言：" + clip(homework.replace("\n", " "), 70))
    if not acts:
        acts.append("今日の数字を午前中に1つ入れる。入ったら次のお客様へ")
    return issues, top, acts


# ------------------------------------------------------------------ 絵
def draw_runner(ax, x: float, y: float, level: int, s: float = 0.34) -> None:
    """全力で走る棒人間（帽子なし）。レベルが上がるほど輝く（光の輪・きらめき・色）。x,yは足元の中心。"""
    pal = ["#8A94A3", "#7A8CA8", "#4F7BB0", "#2E6DA4", "#2E8B57", "#2FA39A", "#E0A100", "#E08A00", "#D64545", "#B03FD6", "#FFB300"]
    col = pal[level]
    cx, cy = x, y + 9 * s
    if level >= 1:   # 光の輪：レベルごとに大きく・濃く
        for i in range(level):
            r = (1.6 + 0.62 * (i + 1)) * 1.0
            ax.add_patch(Circle((cx, cy), r, fc=col, ec="none", alpha=0.07 + 0.012 * level, zorder=2))
        ax.add_patch(Circle((cx, cy), 1.9 + 0.62 * level, fc="none", ec=col, lw=1.0 + level * 0.18, alpha=0.5, zorder=3))
    import random
    rnd = random.Random(7)
    for k in range(level):   # きらめき（星）
        ang = rnd.uniform(0, 6.28)
        rr = rnd.uniform(2.6, 3.4 + 0.5 * level)
        sx, sy = cx + rr * math.cos(ang), cy + rr * math.sin(ang) * 0.8
        z = 0.5 + 0.05 * level
        ax.add_patch(Polygon([(sx, sy + z), (sx + z * 0.28, sy + z * 0.28), (sx + z, sy), (sx + z * 0.28, sy - z * 0.28),
                              (sx, sy - z), (sx - z * 0.28, sy - z * 0.28), (sx - z, sy), (sx - z * 0.28, sy + z * 0.28)],
                             fc="#FFD54A", ec="none", zorder=4))
    lw = 2.6
    # 体は前のめり。腕を大きく振り、脚は大きく開く（全力疾走）
    hx, hy = x + 3.6 * s, y + 15.2 * s
    bx, by_ = x + 0.6 * s, y + 8.0 * s
    ax.plot([bx, hx - 0.2 * s], [by_, hy - 1.7 * s], color=col, lw=lw, solid_capstyle="round", zorder=6)
    ax.add_patch(Circle((hx, hy), 1.9 * s, fc="white", ec=col, lw=lw - 0.4, zorder=7))
    ax.plot([bx + 1.0 * s, x + 6.2 * s, x + 7.6 * s], [by_ + 4.6 * s, y + 9.6 * s, y + 12.8 * s], color=col, lw=lw, solid_capstyle="round", zorder=6)
    ax.plot([bx + 1.0 * s, x - 2.6 * s, x - 4.4 * s], [by_ + 4.6 * s, y + 10.2 * s, y + 8.6 * s], color=col, lw=lw, solid_capstyle="round", zorder=5)
    ax.plot([bx, x + 4.4 * s, x + 8.4 * s], [by_, y + 4.2 * s, y + 5.2 * s], color=col, lw=lw, solid_capstyle="round", zorder=6)
    ax.plot([bx, x - 2.8 * s, x - 6.4 * s], [by_, y + 3.4 * s, y + 0.6 * s], color=col, lw=lw, solid_capstyle="round", zorder=5)
    for k in range(3):   # 走っている風（スピード線）
        ax.plot([x - 7.5 * s - k * 1.6 * s, x - 10.8 * s - k * 1.6 * s], [y + (13 - 3.4 * k) * s] * 2, color=col, lw=1.4, alpha=0.5, zorder=3)


def draw_goal(ax, x: float, y: float) -> None:
    ax.plot([x, x], [y, y + 7], color=INK, lw=2.2, zorder=4)
    ax.add_patch(Polygon([(x, y + 7), (x + 4.6, y + 5.6), (x, y + 4.2)], fc=RED, ec=INK, lw=1.1, zorder=4))


def render(name: str, m: dict, act: dict, team: dict, total: float, month: str, today: dt.date,
           rows: list, sch: dict, path: str) -> None:
    H = 118
    fig = plt.figure(figsize=(10.4, H * 0.104), dpi=100, facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 100); ax.set_ylim(0, H); ax.axis("off")

    def box(x, y, w, h, fc, r=1.6):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", fc=fc, ec="none"))

    mon = int(month[5:])
    budget = m["budget"]
    pct = act["sales"] / budget if budget else 0.0
    lv = level_of(pct)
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

    # 走る棒人間（予算の数字と重ならないよう、バーの上の専用の段に置く）
    by, bh = y - 28, 3.6
    x0, x1 = 6, 90
    box(x0, by, x1 - x0, bh, "#E6EAF0", r=1.8)
    fx = x0 + (x1 - x0) * min(1.0, pct)
    if pct > 0:
        box(x0, by, max(fx - x0, 2.0), bh, GREEN if pct >= 1 else BLUE, r=1.8)
    for k in range(1, 10):   # 10％ごとの目盛り（レベルの区切り）
        tx = x0 + (x1 - x0) * k / 10
        ax.plot([tx, tx], [by, by + bh], color="white", lw=2, zorder=3)
    draw_goal(ax, x1 + 2.4, by)
    ax.text(x1 + 5.0, by + 9.2, "GOAL", color=RED, fontsize=11, fontweight="bold", ha="center", va="center")
    draw_runner(ax, min(max(fx, x0 + 4), x1 - 3), by + bh + 0.3, lv)
    grade = GRADES[lv]
    nxt = f"次のLvまであと{(lv + 1) * 10 - pct * 100:.0f}%" if lv < 10 else "最高レベル到達！"
    ax.text(x0, by - 3.3, f"Lv.{lv}　{grade}", color=NAVY, fontsize=15, fontweight="bold", va="center")
    ax.text(x1, by - 3.3, nxt, color=SUB, fontsize=12, ha="right", va="center")

    ky = by - 12
    ax.text(5, ky + 3.4, f"月のKPI：{kpi_name} {kpi_goal:.0f}件", color=NAVY, fontsize=20, fontweight="bold", va="center")
    ax.text(95, ky + 3.4, f"現在 {kpi_now:.0f}件（{kpi_pct * 100:.0f}%）", color=INK, fontsize=18, ha="right", va="center")
    box(5, ky - 1.6, 90, 2.6, "#E6EAF0", r=1.2)
    if kpi_pct > 0:
        box(5, ky - 1.6, max(90 * min(1, kpi_pct), 1.4), 2.6, GREEN if kpi_pct >= 1 else GOLD, r=1.2)

    # 今月 → 今週 → 今日
    ty = ky - 9
    ax.text(5, ty, "今日やるべき数字", color=NAVY, fontsize=22, fontweight="bold", va="center")
    if sch["renewal"]:
        sub = "更新週：月末までの残りで計算"
    else:
        sub = f"{sch['deadline'].month}/{sch['deadline'].day}（第3週）までに今月の目標を取り切る計算"
    ax.text(95, ty, sub, color=SUB, fontsize=12.5, ha="right", va="center")
    cols = [(32, "今月の目標"), (62, "今週"), (88, "今日")]
    hy = ty - 5.6
    for cx, t in cols:
        ax.text(cx, hy, t, color=SUB, fontsize=14, ha="center", va="center")
    rh = 11.5
    for i, r in enumerate(rows[:3]):
        top = hy - 3 - i * (rh + 1.2)
        box(4, top - rh, 92, rh, "#FFF6DD", r=1.8)
        ax.text(8, top - rh / 2 + 1.5, r["label"], color=NAVY, fontsize=22, fontweight="bold", va="center")
        ax.text(8, top - rh / 2 - 2.9, clip(r["note"], 14), color=SUB, fontsize=9.5, va="center")
        ax.text(32, top - rh / 2 + 0.5, f"{r['goal']:.0f}{r['unit']}", color=INK, fontsize=19, ha="center", va="center")
        ax.text(32, top - rh / 2 - 3.0, f"達成{r['done']:.0f}", color=SUB, fontsize=10.5, ha="center", va="center")
        ax.text(62, top - rh / 2, f"{r['week']}{r['unit']}", color=NAVY, fontsize=26, fontweight="bold", ha="center", va="center")
        dcol = RED if r["day"] else GREEN
        ax.text(88, top - rh / 2, (f"{r['day']}{r['unit']}" if r["day"] else "—"), color=dcol, fontsize=30, fontweight="bold", ha="center", va="center")
    if not rows:
        ax.text(50, hy - 8, "今日の数字は、これから登録されます", color=SUB, fontsize=16, ha="center", va="center")

    box(3, 1.5, 94, 7.5, NAVY, r=1.8)
    ax.text(50, 5.2, "個人予算・月のKPIは「日々必達」　今日の積み上げがゴールへ進む", color="white", fontsize=15,
            fontweight="bold", ha="center", va="center")

    for t in fig.findobj(Text):
        if t.get_fontweight() in ("bold", 700) and t.get_text():
            t.set_path_effects([pe.withStroke(linewidth=t.get_fontsize() / 22, foreground=t.get_color())])
    fig.savefig(path, format="png", dpi=100, facecolor="white")
    plt.close(fig)


# ------------------------------------------------------------------ LINE
def flex(name: str, url: str, pdf_url: str | None, budget: float, month: str, rows: list, sch: dict,
         issues: list[str], top: str, acts: list[str], registered: bool) -> dict:
    mon = int(month[5:])

    def sec(title: str, color: str, lines: list[str]) -> list:
        out = [{"type": "text", "text": title, "weight": "bold", "size": "sm", "color": color, "margin": "md"}]
        out += [{"type": "text", "text": "・" + ln, "size": "sm", "wrap": True, "color": "#333333"} for ln in lines]
        return out

    parts = [f"{r['label']}{r['day']}{r['unit']}" if r["day"] else f"{r['label']}は今週中に{r['week']}{r['unit']}" for r in rows]
    head = "今日やること：" + "、".join(parts) if parts else "今日の数字は、日々の報告で出てきます"
    body = [{"type": "text", "wrap": True, "size": "md", "weight": "bold", "color": "#1F3A5F", "text": head}]
    body += sec("⚠ 先日の反省点（あなたの報告から）", "#B3261E", issues or ["まだ報告がありません。グループLINEへの毎日の報告から出てきます"])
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
              "hero": {"type": "image", "url": url, "size": "full", "aspectMode": "fit", "aspectRatio": "1040:1227"},
              "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body},
              "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": footer}}
    return {"type": "flex", "altText": f"【{mon}月の目標】{name}さんの今月任された数字｜" + (head[:40]), "contents": bubble}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", required=True)
    ap.add_argument("--month", default="2026-12", help="--plan supabase のときの月")
    ap.add_argument("--out", default="/tmp/monthly_card")
    ap.add_argument("--only", default="")
    ap.add_argument("--pdf", default="", help="月次資料PDFのURL（ボタンにする）")
    ap.add_argument("--test", action="store_true", help="今川さんの分を今川さんだけに送る")
    ap.add_argument("--guide-for", default="", help="カードの前にBotの使い方を送る人（カンマ区切り）。--testでも有効")
    ap.add_argument("--skip", default="", help="送らない人（カンマ区切り）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--demo-unregistered", action="store_true", help="テスト用：宣言が未登録の見た目にする")
    args = ap.parse_args()
    load_env()
    if args.plan == "supabase":   # monthly_plan.py --publish が置いた計画（非公開バケット）
        u = os.environ["ELP_SUPABASE_URL"].rstrip("/") + f"/storage/v1/object/deal-recordings/plans/{args.month}.json?t={int(time.time())}"   # 更新直後に古い計画が返らないよう、毎回URLを変える
        k = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
        plan = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"apikey": k, "Authorization": f"Bearer {k}"}), timeout=30))
    else:
        plan = json.load(open(args.plan, encoding="utf-8"))
    month, total = plan["month"], float(plan["total"])
    today = dt.datetime.now(JST).date()
    sch = schedule(month, today)
    acts = month_actuals(month, today)
    team = {"sales": sum(a["sales"] for a in acts.values())}
    homeworks = DM.week_homework(today)
    users = {u["closer_name"]: u["line_user_id"] for u in DM.sb_get(
        "closer_line_users?select=closer_name,line_user_id,role&role=in.(closer,appointer)") if u.get("closer_name")}
    os.makedirs(args.out, exist_ok=True)
    members = {m["name"]: m for m in plan["members"]}
    for m in plan["members"]:   # 実績がなく目標が0の人（新メンバー・名取）は、契約1件分のアポ数（19件）を月目標にする
        if not m["is_closer"] and not m["targets"].get("アポ数"):
            m["targets"]["アポ数"] = 19
    skip = {x.strip() for x in args.skip.split(",") if x.strip()}
    guide_for = {x.strip() for x in args.guide_for.split(",") if x.strip()}
    names = [args.only] if args.only else (["今川"] if args.test else sorted(n for n in members if n not in NO_CARD and n not in skip))
    missing = []
    for n in names:
        m = members.get(n)
        if not m:
            print("プランにいません:", n); continue
        act = acts.get(n) or collections.defaultdict(float)
        rows = build_rows(m, act, plan, month, today, sch)
        refl = reflections(n, today)
        hw = None if args.demo_unregistered else homeworks.get(n)
        issues, top, todo = priorities(m, refl, hw, n in guide_for)
        path = os.path.join(args.out, f"{n}.png")
        render(n, m, act, team, total, month, today, rows, sch, path)
        to = users.get(n)
        print(f"{n}: Lv{level_of(act['sales'] / m['budget'] if m['budget'] else 0)} 今日{[(r['label'], r['week'], r['day']) for r in rows]} 登録{'済' if hw else '未'}")
        if args.dry_run:
            print("DRY " + n, path); continue
        if not to:
            missing.append(n); continue
        msgs = []
        if n in guide_for:
            msgs.append({"type": "text", "text": GUIDE_TEXT})
        url = DM.supabase_upload(path, f"{FOLDER}/{month}/{os.urandom(9).hex()}.png")
        msgs.append(flex(n, url, args.pdf or None, m["budget"], month, rows, sch, issues, top, todo,
                         bool(hw) or (n in DM.NO_HOMEWORK and not args.demo_unregistered)))
        print(n, DM.line_push(to, msgs))
    if missing:
        print("LINE未登録で送れなかった人:", "、".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
