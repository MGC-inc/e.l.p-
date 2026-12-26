#!/usr/bin/env python3
"""施工部（大谷さんのBot）への「今週の新規依頼＋直近のクーリングオフ」の共有文を作って送る（2026-12-21 今川さん指示）。

  python3 scripts/construction_share.py 内容.json --prepare     # 新規依頼ぶんの施工案件をNotion「施工案件一覧」に作る（無ければ。進捗＝日程調整中）→ JSONにページIDを書き戻す
  python3 scripts/construction_share.py 内容.json --test        # 文面を今川さんだけに送る（テスト）
  python3 scripts/construction_share.py 内容.json --send --confirm   # 施工担当（role=construction）へ送り、返信待ち（share_list）を記録する

内容.json: {"week": "12/19〜12/20", "new": [{"n":1,"name":"水谷邸","region":"東海","city":"あま市","pref":"愛知県","closer":"宮腰 幹人","closer_short":"宮腰",
  "appointer":"自アポ","req":"12/19","hope":"12/27(日) 10:00〜","contents":["バブル"],"content_text":"バブルのみ","notes":"…","deal_page":"<商談案件のページID>"}],
  "cancel": [{"name":"山下邸","region":"関西","pref":"兵庫県","city":"西宮市","closer":"柚木","appointer":"","contract":"12/16","co":"12/19","plan":"…","items":"浄水器＋バブル"}]}
お客様の年齢・家族構成・住所・電話番号は文面に入れない（市区町村まで）。地図リンクは、住所が正確に分かる案件だけ（今は住所を持っていないので付けない）。
施工担当は、AZに振る案件を番号か案件名で返信する → line-webhook/api/webhook.py の handle_share_reply が解析し、Notionの施工店を設定して今川さんに知らせる。
"""
import argparse
import json
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import construction_digest as CD  # noqa: E402
from monthly_budget_floor import notion  # noqa: E402

V = "2025-09-03"
CONSTRUCTION_DS = "387d697b-920f-4baf-8e68-a20e5ac69d00"
NUM = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫"


def build_texts(spec: dict) -> list[str]:
    new, cancel = spec.get("new") or [], spec.get("cancel") or []
    out = []
    if new:
        t = [f"【施工部への共有①】今週の新規依頼（{spec.get('week', '')}の契約）{len(new)}件", "※工事日は「希望」です。確定は各担当から連絡します。", "━━━━━━━━━━"]
        for c in new:
            t.append(f"{NUM[c['n'] - 1]} {c['name']}【{c['region']}】{c.get('pref', '')}{c['city']}")
            t.append(f"・担当：{c['closer_short']}" + (f"（{c['appointer']}）" if c.get("appointer") else "") + f"／依頼日 {c['req']}")
            t.append(f"・希望：{c['hope']}")
            t.append(f"・内容：{c['content_text']}")
            if c.get("notes"):
                t.append(f"・注意：{c['notes']}")
            if c.get("map"):
                t.append(f"・地図：{c['map']}")
            t.append("")
        t += ["━━━━━━━━━━", "【AZに振る案件】", "AZに振る案件を、番号か案件名でこのトークに返信してください。", "例）「②⑤ AZ」「水谷邸と原田邸はAZ」", "※返信がない案件は、いまのままです。"]
        out.append("\n".join(t))
    if cancel:
        t = [f"【施工部への共有②】直近のクーリングオフ（施工は取り消し）{len(cancel)}件", "※下の日程で工事を予定していた案件です。工事の押さえがあれば、解除をお願いします。", "━━━━━━━━━━"]
        for c in cancel:
            t.append(f"■ {c['name']}【{c['region']}】{c.get('pref', '')}{c['city']}")
            t.append(f"・担当：{c['closer']}" + (f"（アポ：{c['appointer']}）" if c.get("appointer") else ""))
            t.append(f"・契約：{c['contract']} → クーリングオフ：{c['co']}")
            t.append(f"・施工予定だった日時：{c['plan']}")
            t.append(f"・商材：{c['items']}")
            if c.get("map"):
                t.append(f"・地図：{c['map']}")
            t.append("")
        out.append("\n".join(t).rstrip())
    if spec.get("intro") and out:
        out[0] = spec["intro"] + "\n\n" + out[0]
    return out


def prepare(spec: dict) -> None:
    for c in spec.get("new") or []:
        if c.get("page"):
            continue
        ex = notion("POST", f"/data_sources/{CONSTRUCTION_DS}/query", {"page_size": 5, "filter": {"property": "案件", "title": {"equals": c["name"]}}}, V)["results"]
        ex = [p for p in ex if (p["properties"].get("進捗") or {}).get("select", {}) and p["properties"]["進捗"]["select"]["name"] not in ("完工", "中止")]
        if ex:
            c["page"] = ex[0]["id"]
            print("既存:", c["name"])
            continue
        props = {"案件": {"title": [{"text": {"content": c["name"]}}]}, "進捗": {"select": {"name": "日程調整中"}},
                 "営業担当": {"select": {"name": c["closer"]}}, "地域": {"select": {"name": c["region"]}},
                 "市区町村": {"rich_text": [{"text": {"content": c["city"]}}]}, "希望日時": {"rich_text": [{"text": {"content": c["hope"]}}]},
                 "施工内容": {"multi_select": [{"name": x} for x in c.get("contents") or []]}}
        if c.get("notes"):
            props["次の確認"] = {"rich_text": [{"text": {"content": f"[{c['req']} 施工部共有] {c['notes']}"[:1900]}}]}
        if c.get("deal_page"):
            props["商談案件"] = {"relation": [{"id": c["deal_page"]}]}
        r = notion("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": CONSTRUCTION_DS}, "properties": props}, V)
        c["page"] = r["id"]
        print("作成:", c["name"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args()
    CD.load_env()
    spec = json.load(open(a.spec, encoding="utf-8"))
    if a.prepare:
        prepare(spec)
        json.dump(spec, open(a.spec, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    texts = build_texts(spec)
    if a.test:
        adm = CD.sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(CD.ADMIN_NAME)}&select=line_user_id")
        print("今川さんへテスト送信:", CD.line_push(adm[0]["line_user_id"], [{"type": "text", "text": "【テスト送信】施工部（大谷さん）へ送る予定の文面です。今川さんだけに送っています。"}] + [{"type": "text", "text": t[:4900]} for t in texts]))
    if a.send:
        if not a.confirm:
            sys.exit("--confirm が無いので送りません")
        staff = CD.sb("GET", "closer_line_users?role=eq.construction&select=line_user_id,closer_name") or []
        if not staff:
            sys.exit("施工担当がBotに登録されていません")
        adm = CD.sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(CD.ADMIN_NAME)}&select=line_user_id")[0]["line_user_id"]
        items = [{"n": c["n"], "name": c["name"], "page": c.get("page")} for c in spec.get("new") or []]
        for st in staff:
            print(st.get("closer_name"), CD.line_push(st["line_user_id"], [{"type": "text", "text": t[:4900]} for t in texts]))
            CD.sb("POST", "deal_recordings", {"line_user_id": st["line_user_id"], "storage_path": "share_list", "status": "share_active",
                                              "customer_name": json.dumps({"items": items, "sent_by": adm}, ensure_ascii=False)})


if __name__ == "__main__":
    main()
