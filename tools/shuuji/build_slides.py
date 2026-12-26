"""週次MTで画面に映すスライド（16:9・代理店ごと）を作る。マニュアル/週次MT.md の進行順に並べる。
使い方: python build_slides.py 入力フォルダ 出力フォルダ [--strict]
入力は build_all.py と同じ（members/results/config/pdca の4CSV。notion_to_csv.pyが作る）。
出力: 出力フォルダ/public/<ランダム名>.pdf（代理店ごと）＋ slides_manifest.csv（代理店→ファイル名）

毎週変わるのは数字と、各自がLINEで送った宣言・学び（pdca.csv）だけ。並び・デザインは固定。
  1. 表紙と今日の進行
  2. （宣言の振り返りは個人スライドの上段に入れる。一覧では出さない）
  3. チームの数字（代理店の先週実績＋全社の月・週進捗）
     ＋売上 直近4週との比較（代理店と全社の週ごとの売上。個人の推移はリッチメニューで見る）
  4. 全社ランキング（部門別の表彰台）
  5. 宣言達成者（LINEで宣言した数字目標を全部クリアした人）＋代理店ランキング
  6. 個人スライド（1人1枚。上段=先週の宣言の振り返り、下段=平均比と最優先の改善項目。データのない人は1ページにまとめる）
  7. 先週MTで出たみんなの学び（全社）
  8. MTの最後にBOTへ送る内容（記入例つき）
  9. 今週の動き方（水:MT／木:アポ中心／金:クロ中心）
"""
import csv, datetime, json, os, sys, secrets, textwrap
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import FancyBboxPatch, Circle
import matplotlib.patheffects as pe
from matplotlib.text import Text
import build_all as B
from zoneinfo import ZoneInfo
import closer_results as CR
import budget_pages as BP
import closer_page as CP

plt.rcParams["pdf.fonttype"] = 42
NAVY, BLUE, TEAL, GOLD, SILVER, BRONZE = "#1F3A5F", "#2E6DA4", "#3B8EA5", "#E0A100", "#9AA5B1", "#B87333"
INK, SUB, LINE, BG, GREEN, RED, YEL = "#1B1F24", "#5A6472", "#D5DBE3", "#F3F5F8", "#2E8B57", "#D64545", "#FFF4CC"
MEDALS = [(GOLD, "1位"), (SILVER, "2位"), (BRONZE, "3位")]
W, H = 13.33, 7.5
ALL = "全社"

# LINEの返信テンプレ③と同じ並び。(表示名, PDCA目標列, 実績キー[自アポ側], 実績キー[他アポ側 or None])
TARGETS = {
    "closer": [("訪問", "訪問数目標", "visits", None), ("アポ", "アポ数目標", "appo", None),
               ("商談", "商談数目標_自アポ", "meet_own", "meet_other"), ("契約", "契約数目標_自アポ", "win_own", "win_other")],
    "appointer": [("訪問", "訪問数目標", "visits", None), ("アポ", "アポ数目標", "appo", None),
                  ("商談", "商談数目標_自アポ", "meet", None), ("契約", "契約数目標_自アポ", "win", None)],
}


def save(pdf, fig):
    """IPAゴシックには太字が無いため、太字指定の文字は同色の縁取りで太く見せてから保存する。"""
    for t in fig.findobj(Text):
        if t.get_fontweight() in ("bold", 700) and t.get_text():
            t.set_path_effects([pe.withStroke(linewidth=t.get_fontsize() / 22, foreground=t.get_color())])
    pdf.savefig(fig); plt.close(fig)


def wrap(text, width, max_lines=None):
    lines = textwrap.wrap(text.replace("\n", " "), width) if text else []
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]; lines[-1] = lines[-1][:-1] + "…"
    return "\n".join(lines)


SOURCE = ""  # 出典の脚注（build_deckで設定）


def slide(pdf_pages, title, sub, num):
    fig = plt.figure(figsize=(W, H))
    if SOURCE:
        fig.text(0.5, 0.008, SOURCE, color=SUB, fontsize=8, ha="center")
    fig.patch.set_facecolor("white")
    fig.patches.append(plt.Rectangle((0, 0.89), 1, 0.11, transform=fig.transFigure, color=NAVY))
    fig.text(0.035, 0.945, title, color="white", fontsize=26, fontweight="bold", va="center")
    fig.text(0.965, 0.945, sub, color="#C9D6E8", fontsize=13, ha="right", va="center")
    fig.text(0.965, 0.02, str(num), color=SUB, fontsize=10, ha="right")
    return fig


def card(fig, x, y, w, h, color=BG, edge=None, lw=0):
    fig.patches.append(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=0.012",
                                      transform=fig.transFigure, facecolor=color, edgecolor=edge or color, linewidth=lw, zorder=-10))


def target_check(role, plan, r):
    """宣言した数字目標と実績の突き合わせ。[(表示名, 目標, 実績, 達成?)]"""
    out = []
    for label, col, own, other in TARGETS[role]:
        t = plan.get(col)
        if role == "closer" and other:
            t_other = plan.get(col.replace("_自アポ", "_他アポ"))
            if t is None and t_other is None:
                continue
            t, act = (t or 0) + (t_other or 0), r[own] + r[other]
        else:
            if t is None:
                continue
            act = r[own]
        out.append((label, int(t), int(act), act >= t))
    return out


# ---------- 1. 表紙 ----------
def cover(pdf, agency, cfg, n):
    fig = plt.figure(figsize=(W, H)); fig.patch.set_facecolor(NAVY)
    fig.text(0.06, 0.74, "週次MT", color="white", fontsize=54, fontweight="bold")
    fig.text(0.06, 0.64, f"{agency}　｜　対象：{cfg['week']}", color="#C9D6E8", fontsize=20)
    fig.text(0.06, 0.55, "今日のゴール：全員が「今週の宣言1つ」と「数字の目標」を決めて、BOTに送って帰る",
             color=GOLD, fontsize=17, fontweight="bold")
    t = week_goal(cfg)
    fig.text(0.06, 0.47, f"{cfg['month_label'].split('（')[0]}の全社目標　{t['month']:,.0f}万円　／　今週の目標　{t['week']:,.0f}万円　みんなで超えにいこう",
             color="#FFFFFF", fontsize=15, fontweight="bold", bbox=dict(boxstyle="round,pad=0.45", fc="#C0392B", ec="none"))
    steps = [("5分", "チームの数字"), ("5分", "ランキング\n宣言達成者"), ("25分", "1人ずつ\n宣言の振り返り\n＋数字の振り返り"),
             ("10分", "今週の宣言決め\n数字の目標"), ("5分", "BOTに送信\n宣言")]
    x0, w = 0.06, 0.168
    for i, (t, s) in enumerate(steps):
        x = x0 + i * (w + 0.012)
        card(fig, x, 0.13, w, 0.3, "#2A4A73")
        fig.text(x + 0.015, 0.385, f"STEP {i+1}", color=GOLD, fontsize=12, fontweight="bold")
        fig.text(x + 0.015, 0.29, s, color="white", fontsize=16, fontweight="bold", va="center", linespacing=1.4)
        fig.text(x + 0.015, 0.16, t, color="#C9D6E8", fontsize=14)
    fig.text(0.965, 0.03, str(n), color="#C9D6E8", fontsize=10, ha="right")
    save(pdf, fig)


# ---------- 1b. 今月の目標と、今週の目標（士気を上げるページ） ----------
def week_goal(cfg):
    """今月の目標（予算DBの当月合計）と、月末までに必要な「今週の目標」（残り売上÷残り週数）。
    今川さん指示 2026-11-18:「前の目標など誤解が生まれる表記はやめて、今週の目標として」。"""
    month = cfg["month_target"]["売上(万円)"]; act = cfg["month_actual"]["売上(万円)"]
    rows = cfg.get("budget_rows") or []
    weeks = max(1, int(rows[0]["weeks_left"])) if rows else 2
    remain = max(0.0, month - act)
    return {"month": month, "actual": act, "remain": remain, "weeks": weeks, "week": remain / weeks}


def goal_up(pdf, cfg, n):
    g = week_goal(cfg)
    month, act, remain, weeks, wk = g["month"], g["actual"], g["remain"], g["weeks"], g["week"]
    elapsed = cfg.get("month_elapsed") or 0
    fig = plt.figure(figsize=(W, H)); fig.patch.set_facecolor(NAVY)
    label = cfg["month_label"].split("（")[0]
    fig.text(0.06, 0.88, f"{label}の全社目標　{month:,.0f}万円", color="white", fontsize=36, fontweight="bold")
    fig.text(0.06, 0.80, "今週の目標を、全員で取りにいく。", color=GOLD, fontsize=20, fontweight="bold")
    fig.text(0.06, 0.66, "いまの売上（実質）", color="#C9D6E8", fontsize=15)
    fig.text(0.06, 0.55, f"{act:,.0f}", color="white", fontsize=72, fontweight="bold")
    fig.text(0.40, 0.575, "万円", color="white", fontsize=26, fontweight="bold")
    fig.text(0.06, 0.505, f"{cfg['month_label'].split('（')[1].rstrip('）')}　月の{elapsed*100:.0f}%が過ぎた時点", color="#C9D6E8", fontsize=14)
    # 今月の目標の進み具合
    card(fig, 0.06, 0.27, 0.88, 0.2, "#2A4A73")
    pct = act / month * 100 if month else 0
    fig.text(0.08, 0.425, f"今月の目標　{month:,.0f}万円", color="white", fontsize=20, fontweight="bold")
    ax = fig.add_axes([0.08, 0.31, 0.5, 0.06]); ax.set_facecolor("#1B3250")
    ax.barh([0], [100], color="#1B3250", height=1); ax.barh([0], [min(pct, 100)], color="#37C27C" if remain <= 0 else GOLD, height=1)
    ax.axvline(elapsed * 100, color="white", ls="--", lw=1.5); ax.set_xlim(0, 100); ax.set_ylim(-0.5, 0.5); ax.axis("off")
    fig.text(0.61, 0.34, f"達成率 {pct:.0f}%", color="white", fontsize=22, fontweight="bold", va="center")
    fig.text(0.92, 0.34, f"あと {remain:,.0f}万円" if remain > 0 else "達成！", color=GOLD, fontsize=22, fontweight="bold", ha="right", va="center")
    # 今週の目標
    card(fig, 0.06, 0.05, 0.88, 0.19, GOLD)
    fig.text(0.08, 0.185, "今週の目標", color=NAVY, fontsize=20, fontweight="bold")
    fig.text(0.08, 0.095, f"{wk:,.0f}万円", color=NAVY, fontsize=44, fontweight="bold", va="center")
    fig.text(0.92, 0.185, f"月末まであと{weeks}週", color=NAVY, fontsize=16, fontweight="bold", ha="right")
    fig.text(0.92, 0.10, f"残り {remain:,.0f}万円 ÷ {weeks}週" + ("　（ラスト1週も同じだけ）" if weeks > 1 else "　（ラスト1週）"), color=NAVY, fontsize=16, ha="right", va="center")
    fig.text(0.62, 0.62, "白い点線 ＝ 月の経過（いまの目安）", color="#C9D6E8", fontsize=13, ha="center")
    fig.text(0.62, 0.575, "線より先に出ているのが、いまのチーム", color=GOLD, fontsize=15, fontweight="bold", ha="center")
    fig.text(0.965, 0.03, str(n), color="#C9D6E8", fontsize=10, ha="right")
    save(pdf, fig)
    return n + 1


# ---------- 1c. 今週の周知（クローザー向け・アポインター向け・全員向けに分けて1ページ） ----------
def notice_page(pdf, n):
    """tools/shuuji/notice/<配信する水曜の日付>.json があるときだけ1ページ入れる（無ければ何も足さない）。
    今川さん指示 2026-11-18: 周知事項を1ページにまとめ、クローザー向けとアポインター向けを見やすく分ける。"""
    today = datetime.datetime.now(ZoneInfo("Asia/Tokyo")).date()
    wed = today + datetime.timedelta(days=(2 - today.weekday()) % 7)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notice", f"{wed.isoformat()}.json")
    if not os.path.exists(path):
        return n
    d = json.load(open(path, encoding="utf-8"))
    fig = slide(pdf, d.get("title", "今週の周知"), d.get("sub", ""), n)

    def column(x, w, label, color, groups, fs):
        card(fig, x, 0.22, w, 0.64, BG)
        fig.patches.append(plt.Rectangle((x, 0.80), w, 0.06, transform=fig.transFigure, color=color, zorder=-5))
        fig.text(x + 0.015, 0.83, label, color="white", fontsize=20, fontweight="bold", va="center")
        y = 0.775
        k = 1
        for g in groups:
            fig.text(x + 0.015, y, "■ " + g["head"], color=color, fontsize=fs + 1, fontweight="bold", va="top")
            y -= (fs + 5) * 1.35 / 72 / H
            for it in g["items"]:
                lines = textwrap.wrap(it, int((w - 0.05) * W * 72 / fs) - 2)
                fig.text(x + 0.015, y, f"{k}", color=color, fontsize=fs, fontweight="bold", va="top")
                fig.text(x + 0.035, y, "\n".join(lines), color=INK, fontsize=fs, va="top", linespacing=1.35)
                y -= (len(lines) * fs * 1.35 + 5) / 72 / H
                k += 1
            y -= 4 / 72 / H
    fs = 15
    column(0.03, 0.575, "クローザー向け", BLUE, d.get("closer", []), fs)
    column(0.625, 0.345, "アポインター向け", GREEN, d.get("appointer", []), fs)
    a = d.get("all")
    if a:
        card(fig, 0.03, 0.05, 0.94, 0.14, "#FFF4CC")
        fig.text(0.045, 0.165, a["head"], color="#8A6100", fontsize=16, fontweight="bold", va="top")
        t = a["text"] if isinstance(a["text"], list) else textwrap.wrap(a["text"], int(0.9 * W * 72 / 15))
        fig.text(0.045, 0.125, "\n".join(t), color=INK, fontsize=15, va="top", linespacing=1.4)
    save(pdf, fig)
    return n + 1


# ---------- 1d. アポ速報の時間帯（誰がどの時間帯に強いか） ----------
def appo_hours_page(pdf, n):
    """tools/shuuji/appo_hours/<配信する水曜の日付>.json があるときだけ1ページ入れる。
    今川さん指示 2026-11-18: LINE速報の送信時刻を、時間帯・担当者別に集計して、誰がどの時間帯に強いかを見えるように。
    形式: {"period","note","hours":{"11":{"安達":4,...},...}}（時間帯→メンバー→件数）。時刻は速報の送信時刻で、実際のアポ取得時刻ではない。"""
    today = datetime.datetime.now(ZoneInfo("Asia/Tokyo")).date()
    wed = today + datetime.timedelta(days=(2 - today.weekday()) % 7)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "appo_hours", f"{wed.isoformat()}.json")
    if not os.path.exists(path):
        return n
    d = json.load(open(path, encoding="utf-8"))
    hrs = sorted(int(h) for h in d["hours"])
    names = {}
    for h, m in d["hours"].items():
        for k, v in m.items():
            names[k] = names.get(k, 0) + v
    order = sorted(names, key=lambda k: -names[k])
    grid = [[d["hours"].get(str(h), {}).get(k, 0) for h in hrs] for k in order]
    total = sum(names.values())
    fig = slide(pdf, "アポ速報の時間帯　誰がどの時間帯に強いか", d["period"].replace("2026-", "").replace("-", "/"), n)
    # 左: ヒートマップ（行=メンバー、列=時間帯。色が濃いほど件数が多い）
    ax = fig.add_axes([0.075, 0.125, 0.50, 0.70])
    import numpy as np
    arr = np.array(grid, dtype=float)
    ax.imshow(arr, aspect="auto", cmap="Blues", vmin=0, vmax=max(arr.max(), 1) * 1.1)
    ax.set_xticks(range(len(hrs))); ax.set_xticklabels([f"{h}時" for h in hrs], fontsize=10)
    ax.set_yticks(range(len(order))); ax.set_yticklabels([f"{k}（{names[k]}）" for k in order], fontsize=10)
    ax.xaxis.tick_top(); ax.tick_params(length=0)
    for i, row in enumerate(grid):
        for j, v in enumerate(row):
            if v:
                ax.text(j, i, str(v), ha="center", va="center", fontsize=9, color="white" if v >= arr.max() * 0.5 else INK, fontweight="bold" if v >= 5 else "normal")
    for sp in ax.spines.values():
        sp.set_visible(False)
    fig.text(0.075, 0.1, "メンバー別の件数（色が濃いほど多い／名前の（　）は合計）", fontsize=10.5, color=SUB)
    # 右上: 時間帯ごとの全体の件数
    ax2 = fig.add_axes([0.66, 0.60, 0.31, 0.22])
    byh = [sum(d["hours"].get(str(h), {}).values()) for h in hrs]
    peak = max(byh)
    ax2.bar(range(len(hrs)), byh, color=[NAVY if v == peak else "#9DB7D5" for v in byh], width=0.7)
    for i, v in enumerate(byh):
        ax2.text(i, v + peak * 0.03, str(v), ha="center", fontsize=9, fontweight="bold" if v == peak else "normal")
    ax2.set_xticks(range(len(hrs))); ax2.set_xticklabels([f"{h}" for h in hrs], fontsize=9)
    ax2.set_yticks([]); ax2.set_ylim(0, peak * 1.2)
    for sp in ("top", "right", "left"):
        ax2.spines[sp].set_visible(False)
    fig.text(0.66, 0.855, "時間帯ごとの全体の件数（時）", fontsize=11, color=SUB)
    # 右下: 得意な時間帯（合計8件以上の人の、いちばん多い時間帯とその割合）
    card(fig, 0.66, 0.10, 0.31, 0.41, BG)
    fig.text(0.675, 0.485, "得意な時間帯（8件以上の人）", fontsize=12, fontweight="bold", color=INK, va="top")
    y = 0.44
    rows = []
    for k in order:
        if names[k] < 8:
            continue
        vals = grid[order.index(k)]
        top = sorted(range(len(hrs)), key=lambda j: -vals[j])[:2]
        rows.append((k, names[k], [(hrs[j], vals[j]) for j in top if vals[j]]))
    step = min(0.034, 0.36 / max(len(rows), 1))
    for k, t, tops in rows:
        txt = "・".join(f"{h}時台{v}件" for h, v in tops)
        fig.text(0.675, y, f"{k}", fontsize=11, fontweight="bold", color=NAVY, va="top")
        fig.text(0.73, y, txt, fontsize=10.5, color=INK, va="top")
        y -= step
    fig.text(0.03, 0.055, d["note"] + f"　確認できた件数は合計{total}件。", fontsize=9, color=RED)
    save(pdf, fig)
    return n + 1


# ---------- 2. 宣言の振り返り ----------
ROW_H, REVIEW_SPACE = 0.148, 0.74  # 答え合わせの1人分の最小の高さ／1ページに使える高さ（図の高さに対する割合）


def action_block(text):
    """先週の宣言は省略せず全文出す（今川さん指示 2026-10-21）。長い文は文字を小さくし、行の高さを伸ばす。
    戻り値: (折り返した文, 文字サイズ, 行の高さ)"""
    for fs, width, max_lines in ((12, 24, 3), (10.5, 27, 8), (9, 32, None)):
        lines = textwrap.wrap(text.replace("\n", " "), width)
        if max_lines is None or len(lines) <= max_lines:
            break
    rh = max(ROW_H, len(lines) * fs * 1.35 / 72 / H + 0.04)
    return "\n".join(lines), fs, rh


ISSUES = {}   # 個人スライドで出した「最優先の改善項目」を集めて、botの宣言登録で本人に見せる（weekly_issues.json）
# 代理店の並び＝参入順（今川さん指示 2026-12-16。従業員.md の代理店メンバー表の並びに合わせた。違うときはここを直す）。表にない代理店は最後
AGENCY_ORDER = ["自社E.L.P", "ピタサチ", "チーム虎春", "wanny", "TRYGROUP", "VIZZ", "ネクアス", "株式会社未来VISION", "NoMax株式会社", "REVRA Group", "WANTT"]


def agency_rank(a):
    return AGENCY_ORDER.index(a) if a in AGENCY_ORDER else len(AGENCY_ORDER)


def member_rank(mem, n):
    """代理店の中の並び＝役職（管理者）→クローザー→アポインター。同じなら名簿の順。"""
    return (mem[n].get("is_manager") != "yes", mem[n]["role"] != "closer", list(mem).index(n))


REVIEW_HIDDEN = {"今川"}  # 先週の宣言の振り返りに出さない人（2026-10-27 今川さん指示）


def review(pdf, members, mem, res, pdca, cfg, n):
    members = [m for m in members if m not in REVIEW_HIDDEN]
    heights = {m: action_block(pdca[m]["action"])[2] if (pdca.get(m) or {}).get("action") else ROW_H for m in members}
    pages, cur, used = [], [], 0.0
    for m in members:  # 宣言が長い人の行を高くした分、1ページに入る人数を減らす
        if cur and used + heights[m] > REVIEW_SPACE + 1e-9:
            pages.append(cur); cur, used = [], 0.0
        cur.append(m); used += heights[m]
    pages = pages + [cur] if cur else (pages or [[]])
    for pi, chunk in enumerate(pages):
        fig = slide(pdf, "① 先週の宣言の振り返り", cfg["week"] + (f"　{pi+1}/{len(pages)}" if len(pages) > 1 else ""), n); n += 1
        top = 0.84
        fig.text(0.035, top, "名前", fontsize=12, color=SUB); fig.text(0.16, top, "先週決めた宣言", fontsize=12, color=SUB)
        fig.text(0.56, top, "宣言した数字 → 実績（緑＝達成）", fontsize=12, color=SUB); fig.text(0.905, top, "評価", fontsize=12, color=SUB)
        y = top - 0.03
        for name in chunk:
            rh = heights[name]; y -= rh
            card(fig, 0.03, y + 0.008, 0.94, rh - 0.016, BG)
            fig.text(0.04, y + rh / 2 + (0.015 if (pdca.get(name) or {}).get("last_eval") else 0), name,
                     fontsize=17, fontweight="bold", va="center", color=INK)
            plan = pdca.get(name)
            if plan and plan.get("last_eval"):
                fig.text(0.04, y + rh / 2 - 0.035, f"前回の評価 {plan['last_eval']}", fontsize=11, va="center",
                         color=RED if plan["last_eval"] == "×" else SUB)
            if not plan or not plan.get("action"):
                why = (plan or {}).get("missing_reason") or "記録なし"
                fig.text(0.16, y + rh / 2, f"データがありません\n理由：{why}\n→ MTの最初に口頭で先週の宣言を確認", fontsize=11.5,
                         color=RED, va="center", linespacing=1.4)
            else:
                text, fs, _ = action_block(plan["action"])
                fig.text(0.16, y + rh / 2, text, fontsize=fs, va="center", color=INK, linespacing=1.35)
                for j, (lab, t, a, ok) in enumerate(target_check(mem[name]["role"], plan, res[name])):
                    x = 0.56 + j * 0.083
                    card(fig, x, y + rh / 2 - (ROW_H - 0.06) / 2, 0.077, ROW_H - 0.06, "#E3F2EA" if ok else "#FBE3E3")
                    fig.text(x + 0.0385, y + rh / 2 + 0.018, lab, fontsize=10, ha="center", color=SUB)
                    fig.text(x + 0.0385, y + rh / 2 - 0.022, f"{t}→{a}", fontsize=13, ha="center", fontweight="bold",
                             color=GREEN if ok else RED)
            fig.text(0.92, y + rh / 2, "◎ ○ ×", fontsize=16, ha="center", va="center", color=LINE)
        fig.text(0.035, 0.03, "◎ やった＋数字が良くなった　○ やったが数字はまだ　× やらなかった（2週続けて×ならリーダーと1対1）",
                 fontsize=12, color=SUB)
        save(pdf, fig)
    return n


# ---------- 3. チームの数字 ----------
def team(pdf, agency, members, mem, res, cfg, all_tot, n):
    fig = slide(pdf, "① チームの数字", cfg["week"], n)
    ag, _ = B.agency_totals(res, mem, cfg)
    tot = all_tot if agency == ALL else ag.get(agency, [0] * 6)[:5]
    fig.text(0.035, 0.83, f"{agency}の先週の実績（{len(members)}名）", fontsize=15, fontweight="bold", color=INK)
    wk = cfg["last_monday"].isoformat()
    ms = set(members)
    own = sum(1 for d in (cfg.get("closer_rows") or []) if d["week_start"] == wk and d["closer"] in ms and d.get("own") == "1")
    other = sum(1 for d in (cfg.get("closer_rows") or []) if d["week_start"] == wk and d["closer"] in ms and d.get("own") != "1")
    for i, (lab, v) in enumerate(zip(B.METRICS, tot)):
        x = 0.035 + i * 0.19
        card(fig, x, 0.6, 0.175, 0.2, BG)  # 売上は実質売上（キャンセル差し引き後）
        if i == 2:   # 商談＝クローザーとして打った数（自アポ・他アポ別）。商談作成数（アポインターとして商談につなげた数）は個人ページに出す
            lab = "商談数"
            fig.text(x + 0.0875, 0.615, f"自アポ {own}件／他アポ {other}件", fontsize=10.5, ha="center", color=BLUE, fontweight="bold")
        fig.text(x + 0.0875, 0.75, lab, fontsize=13, ha="center", color=SUB)
        fig.text(x + 0.0875, 0.645, f"{v:,.0f}" if lab != "売上(万円)" else f"{v:,.1f}", fontsize=34,
                 ha="center", fontweight="bold", color=NAVY)
    fig.text(0.035, 0.535, f"訪問→アポ率 {B.rate(tot[1], tot[0])}%　　商談→契約率 {B.rate(tot[3], tot[2])}%",
             fontsize=15, color=BLUE, fontweight="bold")
    fig.text(0.965, 0.535, "商談数＝クローザーとして打った数（自アポ＋他アポ）／商談作成数＝アポインターとして商談につなげた数（個人ページ）",
             fontsize=9, color=SUB, ha="right")
    axm = fig.add_axes([0.05, 0.08, 0.4, 0.33]); axw = fig.add_axes([0.55, 0.08, 0.4, 0.33])
    B.draw_progress(axm, axw, cfg, all_tot, fs=1.5)
    fig.text(0.035, 0.46, "全社の進捗（赤い線＝今日の時点で届いていたい位置）", fontsize=13, color=SUB)
    save(pdf, fig)
    return n + 1


# ---------- 3b. 売上 直近4週との比較 ----------
def history_avg(weeks):
    """先週より前の週のうち、実績DBに行がある週だけの平均（稼働前・未入力の週は外す）。無ければNone"""
    past = [s for s, d in weeks[:-1] if d > 0]
    return (sum(past) / len(past), len(past)) if past else (None, 0)


PCT_MIN_AVG = 50  # 平均がこれ未満の週と比べた「%」は、少しの差で何千%にもなり意味がないので、増減（万円）で出す


def delta_text(last, avg):
    """先週と直近の平均の差。平均が小さいときは%ではなく万円の増減で出す。(文字, 色)"""
    if avg is None: return "比較なし", SUB
    diff = last - avg
    col = SUB if abs(diff) < 0.05 else (GREEN if diff > 0 else RED)
    if avg >= PCT_MIN_AVG:
        return f"{diff / avg * 100:+.0f}%（{diff:+,.0f}万）", col
    return f"{diff:+,.0f}万", col


def sales_bars(fig, rect, title, ws, weeks, cfg):
    """週ごとの売上の棒グラフ。先週だけ濃い色、直近の平均を金色の破線で出す。(平均, 平均に使った週数, 先週)を返す"""
    avg, k = history_avg(ws)
    ax = fig.add_axes(rect)
    bars = ax.bar(range(len(ws)), [s for s, _ in ws], color=[LINE] * (len(ws) - 1) + [NAVY], width=0.62)
    for b, (v, d) in zip(bars, ws):
        ax.text(b.get_x() + b.get_width() / 2, max(b.get_height(), 0), f"{v:,.0f}" if d else "行なし", ha="center",
                va="bottom", fontsize=13, color=INK if d else SUB, fontweight="bold")
    if avg is not None:
        ax.axhline(avg, color=GOLD, ls="--", lw=2)
        ax.text(len(ws) - 0.5, avg, f" 平均{avg:,.0f}", color=GOLD, fontsize=12, va="bottom", ha="right", fontweight="bold")
    ax.set_xticks(range(len(ws)))
    ax.set_xticklabels([f"{int(w[5:7])}/{int(w[8:])}〜" for w in weeks[:-1]] + ["先週"], fontsize=12)
    ax.set_ylabel("売上（万円）", fontsize=11); ax.spines[["top", "right"]].set_visible(False)
    ax.set_ylim(min(0, min(s for s, _ in ws) * 1.3), max([s for s, _ in ws] + [avg or 0, 1]) * 1.2)
    fig.text(rect[0], rect[1] + rect[3] + 0.07, title, fontsize=15, fontweight="bold", color=INK)
    dt, col = delta_text(ws[-1][0], avg)
    msg = (f"直近{k}週の平均{avg:,.0f}万 → 先週{ws[-1][0]:,.0f}万\n（{dt}）" if avg is not None
           else f"先週{ws[-1][0]:,.0f}万（比べる週がまだありません）")
    fig.text(rect[0], rect[1] - 0.15, msg, fontsize=15, fontweight="bold", color=col, linespacing=1.3)


def sales_history(pdf, agency, members, mem, cfg, n):
    """週次MTは全体の数字を見る場。個人の直近4週はリッチメニューから各自が見る（kpi.pyの「推移」）。"""
    hist, weeks = cfg.get("weekly_sales"), cfg.get("history_weeks")
    if not hist or not weeks:
        return n
    fig = slide(pdf, "① 売上 直近4週との比較", cfg["week"], n)
    zero = [(0.0, 0)] * len(weeks)
    if agency == ALL:  # 全社版: 全社の推移＋代理店別の表
        sales_bars(fig, [0.06, 0.24, 0.42, 0.5], "全社の週ごとの売上（万円）", hist.get(("agency", "全社"), zero), weeks, cfg)
        names = [a for a in dict.fromkeys(m["agency"] for m in mem.values()) if ("agency", a) in hist]
        x0, top = 0.56, 0.8
        fig.text(x0, top, "代理店", fontsize=12, color=SUB)
        for x, t in ((0.75, "直近の平均"), (0.85, "先週"), (0.93, "平均比")):
            fig.text(x, top, t, fontsize=12, color=SUB, ha="center")
        rh = min(0.075, 0.66 / max(len(names), 1))
        for i, name in enumerate(names):
            y = top - 0.03 - (i + 1) * rh; ws = hist[("agency", name)]
            a, kk = history_avg(ws); dt, col = delta_text(ws[-1][0], a)
            card(fig, x0 - 0.01, y + 0.006, 0.42, rh - 0.012, BG)
            fig.text(x0, y + rh / 2, name, fontsize=14, fontweight="bold", va="center", color=INK)
            fig.text(0.75, y + rh / 2, "—" if a is None else f"{a:,.1f}", fontsize=14, va="center", ha="center", color=INK)
            fig.text(0.85, y + rh / 2, f"{ws[-1][0]:,.1f}", fontsize=14, va="center", ha="center", color=INK, fontweight="bold")
            fig.text(0.93, y + rh / 2, dt, fontsize=14, va="center", ha="center", color=col, fontweight="bold")
    else:  # 代理店版: 自社の推移と全社の推移を並べる
        sales_bars(fig, [0.06, 0.24, 0.38, 0.5], f"{agency}の週ごとの売上（万円）", hist.get(("agency", agency), zero), weeks, cfg)
        sales_bars(fig, [0.56, 0.24, 0.38, 0.5], "全社の週ごとの売上（万円）", hist.get(("agency", "全社"), zero), weeks, cfg)
    fig.text(0.035, 0.035, "売上＝キャンセルを引いた実質売上（万円）。後からクーリングオフ等が出ると過去の週も減る。"
             "平均は実績DBに行がある週だけで計算", fontsize=10.5, color=SUB)
    save(pdf, fig)
    return n + 1


# ---------- 4. 全社ランキング（表彰台） ----------
RANK_MIN_FACE = 20  # 対面→アポ率ランキングの対象（対面がこれ未満の人は率がぶれるので外す）


RANK_APPO_HIDDEN = {"今川"}  # アポを回らない人は、アポ数ランキングから外す。岡野・柚木・門田は入れる（2026-10-27 今川さん指示）


def ranking_categories(mem, res):
    field = [n for n in res if n not in RANK_APPO_HIDDEN]
    appointers = [n for n in field if mem[n]["role"] == "appointer"]
    closers = [n for n in res if mem[n]["role"] == "closer"]
    return [
        ("アポ数", "件", [(n, res[n]["appo"]) for n in field]),
        # 訪問→アポ率は数を追うほど下がるため、対面→アポ率で比べる（2026-10-21 週次MTの決定）
        ("対面→アポ率", "%", [(n, round(res[n]["appo"] / res[n]["face"] * 100, 1)) for n in appointers if res[n]["face"] >= RANK_MIN_FACE]),
        ("契約数", "件", [(n, res[n]["win"]) for n in closers]),
        ("売上", "万円", [(n, round(res[n]["sales"], 1)) for n in res]),
    ]


def podium(fig, x, y, w, h, title, unit, rows, mem, agency):
    card(fig, x, y, w, h, BG)
    fig.text(x + 0.015, y + h - 0.05, title, fontsize=18, fontweight="bold", color=NAVY)
    rows = sorted([r for r in rows if r[1] > 0], key=lambda r: -r[1])
    if not rows:
        fig.text(x + w / 2, y + h / 2, "該当者なし", fontsize=14, color=SUB, ha="center"); return
    # 同点は同順位。3位までに入る人を全員出す（最大5名）
    ranked, rank = [], 0
    for i, (nm, v) in enumerate(rows):
        if i == 0 or v != rows[i - 1][1]:
            rank = i
        if rank >= 3 or len(ranked) >= 5:
            break
        ranked.append((rank, nm, v))
    lh = (h - 0.09) / max(3, len(ranked))
    for i, (rk, nm, v) in enumerate(ranked):
        cy = y + h - 0.1 - i * lh - lh / 2 + 0.02
        col, lab = MEDALS[rk]
        ax = fig.add_axes([x + 0.012, cy - 0.032, 0.036, 0.064]); ax.axis("off"); ax.set_xlim(0, 1); ax.set_ylim(0, 1)
        ax.add_patch(Circle((0.5, 0.5), 0.48, color=col)); ax.text(0.5, 0.5, str(rk + 1), ha="center", va="center", fontsize=17, color="white", fontweight="bold")
        size = (24 if rk == 0 else 19) if len(ranked) <= 3 else 16
        fig.text(x + 0.058, cy, nm, fontsize=size, fontweight="bold", va="center", color=INK)
        fig.text(x + 0.19, cy, mem[nm]["agency"], fontsize=11, va="center",
                 color=GOLD if mem[nm]["agency"] == agency else SUB, fontweight="bold" if mem[nm]["agency"] == agency else "normal")
        fig.text(x + w - 0.015, cy, f"{v:,.1f}{unit}" if unit != "件" else f"{int(v)}{unit}", fontsize=size, ha="right",
                 va="center", fontweight="bold", color=col if rk == 0 else NAVY)


def ranking(pdf, mem, res, agency, cfg, n):
    fig = slide(pdf, "② 全社ランキング", cfg["week"] + "　全代理店の個人", n)
    cats = ranking_categories(mem, res)
    for i, (t, u, rows) in enumerate(cats):
        podium(fig, 0.035 + (i % 2) * 0.47, 0.08 + (1 - i // 2) * 0.4, 0.455, 0.38, t, u, rows, mem, agency)
    fig.text(0.035, 0.03, f"対面→アポ率は対面{RANK_MIN_FACE}件以上のアポインターが対象　／　金色の代理店名＝自社のメンバー", fontsize=11, color=SUB)
    save(pdf, fig)
    return n + 1


# ---------- 5. 宣言達成者＋代理店ランキング ----------
def achievers(pdf, mem, res, pdca, cfg, n):
    fig = slide(pdf, "③ 宣言達成者　＆　代理店ランキング", cfg["week"], n)
    done = []
    for nm, plan in pdca.items():
        if nm not in res:
            continue
        chk = target_check(mem[nm]["role"], plan, res[nm])
        if chk and all(c[3] for c in chk):
            done.append(nm)
    card(fig, 0.035, 0.08, 0.44, 0.74, "#FFF8E1")
    fig.text(0.055, 0.76, "宣言した数字を全部クリア", fontsize=19, fontweight="bold", color=GOLD)
    fig.text(0.055, 0.715, "先週のMTで宣言した目標（訪問・アポ・商談・契約）を全部達成した人", fontsize=11, color=SUB)
    if done:
        for i, nm in enumerate(done[:10]):
            fig.text(0.07 + (i % 2) * 0.2, 0.62 - (i // 2) * 0.1, nm, fontsize=22, fontweight="bold", color=INK)
            fig.text(0.07 + (i % 2) * 0.2, 0.585 - (i // 2) * 0.1, mem[nm]["agency"], fontsize=10, color=SUB)
    else:
        fig.text(0.255, 0.45, "今週はまだいません\n次に名前が載るのは誰？", fontsize=18, ha="center", color=SUB, linespacing=1.6)
    ag, _ = B.agency_totals(res, mem, cfg)
    names = list(ag)
    for i, (idx, lab) in enumerate([(3, "1人当たり契約数"), (4, "1人当たり売上（万円）")]):
        ax = fig.add_axes([0.62, 0.5 - i * 0.4, 0.34, 0.27])
        vals = sorted(((round(ag[a][idx] / ag[a][5], 1), a) for a in names))
        ax.barh([f"{a}（{ag[a][5]}名）" for _, a in vals], [v for v, _ in vals],
                color=[BLUE] * (len(vals) - 1) + [GOLD])
        for y, (v, _) in enumerate(vals):
            ax.text(v, y, f" {v:,.1f}", va="center", fontsize=13, fontweight="bold")
        ax.set_title(lab, fontsize=15, loc="left", fontweight="bold")
        ax.set_xlim(0, (max(v for v, _ in vals) or 1) * 1.3); ax.tick_params(labelsize=12)
        for s in ("top", "right"): ax.spines[s].set_visible(False)
    save(pdf, fig)
    return n + 1


# ---------- 6. 個人スライド ----------
def hw_wrap(text):
    """宣言の全文を、1人1枚の上段に収まる大きさで折り返す。戻り値: (折り返した文, 文字サイズ, 行数)"""
    for fs, width in ((12, 30), (10.5, 35), (9.5, 39), (8.5, 44)):   # 右の◎○×・目標の4つの箱（x=0.6〜）に重ならない幅
        lines = textwrap.wrap(text.replace("\n", " "), width)
        if len(lines) * fs * 1.35 / 72 / H <= 0.13:
            break
    return "\n".join(lines), fs, len(lines)


def _person_page(pdf, name, mem, res, pdca, cfg, n, closer_view=False):
    """1人1枚：上段に「先週の宣言の振り返り」、下段にKPI（平均比・最優先の改善項目・4つの質問）をまとめる
    （2026-11-03 今川さん指示:「宣言がズラーっと並んでからKPIがズラーっと並ぶ出力はやめる」）。
    データのない人は、この関数ではなく no_data_page に1ページでまとめる。"""
    role = mem[name]["role"]; is_mgr = mem[name].get("is_manager") == "yes"
    tname = "アポインター" if role == "appointer" else "クローザー兼アポインター（アポ側・クロ側）"
    fig = slide(pdf, f"④ {name}　（{tname}）", cfg["week"], n)
    r = res[name]
    # --- 上段: 先週の宣言の振り返り（今川さんは出さない） ---
    top, strip_h = 0.86, 0.0
    if name not in REVIEW_HIDDEN:
        plan = pdca.get(name) or {}
        strip_h = 0.17
        text = fs = None
        if plan.get("action"):
            text, fs, nl = hw_wrap(plan["action"])
            strip_h = max(strip_h, nl * fs * 1.35 / 72 / H + 0.06)
        y0 = top - strip_h
        card(fig, 0.03, y0, 0.94, strip_h, BG)
        fig.text(0.04, top - 0.03, "先週の宣言の振り返り", fontsize=12, color=SUB, va="top")
        if plan.get("last_eval"):
            fig.text(0.04, top - 0.075, f"前回の評価 {plan['last_eval']}", fontsize=11, va="top",
                     color=RED if plan["last_eval"] == "×" else SUB)
        if text:
            fig.text(0.2, y0 + strip_h / 2, text, fontsize=fs, va="center", color=INK, linespacing=1.35)
            for j, (lab, t, a, ok) in enumerate(target_check(role, plan, r)):
                x = 0.6 + j * 0.067
                card(fig, x, y0 + strip_h / 2 - 0.05, 0.061, 0.1, "#E3F2EA" if ok else "#FBE3E3")
                fig.text(x + 0.0305, y0 + strip_h / 2 + 0.02, lab, fontsize=9, ha="center", color=SUB)
                fig.text(x + 0.0305, y0 + strip_h / 2 - 0.02, f"{t}→{a}", fontsize=11.5, ha="center", fontweight="bold",
                         color=GREEN if ok else RED)
        else:
            why = plan.get("missing_reason") or "記録なし"
            fig.text(0.2, y0 + strip_h / 2, f"宣言のデータがありません　理由：{why}\n→ MTの最初に口頭で先週の宣言を確認", fontsize=11.5,
                     color=RED, va="center", linespacing=1.4)
        fig.text(0.92, y0 + strip_h / 2, "◎ ○ ×", fontsize=15, ha="center", va="center", color=LINE)
    if closer_view:   # クローザーは、アポ側とクロ側を1ページにまとめた表示（closer_page.py。2026-12-09 今川さん指示）。アポインターもアポ側だけ同じ作り（2026-12-16）
        CP.body(fig, sys.modules[__name__], name, mem, res, cfg, top - strip_h - 0.015, both=(role != "appointer"))
        save(pdf, fig)
        return n + 1
    # 下段（KPI）は、元の配置（高さ0.08〜0.82）を、上段を除いた残りの高さに縮めて置く
    k = (top - strip_h - (0.02 if strip_h else 0.04) - 0.05) / 0.74
    Y = lambda y: 0.05 + (y - 0.08) * k
    grp_all = [res[m] for m in res if mem[m]["role"] == role]
    grp_act = [res[m] for m in res if mem[m]["role"] == role and mem[m].get("is_manager") != "yes"] or grp_all
    rows, worst = [], None
    for sp in B.rows_spec(role, is_mgr):
        if sp[2] != "r" or sp[5] or not sp[6]:
            continue
        grp = grp_act if sp[0] == "活動量（実数）" or sp[1].startswith(("訪問", "在宅", "対面", "対象", "対話")) else grp_all
        v, av = B._val(r, sp), B._avg(grp, sp)
        if v is None or not av or r[sp[4]] < 3:
            continue
        rows.append((sp[1], v, av))
        if worst is None or v / av < worst[1] / worst[2]:
            worst = (sp[1], v, av)
    # 左: 平均を100とした通過率のバー
    ax = fig.add_axes([0.19, Y(0.12), 0.36, 0.66 * k])
    if rows:
        labs = [x[0] for x in rows][::-1]; ratios = [x[1] / x[2] * 100 for x in rows][::-1]
        cols = [RED if v < 70 else ("#E8A33D" if v < 90 else (GREEN if v > 110 else BLUE)) for v in ratios]
        ax.barh(labs, ratios, color=cols, height=0.6)
        ax.axvline(100, color=INK, lw=1.2, ls="--"); ax.text(100, -0.75, "全体平均", fontsize=10, ha="center", va="top")
        for y, (v, rr) in enumerate(zip(ratios, [x for x in rows][::-1])):
            ax.text(v + 2, y, f"{rr[1]:.1f}%（平均{rr[2]:.1f}%）", va="center", fontsize=11)
        ax.set_xlim(0, max(160, max(ratios) * 1.45)); ax.set_ylim(-1.2, max(len(labs), 5) - 0.4)
        ax.set_xticks([]); ax.tick_params(labelsize=11)
    else:
        ax.axis("off"); ax.text(0.5, 0.5, "母数が少なく比較できません", ha="center", fontsize=14, color=SUB)
    ax.set_title("通過率（点線＝全体平均）　赤＝平均の70%未満　黄＝90%未満", fontsize=12, loc="left", color=SUB, pad=10)
    for sp_ in ("top", "right"): ax.spines[sp_].set_visible(False)
    # 右上: 実数
    keys = ([("訪問", "visits"), ("アポ", "appo")] if not is_mgr else []) + [("商談", "meet"), ("契約", "win"), ("売上", "sales")]
    for i, (lab, key) in enumerate(keys):
        x = 0.6 + i * (0.365 / len(keys))
        card(fig, x, Y(0.66), 0.365 / len(keys) - 0.008, 0.16 * k, BG)
        fig.text(x + 0.365 / len(keys) / 2 - 0.004, Y(0.78), lab, fontsize=12, ha="center", color=SUB)
        split = key == "meet" and mem[name]["role"] == "closer"   # クローザーの商談数は、自アポ・他アポの内訳まで出す（今川さん指示 2026-11-11）
        fig.text(x + 0.365 / len(keys) / 2 - 0.004, Y(0.705 if split else 0.69), f"{r[key]:,.0f}" if key != "sales" else f"{r[key]:,.1f}",
                 fontsize=22, ha="center", fontweight="bold", color=NAVY)
        if split:
            fig.text(x + 0.365 / len(keys) / 2 - 0.004, Y(0.672), f"自{r['meet_own']:.0f}＋他{r['meet_other']:.0f}",
                     fontsize=11, ha="center", color=BLUE, fontweight="bold")
    # 右中: 最優先の改善項目（平均の90%未満が無い人は「伸ばすならここ」）
    levers = B.growth_levers(name, res, mem) if not (worst and worst[1] / worst[2] < 0.9) else []
    if worst and worst[1] / worst[2] < 0.9:
        ISSUES[name] = {"kind": "low", "label": worst[0], "mine": round(worst[1], 1), "avg": round(worst[2], 1), "role": role}
        sp_w = next((sp for sp in B.rows_spec(role, is_mgr) if sp[1] == worst[0]), None)   # この項目がいちばん高い人（真似する相手）
        if sp_w:
            peers = [x for x in res if mem[x]["role"] == role and x != name]
            if sp_w[1] in B.ACTIVITY_RATES:
                peers = [x for x in peers if mem[x].get("is_manager") != "yes"]
            min_den = 20 if sp_w[1] in B.ACTIVITY_RATES else 3
            cands = [(B._val(res[x], sp_w), x) for x in peers if res[x][sp_w[4]] >= min_den and B._val(res[x], sp_w) is not None]
            if cands:
                tv, tn = max(cands)
                ISSUES[name].update({"top_name": tn, "top_rate": round(tv, 1)})
    elif levers:
        ISSUES[name] = {"kind": "grow", "label": levers[0][0], "mine": round(levers[0][1], 1), "top": round(levers[0][2], 1), "role": role}
    else:
        ISSUES[name] = {"kind": "none", "role": role}
    card(fig, 0.6, Y(0.38), 0.365, 0.24 * k, "#FBE3E3" if worst and worst[1] / worst[2] < 0.9 else "#E3F2EA")
    if levers:
        lv = levers[0]
        fig.text(0.615, Y(0.575), "改善項目なし ▶ 伸ばすならここ", fontsize=12, color=GREEN, fontweight="bold")
        fig.text(0.615, Y(0.5), lv[0], fontsize=22, fontweight="bold", color=INK)
        if lv[6] == "率":
            fig.text(0.615, Y(0.45), f"{lv[1]:.1f}% → トップ {lv[2]:.1f}%（{lv[3]}）", fontsize=12, color=INK)
        elif lv[6] == "量":
            fig.text(0.615, Y(0.45), f"{lv[1]:.0f}件 → トップ {lv[2]:.0f}件（{lv[3]}）", fontsize=12, color=INK)
        else:
            fig.text(0.615, Y(0.45), f"率も量も全社トップ。1割増：{lv[1]:.0f}→{lv[2]:.0f}件", fontsize=12, color=INK)
        fig.text(0.615, Y(0.405), f"先週の数字なら {lv[5]} +{lv[4]:.1f}件", fontsize=13, fontweight="bold", color=GREEN)
    elif worst:
        fig.text(0.615, Y(0.575), "最優先の改善項目", fontsize=12, color=SUB)
        fig.text(0.615, Y(0.48), worst[0], fontsize=24, fontweight="bold", color=INK)
        fig.text(0.615, Y(0.415), f"自分 {worst[1]:.1f}%　／　平均 {worst[2]:.1f}%（平均の{worst[1]/worst[2]*100:.0f}%）", fontsize=12, color=INK)
    else:
        fig.text(0.615, Y(0.575), "最優先の改善項目", fontsize=12, color=SUB)
        fig.text(0.615, Y(0.47), "数字を見て、自分で1つ決める", fontsize=17, fontweight="bold", color=INK)
    # 右下: リーダーの4つの質問
    card(fig, 0.6, Y(0.08), 0.365, 0.27 * k, "white", LINE, 1.2)
    qs = (["1. 平均より高い項目は、何が効いている？", "2. 「伸ばすならここ」を上げるには何を変える？", "3. 今週、何を変える？（いつ・誰と・何を）", "4. 数字の目標は？"]
          if levers else
          ["1. 一番低い項目はどれ？", "2. なぜ低いと思う？（価格で止めない）", "3. 今週、何を変える？（いつ・誰と・何を）", "4. 数字の目標は？"])
    fig.text(0.615, Y(0.31), "この順番で聞く", fontsize=11, color=SUB)
    for i, q in enumerate(qs):
        fig.text(0.615, Y(0.255) - i * 0.045 * k, q, fontsize=13, color=INK)
    save(pdf, fig)
    return n + 1


class _Null:
    """課題（ISSUES）を集めるためだけに従来の個人ページを一度描く（ページには出さない）"""
    def savefig(self, fig):
        pass


def person(pdf, name, mem, res, pdca, cfg, n):
    """個人ページ。クローザー（管理メインの人を除く）は、アポ側とクロ側を1ページにまとめた版（closer_page.py）。"""
    return CP.page(pdf, sys.modules[__name__], name, mem, res, pdca, cfg, n)   # 課題（weekly_issues.json）もここで集める


SHARE_ITEMS = [
    ("① 掃除の人員不足は、早急に改善します", [
        "経費・案件数・人員の関係で、同じ時間のアポは1人の掃除担当が回ることが多い状況です。",
        "アポインターは、9時・10時…と時間をずらして取りましょう。",
        "掃除は地域一斉の案内のため、時間が多少前後することも事前に伝えて了承をもらうと、キャンセル・リスケが減ります。伝え方ひとつで印象が変わります。",
        "関東と東海を行き来するメンバーは、今週の予定を教えてください（その週のクローザーの人数を全体で共有したいため）。"]),
    ("② MUSE × Googleカレンダー連携", [
        "連携すると、自分の案件の後追い通知が届き、対応の漏れが減ります。ぜひ試してください。"]),
    ("③ Safie（セーフィー）カメラ", [
        "いまは関東だけにあります。首にかけてアポを回ると、お客様とのやりとりが撮影され、アポの質が分かります。",
        "新しく入った方を中心に回して使い、スキル向上に活かしましょう。東海・関西にも1台ずつ導入予定です。"]),
    ("④ 終礼で、先の案件を自分で確認する", [
        "明日・2日後・今週の案件を各自で見て、自分の案件の進み具合を追う癖をつけましょう。",
        "漏れなく対応できることも、営業マンとしてのスキルです。"]),
    ("⑤ 関係者へのリスペクト", [
        "人数が増え、ハウクリ業者・施工業者・他の代理店など、関わる人が増えています。協力してくださる業者様も誇りを持って仕事をしています。",
        "相手の気持ちに立った、マメな連絡・報告・案件の依頼、動いてもらうことへの感謝は基本です。自分たちだけでできる仕事ではありません。",
        "報告・連絡は、誰が見ても分かるように、敬意をもって行う習慣をつけましょう。"]),
]


def share_page(pdf, cfg, n):
    """個人の結果の最後に付ける「今川からの共有事項」（2026-12-16 今川さん指示。各代理店のスライドにも入れる）。"""
    fig = slide(pdf, "⑤ 今川からの共有事項", cfg["week"], n)
    cols = [(0.03, [0, 1, 2]), (0.515, [3, 4])]
    heights = {0: 0.40, 1: 0.12, 2: 0.17, 3: 0.17, 4: 0.30}
    for x0, idxs in cols:
        y = 0.85
        for i in idxs:
            title, lines = SHARE_ITEMS[i]
            body = "\n".join(textwrap.fill("・" + t, 34, subsequent_indent="　") for t in lines)
            nl = body.count("\n") + 1
            h = 0.075 + nl * 0.0295
            card(fig, x0, y - h, 0.455, h, BG)
            fig.text(x0 + 0.012, y - 0.03, title, fontsize=13.5, fontweight="bold", color=NAVY, va="center")
            fig.text(x0 + 0.012, y - 0.055, body, fontsize=10.5, color=INK, va="top", linespacing=1.4)
            y -= h + 0.02
    save(pdf, fig)
    return n + 1


def no_data_page(pdf, names, mem, pdca, cfg, n):
    """日報（実績DB）が先週1日分もない人を、1ページにまとめる（2026-11-03 今川さん指示）。"""
    if not names:
        return n
    fig = slide(pdf, "④ データがないメンバー", cfg["week"], n)
    fig.text(0.035, 0.84, "先週の日報（実績DB）が1日分もありません。MTでは口頭で先週の動きと宣言を確認する", fontsize=13, color=RED)
    gap = min(0.14, 0.72 / len(names))
    for i, nm in enumerate(names):
        y = 0.76 - (i + 1) * gap
        card(fig, 0.03, y + 0.006, 0.94, gap - 0.012, BG)
        role = "アポインター" if mem[nm]["role"] == "appointer" else "クローザー"
        fig.text(0.04, y + gap / 2, f"{nm}", fontsize=16, fontweight="bold", va="center", color=INK)
        fig.text(0.04, y + gap / 2 - 0.035, role, fontsize=9, va="center", color=SUB)
        plan = pdca.get(nm) or {}
        if plan.get("action"):
            fig.text(0.2, y + gap / 2, "先週の宣言：" + textwrap.fill(plan["action"].replace("\n", " "), 70), fontsize=10, va="center", color=INK)
        else:
            fig.text(0.2, y + gap / 2, f"理由：{plan.get('missing_reason') or '日報・宣言とも記録なし'}", fontsize=10.5, va="center", color=RED)
    save(pdf, fig)
    return n + 1


# ---------- 7. みんなの学び ----------
def learnings_picked(pdf, mem, n, agency):
    """先週のみんなの学び（厳選版）。tools/shuuji/learnings_pick/<配信する水曜の日付>.json があるときだけ使う。
    今川さん指示 2026-11-18:「当たり前のことより、今後の参考になる共有・コアな共有・当たり前だけど大切な共有に絞る」。
    学び・共有ログDBの先週分から選んで書いた、3つの区分（コア／今後の参考／当たり前だけど大切）。
    代理店別の資料には、その代理店のメンバーが出した学びだけを出す。使えたら新しいページ番号を、使わなければNoneを返す。"""
    today = datetime.datetime.now(ZoneInfo("Asia/Tokyo")).date()
    wed = today + datetime.timedelta(days=(2 - today.weekday()) % 7)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "learnings_pick", f"{wed.isoformat()}.json")
    if not os.path.exists(path):
        return None
    d = json.load(open(path, encoding="utf-8"))
    colors = {"navy": NAVY, "teal": TEAL, "orange": "#D9822B"}
    secs = []
    for sec in d["sections"]:
        items = [it for it in sec["items"] if agency == ALL or any(mem.get(w, {}).get("agency") == agency for w in it["who"])]
        if items:
            secs.append((sec, items))
    if not secs:
        return n   # この代理店のメンバーの学びは今週の厳選に入っていない（ページなし）
    fig = slide(pdf, "⑤ " + d.get("title", "先週のみんなの学び"), d.get("sub", ""), n)
    k = len(secs)
    GAP = 0.012
    widths = [0.44 if i == 0 else 0.27 for i in range(k)] if k == 3 else [(0.94 - GAP * (k - 1)) / k] * k
    scale = 0.94 / (sum(widths) + GAP * (k - 1))
    widths = [w * scale for w in widths]
    # 3列とも同じ文字サイズにそろえる（全部が収まる最大のサイズを、列ごとに調べて、いちばん小さい値を使う）
    def fit(items, w, sc):
        hs, cards = 0, []
        for it in items:
            hfs, bfs = 13 * sc, 11 * sc
            hl = textwrap.wrap(it["head"], int((w - 0.025) * W * 72 / hfs))
            bl = textwrap.wrap(it["body"], int((w - 0.025) * W * 72 / bfs))
            h = 0.045 + (len(hl) * hfs * 1.35 + len(bl) * bfs * 1.4) / 72 / H + 0.02
            cards.append((it, hl, bl, hfs, bfs, h)); hs += h
        return hs, cards
    best = 9.9
    for (sec, items), w in zip(secs, widths):
        avail = 0.74 - GAP * (len(items) - 1)
        for sc in (1.1, 1.05, 1.0, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7):
            if fit(items, w, sc)[0] <= avail:
                break
        best = min(best, sc)
    x = 0.03
    for (sec, items), w in zip(secs, widths):
        col = colors.get(sec.get("color"), NAVY)
        fig.patches.append(plt.Rectangle((x, 0.80), w, 0.075, transform=fig.transFigure, color=col, zorder=-5))
        fig.text(x + 0.012, 0.8375, sec["label"], color="white", fontsize=15.5, fontweight="bold", va="center")
        avail = 0.74 - GAP * (len(items) - 1)
        hs, cards = fit(items, w, best)
        extra = max(0.0, avail - hs) / len(items)   # 余った高さは各カードに均等に配る
        y = 0.79
        for it, hl, bl, hfs, bfs, h in cards:
            h += extra
            card(fig, x, y - h, w, h, BG)
            fig.patches.append(plt.Rectangle((x, y - h), 0.004, h, transform=fig.transFigure, color=col, zorder=-5))
            fig.text(x + 0.012, y - 0.008, "・".join(it["who"]), color=col, fontsize=10.5, fontweight="bold", va="top")
            yy = y - 0.034
            fig.text(x + 0.012, yy, "\n".join(hl), color=INK, fontsize=hfs, fontweight="bold", va="top", linespacing=1.3)
            yy -= (len(hl) * hfs * 1.35 + 3) / 72 / H
            fig.text(x + 0.012, yy, "\n".join(bl), color=INK, fontsize=bfs, va="top", linespacing=1.4)
            y -= h + GAP
        x += w + GAP
    save(pdf, fig)
    return n + 1


def learnings(pdf, mem, pdca, cfg, n, agency=ALL):
    picked = learnings_picked(pdf, mem, n, agency)   # 厳選版があれば、それだけを出す（今川さん指示 2026-11-18）
    if picked is not None:
        return picked
    # 代理店別の資料には、自社メンバーの学びだけを出す（全社版は全員分）。2026-10-27 今川さん指示:「全体の数字と自社分の詳細だけ」
    items = [(nm, d.get("cause", "")) for nm, d in pdca.items()
             if d.get("cause") and (agency == ALL or mem.get(nm, {}).get("agency") == agency)]
    if not items:
        return n
    # 学びは途中で切らず全文を出す（2026-11-03 今川さん指示）。1件ごとに、全文が収まる最大の文字サイズを選び、
    # カードの高さは文の長さに合わせる。3列に、いちばん短い列から順に積んで、入りきらなければ次のページへ
    COL_W, X0, GAP, TOP, BOTTOM = 0.3, 0.035, 0.015, 0.84, 0.05
    cards = []
    for nm, txt in items:
        for fs in (13, 12, 11, 10, 9.5, 9, 8.5):
            width = int(0.27 * W * 72 / fs)
            lines = textwrap.wrap(txt.replace("\n", " "), width)
            h = 0.1 + len(lines) * fs * 1.45 / 72 / H + 0.03
            if h <= 0.38:
                break
        cards.append((nm, "\n".join(lines), fs, min(h, TOP - BOTTOM)))
    pages, cur, ys = [], [], [TOP, TOP, TOP]
    for c in cards:
        col = ys.index(max(ys))   # いちばん空いている列
        if ys[col] - c[3] < BOTTOM:
            pages.append(cur); cur, ys = [], [TOP, TOP, TOP]; col = 0
        cur.append((col, ys[col], c)); ys[col] -= c[3] + GAP
    pages.append(cur)
    for pi, chunk in enumerate(pages):
        fig = slide(pdf, "⑤ 先週のMTで出たみんなの学び", agency + (f"　{pi+1}/{len(pages)}" if len(pages) > 1 else ""), n); n += 1
        for col, ytop, (nm, text, fs, h) in chunk:
            x, y = X0 + col * (COL_W + GAP), ytop - h
            card(fig, x, y, COL_W, h, BG)
            fig.text(x + 0.015, ytop - 0.035, nm, fontsize=16, fontweight="bold", color=NAVY, va="center")
            fig.text(x + 0.015, ytop - 0.07, mem[nm]["agency"], fontsize=10, color=SUB, va="center")
            fig.text(x + 0.015, ytop - 0.095, text, fontsize=fs, va="top", color=INK, linespacing=1.45)
        save(pdf, fig)
    return n


# ---------- 今川からのひとこと（その週の分だけ。tools/shuuji/hitokoto/<水曜の日付>.txt があるとき） ----------
def hitokoto_slides(pdf, n):
    """今川からのひとこと。長くても1枚に収まるよう、文字の大きさを自動で選ぶ（2026-11-03 今川さん指示）。"""
    h = B.hitokoto()
    if not h:
        return n
    head, paras = h
    for fs in (15, 14, 13, 12, 11.5, 11, 10.5, 10, 9.5):
        width = int(0.88 * W * 72 / fs)
        blocks = [textwrap.wrap(p.replace("\n", " "), width) for p in paras]
        units = sum(len(b) for b in blocks) + 0.6 * (len(blocks) - 1)
        if units * fs * 1.5 / 72 <= 0.76 * H:
            break
    fig = slide(pdf, "今川からのひとこと", head, n)
    card(fig, 0.035, 0.05, 0.93, 0.8, BG)
    y = 0.82
    for b in blocks:
        fig.text(0.055, y, "\n".join(b), fontsize=fs, color=INK, va="top", linespacing=1.5)
        y -= (len(b) + 0.6) * fs * 1.5 / 72 / H
    save(pdf, fig)
    return n + 1


# ---------- 8. BOTへ送る内容 ----------
def send_guide(pdf, cfg, n):
    fig = slide(pdf, "⑥ MTの最後に、BOTへ送る内容", "今朝LINEに届いた記入テンプレをコピーして書く", n)
    blocks = [
        ("①", "先週の振り返り・学び", "うまくいったこと／いかなかったことと、その理由を1〜2行で",
         "例：価格を聞かれてすぐ答えたら、そこで話が終わった。先に「何と比べていますか」と聞けば続いた"),
        ("②", "今週の宣言（1つだけ）", "いつ・誰と・何を。来週のMTで「やった／やってない」を答えられる形で",
         "例：木曜と金曜の朝、〇〇さんと価格質問の切り返しロープレを10分ずつ"),
        ("③", "今週の数字の目標（日曜まで）", "テンプレに並んでいる項目に数字だけ入れる",
         "例：訪問数：60　アポ数：6　商談数：3　契約数：1"),
    ]
    for i, (no, t, d, ex) in enumerate(blocks):
        y = 0.62 - i * 0.235
        card(fig, 0.035, y, 0.93, 0.21, BG)
        fig.text(0.055, y + 0.105, no, fontsize=40, fontweight="bold", color=GOLD, va="center")
        fig.text(0.115, y + 0.15, t, fontsize=21, fontweight="bold", color=NAVY, va="center")
        fig.text(0.115, y + 0.098, d, fontsize=14, color=INK, va="center")
        fig.text(0.115, y + 0.045, ex, fontsize=13, color=BLUE, va="center")
    fig.text(0.035, 0.035, "送ったら「記録しました」と返ってくればOK。送り忘れた人には、水曜14:30（出していない人だけ）と木曜9:00にリマインドが届きます。",
             fontsize=13, color=SUB)
    save(pdf, fig)
    return n + 1


# ---------- 9. 今週の動き方 ----------
def week_flow(pdf, cfg, n):
    fig = slide(pdf, "⑦ 今週の動き方", "毎週同じリズムで回す", n)
    days = [
        ("水", "週次MT", NAVY, ["朝イチに週次MT", "宣言と数字の目標を決める", "MTの最後にBOTへ送る"]),
        ("木", "アポ中心の日", TEAL, ["アポインターの宣言を実行", "ロープレ・同行はこの日", "夕方にリーダーが訪問とアポ数を確認"]),
        ("金", "クロ中心の日", BLUE, ["週末の商談に向けて準備", "商談分析の断り文句と転換点を見直す", "切り返しロープレを1本"]),
        ("土日", "商談・訪問", "#5B7DB1", ["宣言を実行しながら本番", "商談は録音してBOTへ送る", "実績は毎日いつもどおり報告"]),
        ("月火", "資料づくり", SUB, ["今川が実績を締めて資料を作る", "水曜の朝にLINEで届く", ""]),
    ]
    w = 0.178
    for i, (d, t, c, lines) in enumerate(days):
        x = 0.035 + i * (w + 0.01)
        card(fig, x, 0.62, w, 0.2, c)
        fig.text(x + w / 2, 0.75, d, fontsize=30, fontweight="bold", color="white", ha="center", va="center")
        fig.text(x + w / 2, 0.66, t, fontsize=15, color="white", ha="center", va="center")
        card(fig, x, 0.1, w, 0.49, BG)
        for j, l in enumerate(lines):
            fig.text(x + 0.012, 0.53 - j * 0.12, wrap(l, 12), fontsize=13, color=INK, va="top", linespacing=1.4)
    save(pdf, fig)
    return n + 1


def build_deck(path, agency, members, mem, res, pdca, cfg):
    global SOURCE
    SOURCE = ("出典：Notion 実績DB（訪問・アポ・売上＝キャンセルを引いた実質売上。他アポは半額ずつ）／商談一覧（商談・契約＝1件1回、クーリングオフ除く）"
              + (f"　{cfg['data_as_of']}時点" if cfg.get("data_as_of") else "")
              + (f"　2つのDBの突き合わせ：{cfg['check_status']}" if cfg.get("check_status") else ""))
    _, all_tot = B.agency_totals(res, mem, cfg)
    with PdfPages(path) as pdf:
        n = 1
        cover(pdf, agency, cfg, n); n += 1
        n = goal_up(pdf, cfg, n)
        n = notice_page(pdf, n)
        n = team(pdf, agency, members, mem, res, cfg, all_tot, n)
        n = sales_history(pdf, agency, members, mem, cfg, n)
        n = ranking(pdf, mem, res, agency, cfg, n)
        n = appo_hours_page(pdf, n)
        n = achievers(pdf, mem, res, pdca, cfg, n)
        n = BP.pages(pdf, sys.modules[__name__], cfg.get("budget_rows") or [], agency, mem, n)
        n = CR.pages(pdf, sys.modules[__name__], cfg.get("closer_rows") or [], agency, mem, cfg["last_monday"], n)
        nodata = [m for m in members if res[m].get("perf_days", 7) == 0]
        for m in members:
            if m not in nodata:
                n = person(pdf, m, mem, res, pdca, cfg, n)
        n = no_data_page(pdf, nodata, mem, pdca, cfg, n)
        n = share_page(pdf, cfg, n)
        n = learnings(pdf, mem, pdca, cfg, n, agency)
        n = hitokoto_slides(pdf, n)
        n = send_guide(pdf, cfg, n)
        week_flow(pdf, cfg, n)


def main(inp, out, strict=False):
    mem, res, cfg, pdca = B.load_all(inp, strict)
    cfg["budget_rows"] = BP.load(inp)   # 各自の予算の達成状況ページ用（budget_pages.py）
    cfg["hist"] = CP.load_hist(inp)   # 個人の先週までの実績（クローザーページの点線用）
    cfg["extra"] = CP.load_extra(inp)   # 片面・ケツアリの商談／日報の反省点
    cfg["closer_rows"] = CR.load(inp)   # クローザーの自アポ・他アポ別の結果ページ用（closer_results.py）
    cfg["last_monday"] = datetime.date.fromisoformat(cfg["data_week_start"]) if cfg.get("data_week_start") else \
        datetime.date.today() - datetime.timedelta(days=datetime.date.today().weekday() + 7)
    pub = os.path.join(out, "public"); os.makedirs(pub, exist_ok=True)
    rows = []
    for agency in sorted(dict.fromkeys(m["agency"] for m in mem.values()), key=agency_rank):
        members = [n for n, m in mem.items() if m["agency"] == agency]
        members.sort(key=lambda n: member_rank(mem, n))
        fn = f"{secrets.token_urlsafe(9)}.pdf"
        build_deck(os.path.join(pub, fn), agency, members, mem, res, pdca, cfg)
        rows.append([agency, fn]); print(f"スライド {agency}: {len(members)}人 → {fn}")
    # 全社版（全員分を1つに。リーダー会議・今川さん用。deliver.pyは代理店名でしか引かないので配信先には混ざらない）
    everyone = sorted(mem, key=lambda n: (agency_rank(mem[n]["agency"]), *member_rank(mem, n)))
    fn = f"{secrets.token_urlsafe(9)}.pdf"
    build_deck(os.path.join(pub, fn), ALL, everyone, mem, res, pdca, cfg)
    rows.append([ALL, fn]); print(f"スライド {ALL}: {len(everyone)}人 → {fn}")
    # 宣言登録のbotが本人に見せる、先週の課題（人ごと）。公開しない（publish_supabase.py が非公開バケットへ置く）
    with open(os.path.join(out, "weekly_issues.json"), "w", encoding="utf-8") as f:
        json.dump({"week": cfg["week"], "generated": datetime.date.today().isoformat(), "members": ISSUES}, f, ensure_ascii=False)
    with open(os.path.join(out, "slides_manifest.csv"), "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["agency", "file"]); w.writerows(rows)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], "--strict" in sys.argv)
