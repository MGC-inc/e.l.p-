#!/usr/bin/env python3
"""商談報告グループの結果を、Notion「商談案件一覧」に確認なしで反映する（今川さん指示 2026-12-11:「商談の結果の変更も自動で」）。

report_digest.py が商談報告の発言を読み取った商談（customer/closer/appointer/result/amount_man…）を受け取り、
  ・すでにNotionに同じ商談があれば、結果が変わっているときだけ更新する（結果履歴に追記。契約の金額・工事予定日も反映）
  ・無ければ新しい行を作る
どちらも「結果なし」「要確認」のもの、クローザーが特定できないもの、同名の候補が複数あるものは反映せず、一覧で今川さんに知らせる。
同じ内容で何度実行しても、2回目以降は何も変わらない。

Notionの「結果」は 契約／保留／失注／クーリングオフ／審査落ち／AC を区別して持つ（審査落ちとクーリングオフは別の結果。2026-12-11 今川さん指示）。
"""
from __future__ import annotations

import datetime as dt
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import notion, prop_text, query_all  # noqa: E402

DEAL_DS = "8958bbaf-2c24-4e94-97b2-4c801e60cb37"
BUDGET_DS = "b1809b1a-e82d-4032-ac86-a32d165d475d"
V = "2025-09-03"
RESULTS = ("契約", "保留", "失注", "リスケ", "クーリングオフ", "審査落ち", "キャンセル", "AC")
CANCELLED = ("クーリングオフ", "審査落ち")
LOOKBACK_DAYS = 45
JST = dt.timezone(dt.timedelta(hours=9))

_cache: dict = {}


def rt(s: str) -> list[dict]:
    return [{"type": "text", "text": {"content": s[i:i + 1900]}} for i in range(0, len(s), 1900)] or [{"type": "text", "text": {"content": ""}}]


WEEKDAYS = "月火水木金土日"


def parse_revisit_date(text: str, base: dt.date) -> str:
    """再訪予定の書かれ方（「12/26 16時」「日曜20時」「明後日」「26日」）を日付(YYYY-MM-DD)にする。読めなければ空。
    base＝報告した日。時刻は日付型の再訪予定日には入れず、元の文は「再訪予定」に残す。"""
    t = (text or "").translate(str.maketrans("０１２３４５６７８９／", "0123456789/"))
    m = re.search(r"(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?", t)
    try:
        if m:
            mo, d = int(m.group(1)), int(m.group(2))
            y = base.year + (1 if mo < base.month - 6 else 0)
            return dt.date(y, mo, d).isoformat()
        if "明後日" in t:
            return (base + dt.timedelta(days=2)).isoformat()
        if "明日" in t:
            return (base + dt.timedelta(days=1)).isoformat()
        m = re.search(r"(\d)\s*週間(?:以内|後)", t)
        if m:
            return (base + dt.timedelta(days=7 * int(m.group(1)))).isoformat()
        m = re.search(r"([月火水木金土日])曜", t)
        if m:
            diff = (WEEKDAYS.index(m.group(1)) - base.weekday()) % 7 or 7
            return (base + dt.timedelta(days=diff)).isoformat()
        m = re.search(r"(\d{1,2})\s*日", t)
        if m:
            d = int(m.group(1))
            mo, y = base.month, base.year
            if d < base.day:
                mo, y = (1, y + 1) if mo == 12 else (mo + 1, y)
            return dt.date(y, mo, d).isoformat()
    except ValueError:
        return ""
    return ""


def revisit_props(row_props: dict, revisit: str, base: dt.date, history: str = "") -> dict:
    """再訪予定の文から、再訪予定日（日付）・ハウクリ実施日・後追い履歴（日付が変わったら追記）を作る。"""
    out: dict = {}
    d = parse_revisit_date(revisit, base)
    if not d:
        return out
    cur = ((row_props.get("再訪予定日") or {}).get("date") or {}).get("start", "")[:10]
    if cur != d:
        out["再訪予定日"] = {"date": {"start": d}}
        note = f"{base.isoformat()} 報告：再訪予定 {revisit[:40]} → {d}" + (f"（前回 {cur}）" if cur else "")
        out["後追い履歴"] = {"rich_text": rt((history + "\n" if history else "") + note)}
    if "ハウクリ" in revisit:
        out["ハウクリ実施日"] = {"date": {"start": d}}
    return out


def options(prop: str) -> set[str]:
    if "opts" not in _cache:
        ds = notion("GET", f"/data_sources/{DEAL_DS}", None, V)
        _cache["opts"] = {k: {o["name"] for o in p[p["type"]]["options"]} for k, p in ds["properties"].items() if p["type"] in ("select", "multi_select")}
    return _cache["opts"].get(prop, set())


def norm_name(n: str) -> str:
    return (n or "").replace("斉", "齊").replace("齋", "齊").replace("澤", "沢").replace("邉", "辺").replace("邊", "辺").replace("　", "").replace(" ", "").strip()


ALIAS = {"鈴木": "鈴木虎春", "西の福本": "福本豊樹", "西福本": "福本豊樹", "福本豊": "福本豊樹", "福本豊さん": "福本豊樹"}   # 稼働中の「鈴木」は鈴木虎春さんだけ（旧在籍の「鈴木」の選択肢に当たらないように）


_kansai_area = [False]
KANSAI = re.compile(r"西宮|芦屋|尼崎|神戸|大阪|堺|吹田|豊中|宝塚|伊丹|川西|京都|兵庫|奈良|明石|姫路|枚方|東大阪|茨木|高槻|箕面|池田|三田|加古川|関西")


def pick_option(prop: str, raw: str) -> str:
    """報告の名前を、Notionの選択肢のどれかに合わせる（無ければ空）。"""
    raw = norm_name(raw)
    if not raw:
        return ""
    raw = ALIAS.get(raw, raw)
    if prop == "アポインター" and raw == "福本" and _kansai_area[0]:
        raw = "福本豊樹"   # 関西の商談の「福本アポ」は福本豊樹さん（福本凌さんは東海。2026-12-29 今川さん指示）
    opts = options(prop)
    for o in opts:
        if norm_name(o) == raw:
            return o
    hit = [o for o in opts if len(norm_name(o)) >= 2 and (raw.startswith(norm_name(o)) or norm_name(o).startswith(raw) or (len(raw) >= 2 and norm_name(o).endswith(raw)))]
    return hit[0] if len(hit) == 1 else ""


def agency_of(name: str) -> str:
    """今月の予算DBの代理店欄から、その人の代理店を引く。"""
    if "ag" not in _cache:
        m = {}
        for p in query_all(f"/data_sources/{BUDGET_DS}/query", None, V):
            n, a = prop_text(p, "メンバー"), prop_text(p, "代理店")
            if n and a:
                m[n] = a
        _cache["ag"] = m
    return _cache["ag"].get(name) or {"山下": "自社E.L.P"}.get(name, "")


def open_rows() -> list[dict]:
    if "rows" not in _cache:
        since = (dt.datetime.now(JST).date() - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
        _cache["rows"] = query_all(f"/data_sources/{DEAL_DS}/query", {"property": "商談日時", "date": {"on_or_after": since}}, V)
    return _cache["rows"]


def base(n: str) -> str:
    return re.sub(r"[（(].*?[）)]", "", n or "").strip()


def find(customer: str, closer: str, day: dt.date, res: str = "") -> tuple[dict | None, str]:
    """同じお客様・同じクローザーの、直近の商談を探す。戻り値 (行, 理由)。複数で決められないときは (None, 'ambiguous')。"""
    cands = [p for p in open_rows() if base(prop_text(p, "お客様名")) == base(customer) and prop_text(p, "クローザー") == closer]
    if not cands:
        return None, ""
    def d(p):
        return (((p["properties"].get("商談日時") or {}).get("date") or {}).get("start") or "")[:10]
    same = [p for p in cands if d(p) == day.isoformat()]
    if len(same) == 1:
        return same[0], ""
    if len(same) > 1:
        return None, "ambiguous"
    latest = sorted(cands, key=d)[-1]
    # 同じ日の商談が無いとき、直近の同名の行を使ってよいのは「まだ結果が出ていない行」と「契約へのクーリングオフ等」だけ。
    # 失注・契約などで終わった同名の行は、別の日の別の商談（再訪など）として新しい行にする（2026-12-26 中野邸が12/6の失注に吸収されて登録漏れ）
    old = prop_text(latest, "結果")
    if old in ("", "商談予定", "保留") or (res in CANCELLED and old == "契約"):
        return latest, ""
    if f"{day.isoformat()} " in prop_text(latest, "結果履歴"):   # この日の報告は、すでにその行に反映済み（再処理で二重に行を作らない。2026-12-26 塚本邸）
        return latest, ""
    return None, ""


def reflect(deals: list[dict], day: dt.date, dry: bool = False) -> tuple[list[str], list[str]]:
    """戻り値: (反映した内容の行, 要確認の行)"""
    done: list[str] = []
    todo: list[str] = []
    for dl in deals:
        cust, res = (dl.get("customer") or "").strip(), dl.get("result")
        closer = pick_option("クローザー", dl.get("closer") or "")
        if res not in RESULTS:
            if res in ("要確認", "結果なし") or dl.get("note"):
                todo.append(f"{cust or '?'}：{'結果が書かれていません' if res == '結果なし' else '結果が読み取れません'}")
            continue
        resched = res == "リスケ"
        if resched:   # リスケ＝商談できず日を改める。結果は「商談予定」に戻し、再訪日は「再訪予定」に残す（2026-12-21 今川さん指示）
            res = "商談予定"
        if cust in ("不明", "?", "") or "不明" in cust:
            todo.append(f"お客様名が読み取れない報告があります（{res}・クローザー{dl.get('closer') or '不明'}）")
            continue
        if not closer:
            todo.append(f"{cust or '?'}：クローザー（{dl.get('closer') or '不明'}）を特定できません")
            continue
        amount = None
        if res == "契約" and dl.get("amount_man"):
            try:
                amount = round(float(dl["amount_man"]) * 10000)
            except (TypeError, ValueError):
                amount = None
        row, why = find(cust, closer, day, res)
        if row is None and not why and res in CANCELLED:
            # クーリングオフ・審査落ちは、今川さんなど別の人が代わりに報告することがある。同名の「契約」の案件が1件だけならそれを更新する（2026-12-21 山下邸）
            same = [p for p in open_rows() if base(prop_text(p, "お客様名")) == base(cust) and prop_text(p, "結果") == "契約"]
            if len(same) == 1:
                row, closer = same[0], prop_text(same[0], "クローザー") or closer
        if why == "ambiguous":
            todo.append(f"{cust}（{closer}）：同じ日に同名の商談が複数あります")
            continue
        if row is not None:
            old = prop_text(row, "結果")
            props: dict = {}
            line = []
            allowed = ((old in ("", "商談予定", "保留", "失注", "AC") and res not in CANCELLED and not (resched and old not in ("", "商談予定", "保留"))) or (old == "契約" and res in CANCELLED))   # 古い報告の再投稿で結果が逆戻りしないように
            if old != res and allowed:
                props["結果"] = {"status": {"name": res}}
                hist = prop_text(row, "結果履歴")
                span = ""
                if old == "保留":   # 保留から結果が出たときは、保留から何日かかったか（経緯）を残す
                    try:
                        d0 = dt.date.fromisoformat((((row["properties"].get("商談日時") or {}).get("date") or {}).get("start") or "")[:10])
                        span = f"（保留から約{(day - d0).days}日）"
                    except ValueError:
                        pass
                shown = "リスケ" if resched else res
                props["結果履歴"] = {"rich_text": rt((hist + "\n" if hist else "") + f"{day.isoformat()} {('保留→' + shown) if old == '保留' else shown}{span}（商談報告グループ）")}
                line.append(f"結果 {old or '未設定'}→{res}")
                if old == "商談予定":   # 日程調整中で「商談予定」にしていた案件は、実際に商談した日に商談日時を直す（実績DBの集計日がずれないように）
                    props["商談日時"] = {"date": {"start": day.isoformat()}}
                    line.append(f"商談日→{day.isoformat()}")
            cur = (row["properties"].get("売上金額") or {}).get("number")
            if res == "契約" and amount and not cur:
                props["売上金額"] = {"number": amount}
                line.append(f"金額 {amount / 10000:g}万（税込）")
            elif res == "契約" and amount and cur and abs(cur - amount) > 1:   # 金額は、すでに入っているものを自動では書き換えない（読み取りの誤りを避ける）
                todo.append(f"{cust}（{closer}）：金額がNotion {cur / 10000:g}万と、報告から読んだ {amount / 10000:g}万で違います。Notionのままにしています")
            if res == "契約" and dl.get("work_date") and not ((row["properties"].get("工事予定日") or {}).get("date")):
                m = re.search(r"(\d{1,2})/(\d{1,2})", dl["work_date"])
                if m:
                    y = day.year + (1 if int(m.group(1)) < day.month - 6 else 0)
                    props["工事予定日"] = {"date": {"start": f"{y}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"}}
                    line.append(f"工事予定日 {m.group(1)}/{m.group(2)}")
            if dl.get("revisit") and dl["revisit"] != prop_text(row, "再訪予定"):
                props["再訪予定"] = {"rich_text": rt(str(dl["revisit"])[:200])}
                props.update(revisit_props(row["properties"], str(dl["revisit"]), day, prop_text(row, "後追い履歴")))
                line.append(f"再訪予定 {dl['revisit']}")
            if old != res and not allowed:
                todo.append(f"{cust}（{closer}）：Notionは「{old}」、報告は「{res}」。逆戻りになるため反映していません")
            if props:
                if not dry:
                    notion("PATCH", f"/pages/{row['id']}", {"properties": props}, V)
                done.append(f"更新：{cust}（{closer}）" + "／".join(line))
            continue
        # 新規作成
        _kansai_area[0] = bool(KANSAI.search(f"{dl.get('area') or ''}{cust}"))
        appo = pick_option("アポインター", dl.get("appointer") or "")
        _kansai_area[0] = False
        dt_start = f"{day.isoformat()}"
        m = re.search(r"(\d{1,2})\s*時(?:\s*(\d{1,2})\s*分|半)?", dl.get("time") or "")
        if m:
            mm = 30 if "半" in (dl.get("time") or "") else int(m.group(2) or 0)
            dt_start = f"{day.isoformat()}T{int(m.group(1)):02d}:{mm:02d}:00+09:00"
        props = {
            "お客様名": {"title": rt(cust)},
            "商談日時": {"date": {"start": dt_start}},
            "結果": {"status": {"name": res}},
            "クローザー": {"select": {"name": closer}},
            "結果履歴": {"rich_text": rt(f"{day.isoformat()} {'リスケ' if resched else res}（商談報告グループ）")},
            "初回登録時_保留": {"checkbox": res == "保留"},
        }
        if dl.get("revisit"):
            props["再訪予定"] = {"rich_text": rt(str(dl["revisit"])[:200])}
            props.update(revisit_props({}, str(dl["revisit"]), day))
        if appo:
            props["アポインター"] = {"select": {"name": appo}}
        ag = agency_of(closer)
        if ag in options("代理店"):
            props["代理店"] = {"select": {"name": ag}}
        aag = agency_of(appo) if appo else ""
        if aag:
            props["アポ側代理店"] = {"rich_text": rt(aag)}
        if dl.get("area"):
            props["エリア"] = {"rich_text": rt(dl["area"])}
        if dl.get("appo_type") in options("アポ種別"):
            props["アポ種別"] = {"select": {"name": dl["appo_type"]}}
            props["ハウクリ"] = {"checkbox": dl["appo_type"] == "ハウクリ"}
        if amount:
            props["売上金額"] = {"number": amount}
        if res != "契約" and dl.get("summary"):
            props["ネック・保留理由"] = {"rich_text": rt(dl["summary"])}
        elif dl.get("summary"):
            props["備考"] = {"rich_text": rt(dl["summary"])}
        if dl.get("subsidy") is True and res == "契約":   # 助成金ありの契約は、朝のアフターフォロー確認に助成金の進捗連絡が出る
            props["助成金あり"] = {"checkbox": True}
        if dl.get("invalid") in ("片面", "ケツアリ"):   # 有効商談にならないアポ。備考に書くと「商談の質」「週次資料」が無効として数える
            memo = (props.get("備考") or {}).get("rich_text")
            base_memo = memo[0]["text"]["content"] if memo else ""
            props["備考"] = {"rich_text": rt(f"{dl['invalid']}。" + base_memo)}
        if res == "契約" and dl.get("work_date"):
            m2 = re.search(r"(\d{1,2})/(\d{1,2})", dl["work_date"])
            if m2:
                y2 = day.year + (1 if int(m2.group(1)) < day.month - 6 else 0)   # 12月の報告の「1/16」は翌年（2026-12-21: 2026-01-16と誤登録されていた）
                props["工事予定日"] = {"date": {"start": f"{y2}-{int(m2.group(1)):02d}-{int(m2.group(2)):02d}"}}
        if not dry:
            r = notion("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": DEAL_DS}, "properties": props}, V)
            _cache.get("rows", []).append(r)
        note = "" if appo else f"（アポ「{dl.get('appointer') or '不明'}」を特定できず空欄）"
        done.append(f"新規：{cust}（{closer}）{res}" + (f" {amount / 10000:g}万（税込）" if amount else "") + note)
    return done, todo
