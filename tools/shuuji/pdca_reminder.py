"""使い方: python pdca_reminder.py --stage 1|2|report [--dry-run]

今週の宣言（週次PDCA）をBOTに送っていない人へ、催促LINEを送る（商談分析運用.md 8章参照）。

■ 誰に送るか（判定はNotionの記録が正）
  Supabase closer_line_users.pdca_pending_week が立っている（配信済みで未返信の）人のうち、
  📝週次PDCA記録DBに「その週の宣言（アクションプラン）が入った行」が無い人。
  ・LINEで送った場合も、MTの議事録から反映した場合（pdca_apply.py）も、Notionに行ができるので同じ扱い
  ・pdca_pending_weekは再配信などで立ち直ることがあり、それだけで判定すると提出済みの人にも送ってしまう。
    Notionに記録がある人は、印（pdca_pending_week）も外す
  ・今川さん（管理者本人）と、週次の対象外の人（藤江）には送らない

■ いつ送るか（workflows/weekly-pdca-reminder.yml。送信は平日の日中だけ。月火は定休なので送らない）
  --stage 1       水 14:30 JST  MTのあと（BOT送信の締切11:15と、議事録の反映11:50のあと）。やさしく「届いていません」
  --stage 2       木 09:00 JST  木曜は「アポ中心」の日。今日の動きを決めるために、今日18時までに送ってもらう
  --stage report  木 18:00 JST  まだ出していない人を、代理店ごとに今川さんだけに知らせる（本人には送らない）
  --stage guide   手動（今川さんの指示のとき）。宣言の決め方が分からない人向けに、本人のKPIページ（先週分・直近4週の推移）の
                  リンクを付けて「先週の数字を見る→もったいない所を1つ選ぶ→今週やることを決める」を順に案内する
  催促には、本人ごとに「何が登録済みで何がまだか」の一覧を付ける（途中まで進めた人は、済んでいる所は飛ばして続きから）
  催促は本人あてに最大2回まで。それでも出ない人は、リーダー／今川さんが声をかける（マニュアル/週次MT.md）

環境変数: DEAL_LINE_CHANNEL_ACCESS_TOKEN, ELP_SUPABASE_URL, ELP_SUPABASE_SERVICE_ROLE_KEY, NOTION_TOKEN,
IMAGAWA_LINE_USER_ID（reportの送り先）, DEAL_LINE_CHANNEL_SECRET（guideのKPIリンクの署名。line-webhook/api/kpi.pyと同じ）
"""
import datetime
import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts"))
from monthly_budget_floor import BUDGET_DB, load_env, prop_text, query_all  # noqa: E402

PDCA_DB = "17f23c69-8a24-429a-8957-6b5490a87680"  # 📝 週次PDCA記録DB（data_source_id）
NO_REMINDER = {"今川", "藤江", "野間"}  # 今川＝管理者本人／藤江＝週次の対象外（tools/shuuji/notion_to_csv.py の WEEKLY_HIDDEN と同じ）

dry = "--dry-run" in sys.argv
stage = sys.argv[sys.argv.index("--stage") + 1] if "--stage" in sys.argv else "2"
if stage not in ("1", "2", "report", "guide"):
    sys.exit("--stage は 1 / 2 / report / guide のどれか")
KPI_BASE_URL = os.environ.get("KPI_BASE_URL", "https://e-l-p-iyiyiyi.vercel.app")   # webhook.pyと同じ
KPI_TOKEN_TTL_SECONDS = 48 * 3600


def sb(method: str, path: str, data: dict | None = None):
    url = os.environ["ELP_SUPABASE_URL"].rstrip("/") + f"/rest/v1/{path}"
    key = os.environ["ELP_SUPABASE_SERVICE_ROLE_KEY"]
    req = urllib.request.Request(
        url, method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
        return json.loads(body) if body else None


REGISTER_BUTTON = "宣言を登録する"   # line-webhook/api/webhook.py の HW_TRIGGER と同じ文言


def push(to: str, text: str, button: str | None = None) -> int | str:
    tok = os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]
    msg = {"type": "text", "text": text}
    if button:
        msg["quickReply"] = {"items": [{"type": "action", "action": {"type": "message", "label": button, "text": button}}]}
    req = urllib.request.Request(
        "https://api.line.me/v2/bot/message/push", method="POST",
        data=json.dumps({"to": to, "messages": [msg]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return f"ERROR {e.code} {e.read().decode()[:200]}"


def week_label(week_start_iso: str) -> str:
    # week_start_isoは集計対象週（先週）の月曜。表示は宣言の対象＝その翌週（deliver.pyと同じ）
    start = datetime.date.fromisoformat(week_start_iso) + datetime.timedelta(days=7)
    end = start + datetime.timedelta(days=6)
    return f"{start.month}/{start.day}〜{end.month}/{end.day}"


def template(role: str) -> str:
    # deliver.pyのpdca_template()と同じ項目（webhook.pyのPDCA_TARGET_LABELSと一致させること）
    targets = ("訪問数：\nアポ数：\n商談数（自アポ）：\n商談数（他アポ）：\n契約数（自アポ）：\n契約数（他アポ）：\n"
               if role == "closer" else "訪問数：\nアポ数：\n商談数：\n契約数：\n")
    return ("①先週の振り返り・学び\n\n\n②今週の宣言を1つ（いつ・誰と・何を）\n\n\n③今週の目標（数字で。日曜までの分）\n" + targets)


def kpi_url(name: str, view: str) -> str:
    """本人専用のKPIページURL（48時間有効）。webhook.pyのmake_kpi_tokenと同じ署名。"""
    exp = int(datetime.datetime.now(datetime.timezone.utc).timestamp()) + KPI_TOKEN_TTL_SECONDS
    sig = hmac.new(os.environ["DEAL_LINE_CHANNEL_SECRET"].encode(), f"kpi:{name}:{exp}".encode(),
                   hashlib.sha256).hexdigest()[:32]
    return f"{KPI_BASE_URL}/api/kpi?token={urllib.parse.quote(name)}.{exp}.{sig}&view={view}"


def hw_state(uid: str, week: str) -> dict:
    """宣言の登録を途中まで進めた人の、入力済みの内容（Botの質問の途中経過。直近72時間の分）。なければ空。"""
    since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{urllib.parse.quote(uid)}&storage_path=eq.homework"
                     f"&status=in.(awaiting_homework,homework_expired,flow_cancelled)&received_at=gte.{since}"
                     "&order=received_at.desc&limit=5&select=customer_name") or []
    for r in rows:
        try:
            d = json.loads(r.get("customer_name") or "{}")
        except json.JSONDecodeError:
            continue
        if d.get("week") == week and d.get("what"):
            return d
    return {}


def hw_items(d: dict) -> list[tuple[str, str | None]]:
    nums = [f"{k[2:]}{v}" for k, v in d.items() if k.startswith("t_") and v is not None]
    return [("① 宣言", d.get("what")), ("② いつやるか", d.get("when")), ("③ 誰とやるか", d.get("who")),
            ("④ 数字の目標", "・".join(nums) if nums else None)]


def checklist(d: dict) -> str:
    """何が登録済みで、何がまだかの一覧（webhook.pyのhw_progress_textと同じ形）。"""
    return "\n".join(f"{'✅' if v else '⬜'} {k}" + (f"：{v}" if v else "：まだ") for k, v in hw_items(d))


def state_label(d: dict) -> str:
    if not d:
        return "未着手"
    todo = [k.split(" ")[0] for k, v in hw_items(d) if not v]
    return "途中:" + ("".join(todo) + "がまだ" if todo else "確認の返事待ち")


def message(stage: str, name: str, role: str, label: str, d: dict | None = None) -> str:
    if stage == "guide":
        example = ("・対話からのアポ率が低い → 木曜に、アポが取れている人の同行に入って、取り切り方を見て学ぶ\n"
                   "・訪問数が足りない → 毎日、昼までに◯件回ってから休憩する"
                   if role != "closer" else
                   "・商談からの契約率が低い → 毎日、自分の録音を1本聞き返して、断られた場面の切り返しを直す\n"
                   "・クーリングオフが多い → 契約の場でご主人の同意を必ず取る（電話でもOK）")
        return (f"📝{name}さん、今週（{label}）の宣言がまだ登録されていません。\n"
                "宣言の決め方を、3ステップでご案内します。\n\n"
                "① まず、先週の自分の数字を見る\n"
                f"▼先週のKPI（どこで数字が落ちているか）\n{kpi_url(name, 'week')}\n"
                f"▼直近4週の推移\n{kpi_url(name, 'trend')}\n"
                "（リンクは48時間有効です）\n\n"
                "② 先週の反省点を1つ選ぶ\n"
                "平均より低い所、先週うまくいかなかった所の中から、一番もったいない所を1つだけ。\n\n"
                "③ その反省点を改善するために、今週どんなアクションを起こすかを1つ決める\n"
                "「いつ・誰と・何をするか」まで決めてください。例：\n" + example + "\n\n"
                "決まったら、下の「宣言を登録する」ボタンを押して、質問に答えるだけです（約30秒）。\n"
                "文章で「宣言：〜　いつ：〜　誰と：〜　訪問◯・アポ◯」と送ってもOKです。")
    d = d or {}
    how = ("済んでいる所は飛ばして、続きから進められます（約30秒）。" if d.get("what")
           else "質問に答えるだけで進められます（約30秒）。")
    status = f"【登録の状況】\n{checklist(d)}\n\n"
    if stage == "1":
        return (f"📝{name}さん、今週（{label}）の宣言の登録が、まだ終わっていません。\n\n{status}"
                f"今朝の週次MTで決めた「宣言」と「数字の目標」を、下のボタンから登録してください。{how}")
    return (f"📝{name}さん、今週（{label}）の宣言の登録が、まだ終わっていません。\n\n{status}"
            "今日（木）は「アポ中心」の日です。今日の動きを決めるためにも、今日18時までに、下のボタンから登録してください。"
            f"{how}")


BREAK = (datetime.date(2026, 12, 28), datetime.date(2027, 1, 5))   # 年末年始の休み。本人への催促は送らない（2026-12-30 今川さん指示:「1/5まで全員稼働休みなので配信停止」）


def main() -> None:
    today_jst = (datetime.datetime.utcnow() + datetime.timedelta(hours=9)).date()
    if stage in ("1", "2", "guide") and BREAK[0] <= today_jst <= BREAK[1]:
        print(f"{today_jst} は年末年始の休み（〜1/5）なので、催促は送りません。")
        return
    load_env()
    rows = sb("GET", "closer_line_users?select=closer_name,role,line_user_id,pdca_pending_week"
                     "&pdca_pending_week=not.is.null&closer_name=not.is.null&order=closer_name") or []
    rows = [r for r in rows if r["closer_name"] not in {"藤江", "野間"}]
    if not rows:
        print("配信済みで未返信の人は0人です。")
        return
    week = max(r["pdca_pending_week"] for r in rows)  # 今週の宣言の対象（deliver.pyが付けた週）
    rows = [r for r in rows if r["pdca_pending_week"] == week]

    recs = query_all(f"/data_sources/{PDCA_DB}/query", {"property": "週初日", "date": {"equals": week}}, "2025-09-03")
    submitted = {prop_text(r, "氏名") for r in recs
                 if "".join(t.get("plain_text", "") for t in r["properties"]["アクションプラン"]["rich_text"]).strip()}

    # Notionに宣言がある人は、再配信などで立ち直った「未返信」の印を外す
    for r in rows:
        if r["closer_name"] in submitted and not dry:
            sb("PATCH", f"closer_line_users?line_user_id=eq.{urllib.parse.quote(r['line_user_id'])}", {"pdca_pending_week": None})

    missing = [r for r in rows if r["closer_name"] not in submitted]
    label = week_label(week)
    print(f"対象週 {label}: 提出済み{len([r for r in rows if r['closer_name'] in submitted])}名／未提出{len(missing)}名")

    if stage == "report":
        if not missing:
            print("全員提出済みです（今川さんへの報告は不要）。")
            return
        agency = {}
        for b in query_all(f"/data_sources/{BUDGET_DB}/query",
                           {"property": "年月（YYYY-MM）", "rich_text": {"equals": datetime.date.today().strftime("%Y-%m")}}, "2025-09-03"):
            agency[prop_text(b, "メンバー")] = (b["properties"].get("代理店") or {}).get("select", {}).get("name") or "（所属なし）" \
                if (b["properties"].get("代理店") or {}).get("select") else "（所属なし）"
        by: dict[str, list[str]] = {}
        for r in missing:
            st = state_label(hw_state(r["line_user_id"], week))
            by.setdefault(agency.get(r["closer_name"], "（所属なし）"), []).append(f"{r['closer_name']}（{st}）")
        text = (f"📝今週（{label}）の宣言、木曜18時時点の未提出は{len(missing)}名です。\n"
                + "\n".join(f"・{a}: {'、'.join(ns)}" for a, ns in by.items())
                + "\n\n本人への催促は済んでいます。各代理店のリーダーから声をかけてもらうか、1対1で確認してください。")
        print(text)
        to = os.environ.get("IMAGAWA_LINE_USER_ID")
        if dry or not to:
            return
        print("今川さんへ:", push(to, text))
        return

    targets = [r for r in missing if r["closer_name"] not in NO_REMINDER]
    for r in targets:
        text = message(stage, r["closer_name"], r["role"], label, hw_state(r["line_user_id"], week))
        if dry:
            print("[DRY]", r["closer_name"])
            continue
        print(r["closer_name"], push(r["line_user_id"], text, REGISTER_BUTTON))
    skipped = [r["closer_name"] for r in missing if r["closer_name"] in NO_REMINDER]
    if skipped:
        print("催促しない（管理者・対象外）:", "、".join(skipped))


if __name__ == "__main__":
    main()
