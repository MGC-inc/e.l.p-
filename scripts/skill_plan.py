#!/usr/bin/env python3
"""個人スキルチャート（PDF）から、各担当の「課題・改善した場合の見込み・アクションプラン」を作る（2026-12-18 今川さん指示）。

  python3 scripts/skill_plan.py tools/shuuji/skill_plan/cards_2026-12-18.json   # → tools/shuuji/skill_plan/plan_2026-12-18.json
入力は PDF から読み出した各メンバーのカード（項目・実測値・点数）。目標は「同じ立場（クロ／アポ）のデータが十分ある人の中央値＝平均的な水準」。
見込みは月4週・稼働日20日の目安（確定値ではない）。朝のカード（scripts/daily_mission.py）がこのファイルを読んで、第3のカードとして出す。
"""
import json, re, statistics, sys

AOV_DEFAULT = 150.0   # 万円
ACT = {
    "有効商談量": "週の稼働を5日確保し、前日までに商談枠を2件以上埋める。他アポの商談も断らず受ける。",
    "即決率": "提案の最後に「今日決めていただけるなら」の特典・工事枠を必ず出す。ご夫婦が揃わない商談は日程を取り直す。",
    "成約率": "最初の10分で比較先・不安を聞き出し、解消する事例を1つ見せる。保留理由は報告に残して3日以内に追客する。",
    "クーリングオフの少なさ": "契約当日に工事内容・金額・保証を口頭で復唱し、翌日サンキューコールを入れる。助成金・ローンの説明は契約前に済ませる。",
    "客単価": "最初の提案は上位プランから出し、もう1商材のセット提案を必ず1回口にする。",
    "自アポ作成": "週1件は自分で取ったアポを商談にする。商談後に近隣を30分回って1件取る。",
    "自アポの商談化率": "アポを取る時にご夫婦（決裁者）が揃う日時を確定し、前日に確認連絡を入れる。",
    "報告漏れの少なさ": "商談後30分以内に6項目（年代・築年数・エネルギー・給湯器・決裁者・同席者）を入力する。",
    "稼働率": "稼働する日を週の頭に決めて登録し、日報はその日のうちに上げる。",
    "稼働率（日数）": "水〜日のうち出る日を週の頭に宣言し、最低4日は稼働する。日報は当日中に上げる。",
    "訪問量": "1時間あたりの訪問数の目標を決め、移動と休憩の空白を減らす。インターホンを押す数を午前・午後で数える。",
    "対話力": "第一声を型にする（挨拶→お困りごとの質問）。在宅3軒に1軒はお困りごとの話まで進める。",
    "アポ取得力": "対話できた相手には必ず日程を2択で提示する。断られた理由は日報に残す。",
    "商談化率": "アポの時にご夫婦が揃う日時を確定し、前日に確認連絡を入れる。",
    "有効商談力": "決裁者が揃う日時でアポを取り、片面・ケツアリになりそうなら前日に取り直す。",
    "即決率_ap": "商談前に設備の状況と提案の狙いをクロへ共有し、同席して提案を一緒に組み立てる。",
    "成約率_ap": "商談前にお客様の不安と比較先をクロへ共有し、同席でフォローする。",
    "クーリングオフの少なさ_ap": "契約後の翌日に、アポインターからも一言フォロー連絡を入れる。",
}


UNIT = {"有効商談量": "件/週", "客単価": "万円", "自アポ作成": "件/週", "訪問量": "軒/日", "アポ取得力": "件/日"}


def num(s):
    m = re.search(r"-?\d+(?:\.\d+)?", s.replace(",", ""))
    return float(m.group()) if m else None


def val(c, k):
    t = c["t"].get(k)
    return num(t[0]) if t and t[1] != "―" else None


def pct(c, k):
    v = val(c, k)
    return v / 100 if v is not None else None


def is_ref(c):
    return "参考" in c["tag"]


def main(src):
    cards = json.load(open(src, encoding="utf8"))
    clo = [c for c in cards if c["tag"].startswith("クロ") and "アポ分" not in c["tag"] and "予定" not in c["tag"]]
    apo = [c for c in cards if c not in clo]
    med = {}
    for role, grp in (("clo", clo), ("apo", apo)):
        for k in {k for c in grp for k in c["t"]}:
            xs = [val(c, k) for c in grp if not is_ref(c) and val(c, k) is not None]
            if len(xs) < 2:
                xs = [val(c, k) for c in grp if val(c, k) is not None]
            if xs:
                med[(role, k)] = statistics.median(xs)
    aov_med = med.get(("clo", "客単価"), AOV_DEFAULT)
    out = {}
    for c in cards:
        role = "clo" if c in clo else "apo"
        name = c["name"]
        ent = out.setdefault(name, {"ref": False, "issues": []})
        if is_ref(c):
            ent["ref"] = True
        scores = sorted(((float(s), k) for k, (_, s) in c["t"].items() if s != "―"))
        picks = scores[:2] if role == "clo" or name not in [x["name"] for x in clo] else scores[:1]
        for sc, k in picks:
            if sc > 2.5:
                continue
            now_s = c["t"][k][0]
            cur, tgt = val(c, k), med.get((role, k))
            gain = ""
            aov = val(c, "客単価") or aov_med
            try:
                if role == "clo":
                    wk = val(c, "有効商談量"); sh = (wk or 0) * 4
                    cr = pct(c, "成約率") or 0
                    ncon = sh * cr
                    if k == "有効商談量" and wk and tgt:
                        d = (tgt - wk) * 4 * cr; gain = f"商談が月+{(tgt-wk)*4:.0f}件 → 契約 約+{d:.1f}件（約+{d*aov:.0f}万円）"
                    elif k in ("成約率", "即決率") and tgt and sh:
                        f = 1 if k == "成約率" else 0.5
                        d = sh * (tgt/100 - cur/100) * f; gain = f"同じ商談数（月{sh:.0f}件）で契約 約+{d:.1f}件（約+{d*aov:.0f}万円）"
                    elif k == "クーリングオフの少なさ" and tgt and ncon:
                        d = ncon * (tgt/100 - cur/100); gain = f"契約が取り消されにくくなり、月 約+{d:.1f}件（約+{d*aov:.0f}万円）残る"
                    elif k == "客単価" and tgt and ncon:
                        gain = f"1件あたり+{tgt-cur:.0f}万円 → 月 約+{ncon*(tgt-cur):.0f}万円"
                    elif k == "自アポ作成" and cur is not None and ncon is not None:
                        d = max(1 - cur, 0) * 4 * (cr or 0.2); gain = f"週1件を達成すると商談が月+{max(1-cur,0)*4:.0f}件 → 契約 約+{d:.1f}件（約+{d*aov:.0f}万円）"
                    elif k == "稼働率" and cur and tgt and sh:
                        d = sh * (tgt/100 - cur/100) / (cur/100) * cr; gain = f"稼働が平均並みになると契約 約+{d:.1f}件（約+{d*aov:.0f}万円）"
                    elif k == "自アポの商談化率" and tgt:
                        gain = f"平均の{tgt:.0f}%まで上げると、同じアポ数で商談が約{min((tgt-cur)/max(cur,1),1.0)*100:.0f}%増える" if tgt > cur else ""
                    elif k == "報告漏れの少なさ":
                        gain = "入力が揃うと、課題の分析と商談への指摘が正確になる"
                else:
                    apd = val(c, "アポ取得力") or 0
                    days = (pct(c, "稼働率（日数）") or 0) * 20
                    ap_m = apd * days
                    mr = pct(c, "商談化率") or 0
                    if k == "稼働率（日数）" and tgt and cur is not None and apd:
                        dd = (tgt/100 - cur/100) * 20; gain = f"稼働が月+{dd:.0f}日 → アポ 約+{dd*apd:.0f}件"
                    elif k == "訪問量" and tgt and cur and ap_m:
                        d = ap_m * min((tgt-cur)/cur, 1.0); gain = f"1日{tgt:.0f}軒まで増やすと、アポ 約+{d:.0f}件／月" if d > 0 else ""
                    elif k == "対話力" and tgt and cur and ap_m:
                        d = ap_m * min((tgt-cur)/cur, 1.0); gain = f"対話率が{tgt:.0f}%になると、アポ 約+{d:.0f}件／月" if d > 0 else ""
                    elif k == "アポ取得力" and tgt is not None and cur is not None and days:
                        d = (tgt-cur)*days; gain = f"1日{tgt:.1f}件まで上げると、アポ 約+{d:.0f}件／月" if d > 0 else ""
                    elif k == "商談化率" and tgt and ap_m:
                        d = ap_m * (tgt/100 - cur/100); gain = f"商談になるアポが平均並みなら、月 約+{d:.1f}件の商談"
                    elif k == "有効商談力" and tgt:
                        gain = f"有効な商談の割合が{tgt:.0f}%になれば、片面・ケツアリの取りこぼしが減る"
                    elif k in ("即決率", "成約率", "クーリングオフの少なさ") and tgt:
                        gain = f"平均の{tgt:.0f}%まで上がると、アポ起点の契約が増えて取り消しも減る"
            except Exception:  # noqa: BLE001
                gain = ""
            key = k + ("_ap" if role == "apo" and k in ("即決率", "成約率", "クーリングオフの少なさ") else "")
            tg = (f"{tgt:.0f}%" if k not in UNIT else f"{tgt:.1f}{UNIT[k]}") if tgt is not None else ""
            ent["issues"].append({"part": "アポ" if role == "apo" else "クロ", "item": k, "now": now_s, "score": sc,
                                   "avg": tg, "gain": gain, "action": ACT.get(key, "")})
    json.dump(out, open(src.replace("cards_", "plan_"), "w", encoding="utf8"), ensure_ascii=False, indent=1)
    for n, e in out.items():
        print(n, e["ref"], [(i["part"], i["item"], i["gain"]) for i in e["issues"]])


main(sys.argv[1])
