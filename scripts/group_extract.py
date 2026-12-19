#!/usr/bin/env python3
"""施工グループの発言から、施工案件一覧に反映する「提案」を作る。2026-11-21 今川さん指示。

・発言を読んで、施工案件一覧の未完工の案件（お客様名）に当てはまるものだけを、案件ごとの要点にまとめる。
・反映する中身（進捗・施工日時・機器発送状況・次の確認への追記）は「提案」にとどめる。Notionへの反映は、
  今川さんが夜のまとめで［反映］を押したときだけ（line-webhook/api/webhook.py の handle_group_proposal）。
・住所・電話番号・金額は、要点にも提案にも入れない（プロンプトで禁止＋機械的に伏せる）。
・案件名が一覧にないものは「案件が特定できない発言」として別に数える。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.request

NOTION_VERSION = "2025-09-03"
CONSTRUCTION_DS = "387d697b-920f-4baf-8e68-a20e5ac69d00"
MODEL = "gemini-2.5-flash"
FALLBACK_MODELS = ("gemini-2.5-flash-lite", "gemini-2.5-flash-lite")   # 主モデルが混んでいて（503）応じないときの代わり
PROGRESS = ["日程調整中", "施工予定", "施工中", "延期・再調整", "完工", "中止"]
SHIP = ["発送先確認中", "発送準備中", "一部発送", "発送済み", "到着確認済み", "要確認", "対象外"]

PROMPT = """あなたは、訪問営業会社の施工案件管理の補助です。施工業者のLINEグループの発言（日付つき）と、いま施工中の案件の一覧を渡します。
発言のうち、(1) 一覧にある案件（お客様名）の施工の進み具合が分かるものは「updates」に、(2) 一覧にないお客様の新しい施工依頼や連絡は「new」に、次のJSONのオブジェクトだけを出力してください（前後に文章やコードブロックは付けない）。

{{
  "updates": [
    {{
      "customer": "一覧にあるお客様名（例: 塚本邸）。一覧にない名前は入れない",
      "source": "その案件の発言があったグループ名（発言の「グループ」欄の文字をそのまま。複数のグループにまたがるときは、いちばん新しい発言のグループ）",
      "from": "この案件について最後に連絡した人の発言者名（発言の「発言者」欄の文字をそのまま）",
      "summary": "この案件の要点を一文で（40字以内）。例: 12/3 9:00で施工が確定",
      "changes": {{
        "進捗": "{progress} のどれか（発言から明らかなときだけ。迷うなら入れない）",
        "施工日時": "YYYY-MM-DDTHH:MM:00+09:00（日付と時刻が発言で確定しているときだけ。時刻が不明なら入れない）",
        "機器発送状況": "{ship} のどれか（発言から明らかなときだけ）"
      }},
      "cancel_kind": "契約が取り消された連絡のとき、理由から次のどれか: クーリングオフ（お客様都合の解約・やっぱりやめる・撤回）／審査落ち（ローン・信販・与信の審査が通らなかった）／不明（中止・キャンセルとは分かるが種別が読めない）。取り消しでなければ空。施工日の延期・日程変更は取り消しではない",
      "cancel_reason": "取り消しの理由を一文で（40字以内。発言に書かれた理由だけ。無ければ空）",
      "done_date": "進捗を完工にしたときだけ、完了した日（YYYY-MM-DD）。それ以外は空",
      "note": "「次の確認」に残す一文（60字以内）。決まっていない点・確認が必要な点を書く。なければ空"
    }}
  ],
  "new": [
    {{
      "customer": "一覧にないお客様名。同じ名前が複数あるときは、市区町村で見分けて別々に（例: 石川邸（安城市））",
      "source": "発言のあったグループ名（同上）",
      "from": "その依頼を投げた（連絡した）人の発言者名（発言の「発言者」欄の文字をそのまま）",
      "summary": "日時と内容の要点を一文で（50字以内）。例: 11/30 9:00〜 浄水器・バブルの施工依頼"
    }}
  ]
}}

守ること:
- 発言に「返信先」が付いているものは、その返信先の発言が、どの案件についての連絡かを示す。返信先の案件を、その発言の案件として扱う。「返信先：記録なし」は、画像・動画への返信かBot参加前の発言なので、案件名が発言にないときは出さない。
- 同じ案件名が複数あるときは、市区町村と担当で見分ける。市区町村も担当も同じときは、日時・内容・希望の違いなど、見分けられる相違点を案件名のあとに括弧で書く。一覧に同じ名前が複数あるときは、一覧に書かれた「名前（市区町村）」の形のまま customer に書く。
- 「完工」とできる連絡は、次のどれかだけ。
  ①施工側（大谷・小原・ゆら）の完工連絡。
  ②AZのグループで、AZ側の人（事務の人・工事担当など）が投稿した「【工事完了報告】」（お客様名と日付が書いてあるもの）。AZ側の完工連絡なので、施工店の欄が空でも完工にする（2026-12-16 修正：以前はこれを完工と読まず、井木邸などが完工にならなかった）。
  ③上の②の「【工事完了報告】」を、今川がそのまま別のグループへ転記・転送した投稿（同じ内容・同じお客様名）。②と同じ案件の二重投稿なので、1つにまとめて完工にする。
  お客様名は「井木様」のように「様」で書かれることがあるが、一覧の「井木邸」と同じ案件として扱う（市区町村が合うかも見る）。
  完工にしたときは、報告に書かれた完了日（「日付:12月12日」など）を done_date にYYYY-MM-DDで入れる（発言の日付の年を使う）。
- 契約の取り消し（中止・キャンセル・解約・クーリングオフ・審査落ち・ローン否決）の連絡は、cancel_kind を入れ、進捗は「中止」にする。理由が書かれていれば cancel_reason に写す。理由から種別が分かるなら（「ローンが通らず」→審査落ち、「お客様が解約したいと」→クーリングオフ）その種別、分からなければ「不明」。
- 一覧にない案件、雑談、挨拶、案件と関係ない連絡は出さない。
- 発言にないことを足さない。推測で日付や進捗を決めない。「明日」「来週」は、その発言の日付から計算する。
- 同じ案件の発言が複数あるときは、いちばん新しい内容を優先し、1つにまとめる。
- 住所・電話番号・金額・お客様の氏名は、書かない（「お客様」と書く）。発言者名は from にだけ、そのまま書く。
- changes の項目は、発言で確定しているものだけ。1つもなければ空のオブジェクト {{}} にして、note だけ書く。
- 該当がなければ、updates も new も空の配列 [] にする。
- 完工・業者の入室や挨拶・日程調整のやりとりだけで施工の依頼がないものは、new に入れない。
- 「入室しました」「退室しました」だけの短い連絡は、別の処理（時刻の突き合わせ）で扱うので、updates に入れない。案件名つきの入室・退室（例: 髙橋邸 退室しました）も別処理なので入れない。

今日の日付: {today}

【施工中の案件の一覧】
{constructions}

【グループの発言（日時・グループ・発言者・本文）】
{messages}
"""

PII = [(re.compile(r"0\d{1,4}[-ー]?\d{1,4}[-ー]?\d{3,4}"), "（電話番号）"), (re.compile(r"〒?\d{3}-\d{4}"), "（郵便番号）")]


def scrub(t: str) -> str:
    for rx, rep in PII:
        t = rx.sub(rep, t)
    return t


def _notion(method: str, path: str, body=None):
    tok = os.environ["NOTION_TOKEN"]
    req = urllib.request.Request("https://api.notion.com/v1/" + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {tok}", "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _pl(p: dict, name: str) -> str:
    x = (p.get("properties") or {}).get(name) or {}
    t = x.get("type")
    v = x.get(t)
    if t in ("title", "rich_text"):
        return "".join(i.get("plain_text", "") for i in v or [])
    if t == "select":
        return (v or {}).get("name", "")
    if t == "date":
        return (v or {}).get("start") or ""
    if t == "multi_select":
        return "・".join(i.get("name", "") for i in v or [])
    return ""


def open_constructions() -> list[dict]:
    """未完工・中止ではない施工案件。"""
    out, cursor = [], None
    for _ in range(3):
        body = {"page_size": 100, "filter": {"and": [{"property": "進捗", "select": {"does_not_equal": "完工"}},
                                                       {"property": "進捗", "select": {"does_not_equal": "中止"}}]}}
        if cursor:
            body["start_cursor"] = cursor
        res = _notion("POST", f"data_sources/{CONSTRUCTION_DS}/query", body)
        for p in res.get("results", []):
            out.append({"id": p["id"], "name": _pl(p, "案件"), "shop": _pl(p, "施工店"), "progress": _pl(p, "進捗"),
                        "when": _pl(p, "施工日時")[:16], "ship": _pl(p, "機器発送状況"), "content": _pl(p, "施工内容"),
                        "city": _pl(p, "市区町村")})
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return [c for c in out if c["name"]]


def gemini_json(prompt: str):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY がありません")
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}}).encode()
    last = None
    models = [MODEL, MODEL, *FALLBACK_MODELS, MODEL]
    for attempt in range(len(models)):
        req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{models[attempt]}:generateContent?key={key}", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.loads(r.read())
            text = d["candidates"][0]["content"]["parts"][0]["text"]
            t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
            return json.loads(t)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (404, 429, 500, 503):
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise RuntimeError(f"Gemini が応答しませんでした: {last}")


def clean(prop: dict, consts: dict[str, dict], sources: set[str]) -> dict | None:
    """Geminiの提案を、使ってよい形に整える（一覧にない案件・許されない値は捨てる）。"""
    name = str(prop.get("customer") or "").strip()
    c = consts.get(name)
    if not c:
        return None
    ch = prop.get("changes") or {}
    changes = {}
    if ch.get("進捗") in PROGRESS and ch.get("進捗") != c["progress"]:
        changes["進捗"] = ch["進捗"]
    w = str(ch.get("施工日時") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00", w) and w[:16] != c["when"]:
        changes["施工日時"] = w
    if ch.get("機器発送状況") in SHIP and ch.get("機器発送状況") != c["ship"]:
        changes["機器発送状況"] = ch["機器発送状況"]
    ck = str(prop.get("cancel_kind") or "").strip()
    if ck in ("クーリングオフ", "審査落ち", "不明"):
        changes["進捗"] = "中止" if ck != "不明" else changes.get("進捗", "")
        if not changes["進捗"]:
            del changes["進捗"]
    note = scrub(str(prop.get("note") or ""))[:80]
    summary = scrub(str(prop.get("summary") or ""))[:60]
    if not (changes or note or ck in ("クーリングオフ", "審査落ち", "不明")):
        return None
    src = str(prop.get("source") or "").strip()
    out = {"cid": c["id"], "name": name, "shop": c["shop"], "src": src if src in sources else "", "summary": summary, "changes": changes, "note": note, "by": scrub(str(prop.get("from") or "")).strip()[:20]}
    if ck in ("クーリングオフ", "審査落ち", "不明"):
        out["cancel_kind"] = ck
        out["cancel_reason"] = scrub(str(prop.get("cancel_reason") or ""))[:60]
    dd = str(prop.get("done_date") or "")
    if changes.get("進捗") == "完工" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", dd):
        out["done_date"] = dd   # 完工日は、報告に書かれた日（処理した日ではなく）を使う
    return out


def group_label(gid: str, labels: dict[str, str]) -> str:
    """G.L／AZ。未登録のグループは「未登録…末尾4文字」（どのグループか見分けるため）。"""
    return labels.get(gid) or f"未登録…{gid[-4:]}"


UNMATCHED: list[dict] = []   # 案件が特定できなかった入室・退室の連絡（build_proposals のたびに作り直す。送る側が読む）
ENTRY_RE = re.compile(r"入室|退室")
JST = dt.timezone(dt.timedelta(hours=9))


def _stem(name: str) -> str:
    return re.split(r"[（(]", name)[0].replace("邸", "").strip()


def entry_exit_proposals(msgs: list[dict], consts_list: list[dict], labels: dict[str, str]) -> list[dict]:
    """施工側の「入室しました」「退室しました」を、案件に結びつけて提案にする（2026-11-27 今川さん指示）。
    入室→進捗「施工中」、退室→進捗「完工」（施工側の連絡のみ。今川さんの発言は対象外）。
    案件の決め方: ①案件名が本文にある ②返信先の本文に案件名がある ③同じ施工店の、その日の施工日時との時刻の突き合わせ。
    ③で1件に決まらないときは候補を全部出し（group_key が同じ）、1つ反映すると残りは見送りになる。"""
    UNMATCHED.clear()
    out: list[dict] = []
    stems = [(c, _stem(c["name"])) for c in consts_list]
    for m in msgs:
        text = (m.get("text") or "").replace("\n", " ")
        if not ENTRY_RE.search(text) or len(text) > 80 or "今川" in (m.get("name") or "") or not m.get("ts"):
            continue
        done = "退室" in text
        prog = "完工" if done else "施工中"
        when = dt.datetime.fromtimestamp(m["ts"] / 1000, JST)
        lab = group_label(m.get("group", ""), labels)
        base = {"src": lab, "by": scrub(m.get("name") or "")[:20], "at": when.strftime("%m/%d %H:%M"),
                "kind": "退室" if done else "入室", "done_date": when.date().isoformat()}
        def mk(c: dict, basis: str, gkey: str = "") -> dict:
            q = dict(base, cid=c["id"], name=c["name"], shop=c["shop"], basis=basis,
                     summary=f"{base['at']} {base['kind']}の連絡（{base['by']}）", changes={"進捗": prog}, note="")
            if gkey:
                q["group_key"] = gkey
            return q
        hit = [c for c, st in stems if len(st) >= 2 and st in text]
        basis = "案件名"
        if not hit and m.get("reply_to"):
            hit = [c for c, st in stems if len(st) >= 2 and st in m["reply_to"]]
            basis = "返信先"
        if len(hit) == 1:
            out.append(mk(hit[0], basis))
            continue
        # 時刻の突き合わせ（施工店が同じ・その日の予定・前後の時間内）
        cands = []
        for c in consts_list:
            if lab in ("G.L", "AZ") and c["shop"] != lab:
                continue
            if len(c["when"]) < 16 or c["when"][:10] != when.date().isoformat() or c["progress"] in ("完工", "中止"):
                continue
            sched = dt.datetime.fromisoformat(c["when"] + ":00+09:00")
            diff = (when - sched).total_seconds() / 60
            if (done and 0 <= diff <= 480) or (not done and -90 <= diff <= 150):
                cands.append((abs(diff), c))
        cands.sort(key=lambda x: x[0])
        if len(cands) == 1:
            out.append(mk(cands[0][1], "時刻突合"))
        elif cands:
            key = f"{m['ts']}"
            out += [mk(c, "候補", key) for _, c in cands]
        else:
            UNMATCHED.append(dict(base, text=text[:40]))
    return out


def build_proposals(msgs: list[dict], today: dt.date, labels: dict[str, str]) -> tuple[list[dict], int, list[dict]]:
    """発言（{group,name,text,ts}の配列）→ (提案の配列, 案件に関係しない発言の数の目安, 一覧にない案件の連絡の配列)"""
    consts_list = open_constructions()
    from collections import Counter
    dup = {n for n, k in Counter(c["name"] for c in consts_list).items() if k > 1}
    for c in consts_list:   # 同じ名前が複数あるときは「名前（市区町村）」で見分ける
        if c["name"] in dup:
            c["name"] = f"{c['name']}（{c['city'] or '市区町村未入力'}）"
    consts = {c["name"]: c for c in consts_list}
    jst = dt.timezone(dt.timedelta(hours=9))
    lines = []
    for m in msgs:
        ts = m.get("ts")
        when = dt.datetime.fromtimestamp(ts / 1000, jst).strftime("%m/%d %H:%M") if ts else ""
        rp = m.get("reply_to")
        tail = f"｜返信先：{rp}" if rp else ("｜返信先：記録なし" if m.get("qid") else "")
        lines.append(f"{when}｜{group_label(m.get('group', ''), labels)}｜{m.get('name') or '不明'}｜{scrub((m.get('text') or '').replace(chr(10), ' '))[:300]}{tail}")
    clist = "\n".join(f"・{c['name']}（施工店:{c['shop'] or '未定'}／進捗:{c['progress']}／施工日時:{c['when'] or '未定'}／機器発送:{c['ship'] or '未入力'}）"
                      for c in consts_list)
    raw = gemini_json(PROMPT.format(progress="、".join(PROGRESS), ship="、".join(SHIP), today=today.isoformat(), constructions=clist or "（なし）",
                                    messages="\n".join(lines)))
    obj = raw if isinstance(raw, dict) else {"updates": raw if isinstance(raw, list) else [], "new": []}
    sources = {group_label(m.get("group", ""), labels) for m in msgs}
    props, seen = [], set()
    for p in obj.get("updates") or []:
        q = clean(p, consts, sources)
        if q and q["name"] not in seen:
            seen.add(q["name"])
            props.append(q)
    ee = entry_exit_proposals(msgs, consts_list, labels)
    by_cid = {q["cid"]: q for q in props}
    for e in ee:
        old = by_cid.get(e["cid"])
        if old and e.get("basis") != "候補":
            old["changes"]["進捗"] = e["changes"]["進捗"]
            old.update({k: e[k] for k in ("basis", "kind", "at", "done_date")})
        else:
            props.append(e)
    new = []
    for n in obj.get("new") or []:
        name = scrub(str(n.get("customer") or "")).strip()[:30]
        summ = scrub(str(n.get("summary") or "")).strip()[:70]
        if not name or name in consts:
            continue
        src = str(n.get("source") or "").strip()
        new.append({"name": name, "src": src if src in sources else "", "summary": summ, "by": scrub(str(n.get("from") or "")).strip()[:20]})
    return props, max(0, len(msgs) - len(props)), new
