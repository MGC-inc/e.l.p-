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
RED2 = "#D32F2F"      # 全社平均の点線・文字（赤で見やすく。2026-12-16 今川さん指示）
GROW, DOWN = "#1E8E3E", "#6A1B9A"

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


_CHAIN = ["visits", "home", "face", "target", "talk", "appo"]


def value(r, m):
    if m[1] == "r" and m[2] in _CHAIN and r.get(m[2], 0) == 0:
        later = _CHAIN[_CHAIN.index(m[2]) + 1:]
        if any(r.get(k, 0) > 0 for k in later):   # 後ろの段階の数字があるのに0＝その段階を日報に書いていない。0%とは扱わない
            return None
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



CLO_TITLE = "クロ側　商談（打った数）→ 契約・売上"


def load_extra(inp):
    """片面・ケツアリの商談と、本人が日報に書いた反省点（notion_to_csv.pyが作る）。"""
    out = {"invalid": [], "reflect": {}}
    p = os.path.join(inp, "invalid_deals.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8-sig", newline="") as f:
            out["invalid"] = list(csv.DictReader(f))
    p = os.path.join(inp, "reflect.csv")
    if os.path.exists(p):
        with open(p, encoding="utf-8-sig", newline="") as f:
            out["reflect"] = {r["name"]: r for r in csv.DictReader(f)}
    return out


def parts(r, m):
    """率の行は 分子/分母 を返す（実数と％を並べて見せるため）。"""
    if m[1] != "r":
        return None
    return f"{int(r[m[2]])}/{int(r[m[3]])}" if r.get(m[3]) else None


def growth(v, a_me, m):
    """今週が自分の先週までの平均に対してどれだけ伸びたか。率は差（pt）、件数・売上は％。
    戻り値 (表示, 色, 判定 1=成長 / -1=伸びていない / 0=横ばい・比較できない, 変化量の大きさ)"""
    if v is None or a_me is None:
        return "", GREY, 0, 0
    if m[1] == "r":
        d = v - a_me
        t, mag = f"{d:+.1f}pt", abs(d)
        up, dn = d > 2, d < -2
    else:
        if not a_me:
            return "", GREY, 0, 0
        d = (v / a_me - 1) * 100
        t, mag = f"{d:+.0f}%", abs(d)
        up, dn = d > 10, d < -10
    if up:
        return f"▲ 成長 {t}", GROW, 1, mag
    if dn:
        return f"▼ 伸びず {t}", DOWN, -1, mag
    return f"→ 横ばい {t}", GREY, 0, mag


def column(fig, S, x0, w, y_top, y_bot, title, color, metrics, r, refs, mine_grp):
    """1列ぶん（見出し＋各指標の棒・点線・実数と％・成長）を描く。refs＝{指標名: 全社平均}。"""
    S.card(fig, x0, y_top - 0.04, w, 0.04, color)
    fig.text(x0 + 0.012, y_top - 0.02, title, color="white", fontsize=12.5, fontweight="bold", va="center")
    if title == CLO_TITLE:
        mt = r.get("meet_own", 0) + r.get("meet_other", 0)
        fig.text(x0 + w - 0.012, y_top - 0.02, f"商談数 計{int(mt)}件＝自アポ{int(r.get('meet_own', 0))}＋他アポ{int(r.get('meet_other', 0))}",
                 color="white", fontsize=10.5, fontweight="bold", va="center", ha="right")
    h = y_top - 0.045 - y_bot
    ax = fig.add_axes([x0 + 0.125, y_bot, w - 0.345, h])
    n = len(metrics)
    ax.set_xlim(0, 1); ax.set_ylim(n - 0.5, -0.5)
    ax.axis("off")
    rows = []
    for i, m in enumerate(metrics):
        v, a_all, a_me = value(r, m), refs[m[0]], avg(mine_grp, m)
        top = max([x for x in (v, a_all, a_me) if x is not None] + [0])
        scale = 0.92 / (top * 1.1) if top > 0 else 0
        if i % 2 == 0:
            ax.axhspan(i - 0.5, i + 0.5, color=S.BG, zorder=0)
        if v is not None:
            ax.barh(i, v * scale, height=0.5, color=S.BLUE, zorder=2)
        for ref, col in ((a_all, RED2), (a_me, ORANGE)):
            if ref is not None and scale:
                ax.plot([ref * scale] * 2, [i - 0.45, i + 0.45], color=col, lw=2.6, ls=(0, (1.2, 1.2)), zorder=3)
        yy = y_bot + h * (1 - (i + 0.5) / n)
        fig.text(x0 + 0.008, yy, m[0], fontsize=10.5, va="center", color=S.INK)
        fig.text(x0 + w - 0.205, yy + 0.005, fmt(v, m), fontsize=14, fontweight="bold", va="center", ha="left", color=S.NAVY)
        pt = parts(r, m)
        if pt:
            fig.text(x0 + w - 0.205, yy - 0.0125, f"({pt})", fontsize=8, va="center", ha="left", color=GREY)
        fig.text(x0 + w - 0.135, yy + 0.0135, f"全社 {fmt(a_all, m)}", fontsize=8.5, fontweight="bold", va="center", ha="left", color=RED2)
        fig.text(x0 + w - 0.075, yy + 0.0135, f"自分 {fmt(a_me, m)}" if a_me is not None else "自分 —", fontsize=8.5, va="center", ha="left", color=ORANGE)
        g, gc, j, mag = growth(v, a_me, m)
        fig.text(x0 + w - 0.135, yy - 0.0115, g, fontsize=8.5, fontweight="bold", va="center", ha="left", color=gc)
        rows.append((m, v, a_all, a_me, j, mag, g))
    return rows


def _short(t, n):
    t = (t or "").replace("\n", " ").strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def _issue(name, role, r, refs_all, metrics):
    """今週の課題＝全社平均に対していちばん足りない数字（率は差、件数はアポ数のみ）。戻り値 (ラベル, 文, 辞書)"""
    best = None
    for m in metrics:
        v, a = value(r, m), refs_all.get(m[0])
        if v is None or not a:
            continue
        if m[1] == "r":
            den = r.get(m[3], 0)
            if den < 3:
                continue
        elif m[2] not in ("appo", "visits") or role != "appointer":
            continue
        gap = (a - v) / a
        if gap > 0.1 and (best is None or gap > best[0]):
            best = (gap, m, v, a)
    if not best:
        return None, "全社平均を大きく下回る数字はありません。次は自分の自己ベスト更新を狙う", {"kind": "none", "role": role}
    gap, m, v, a = best
    pt = parts(r, m)
    unit = "pt" if m[1] == "r" else ""
    diff = (a - v) if m[1] == "r" else (a - v)
    txt = f"{m[0]} {fmt(v, m)}{('（' + pt + '）') if pt else ''} が全社平均 {fmt(a, m)} に対して {diff:.1f}{unit} 足りない"
    return m[0], txt, {"kind": "low", "label": m[0], "mine": round(v, 1), "avg": round(a, 1), "role": role}


def _decl_eval(S, name, role, plan, r, mine, tc):
    """宣言の達成と、結果（アポ・契約）への影響を一言で。"""
    if not plan or not plan.get("action"):
        return "宣言：未登録のため評価できません。今週は必ず宣言を登録して、下の課題を直す動きを決めましょう", RED2
    if not tc:
        return "宣言：数字の目標が登録されていないため、達成の評価ができません（行動の宣言のみ）", GREY
    ok = [t[0] for t in tc if t[3]]
    ng = [t[0] for t in tc if not t[3]]
    key = ("契約", "win") if role == "closer" else ("アポ", "appo")
    cur = r["win_own"] + r["win_other"] if role == "closer" else r["appo"]
    past = [h.get("win_own", 0) + h.get("win_other", 0) if role == "closer" else h.get("appo", 0) for h in mine]
    pa = sum(past) / len(past) if past else None
    eff = ""
    if pa:
        pct = (cur / pa - 1) * 100
        eff = f"結果：{key[0]}{int(cur)}件（自分の過去平均{pa:.1f}件比 {pct:+.0f}%）"
        if not ng:
            eff += "。宣言どおり動けて、結果も伸びた" if pct >= 0 else "。宣言は達成したが結果は届かず、打ち手を見直す"
        else:
            eff += "。宣言の未達が結果の落ち込みにつながった" if pct < 0 else "。宣言は未達でも結果は維持できた"
    else:
        eff = f"結果：{key[0]}{int(cur)}件（過去平均の記録なし）"
    head = f"宣言 {len(ok)}/{len(tc)}達成" + (f"（達成：{'・'.join(ok)}" if ok else "（") + (f"／未達：{'・'.join(ng)}）" if ng else "）")
    return head + "　→　" + eff, (GROW if not ng else RED2)


def page(pdf, S, name, mem, res, pdca, cfg, n):
    """個人ページ（クローザー兼アポインター・アポインター・クローザーのみ=今川）。2026-12-16 今川さん指示で作り直し。"""
    role = mem[name]["role"]
    is_mgr = mem[name].get("is_manager") == "yes"
    agency = mem[name]["agency"]
    tname = "アポインター" if role == "appointer" else ("クローザー" if is_mgr else "クローザー兼アポインター")
    fig = S.slide(pdf, f"④ {name}　{agency}（{tname}）", cfg["week"], n)
    r = res[name]
    hist = (cfg.get("hist") or {}).get(name, [])
    mine = [h for h in hist if h.get("perf_days", 7) > 0]
    act = [res[m] for m in res if mem[m].get("is_manager") != "yes" and res[m].get("perf_days", 7) > 0]
    apo = [res[m] for m in res if mem[m]["role"] == "appointer" and res[m].get("perf_days", 7) > 0] or act
    clo = [res[m] for m in res if mem[m]["role"] == "closer" and res[m].get("perf_days", 7) > 0] or act
    plan = (pdca.get(name) or {})
    tc = S.target_check(role, plan, r) if plan.get("action") else []

    # --- 上段: 先週の宣言（今川さんは出さない） ---
    top = 0.865
    if name not in S.REVIEW_HIDDEN:
        sh = 0.075
        S.card(fig, 0.03, top - sh, 0.94, sh, S.BG)
        fig.text(0.04, top - 0.014, "先週の宣言", fontsize=10, color=S.SUB, va="top")
        if plan.get("action"):
            text, fs, nl = S.hw_wrap(plan["action"])
            fig.text(0.13, top - sh / 2, text, fontsize=min(fs, 11), va="center", color=S.INK, linespacing=1.3)
            for j, (lab, t, a, ok) in enumerate(tc):
                x = 0.6 + j * 0.095
                S.card(fig, x, top - sh + 0.01, 0.088, sh - 0.02, "#E3F2EA" if ok else "#FBE3E3")
                fig.text(x + 0.044, top - 0.02, f"{lab}", fontsize=8.5, ha="center", color=S.SUB)
                fig.text(x + 0.044, top - 0.049, f"{t}→{a}", fontsize=11, ha="center", fontweight="bold", color=GROW if ok else RED2)
        else:
            fig.text(0.13, top - sh / 2, f"宣言が登録されていません（{plan.get('missing_reason') or '記録なし'}）", fontsize=11, color=RED2, va="center")
        y = top - sh - 0.022
    else:
        y = top - 0.02

    # --- 宣言の評価／今週の課題／反省 ---
    ev, evc = _decl_eval(S, name, role, plan, r, mine, tc) if name not in S.REVIEW_HIDDEN else ("", GREY)
    if ev:
        fig.text(0.035, y, "宣言の評価と結果への影響", fontsize=9, color=S.SUB, va="center")
        fig.text(0.035, y - 0.021, _short(ev, 88), fontsize=11, fontweight="bold", color=evc, va="center")
        y -= 0.05
    metrics_all = APO_SIDE + CLO_SIDE if role != "appointer" and not is_mgr else (APO_SIDE if role == "appointer" else CLO_SIDE)
    refs_all = {}
    for m in APO_SIDE + CLO_SIDE:
        if m[1] == "n" and m in APO_SIDE:
            refs_all[m[0]] = avg(apo, m)        # 訪問・アポ・商談作成の件数は、アポインターの平均で比べる（今川さん指示）
        elif m[1] == "n":
            refs_all[m[0]] = avg(clo, m)
        else:
            refs_all[m[0]] = avg(act, m)        # 率は全員の平均
    lab, issue_txt, issue = _issue(name, role, r, refs_all, metrics_all)
    S.ISSUES[name] = issue
    fig.text(0.035, y, "今週の課題", fontsize=9, color=S.SUB, va="center")
    fig.text(0.035, y - 0.022, _short(issue_txt, 90), fontsize=12, fontweight="bold", color=RED2 if lab else GREEN_TXT, va="center")
    y -= 0.05
    # 自分で報告に挙げた反省点（日報の反省文・商談の理由）
    notes = []
    rf = (cfg.get("extra") or {}).get("reflect", {}).get(name)
    if rf:
        notes.append("日報の反省点：" + _short(rf["text"], 46))
    wk = cfg.get("last_monday").isoformat()
    mydeals = [d for d in (cfg.get("closer_rows") or []) if d["closer"] == name and d["week_start"] == wk and d["result"] in ("失注", "保留") and d.get("reason")]
    if mydeals and role == "closer":
        d = mydeals[0]
        notes.append(f"商談の理由（{d['customer']}・{d['result']}）：{_short(d['reason'], 40)}")
    if notes:
        fig.text(0.035, y, "　／　".join(notes), fontsize=9.5, color=S.INK, va="center")
        y -= 0.026

    # --- 凡例（点線のガイド） ---
    y_leg = y - 0.004
    S.card(fig, 0.03, y_leg - 0.015, 0.94, 0.03, S.BG)
    fig.text(0.04, y_leg, "グラフの見方", fontsize=9, fontweight="bold", color=S.INK, va="center")
    _dline(fig, 0.135, y_leg, RED2); fig.text(0.15, y_leg, "全社平均（赤の点線）", fontsize=9, color=RED2, fontweight="bold", va="center")
    _dline(fig, 0.30, y_leg, ORANGE); fig.text(0.315, y_leg, f"自分の過去平均（橙の点線・直近{len(mine) if mine else 0}週）", fontsize=9, color=ORANGE, fontweight="bold", va="center")
    fig.text(0.53, y_leg, "青の棒＝先週の自分　数字は実数と％（率は 分子/分母）", fontsize=9, color=S.BLUE, va="center")
    y_top = y_leg - 0.022
    y_bot = 0.205

    rows = []
    if role == "appointer":
        rows += column(fig, S, 0.025, 0.95, y_top, y_bot, "アポ側　訪問 → アポ → 商談作成（商談につなげた数）", S.TEAL, APO_SIDE, r, refs_all, mine)
    elif is_mgr:
        rows += column(fig, S, 0.025, 0.95, y_top, y_bot, CLO_TITLE, S.NAVY, CLO_SIDE, r, refs_all, mine)
    else:
        rows += column(fig, S, 0.025, 0.475, y_top, y_bot, "アポ側　訪問 → アポ → 商談作成（商談につなげた数）", S.TEAL, APO_SIDE, r, refs_all, mine)
        rows += column(fig, S, 0.51, 0.465, y_top, y_bot, CLO_TITLE, S.NAVY, CLO_SIDE, r, refs_all, mine)

    # --- 下段: 成長 / 伸びていない / 片面・ケツアリ / 商談 ---
    ups = sorted([x for x in rows if x[4] == 1], key=lambda x: -x[5])[:3]
    downs = sorted([x for x in rows if x[4] == -1], key=lambda x: -x[5])[:3]
    yb, hb = 0.03, 0.15
    S.card(fig, 0.025, yb, 0.30, hb, "white", S.LINE, 1.2)
    fig.text(0.035, yb + hb - 0.016, "自分の過去平均と比べて（いちばん大事）", fontsize=9.5, fontweight="bold", color=S.INK, va="center")
    fig.text(0.035, yb + hb - 0.042, "▲ 成長している数字", fontsize=9, fontweight="bold", color=GROW, va="center")
    for k, x in enumerate(ups[:2] or [None]):
        fig.text(0.04, yb + hb - 0.062 - 0.019 * k, "なし" if x is None else f"{x[0][0]}　{fmt(x[1], x[0])}（過去平均 {fmt(x[3], x[0])}）{x[6].split(' ')[-1]}", fontsize=8.5, color=S.INK, va="center")
    fig.text(0.035, yb + hb - 0.10, "▼ 伸びていない数字", fontsize=9, fontweight="bold", color=DOWN, va="center")
    for k, x in enumerate(downs[:2] or [None]):
        fig.text(0.04, yb + hb - 0.12 - 0.019 * k, "なし" if x is None else f"{x[0][0]}　{fmt(x[1], x[0])}（過去平均 {fmt(x[3], x[0])}）{x[6].split(' ')[-1]}", fontsize=8.5, color=S.INK, va="center")

    inv = [d for d in (cfg.get("extra") or {}).get("invalid", []) if name in (d["closer"], d["appointer"])]
    S.card(fig, 0.335, yb, 0.30, hb, "white", S.LINE, 1.2)
    fig.text(0.345, yb + hb - 0.016, "有効商談にならないアポ（片面・ケツアリ）", fontsize=9.5, fontweight="bold", color=S.INK, va="center")
    kata, ketsu = [d for d in inv if d["kind"] == "片面"], [d for d in inv if d["kind"] == "ケツアリ"]
    fig.text(0.345, yb + hb - 0.042, f"片面 {len(kata)}件　ケツアリ {len(ketsu)}件", fontsize=11, fontweight="bold", color=RED2 if inv else S.SUB, va="center")
    if inv:
        for k, d in enumerate(inv[:4]):
            role_tag = "クロ" if d["closer"] == name else "アポ"
            fig.text(0.345, yb + hb - 0.065 - 0.018 * k, f"・{d['customer']}（{d['kind']}／{role_tag}・{d['result']}）", fontsize=9, color=S.INK, va="center")
    else:
        fig.text(0.345, yb + hb - 0.07, "先週は該当なし", fontsize=9.5, color=S.SUB, va="center")

    S.card(fig, 0.645, yb, 0.33, hb, "white", S.LINE, 1.2)
    fig.text(0.655, yb + hb - 0.016, "先週の商談（お客様名）" if role != "appointer" else "先週のアポから生まれた商談", fontsize=9.5, fontweight="bold", color=S.INK, va="center")
    if role == "appointer":
        deals = [d for d in (cfg.get("closer_rows") or []) if d.get("appointer") == name and d["week_start"] == wk]
    else:
        deals = [d for d in (cfg.get("closer_rows") or []) if d["closer"] == name and d["week_start"] == wk]
    if not deals:
        fig.text(0.655, yb + hb - 0.05, "先週の商談はありません", fontsize=10, color=S.SUB, va="center")
    else:
        k = 0
        for lab2 in ("契約", "保留", "失注", "クーリングオフ", "審査落ち", "キャンセル"):
            names = [d["customer"] + ("" if d.get("own") == "1" or role == "appointer" else "（他）") for d in deals if d["result"] == lab2]
            if names and k < 6:
                fig.text(0.655, yb + hb - 0.042 - 0.02 * k, _short(f"{lab2} {len(names)}：" + "、".join(names), 34), fontsize=8.8, color=S.INK, va="center")
                k += 1
        fig.text(0.97, yb + 0.012, "（他）＝他アポ", fontsize=8, color=S.SUB, ha="right", va="center")
    S.save(pdf, fig)
    return n + 1


GREEN_TXT = "#1E8E3E"


def _dline(fig, x, y, color):
    from matplotlib.lines import Line2D
    fig.add_artist(Line2D([x - 0.011, x + 0.011], [y, y], transform=fig.transFigure, color=color, lw=3, ls=(0, (1.2, 1.2))))
