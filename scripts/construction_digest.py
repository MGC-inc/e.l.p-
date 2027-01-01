#!/usr/bin/env python3
"""施工案件の更新を、1日分まとめて夜に今川さんへ確認する（施工担当へは、承認されたときだけ送る）。

  python3 scripts/construction_digest.py --group-only  # 施工グループの要点だけ（稼働日の毎晩20:30のRoutine。発言がない日は何も送らない）
  python3 scripts/construction_digest.py --dry-run     # まとめの文面だけ見る（誰にも送らない）
  python3 scripts/construction_digest.py               # 今川さんに「送る／見送り」の確認を送る

流れ（2026-11-10 今川さん指示）:
  1. 営業マンが契約後確認のボタンを押すと、line-webhook/api/webhook.py が更新を deal_recordings
     （storage_path＝construction_event, status＝event_pending）にためる。この時点では誰にも送らない
  2. このスクリプトが、ためた更新を1つのまとめにして、今川さんに確認のLINE（［施工担当へ送る］［見送り］）を送る
  3. 今川さんが［施工担当へ送る］を押したときだけ、bot が施工担当（role＝construction）の個別LINEへ、
     同じ内容を送る（3名とも同じ内容）。LINEグループへは送らない。［見送り］なら送らない

まとめの内容は、お客様名・営業担当・施工店・工事日・更新の種類だけ（住所・電話番号は載せない）。
同じ案件の更新が複数あるときは、いちばん新しいものだけ載せる。

環境変数: ELP_SUPABASE_URL, ELP_SUPABASE_SERVICE_ROLE_KEY, DEAL_LINE_CHANNEL_ACCESS_TOKEN
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from monthly_budget_floor import load_env  # noqa: E402

JST = ZoneInfo("Asia/Tokyo")
ADMIN_NAME = "今川"
SECTIONS = [("確定", "✅ 確定（契約後の確認が済んだ案件）"), ("中止", "⛔ 中止（クーリングオフ・審査落ち）"),
            ("延期", "📅 延期（新しい工事日が決まった）"), ("調整中", "⏳ 延期・お客様と調整中")]


def sb(method: str, path: str, data=None):
    base, key = os.environ["ELP_SUPABASE_URL"].rstrip("/"), os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(f"{base}/rest/v1/{path}", method=method,
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={"apikey": key, "Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json", "Prefer": "return=representation"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def line_push(to: str, messages: list) -> int | str:
    req = urllib.request.Request(
        "https://api.line.me/v2/bot/message/push", method="POST",
        data=json.dumps({"to": to, "messages": messages}).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return f"ERROR {e.code} {e.read().decode()[:200]}"


def line_of(e: dict) -> str:
    kind = e["kind"]
    work = e.get("work") or "工事日未定"
    shop = f"｜{e['shop']}" if e.get("shop") else ""
    head = f"・{e['name']}｜営業：{e['closer']}{shop}"
    if kind == "確定":
        return f"{head}｜工事日：{work}"
    if kind == "中止":
        return f"{head}｜元の工事日：{work}｜理由：{e.get('detail') or '契約取り消し'}"
    if kind == "延期":
        return f"{head}｜新しい工事日：{e.get('detail') or '未定'}"
    return f"{head}｜元の工事日：{work}｜日程は調整中"


def build_text(events: list[dict], today: dt.date) -> str:
    lines = [f"【施工案件の更新まとめ {today.month}/{today.day}】", "営業マンから、契約後の確認で次の報告がありました。"]
    for kind, title in SECTIONS:
        items = [e for e in events if e["kind"] == kind]
        if items:
            lines += ["", title] + [line_of(e) for e in items]
    lines += ["", "工事日の調整・確定は、botを通して進めます。"]
    return "\n".join(lines)


RETENTION_DAYS = 45   # グループの発言の保存期間（今川さん了承 2026-11-21。30〜60日の中間）
MAX_BUTTONS = 13


def purge_old() -> None:
    """保存期間を過ぎた、グループの発言・反映の提案を消す。"""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=RETENTION_DAYS)).isoformat()
    for sp in ("group_message", "group_proposal"):
        try:
            sb("DELETE", f"deal_recordings?storage_path=eq.{sp}&received_at=lt.{urllib.parse.quote(cutoff)}")
        except Exception as e:  # noqa: BLE001
            print(f"古い記録の削除に失敗（{sp}）: {e}")


def _propose_text(q: dict) -> str:
    bits = []
    ch = q.get("changes") or {}
    if ch.get("進捗"):
        bits.append(f"進捗→{ch['進捗']}")
    if ch.get("施工日時"):
        d = dt.datetime.fromisoformat(ch["施工日時"])
        bits.append(f"施工日時→{d.month}/{d.day} {d:%H:%M}")
    if ch.get("機器発送状況"):
        bits.append(f"機器発送→{ch['機器発送状況']}")
    if q.get("note"):
        bits.append("次の確認に追記")
    return "／".join(bits)


def _entry_cards(cards: list[tuple[dict, object]]) -> list[dict]:
    """入室・退室の提案を、1通のカルーセル（1通に最大12枚）にする。ボタンは［反映する］［違う］。"""
    bubbles = []
    for q, i in cards:
        done = q.get("kind") == "退室"
        color = "#2E7D32" if done else "#1565C0"
        basis = {"案件名": "案件名あり", "返信先": "返信先の案件", "時刻突合": "時刻の突き合わせ", "候補": "候補（時刻が近い順）"}.get(q.get("basis"), "")
        body = [{"type": "text", "text": q["name"], "weight": "bold", "size": "lg", "wrap": True},
                {"type": "text", "text": f"{q.get('at', '')} {q.get('kind', '')}の連絡", "size": "sm", "wrap": True, "margin": "sm"},
                {"type": "text", "text": f"連絡した人：{q.get('by') or '不明'}／{q.get('src') or ''}", "size": "xs", "color": "#666666", "wrap": True},
                {"type": "text", "text": f"根拠：{basis}", "size": "xs", "color": "#666666", "wrap": True}]
        if q.get("basis") == "候補":
            body.append({"type": "text", "text": "※ どれか1つを反映すると、他の候補は見送りになります", "size": "xs", "color": "#B26A00", "wrap": True, "margin": "sm"})
        bubbles.append({"type": "bubble", "size": "kilo",
                        "header": {"type": "box", "layout": "vertical", "backgroundColor": color, "paddingAll": "10px",
                                   "contents": [{"type": "text", "text": ("退室 → 完工" if done else "入室 → 施工中"), "color": "#FFFFFF", "weight": "bold", "size": "sm"}]},
                        "body": {"type": "box", "layout": "vertical", "spacing": "xs", "contents": body},
                        "footer": {"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
                            {"type": "button", "style": "primary", "height": "sm", "color": color,
                             "action": {"type": "message", "label": "反映する", "text": f"施工反映 {i}"}},
                            {"type": "button", "style": "secondary", "height": "sm",
                             "action": {"type": "message", "label": "違う", "text": f"施工見送り {i}"}}]}})
    msgs = []
    for k in range(0, len(bubbles), 12):
        msgs.append({"type": "flex", "altText": "🏗 施工グループの入室・退室の確認カード", "contents": {"type": "carousel", "contents": bubbles[k:k + 12]}})
    return msgs


PROGRESS = ["日程調整中", "施工予定", "施工中", "延期・再調整", "完工", "中止"]
SHIP = ["発送先確認中", "発送準備中", "一部発送", "発送済み", "到着確認済み", "要確認", "対象外"]


def auto_apply(q: dict, today: dt.date) -> str:
    """施工グループの発言から作った提案を、確認なしでNotionの施工案件一覧に反映する（今川さん指示 2026-12-11:
    「LINEのグループが正なので、毎日動きがあった日は更新してNotionにも反映して」）。webhook.py の apply_group_proposal と同じ中身。
    すでに完工・中止の案件は変えない。戻り値は結果の一文。"""
    from monthly_budget_floor import notion
    V = "2025-09-03"
    cid, name = q["cid"], q.get("name", "")
    page = notion("GET", f"/pages/{cid}", None, V)
    def txt(k):
        pr = (page["properties"].get(k) or {})
        t = pr.get("type")
        if t in ("rich_text", "title"):
            return "".join(x.get("plain_text", "") for x in pr[t])
        if t == "select":
            return (pr[t] or {}).get("name", "")
        return ""
    if txt("進捗") in ("完工", "中止"):
        return f"{name}：すでに「{txt('進捗')}」のため変更なし"
    ch = q.get("changes") or {}
    props, done = {}, []
    ck = q.get("cancel_kind") or ""
    if ck == "不明":   # 種別が読めないキャンセルは自動で変えず、今川さんに確認する（要確認として戻す）
        raise RuntimeError(f"キャンセル連絡の種別（クーリングオフ／審査落ち）が不明: {name} 理由={q.get('cancel_reason') or '記載なし'}")
    if ck in ("クーリングオフ", "審査落ち"):
        ch = dict(ch); ch["進捗"] = "中止"
    if ch.get("進捗") in PROGRESS:
        props["進捗"] = {"select": {"name": ch["進捗"]}}
        done.append(f"進捗→{ch['進捗']}")
    import re
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00", str(ch.get("施工日時") or "")):
        props["施工日時"] = {"date": {"start": ch["施工日時"]}}
        done.append(f"施工日時→{ch['施工日時'][5:16].replace('T', ' ')}")
    if ch.get("進捗") == "完工":   # 経理への完工連絡のために、完工した日時（施工側の退室の連絡の時刻）を残す（2026-12-25 今川さん指示）
        dd = str(q.get("done_date") or today.isoformat())
        mt = re.search(r"(\d{1,2}):(\d{2})$", str(q.get("at") or ""))
        props["完工日時"] = {"date": {"start": f"{dd}T{int(mt.group(1)):02d}:{mt.group(2)}:00+09:00" if mt else dd}}
        done.append("完工日時を記録")
    if ch.get("機器発送状況") in SHIP:
        props["機器発送状況"] = {"select": {"name": ch["機器発送状況"]}}
        done.append(f"機器発送→{ch['機器発送状況']}")
    note = (q.get("note") or "").strip()
    if note:
        old = txt("次の確認")
        props["次の確認"] = {"rich_text": [{"type": "text", "text": {"content": ((old + "\n") if old else "") + f"[{today.month}/{today.day} グループ] {note}"}}]}
        done.append("次の確認に追記")
    if not props:
        return f"{name}：反映する項目なし"
    notion("PATCH", f"/pages/{cid}", {"properties": props}, V)
    if ch.get("進捗") == "完工":   # 紐づく商談案件にも完工日を入れる
        try:
            deal = [x["id"] for x in ((page.get("properties") or {}).get("商談案件") or {}).get("relation") or []]
            if deal:
                d = str(q.get("done_date") or today.isoformat())
                notion("PATCH", f"/pages/{deal[0]}", {"properties": {"完工日": {"date": {"start": d}}, "完工確認済み": {"checkbox": True}}}, V)
                done.append(f"商談案件の完工日→{d}")
        except Exception as e:  # noqa: BLE001
            done.append(f"商談案件の完工日は未反映（要確認: {e}）")
    if ck in ("クーリングオフ", "審査落ち"):
        res_c = cancel_deal(page, name, ck, q.get("cancel_reason") or "", today)
        done.append(res_c)
        if not res_c.startswith("商談の結果は反映済み"):   # 経理へも知らせる（初めて反映したときだけ）
            try:
                import accounting_notify as AN
                AN.notify_cancel(name, ck, q.get("cancel_reason") or "", q.get("by") or "")
                done.append("経理へ連絡")
            except Exception as e:  # noqa: BLE001
                done.append(f"経理への連絡は未実施（{e}）")
    return f"{name}：" + "／".join(done)


def alert_confirm(uid: str, e: Exception) -> None:
    """中止・キャンセルの自動反映ができなかった案件（種別不明・商談が契約でない等）を、今川さんだけに知らせる。"""
    if uid and ("キャンセル連絡" in str(e) or "要確認" in str(e)):
        line_push(uid, [{"type": "text", "text": f"⚠ 施工グループの中止連絡で確認が必要です。\n{str(e)[:200]}\n商談報告グループの報告と合わせて、このチャットで教えてください。"}])


def cancel_deal(page: dict, name: str, ck: str, reason: str, today: dt.date) -> str:
    """施工グループの中止連絡を、紐づく商談案件の結果（クーリングオフ／審査落ち）に反映する。契約のものだけ変える（2026-12-18 今川さん指示）。
    実績DBのキャンセル金額は perf_from_deals で商談日の行に入れ直す。"""
    from monthly_budget_floor import notion
    V = "2025-09-03"
    rel = [x["id"] for x in ((page.get("properties") or {}).get("商談案件") or {}).get("relation") or []]
    if not rel:
        raise RuntimeError(f"{name}: 紐づく商談案件がなく結果を変えられません（要確認）")
    deal = notion("GET", f"/pages/{rel[0]}", None, V)
    pr = deal["properties"]
    old = ((pr.get("結果") or {}).get("select") or {}).get("name", "")
    if old == ck:
        return "商談の結果は反映済み"
    if old != "契約":
        raise RuntimeError(f"{name}: 商談の結果が「{old or '空'}」で契約ではないため自動変更しません（要確認）")
    hist = "".join(x.get("plain_text", "") for x in (pr.get("結果履歴") or {}).get("rich_text", []))
    line = f"{today.isoformat()} 契約→{ck}" + (f"（{reason}）" if reason else "") + "（施工グループの連絡）"
    notion("PATCH", f"/pages/{rel[0]}", {"properties": {
        "結果": {"select": {"name": ck}},
        "結果履歴": {"rich_text": [{"type": "text", "text": {"content": ((hist + "\n") if hist else "") + line}}]}}}, V)
    try:
        import subprocess, sys as _s
        subprocess.run([_s.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "perf_from_deals.py"),
                        "--from", (today - dt.timedelta(days=45)).isoformat()], check=False, timeout=300)
    except Exception as e:  # noqa: BLE001
        return f"商談の結果→{ck}（実績DBへの反映は未実施: {e}）"
    return f"商談の結果 契約→{ck}・実績DB反映"


def group_summary(today: dt.date, dry: bool) -> None:
    """施工案件グループの発言を、案件ごとの要点にして、今川さんだけに知らせる（施工担当へは送らない）。
    発言の全文は送らない（保存期間内はSupabaseに残る）。Notionへの反映は、確認なしで自動で行う（2026-12-11 今川さん指示。候補が複数のものだけ［反映］を押したとき）。
    グループがG.LかAZかは、今川さんが「グループ登録 xxxx G.L」と教える（未登録のグループは末尾4文字で見分ける）。"""
    if not dry:
        purge_old()
    rows = sb("GET", "deal_recordings?storage_path=eq.group_message&status=eq.group_pending"
                     "&order=received_at.asc&select=id,customer_name") or []
    if not rows:
        return
    labels = {r["line_user_id"]: json.loads(r["customer_name"]).get("shop", "")
              for r in (sb("GET", "deal_recordings?storage_path=eq.group_label&select=line_user_id,customer_name") or [])}
    msgs = [json.loads(r["customer_name"]) for r in rows]
    # アポ報告・商談報告のグループの発言は、施工の要点には混ぜない（scripts/report_digest.py が扱う）
    keep = [i for i, m in enumerate(msgs) if labels.get(m.get("group", "")) not in ("アポ報告", "商談報告")]
    rows, msgs = [rows[i] for i in keep], [msgs[i] for i in keep]
    if not rows:
        return
    # 返信（引用）の元の発言を探す（保存期間内の過去の発言も含む）。画像・動画は記録していないので「記録なし」になる
    if any(m.get("qid") for m in msgs):
        past = {}
        for r in sb("GET", "deal_recordings?storage_path=eq.group_message&select=customer_name&limit=5000") or []:
            d = json.loads(r["customer_name"])
            if d.get("mid"):
                past[str(d["mid"])] = d
        for m in msgs:
            o = past.get(str(m.get("qid") or ""))
            if o:
                m["reply_to"] = f"{o.get('name') or '不明'}「{(o.get('text') or '').replace(chr(10), ' ')[:120]}」"
    by_group: dict[str, int] = {}
    for m in msgs:
        by_group[m.get("group", "")] = by_group.get(m.get("group", ""), 0) + 1
    import group_extract as GE
    try:
        props, other, newitems = GE.build_proposals(msgs, today, labels)
    except Exception as e:  # noqa: BLE001  失敗したら、発言は消さずに残して、次の実行でやり直す
        print(f"要点の作成に失敗しました（発言は残してあります。次の実行でやり直します）: {e}")
        if not dry:   # 黙って止まると、完工連絡などが何日も反映されないままになる（2026-12-16 井木邸）ので、今川さんにも知らせる
            try:
                adm = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
                if adm:
                    line_push(adm[0]["line_user_id"], [{"type": "text", "text": (
                        f"⚠ 施工グループの反映に失敗しました（発言{len(msgs)}件）。発言は残してあるので、次の実行でやり直します。\n原因: {str(e)[:150]}")}])
            except Exception as e2:  # noqa: BLE001
                print(f"失敗の通知にも失敗: {e2}")
        return
    admin = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
    admin_uid = admin[0]["line_user_id"] if admin else ""
    ids: list = []
    for q in props:
        if dry or not admin_uid:
            ids.append("?")
            continue
        made = sb("POST", "deal_recordings", {"line_user_id": admin_uid, "storage_path": "group_proposal", "status": "proposal_pending",
                                              "customer_name": json.dumps(q, ensure_ascii=False)})
        ids.append((made[0] if isinstance(made, list) else made)["id"])
    cards = [(q, i) for q, i in zip(props, ids) if q.get("basis")]
    props_ids = [(q, i) for q, i in zip(props, ids) if not q.get("basis")]
    props = [q for q, _ in props_ids]
    ids = [i for _, i in props_ids]
    # 確認なしでNotionに反映する（時刻の突き合わせで候補が複数のものだけは、確認カードのまま残す）
    auto_done: list[str] = []
    if not dry and admin_uid:
        keep_cards = []
        for q, i in cards:
            if q.get("group_key"):
                keep_cards.append((q, i)); continue
            try:
                auto_done.append(auto_apply(q, today)); sb("PATCH", f"deal_recordings?id=eq.{i}", {"status": "proposal_applied"})
            except Exception as e:  # noqa: BLE001
                print(f"自動反映に失敗（確認カードに残します）: {q.get('name')} {e}"); keep_cards.append((q, i)); alert_confirm(admin_uid, e)
        cards = keep_cards
        keep = []
        for q, i in props_ids:
            try:
                auto_done.append(auto_apply(q, today)); sb("PATCH", f"deal_recordings?id=eq.{i}", {"status": "proposal_applied"})
            except Exception as e:  # noqa: BLE001
                print(f"自動反映に失敗（確認に残します）: {q.get('name')} {e}"); keep.append((q, i)); alert_confirm(admin_uid, e)
        props_ids = keep
        props = [q for q, _ in props_ids]
        ids = [i for _, i in props_ids]
    unlabeled = []
    counts: dict[str, int] = {}
    for gid, n in by_group.items():
        lab = GE.group_label(gid, labels)
        counts[lab] = counts.get(lab, 0) + n
        if not labels.get(gid):
            unlabeled.append(gid[-4:])
    # グループごとに「【G.L施工連絡】」「【AZ施工連絡】」の見出しをつけて、どの業者からの連絡か分かるようにする（今川さん指示 2026-11-21）
    def title(lab: str) -> str:
        if lab in ("G.L", "AZ"):
            return f"【{lab} 施工連絡】"
        return f"【未登録グループ（…{lab[-4:]}） 施工連絡】"
    order = sorted(counts, key=lambda l: (0 if l == "G.L" else 1 if l == "AZ" else 2, l))
    lines = [f"{today.month}/{today.day} 分（botは読むだけです）"]
    for lab in order:
        mine = [(q, i) for q, i in zip(props, ids) if (q.get("src") or "") == lab]
        newmine = [n for n in newitems if (n.get("src") or "") == lab]
        lines += ["", title(lab)]
        if not mine and not newmine:
            if any((q.get("src") or "") == lab for q, _ in cards):
                lines.append("入室・退室の連絡があります（下のカードで確認）")
            else:
                lines.append(f"案件に当てはまる発言はありませんでした（発言{counts[lab]}件）")
            continue
        for k, (q, i) in enumerate(mine, 1):
            lines += ["", f"{k}. {q['name']}：{q.get('summary') or q.get('note') or ''}"]
            if q.get("by"):
                lines.append(f"　連絡した人：{q['by']}")
            pt = _propose_text(q)
            if pt:
                lines.append(f"　反映案：{pt}（No.{i}）")
        if newmine:
            lines += ["", "▼新規の施工依頼"]
            for n in newmine:
                lines += ["", f"・{n['name']}：{n['summary']}"]
                if n.get("by"):
                    lines.append(f"　投げた人：{n['by']}")
        rest = counts[lab] - len(mine) - len(newmine)
        if rest > 0:
            lines.append(f"（案件に関係しない発言 {rest}件は記録のみ）")
    if GE.UNMATCHED:
        lines += ["", "▼案件が特定できない入室・退室"]
        for u in GE.UNMATCHED:
            lines.append(f"・{u['at']} {u['kind']}（{u['by']}／{u['src'] or '未登録グループ'}）：該当する予定の案件が見つかりません")
    if cards:
        lines += ["", f"入室・退室の確認カードを{len(cards)}枚、下に送ります。"]
    stray = [(q, i) for q, i in zip(props, ids) if (q.get("src") or "") not in counts]
    if stray:
        lines += ["", "【施工連絡】"]
        for k, (q, i) in enumerate(stray, 1):
            lines += ["", f"{k}. {q['name']}：{q.get('summary') or q.get('note') or ''}"]
            pt = _propose_text(q)
            if pt:
                lines.append(f"　反映案：{pt}（No.{i}）")
    if auto_done:
        lines += ["", "【Notionに自動で反映しました】"] + [f"・{x}" for x in auto_done]
    if props:
        lines += ["", "押すまでNotionは変わりません。反映してよいものを選んでください。"]
    if unlabeled:
        lines += ["", "※ 未登録のグループは、下のボタンでG.LかAZかを教えてください。"]
    text = "\n".join(lines)[:4800]
    if dry:
        print(text)
        for q, _ in cards:
            print(f"[カード] {q['name']}：{q.get('at')} {q.get('kind')} → {q['changes'].get('進捗')}（根拠：{q.get('basis')}／{q.get('by')}）")
        print(f"\n（発言{len(msgs)}件／提案{len(props) + len(cards)}件。--dry-run のため送っていません）")
        return
    if not admin_uid:
        return
    items = [{"type": "action", "action": {"type": "message", "label": f"…{c} は{shop}", "text": f"グループ登録 {c} {shop}"}}
             for c in unlabeled[:3] for shop in ("G.L", "AZ")]
    room = MAX_BUTTONS - len(items) - (2 if props else 0)
    for q, i in list(zip(props, ids))[:max(0, room)]:
        items.append({"type": "action", "action": {"type": "message", "label": f"反映 {q['name']}"[:20], "text": f"施工反映 {i}"}})
    if props:
        items += [{"type": "action", "action": {"type": "message", "label": "すべて反映", "text": "施工反映 all"}},
                  {"type": "action", "action": {"type": "message", "label": "すべて見送り", "text": "施工見送り all"}}]
    msg = {"type": "text", "text": text}
    if items:
        msg["quickReply"] = {"items": items}
    card_msgs = _entry_cards(cards)
    res = line_push(admin_uid, [msg] + card_msgs[:4])   # 1回の送信は5通まで。カードは12枚で1通
    print("グループの要点を今川さんへ送りました:", res)
    if res == 200:
        sb("PATCH", f"deal_recordings?id=in.({','.join(str(r['id']) for r in rows)})", {"status": "group_digested"})


def is_workday(d: dt.date) -> bool:
    """水〜日と、祝日の月火（scripts/daily_mission.py と同じ）。"""
    if d.weekday() >= 2:
        return True
    try:
        import jpholiday
        return bool(jpholiday.is_holiday(d))
    except Exception:  # noqa: BLE001
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--group-only", action="store_true",
                    help="施工グループの要点だけを送る（稼働日の毎晩20:30。発言がない日は何も送らない）")
    args = ap.parse_args()
    if args.group_only:
        load_env()
        today = dt.datetime.now(JST).date()
        if not is_workday(today):
            print(f"{today} は定休日（月火で祝日でない）なので送りません。発言は次の稼働日にまとめます。")
            return
        group_summary(today, args.dry_run)
        return
    if not args.dry_run:
        from quiet_hours import in_quiet_hours
        if in_quiet_hours():   # 質問・確認は0:00にまとめて送る（0:30〜6:00は送らない。今川さん指示 2026-11-13）
            print("0:30〜6:00は送らない設定のため、今回は送信を見送ります（次の0:00に送ります）。")
            return
    load_env()
    from quiet_hours import business_date
    today = business_date()   # 0:00に動くときは、いま終わった日を「その日」にする

    rows = sb("GET", "deal_recordings?storage_path=eq.construction_event&status=eq.event_pending"
                     "&order=received_at.asc&select=id,customer_name") or []
    if not rows:
        print("施工側へ伝える更新はありません。")
        return
    latest: dict[str, dict] = {}   # 同じ案件は新しい更新だけ載せる
    for r in rows:
        e = json.loads(r["customer_name"])
        e["_id"] = r["id"]
        latest[e["deal"]] = e
    events = list(latest.values())
    text = build_text(events, today)
    if args.dry_run:
        print(text)
        print(f"\n（更新{len(rows)}件／案件{len(events)}件。--dry-run のため送っていません）")
        return

    admin = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
    if not admin:
        sys.exit("今川さんのLINE user IDが見つかりません。")
    all_ids = [r["id"] for r in rows]
    digest = sb("POST", "deal_recordings", {"line_user_id": admin[0]["line_user_id"], "storage_path": "construction_digest",
                                           "status": "awaiting_approval",
                                           "customer_name": json.dumps({"text": text, "events": all_ids}, ensure_ascii=False)})[0]
    sb("PATCH", f"deal_recordings?id=in.({','.join(str(i) for i in all_ids)})", {"status": "event_digested"})
    msg = [{"type": "text", "text": "🏗 施工担当への連絡まとめです。内容を確認して、送ってよければ［施工担当へ送る］を押してください。"
                                    "（押すまでは誰にも送りません）"},
           {"type": "text", "text": text, "quickReply": {"items": [
               {"type": "action", "action": {"type": "message", "label": "施工担当へ送る", "text": f"施工連絡 承認 {digest['id']}"}},
               {"type": "action", "action": {"type": "message", "label": "見送り", "text": f"施工連絡 見送り {digest['id']}"}}]}}]
    res = line_push(admin[0]["line_user_id"], msg)
    print("今川さんへ確認を送りました:", res, f"（案件{len(events)}件）")


if __name__ == "__main__":
    main()
