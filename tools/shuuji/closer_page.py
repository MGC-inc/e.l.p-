"""クローザーの個人ページ（1人1枚）。build_slides.py の person() から呼ぶ。
今川さん指示 2026-12-09:「クローザーはアポ・クロ両方の数字が知りたい。資料がバラバラで分かりづらいので1人1ページにまとめて。
数字や％の比較対象として、全社平均と個人の先週までの平均も点線で出して、他との比較だけでなく、個人としてのスキルアップも見ていきたい」

左＝アポ側（訪問→アポ→商談作成）／右＝クロ側（商談→契約・売上）。各行は、今週の値の棒に、
  ┆ 全社平均（グレーの点線）と ┆ 自分の先週までの平均（オレンジの点線）を重ねる。
入力: results_history.csv（notion_to_csv.pyが作る。先週の前の4週・週ごとの実績）と closer_deals.csv（お客様名）
"""
import csv
import io
import os

import build_all as B

ORANGE = "#E8761F"
GREY = "#6B7685"

# (表示名, 種類n/r, 分子キー, 分母キー) ※ build_all.rows_spec と同じ定義
APO_SIDE = [
    ("訪問数", "n", "visits", None), ("アポ数", "n", "appo", None), ("商談作成数", "n", "created", None),
    ("訪問→在宅率", "r", "home", "visits"), ("在宅→対面率", "r", "face", "home"), ("対面→対象率", "r", "target", "face"),
    ("対象→対話率", "r", "talk", "target"), ("対話→アポ率", "r", "appo", "talk"),
]
CLO_SIDE = [
    ("商談数（自アポ）", "n", "meet_own", None), ("商談数（他アポ）", "n", "meet_other", None),
    ("契約数（自アポ）", "n", "win_own", None), ("契約数（他アポ）", "n", "win_other", None), ("売上（万円）", "n", "sales", None),
    ("契約率（自アポ）", "r", "win_own", "meet_own"), ("契約率（他アポ）", "r", "win_other", "meet_other"), ("契約率（計）", "r", "win", "meet"),
]


def load_hist(inp):
    """個人の先週までの実績。{名前: [週ごとの実績dict（古い週→新しい週）]}"""
    path = os.path.join(inp, "results_history.csv")
    if not os.path.exists(path):
        return {}
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in sorted(csv.DictReader(f), key=lambda r: r["week_start"]):
            d = {k: float(v or 0) for k, v in r.items() if k not in ("name", "week_start")}
            d["meet"] = d.get("meet_own", 0) + d.get("meet_other", 0)
            d["win"] = d.get("win_own", 0) + d.get("win_other", 0)
            out.setdefault(r["name"], []).append(d)
    return out


def _spec(m):
    return (None, m[0], m[1], m[2], m[3], False, True)


def value(r, m):
    return B._val(r, _spec(m))


def avg(group, m):
    group = [g for g in group if g is not None]
    if not group:
        return None
    return B._avg(group, _spec(m))


def fmt(v, m):
    if v is None:
        return "—"
    if m[1] == "r":
        return f"{v:.1f}%"
    return f"{v:,.1f}" if (m[2] == "sales" or v != int(v)) else f"{int(v)}"


def growth(v, a_me, m):
    """今週が自分の先週までの平均に対してどれだけ伸びたか。率は差（pt）、件数・売上は％。"""
    if v is None or a_me is None:
        return "", GREY
    if m[1] == "r":
        d = v - a_me
        t, up = f"{d:+.1f}pt", d > 0.05
        dn = d < -0.05
    else:
        if not a_me:
            return ("", GREY)
        d = (v / a_me - 1) * 100
        t, up, dn = f"{d:+.0f}%", d > 2, d < -2
    return "自分比 " + t + (" ↑" if up else " ↓" if dn else " →"), ("#2E8B57" if up else "#D64545" if dn else GREY)


def column(fig, S, x0, w, y_top, y_bot, title, color, metrics, r, all_grp, mine_grp):
    """1列ぶん（見出し＋各指標の棒と点線）を描く。"""
    S.card(fig, x0, y_top - 0.045, w, 0.045, color)
    fig.text(x0 + 0.012, y_top - 0.0225, title, color="white", fontsize=13, fontweight="bold", va="center")
    ax = fig.add_axes([x0 + 0.13, y_bot, w - 0.34, y_top - 0.055 - y_bot])
    n = len(metrics)
    ax.set_xlim(0, 1); ax.set_ylim(n - 0.5, -0.5)
    ax.axis("off")
    for i, m in enumerate(metrics):
        v, a_all, a_me = value(r, m), avg(all_grp, m), avg(mine_grp, m)
        top = max([x for x in (v, a_all, a_me) if x is not None] + [0])
        scale = 0.92 / (top * 1.1) if top > 0 else 0
        if i % 2 == 0:
            ax.axhspan(i - 0.5, i + 0.5, color=S.BG, zorder=0)
        if v is not None:
            ax.barh(i, v * scale, height=0.5, color=S.BLUE, zorder=2)
        for ref, col in ((a_all, GREY), (a_me, ORANGE)):
            if ref is not None and scale:
                ax.plot([ref * scale] * 2, [i - 0.42, i + 0.42], color=col, lw=2.2, ls=(0, (1.5, 1.5)), zorder=3)
        fig.text(x0 + 0.008, y_bot + (y_top - 0.055 - y_bot) * (1 - (i + 0.5) / n), m[0], fontsize=11, va="center", color=S.INK)
        yy = y_bot + (y_top - 0.055 - y_bot) * (1 - (i + 0.5) / n)
        fig.text(x0 + w - 0.19, yy, fmt(v, m), fontsize=14, fontweight="bold", va="center", ha="left", color=S.NAVY)
        fig.text(x0 + w - 0.122, yy + 0.014, f"全社 {fmt(a_all, m)}", fontsize=8.5, va="center", ha="left", color=GREY)
        fig.text(x0 + w - 0.065, yy + 0.014, f"自分 {fmt(a_me, m)}" if a_me is not None else "自分 —", fontsize=8.5, va="center", ha="left", color=ORANGE)
        g, gc = growth(v, a_me, m)
        fig.text(x0 + w - 0.122, yy - 0.013, g, fontsize=9.5, fontweight="bold", va="center", ha="left", color=gc)


def body(fig, S, name, mem, res, cfg, y_top, both=True):
    """クローザー個人ページの本体（上段の宣言の振り返りより下）。"""
    r = res[name]
    hist = (cfg.get("hist") or {}).get(name, [])
    mine = [h for h in hist if h.get("perf_days", 7) > 0]
    act = [res[m] for m in res if mem[m].get("is_manager") != "yes" and res[m].get("perf_days", 7) > 0]
    clo = [res[m] for m in res if mem[m]["role"] == "closer" and res[m].get("perf_days", 7) > 0]
    y_bot = 0.17
    if both:
        column(fig, S, 0.025, 0.465, y_top, y_bot, "アポ側　訪問 → アポ → 商談作成", S.TEAL, APO_SIDE, r, act, mine)
        column(fig, S, 0.51, 0.465, y_top, y_bot, "クロ側　商談 → 契約・売上", S.NAVY, CLO_SIDE, r, clo, mine)
    else:   # アポインター：アポ側だけを全幅で（全社平均は全員の平均）
        column(fig, S, 0.025, 0.95, y_top, y_bot, "アポ側　訪問 → アポ → 商談作成", S.TEAL, APO_SIDE, r, act, mine)
    # 凡例
    fig.text(0.025, y_bot - 0.022, "棒＝先週の自分　", fontsize=10, color=S.BLUE, va="center")
    fig.text(0.115, y_bot - 0.022, "全社平均（灰の点線）", fontsize=10, color=GREY, va="center")
    fig.text(0.26, y_bot - 0.022,
             f"自分の先週までの平均（橙の点線{'・' + str(len(mine)) + '週分' if mine else '・まだ履歴なし'}）", fontsize=10, color=ORANGE, va="center")
    fig.text(0.975, y_bot - 0.022, "商談作成数＝自分のアポから生まれた商談（他クローザーの商談も含む）", fontsize=9, color=S.SUB, va="center", ha="right")
    if not both:
        return
    # お客様名（先週の商談の結果別）
    deals = [d for d in (cfg.get("closer_rows") or []) if d["closer"] == name and d["week_start"] == cfg.get("last_monday").isoformat()]
    S.card(fig, 0.025, 0.035, 0.95, 0.085, "white", S.LINE, 1.2)
    fig.text(0.035, 0.105, "先週の商談（お客様名）", fontsize=10.5, fontweight="bold", color=S.INK, va="center")
    if not deals:
        fig.text(0.035, 0.065, "先週の商談はありません", fontsize=11, color=S.SUB, va="center")
        return
    parts = []
    for lab in ("契約", "保留", "失注", "クーリングオフ"):
        own = [d["customer"] + ("" if d["own"] == "1" else "（他）") for d in deals if d["result"] == lab]
        if own:
            parts.append(f"{lab} {len(own)}：" + "、".join(own))
    other = [d for d in deals if d["result"] not in ("契約", "保留", "失注", "クーリングオフ")]
    if other:
        parts.append(f"その他 {len(other)}：" + "、".join(d["customer"] for d in other))
    fig.text(0.035, 0.065, "　／　".join(parts) + "　　（他）＝他アポ", fontsize=10.5, color=S.INK, va="center")
