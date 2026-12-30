"""代理店中心の週次MT資料（水曜〜火曜の1週間・期間指定）を作る。2026-12-22 今川さん指示。

  python tools/shuuji/build_agency_deck.py 2026-12-16 2026-12-22 出力.pdf [--month-end 2026-12-31]

構成（代理店の順は AGENCY_ORDER）:
  1. 全社合計（週の数字・月の予実・ラスト1週に必要な数字・代理店別の一覧）
  2. 代理店ごとに：数字（全社平均との比較）→ 代理店の評価（強み・ウィークポイント・誰が足を引っ張り誰が優れているか・今週の重点目標）→ 個人の評価
データ: Notion「実績DB」「商談案件一覧」「予算と達成率」。配信はしない（PDFを出すだけ）。
目標・必要数の考え方: 残り＝月予算－月の実質売上（契約金額－キャンセル金額）。クローザーは平均契約単価で割って必要な契約件数、
アポインターは1アポ7.5万円（朝のカードと同じ）で割って必要なアポ数。残り稼働日は水〜日と祝日の月火。
"""
import datetime as dt
import math
import os
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "scripts"))
import build_slides as S  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402
from monthly_budget_floor import NOTION_VERSION_V2, notion, prop_text, query_all  # noqa: E402

PERF_DB = "f11afda4-a39d-4139-8e12-817d3f70267b"
BUDGET_DB = "b1809b1a-e82d-4032-ac86-a32d165d475d"
AGENCY_ORDER = ["ピタサチ", "wanny", "ネクアス", "TRYGROUP", "未来VISION", "VIZZ", "REVRA Group", "チーム虎春", "NoMax", "meilo", "WANTT", "自社E.L.P"]
DEAL_DB = "8958bbaf-2c24-4e94-97b2-4c801e60cb37"
ALIAS = {"株式会社未来VISION": "未来VISION", "未来VISION株式会社": "未来VISION", "NoMax株式会社": "NoMax", "株式会社meilo": "meilo", "自社E.L.P": "自社E.L.P"}
EXTRA_AGENCY = {"山下": "自社E.L.P", "瓜生": "WANTT", "大島": "WANTT", "河野": "WANTT", "山川": "TRYGROUP", "下高": "NoMax", "小川": "ネクアス"}
APO_UNIT = 7.5   # 1アポ＝7.5万円（朝のカードと同じ）
NUMS = ["訪問数", "在宅数", "対面数", "対象数", "対話数", "アポ数", "契約", "契約金額（万円）", "キャンセル金額（万円）", "失注", "保留", "AC数", "クーリン", "審査落",
        "契約（アポ）", "失注（アポ）", "保留（アポ）", "片面数", "ケツアリ数", "片面数（アポ）", "ケツアリ数（アポ）"]


def num(p, k):
    return ((p["properties"].get(k) or {}).get("number")) or 0


def formula_str(p, k):
    f = (p["properties"].get(k) or {}).get("formula") or {}
    return f.get(f.get("type")) or ""


def fetch(period_start, period_end, month_start):
    rows = query_all(f"/data_sources/{PERF_DB}/query", {"and": [
        {"property": "実績日", "date": {"on_or_after": month_start.isoformat()}},
        {"property": "実績日", "date": {"on_or_before": period_end.isoformat()}}]}, NOTION_VERSION_V2)
    perf = []
    for r in rows:
        d = (((r["properties"].get("実績日") or {}).get("date")) or {}).get("start", "")[:10]
        who = prop_text(r, "メンバー")
        if not d or not who:
            continue
        rec = {"who": who, "date": dt.date.fromisoformat(d), "agency": formula_str(r, "所属"), "role": formula_str(r, "役割")}
        rec.update({k: num(r, k) for k in NUMS})
        perf.append(rec)
    budget = {}
    for p in query_all(f"/data_sources/{BUDGET_DB}/query", {"property": "年月（YYYY-MM）", "rich_text": {"equals": month_start.strftime('%Y-%m')}}, NOTION_VERSION_V2):
        w = prop_text(p, "メンバー")
        if w:
            budget[w] = {"agency": prop_text(p, "代理店"), "budget": (p["properties"].get("予算（万円）") or {}).get("number") or 0}
    return perf, budget


def fetch_deals(ps, pe):
    """期間の商談を1件ずつ。有効商談かどうか（片面・ケツアリは無効）も判定する。"""
    rows = query_all(f"/data_sources/{DEAL_DB}/query", {"and": [
        {"property": "商談日時", "date": {"on_or_after": ps.isoformat()}},
        {"property": "商談日時", "date": {"on_or_before": pe.isoformat()}}]}, NOTION_VERSION_V2)
    out = []
    for p in rows:
        res = ((p["properties"].get("結果") or {}).get("status") or {}).get("name", "")
        if res in ("", "商談予定", "AC"):
            continue
        d = (((p["properties"].get("商談日時") or {}).get("date")) or {}).get("start", "")[:10]
        memo = prop_text(p, "備考")
        inv_f = formula_str(p, "片面・ケツアリ")
        kind = "ケツアリ" if ("ケツアリ" in memo or "ケツアリ" in inv_f) else ("片面" if ("片面" in memo or "片面" in inv_f) else "")
        closer, appo = prop_text(p, "クローザー"), prop_text(p, "アポインター")
        why = (prop_text(p, "ネック・保留理由") or memo).replace("\n", " ")
        out.append({"date": dt.date.fromisoformat(d), "cust": prop_text(p, "お客様名"), "closer": closer, "creator": appo or closer, "res": res, "invalid": kind, "why": why})
    return out


def agency_name(who, budget, perf_agency):
    a = EXTRA_AGENCY.get(who) or (budget.get(who) or {}).get("agency") or perf_agency or "（所属なし）"
    return ALIAS.get(a, a)


def agg(recs):
    """実績行のリスト → 合計と指標。"""
    t = defaultdict(float)
    days, vdays = set(), set()
    for r in recs:
        for k in NUMS:
            t[k] += r[k]
        if r["訪問数"] > 0:
            vdays.add((r["who"], r["date"]))
        if r["訪問数"] > 0 or r["アポ数"] > 0 or r["契約"] + r["失注"] + r["保留"] > 0:
            days.add((r["who"], r["date"]))
    t["days"] = len(days)      # 稼働した日（訪問・アポ・商談のどれかがある日）
    t["vdays"] = len(vdays)    # 訪問を報告した日
    t["net"] = t["契約金額（万円）"] - t["キャンセル金額（万円）"]
    meets = t["契約"] + t["失注"] + t["保留"]
    t["meets"] = meets
    kept = max(t["契約"] - t["クーリン"] - t["審査落"], 0)
    t["kept"] = kept
    t["rate"] = (kept / meets) if meets else None                       # 契約率（クーリング・審査落ちは除く）
    t["price"] = (t["契約金額（万円）"] / t["契約"]) if t["契約"] else None   # 平均契約単価（万円）
    t["apo_day"] = t["アポ数"] / t["vdays"] if t["vdays"] else None
    t["visit_day"] = t["訪問数"] / t["vdays"] if t["vdays"] else None
    t["talk"] = t["対話数"] / t["在宅数"] if t["在宅数"] else None        # 対話率
    mk = t["契約（アポ）"] + t["失注（アポ）"] + t["保留（アポ）"]
    t["conv"] = (mk / t["アポ数"]) if t["アポ数"] else None              # 商談化率（アポ→商談）
    return t


def pct(v, d=0):
    return "—" if v is None else f"{v * 100:.{d}f}%"


def fmt(v, d=1):
    return "—" if v is None else f"{v:.{d}f}"


def man(v):
    return f"{v:,.0f}万"


# ---- 比較（全社平均に対して）----
METRICS = [("visit_day", "訪問/日", "{:.1f}", True), ("talk", "対話率", "pct", True), ("apo_day", "アポ/日", "{:.2f}", True),
           ("conv", "商談化率", "pct", True), ("rate", "契約率", "pct", True), ("price", "契約単価", "{:.0f}万", True)]


def val_txt(key, v):
    if v is None:
        return "—"
    for k, _, f, _ in METRICS:
        if k == key:
            return pct(v) if f == "pct" else f.format(v)
    return str(v)


def diff_mark(v, ref):
    """全社平均に対する差。(文字, 色)"""
    if v is None or not ref:
        return "", S.SUB
    d = v / ref - 1
    if d >= 0.1:
        return f"▲{d * 100:+.0f}%", S.GREEN
    if d <= -0.1:
        return f"▼{d * 100:+.0f}%", S.RED
    return f"≒{d * 100:+.0f}%", S.SUB


# ---- 表の描画 ----
def table(fig, x, y, colw, header, rows, rowh=0.045, fs=11, hfs=10.5, width=0.93):
    """colw: 列幅の比率（合計1）。rows: [[(text, color)|text, ...]]。"""
    total = sum(colw)
    xs = [x]
    for w in colw:
        xs.append(xs[-1] + w / total * width)
    S.card(fig, x - 0.005, y - rowh * (len(rows) + 1) - 0.004, width + 0.01, rowh * (len(rows) + 1) + 0.012, "#FFFFFF", S.LINE, 0.8)
    fig.patches.append(S.plt.Rectangle((x - 0.005, y - rowh + 0.004), width + 0.01, rowh, transform=fig.transFigure, color="#E8EEF6", zorder=-5))
    for i, h in enumerate(header):
        fig.text(xs[i] + 0.004, y - rowh / 2 + 0.004, h, fontsize=hfs, color=S.NAVY, fontweight="bold", va="center")
    for r, row in enumerate(rows):
        yy = y - rowh * (r + 1) - rowh / 2 + 0.004
        for i, c in enumerate(row):
            text, color, bold = (c + (False,))[:3] if isinstance(c, tuple) and len(c) == 2 else (c if isinstance(c, tuple) else (c, S.INK, False))
            fig.text(xs[i] + 0.004, yy, text, fontsize=fs, color=color, va="center", fontweight="bold" if bold else "normal", linespacing=1.35)


def kpi(fig, x, y, w, h, label, value, sub="", color=S.NAVY):
    S.card(fig, x, y, w, h, S.BG)
    fig.text(x + 0.012, y + h - 0.03, label, fontsize=10.5, color=S.SUB, va="center")
    fig.text(x + 0.012, y + h * 0.52, value, fontsize=21, color=color, fontweight="bold", va="center")
    if sub:
        fig.text(x + 0.012, y + 0.02, sub, fontsize=9, color=S.SUB, va="center")


# ---- メイン ----
def hour_pages(pdf, pe, nxt):
    """時間帯別のアポ件数（個人別ヒートマップ。色が濃いほど件数が多い）。平日と土日を分け、のちに契約になったアポも出す。
    2026-12-26 今川さん指示。対象期間は、データが残っている最初の日（LINE保存は11/21以降＋毎晩のログ）から資料の最終日まで。
    アポ報告が上がった時間をもとに算出（実際の取得時刻とずれる場合あり）。取得「率」は、時間帯別の訪問数が無いため出せない。"""
    import apo_hour_heatmap as H
    since = "2026-10-26"
    es = H.entries(since, pe.isoformat())
    if not es:
        return
    first = min(e["day"] for e in es)
    contracts = H.contract_set((dt.date.fromisoformat(since) - dt.timedelta(days=5)).isoformat())
    d0 = dt.date.fromisoformat(first)
    hours = list(range(9, 21))
    for label, wk in (("平日（月〜金）", False), ("土日", True)):
        cnt, con = H.tally(es, contracts, wk)
        people = [x for x in sorted(cnt, key=lambda n: -sum(cnt[n].values())) if sum(cnt[x].values()) >= (1 if wk else 3)]
        if not people:
            continue
        days = {e["day"] for e in es if (dt.date.fromisoformat(e["day"]).weekday() >= 5) == wk}
        tot = sum(sum(cnt[x].values()) for x in people)
        ctot = sum(sum(con[x].values()) for x in people)
        team = [sum(cnt[x].get(h, 0) for x in people) for h in hours]
        per_page = 14
        for pg in range(0, len(people), per_page):
            chunk = people[pg:pg + per_page]
            fig = S.slide(None, f"時間帯別のアポ件数【{label}】", f"{d0.month}/{d0.day}〜{pe.month}/{pe.day}" + (f"（{pg // per_page + 1}）" if len(people) > per_page else ""), nxt())
            fig.text(0.04, 0.845, f"対象期間：{d0.year}/{d0.month}/{d0.day}〜{pe.month}/{pe.day}　{label}の稼働 {len(days)}日／アポ報告 {tot}件／うち契約につながったアポ {ctot}件", fontsize=12, fontweight="bold", color=S.INK)
            ax = fig.add_axes([0.11, 0.13, 0.50, 0.68])
            grid = H.draw(ax, chunk, cnt, hours, fs=10, con=con)
            fig.text(0.11, 0.10, "色が濃いほど件数が多い／太字＝その人のピーク／青字「契」＝のちに契約になったアポ（クーリングオフ・審査落ちは除く）", fontsize=9.5, color=S.SUB)
            ax2 = fig.add_axes([0.68, 0.56, 0.29, 0.22])
            peak = max(team) or 1
            ax2.bar(range(len(hours)), team, color=[S.NAVY if v == max(team) else "#9DB7D5" for v in team], width=0.7)
            for i, v in enumerate(team):
                ax2.text(i, v + peak * 0.03, str(v), ha="center", fontsize=9, fontweight="bold" if v == max(team) else "normal")
            ax2.set_xticks(range(len(hours)), [str(h) for h in hours], fontsize=9)
            ax2.set_yticks([]); ax2.set_ylim(0, peak * 1.2)
            for sp in ("top", "right", "left"):
                ax2.spines[sp].set_visible(False)
            fig.text(0.68, 0.81, f"時間帯ごとの全体の件数（時・{label}）", fontsize=11, color=S.SUB)
            fig.text(0.68, 0.50, "得意な時間帯（その人の多い上位2つ）", fontsize=11.5, fontweight="bold", color=S.INK, va="top")
            y, step = 0.465, min(0.03, 0.36 / max(len(chunk), 1))
            for x, row in zip(chunk, grid):
                top = sorted(range(len(hours)), key=lambda j: -row[j])[:2]
                fig.text(0.68, y, x, fontsize=10, fontweight="bold", color=S.NAVY, va="top")
                fig.text(0.745, y, "・".join(f"{hours[j]}時台{row[j]}件" for j in top if row[j]), fontsize=10, color=S.INK, va="top")
                y -= step
            fig.text(0.03, 0.062, "※ アポ報告が上がった時間をもとに算出しています（実際にアポを取った時刻とは、ずれる場合があります）。" +
                     ("土日にアポ報告が無い人は除いています。" if wk else "平日のアポ報告が3件未満の人は除いています。"), fontsize=8.5, color=S.RED)
            fig.text(0.03, 0.04, "LINEの発言は11/21以降のみ保存のため、10/26〜11/22は含みません（毎晩ログに残すので、今後はさかのぼれます）。", fontsize=8.5, color=S.RED)
            S.save(pdf, fig)


def build(ps, pe, month_end, out):
    ms = ps.replace(day=1)
    perf, budget = fetch(ps, pe, ms)
    deals = fetch_deals(ps, pe)
    ag_of = {}
    for r in perf:
        ag_of.setdefault(r["who"], agency_name(r["who"], budget, r["agency"]))
    for w in budget:
        ag_of.setdefault(w, agency_name(w, budget, ""))
    week = [r for r in perf if ps <= r["date"] <= pe]
    # 稼働日（残り）
    try:
        import jpholiday
        hol = jpholiday.is_holiday
    except ImportError:
        hol = lambda d: False  # noqa: E731
    left_days = [pe + dt.timedelta(days=i) for i in range(1, (month_end - pe).days + 1)]
    left_days = [d for d in left_days if d.weekday() not in (0, 1) or hol(d)]
    nleft = len(left_days)
    # 全社平均
    all_w = agg(week)
    clo_w = agg([r for r in week if r["契約"] + r["失注"] + r["保留"] > 0])
    people = sorted({r["who"] for r in perf} | set(budget))
    P = {}
    for who in people:
        wk = [r for r in week if r["who"] == who]
        mo = [r for r in perf if r["who"] == who]
        W, M = agg(wk), agg(mo)
        bud = (budget.get(who) or {}).get("budget", 0)
        rem = max(bud - M["net"], 0)
        price = M["price"] or all_w["price"] or 130
        is_clo = (W["meets"] > 0) or (M["meets"] >= 2)
        need_c = math.ceil(rem / price) if rem > 0 and is_clo else 0
        need_a = math.ceil(rem / APO_UNIT) if rem > 0 else 0
        if bud == 0 and M["days"] == 0 and M["契約"] + M["失注"] + M["保留"] == 0:
            continue
        P[who] = dict(who=who, ag=ag_of.get(who, "（所属なし）"), W=W, M=M, bud=bud, rem=rem, price=price, clo=is_clo, need_c=need_c, need_a=need_a)
    # 平均（アポインター指標・クローザー指標は全社の合算）
    ref = {k: all_w[k] for k, *_ in METRICS}
    ref["rate"] = clo_w["rate"]
    ref["price"] = agg(perf)["price"]

    def agency_week(a_):
        return agg([r for r in week if ag_of.get(r["who"]) == a_])
    TOP = {}
    for a_ in AGENCY_ORDER:
        Wx = agency_week(a_)
        okx = {"visit_day": Wx["vdays"] >= 5, "talk": Wx["在宅数"] >= 60, "apo_day": Wx["vdays"] >= 5, "conv": Wx["アポ数"] >= 10, "rate": Wx["meets"] >= 8, "price": Wx["契約"] >= 3}   # トップの基準は、件数が十分ある代理店だけで決める
        for k_, _l, _f, _b in METRICS:
            if okx[k_] and Wx[k_] is not None:
                TOP[k_] = max(TOP.get(k_, 0), Wx[k_])

    def more_points(Wa_, price_ref):
        """（指標, 現在, 目標, 週あたりの増分売上（万円）, 増分の内容, 目標の種類）を、増分の大きい順に。弱い指標は全社平均、強い指標は全社トップ代理店まで上げた場合。"""
        out_ = []
        ok_ = {"visit_day": Wa_["vdays"] >= 3, "talk": Wa_["在宅数"] >= 30, "apo_day": Wa_["vdays"] >= 3, "conv": Wa_["アポ数"] >= 5, "rate": Wa_["meets"] >= 5, "price": Wa_["契約"] >= 2}
        for k_, lbl_, _f, _b in METRICS:
            av_ = Wa_[k_]
            if av_ is None or not ok_[k_] or not ref.get(k_):
                continue
            weak_ = av_ < ref[k_] * 0.9
            tgt_ = ref[k_] if weak_ else max(TOP.get(k_, 0), ref[k_])
            if tgt_ <= av_ * 1.02:
                continue
            f_ = tgt_ / av_ - 1
            if k_ in ("visit_day", "talk", "apo_day"):
                d_apo = Wa_["アポ数"] * min(f_, 1.0)
                gain, what = d_apo * APO_UNIT, f"アポ +{d_apo:.1f}件"
            elif k_ == "conv":
                d_m = Wa_["アポ数"] * (tgt_ - av_)
                gain, what = d_m * (ref.get("rate") or 0.23) * price_ref, f"商談 +{d_m:.1f}件"
            elif k_ == "rate":
                d_c = Wa_["meets"] * (tgt_ - av_)
                gain, what = d_c * price_ref, f"契約 +{d_c:.1f}件"
            else:
                d_c = Wa_["契約"] * (tgt_ - av_)
                gain, what = d_c, f"1件+{tgt_ - av_:.0f}万円"
            out_.append((k_, lbl_, av_, tgt_, gain, what, weak_))
        out_.sort(key=lambda t: -t[4])
        return out_

    def score(p):
        """全社平均に対する比の平均（1.0が平均）。データ不足は None。"""
        W = p["W"]
        parts = []
        if W["days"] >= 2:
            for k in ("visit_day", "talk", "apo_day"):
                if W[k] is not None and ref.get(k):
                    parts.append(min(W[k] / ref[k], 2.0))
        if W["meets"] >= 3 and W["rate"] is not None and ref.get("rate"):
            parts.append(min(W["rate"] / ref["rate"], 2.0) if ref["rate"] else 1)
        return sum(parts) / len(parts) if parts else None

    for p in P.values():
        p["score"] = score(p)

    pages = []
    S.SOURCE = f"出典：Notion 実績DB・商談案件一覧・予算と達成率（{ps.month}/{ps.day}〜{pe.month}/{pe.day}）。数字はLINE報告を反映した時点のもの"
    with PdfPages(out) as pdf:
        n = [0]

        def nxt():
            n[0] += 1
            return n[0]

        # 表紙
        fig = S.plt.figure(figsize=(S.W, S.H)); fig.patch.set_facecolor(S.NAVY)
        fig.text(0.06, 0.70, "週次ミーティング資料", color="white", fontsize=46, fontweight="bold")
        fig.text(0.06, 0.60, f"対象：{ps.month}/{ps.day}（水）〜 {pe.month}/{pe.day}（火）　｜　代理店ごとの成果・評価・今週の重点", color="#C9D6E8", fontsize=18)
        fig.text(0.06, 0.50, "弱いところを知って、直す。そのために「誰に・何を・どれだけ」やるかを代理店ごとに決める", color=S.GOLD, fontsize=16, fontweight="bold")
        order = "　→　".join(AGENCY_ORDER)
        fig.text(0.06, 0.38, "流れ：全社合計 → 各代理店（数字 → 代理店の評価 → 個人の評価）", color="white", fontsize=15)
        fig.text(0.06, 0.32, "代理店の順：" + order, color="#C9D6E8", fontsize=13)
        fig.text(0.06, 0.12, f"※残り稼働日は{nleft}日（{left_days[0].month}/{left_days[0].day}〜{left_days[-1].month}/{left_days[-1].day}、月火の定休を除く）で計算しています", color="#C9D6E8", fontsize=11)
        S.save(pdf, fig); nxt()

        # 全社合計
        tot_bud = sum(p["bud"] for p in P.values())
        tot_net = sum(p["M"]["net"] for p in P.values())
        tot_rem = max(tot_bud - tot_net, 0)
        fig = S.slide(None, "全社合計", f"{ps.month}/{ps.day}〜{pe.month}/{pe.day}の1週間と、{ms.month}月の予実", nxt())
        wk_net = all_w["net"]
        tiles = [("今週の売上（実質）", man(wk_net), f"契約{all_w['契約']:.0f}件／取消{all_w['クーリン'] + all_w['審査落']:.0f}件"),
                 ("今月の売上（実質）", man(tot_net), f"予算 {man(tot_bud)}"),
                 ("予算達成率", pct(tot_net / tot_bud if tot_bud else None), f"残り {man(tot_rem)}"),
                 ("今週のアポ", f"{all_w['アポ数']:.0f}件", f"アポ/日 {fmt(all_w['apo_day'], 2)}"),
                 ("今週の商談（クロ）", f"{all_w['meets']:.0f}件", f"契約率 {pct(clo_w['rate'])}"),
                 ("ラスト必要/日", man(tot_rem / nleft if nleft else 0), f"残り稼働{nleft}日")]
        for i, (a, b, c) in enumerate(tiles):
            kpi(fig, 0.035 + i * 0.1585, 0.715, 0.15, 0.155, a, b, c)
        rows = []
        for a in AGENCY_ORDER:
            members = [p for p in P.values() if p["ag"] == a]
            if not members:
                continue
            Wa = agg([r for r in week if ag_of.get(r["who"]) == a])
            bud = sum(p["bud"] for p in members)
            net = sum(p["M"]["net"] for p in members)
            rem = max(bud - net, 0)
            rate = net / bud if bud else None
            col = S.GREEN if rate and rate >= 0.8 else (S.RED if rate is not None and rate < 0.5 else S.INK)
            ad = [d for d in deals if ag_of.get(d["creator"]) == a]
            rows.append([(a, S.INK, True), man(Wa["net"]), f"{Wa['アポ数']:.0f}", f"{len(ad)}（有効{sum(1 for d in ad if not d['invalid'])}）", f"{Wa['meets']:.0f}", pct(Wa["rate"]), man(bud), man(net), (pct(rate), col, True), man(rem),
                         man(rem / nleft if nleft else 0)])
        table(fig, 0.035, 0.66, [1.4, 1.0, 0.7, 1.5, 0.7, 0.8, 1.0, 1.0, 0.9, 1.0, 1.1],
              ["代理店", "今週売上", "アポ", "商談作成（有効）", "商談(ク)", "契約率", "月予算", "月実績", "達成率", "残り", "残り/稼働日"], rows, rowh=0.043, fs=11)
        fig.text(0.035, 0.07, "商談作成＝アポインター（自アポはクローザー）が作った商談。有効＝片面・ケツアリを除く。商談(ク)＝クローザーとして打った数。契約率＝残った契約÷商談数", fontsize=9.5, color=S.SUB)
        S.save(pdf, fig)

        # 予実とラスト1週（代理店ごとの必要数）
        fig = S.slide(None, "予実管理とラスト1週に必要な数字", f"残り稼働日{nleft}日で、予算まであとどれだけ", nxt())
        rows = []
        for a in AGENCY_ORDER:
            members = [p for p in P.values() if p["ag"] == a]
            if not members:
                continue
            rem = sum(p["rem"] for p in members)
            need_c = sum(p["need_c"] for p in members if p["clo"])
            need_a = sum(p["need_a"] for p in members if not p["clo"])
            rows.append([(a, S.INK, True), man(sum(p["bud"] for p in members)), man(sum(p["M"]["net"] for p in members)), man(rem),
                         f"{need_c}件", f"{need_a}件", f"{need_a / nleft:.1f}件" if nleft else "—", f"{sum(1 for p in members if p['rem'] > 0)}/{len(members)}人"])
        table(fig, 0.035, 0.82, [1.6, 1.2, 1.2, 1.2, 1.5, 1.6, 1.5, 1.2],
              ["代理店", "月予算", "月実績", "残り", "クロの必要契約", "アポの必要アポ数", "アポ必要数/日", "未達の人数"], rows, rowh=0.05, fs=12)
        fig.text(0.035, 0.115, "考え方：残り＝月予算－月の実質売上。クローザーは本人の平均契約単価で割った必要な契約件数、アポインターは1アポ7.5万円で割った必要なアポ数。", fontsize=11, color=S.INK)
        fig.text(0.035, 0.08, "個人ごとの「あと何件」は、各代理店の個人ページに載せています。", fontsize=11, color=S.INK)
        S.save(pdf, fig)

        # 時間帯別のアポ件数（直近4週）
        try:
            hour_pages(pdf, pe, nxt)
        except Exception as e:  # noqa: BLE001
            print(f"時間帯別ページは作れませんでした（資料は続けます）: {e}")

        # 代理店ごと
        for a in AGENCY_ORDER:
            members = sorted([p for p in P.values() if p["ag"] == a], key=lambda p: -(p["bud"]))
            if not members:
                continue
            Wa = agg([r for r in week if ag_of.get(r["who"]) == a])
            Ma = agg([r for r in perf if ag_of.get(r["who"]) == a])
            bud = sum(p["bud"] for p in members)
            net = sum(p["M"]["net"] for p in members)
            rem = max(bud - net, 0)
            # 1) 数字
            fig = S.slide(None, f"{a}｜今週の数字", f"{ps.month}/{ps.day}〜{pe.month}/{pe.day}　全社平均との比較", nxt())
            tiles = [("今週の売上", man(Wa["net"]), f"契約{Wa['契約']:.0f}件"), ("月の売上/予算", f"{man(net)} / {man(bud)}", f"達成率 {pct(net / bud if bud else None)}"),
                     ("残り（月末まで）", man(rem), f"稼働{nleft}日で {man(rem / nleft if nleft else 0)}/日"), ("今週のアポ", f"{Wa['アポ数']:.0f}件", f"稼働{Wa['days']:.0f}人日")]
            for i, (x, y, z) in enumerate(tiles):
                kpi(fig, 0.035 + i * 0.2375, 0.725, 0.23, 0.15, x, y, z)
            rows = []
            weak, strong = [], []
            ok_n = {"visit_day": Wa["vdays"] >= 3, "talk": Wa["在宅数"] >= 30, "apo_day": Wa["vdays"] >= 3, "conv": Wa["アポ数"] >= 5, "rate": Wa["meets"] >= 5, "price": Wa["契約"] >= 2}
            for key, label, _, _ in METRICS:
                av, rv = Wa[key] if key != "price" else Wa["price"], ref.get(key)
                mark, col = diff_mark(av, rv)
                if not ok_n[key]:
                    mark, col = "参考（少）", S.SUB
                rows.append([(label, S.INK, True), val_txt(key, av), val_txt(key, rv), (mark, col, True)])
                if av is not None and rv and ok_n[key]:
                    d = av / rv - 1
                    if d <= -0.1:
                        weak.append((d, label))
                    elif d >= 0.1:
                        strong.append((d, label))
            table(fig, 0.035, 0.68, [1.3, 1.1, 1.1, 1.1], ["指標", f"{a}", "全社平均", "差"], rows, rowh=0.055, fs=12.5, width=0.52)
            weak.sort(); strong.sort(reverse=True)
            fig.text(0.62, 0.64, "優れている点", fontsize=13, color=S.GREEN, fontweight="bold")
            fig.text(0.62, 0.60, "\n".join(f"・{l}（全社平均より {d * 100:+.0f}%）" for d, l in strong[:3]) or ("・件数が少なく、数字の比較は参考です" if not any(ok_n.values()) else "・全社平均並み（突出した強みはなし）"), fontsize=12, va="top", linespacing=1.7)
            fig.text(0.62, 0.44, "劣っている点（ウィークポイント）", fontsize=13, color=S.RED, fontweight="bold")
            fig.text(0.62, 0.40, "\n".join(f"・{l}（全社平均より {d * 100:+.0f}%）" for d, l in weak[:3]) or ("・件数が少なく判断できません（個人の評価を見てください）" if not any(ok_n.values()) else "・全社平均を下回る項目はなし"), fontsize=12, va="top", linespacing=1.7)
            need_c = sum(p["need_c"] for p in members if p["clo"])
            need_a = sum(p["need_a"] for p in members if not p["clo"])
            S.card(fig, 0.035, 0.10, 0.93, 0.16, S.YEL)
            fig.text(0.05, 0.235, "ラスト1週（残り稼働日%d日）に必要な数字" % nleft, fontsize=13, color=S.NAVY, fontweight="bold")
            fig.text(0.05, 0.20, f"残り {man(rem)}（{man(rem / nleft if nleft else 0)}/日）　→　クローザー合計で契約あと{need_c}件、アポインター合計でアポあと{need_a}件（1日あたり{need_a / nleft:.1f}件）" if nleft else "", fontsize=12.5)
            fig.text(0.05, 0.15, "個人ごとの必要数は、このあとの「個人の評価」ページに載せています", fontsize=11, color=S.SUB)
            S.save(pdf, fig)

            # 1.5) 商談作成数と有効性
            ad = [d for d in deals if ag_of.get(d["creator"]) == a]
            inval = [d for d in ad if d["invalid"]]
            fig = S.slide(None, f"{a}｜作った商談と有効性", f"{ps.month}/{ps.day}〜{pe.month}/{pe.day}　有効商談＝片面・ケツアリを除く", nxt())
            nv = len(ad) - len(inval)
            for i, (x, y, z, c) in enumerate([("作った商談", f"{len(ad)}件", "アポインターとして商談につなげた数", S.NAVY), ("有効商談", f"{nv}件", f"有効率 {pct(nv / len(ad) if ad else None)}", S.GREEN),
                                              ("無効商談", f"{len(inval)}件", "片面・ケツアリ", S.RED if inval else S.SUB)]):
                kpi(fig, 0.035 + i * 0.3, 0.725, 0.285, 0.15, x, y, z, c)
            crow = defaultdict(lambda: [0, 0, 0])
            for d in ad:
                crow[d["creator"]][0] += 1
                crow[d["creator"]][1 if not d["invalid"] else 2] += 1
            rows = [[(w, S.INK, True), f"{v[0]}件", f"{v[1]}件", (f"{v[2]}件", S.RED if v[2] else S.INK, v[2] > 0)] for w, v in sorted(crow.items(), key=lambda kv: -kv[1][0])]
            table(fig, 0.035, 0.70, [1.2, 0.8, 0.8, 0.8], ["作った人", "作成", "有効", "無効"], rows or [["（なし）", "", "", ""]], rowh=0.045, fs=11.5, width=0.36)
            fig.text(0.44, 0.70, "無効だった商談の詳細（結果と理由）", fontsize=12.5, color=S.RED, fontweight="bold")
            irows = [[f"{d['date'].month}/{d['date'].day}", d["cust"], f"{d['creator']}→{d['closer']}", d["invalid"], d["res"], (d["why"][:25] + ("…" if len(d["why"]) > 25 else ""))] for d in inval[:9]]
            table(fig, 0.44, 0.665, [0.6, 1.1, 1.3, 0.8, 0.7, 2.6], ["日", "お客様", "作成→クロ", "種別", "結果", "詳細"], irows or [["無効な商談はありませんでした", "", "", "", "", ""]], rowh=0.052, fs=9.5, hfs=9, width=0.525)
            if len(inval) > 9:
                fig.text(0.44, 0.13, f"ほか{len(inval) - 9}件", fontsize=10, color=S.SUB)
            S.save(pdf, fig)

            # 2) 代理店の評価
            ev = [(p, p["score"]) for p in members if p["score"] is not None]
            ev.sort(key=lambda t: t[1])
            low = [p for p, s_ in ev if s_ < 0.9][:3]
            high = [p for p, s_ in reversed(ev) if s_ >= 1.1][:3]
            fig = S.slide(None, f"{a}｜代理店の評価と今週の重点", "弱いところを直す、が今週のテーマ", nxt())
            worst = weak[0][1] if weak else None
            focus = {
                "訪問/日": ("訪問量", "1日の訪問数を全社平均まで上げる。出発前に「午前◯軒・午後◯軒」を決めて、移動と休憩の空白を減らす。"),
                "対話率": ("対話率", "在宅のお客様と話す率が低い。第一声を型にして（挨拶→お困りごと）、在宅3軒に1軒はお困りごとの話まで進める。"),
                "アポ/日": ("アポ取得", "話せた相手に必ず日程を2択で提示する。断られた理由を日報に残して、翌日の第一声に反映する。"),
                "商談化率": ("アポの質（商談化）", "アポ時に決裁者（ご夫婦）が揃う日時で確定し、前日に確認連絡を入れる。片面・ケツアリを取り直す。"),
                "契約率": ("クロージング", "商談で不安・比較先を最初の10分で聞き出し、保留理由を報告に残して3日以内に追客する。アポインターも同席フォローに入る。"),
                "契約単価": ("提案プラン", "最初の提案を上位プランから出し、セット提案を必ず1回口にする。"),
            }.get(worst)
            lines_s = "\n".join(f"・{l}（全社平均より{d * 100:+.0f}%）" for d, l in strong[:3]) or ("・件数が少なく、比較は参考です" if not any(ok_n.values()) else "・突出した強みはなし（平均並み）")
            lines_w = "\n".join(f"・{l}（全社平均より{d * 100:+.0f}%）" for d, l in weak[:3]) or ("・件数が少なく判断できません。個人の評価を優先して見る" if not any(ok_n.values()) else "・全社平均を下回る項目はなし")
            S.card(fig, 0.035, 0.52, 0.45, 0.33, "#EAF6EE"); S.card(fig, 0.515, 0.52, 0.45, 0.33, "#FDECEC")
            fig.text(0.05, 0.82, "◎ 優れている点", fontsize=14, color=S.GREEN, fontweight="bold")
            fig.text(0.05, 0.78, lines_s, fontsize=13, va="top", linespacing=1.8)
            fig.text(0.53, 0.82, "▼ ウィークポイント（課題）", fontsize=14, color=S.RED, fontweight="bold")
            fig.text(0.53, 0.78, lines_w, fontsize=13, va="top", linespacing=1.8)
            fig.text(0.035, 0.47, "メンバー評価", fontsize=14, color=S.NAVY, fontweight="bold")
            fig.text(0.035, 0.435, "▼ 足を引っ張っている・教育が必要：" + ("、".join(f"{p['who']}（平均の{p['score'] * 100:.0f}%）" for p in low) or "該当なし"), fontsize=12.5, color=S.RED)
            fig.text(0.035, 0.395, "◎ 優れている：" + ("、".join(f"{p['who']}（平均の{p['score'] * 100:.0f}%）" for p in high) or "該当なし"), fontsize=12.5, color=S.GREEN)
            fig.text(0.035, 0.355, "※評価は、今週の訪問/日・対話率・アポ/日（アポインター）、契約率（クローザー）を全社平均と比べた総合。稼働2日未満・商談3件未満は評価しない", fontsize=9.5, color=S.SUB)
            S.card(fig, 0.035, 0.07, 0.93, 0.27, S.YEL)
            fig.text(0.05, 0.315, "モアポイント：ここを改善すると、もっと伸びる（今週と同じ稼働量での目安）", fontsize=13.5, color=S.NAVY, fontweight="bold")
            mp = more_points(Wa, Wa["price"] or ref["price"] or 130)[:3]
            ACT = {"visit_day": "出発前に午前・午後の訪問数を決め、移動の空白を減らす", "talk": "第一声を型にして、在宅3軒に1軒はお困りごとの話まで進める",
                   "apo_day": "話せた相手に日程を2択で必ず出す。断られた理由を日報に残す", "conv": "アポ時に決裁者が揃う日時で確定し、前日に確認連絡を入れる",
                   "rate": "不安・比較先を最初の10分で聞き出し、保留は3日以内に追客する", "price": "最初の提案を上位プランから出し、セット提案を必ず1回口にする"}
            yy = 0.275
            for k_, lbl_, av_, tgt_, gain, what, weak_ in mp:
                tag = "全社平均" if weak_ else "全社トップ代理店"
                fig.text(0.05, yy, f"・{lbl_}：{val_txt(k_, av_)} → {val_txt(k_, tgt_)}（{tag}）　{what}　≒ 週+{gain:.0f}万円", fontsize=11.5, color=S.RED if weak_ else S.INK, fontweight="bold")
                fig.text(0.06, yy - 0.026, "やること：" + ACT[k_], fontsize=10, color=S.SUB)
                yy -= 0.062
            if not mp:
                fig.text(0.05, 0.27, "件数が少なく、数字からは伸びしろを出せません。個人ページの弱点を優先して直す" if not any(ok_n.values()) else "全社平均・トップ代理店との差が小さく、数字の上では大きな伸びしろは見つかりません。個人ごとのばらつきを埋める", fontsize=12, color=S.INK)
            if low:
                fig.text(0.05, 0.09, "教育の優先：" + "、".join(p["who"] for p in low) + " に、優れているメンバーが同行し、トークを共有する（1日1回の振り返りを入れる）", fontsize=11, color=S.RED)
            S.save(pdf, fig)

            # 3) 個人の評価（8人ずつ）
            members_sorted = sorted(members, key=lambda p: (-(p["bud"]), p["who"]))
            for pg in range(0, len(members_sorted), 8):
                chunk = members_sorted[pg:pg + 8]
                fig = S.slide(None, f"{a}｜個人の評価", f"{ps.month}/{ps.day}〜{pe.month}/{pe.day}　全社平均との比較・予実・ラスト1週の必要数" + (f"（{pg // 8 + 1}）" if len(members_sorted) > 8 else ""), nxt())
                rows = []
                for p in chunk:
                    W = p["W"]
                    sc = p["score"]
                    if sc is None:
                        lab, lcol = "参考", S.SUB
                    elif sc >= 1.1:
                        lab, lcol = "◎ 好調", S.GREEN
                    elif sc >= 0.9:
                        lab, lcol = "○ 平均", S.INK
                    elif sc >= 0.7:
                        lab, lcol = "△ 要フォロー", "#C77700"
                    else:
                        lab, lcol = "✕ 要教育", S.RED
                    role = "ク" if p["clo"] else "ア"
                    wk = f"稼働{W['days']:.0f}日・アポ{W['アポ数']:.0f}" + (f"\n商談{W['meets']:.0f}/契約{W['kept']:.0f}" if p["clo"] else "")
                    dv = {k: diff_mark(W[k], ref.get(k)) for k in ("visit_day", "talk", "apo_day")}
                    cmp_txt = (lambda t: t[0] + "\n" + t[1])(["  ".join(f"{lbl}{dv[k][0].replace('%', '') or '—'}" for lbl, k in grp) for grp in ((("訪問", "visit_day"), ("対話", "talk")), (("アポ", "apo_day"),))]) if (W["days"] and any(dv[k][0] for k in dv)) else "訪問・アポの報告なし"
                    need = (f"契約{p['need_c']}件" if p["clo"] else f"アポ{p['need_a']}件") if p["rem"] > 0 else "達成"
                    cand = [(W[k] / ref[k] - 1, l, k) for l, k in (("訪問量", "visit_day"), ("対話率", "talk"), ("アポ取得", "apo_day")) if W["days"] >= 2 and W[k] is not None and ref.get(k)]
                    if p["clo"] and W["meets"] >= 3 and W["rate"] is not None and ref.get("rate"):
                        cand.append((W["rate"] / ref["rate"] - 1, "契約率", "rate"))
                    cand.sort()
                    if not cand:
                        note = "データが少なく\n評価対象外"
                    elif cand[0][0] <= -0.1:
                        note = f"弱点：{cand[0][1]}\n（平均より{cand[0][0] * 100:+.0f}%）"
                        if cand[0][2] == "rate":
                            d_c = W["meets"] * (ref["rate"] - W["rate"])
                            note += f"\n→平均なら契約+{d_c:.1f}件"
                        elif W["アポ数"] > 0:
                            d_a = W["アポ数"] * min(ref[cand[0][2]] / W[cand[0][2]] - 1, 1.0)
                            note += f"\n→平均ならアポ+{d_a:.1f}件"
                    elif cand[-1][0] >= 0.1:
                        note = f"強み：{cand[-1][1]}\n（平均より{cand[-1][0] * 100:+.0f}%）"
                    else:
                        note = "平均並み"
                    mk = [d for d in deals if d["creator"] == p["who"]]
                    wk = wk + ("・" if "\n" not in wk else "・") + f"作成{len(mk)}(有効{sum(1 for d in mk if not d['invalid'])})"
                    if "\n" not in wk:
                        wk = wk.replace("・作成", "\n作成", 1)
                    rows.append([(f"{p['who']}（{role}）", S.INK, True), wk, cmp_txt, f"{man(p['M']['net'])}/{man(p['bud'])}", pct(p['M']['net'] / p['bud'] if p['bud'] else None),
                                 man(p["rem"]), need, (lab, lcol, True), (note, S.INK, False)])
                table(fig, 0.035, 0.83, [1.1, 1.7, 1.7, 1.25, 0.6, 0.65, 0.95, 0.9, 1.9],
                      ["名前（ク/ア）", "今週（作成＝作った商談）", "全社平均との差", "月実績/予算", "達成", "残り", "ラスト必要", "評価", "ひとこと"], rows, rowh=0.095, fs=9.5, hfs=9)
                fig.text(0.035, 0.115, f"ラスト必要＝残り稼働{nleft}日で必要な件数（クローザー＝契約件数、アポインター＝アポ数。1日あたりは÷{nleft}）。▲＝全社平均より10%以上良い、▼＝10%以上悪い", fontsize=9.5, color=S.SUB)
                S.save(pdf, fig)
    print("出力:", out, "ページ数:", n[0])


if __name__ == "__main__":
    ps, pe = dt.date.fromisoformat(sys.argv[1]), dt.date.fromisoformat(sys.argv[2])
    me = dt.date.fromisoformat(sys.argv[sys.argv.index("--month-end") + 1]) if "--month-end" in sys.argv else (ps.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    build(ps, pe, me, sys.argv[3])
