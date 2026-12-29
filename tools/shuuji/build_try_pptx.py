"""TRYGROUP予実管理資料の編集できるPPTX版（グラフ・表・文字はすべてPowerPointで編集できる）。

  python tools/shuuji/build_try_pptx.py 出力.pptx

数字は build_try_deck.py（PDF版）と同じ集計を使う（PDF生成時の変数をそのまま受け取る）。
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_try_deck as T  # noqa: E402
import numpy as np  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.chart.data import CategoryChartData  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_LABEL_POSITION  # noqa: E402
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

FONT = "Yu Gothic"
C = lambda h: RGBColor.from_string(h.lstrip("#"))  # noqa: E731
NAVY, BLUE, TEAL, GRAY, RED, GREEN, GOLD, INK, SUB, BG = "1F3A5F", "2E6DA4", "3B8EA5", "B9C2CE", "D64545", "2E8B57", "E0A100", "1B1F24", "5A6472", "F3F5F8"


def tb(sl, x, y, w, h, text, size=12, color=INK, bold=False, align=None):
    box = sl.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    for i, line in enumerate(text if isinstance(text, list) else [text]):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        r = para.add_run()
        r.text = line
        r.font.size = Pt(size); r.font.name = FONT; r.font.bold = bold; r.font.color.rgb = C(color)
        para.space_after = Pt(size * 0.5)
        if align:
            para.alignment = align
    return box


def new_slide(prs, title, sub=""):
    sl = prs.slides.add_slide(prs.slide_layouts[6])
    bar = sl.shapes.add_shape(1, 0, 0, prs.slide_width, Inches(0.95))
    bar.fill.solid(); bar.fill.fore_color.rgb = C(NAVY); bar.line.fill.background()
    tb(sl, 0.4, 0.17, 9.4, 0.7, title, 26, "FFFFFF", True)
    if sub:
        tb(sl, 9.0, 0.3, 4.0, 0.5, sub, 12, "C9D6E8", False, PP_ALIGN.RIGHT)
    return sl


def table(sl, x, y, w, rows, colw=None, size=11, rowh=0.42, hilite=()):
    nr, nc = len(rows), len(rows[0])
    shp = sl.shapes.add_table(nr, nc, Inches(x), Inches(y), Inches(w), Inches(rowh * nr))
    t = shp.table
    if colw:
        tot = sum(colw)
        for j, cw in enumerate(colw):
            t.columns[j].width = Inches(w * cw / tot)
    for i, r in enumerate(rows):
        for j, v in enumerate(r):
            cell = t.cell(i, j)
            cell.text = str(v)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(size); run.font.name = FONT
                    run.font.color.rgb = C("FFFFFF" if i == 0 else INK)
                    run.font.bold = i == 0
            cell.fill.solid()
            cell.fill.fore_color.rgb = C(NAVY if i == 0 else ("FFF4CC" if i in hilite else ("FFFFFF" if i % 2 else BG)))
    return t


def chart(sl, x, y, w, h, cats, series, kind="bar", stacked=False, horizontal=False, title=None, colors=None, fmt="0", legend=True, point_colors=None, size=10):
    cd = CategoryChartData()
    cd.categories = cats
    for nm, vals in series:
        cd.add_series(nm, [None if v is None else float(v) for v in vals])
    if kind == "line":
        ct = XL_CHART_TYPE.LINE_MARKERS
    elif horizontal:
        ct = XL_CHART_TYPE.BAR_STACKED if stacked else XL_CHART_TYPE.BAR_CLUSTERED
    else:
        ct = XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED
    gf = sl.shapes.add_chart(ct, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart
    ch.font.size = Pt(size); ch.font.name = FONT
    ch.has_legend = legend and len(series) > 1
    if ch.has_legend:
        ch.legend.position = XL_LEGEND_POSITION.BOTTOM; ch.legend.include_in_layout = False
    if title:
        ch.has_title = True
        ch.chart_title.text_frame.text = title
        ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(size + 1)
        ch.chart_title.text_frame.paragraphs[0].runs[0].font.bold = True
    else:
        ch.has_title = False
    try:
        ch.value_axis.has_major_gridlines = False
        ch.value_axis.visible = False
    except Exception:  # noqa: BLE001
        pass
    for k, s_ in enumerate(ch.plots[0].series):
        col = (colors or [NAVY, BLUE, TEAL, GRAY, GOLD])[k % 5]
        if kind == "line":
            s_.format.line.color.rgb = C(col); s_.format.line.width = Pt(2.5)
            s_.marker.format.fill.solid(); s_.marker.format.fill.fore_color.rgb = C(col)
        else:
            s_.format.fill.solid(); s_.format.fill.fore_color.rgb = C(col)
    pl = ch.plots[0]
    pl.has_data_labels = True
    pl.data_labels.number_format = fmt; pl.data_labels.number_format_is_linked = False
    pl.data_labels.font.size = Pt(size)
    if kind != "line" and not stacked:
        pl.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    if point_colors:
        s0 = pl.series[0]
        for idx, col in enumerate(point_colors):
            pt = s0.points[idx]
            pt.format.fill.solid(); pt.format.fill.fore_color.rgb = C(col)
    return ch


def main(out):
    with tempfile.TemporaryDirectory() as d:
        T.build(os.path.join(d, "x.pdf"))
    X = T.CTX
    g = lambda k: X[k]  # noqa: E731
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    MONTHS, TRY, perf, deals = T.MONTHS, T.TRY, g("perf"), g("deals")
    mon, fun, pm, days = T.mon, T.fun, T.pm, T.days
    trym, tot_try, tot_all, tryc, allc = g("trym"), g("tot_try"), g("tot_all"), g("tryc"), g("allc")
    adachi, yuzuki, unit_try = g("adachi"), g("yuzuki"), g("unit_try")
    apo_try, base_net = g("apo_try"), g("base_net")
    tot, tot2, yz, ad, plus = g("tot"), g("tot2"), g("yz"), g("ad"), g("plus")
    mlabel = ["10月", "11月", "12月"]

    # 1 要約
    sl = new_slide(prs, "TRYGROUP 予実管理資料", "2026-12-29 作成／打合せ用")
    tb(sl, 0.5, 1.15, 12.3, 0.6, "柚木：毎月5契約で安定（2月から+2案＝7）／安達：1月3 → 2月5 → 3月6 → 4月6（上限は1人月8契約）", 18, NAVY, True)
    tb(sl, 0.5, 1.95, 12.3, 3.6, [
        f"■ 直近3か月（10〜12月）のTRY：商談 {tot_try['n']}件／純契約 {tot_try['net']}件（月平均 {base_net:.1f}件）／取消 {tot_try['can']}件（クーリングオフ率 {tot_try['co']*100:.0f}%）",
        f"■ 全社の同期間：純契約 {tot_all['net']}件のうちTRYは {tot_try['net']/tot_all['net']*100:.0f}%。売上（純）は {tot_try['amt']:.0f}万円で全社の {tot_try['amt']/tot_all['amt']*100:.0f}%",
        f"■ 契約はほぼ柚木さん1人（{yuzuki['net']}件／TRY {tot_try['net']}件）。安達さんはクローザーデビュー（12/13〜）で {adachi['n']}商談・契約 {adachi['net']}件",
        "■ 伸ばす順番は ①クーリングオフ率を下げる ②安達さんの商談数と成約率 ③自アポの商談化率 ④アポ数",
        f"■ TRY計は 1月{tot[0]} → 2月{tot[1]} → 3月{tot[2]} → 4月{tot[3]}契約（柚木+2案は {tot2[0]} → {tot2[1]} → {tot2[2]} → {tot2[3]}）",
        f"■ 来期予算：件数×客単価{unit_try:.0f}万円。2月は{tot[1]}契約＝約{tot[1]*unit_try:,.0f}万円（全社2月目標6,500万円の{tot[1]*unit_try/6500*100:.0f}%）",
    ], 14)
    tb(sl, 0.5, 5.7, 12.3, 1.4, ["読み方（前提）",
        "・契約件数は商談日の月で数える。純契約＝結果が契約のまま残っているもの、取消＝クーリングオフ＋審査落ち",
        "・TRYGROUPの成績＝クローザーが柚木・安達・平井・山川の商談。アポ数は実績DBのアポインター日報",
        "・2月の地域目標（関西1,500／東海3,000／関東2,000万円）は全社の地域別目標と解釈。TRYは関西中心の前提"], 11, SUB)

    # 2 伝えたいこと
    sl = new_slide(prs, "伝えたいこと：TRYの課題は『取消』と『商談の数』", "改善点・効果・施策（優先順）")
    gross_m = tot_try["gross"] / 3
    apo_avg = sum(apo_try.values()) / 3
    best_co = min((g("MET")[a]["クーリングオフ率"], a) for a in g("MET") if g("MET")[a]["クーリングオフ率"] is not None)
    rows = [["優先", "改善点", "今の数字（10〜12月）", "目標", "効果（純契約/月）", "施策"],
            ["①", "クーリングオフ（取消）を減らす", f"取消 {tot_try['can']}/{tot_try['gross']}件＝{tot_try['co']*100:.0f}%（最良の他社 {best_co[1]} {best_co[0]:.0f}%）", "25%", f"+{gross_m*(tot_try['co']-0.25):.1f}件", "契約書の説明・契約後フォロー・年始クローザーMTで対策を型化"],
            ["②", "安達さんの商談数と成約", f"クローザー {adachi['n']}商談・契約{adachi['net']}件（12/13〜）", "商談25件/月・成約20%", "+5.0件", "柚木さん同席・ロープレ。商談数をまず確保"],
            ["③", "アポ→商談の取りこぼし", f"商談化率 {tryc[2]:.0f}%（全社 {allc[2]:.0f}%）", "20%", f"+{apo_avg*(0.20-tryc[2]/100)*tot_try['rate']:.1f}件", "アポ時の確認（決裁者の同席・年代）、アポの質の振り返り"],
            ["④", "アポの量（供給）", f"アポ {int(apo_try['2026-10'])}→{int(apo_try['2026-11'])}→{int(apo_try['2026-12'])}件/月", "月120件に戻す", f"+{(120-apo_try['2026-12'])*(tryc[2]/100)*tot_try['rate']:.1f}件", "平井さん→WANTT新人のアポ教育、大島・瓜生のアポ消化"],
            ["⑤", "報告の抜け", "柚木さん 報告漏れの少なさ 44%（カード）", "90%以上", "数字の正確化", "商談報告・日報をその日のうちに"]]
    table(sl, 0.4, 1.3, 12.5, rows, [0.6, 2.4, 3.6, 1.8, 1.5, 3.6], 11, 0.8, hilite=(1,))
    tb(sl, 0.4, 6.5, 12.5, 0.6, "※効果は『その1点だけ達成した場合』の月あたり純契約の増分（直近3か月の成約率・単価で試算）。複数を同時にやっても単純合算にはならない", 10, SUB)

    # 3 傾向と課題
    sl = new_slide(prs, "傾向から見える課題", "月ごとの動き → 何が課題か")
    pan = [("アポ数（件/月・TRY4名の日報）", [apo_try[m] for m in MONTHS], '0"件"', NAVY, f"アポ {int(apo_try[MONTHS[0]])}→{int(apo_try[MONTHS[2]])}件と減少 → 商談の元が減っている（山川さん離脱・安達さんのクローザー化）"),
           ("商談数（件/月・TRYクローザー）", [trym[m]["n"] for m in MONTHS], '0"件"', BLUE, f"商談は{trym[MONTHS[0]]['n']}→{trym[MONTHS[1]]['n']}→{trym[MONTHS[2]]['n']}件。アポが減っても保てたが、柚木さん1人に集中"),
           ("クーリングオフ率（％・取消÷契約）", [trym[m]["co"] * 100 for m in MONTHS], '0"%"', RED, f"取消率 {trym[MONTHS[0]]['co']*100:.0f}→{trym[MONTHS[1]]['co']*100:.0f}→{trym[MONTHS[2]]['co']*100:.0f}%と月で大きく振れる。安定して下げる仕組み（契約後フォロー）が無い"),
           ("純契約（件/月）", [trym[m]["net"] for m in MONTHS], '0"件"', GREEN, f"純契約 {trym[MONTHS[0]]['net']}→{trym[MONTHS[1]]['net']}→{trym[MONTHS[2]]['net']}件と増加。11月は商談{trym[MONTHS[1]]['n']}件でも取消{trym[MONTHS[1]]['can']}件で純契約{trym[MONTHS[1]]['net']}件。取消を減らせば商談数以上に伸びる")]
    for i, (ttl, vals, fmt, col, msg) in enumerate(pan):
        x0, y0 = 0.5 + (i % 2) * 6.4, 1.2 + (i // 2) * 3.1
        chart(sl, x0, y0, 5.9, 2.0, mlabel, [(ttl, vals)], colors=[col], fmt=fmt, title=ttl, legend=False)
        tb(sl, x0, y0 + 2.0, 5.9, 0.9, "→ " + msg, 11, RED, True)

    # 4 推移
    sl = new_slide(prs, "過去の営業成績：TRYGROUPと全社の推移", "契約・売上とTRYのシェア")
    allm = g("allm")
    ms = ["2026-08", "2026-09"] + MONTHS
    try_n = [fun([r for r in g("try_rows") if mon(r) == m])["net"] if m in MONTHS else None for m in ms]
    chart(sl, 0.4, 1.2, 6.2, 4.4, [m[5:] + "月" for m in ms], [("全社 純契約", [allm[m]["net"] for m in ms]), ("TRY 純契約", try_n)], colors=[GRAY, NAVY], fmt='0"件"', title="純契約（単位：件/月、商談日の月）")
    chart(sl, 6.8, 1.2, 6.1, 4.4, mlabel, [("全社", [allm[m]["amt"] for m in MONTHS]), ("TRY", [trym[m]["amt"] for m in MONTHS])], colors=[GRAY, TEAL], fmt='#,##0"万円"', title="純売上（単位：万円/月）")
    tb(sl, 0.4, 5.8, 12.5, 1.2, [f"全社シェア（件数）：" + "／".join(f"{m[5:]}月 {g('share_n')[m]*100:.0f}%" for m in MONTHS) + "　（売上）：" + "／".join(f"{m[5:]}月 {g('share_a')[m]*100:.0f}%" for m in MONTHS),
                                 "TRYの8〜9月は商談DBに記録がないため空欄。12月は12/29時点。純契約＝契約のまま残っているもの"], 11.5)

    # 5 内訳
    sl = new_slide(prs, "TRYGROUPの内訳：誰が何を担っているか", "アポ数（日報）と契約（クローザー）")
    chart(sl, 0.4, 1.2, 6.2, 5.2, mlabel, [(w, [pm(perf, w, m, "アポ数") for m in MONTHS]) for w in ["安達", "平井", "柚木", "山川"]], stacked=True, colors=[NAVY, BLUE, TEAL, GRAY], fmt='0"件"', title="アポ数（単位：件/月、個人日報）")
    rows = [["", "アポ(10→12月)", "稼働(12月)", "アポ/日", "商談", "純契約", "取消"]]
    for w in ["柚木", "安達", "平井", "山川"]:
        a = [pm(perf, w, m, "アポ数") for m in MONTHS]; d12 = days(perf, w, "2026-12")
        c = fun([r for r in deals if r.get("クローザー") == w and mon(r) in MONTHS])
        rows.append([w, "→".join(str(int(v)) for v in a), f"{d12}日", f"{a[2]/d12:.1f}" if d12 else "-", f"{c['n']}件", f"{c['net']}件", f"{c['can']}件"])
    table(sl, 6.8, 1.3, 6.2, rows, [0.8, 2, 1.2, 0.9, 0.9, 0.9, 0.8], 10.5, 0.45)
    src = T.Counter(r.get("アポインター") for r in deals if r.get("クローザー") == "柚木" and mon(r) in MONTHS)
    tb(sl, 6.8, 3.8, 6.2, 2.5, [f"・契約は柚木さんに集中。柚木さんの商談の出所（アポインター別）：安達{src['安達']}／平井{src['平井']}／柚木自身{src['柚木']}／山川{src['山川']}。安達さんのアポが最大の供給源",
                                "・山川さんは11月で離脱（12月予算78.3万円は未使用）。平井さんは稼働が安定しているが、アポ→商談化率が低い"], 11.5)

    # 6 個人成長
    sl = new_slide(prs, "個人の成長：アポ・商談の月次推移", "アポ/稼働日、柚木の商談と純契約")
    ms5 = ["2026-08", "2026-09"] + MONTHS
    per = lambda w, m: (pm(perf, w, m, "アポ数") / days(perf, w, m)) if days(perf, w, m) else None  # noqa: E731
    chart(sl, 0.4, 1.2, 6.2, 4.6, [m[5:] + "月" for m in ms5], [(w, [per(w, m) for m in ms5]) for w in ("安達", "平井", "山川")], kind="line", colors=[NAVY, BLUE, GRAY], fmt='0.0"件/日"', title="アポ数 ÷ 稼働日（単位：件/日、日報ベース）")
    clo = g("clo")
    chart(sl, 6.8, 1.2, 6.1, 4.6, mlabel, [("商談", [clo["柚木"][m]["n"] for m in MONTHS]), ("純契約", [clo["柚木"][m]["net"] for m in MONTHS]), ("取消", [clo["柚木"][m]["can"] for m in MONTHS])], colors=[GRAY, NAVY, RED], fmt='0"件"', title="柚木さん（クローザー）単位：件/月")
    tb(sl, 0.4, 5.9, 12.5, 1.2, ["・安達さん：アポ/日は " + "→".join(f"{per('安達', m):.1f}" for m in ms5[1:]) + f"（9月〜12月）。12/13からクローザー（{adachi['n']}商談・契約{adachi['net']}件）に移り、アポ量は落ちている",
                                 "・平井さん：アポ/日は " + "→".join(f"{per('平井', m):.1f}" for m in ms5) + "（8月〜12月）。稼働は安定、アポ→商談化率11%（カード）が課題"], 11.5)

    # 7 スキル
    sl = new_slide(prs, "スキルデータ：評価カード（5点満点）", "全社の同じ役割の平均と比較（12/18時点）")
    cards = g("cards")
    keys = ["稼働率（日数）", "訪問量", "対話力", "アポ取得力", "商談化率", "有効商談力", "即決率", "成約率", "クーリングオフの少なさ"]

    def sc(c, k):
        try:
            return float((c["t"].get(k) or ["", ""])[1])
        except ValueError:
            return None
    ap_cards = [c for c in cards if c["tag"] in ("クロ（アポ分）", "") and "稼働率（日数）" in c["t"]]
    avg = [float(np.mean([sc(c, k) for c in ap_cards if sc(c, k) is not None])) for k in keys]
    ser = []
    for nm, tag in (("安達", "クロ（アポ分）"), ("平井", ""), ("柚木", "クロ（アポ分）")):
        c = next(c for c in cards if c["name"] == nm and c["tag"] == tag)
        ser.append((nm, [sc(c, k) or 0 for k in keys]))
    ser.append(("全社平均", avg))
    from pptx.enum.dml import MSO_LINE
    cats = [k.replace("（日数）", "").replace("クーリングオフの少なさ", "CO少なさ") for k in keys]
    for i, (nm, vals) in enumerate(ser[:3]):
        cd = CategoryChartData(); cd.categories = cats
        cd.add_series(nm, vals); cd.add_series("全社平均", avg)
        gf = sl.shapes.add_chart(XL_CHART_TYPE.RADAR_MARKERS, Inches(0.3 + i * 4.3), Inches(1.15), Inches(4.2), Inches(3.9), cd)
        ch = gf.chart
        ch.font.size = Pt(9); ch.font.name = FONT
        ch.has_title = True; ch.chart_title.text_frame.text = nm
        ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(15); ch.chart_title.text_frame.paragraphs[0].runs[0].font.bold = True
        ch.has_legend = True; ch.legend.position = XL_LEGEND_POSITION.BOTTOM; ch.legend.include_in_layout = False
        ch.value_axis.maximum_scale = 5; ch.value_axis.minimum_scale = 0; ch.value_axis.major_unit = 1
        ch.value_axis.tick_labels.font.size = Pt(8)
        col = [NAVY, "E07B39", TEAL][i]
        s0, s1 = ch.plots[0].series
        s0.format.line.color.rgb = C(col); s0.format.line.width = Pt(2.75)
        s0.marker.format.fill.solid(); s0.marker.format.fill.fore_color.rgb = C(col); s0.marker.format.line.color.rgb = C(col)
        s1.format.line.color.rgb = C(GOLD); s1.format.line.width = Pt(1.75); s1.format.line.dash_style = MSO_LINE.DASH
        s1.marker.format.fill.solid(); s1.marker.format.fill.fore_color.rgb = C(GOLD); s1.marker.format.line.color.rgb = C(GOLD)
    tb(sl, 0.3, 5.1, 12.8, 0.4, "各チャートの数値は点数（5点満点）。黄色の破線＝全社の同じ役割の平均。", 10.5, SUB)
    cl = {c["name"]: c for c in cards if c["tag"].startswith("クロ") and "アポ分" not in c["tag"]}
    lines = ["クローザーとしての指標"]
    for nm in ("柚木", "安達"):
        c = cl[nm]; lines.append(f"{nm}（{c['n']}）")
        lines += [f"　{k}：{c['t'].get(k, ['', ''])[0]}（{c['t'].get(k, ['', ''])[1]}）" for k in ("成約率", "即決率", "クーリングオフの少なさ", "客単価")]
    for j, nm in enumerate(("柚木", "安達")):
        c = cl[nm]
        tb(sl, 0.3 + j * 6.5, 5.45, 6.3, 1.3, [f"{nm}（クローザー）{c['n']}"] + [f"　{k}：{c['t'].get(k, ['', ''])[0]}（{c['t'].get(k, ['', ''])[1]}点）" for k in ("成約率", "即決率", "クーリングオフの少なさ", "客単価")], 9.5, SUB)
    tb(sl, 0.3, 6.85, 12.8, 0.5, "安達さん＝アポ取得力・対話力は5点。弱いのは訪問量・有効商談力・成約。柚木さん＝即決力・有効商談力は強いが、取消の少なさと報告が弱点。", 11.5, INK)

    # 8 他社比較
    sl = new_slide(prs, "他社比較：どの会社がどれくらいか", "代理店別・直近3か月（10〜12月）")
    MET = g("MET")
    mdefs = [("成約率", True, "%", "契約÷商談（高いほど良い）"), ("クーリングオフ率", False, "%", "取消÷契約（低いほど良い）"), ("客単価", True, "万円", "純契約の平均"),
             ("クローザー1人の月純契約", True, "件", "1人あたり"), ("アポ/稼働日", True, "件", "日報アポ÷アポのあった日"), ("商談化率", True, "%", "アポ→商談")]
    for i, (key, hi, u, desc) in enumerate(mdefs):
        items = sorted([(a, MET[a][key]) for a in MET if MET[a][key] is not None], key=lambda x: x[1], reverse=hi)
        cats = [a.replace("TRYGROUP", "TRY") for a, _ in items][::-1]
        vals = [v for _, v in items][::-1]
        pc = [NAVY if c == "TRY" else GRAY for c in cats]
        fmt = {"成約率": '0"%"', "クーリングオフ率": '0"%"', "商談化率": '0"%"', "客単価": '0"万円"', "クローザー1人の月純契約": '0.0"件"', "アポ/稼働日": '0.0"件/日"'}[key]
        chart(sl, 0.3 + (i % 3) * 4.3, 1.1 + (i // 3) * 2.95, 4.2, 2.9, cats, [(key, vals)], horizontal=True, point_colors=pc, fmt=fmt, legend=False, title=f"{key}（単位：{u}。{desc}）", size=9)
    tb(sl, 0.3, 7.0, 12.8, 0.4, "紺＝TRYGROUP。商談DBに記録のある代理店を同じ方法で集計（サンプルが少ない会社は除外）。ピタサチの商談化率は日報アポ数が少なく過大のため除外", 9.5, SUB)

    # 9 読み取り
    sl = new_slide(prs, "他社比較の読み取り", "TRYは何位か・一番良い会社との差")
    rows = [["指標", "TRYの値", "順位", "最も良い会社", "その値", "差"]]
    for key, rank, n_, (a0, v0), vt, hi in g("readout"):
        u = "%" if key in ("成約率", "クーリングオフ率", "商談化率") else ("万円" if key == "客単価" else "件")
        f1 = "{:.1f}" if key in ("クローザー1人の月純契約", "アポ/稼働日") else "{:.0f}"
        gap = "トップ" if rank == 1 else (f"TRYが{f1.format(abs(v0-vt))}{u}" + ("低い" if hi else "高い"))
        rows.append([key, f1.format(vt) + u, f"{rank}位/{n_}社", a0.replace("TRYGROUP", "TRY"), f1.format(v0) + u, gap])
    table(sl, 0.5, 1.3, 12.3, rows, [2.6, 1.4, 1.2, 2, 1.4, 2.2], 12, 0.55)
    ro = g("readout")
    lows = sorted(ro, key=lambda x: (x[1] - 1) / max(x[2] - 1, 1), reverse=True)
    tb(sl, 0.5, 5.4, 12.3, 1.6, ["・TRYが相対的に弱い指標：" + "、".join(f"{k}（{r}位/{n_}社）" for k, r, n_, *_ in lows[:3]),
                                 "・TRYが相対的に強い指標：" + "、".join(f"{k}（{r}位/{n_}社）" for k, r, n_, *_ in lows[::-1][:2]),
                                 "・件数の少ない会社は参考値"], 12)

    # 10 シミュレーション
    sl = new_slide(prs, "シミュレーション：1つ変えると純契約は何件増えるか", f"基準：月平均 純契約{base_net:.1f}件")
    shodan_try = tot_try["n"] / 3
    sc_ = [("現状", base_net)]
    for co in (0.30, 0.25, 0.20):
        sc_.append((f"クーリングオフ率 {tot_try['co']*100:.0f}%→{co*100:.0f}%", gross_m * (1 - co)))
    for r2 in (0.20, 0.25):
        sc_.append((f"商談化率 {tryc[2]:.0f}%→{r2*100:.0f}%", apo_avg * r2 * tot_try["rate"]))
    for up in (1.2, 1.4):
        sc_.append((f"アポ数 月{apo_avg:.0f}→{apo_avg*up:.0f}件（+{(up-1)*100:.0f}%）", apo_avg * up * (tot_try["n"] / sum(apo_try.values())) * tot_try["rate"]))
    for r3 in (0.25, 0.30):
        sc_.append((f"成約率 {tot_try['rate']*100:.0f}%→{r3*100:.0f}%", shodan_try * r3))
    sc_.append(("組合せ：アポ+20%・CO率25%", apo_avg * 1.2 * (tryc[2] / 100) * (tot_try["gross"] / tot_try["n"]) * 0.75))
    names = [a for a, _ in sc_][::-1]; vals = [v for _, v in sc_][::-1]
    chart(sl, 0.4, 1.2, 9.0, 5.6, names, [("純契約（件/月）", vals)], horizontal=True, fmt='0.0"件"', legend=False, point_colors=[GOLD if "組合せ" in n else (GRAY if n == "現状" else NAVY) for n in names])
    r_ = tot_try["rate"]
    tb(sl, 9.6, 1.4, 3.5, 4.5, ["個人の例（成約率は現状のまま）",
                                f"・平井さんのアポを月26→40件：商談+1.5件 → 純契約 約+{14*0.11*r_:.1f}件/月",
                                f"・安達さんの商談化率16%→20%（アポ月55件）：約+{55*0.04*r_:.1f}件/月",
                                f"・柚木さんの商談を月{shodan_try:.0f}→{shodan_try+3:.0f}件：約+{3*r_:.1f}件/月（アポ供給が前提）"], 11.5)

    # 11 安達
    sl = new_slide(prs, "安達さん（クローザー）の成長見込み", "いつ・どの成約率で、何件取れるか")
    rates = [5, 10, 15, 20, 25]  # 成約率（％）
    chart(sl, 0.4, 1.2, 7.2, 4.8, [f"{r}%" for r in rates], [(f"商談 月{sh}件", [sh * r / 100 for r in rates]) for sh in (10, 15, 20)], kind="line", colors=[GRAY, BLUE, NAVY], fmt='0.0"件"', title="商談数×成約率で見る月の純契約（単位：件/月。1月の必達ライン＝3件）")
    table(sl, 7.9, 1.4, 5.0, [["", "商談数\n（件/月）", "成約率\n（％）", "純契約\n（件/月）"], ["1月", "12〜15", "10→15", "1〜2"], ["2月", "14〜16", "15→18", "2〜3"], ["3月", "16", "18→20", "3"], ["4月", "16〜18", "20→22", "3〜4"]], [0.8, 1.3, 1.3, 1.1], 11, 0.5)
    tb(sl, 7.9, 4.2, 5.0, 2.8, [f"12月：クローザー {adachi['n']}商談・契約{adachi['net']}件。アポとしての成約は 5/37（14%）",
                                "『現実ライン』：柚木さんの純契約率 約22%を最終到達点とし、10%から月+3〜5ptで上げる想定",
                                "安達さん個人の1月3契約は『商談15件×成約率20%』か『商談20件×15%』が必要で、挑戦ライン"], 11)

    # 12 月次プラン
    sl = new_slide(prs, "月次プラン：柚木は5件で安定、安達は 3→5→6→6", "柚木は2月から+2案（7件）")
    chart(sl, 0.4, 1.2, 7.4, 5.3, ["1月", "2月", "3月", "4月"], [("柚木", yz), ("柚木 +2案", plus), ("安達", ad)], stacked=True, colors=[TEAL, "9ED0DB", NAVY], fmt='0"件"', title="純契約の計画（単位：件/月。1人あたり上限は8件）")
    need = tot_try["rate"]
    rows = [["", "2人計\n（件）", "+2案\n（件）", "必要商談*\n（件）", "必要アポ**\n（件）", "売上***\n（万円）"]]
    for nm, v, v2 in zip(["1月", "2月", "3月", "4月"], tot, tot2):
        rows.append([nm, f"{v}", f"{v2}", f"{v/need:.0f}", f"{v/need/(tryc[2]/100):.0f}", f"{v*unit_try:,.0f}"])
    table(sl, 8.0, 1.4, 5.0, rows, [0.8, 1, 1, 1.2, 1.2, 1], 10.5, 0.5)
    tb(sl, 8.0, 4.1, 5.0, 3.0, [f"* 2人計の件数ベース。成約率{need*100:.0f}% ／ ** 商談化率{tryc[2]:.0f}% ／ *** 売上（万円）は客単価{unit_try:.0f}万円",
                                f"ギャップ：柚木さんの5契約安定は、現状（商談月{shodan_try:.0f}件・純契約{yuzuki['net']/3:.1f}件）から、①クーリングオフ率39%→25% ②商談を月25件へ のどちらか／両方が必要。安達さんの2月5件は商談25件が必要"], 10.5)

    # 13 関西目標
    sl = new_slide(prs, "関西の目標とTRYの位置づけ（1〜4月）", "単位：万円（売上）・件（契約）・％")
    ALL_T, KAN_T = g("ALL_T"), g("KAN_T")
    plan1 = [v * unit_try for v in tot]; plan2 = [v * unit_try for v in tot2]
    chart(sl, 0.4, 1.2, 6.4, 5.3, ["1月", "2月", "3月", "4月"], [("関西全体の目標（万円）", KAN_T), ("TRYの計画売上（万円）", plan1), ("柚木+2案の計画売上（万円）", plan2)], colors=[GRAY, NAVY, RED], fmt='#,##0', title="関西の月次目標とTRY計画（単位：万円）")
    rows = [["月", "全社目標\n（万円）", "関西目標\n（万円）", "TRY計画\n（万円）", "TRY÷関西\n（％）", "関西の不足\n（万円）", "不足を契約\nに換算（件）"]]
    for i, m_ in enumerate(["1月", "2月", "3月", "4月"]):
        gap_ = max(KAN_T[i] - plan1[i], 0)
        rows.append([m_, f"{ALL_T[i]:,}", f"{KAN_T[i]:,}", f"{plan1[i]:,.0f}", f"{plan1[i]/KAN_T[i]*100:.0f}", f"{gap_:,.0f}", f"{gap_/unit_try:.1f}"])
    table(sl, 7.0, 1.3, 6.0, rows, [0.7, 1, 1, 1, 1, 1, 1.1], 10, 0.55)
    k12 = g("kan_m")["2026-12"]
    tb(sl, 7.0, 4.4, 6.0, 2.8, [f"・TRYは1月・2月は関西目標をほぼ満たす計画（1月{plan1[0]/KAN_T[0]*100:.0f}％、2月{plan1[1]/KAN_T[1]*100:.0f}％）。3月以降は届かず、不足は3月{max(KAN_T[2]-plan1[2],0):,.0f}万円（約{max(KAN_T[2]-plan1[2],0)/unit_try:.0f}件）、4月{max(KAN_T[3]-plan1[3],0):,.0f}万円（約{max(KAN_T[3]-plan1[3],0)/unit_try:.0f}件）",
                                f"・関西の12月実績（商談DB、西宮市など）：商談{k12['n']}件、純契約{k12['net']}件、純売上{k12['amt']:,.0f}万円、クーリングオフ率{k12['co']*100:.0f}％",
                                "・不足分は福本豊樹・大島・瓜生由来の商談と柚木+2案で埋める想定",
                                "・前提：TRYの売上はすべて関西に計上、関西目標は関西全体（TRY以外を含む）"], 10.5)

    # 14 関西3名
    sl = new_slide(prs, "関西で稼働するメンバー：福本豊樹・大島・瓜生", "アポインターの実績（日報）")
    rows = [["名前", "所属", "期間", "稼働日\n（日）", "アポ\n（件）", "アポ/日\n（件/日）", "訪問/日\n（軒/日）", "対面率\n（％）", "商談化\n（商談件/アポ件）"]]
    for w in ("福本豊樹", "大島", "瓜生"):
        mm = [m for m in ("2026-11", "2026-12") if days(perf, w, m)]
        ds_ = sum(days(perf, w, m) for m in mm)
        a = sum(pm(perf, w, m, "アポ数") for m in mm); v = sum(pm(perf, w, m, "訪問数") for m in mm); tm = sum(pm(perf, w, m, "対面数") for m in mm)
        sh = len([r for r in deals if r.get("アポインター") == w and r.get("結果") in T.RES])
        rows.append([w, {"福本豊樹": "REVRA Group"}.get(w, "WANTT"), f"{mm[0][5:]}〜12月", f"{ds_}", f"{int(a)}", f"{a/ds_:.1f}", f"{v/ds_:.0f}", f"{tm/v*100:.0f}", f"{sh}件/{int(a)}件"])
    table(sl, 0.5, 1.4, 12.3, rows, [1.4, 1.6, 1.2, 1, 1, 1, 1, 1, 1.8], 12, 0.6)
    tb(sl, 0.5, 4.2, 12.3, 2.8, ["・3名とも1.2〜1.8件/日で全社平均（約1.8件/日）に近い",
                                 f"・福本豊樹さん（関西）：商談DBのアポ側に{len([r for r in deals if r.get('アポインター') == '福本豊樹' and r.get('結果') in T.RES])}件（商談報告の『西の福本アポ』を福本豊樹に統一）。内訳：" + "、".join(f"{k}{v}" for k, v in T.Counter([r.get('結果') for r in deals if r.get('アポインター') == '福本豊樹' and r.get('結果') in T.RES]).items()),
                                 "・大島さん・瓜生さん：12月から稼働（5日ずつ）。観測数が少なく、判断は1月のデータが出てから",
                                 "・大島さんはクローザー早期デビュー（1月からトーク習得）。商談に同席する回数を週1回以上確保する"], 12.5)

    # 15 教育計画
    sl = new_slide(prs, "教育・指導方針：いつ・誰が・何を・どの数字に効くか", "1月〜4月のスケジュール")
    rows = [["対象", "1月", "2月", "3月", "4月", "効く数字"],
            ["安達（成約）", "週1回のロープレ＋柚木同席", "→ 成約率15→18%", "→ 18→20%", "→ 20→22%", "成約率10%→20%"],
            ["平井（アポ教育）", "新人アポの同行・日次振り返り", "同左", "同左", "同左", "アポ/日 1.2→1.8"],
            ["WANTT新人（アポ）", "（2月から）", "平井の型で稼働を揃える", "同左", "同左", "アポ/日1.2以上"],
            ["大島（クローザー）", "トーク習得（動画・ロープレ）", "同左", "クローザー商談 月5件〜", "同左", "契約+1件/月"],
            ["柚木（教育・クロ）", "自分の契約優先（2件）", "安達・大島の商談に同席（週2回）", "同左", "同左", "教育＋契約5〜7件"],
            ["数字管理（辻×今川）", "1月〜 TRYGROUPの辻さんと今川が連携し、数字管理を都度すり合わせる", "同左", "同左", "同左", "計画とのずれの早期修正"],
            ["TRY全体（契約、件）", f"計{tot[0]}件", f"計{tot[1]}件", f"計{tot[2]}件", f"計{tot[3]}件", "純契約（件/月）"]]
    table(sl, 0.4, 1.3, 12.5, rows, [2, 2.6, 2.4, 2, 1.6, 1.9], 10.5, 0.65)
    tb(sl, 0.4, 6.7, 12.5, 0.7, "見解：平井さんのアポ取得力は1.4件/日で全社中位。安達さん（2.9件/日・対話率51%）の同行も組み合わせると、WANTT新人の立ち上がりが早い。教育の割り振りは今川さんの方針、数字目標は本資料の試算", 10.5, SUB)

    # 16 予算
    sl = new_slide(prs, "来期の予算設計：全社の何％か", "単位：万円（売上）・件（契約）・％")
    try_bud12, all_bud = g("try_bud12"), g("all_bud")
    ALL_T = g("ALL_T")
    plan1 = [v * unit_try for v in tot]; plan2 = [v * unit_try for v in tot2]
    plan = [try_bud12] + plan1
    chart(sl, 0.4, 1.2, 6.2, 5.3, ["12月(現行予算)", "1月", "2月", "3月", "4月"], [("TRY売上予算案（万円）", plan)], colors=[NAVY], fmt='#,##0"万円"', legend=False, title="TRYの売上予算案（単位：万円）", point_colors=[GRAY, NAVY, NAVY, NAVY, NAVY])
    rows = [["月", "契約\n（件）", "TRY売上\n（万円）", "全社目標\n（万円）", "TRY÷全社\n（％）"], ["12月(現行)", "-", f"{try_bud12:,.0f}", f"{all_bud['2026-12']:,.0f}", f"{try_bud12/all_bud['2026-12']*100:.1f}"]]
    for i, m_ in enumerate(["1月", "2月", "3月", "4月"]):
        rows.append([m_, f"{tot[i]}", f"{plan1[i]:,.0f}", f"{ALL_T[i]:,}", f"{plan1[i]/ALL_T[i]*100:.1f}"])
    rows.append(["2月 +2案", f"{tot2[1]}", f"{plan2[1]:,.0f}", f"{ALL_T[1]:,}", f"{plan2[1]/ALL_T[1]*100:.1f}"])
    table(sl, 6.8, 1.3, 6.2, rows, [1.4, 0.8, 1.2, 1.2, 1.2], 10.5, 0.55)
    tb(sl, 6.8, 5.3, 6.2, 1.9, f"全社の月次目標は1月4,000万円→2月6,500万円→3月8,000万円→4月1億円。TRYの計画は件数×客単価{unit_try:.0f}万円で、全社比は1月{plan1[0]/ALL_T[0]*100:.0f}％→2月{plan1[1]/ALL_T[1]*100:.0f}％→3月{plan1[2]/ALL_T[2]*100:.0f}％→4月{plan1[3]/ALL_T[3]*100:.0f}％。全社目標が伸びる3〜4月はTRYの比率が下がるため、追加の商談源（大島・瓜生・福本豊樹）が必要。", 10.5)

    # 17 施策
    sl = new_slide(prs, "裏付けの施策：クーリングオフ対策と年始の立ち上がり", "今川さん方針（2026-12-26）")
    meas = [("① クーリングオフ対策（最優先）", "取消率39%を下げれば、同じ契約数でも純契約が増える。柚木さんの5件安定の主な裏付け。クロージング後の確認・契約書の説明・契約後フォローを型にする"),
            ("② 年始最初のクローザーMT", "年末年始でトークがなまるため、最初の週のMTに時間を割く。年末までの課題の復習・対策・ポイント確認（取消の出た案件、失注・保留の理由）"),
            ("③ ホームページ整備（裏側）", "1月から施工実績やトピックスを更新する流れを構築。商談時・契約後の安心材料（取消・審査落ちの低下、商談の質）につなげる"),
            ("④ 柚木さん+2案の前提", "アポは大島さん・瓜生さんの分も柚木さんが中心に消化。成約率25%（クーリングオフ対策後の純契約ベース）を置く"),
            ("⑤ 数字管理の連携（1月〜）", "TRYGROUPの辻さんと今川が連携し、数字管理を都度すり合わせる（契約・取消・商談数・アポ数の確認と、計画とのずれの修正）")]
    table(sl, 0.5, 1.4, 12.3, [["施策", "内容"]] + [[a, b] for a, b in meas], [3.2, 9.1], 12, 0.9)

    # 18 計算式
    sl = new_slide(prs, "2月1,500万円（関西）になる計算式", "柚木+2案ベース／成約率25％／大島・瓜生のアポは柚木さん中心で消化")
    eff, sales, need_eff, gap_ = g("eff"), g("sales"), g("need_eff"), g("gap")
    tb(sl, 0.4, 1.2, 12.5, 1.6, ["売上（万円）＝ 客単価 × 成約率 ×｛ 柚木の商談数 ＋ 安達の商談数 ＋ 質係数 × 大島・瓜生由来の商談数 ｝",
                                 f"客単価 {g('unit'):.0f}万円／成約率 {g('CR')*100:.0f}%（クーリングオフ対策後の純契約ベース）／質係数 {g('Q')}（平井さん・福本豊樹さんの0.7掛け）",
                                 f"必要な有効商談数＝ 1,500 ÷（{g('unit'):.0f} × {g('CR')*100:.0f}%）＝ {need_eff:.1f}件/月"], 13, NAVY, True)
    rows = [["項目", "計算", "月の商談数"], ["柚木（現状）", "10〜12月の月平均", f"{g('s_yz'):.1f}"], ["安達（週3.5件ペース）", "7件÷2週×4.3週≒15", f"{g('s_ad'):.0f}"],
            ["大島・瓜生由来（質0.7掛け）", f"{g('apo_new'):.0f}アポ×商談化率{g('ref')*100:.1f}%×0.7", f"{g('s_add'):.1f}"], ["有効商談数 合計", "", f"{eff:.1f}"],
            ["売上見込み（万円）", f"{eff:.1f}×{g('CR')*100:.0f}%×{g('unit'):.0f}", f"{sales:.0f}"], ["1,500万円との差", f"必要{need_eff:.1f}－現状{eff:.1f}", f"{gap_:+.1f}件（{sales-1500:+.0f}万円）"]]
    table(sl, 0.4, 3.1, 7.6, rows, [3, 3.2, 1.6], 11, 0.55, hilite=(5, 6))
    tb(sl, 8.3, 3.1, 4.7, 3.8, ["参照した実績",
                                f"・平井さん：アポ{g('a_h'):.0f}件→商談{g('d_h')}件（{g('c_h')*100:.1f}%）",
                                f"・福本豊樹さん：アポ{g('a_f'):.0f}件→商談{g('d_f')}件（{g('c_f')*100:.1f}%）。商談DBにクローザー分が少なく低く出ている可能性",
                                f"・柚木+2案の12契約には有効商談{12/g('CR'):.0f}件が必要。見込み{eff:.0f}件で、残り約{12/g('CR')-eff:.0f}件は自アポ・アポインターの供給で埋める"], 10.5)

    prs.save(out)
    print("出力:", out, "スライド数:", len(prs.slides))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "try_deck.pptx")
