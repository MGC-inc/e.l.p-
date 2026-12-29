"""TRYGROUP 予実管理資料（TRY代表・今川・兼松の打合せ用）。2026-12-26 今川さん指示。

  python tools/shuuji/build_try_deck.py 出力.pdf

データ: Notion「商談案件一覧」「実績DB」「予算と達成率」＋ tools/shuuji/skill_plan/cards_*.json（スキル評価カード）。
考え方（資料の前提にも明記）:
  ・契約件数は「商談日の月」で数える。純契約＝結果が「契約」のまま残っているもの。取消＝クーリングオフ・審査落ち。
  ・TRYGROUPの成績＝クローザーが 柚木・安達・平井・山川 の商談（アポは誰でもよい）。アポ数は実績DBのアポインター日報。
  ・金額は税込・万円。個人の実績DBの契約金額はクローザーとアポインターで50/50按分、このデッキの売上は按分しない全額。
  ・シミュレーションは「直近3か月（10〜12月）の実績の率」を使い、1つだけ変えたときの純契約件数。
"""
import datetime as dt
import glob
import json
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "scripts"))
import build_slides as S  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402
from monthly_budget_floor import notion, query_all  # noqa: E402

V = "2025-09-03"
DEAL_DS = "8958bbaf-2c24-4e94-97b2-4c801e60cb37"
PERF_DS = "f11afda4-a39d-4139-8e12-817d3f70267b"
BUDGET_DS = "b1809b1a-e82d-4032-ac86-a32d165d475d"
TRY = ["柚木", "安達", "平井", "山川"]
MONTHS = ["2026-10", "2026-11", "2026-12"]
RES = ("契約", "保留", "失注", "クーリングオフ", "審査落ち")
CANCEL = ("クーリングオフ", "審査落ち")
NAVY, BLUE, TEAL, GOLD, RED, GREEN, SUB, INK, LINE, BG = S.NAVY, S.BLUE, S.TEAL, S.GOLD, S.RED, S.GREEN, S.SUB, S.INK, S.LINE, S.BG
GRAY = "#B9C2CE"


def flat(r):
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
        elif t == "formula":
            f = v["formula"]
            o[k] = f.get(f["type"])
    return o


def load():
    deals = [flat(r) for r in query_all(f"/data_sources/{DEAL_DS}/query", {"property": "商談日時", "date": {"on_or_after": "2026-08-01"}}, V)]
    perf = [flat(r) for r in query_all(f"/data_sources/{PERF_DS}/query", {"property": "実績日", "date": {"on_or_after": "2026-08-01"}}, V)]
    budget = [flat(r) for r in query_all(f"/data_sources/{BUDGET_DS}/query", None, V)]
    cards = json.load(open(sorted(glob.glob(os.path.join(HERE, "skill_plan", "cards_*.json")))[-1]))
    return deals, perf, budget, cards


def mon(r):
    return (r.get("商談日時") or "")[:7]


def fun(rows):
    """商談・契約（純）・取消・金額の集計。"""
    t = [r for r in rows if r.get("結果") in RES]
    net = [r for r in t if r["結果"] == "契約"]
    can = [r for r in t if r["結果"] in CANCEL]
    gross = len(net) + len(can)
    return dict(n=len(t), net=len(net), can=len(can), gross=gross,
                amt=sum(r.get("売上金額") or 0 for r in net) / 1e4,
                rate=len(net) / len(t) if t else 0, gross_rate=gross / len(t) if t else 0, co=len(can) / gross if gross else 0)


def pm(perf, who, m, key):
    return sum((r.get(key) or 0) for r in perf if r.get("メンバー") == who and (r.get("実績日") or "")[:7] == m)


def days(perf, who, m):
    return sum(1 for r in perf if r.get("メンバー") == who and (r.get("実績日") or "")[:7] == m and r.get("出勤状況") == "出勤")


def foot(fig, text):
    fig.text(0.035, 0.035, text, fontsize=9, color=SUB, va="bottom")


def axstyle(ax):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(LINE)
    ax.tick_params(colors=SUB, labelsize=10)
    ax.set_facecolor("white")


def bullets(fig, x, y, lines, size=13, gap=0.052, color=INK, width=0):
    yy = y
    for t in lines:
        t = S.wrap(t, width, 3) if width else t
        fig.text(x, yy, t, fontsize=size, color=color, va="top")
        yy -= gap * (t.count("\n") * 0.62 + 1)


CTX = {}


def build(out):
    deals, perf, budget, cards = load()
    S.SOURCE = "出典：Notion 商談案件一覧・実績DB・予算と達成率／スキル評価カード（12/18）。数字は2026-12-26時点のLINE報告を反映"
    pdf = PdfPages(out)
    n = [0]

    def page(title, sub):
        n[0] += 1
        return S.slide(pdf, title, sub, n[0])

    # ---------- 集計 ----------
    allm = {m: fun([r for r in deals if mon(r) == m]) for m in ["2026-08", "2026-09"] + MONTHS}
    try_rows = [r for r in deals if r.get("クローザー") in TRY]
    trym = {m: fun([r for r in try_rows if mon(r) == m]) for m in MONTHS}
    clo = {w: {m: fun([r for r in deals if r.get("クローザー") == w and mon(r) == m]) for m in MONTHS} for w in TRY}
    tot_try = fun([r for r in try_rows if mon(r) in MONTHS])
    tot_all = fun([r for r in deals if mon(r) in MONTHS])
    yuzuki = fun([r for r in deals if r.get("クローザー") == "柚木" and mon(r) in MONTHS])
    adachi = fun([r for r in deals if r.get("クローザー") == "安達" and mon(r) in MONTHS])
    apo_try = {m: sum(pm(perf, w, m, "アポ数") for w in TRY) for m in MONTHS}
    apo_all = {m: sum((r.get("アポ数") or 0) for r in perf if (r.get("実績日") or "")[:7] == m) for m in MONTHS}
    share_n = {m: trym[m]["net"] / allm[m]["net"] if allm[m]["net"] else 0 for m in MONTHS}
    share_a = {m: trym[m]["amt"] / allm[m]["amt"] if allm[m]["amt"] else 0 for m in MONTHS}
    unit_try = tot_try["amt"] / tot_try["net"] if tot_try["net"] else 130
    unit_all = tot_all["amt"] / tot_all["net"] if tot_all["net"] else 146
    shodan_try = tot_try["n"] / 3
    apo_avg = sum(apo_try.values()) / 3
    base_net = tot_try["net"] / 3
    bud = defaultdict(float)
    for r in budget:
        bud[(r.get("年月（YYYY-MM）"), r.get("メンバー"))] += r.get("予算（万円）") or 0
    all_bud = defaultdict(float)
    for r in budget:
        all_bud[r.get("年月（YYYY-MM）")] += r.get("予算（万円）") or 0
    try_bud12 = sum(bud[("2026-12", w)] for w in TRY)

    ALL_T = [4000, 6500, 8000, 10000]   # 全社の月次目標（万円）2026-12-29 今川さん
    KAN_T = [1000, 1500, 2500, 3000]    # 関西全体の月次目標（万円）
    import deal_reflect as DR
    kan_rows = [r for r in deals if r.get("結果") in RES and DR.KANSAI.search(f"{r.get('エリア') or ''}{r.get('お客様名') or ''}")]
    kan_m = {m: fun([r for r in kan_rows if mon(r) == m]) for m in MONTHS}
    # ---------- 1 表紙・要約 ----------
    fig = page("TRYGROUP 予実管理資料", "2026-12-26 作成／打合せ用（TRY代表・今川・兼松）")
    fig.text(0.05, 0.84, "柚木：毎月5契約で安定（2月から+2案＝7）／安達：1月3 → 2月5 → 3月6 → 4月6（上限は1人月8契約）", fontsize=17, fontweight="bold", color=NAVY)
    bullets(fig, 0.05, 0.78, [
        f"■ 直近3か月（10〜12月）のTRY：商談 {tot_try['n']}件／純契約 {tot_try['net']}件（月平均 {base_net:.1f}件）／取消 {tot_try['can']}件（クーリングオフ率 {tot_try['co']*100:.0f}%）",
        f"■ 全社の同期間：純契約 {tot_all['net']}件のうちTRYは {tot_try['net']/tot_all['net']*100:.0f}%。売上（純）は {tot_try['amt']:.0f}万円で全社の {tot_try['amt']/tot_all['amt']*100:.0f}%",
        f"■ 契約はほぼ柚木さん1人（{yuzuki['net']}件／TRY {tot_try['net']}件）。安達さんはクローザーデビュー（12/13〜）で {adachi['n']}商談・契約 {adachi['net']}件",
        "■ 伸ばす順番は ①クーリングオフ率を下げる（最も確実）②安達さんの商談数と成約率 ③自アポの商談化率 ④アポ数",
        "■ TRY計は 1月8 → 2月10 → 3月11 → 4月11契約（柚木+2案は 8 → 12 → 13 → 13）。1人5契約に必要な商談は月25件（成約率20%）で、現状から増やす必要がある",
        "■ 来期予算：契約件数×客単価130万円。2月は10契約＝約1,300万円（全社2月目標6,500万円の20%、関西1,500万円の87%）／+2案は12契約＝約1,560万円",
    ], size=12.5, gap=0.062, width=70)
    fig.text(0.05, 0.22, "読み方（前提）", fontsize=13, fontweight="bold", color=NAVY)
    bullets(fig, 0.05, 0.19, [
        "・契約件数は商談日の月で数える。純契約＝結果が契約のまま残っているもの、取消＝クーリングオフ＋審査落ち",
        "・TRYGROUPの成績＝クローザーが柚木・安達・平井・山川の商談。アポ数は実績DBのアポインター日報",
        "・2月の地域目標（関西1,500／東海3,000／関東2,000万円）は『全社の地域別目標』と解釈。TRYは関西中心の前提 → 要確認",
    ], size=11.5, gap=0.045, color=SUB)
    S.save(pdf, fig)

    allc = [tot_all['rate'] * 100, tot_all['co'] * 100, tot_all['n'] / sum(apo_all.values()) * 100, unit_all]
    tryc = [tot_try['rate'] * 100, tot_try['co'] * 100, tot_try['n'] / sum(apo_try.values()) * 100, unit_try]

    # ---------- 他社比較の集計 ----------
    agmap = {}
    for r in sorted(budget, key=lambda r: r.get("年月（YYYY-MM）") or ""):
        if r.get("代理店") and r.get("メンバー"):
            agmap[r["メンバー"]] = r["代理店"]
    agmap.update({"鈴木": "ピタサチ", "下川": "wanny", "岩本": "TRYGROUP", "中井": "TRYGROUP", "松田": "TRYGROUP"})
    ALIAS_AG = {"NoMax株式会社": "NoMax", "株式会社meilo": "meilo", "株式会社未来VISION": "未来VISION", "チーム虎春": "虎春"}
    def agn(w):
        a = agmap.get(w)
        return ALIAS_AG.get(a, a) if a else None
    cl_rows = [r for r in deals if mon(r) in MONTHS and r.get("結果") in RES and agn(r.get("クローザー"))]
    AG = {}
    for a in sorted({agn(r["クローザー"]) for r in cl_rows}):
        rows_ = [r for r in cl_rows if agn(r["クローザー"]) == a]
        f_ = fun(rows_)
        ncl = len({r["クローザー"] for r in rows_})
        AG[a] = dict(f=f_, ncl=ncl)
    for a in AG:
        ap_ = [r for r in perf if (r.get("実績日") or "")[:7] in MONTHS and agn(r.get("メンバー")) == a and (r.get("アポ数") or 0) > 0]
        AG[a]["apo"] = sum(r.get("アポ数") or 0 for r in ap_)
        AG[a]["apo_days"] = len(ap_)
        AG[a]["apo_deal"] = len([r for r in deals if mon(r) in MONTHS and r.get("結果") in RES and agn(r.get("アポインター")) == a])
    def metrics(a):
        d = AG[a]; f_ = d["f"]
        return {
            "成約率": f_["rate"] * 100 if f_["n"] >= 10 else None,
            "クーリングオフ率": f_["co"] * 100 if f_["gross"] >= 5 else None,
            "客単価": (f_["amt"] / f_["net"]) if f_["net"] >= 3 else None,
            "アポ/稼働日": d["apo"] / d["apo_days"] if d["apo_days"] >= 20 else None,
            "商談化率": (d["apo_deal"] / d["apo"] * 100) if d["apo"] >= 50 and d["apo_deal"] / d["apo"] <= 0.5 else None,
            "クローザー1人の月純契約": f_["net"] / 3 / d["ncl"] if f_["n"] >= 10 and d["ncl"] else None,
        }
    MET = {a: metrics(a) for a in AG}

    # ---------- 2 伝えたいこと（結論と改善点） ----------
    sim_co = gross_m_ = tot_try["gross"] / 3
    gain_co = gross_m_ * (0.39 - 0.25)
    gain_ad = 0
    fig = page("伝えたいこと：TRYの課題は『取消』と『商談の数』", "改善点・効果・施策（優先順）")
    hdr = ["優先", "改善点", "今の数字（10〜12月）", "目標", "効果（純契約/月）", "施策"]
    best_co = min((MET[a]["クーリングオフ率"], a) for a in MET if MET[a]["クーリングオフ率"] is not None)
    rows = [
        ["①", "クーリングオフ（取消）を減らす", f"取消 {tot_try['can']}/{tot_try['gross']}件＝{tot_try['co']*100:.0f}%（最良の他社 {best_co[1]} {best_co[0]:.0f}%）", "25%", f"+{gross_m_*(tot_try['co']-0.25):.1f}件", "契約書の説明・契約後フォロー・年始クローザーMTで対策を型化"],
        ["②", "安達さんの商談数と成約", f"クローザー {adachi['n']}商談・契約{adachi['net']}件（12/13〜26）", "商談25件/月・成約20%", "+5.0件", "柚木さん同席・ロープレ。商談数をまず確保"],
        ["③", "アポ→商談の取りこぼし", f"商談化率 {tryc[2]:.0f}%（全社 {allc[2]:.0f}%）", "20%", f"+{apo_avg*(0.20-tryc[2]/100)*tot_try['rate']:.1f}件", "アポ時の確認（決裁者の同席・年代）、アポの質の振り返り"],
        ["④", "アポの量（供給）", f"アポ {int(apo_try['2026-10'])}→{int(apo_try['2026-11'])}→{int(apo_try['2026-12'])}件/月（山川離脱・安達さんクローザー化）", "月120件に戻す", f"+{(120-apo_try['2026-12'])*(tryc[2]/100)*tot_try['rate']:.1f}件", "平井さん→WANTT新人のアポ教育、大島・瓜生のアポ消化"],
        ["⑤", "報告の抜け", "柚木さん 報告漏れの少なさ 44%（カード）", "90%以上", "数字の正確化", "商談報告・日報をその日のうちに"],
    ]
    wrapw = [4, 14, 24, 10, 9, 26]
    rows = [[S.wrap(c, wrapw[j], 4) for j, c in enumerate(r_)] for r_ in rows]
    tb = fig.add_axes([0.03, 0.12, 0.94, 0.70]); tb.axis("off")
    t = tb.table(cellText=rows, colLabels=hdr, loc="upper center", cellLoc="left", colWidths=[0.05, 0.16, 0.27, 0.12, 0.11, 0.29])
    t.auto_set_font_size(False); t.set_fontsize(9.5); t.scale(1, 4.3)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        cell.get_text().set_wrap(True)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
        elif r_ == 1:
            cell.set_facecolor("#FFF4CC")
    fig.text(0.04, 0.09, "※効果は『その1点だけ達成した場合』の月あたり純契約の増分（直近3か月の成約率・単価で試算）。複数を同時にやっても単純合算にはならない", fontsize=9.5, color=SUB)
    S.save(pdf, fig)

    # ---------- 3 傾向と課題 ----------
    fig = page("傾向から見える課題", "月ごとの動き → 何が課題か")
    mm = MONTHS
    panels = [
        ("アポ数（件/月・TRY4名の日報）", [apo_try[m] for m in mm], "{:.0f}件", NAVY,
         f"アポ {int(apo_try[mm[0]])}→{int(apo_try[mm[2]])}件と減少 → 商談の元が減っている（山川さん離脱・安達さんのクローザー化）"),
        ("商談数（件/月・TRYクローザー）", [trym[m]["n"] for m in mm], "{:.0f}件", BLUE,
         f"商談は{trym[mm[0]]['n']}→{trym[mm[1]]['n']}→{trym[mm[2]]['n']}件。アポが減っても商談は保てたが、柚木さん1人に集中"),
        ("クーリングオフ率（％・取消÷契約）", [trym[m]["co"] * 100 for m in mm], "{:.0f}%", RED,
         f"取消率 {trym[mm[0]]['co']*100:.0f}→{trym[mm[1]]['co']*100:.0f}→{trym[mm[2]]['co']*100:.0f}%と月で大きく振れる。安定して下げる仕組み（契約後フォロー）が無い"),
        ("純契約（件/月）", [trym[m]["net"] for m in mm], "{:.0f}件", GREEN,
         f"純契約 {trym[mm[0]]['net']}→{trym[mm[1]]['net']}→{trym[mm[2]]['net']}件と増加。ただし11月は商談{trym[mm[1]]['n']}件でも取消{trym[mm[1]]['can']}件で純契約{trym[mm[1]]['net']}件。取消を減らせば商談数以上に純契約が伸びる"),
    ]
    for i, (ttl, vals, fmt, col, msg) in enumerate(panels):
        x0 = 0.05 + (i % 2) * 0.48
        y0 = 0.50 if i < 2 else 0.10
        ax = fig.add_axes([x0, y0 + 0.07, 0.40, 0.22]); axstyle(ax)
        ax.bar(range(3), vals, color=col, width=0.5)
        for j, v in enumerate(vals):
            ax.text(j, v + max(vals) * 0.03, fmt.format(v), ha="center", fontsize=10.5, color=INK, fontweight="bold")
        ax.set_xticks(range(3)); ax.set_xticklabels(["10月", "11月", "12月"]); ax.set_ylim(0, max(vals) * 1.25 if max(vals) else 1)
        ax.set_title(ttl, fontsize=11, loc="left")
        fig.text(x0, y0 + 0.02, S.wrap("→ " + msg, 42, 3), fontsize=10.5, color=RED, va="top", fontweight="bold")
    S.save(pdf, fig)

    # ---------- 2 TRYの推移と全社比 ----------
    fig = page("過去の営業成績：TRYGROUPと全社の推移", "契約・売上とTRYのシェア")
    ax = fig.add_axes([0.06, 0.18, 0.40, 0.58]); axstyle(ax)
    ms = ["2026-08", "2026-09"] + MONTHS
    x = np.arange(len(ms))
    ax.bar(x - 0.2, [allm[m]["net"] for m in ms], 0.38, color=GRAY, label="全社 純契約")
    try_n = [fun([r for r in try_rows if mon(r) == m])["net"] for m in ms]
    ax.bar(x[2:] + 0.2, try_n[2:], 0.38, color=NAVY, label="TRY 純契約")
    ax.text(0.2, 3, "TRYは\n商談DBに\n記録なし", ha="center", fontsize=9, color=SUB)
    ax.text(1.2, 3, "TRYは\n商談DBに\n記録なし", ha="center", fontsize=9, color=SUB)
    for i, m in enumerate(ms):
        ax.text(i - 0.2, allm[m]["net"] + 0.4, f"{allm[m]['net']}件", ha="center", fontsize=10, color=SUB)
        if i >= 2:
            ax.text(i + 0.2, try_n[i] + 0.4, f"{try_n[i]}件", ha="center", fontsize=10, color=NAVY, fontweight="bold")
    ax.set_xticks(x); ax.set_xticklabels([m[5:] + "月" for m in ms]); ax.legend(frameon=False, fontsize=10)
    ax.set_title("純契約（単位：件/月、商談日の月）", fontsize=12, color=INK, loc="left")
    ax2 = fig.add_axes([0.55, 0.18, 0.40, 0.58]); axstyle(ax2)
    xs = np.arange(len(MONTHS))
    ax2.bar(xs - 0.2, [allm[m]["amt"] for m in MONTHS], 0.38, color=GRAY, label="全社")
    ax2.bar(xs + 0.2, [trym[m]["amt"] for m in MONTHS], 0.38, color=TEAL, label="TRY")
    for i, m in enumerate(MONTHS):
        ax2.text(i + 0.2, trym[m]["amt"] + 60, f"{trym[m]['amt']:.0f}\n({share_a[m]*100:.0f}%)", ha="center", fontsize=9.5, color=TEAL)
        ax2.text(i - 0.2, allm[m]["amt"] + 60, f"{allm[m]['amt']:.0f}", ha="center", fontsize=9.5, color=SUB)
    ax2.set_xticks(xs); ax2.set_xticklabels([m[5:] + "月" for m in MONTHS]); ax2.legend(frameon=False, fontsize=10)
    ax2.set_title("純売上（単位：万円/月、カッコ内＝全社に占めるTRY％）", fontsize=12, color=INK, loc="left")
    jr = {m: sum((r.get("実質売上（万円）") or 0) for r in perf if (r.get("実績日") or "")[:7] == m and r.get("メンバー") in TRY) for m in ms}
    fig.text(0.06, 0.84, f"TRYの商談は10月から商談DBで追える。全社シェア（件数）：10月 {share_n['2026-10']*100:.0f}%／11月 {share_n['2026-11']*100:.0f}%／12月 {share_n['2026-12']*100:.0f}%", fontsize=11.5, color=INK)
    fig.text(0.06, 0.80, "（8〜9月の参考）日報ベースの実質売上（按分後・取消控除後）TRY4名計： " + "／".join(f"{m[5:]}月 {jr[m]:.0f}万円" for m in ms), fontsize=11, color=SUB)
    foot(fig, "12月は12/26時点。純契約＝契約のまま残っているもの（クーリングオフ・審査落ちは除く）")
    S.save(pdf, fig)

    # ---------- 3 内訳（個人別） ----------
    fig = page("TRYGROUPの内訳：誰が何を担っているか", "アポ数（日報）と契約（クローザー）")
    ax = fig.add_axes([0.06, 0.2, 0.42, 0.56]); axstyle(ax)
    bot = np.zeros(3)
    cols = {"安達": NAVY, "平井": BLUE, "柚木": TEAL, "山川": GRAY}
    for w in ["安達", "平井", "柚木", "山川"]:
        v = np.array([pm(perf, w, m, "アポ数") for m in MONTHS], float)
        ax.bar(np.arange(3), v, bottom=bot, color=cols[w], label=w, width=0.55)
        for i in range(3):
            if v[i] >= 6:
                ax.text(i, bot[i] + v[i] / 2, f"{int(v[i])}件", ha="center", va="center", color="white", fontsize=10)
        bot += v
    for i in range(3):
        ax.text(i, bot[i] + 3, f"計{int(bot[i])}件", ha="center", fontsize=11, color=INK, fontweight="bold")
    ax.set_xticks(range(3)); ax.set_xticklabels(["10月", "11月", "12月(〜26日)"]); ax.legend(frameon=False, ncol=4, fontsize=10, loc="upper right")
    ax.set_title("アポ数（単位：件/月、個人日報）", fontsize=12, loc="left")
    # 表
    rows = [["", "アポ(10→12月)", "稼働(12月)", "アポ/日", "商談", "純契約", "取消"]]
    for w in ["柚木", "安達", "平井", "山川"]:
        a = [pm(perf, w, m, "アポ数") for m in MONTHS]; d12 = days(perf, w, "2026-12")
        c = fun([r for r in deals if r.get("クローザー") == w and mon(r) in MONTHS])
        rows.append([w, "→".join(str(int(v)) for v in a), f"{d12}日", f"{a[2]/d12:.1f}" if d12 else "-", f"{c['n']}件", f"{c['net']}件", f"{c['can']}件"])
    tb = fig.add_axes([0.52, 0.45, 0.45, 0.30]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center", colWidths=[0.11, 0.25, 0.15, 0.12, 0.12, 0.13, 0.12])
    t.auto_set_font_size(False); t.set_fontsize(10); t.scale(1, 2.0)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    src = Counter(r.get("アポインター") for r in deals if r.get("クローザー") == "柚木" and mon(r) in MONTHS)
    fig.text(0.52, 0.36, S.wrap(f"・契約は柚木さんに集中。柚木さんの商談の出所（アポインター別）：安達{src['安達']}／平井{src['平井']}／柚木自身{src['柚木']}／山川{src['山川']}。安達さんのアポが最大の供給源", 34, 4), fontsize=11, color=INK, va="top")
    fig.text(0.52, 0.22, S.wrap("・山川さんは11月で離脱（12月予算78.3万円は未使用）。平井さんは稼働が安定しているが、アポ→商談化率が低い", 34, 3), fontsize=11, color=INK, va="top")
    foot(fig, "山川さんの商談はクローザーとして商談DBに無し。アポは日報ベース")
    S.save(pdf, fig)

    # ---------- 4 個人の成長 ----------
    fig = page("個人の成長：アポ・商談の月次推移", "安達・平井のアポ/稼働日、柚木の商談と純契約")
    ax = fig.add_axes([0.06, 0.2, 0.42, 0.52]); axstyle(ax)
    ms5 = ["2026-08", "2026-09"] + MONTHS
    for w, c in (("安達", NAVY), ("平井", BLUE), ("山川", GRAY)):
        y = [pm(perf, w, m, "アポ数") / days(perf, w, m) if days(perf, w, m) else np.nan for m in ms5]
        ax.plot(range(5), y, marker="o", color=c, label=w, lw=2.2)
        for i, v in enumerate(y):
            if not np.isnan(v):
                ax.text(i, v + 0.08, f"{v:.1f}", ha="center", fontsize=9, color=c)
    ax.set_xticks(range(5)); ax.set_xticklabels([m[5:] + "月" for m in ms5]); ax.legend(frameon=False, fontsize=10)
    ax.set_title("アポ数 ÷ 稼働日（単位：件/日、日報ベース）", fontsize=12, loc="left")
    ax = fig.add_axes([0.55, 0.2, 0.40, 0.52]); axstyle(ax)
    c_n = [clo["柚木"][m]["n"] for m in MONTHS]; c_net = [clo["柚木"][m]["net"] for m in MONTHS]; c_can = [clo["柚木"][m]["can"] for m in MONTHS]
    xx = np.arange(3)
    ax.bar(xx - 0.27, c_n, 0.26, color=GRAY, label="商談")
    ax.bar(xx, c_net, 0.26, color=NAVY, label="純契約")
    ax.bar(xx + 0.27, c_can, 0.26, color=RED, label="取消")
    for i in range(3):
        for dx, v, col in ((-0.27, c_n[i], SUB), (0, c_net[i], NAVY), (0.27, c_can[i], RED)):
            ax.text(i + dx, v + 0.3, str(v), ha="center", fontsize=10, color=col)
    ax.set_xticks(xx); ax.set_xticklabels(["10月", "11月", "12月"]); ax.legend(frameon=False, fontsize=10)
    ax.set_title("柚木さん（クローザー）単位：件/月", fontsize=12, loc="left")
    def per(w, m):
        return pm(perf, w, m, "アポ数") / days(perf, w, m) if days(perf, w, m) else 0
    a_per = [per("安達", m) for m in ("2026-09", "2026-10", "2026-11", "2026-12")]
    h_per = [per("平井", m) for m in ("2026-08", "2026-09", "2026-10", "2026-11", "2026-12")]
    fig.text(0.06, 0.85, f"・安達さん：アポ/日は 9月{a_per[0]:.1f}→10月{a_per[1]:.1f}→11月{a_per[2]:.1f}→12月{a_per[3]:.1f}。12/13からクローザー（{adachi['n']}商談・契約0）に移り、アポ量は落ちている", fontsize=11, color=INK)
    fig.text(0.06, 0.815, "・平井さん：アポ/日は " + "→".join(f"{v:.1f}" for v in h_per) + "（8月〜12月）。稼働は安定、アポ→商談化率11%（カード）が課題", fontsize=11, color=INK)
    foot(fig, "クーリングオフは柚木さんの取消を含む。12月は12/26時点")
    S.save(pdf, fig)

    # ---------- 5 スキルデータ ----------
    fig = page("スキルデータ：評価カード（5点満点）", "全社の同じ役割の平均と比較（12/18時点）")

    def score(c, k):
        v = (c["t"].get(k) or ["", ""])[1]
        try:
            return float(v)
        except ValueError:
            return None

    ap_cards = [c for c in cards if c["tag"] in ("クロ（アポ分）", "") and "稼働率（日数）" in c["t"]]
    keys = ["稼働率（日数）", "訪問量", "対話力", "アポ取得力", "商談化率", "有効商談力", "即決率", "成約率", "クーリングオフの少なさ"]
    avg = [np.mean([score(c, k) for c in ap_cards if score(c, k) is not None]) for k in keys]
    labs = [k.replace("（日数）", "").replace("クーリングオフの少なさ", "CO少なさ") for k in keys]
    ang = np.linspace(0, 2 * np.pi, len(keys), endpoint=False)
    angc = np.concatenate([ang, ang[:1]])
    pick = [("安達", "クロ（アポ分）", NAVY), ("平井", "", "#E07B39"), ("柚木", "クロ（アポ分）", TEAL)]
    for i, (nm, tag, col) in enumerate(pick):
        ax = fig.add_axes([0.04 + i * 0.325, 0.31, 0.28, 0.40], polar=True)
        ax.set_theta_offset(np.pi / 2); ax.set_theta_direction(-1)
        c = next(c for c in cards if c["name"] == nm and c["tag"] == tag)
        v = [score(c, k) or 0 for k in keys]
        ax.plot(angc, v + v[:1], color=col, lw=2.6, marker="o", ms=5)
        ax.fill(angc, v + v[:1], color=col, alpha=0.18)
        av = list(avg)
        ax.plot(angc, av + av[:1], color=GOLD, lw=1.6, ls="--")
        ax.set_xticks(ang); ax.set_xticklabels(labs, fontsize=8.5)
        ax.set_ylim(0, 5); ax.set_yticks([1, 2, 3, 4, 5]); ax.set_yticklabels(["1", "2", "3", "4", "5"], fontsize=7, color=SUB)
        ax.set_rlabel_position(90)
        fig.text(0.18 + i * 0.325, 0.765, nm, fontsize=15, fontweight="bold", color=col, ha="center")
    fig.text(0.04, 0.255, "各チャートの数値は点数（5点満点）。黄色の破線＝全社の同じ役割の平均。", fontsize=10, color=SUB)
    cl = {c["name"]: c for c in cards if c["tag"].startswith("クロ") and "アポ分" not in c["tag"]}
    fig.text(0.04, 0.225, "クローザーとしての指標（括弧内は点数）", fontsize=11.5, fontweight="bold", color=NAVY)
    for j, nm in enumerate(("柚木", "安達")):
        c = cl[nm]
        txt = f"{nm}（{c['n']}）\n" + "\n".join(f"{k}：{c['t'].get(k, ['', ''])[0]}（{c['t'].get(k, ['', ''])[1]}点）" for k in ("成約率", "即決率", "クーリングオフの少なさ", "客単価"))
        fig.text(0.04 + j * 0.46, 0.205, txt, fontsize=9, color=SUB, va="top", linespacing=1.5)
    fig.text(0.04, 0.855, "安達さん＝アポ取得力・対話力は5点（2.9件/日・対話率51%）。弱いのは訪問量・有効商談力・成約。", fontsize=11, color=INK)
    fig.text(0.04, 0.825, "柚木さん＝即決力・有効商談力は強いが、クーリングオフ（取消）の少なさと報告が弱点。", fontsize=11, color=INK)
    foot(fig, "スコアは各指標の達成度を5点に換算したもの（スキル評価カードの定義に従う）")
    S.save(pdf, fig)

    # ---------- 6 他社比較（全代理店） ----------
    fig = page("他社比較：どの会社がどれくらいか", "代理店別・直近3か月（10〜12月）")
    mdefs = [("成約率", "%", True, "契約÷商談（高いほど良い）"), ("クーリングオフ率", "%", False, "取消÷契約（低いほど良い）"),
             ("客単価", "万円", True, "純契約の平均（高いほど良い）"), ("クローザー1人の月純契約", "件", True, "1人あたり（高いほど良い）"),
             ("アポ/稼働日", "件", True, "日報アポ÷アポのあった日"), ("商談化率", "%", True, "アポ→商談（高いほど良い）")]
    readout = []
    for i, (key, unit_, hi, desc) in enumerate(mdefs):
        ax = fig.add_axes([0.075 + (i % 3) * 0.31, 0.52 if i < 3 else 0.10, 0.19, 0.24]); axstyle(ax)
        items = [(a, MET[a][key]) for a in MET if MET[a][key] is not None]
        items.sort(key=lambda x: x[1], reverse=hi)
        names_ = [a for a, _ in items][::-1]; vals_ = [v for _, v in items][::-1]
        ax.barh(range(len(items)), vals_, color=[NAVY if a == "TRYGROUP" else GRAY for a in names_], height=0.65)
        for j, v in enumerate(vals_):
            ax.text(v + max(vals_) * 0.02, j, f"{v:.0f}{unit_}" if key != "クローザー1人の月純契約" and key != "アポ/稼働日" else f"{v:.1f}{unit_}", va="center", fontsize=8.5, color=INK)
        ax.set_yticks(range(len(items))); ax.set_yticklabels([a.replace("TRYGROUP", "TRY") for a in names_], fontsize=8.5)
        ax.set_xlim(0, max(vals_) * 1.3); ax.tick_params(axis="x", labelsize=8)
        ax.set_title(f"{key}\n{desc}", fontsize=9.5, loc="left")
        tr = [k for k, (a, _) in enumerate(items) if a == "TRYGROUP"]
        if tr:
            readout.append((key, tr[0] + 1, len(items), items[0], dict(items)["TRYGROUP"], hi))
    fig.text(0.04, 0.855, "紺＝TRYGROUP。商談DBに記録のある代理店を同じ方法で集計（商談10件以上／契約5件以上／アポ50件以上でサンプルが少ない会社は除外。NoMax・VIZZなどは件数不足）", fontsize=10, color=SUB)
    S.save(pdf, fig)

    fig = page("他社比較の読み取り", "TRYは何位か・一番良い会社との差")
    rows = [["指標", "TRYの値", "順位", "最も良い会社", "その値", "差"]]
    for key, rank, n_, (a0, v0), vt, hi in readout:
        u = "%" if key in ("成約率", "クーリングオフ率", "商談化率") else ("万円" if key == "客単価" else "件")
        f1 = "{:.1f}" if key in ("クローザー1人の月純契約", "アポ/稼働日") else "{:.0f}"
        rows.append([key, f1.format(vt) + u, f"{rank}位/{n_}社", a0.replace("TRYGROUP", "TRY"), f1.format(v0) + u, (f"TRYが{f1.format(abs(v0 - vt))}{u}低い" if hi else f"TRYが{f1.format(abs(v0 - vt))}{u}高い") if rank > 1 else "トップ"])
    tb = fig.add_axes([0.05, 0.38, 0.90, 0.42]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center", colWidths=[0.28, 0.14, 0.12, 0.2, 0.14, 0.12])
    t.auto_set_font_size(False); t.set_fontsize(11); t.scale(1, 2.2)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    lows = sorted(readout, key=lambda x: (x[1] - 1) / max(x[2] - 1, 1), reverse=True)
    txt = [f"・TRYが相対的に弱い指標：" + "、".join(f"{k}（{r}位/{n_}社）" for k, r, n_, *_ in lows[:3])]
    txt += [f"・TRYが相対的に強い指標：" + "、".join(f"{k}（{r}位/{n_}社）" for k, r, n_, *_ in lows[::-1][:2])]
    txt += ["・会社別の水準は前ページ。ピタサチの商談化率は日報アポ数が少なく過大に出るため除外。人数・商談数が違うため、件数の少ない会社は参考値"]
    for i, tx in enumerate(txt):
        fig.text(0.05, 0.30 - i * 0.07, S.wrap(tx, 70, 2), fontsize=12, color=INK, va="top")
    S.save(pdf, fig)
    # ---------- 8 シミュレーション ----------
    fig = page("シミュレーション：1つ変えると純契約は何件増えるか", f"基準：月平均 純契約{base_net:.1f}件")
    gross_m = tot_try["gross"] / 3
    sc = []
    sc.append(("現状", base_net, ""))
    for co in (0.30, 0.25, 0.20):
        sc.append((f"クーリングオフ率 {tot_try['co']*100:.0f}%→{co*100:.0f}%", gross_m * (1 - co), f"契約(取消前) 月{gross_m:.1f}件のまま"))
    for r2 in (0.20, 0.25):
        sc.append((f"商談化率 {tryc[2]:.0f}%→{r2*100:.0f}%", apo_avg * r2 * tot_try["rate"], f"アポ月{apo_avg:.0f}件・成約率{tot_try['rate']*100:.0f}%のまま"))
    for up in (1.2, 1.4):
        sc.append((f"アポ数 月{apo_avg:.0f}→{apo_avg*up:.0f}件（+{(up-1)*100:.0f}%）", apo_avg * up * (tot_try["n"] / sum(apo_try.values())) * tot_try["rate"], "商談化率・成約率は現状"))
    for r3 in (0.25, 0.30):
        sc.append((f"成約率 {tot_try['rate']*100:.0f}%→{r3*100:.0f}%", shodan_try * r3, f"商談 月{shodan_try:.1f}件のまま"))
    best = shodan_try * 1.2 * 0.25 * (1 - 0.25) / (1 - tot_try["co"]) * (1 - tot_try["co"]) if False else None
    comb = (apo_avg * 1.2 * (tryc[2] / 100) * (tot_try["gross"] / tot_try["n"]) * (1 - 0.25))
    sc.append(("組合せ：アポ+20%・CO率25%", comb, "商談化率・契約率(取消前)は現状"))
    ax = fig.add_axes([0.30, 0.24, 0.64, 0.60]); axstyle(ax)
    names = [s[0] for s in sc][::-1]; vals = [s[1] for s in sc][::-1]
    ax.barh(range(len(sc)), vals, color=[GOLD if "組合せ" in nm else (GRAY if nm == "現状" else NAVY) for nm in names], height=0.6)
    for i, v in enumerate(vals):
        ax.text(v + 0.05, i, f"{v:.1f}件/月" + ("" if names[i] == "現状" else f"（{v-base_net:+.1f}）"), va="center", fontsize=10.5, color=INK)
    ax.set_yticks(range(len(sc))); ax.set_yticklabels(names, fontsize=10.5); ax.set_xlim(0, max(vals) * 1.3)
    r_ = tot_try["rate"]
    fig.text(0.04, 0.17, "個人の例（成約率は現状のまま）", fontsize=11, fontweight="bold", color=NAVY)
    fig.text(0.04, 0.135, f"・平井さんのアポを月26→40件（+14）：商談化率11%で商談+1.5件 → 純契約 約+{14*0.11*r_:.1f}件/月", fontsize=10.5, color=INK)
    fig.text(0.04, 0.105, f"・安達さんの商談化率16%→20%（アポ月55件）：商談+2.2件 → 純契約 約+{55*0.04*r_:.1f}件/月", fontsize=10.5, color=INK)
    fig.text(0.04, 0.075, f"・柚木さんの商談を月{shodan_try:.0f}件→{shodan_try+3:.0f}件（+3）：純契約 約+{3*r_:.1f}件/月（アポの供給が前提）", fontsize=10.5, color=INK)
    foot(fig, "商談→純契約の率は10〜12月の実績。取消率を下げる＝取消前の契約が残る。アポ→商談化率は日報アポ数との比のため目安")
    S.save(pdf, fig)

    # ---------- 9 安達さんの成長見込み ----------
    fig = page("安達さん（クローザー）の成長見込み", "いつ・どの成約率で、何件取れるか")
    rates = [0.05, 0.10, 0.15, 0.20, 0.25]
    ax = fig.add_axes([0.06, 0.18, 0.46, 0.58]); axstyle(ax)
    shodans = [10, 15, 20]
    for sh, c in zip(shodans, (GRAY, BLUE, NAVY)):
        ax.plot([r * 100 for r in rates], [sh * r for r in rates], marker="o", color=c, lw=2.2, label=f"商談 月{sh}件")
    ax.axhline(3, color=RED, ls="--", lw=1.4); ax.text(5.3, 3.12, "1月の必達 3契約", color=RED, fontsize=10)
    ax.set_xlabel("クローザーとしての成約率（%）", fontsize=10, color=SUB); ax.set_ylabel("月の純契約（件）", fontsize=10, color=SUB)
    ax.legend(frameon=False, fontsize=10, loc="upper left"); ax.set_title("商談数×成約率で見る月の純契約（単位：件/月）", fontsize=12, loc="left")
    ax3 = fig.add_axes([0.58, 0.18, 0.38, 0.58]); ax3.axis("off")
    plan = [["", "商談数", "成約率", "純契約"], ["1月", "12〜15", "10→15%", "1〜2"], ["2月", "14〜16", "15→18%", "2〜3"], ["3月", "16", "18→20%", "3"], ["4月", "16〜18", "20→22%", "3〜4"]]
    t = ax3.table(cellText=plan[1:], colLabels=plan[0], loc="upper center", cellLoc="center")
    t.auto_set_font_size(False); t.set_fontsize(11); t.scale(1, 2.0)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    fig.text(0.58, 0.40, S.wrap("『現実ライン』の置き方：12/13〜26で7商談（週3.5件）。成約率の目安は 柚木さんの純契約率 約22%（取消後）を最終到達点とし、柚木さんの1年目に相当する10%から月+3〜5ptで上げる。", 30, 6), fontsize=10.5, color=INK, va="top")
    fig.text(0.58, 0.27, S.wrap("1月3契約（安達さん個人）は『商談15件×成約率20%』か『商談20件×15%』が必要。12月の0/7からは挑戦ライン。TRY全体の3契約は柚木さん＋安達さんで目指す。", 30, 6), fontsize=10.5, color=RED, va="top")
    fig.text(0.06, 0.84, f"12月：クローザー {adachi['n']}商談（保留4・失注3）・契約0。自アポ分の契約は柚木さんが取っており、アポとしての成約は 5/37（14%）", fontsize=11.5, color=INK)
    S.save(pdf, fig)

    # ---------- 10 月次プラン ----------
    fig = page("月次プラン：柚木は5件で安定、安達は 3→5→6→6", "柚木は2月から+2案（7件）")
    pm_names = ["1月", "2月", "3月", "4月"]
    yz = [5, 5, 5, 5]; ad = [3, 5, 6, 6]; plus = [0, 2, 2, 2]
    ax = fig.add_axes([0.06, 0.20, 0.50, 0.58]); axstyle(ax)
    xp = np.arange(4)
    ax.bar(xp - 0.2, yz, 0.36, color=TEAL, label="柚木")
    ax.bar(xp - 0.2, plus, 0.36, bottom=yz, color="#9ED0DB", label="柚木 +2案")
    ax.bar(xp + 0.2, ad, 0.36, color=NAVY, label="安達")
    tot = [a + b for a, b in zip(yz, ad)]
    tot2 = [a + b + c for a, b, c in zip(yz, ad, plus)]
    for i in range(4):
        ax.text(i - 0.2, yz[i] + plus[i] + 0.2, f"{yz[i]+plus[i]}", ha="center", fontsize=11, fontweight="bold", color=TEAL)
        ax.text(i + 0.2, ad[i] + 0.2, f"{ad[i]}", ha="center", fontsize=11, fontweight="bold", color=NAVY)
        ax.text(i, 10.3, f"計{tot[i]}（+2案 {tot2[i]}）" if plus[i] else f"計{tot[i]}", ha="center", fontsize=10.5, color=INK)
    ax.axhline(8, color=RED, ls="--", lw=1.4); ax.text(3.45, 8.15, "現実的な上限 月8件", color=RED, fontsize=10, ha="right")
    ax.axhline(base_net, color=SUB, ls=":", lw=1.2); ax.text(-0.45, base_net + 0.12, f"現状 柚木 月{base_net:.1f}件", color=SUB, fontsize=9.5)
    ax.set_xticks(xp); ax.set_xticklabels(pm_names); ax.set_ylim(0, 11); ax.legend(frameon=False, fontsize=9.5, ncol=3, loc="upper left", bbox_to_anchor=(0, 0.86))
    ax.set_title("純契約の計画（単位：件/月、1人あたり上限は8件）", fontsize=12, loc="left")
    need_rate = tot_try["rate"]
    rows = [["", "2人計", "+2案", "必要商談*", "必要アポ**", "売上***"]]
    for nm, v, v2 in zip(pm_names, tot, tot2):
        sh = v / need_rate
        rows.append([nm, f"{v}件", f"{v2}件", f"{sh:.0f}件", f"{sh/(tryc[2]/100):.0f}件", f"{v*unit_try:.0f}"])
    tb = fig.add_axes([0.60, 0.40, 0.37, 0.38]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center")
    t.auto_set_font_size(False); t.set_fontsize(10.5); t.scale(1, 2.0)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    fig.text(0.60, 0.34, S.wrap(f"* 2人計の件数ベース。成約率{need_rate*100:.0f}%（直近3か月）／ ** 商談化率{tryc[2]:.0f}% ／ *** 売上（万円）は客単価{unit_try:.0f}万円", 40, 2), fontsize=9, color=SUB, va="top")
    sh8 = 8 / need_rate
    fig.text(0.60, 0.27, S.wrap(f"ギャップ：柚木さんの5契約安定は、現状（商談月{shodan_try:.0f}件・純契約{yuzuki['net']/3:.1f}件）から、①クーリングオフ率39%→25%（約+0.8件）＋②商談を月25件へ（成約率20%）のどちらか／両方が必要。安達さんの5契約（2月）は商談25件＝12/13〜26の7件ペースの約2倍。柚木さん+2案（7契約）は商談35件、月8契約は商談{sh8:.0f}件。", 30, 10), fontsize=10.5, color=INK, va="top")
    S.save(pdf, fig)

    # ---------- 11 関西目標とTRY ----------
    fig = page("関西の目標とTRYの位置づけ（1〜4月）", "単位：万円（売上）・件（契約）・％")
    plan1 = [v * unit_try for v in tot]; plan2 = [v * unit_try for v in tot2]
    ax = fig.add_axes([0.06, 0.20, 0.50, 0.56]); axstyle(ax)
    xm = np.arange(4)
    ax.bar(xm - 0.2, KAN_T, 0.38, color=GRAY, label="関西全体の目標（万円）")
    ax.bar(xm + 0.2, plan1, 0.38, color=NAVY, label="TRYの計画売上（万円）")
    ax.plot(xm + 0.2, plan2, color=RED, marker="D", lw=0, label="柚木+2案の計画売上（万円）")
    for i in range(4):
        ax.text(i - 0.2, KAN_T[i] + 40, f"{KAN_T[i]:,}", ha="center", fontsize=9.5, color=SUB)
        ax.text(i + 0.2, plan1[i] / 2, f"{plan1[i]:,.0f}", ha="center", va="center", fontsize=9.5, color="white")
    ax.set_xticks(xm); ax.set_xticklabels(["1月", "2月", "3月", "4月"]); ax.legend(frameon=False, fontsize=9, loc="upper left")
    ax.set_title("関西の月次目標とTRY計画（単位：万円）", fontsize=11.5, loc="left")
    rows = [["月", "全社目標\n（万円）", "関西目標\n（万円）", "TRY計画\n（万円）", "TRY÷関西\n（％）", "関西の不足\n（万円）", "不足を契約\nに換算（件）"]]
    for i, m_ in enumerate(["1月", "2月", "3月", "4月"]):
        gap_ = KAN_T[i] - plan1[i]
        rows.append([m_, f"{ALL_T[i]:,}", f"{KAN_T[i]:,}", f"{plan1[i]:,.0f}", f"{plan1[i]/KAN_T[i]*100:.0f}", f"{max(gap_, 0):,.0f}", f"{max(gap_, 0)/unit_try:.1f}"])
    tb = fig.add_axes([0.58, 0.40, 0.40, 0.38]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center")
    t.auto_set_font_size(False); t.set_fontsize(9.5); t.scale(1, 2.3)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    k12 = kan_m["2026-12"]
    txts = [
        f"・TRYは1月・2月は関西目標をほぼ満たす計画（1月{plan1[0]/KAN_T[0]*100:.0f}％、2月{plan1[1]/KAN_T[1]*100:.0f}％）。3月以降は関西目標に届かず、不足は3月{max(KAN_T[2]-plan1[2],0):,.0f}万円（約{max(KAN_T[2]-plan1[2],0)/unit_try:.0f}件）、4月{max(KAN_T[3]-plan1[3],0):,.0f}万円（約{max(KAN_T[3]-plan1[3],0)/unit_try:.0f}件）",
        f"・関西の12月実績（商談DB、西宮市など関西エリア）：商談{k12['n']}件、純契約{k12['net']}件、純売上{k12['amt']:,.0f}万円、クーリングオフ率{k12['co']*100:.0f}％",
        "・不足分は福本豊樹・大島・瓜生由来の商談と、柚木+2案で埋める想定（次ページ以降）",
        "・前提：TRYの売上はすべて関西に計上、関西目標は関西全体（TRY以外を含む）",
    ]
    yy = 0.34
    for tx in txts:
        w = S.wrap(tx, 31, 6)
        fig.text(0.58, yy, w, fontsize=9.5, color=INK, va="top")
        yy -= 0.034 * (w.count("\n") + 1) + 0.012
    S.save(pdf, fig)

    # ---------- 12 関西稼働の3名 ----------
    fig = page("関西で稼働するメンバー：福本豊樹・大島・瓜生", "アポインターの実績（日報）")
    kan = ["福本豊樹", "大島", "瓜生"]
    rows = [["名前", "所属", "期間", "稼働日\n（日）", "アポ\n（件）", "アポ/日\n（件/日）", "訪問/日\n（軒/日）", "対面率\n（％）", "商談化\n（商談件数/アポ件数）"]]
    for w in kan:
        mm = [m for m in ("2026-11", "2026-12") if days(perf, w, m)]
        dsum = sum(days(perf, w, m) for m in mm)
        a = sum(pm(perf, w, m, "アポ数") for m in mm); v = sum(pm(perf, w, m, "訪問数") for m in mm); tm = sum(pm(perf, w, m, "対面数") for m in mm)
        sh = len([r for r in deals if r.get("アポインター") == w and r.get("結果") in RES])
        ag = {"福本豊樹": "REVRA Group", "大島": "WANTT", "瓜生": "WANTT"}[w]
        rows.append([w, ag, f"{mm[0][5:]}〜12月" if mm else "-", f"{dsum}", f"{int(a)}", f"{a/dsum:.1f}" if dsum else "-", f"{v/dsum:.0f}" if dsum else "-", f"{tm/v*100:.0f}" if v else "-", f"{sh}件/{int(a)}件"])
    tb = fig.add_axes([0.05, 0.50, 0.90, 0.30]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center")
    t.auto_set_font_size(False); t.set_fontsize(10.5); t.scale(1, 2.2)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    allrows = [(r.get("メンバー"), r.get("アポ数") or 0) for r in perf if (r.get("実績日") or "")[:7] == "2026-12" and r.get("出勤状況") == "出勤" and (r.get("アポ数") or 0) > 0]
    all_per_day = sum(a for _, a in allrows) / len(allrows) if allrows else 0
    bullets(fig, 0.05, 0.42, [
        f"・全社のアポ/稼働日（12月・アポのあった日）は平均 {all_per_day:.1f}件。3名は 1.2〜1.8件/日で平均に近い",
        f"・福本豊樹さん（関西）：商談DBのアポ側に{len([r for r in deals if r.get('アポインター') == '福本豊樹' and r.get('結果') in RES])}件（商談報告の『西の福本アポ』を福本豊樹に統一）。結果の内訳は次の通り：" + "、".join(f"{k}{v}" for k, v in Counter([r.get('結果') for r in deals if r.get('アポインター') == '福本豊樹' and r.get('結果') in RES]).items()),
        "・大島さん・瓜生さん：12月から稼働（5日ずつ）。観測数が少なく、判断は1月のデータが出てから",
        "・大島さんはクローザー早期デビュー（1月からトーク習得）。商談に同席する回数を週1回以上確保する",
    ], size=11.5, gap=0.06)
    S.save(pdf, fig)

    # ---------- 13 教育計画 ----------
    fig = page("教育・指導方針：いつ・誰が・何を・どの数字に効くか", "1月〜4月のスケジュール")
    ax = fig.add_axes([0.20, 0.10, 0.76, 0.66]); ax.set_xlim(0, 16); ax.set_ylim(0, 7); ax.invert_yaxis()
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_yticks([0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5])
    ax.set_yticklabels(["安達（成約）", "平井（アポ教育）", "WANTT新人（アポ）", "大島（クローザー）", "柚木（教育・クロ）", "数字管理（辻×今川）", "TRY全体（契約、件）"], fontsize=11)
    ax.set_xticks([2, 6, 10, 14]); ax.set_xticklabels(["1月", "2月", "3月", "4月"], fontsize=11); ax.xaxis.tick_top()
    ax.tick_params(length=0)
    for x0 in (0, 4, 8, 12, 16):
        ax.axvline(x0, color=LINE, lw=1)
    bars = [
        (0, 0.5, 0, 16, NAVY, "週1回のロープレ＋柚木さん同席 → 成約率10%→20%"),
        (1, 0.5, 0, 16, BLUE, "新人アポの同行・日次振り返り（アポ/日 1.2→1.8）"),
        (2, 0.5, 2, 16, TEAL, "平井さんの型で稼働を揃える → アポ/日1.2以上"),
        (3, 0.5, 0, 8, GOLD, "1月：トーク習得（動画・ロープレ）"),
        (3, 0.5, 8, 16, "#B8860B", "3月〜：クローザー商談 月5件→"),
        (4, 0.5, 0, 6, GRAY, "1月：自分の契約優先（2件）"),
        (4, 0.5, 6, 16, TEAL, "2月〜：安達・大島の商談に同席して教育（週2回）"),
        (5, 0.5, 0, 16, "#6B4EA2", "1月〜：TRYGROUPの辻さんと今川が連携し、数字管理を都度すり合わせる"),
        (6, 0.5, 0, 4, RED, f"計{tot[0]}件"),
        (6, 0.5, 4, 8, RED, f"計{tot[1]}件"),
        (6, 0.5, 8, 16, RED, f"計{tot[2]}件"),
    ]
    for row, h, a, b, c, txt in bars:
        ax.add_patch(plt.Rectangle((a, row + 0.1), b - a, 0.8, color=c, alpha=0.9))
        ax.text(a + 0.15, row + 0.5, txt, color="white", va="center", fontsize=9.5)
    fig.text(0.04, 0.855, "見解：平井さんのアポ取得力は1.4件/日で全社中位。安達さん（2.9件/日・対話率51%）の同行も組み合わせると、WANTT新人の立ち上がりが早い", fontsize=10.5, color=INK)
    foot(fig, "教育の割り振り（平井→WANTT新人のアポ、大島の早期デビュー、柚木の教育者化、安達の1月成約）は今川さんの方針。数字目標は本資料の試算")
    S.save(pdf, fig)

    # ---------- 14 来期予算設計 ----------
    fig = page("来期の予算設計：全社の何％か", "単位：万円（売上）・件（契約）・％")
    try_plan = [try_bud12] + plan1
    ax = fig.add_axes([0.06, 0.18, 0.46, 0.58]); axstyle(ax)
    ax.bar(range(5), try_plan, color=[GRAY] + [NAVY] * 4, width=0.55)
    for i, v in enumerate(try_plan):
        ax.text(i, v + 20, f"{v:,.0f}", ha="center", fontsize=10.5, color=INK, fontweight="bold")
    ax.set_xticks(range(5)); ax.set_xticklabels(["12月\n(現行予算)", "1月", "2月", "3月", "4月"])
    ax.set_title("TRYの売上予算案（単位：万円）", fontsize=12, loc="left")
    rows = [["月", "契約\n（件）", "TRY売上\n（万円）", "全社目標\n（万円）", "TRY÷全社\n（％）"]]
    rows.append(["12月(現行)", "-", f"{try_bud12:,.0f}", f"{all_bud['2026-12']:,.0f}", f"{try_bud12/all_bud['2026-12']*100:.1f}"])
    for i, m_ in enumerate(["1月", "2月", "3月", "4月"]):
        rows.append([m_, f"{tot[i]}", f"{plan1[i]:,.0f}", f"{ALL_T[i]:,}", f"{plan1[i]/ALL_T[i]*100:.1f}"])
    rows.append(["2月 +2案", f"{tot2[1]}", f"{plan2[1]:,.0f}", f"{ALL_T[1]:,}", f"{plan2[1]/ALL_T[1]*100:.1f}"])
    tb = fig.add_axes([0.55, 0.38, 0.43, 0.40]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center")
    t.auto_set_font_size(False); t.set_fontsize(10); t.scale(1, 2.1)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
    fig.text(0.55, 0.30, S.wrap(f"全社の月次目標：1月4,000万円→2月6,500万円→3月8,000万円→4月1億円。TRYの計画は件数×客単価{unit_try:.0f}万円で、全社比は1月{plan1[0]/ALL_T[0]*100:.0f}％→2月{plan1[1]/ALL_T[1]*100:.0f}％→3月{plan1[2]/ALL_T[2]*100:.0f}％→4月{plan1[3]/ALL_T[3]*100:.0f}％。全社目標が伸びる3〜4月はTRYの比率が下がるため、追加の商談源（大島・瓜生・福本豊樹）が必要。", 32, 7), fontsize=10.5, color=INK, va="top")
    S.save(pdf, fig)

    # ---------- 15 裏付け施策 ----------
    fig = page("裏付けの施策：クーリングオフ対策と年始の立ち上がり", "今川さん方針（2026-12-26）")
    meas = [
        ("① クーリングオフ対策（最優先）", "取消率39%を下げれば、同じ契約数でも純契約が増える。柚木さんの5件安定の主な裏付け。クロージング後の確認・契約書の説明・契約後フォローを型にする"),
        ("② 年始最初のクローザーMT", "年末年始でトークがなまるため、最初の週のMTに時間を割く。年末までの課題の復習・対策・ポイント確認（取消の出た案件、失注・保留の理由）"),
        ("③ ホームページ整備（裏側）", "1月から施工実績やトピックスを更新する流れを構築。商談時・契約後の安心材料（クーリングオフ・審査落ちの低下、商談の質）につなげる"),
        ("④ 柚木さん+2案の前提", "アポは大島さん・瓜生さんの分も柚木さんが中心に消化。成約率25%（クーリングオフ対策後の純契約ベース）を置く"),
        ("⑤ 数字管理の連携（1月〜）", "TRYGROUPの辻さんと今川が連携し、数字管理を都度すり合わせる（契約・取消・商談数・アポ数の確認と、計画とのずれの修正）"),
    ]
    for i, (h, b) in enumerate(meas):
        yy = 0.80 - i * 0.155
        S.card(fig, 0.05, yy - 0.12, 0.90, 0.14, color=BG)
        fig.text(0.07, yy - 0.055, h, fontsize=13.5, fontweight="bold", color=NAVY, va="center")
        fig.text(0.36, yy - 0.055, S.wrap(b, 44, 3), fontsize=11.5, color=INK, va="center")
    S.save(pdf, fig)

    # ---------- 16 2月1,500万円の計算式 ----------
    def apo_conv(who, ms_):
        a = sum(pm(perf, who, m, "アポ数") for m in ms_)
        d = len([r for r in deals if r.get("アポインター") == who and r.get("結果") in RES and mon(r) in ms_])
        return d / a if a else 0, a, d
    c_h, a_h, d_h = apo_conv("平井", MONTHS)
    c_f, a_f, d_f = apo_conv("福本豊樹", ["2026-11", "2026-12"])
    ref = (c_h + c_f) / 2
    Q = 0.7
    CR = 0.25
    unit = unit_try
    oshima_day = pm(perf, "大島", "2026-12", "アポ数") / max(days(perf, "大島", "2026-12"), 1)
    uryu_day = pm(perf, "瓜生", "2026-12", "アポ数") / max(days(perf, "瓜生", "2026-12"), 1)
    WD = 20
    apo_new = (oshima_day + uryu_day) * WD
    s_add = apo_new * ref * Q            # 質0.7掛けした商談数（柚木が消化）
    s_yz = shodan_try                    # 柚木の現状商談（月）
    s_ad = 15                            # 安達：12/13〜26の7件ペース（週3.5件）
    eff = s_yz + s_ad + s_add
    sales = unit * CR * eff
    target = 1500
    need_eff = target / (unit * CR)
    gap = need_eff - eff
    fig = page("2月1,500万円（関西）になる計算式", "柚木+2案ベース／成約率25％／大島・瓜生のアポは柚木さん中心で消化")
    S.card(fig, 0.04, 0.60, 0.92, 0.25, color=BG)
    fig.text(0.06, 0.82, "売上（万円）＝ 客単価 × 成約率 × ｛ 柚木の商談数 ＋ 安達の商談数 ＋ 質係数 × 大島・瓜生由来の商談数 ｝", fontsize=14, fontweight="bold", color=NAVY, va="top")
    fig.text(0.06, 0.755, f"大島・瓜生由来の商談数 ＝（大島 {oshima_day:.1f}件/日 ＋ 瓜生 {uryu_day:.1f}件/日）× 稼働{WD}日 × 商談化率（平井さん・福本豊樹さんの平均）", fontsize=11.5, color=INK, va="top")
    fig.text(0.06, 0.715, f"客単価 {unit:.0f}万円（TRY純契約の平均）／成約率 {CR*100:.0f}%（クーリングオフ対策後の純契約ベース）／質係数 {Q}（平井さん・福本豊樹さんの0.7掛け）", fontsize=11.5, color=INK, va="top")
    fig.text(0.06, 0.675, f"必要な『有効商談数』＝ {target:,}万円 ÷（{unit:.0f}万円 × {CR*100:.0f}%）＝ {need_eff:.1f}件／月", fontsize=12.5, fontweight="bold", color=RED, va="top")
    rows = [["項目", "計算", "月の商談数"],
            ["柚木（現状）", f"10〜12月の月平均", f"{s_yz:.1f}"],
            ["安達（12/13〜26の週3.5件ペース）", "7件÷2週×4.3週≒15", f"{s_ad:.0f}"],
            ["大島・瓜生由来（質0.7掛け）", f"{apo_new:.0f}アポ×商談化率{ref*100:.1f}%×0.7", f"{s_add:.1f}"],
            ["有効商談数 合計", "", f"{eff:.1f}"],
            ["売上見込み（万円）", f"{eff:.1f}×{CR*100:.0f}%×{unit:.0f}", f"{sales:.0f}"],
            [f"1,500万円との差", f"必要{need_eff:.1f}－現状{eff:.1f}", f"{gap:+.1f}件（{(sales-target):+.0f}万円）"]]
    tb = fig.add_axes([0.05, 0.12, 0.55, 0.45]); tb.axis("off")
    t = tb.table(cellText=rows[1:], colLabels=rows[0], loc="upper center", cellLoc="center", colWidths=[0.42, 0.38, 0.20])
    t.auto_set_font_size(False); t.set_fontsize(10.5); t.scale(1, 2.0)
    for (r_, c_), cell in t.get_celld().items():
        cell.set_edgecolor(LINE)
        if r_ == 0:
            cell.set_facecolor(NAVY); cell.get_text().set_color("white")
        if r_ in (5, 6):
            cell.set_facecolor("#FFF4CC")
    fig.text(0.64, 0.55, "参照した実績（商談DB・日報）", fontsize=11.5, fontweight="bold", color=NAVY)
    bullets(fig, 0.64, 0.51, [
        f"・平井さん：アポ{a_h:.0f}件→商談{d_h}件（{c_h*100:.1f}%）",
        f"・福本豊樹さん：アポ{a_f:.0f}件→商談{d_f}件（{c_f*100:.1f}%）。商談DBにはクローザー分が少なく、実際より低く出ている可能性",
        f"・大島さん {oshima_day:.1f}件/日、瓜生さん {uryu_day:.1f}件/日（12月・各5日の実績）",
        f"・柚木+2案の必要商談は成約率25%で 7件÷25%＝28件。安達さん5件は20件",
        f"・つまり +2案の12契約には有効商談{12/CR:.0f}件が必要。見込みは{eff:.0f}件で、残り約{12/CR-eff:.0f}件は自アポ・アポインターの供給で埋める",
    ], size=10.5, gap=0.055, width=34)
    foot(fig, "質係数0.7・成約率25%・稼働20日は今川さん指定／想定。商談化率は直近の実績から算出（福本豊樹さんは観測数が少ない）")
    S.save(pdf, fig)

    global CTX
    CTX = dict(locals())
    pdf.close()
    print("出力:", out, "ページ数:", n[0])


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "try_deck.pdf")
