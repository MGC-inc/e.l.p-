"""LINE Webhook — 商談録音分析の受付（Vercel Python Function）

「ユメイク営業分析bot」宛てのメッセージを受け付ける。

- 初回メッセージの送信者は、LINE表示名がKNOWN_CLOSERS/KNOWN_APPOINTERS/KNOWN_ADMINSに
  一致すれば即座に本登録される。一致しない場合はあいさつメッセージで
  お名前（苗字）→クローザー/アポインター/管理者の役割、の2問で自己登録してもらう
  （closer_line_users.role）。
- 登録済みのクローザーが録音を送ると、アポインター→お客様名→結果→
  分析する/しない、の4問クイックリプライで必要事項を確定させ、
  Supabase（deal_recordings・Storage）に記録する。
- アポインター・管理者は録音を送らず、週次の実績配信（別途のバッチ処理）の
  宛先として line_user_id を保持するためだけに登録する。管理者は個人の実績
  ではなく週次のチーム全体の結果だけを受け取る。

標準ライブラリのみで実装（外部SDK不使用）。詳細: 商談分析運用.md セクション3。
"""
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler

LINE_CHANNEL_SECRET = os.environ["DEAL_LINE_CHANNEL_SECRET"]
LINE_CHANNEL_ACCESS_TOKEN = os.environ["DEAL_LINE_CHANNEL_ACCESS_TOKEN"]
SUPABASE_URL = os.environ["DEAL_SUPABASE_URL"]
SUPABASE_SERVICE_ROLE_KEY = os.environ["DEAL_SUPABASE_SERVICE_ROLE_KEY"]

# 「今日の目標を見る」リッチメニュー用（任意設定。未設定でも録音受付フローは動く）。
# NOTION_TOKENのセットアップ: 商談分析運用.md セクション6-6参照。
NOTION_TOKEN = os.environ.get("NOTION_TOKEN")
NOTION_VERSION = "2022-06-28"
# 「📊 個人別KPI逆算データ（参照用）」DBのdatabase_id（固定値・秘密情報ではない）
KPI_DATABASE_ID = "5f110c1c-b977-4054-9b00-5b3ce27d3493"
# 「DB 商談分析＆アポ分析（契約案件一覧）」DBのdatabase_id（固定値・秘密情報ではない）
DEAL_DATABASE_ID = "aa496718-e62f-4a70-818d-953492cad435"
# 「📉 営業部 実績DB」のdatabase_id（固定値・秘密情報ではない）。日報の「備考」欄から
# 前日共有した内容を拾うために使う（要Notionインテグレーション共有。他の2DBとは別）
PERFORMANCE_DATABASE_ID = "f11afda4-a39d-4139-8e12-817d3f70267b"
# 「📝 週次PDCA記録DB」のdata_source_id（固定値・秘密情報ではない）。週次MT用PDF
# （tools/shuuji）のLINE返信から書き込む。要Notionインテグレーション共有（他の3DBとは別）。
# PERFORMANCE_DATABASE_IDと同じく複数データソース対応版のため、両方とも
# /v1/data_sources/{id}/query・Notion-Version 2025-09-03を使う（他の2DBとは形式が違う）
PDCA_DATABASE_ID = "17f23c69-8a24-429a-8957-6b5490a87680"
NOTION_VERSION_V2 = "2025-09-03"
GOAL_BUTTON_TEXT = "今日の目標を見る"
ANALYSIS_BUTTON_TEXT = "直近の商談分析結果を見る"
ANALYSIS_DETAIL_TEXT = "詳細を見る"   # 分析サマリー（handle_analysis_request）に付くボタン
# 単日KPIダッシュボード（Webページ、line-webhook/api/kpi.py）への入口テキスト。
# 「今日の目標を見る」（テキスト1通で完結）とは意図的に分離している（ユーザー指示:
# 見れる内容を切り分けたい）。こちらは行動量（実績/残り）・転換率（本日/基準/差）を
# 表形式でビジュアルに見せるページへのリンクをReply APIで返す（フェーズ1。週間・月間・
# ランキング等は未実装）。
KPI_BUTTON_TEXT = "KPIを見る"
KPI_TOKEN_TTL_SECONDS = 48 * 3600
KPI_BASE_URL = os.environ.get("KPI_BASE_URL", "https://e-l-p-iyiyiyi.vercel.app")
# ⚔️営業ステータスの評価基準を知りたい時にテキストで送ってもらう合言葉（低コスト運用:
# リッチメニューのボタンは増やさず、この文字列を送るとReply APIで基準一覧を返すだけにする）
STATUS_DEFINITION_TEXT = "評価基準"
# scripts/deal_bot_richmenu.py が作成するクローザー専用メニューの名前（IDで固定せず
# 名前で引くことで、デザインを作り直してIDが変わっても追従できるようにする）
CLOSER_RICHMENU_NAME = "営業分析BOT クローザー用"
# LINEのReply APIは応答メッセージとして扱われ、料金プランのメッセージ配信数には
# カウントされない（LINE Developers公式ドキュメントで確認済み。2026-09時点）。
# そのため既定はfalseで、連打時も毎回Notionから最新値を取り直して返す。
# 仕様変更等でカウント対象になった場合のみ環境変数で true にする
# （1ユーザー1日1回に制限し、2回目以降は直近の内容を再送する）。
REPLY_COUNTS_TOWARD_QUOTA = os.environ.get("REPLY_COUNTS_TOWARD_QUOTA", "false").lower() == "true"
JST = timezone(timedelta(hours=9))

# 「分析する」を選んだあとの返信。「次回の分析対象です」だけだと、いつ返ってくるのか分からず催促されるため、
# 結果がこのトークに届くこと・いつ頃かを伝える（日次の商談録音分析Routineは毎晩21時ごろ実行。時刻を変えたらここも直す）
ANALYSIS_ACCEPTED_TEXT = ("受け付けました。分析は毎晩21時ごろにまとめて行い、結果はこのトークにお送りします。"
                          "届くまで少しお待ちください。")
RESULT_OPTIONS = ["契約", "保留", "失注", "クーリングオフ", "審査落ち", "キャンセル"]
# correcting_* は「修正」フローの途中状態（CORRECTABLE_FIELDS参照）。
# queued（複数録音が同時進行した際の待機中）はここに含めない
# （latest_pending_recording に拾われると、先の録音への回答が誤って
# 待機中の録音に書き込まれてしまうため、意図的に対象外にしている）
PENDING_STATUSES = ("awaiting_appointer,awaiting_closer,awaiting_customer,awaiting_result,awaiting_confirm,"
                    "correcting_choose_field,correcting_appointer,correcting_closer,correcting_customer,correcting_result")

# 「修正」コマンドで修正できる項目。キーはユーザーに見せる日本語ラベル、値は
# deal_recordingsの列名。以下で定義する順（アポインター→お客様名→結果と同じ順）で
# クイックリプライのボタンを並べる
CORRECTABLE_FIELDS = {"アポインター": "appointer", "クローザー": "closer_name", "お客様名": "customer_name", "結果": "result"}
CORRECTION_TRIGGER_TEXT = "修正"
# 「編集」「やり直し」など、修正のつもりで送られる言葉も「修正」として扱う
# （これらを質問への答え（アポインター名・お客様名）として保存してしまっていた。2026-10-22）
CORRECTION_WORDS = {"修正", "編集", "訂正", "やり直し", "やりなおし", "やり直す", "間違えた", "まちがえた",
                    "間違い", "取り消し", "取消", "取消し", "戻る", "戻して", "直して"}
SELF_LABEL_PREFIX = "自分"             # 「自分（岡野）」＝この録音を送った本人（アポインター欄・クローザー欄のボタン）
EVENT_APPOINTER_LABEL = "催事"          # 名簿に人としては居ない催事枠
OTHER_APPOINTER_LABEL = "その他の人"
FIX_LABEL = "修正"
# 質問への答えではない言葉（名前として保存しない）。ボタンの文言（前の質問のボタンを打ち直した場合など）も含める
NOT_A_NAME_WORDS = CORRECTION_WORDS | {SELF_LABEL_PREFIX, EVENT_APPOINTER_LABEL, OTHER_APPOINTER_LABEL, *RESULT_OPTIONS,"分析", "分析して", "分析する", "分析しない", "はい", "いいえ", "ok", "OK", "了解",
                                      "分からない", "わからない", "分かりません", "わかりません", "なし", "不明"}
SENTENCE_HINT = re.compile(r"(です|ます|ください|ですか|でした|ました|して|とは|フィードバック|アポインター|クローザー|"
                           r"分析|確認|録音|修正|編集|[。、？?！!\n])")

# クローザー（自分で商談録音をbotに送る役割）。LINEの表示名が一致すれば初回メッセージで
# 自動的にクローザーとして認識される（今川さんの手動承認を待たずに録音を送れる）。
# LINE表示名は本名・姓のみ・姓名（スペースあり/なし）などブレがあるため、想定される
# 表記を複数登録しておく。新規メンバーや表記が一致しない場合は従来どおり手動登録
# （scripts/add_closer.py）が必要。
# 代理店別の現在の稼働メンバー（2026-09時点。今川さん確認済み）:
#   E.L.P（自社）=今川 / ピタサチ=門田・三浦 / wanny=岡野・宮腰 / TRYGROUP=柚木 / ネクアス=福本
# 要: 入退社・表記変更があったら随時更新する（従業員.md と揃える）
# 同じ苗字の人が複数いて、苗字だけでは誰か決められない名前（苗字→フルネームの名前部分の候補）。初回のあいさつでフルネームを求める
AMBIGUOUS_SURNAMES = {"福本": ["凌", "豊樹"]}

KNOWN_CLOSERS = {
    "今川": "今川", "今川吉輝": "今川", "今川 吉輝": "今川",
    "門田": "門田", "門田義斗": "門田", "門田 義斗": "門田",
    "三浦": "三浦", "三浦虎之介": "三浦", "三浦 虎之介": "三浦",
    "岡野": "岡野", "岡野翔": "岡野", "岡野 翔": "岡野",
    "宮腰": "宮腰", "宮腰幹士": "宮腰", "宮腰 幹士": "宮腰",
    "柚木": "柚木",
    "福本": "福本", "福本凌": "福本", "福本 凌": "福本",
    "安達": "安達",
    "巻田": "巻田",
}

# アポインターも同様にLINE表示名が一致すれば即座に本登録される（role="appointer"）。
# 表記が一致しない場合は他の新規メンバーと同じくあいさつ→苗字→役割選択の
# 自己登録フローに進む。
KNOWN_APPOINTERS = {
    "藤江": "藤江", "藤江真白": "藤江", "藤江 真白": "藤江",
    "戸田": "戸田", "戸田昴": "戸田", "戸田 昴": "戸田",
    "巻田": "巻田",
    "林": "林",
    "安達": "安達",
    "平井": "平井",
    "田村": "田村", "田村征大": "田村", "田村 征大": "田村",
    "鈴木 虎春": "鈴木虎春", "鈴木虎春": "鈴木虎春",
    "依田": "依田", "依田 弦": "依田", "依田弦": "依田",
    "村田 旭": "村田旭", "村田旭": "村田旭",
    "野間": "野間",
    "村山": "村山",
    "男沢": "男沢",
    "山口": "山口", "山口 夕貴": "山口", "山口夕貴": "山口", "やまぐちゆうき": "山口", "やまぐち ゆうき": "山口",
    "名取": "名取", "名取 優月": "名取", "名取優月": "名取",
    "福本 豊樹": "福本豊樹", "福本豊樹": "福本豊樹",
    "齊藤": "齊藤", "齊藤 祐哉": "齊藤", "齊藤祐哉": "齊藤",
    "藤井": "藤井", "藤井 堅大": "藤井", "藤井堅大": "藤井",
    "松浦": "松浦", "松浦 由侑": "松浦", "松浦由侑": "松浦",
    "宮原": "宮原", "宮原 慶太郎": "宮原", "宮原慶太郎": "宮原",
    "藤井 綾乃": "藤井綾乃", "藤井綾乃": "藤井綾乃",
    "佐藤": "佐藤", "佐藤 琉生": "佐藤", "佐藤琉生": "佐藤",
    "緒方": "緒方", "緒方 竜希": "緒方", "緒方竜希": "緒方",
    "下高": "下高",
    "小川": "小川",
    "瓜生": "瓜生", "瓜生 陽大": "瓜生", "瓜生陽大": "瓜生",
    "大島": "大島", "大島 廉": "大島", "大島廉": "大島",
    "河野": "河野", "河野 竜也": "河野", "河野竜也": "河野",
}

# 管理者（週次のチーム全体の結果だけ受け取る役割）。通常は人数が少ないため空でよい。
# クローザー・アポインターと同様、LINE表示名が一致すれば即座に本登録される（role="admin"）。
KNOWN_ADMINS = {
    "伊藤": "伊藤", "伊藤 大生": "伊藤", "伊藤大生": "伊藤",
}

# 施工担当（夜の「施工案件の更新まとめ」を受け取る役割。role="construction"）。今川さんが承認したときだけ、まとめが個別LINEで届く。
KNOWN_CONSTRUCTION = {
    "大谷": "大谷", "大谷 亘孝": "大谷", "大谷亘孝": "大谷",
    "小原": "小原", "小原 功士": "小原", "小原功士": "小原",
    "由良": "由良", "由良 夏輝": "由良", "由良夏輝": "由良",
}

# 役割ごとの登録完了メッセージ。手動登録フロー（handle_registration）と自動一致登録
# （handle_event、KNOWN_CLOSERS等にLINE表示名が完全一致した場合）の両方から参照する。
ROLE_WELCOME_MESSAGES = {
    "closer": "登録完了しました。以後、商談録音をMP3形式のファイルで送信してください。",
    "appointer": "登録完了しました。毎週、実績をお送りします。",
    "admin": "登録完了しました。メニューの「全員の数字」から、見たい時に全員の数字を見られます（自動の配信はありません）。",
    "construction": "登録完了しました。毎晩、その日に更新された施工案件のまとめをお送りします。",
    "accounting": "登録完了しました。完工した案件の連絡を、平日の朝にお送りします。",
}

# ---- KNOWN_CLOSERS/KNOWN_APPOINTERS/KNOWN_ADMINSの追加・削除 ----
# 手で編集せず scripts/add_closer.py・scripts/remove_closer.py を使うこと
# （Claude操作マニュアル.md セクション9参照）。


# ---- LINE API ----------------------------------------------------------

def verify_signature(body: bytes, signature: str) -> bool:
    mac = hmac.new(LINE_CHANNEL_SECRET.encode(), body, hashlib.sha256).digest()
    expected = base64.b64encode(mac).decode()
    return hmac.compare_digest(expected, signature or "")


def _line_request(url: str, method: str, data=None, extra_headers=None) -> bytes:
    headers = {"Authorization": f"Bearer {LINE_CHANNEL_ACCESS_TOKEN}"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


# 今川さんが深夜（23:30〜6:00 JST）に「回答待ちの質問」へ答えたときだけ、その返信を朝6:00以降に回す（2026-11-11 今川さん指示）。
# 対象は handle_admin_answer（困ったメモへの回答）・handle_construction_digest・handle_group_register の3つだけ。
# それ以外の今川さんへの返信（数字を聞く・通常の操作など）は今までどおり即時。_DEFER_TO＝今川さんへの返信、_DEFER_PUSH＝本人への回答の送信。
_DEFER_TO = None
_DEFER_PUSH = False


def in_quiet_hours() -> bool:
    t = datetime.now(timezone(timedelta(hours=9))).time()
    return (t.hour, t.minute) >= (23, 30) or t.hour < 6


def line_reply(reply_token: str, messages: list):
    if _DEFER_TO:
        # 深夜の返信は今すぐ返さず、朝6:00以降に scripts/flush_deferred.py が送る（今川さん指示 2026-11-11）
        sb("POST", "deal_recordings", {"line_user_id": _DEFER_TO, "storage_path": "deferred_reply", "status": "deferred_pending",
                                      "customer_name": json.dumps(messages, ensure_ascii=False)})
        return
    body = json.dumps({"replyToken": reply_token, "messages": messages}).encode()
    _line_request("https://api.line.me/v2/bot/message/reply", "POST", body,
                  {"Content-Type": "application/json"})


def line_get_content(message_id: str) -> bytes:
    return _line_request(f"https://api-data.line.me/v2/bot/message/{message_id}/content", "GET")


def line_get_profile(user_id: str) -> dict:
    try:
        raw = _line_request(f"https://api.line.me/v2/bot/profile/{user_id}", "GET")
        return json.loads(raw)
    except urllib.error.HTTPError:
        return {}


def quick_reply(labels: list) -> dict:
    return {"items": [
        {"type": "action", "action": {"type": "message", "label": label, "text": label}}
        for label in labels
    ]}


def link_closer_richmenu(line_user_id: str) -> None:
    """役割がクローザーに確定したユーザーに、2ボタン（今日の目標＋直近の商談分析結果）の
    専用リッチメニューを個別リンクする。アポインター・管理者は全員向けデフォルト
    （今日の目標を見るのみ）のままでよいため、ここは呼ばない。
    scripts/deal_bot_richmenu.py が未実行・メニュー未作成の場合は何もしない
    （登録フロー自体は失敗させない）。
    """
    try:
        menus = json.loads(_line_request("https://api.line.me/v2/bot/richmenu/list", "GET")).get("richmenus", [])
        target = next((m for m in menus if m.get("name") == CLOSER_RICHMENU_NAME), None)
        if not target:
            return
        _line_request(f"https://api.line.me/v2/bot/user/{line_user_id}/richmenu/{target['richMenuId']}", "POST")
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        pass  # メニュー未作成・API一時エラー等。登録フロー自体は継続させる


# ---- Supabase (PostgREST + Storage) ------------------------------------

def sb(method: str, path: str, data=None):
    url = f"{SUPABASE_URL}/rest/v1/{path}"
    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def sb_storage_upload(bucket: str, path: str, content: bytes, content_type: str):
    url = f"{SUPABASE_URL}/storage/v1/object/{bucket}/{path}"
    headers = {
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": content_type,
        "x-upsert": "true",
    }
    req = urllib.request.Request(url, data=content, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60):
        pass


def find_closer(line_user_id: str):
    rows = sb("GET", f"closer_line_users?line_user_id=eq.{line_user_id}&select=*")
    return rows[0] if rows else None


def register_unknown_sender(line_user_id: str) -> dict:
    """初回メッセージの送信者をcloser_line_usersに登録する。
    LINE表示名がKNOWN_CLOSERS/KNOWN_APPOINTERSに一致すれば、closer_name・role
    を即座に確定させる（今川さんの手動承認や本人の自己申告を待たずに、
    以降のメッセージ・録音（クローザーの場合）を処理できる）。
    一致しない場合は closer_name・role とも空のまま登録し、handle_event側の
    あいさつ→苗字→役割選択フローに委ねる。
    """
    existing = sb("GET", f"closer_line_users?line_user_id=eq.{line_user_id}&select=*")
    if existing:
        return existing[0]
    profile = line_get_profile(line_user_id)
    display_name = profile.get("displayName", "")
    key = display_name.strip()

    closer_name = None if key in AMBIGUOUS_SURNAMES else KNOWN_CLOSERS.get(key)   # 苗字だけでは別人の可能性がある名前は、自動で確定しない
    role = "closer" if closer_name else None
    if not closer_name:
        closer_name = KNOWN_APPOINTERS.get(key)
        role = "appointer" if closer_name else None
    if not closer_name:
        closer_name = KNOWN_ADMINS.get(key)
        role = "admin" if closer_name else None
    if not closer_name:
        closer_name = KNOWN_CONSTRUCTION.get(key)
        role = "construction" if closer_name else None

    row = {"line_user_id": line_user_id, "display_name": display_name, "closer_name": closer_name, "role": role}
    created = sb("POST", "closer_line_users", [row])
    if role == "closer":
        link_closer_richmenu(line_user_id)
    elif role == "admin":
        link_admin_richmenu(line_user_id)
    return created[0] if created else row


def latest_pending_recording(line_user_id: str):
    rows = sb(
        "GET",
        f"deal_recordings?line_user_id=eq.{line_user_id}"
        f"&status=in.({PENDING_STATUSES})&order=received_at.desc&limit=1&select=*",
    )
    return rows[0] if rows else None


def oldest_queued_recording(line_user_id: str):
    """複数録音が同時進行した際、先の録音の確認が終わった後に次を出すためのFIFO。"""
    rows = sb(
        "GET",
        f"deal_recordings?line_user_id=eq.{line_user_id}"
        f"&status=eq.queued&order=received_at.asc&limit=1&select=*",
    )
    return rows[0] if rows else None


def resume_status(row: dict) -> str:
    """アポインター・お客様名・結果のうち、どこまで確定しているかから次に聞くべき
    質問（= 戻るべきstatus）を機械的に求める。「修正」フローで途中の項目だけを
    書き換えた後も、それ以外の項目の確定状況だけを見て正しい位置に戻れるように
    するためのロジック（修正した項目によって分岐を手で書き分けない、確実な方法）。
    """
    if not row.get("appointer"):
        return "awaiting_appointer"
    if not row.get("closer_name"):
        return "awaiting_closer"
    if not row.get("customer_name"):
        return "awaiting_customer"
    if not row.get("result"):
        return "awaiting_result"
    return "awaiting_confirm"


def recording_label(row: dict) -> str:
    """質問文の先頭に付ける「どの録音についての質問か」のラベル。
    お客様名が確定していればそれを使い（最も分かりやすいため）、まだ分からない
    段階（アポインター回答前）は受信時刻を使う（録音ごとに一意で、本人が
    「さっき送った録音」を思い出す手がかりにもなる。複数録音が同時進行していても
    取り違えないようにするためのユーザー指示への対応）。
    """
    customer_name = row.get("customer_name")
    if customer_name:
        return customer_name
    try:
        ts = datetime.fromisoformat(row["received_at"]).astimezone(JST)
        return f"{ts:%H:%M}の録音"
    except (KeyError, ValueError, TypeError):
        return "この録音"


def labeled_text(row: dict, question: str) -> str:
    return f"【{recording_label(row)}】{question}"


def prompt_messages_for_status(status: str, row: dict) -> list:
    if status == "awaiting_appointer":
        return [appointer_question_message(row)]
    if status == "awaiting_closer":
        return [closer_question_message(row)]
    if status == "awaiting_customer":
        return [{"type": "text", "text": labeled_text(row, "お客様の苗字を入力してください（例: 杉浦。「邸」は付けなくてOK）"),
                 "quickReply": quick_reply([FIX_LABEL])}]
    if status == "awaiting_result":
        return [{"type": "text", "text": labeled_text(row, "商談の結果は？"),
                 "quickReply": quick_reply(with_fix(RESULT_OPTIONS))}]
    if status == "awaiting_confirm":
        return [{"type": "text", "text": labeled_text(row, "この商談を分析しますか？"),
                 "quickReply": quick_reply(with_fix(["分析する", "分析しない"]))}]
    return []


def _strip_spaces(text: str) -> str:
    return text.replace(" ", "").replace("　", "")


def match_known_name(text: str, *name_dicts: dict) -> str | None:
    """お客様名・アポインター名等の自由記入テキストから、既知の氏名表記（姓のみ・
    姓名・スペースあり/なし等）を正規化した姓（KNOWN_CLOSERS/KNOWN_APPOINTERS等の
    値）に変換する。LINE表示名の自動一致登録（register_unknown_sender）と同じ
    辞書を使い、フルネームで返信されても苗字を特定できるようにする。
    一致しなければNoneを返す（呼び出し側で元のテキストにフォールバックする）。
    """
    key = text.strip()
    combined: dict[str, str] = {}
    for d in name_dicts:
        combined.update(d)

    if key in combined:
        return combined[key]

    stripped_key = _strip_spaces(key)
    stripped_lookup = {_strip_spaces(k): v for k, v in combined.items()}
    if stripped_key in stripped_lookup:
        return stripped_lookup[stripped_key]

    # 辞書に無い氏名表記（例: 新しいメンバーのフルネーム）でも、既知の姓で始まって
    # いれば姓を特定できる（姓名の間にスペースが無いケースの救済）
    known_surnames = sorted(set(combined.values()), key=len, reverse=True)
    for surname in known_surnames:
        if stripped_key.startswith(surname):
            return surname

    return None



POLITE_TAIL = re.compile(r"(でした|ですね|です|だよ|さん|くん|君|ちゃん)$")


def strip_polite(text: str) -> str:
    """「巻田です」「巻田さん」→「巻田」。名前の答えに付く丁寧な語尾だけを外す（全部消えるなら外さない）。"""
    t = _strip_spaces(text)
    t2 = POLITE_TAIL.sub("", t)
    return t2 or t


def looks_like_person_name(text: str) -> bool:
    """人の名前（苗字）らしいか。文章・質問・命令を名前として保存しないための判定。"""
    t = _strip_spaces(text)
    if not t or t in NOT_A_NAME_WORDS or SENTENCE_HINT.search(t):
        return False
    return re.fullmatch(r"[\u3040-\u30ff\u4e00-\u9fffA-Za-z]{1,6}", t) is not None


def self_label(name: str | None) -> str:
    return f"{SELF_LABEL_PREFIX}（{name}）" if name else SELF_LABEL_PREFIX


def is_self_answer(text: str) -> bool:
    return _strip_spaces(text).startswith(SELF_LABEL_PREFIX)


def resolve_appointer(text: str, sender_name: str | None) -> tuple[str | None, str | None]:
    """アポインターの答えを名前にする。(名前, 受け取れなかった理由)。理由があるときは何も保存しない。
    「自分（○○）」は、この録音を送った本人（sender_name）がアポを取った、という意味。"""
    t = _strip_spaces(text)
    if t.endswith(("邸", "様")):  # 「岡野邸」のようにお客様名を答えてしまった（語尾を外す前に判定）
        return None, "customer"
    if is_self_answer(t) and sender_name:
        return sender_name, None
    t = strip_polite(t)
    text = t
    if t == EVENT_APPOINTER_LABEL:
        return EVENT_APPOINTER_LABEL, None
    if t == OTHER_APPOINTER_LABEL:
        return None, "other"
    known = match_known_name(text, KNOWN_CLOSERS, KNOWN_APPOINTERS)
    if known and len(t) <= 8 and not SENTENCE_HINT.search(t) and t not in NOT_A_NAME_WORDS:
        return known, None
    if looks_like_person_name(text):  # 名簿に無い新しい人でも、名前らしければ受け取る（下で必ずオウム返しする）
        return t, None
    return None, "sentence"


def resolve_closer(text: str, sender_name: str | None) -> tuple[str | None, str | None]:
    """クローザー（商談をした人）の答えを名前にする。クローザーは名簿（KNOWN_CLOSERS）にある人だけ受け取る
    （新しいクローザーは scripts/add_closer.py で名簿に入れる）。"""
    t = _strip_spaces(text)
    if t.endswith(("邸", "様")):
        return None, "customer"
    if is_self_answer(t) and sender_name:
        return sender_name, None
    t = strip_polite(t)
    if t == OTHER_APPOINTER_LABEL:
        return None, "other"
    known = match_known_name(t, KNOWN_CLOSERS)
    if known and len(t) <= 8 and not SENTENCE_HINT.search(t) and t not in NOT_A_NAME_WORDS:
        return known, None
    if looks_like_person_name(t):
        return None, "unknown_closer"  # 名前らしいがクローザーの名簿に無い
    return None, "sentence"


def check_customer_answer(text: str) -> str | None:
    """お客様の苗字として受け取れない理由（受け取れるときはNone）。"""
    t = strip_polite(text)
    if not t or t in NOT_A_NAME_WORDS or SENTENCE_HINT.search(t) or len(t) > 12:
        return "sentence"
    return None


def appointer_buttons(sender_name: str | None) -> list[str]:
    """アポインターの質問に出すボタン。「自分（送った人）」＋この人が最近答えたアポインター＋催事＋その他。
    名前を打たせずに選べるようにして、文章や別の項目を入れてしまう間違いを減らす（LINEのボタンは最大13個）。"""
    from collections import Counter
    valid = set(KNOWN_CLOSERS.values()) | set(KNOWN_APPOINTERS.values())
    counts: Counter = Counter()
    try:
        who = f"line_user_id=in.({','.join(u['line_user_id'] for u in sb('GET', 'closer_line_users?closer_name=eq.' + urllib.parse.quote(sender_name) + '&select=line_user_id') or [])})&" if sender_name else ""
        for r in sb("GET", f"deal_recordings?{who}appointer=not.is.null&select=appointer&order=received_at.desc&limit=80") or []:
            a = r.get("appointer")
            if a in valid and a != sender_name:
                counts[a] += 1
    except Exception as e:  # ボタンが作れなくても質問自体は出す
        print(f"appointer_buttons error: {e}")
    names = [n for n, _ in counts.most_common(9)]
    return [self_label(sender_name), *names, EVENT_APPOINTER_LABEL, OTHER_APPOINTER_LABEL][:13]


def closer_buttons(sender_name: str | None) -> list[str]:
    """クローザーの質問に出すボタン。「自分（送った人）」＋名簿のクローザー全員（他の人の録音を送る場合のため）。"""
    others = [n for n in dict.fromkeys(KNOWN_CLOSERS.values()) if n != sender_name]
    return [self_label(sender_name), *others][:12] + [OTHER_APPOINTER_LABEL]


def sender_of(row: dict) -> str | None:
    """この録音を送った人（LINEの送信者）の名前。クローザー欄に答えが入るまで、row側のclosers_nameは使えない。"""
    if row.get("_sender"):
        return row["_sender"]
    try:
        return (find_closer(row["line_user_id"]) or {}).get("closer_name")
    except Exception:
        return None


APPOINTER_QUESTION = ("アポインター（アポを取った人）は誰ですか？\n下のボタンから選んでください。"
                      "自分で取ったアポなら「{self}」を押してください。")
CLOSER_QUESTION = ("クローザー（商談をした人）は誰ですか？\n下のボタンから選んでください。"
                   "自分が商談した録音なら「{self}」、他の人の録音を送った場合はその人を選んでください。")


def appointer_question_message(row: dict, prefix: str = "") -> dict:
    sender = sender_of(row)
    return {"type": "text",
            "text": labeled_text(row, prefix + APPOINTER_QUESTION.format(self=self_label(sender))),
            "quickReply": quick_reply(appointer_buttons(sender))}


def closer_question_message(row: dict, prefix: str = "") -> dict:
    sender = sender_of(row)
    return {"type": "text",
            "text": labeled_text(row, prefix + CLOSER_QUESTION.format(self=self_label(sender))),
            "quickReply": quick_reply(with_fix(closer_buttons(sender)))}


def with_fix(labels: list) -> list:
    """各ステップのボタンに「修正」を足す（間違えたとき、文字を打たずに直せるように）。"""
    return [*labels, FIX_LABEL] if FIX_LABEL not in labels else labels


def reject_message(row: dict, what: str, reason: str, text: str) -> list:
    """質問の答えとして受け取れなかったときの返事。何も保存していないことを必ず伝える。"""
    shown = text.strip().replace("\n", " ")[:20]
    sender = sender_of(row)
    if what in ("appointer", "closer"):
        who = "アポインター（アポを取った人）" if what == "appointer" else "クローザー（商談をした人）"
        if reason == "other":
            body = f"{who}の苗字だけを入力してください（例: 巻田）。"
        elif reason == "customer":
            body = (f"「{shown}」はお客様のお名前のようです。ここで聞いているのは{who}です。\n"
                    "ボタンから選ぶか、人の苗字だけを入力してください。\n（今回の入力は保存していません）")
        elif reason == "unknown_closer":
            body = (f"「{shown}」はクローザーの名簿にありません（今回の入力は保存していません）。\n"
                    "ボタンから選んでください。新しいクローザーの場合は今川さんに連絡してください。")
        else:
            body = (f"「{shown}」は{who}の名前として受け取れませんでした（今回の入力は保存していません）。\n"
                    "ボタンから選ぶか、人の苗字だけを入力してください。")
        labels = appointer_buttons(sender) if what == "appointer" else with_fix(closer_buttons(sender))
        return [{"type": "text", "text": labeled_text(row, body), "quickReply": quick_reply(labels)}]
    body = (f"「{shown}」はお客様の苗字として受け取れませんでした（今回の入力は保存していません）。\n"
            "お客様の苗字だけを入力してください（例: 杉浦。「邸」は付けなくてOKです）。\n"
            "前の答えを直したいときは、下の「修正」を押してください。")
    return [{"type": "text", "text": labeled_text(row, body), "quickReply": quick_reply([FIX_LABEL])}]


def to_customer_label(text: str) -> str:
    text = text.strip()
    # フルネームで返信された場合（スペース区切り）は姓部分だけを使う
    # （例: 「小川 太郎」→「小川邸」。スペース無しの「小川太郎」は姓名の境目が
    # 判別できないため、従来どおりそのまま使う）
    first_token = _strip_spaces(text.split(" ")[0].split("　")[0]) if (" " in text or "　" in text) else text
    if not first_token or first_token.endswith("邸"):
        return first_token
    return f"{first_token}邸"


# ---- Notion（📊 個人別KPI逆算データ（参照用）） ----------------------------
# 「通知本文（LINE配信用）」等はNotion側の数式（formula）プロパティで、Notion公式
# REST APIでしか計算結果の文字列を取得できない（Notion MCP経由では参照URLしか
# 返らず中身が読めない）。そのためこのbotだけは他の処理と違い、Notion REST APIを
# 直接叩く（tools/roadmap/sync_notion_to_json.py と同じ方式）。

def notion_query_member(member_name: str) -> dict | None:
    """「📊 個人別KPI逆算データ（参照用）」DBから、メンバー名が完全一致する1行を取得する。
    NOTION_TOKEN未設定、または該当行がなければNone。
    """
    if not NOTION_TOKEN:
        return None
    body = json.dumps({
        "filter": {"property": "メンバー", "title": {"equals": member_name}},
        "page_size": 1,
    }).encode()
    req = urllib.request.Request(
        f"https://api.notion.com/v1/databases/{KPI_DATABASE_ID}/query",
        data=body, method="POST",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        results = json.loads(r.read()).get("results", [])
    return results[0] if results else None


def notion_formula_text(page: dict, prop_name: str) -> str:
    prop = page.get("properties", {}).get(prop_name) or {}
    formula = prop.get("formula") or {}
    return (formula.get("string") or "").strip()


def notion_richtext_plain(page: dict, prop_name: str) -> str:
    prop = page.get("properties", {}).get(prop_name) or {}
    return "".join(t.get("plain_text", "") for t in prop.get("rich_text", []))


def notion_query_recent_performance(member_name: str, before_date_iso: str, limit: int = 30) -> list[dict]:
    """「📉 営業部 実績DB」から、指定メンバーの指定日より前の実績行を新しい順にlimit件取得する。
    ⚔️営業ステータス（行動力・アポ力・継続力）と「前回共有した内容」の算出に共用する
    （1回のクエリにまとめてNotion APIの呼び出し回数を抑える）。NOTION_TOKEN未設定・
    DB未共有時は空リスト（呼び出し側で静かにスキップされる）。
    """
    if not NOTION_TOKEN:
        return []
    body = json.dumps({
        "filter": {
            "and": [
                {"property": "メンバー", "select": {"equals": member_name}},
                {"property": "実績日", "date": {"before": before_date_iso}},
            ]
        },
        "sorts": [{"property": "実績日", "direction": "descending"}],
        "page_size": limit,
    }).encode()
    # 「📉 営業部 実績DB」は複数データソース対応版に移行済みのため、他DBと違い
    # 旧来の /v1/databases/{id}/query + Notion-Version 2022-06-28 では404になる
    # （tools/shuuji/notion_to_csv.py実装時に実データで発見）。
    # /v1/data_sources/{id}/query + 新しいNotion-Versionを使う
    # （PERFORMANCE_DATABASE_IDの値そのものがdatabase_idではなくdata_source_idだったため、
    # IDはそのまま使い、エンドポイントとバージョンだけ変える）
    req = urllib.request.Request(
        f"https://api.notion.com/v1/data_sources/{PERFORMANCE_DATABASE_ID}/query",
        data=body, method="POST",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": NOTION_VERSION_V2,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("results", [])


def latest_remark_from_rows(rows: list[dict]) -> str | None:
    """直近の実績行から、非空の「備考」を持つ最初の1件を返す（＝前回報告時の共有内容。
    何日前であっても直近のものをそのまま返す。例: 水曜にタップしたら日曜の備考が返る）。
    """
    for row in rows:
        remark = notion_richtext_plain(row, "備考")
        if remark:
            return remark
    return None


def formula_number(page: dict, prop_name: str) -> float:
    prop = page.get("properties", {}).get(prop_name) or {}
    formula = prop.get("formula") or {}
    return formula.get("number") or 0


def raw_number(page: dict, prop_name: str) -> float:
    prop = page.get("properties", {}).get(prop_name) or {}
    return prop.get("number") or 0


def row_number(row: dict, prop_name: str) -> float:
    """実績DBの1行から、数値プロパティ（formula・number どちらでも）を取り出す。"""
    prop = row.get("properties", {}).get(prop_name) or {}
    if "formula" in prop:
        return (prop.get("formula") or {}).get("number") or 0
    return prop.get("number") or 0


def row_date_iso(row: dict) -> str | None:
    date_prop = (row.get("properties", {}).get("実績日") or {}).get("date") or {}
    start = date_prop.get("start")
    return start[:10] if start else None


def is_working_row(row: dict) -> bool:
    """「出勤状況」が休みの日は行動量・継続力の計算対象から外す（未入力の過去データは
    出勤扱いとして残す）。"""
    select = (row.get("properties", {}).get("出勤状況") or {}).get("select")
    name = select.get("name") if select else None
    return name != "休み"


def stdev(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    mean_v = sum(values) / n
    return (sum((v - mean_v) ** 2 for v in values) / n) ** 0.5


def stars_text(value: float, bands: list[tuple[float, int]]) -> str:
    """valueがband閾値以上の中で最大のstar数を採用する（bandsは昇順の(閾値, star数)）。
    どの閾値も満たさなければ最低保証の1つ星にする。"""
    count = 1
    for threshold, n in bands:
        if value >= threshold:
            count = n
    return "⭐" * count + "☆" * (5 - count)


def cv_of(values: list[float]) -> float | None:
    """変動係数（標準偏差 ÷ 平均）を返す。データが3件未満、または平均が0以下なら
    None（呼び出し側でこの指標を除外する）。"""
    if len(values) < 3:
        return None
    mean_v = sum(values) / len(values)
    if mean_v <= 0:
        return None
    return stdev(values) / mean_v


# クローザーの継続力（稼働日率＝出勤日のうち訪問・アポ・商談のどれかをした日の割合）の★
# 50%未満★1・50〜69%★2・70〜84%★3・85〜94%★4・95%以上★5（週5日出勤なら5日全部で★5、4日で★3）
CLOSER_CONTINUITY_BANDS = [(0, 1), (50, 2), (70, 3), (85, 4), (95, 5)]


def build_status_block(page: dict, recent_rows: list[dict], role: str, now: datetime) -> str:
    """⚔️ 営業ステータス（ユーザー指示によるゲーム性付与）。**全項目、直近1週間
    （過去7日・出勤日のみ）の実績DB生データから算出する**。各項目は
    「項目名（説明）」→改行→「★の数（実数）」の2行形式で表示する
    （ユーザー指示: 「項目（説明）改行／★★★（〇％OR〇件）の形式」）。
    - 行動力（週間アポ数）: 週間アポ数の合計（2件以下★1・3〜5件★2・6〜9件★3・
      10〜13件★4・14件以上★5。役割問わず共通）
    - 商談力・商談化力（ユーザー指示: アポインター側は「商談化力」という名称にする）:
      - クローザー＝商談力（週間商談数）: 週間商談数の合計（1件以下★1・2件★2・3件★3・4件★4・
        5件以上★5）
      - アポインター＝商談化力（商談作成率）: Σ有効商談作成数 ÷ Σアポ数（%）
        （5%以下★1・15%以下★2・25%以下★3・40%以下★4・41%以上★5）
    - 「決め切る力」（ユーザー指示: アポインターは`アポ力`・クローザーは`クロージング力`と
      呼び名を分けるが、どちらも同じ考え方＝直近1週間の転換率で評価する）:
      - クローザー＝クロージング力（契約率）: Σ契約 ÷ Σ商談数（%）
      - アポインター＝アポ力（アポ率）: Σアポ数 ÷ Σ対話数（%）
      - 両方とも同じ閾値を使う（10%以下★1・15%以下★2・30%以下★3・40%以下★4・
        41%以上★5。まだアポ力側の実データで検証していないため、必要なら調整する）
    - 継続力（クローザー＝稼働日率）: 出勤日のうち訪問・アポ・商談のどれかをした日の割合。商談の日に訪問が
      減るのは正常なので、アポインターと同じ「波の無さ」では測らない（ユーザー指示）
    - 継続力（アポインター＝安定度）: 訪問数・商談数・契約（週間・出勤日）それぞれの変動係数
      （標準偏差÷平均）から「安定度%」= (1 - 変動係数の平均) × 100（0〜100にクランプ）
      に変換して表示する（ユーザー指示: 変動係数は直感的でないため数値化し直す）。
      安定度10%未満★1・10〜39%★2・40〜59%★3・60〜79%★4・80%以上★5。
      対象データが1つも無ければ中間評価（3つ星）にする
    """
    is_closer = role == "closer"
    week_ago_iso = (now.date() - timedelta(days=7)).isoformat()
    week_rows = [r for r in recent_rows if (row_date_iso(r) or "") >= week_ago_iso]
    week_working_rows = [r for r in week_rows if is_working_row(r)]

    # 行動力: 週間アポ数合計（役割問わず共通）
    weekly_apo = sum(row_number(r, "アポ数") for r in week_working_rows)
    action = stars_text(weekly_apo, [(0, 1), (3, 2), (6, 3), (10, 4), (14, 5)])
    action_line = f"行動力（週間アポ数）\n{action}（{int(weekly_apo)}件）"

    if is_closer:
        weekly_deals = sum(row_number(r, "商談数") for r in week_working_rows)
        deal = stars_text(weekly_deals, [(0, 1), (2, 2), (3, 3), (4, 4), (5, 5)])
        deal_line = f"商談力（週間商談数）\n{deal}（{int(weekly_deals)}件）"
    else:
        valid_deals = sum(row_number(r, "有効商談作成数") for r in week_working_rows)
        deal_rate = (100 * valid_deals / weekly_apo) if weekly_apo > 0 else 0
        deal = stars_text(deal_rate, [(0, 1), (6, 2), (16, 3), (26, 4), (41, 5)])
        deal_line = f"商談化力（商談作成率）\n{deal}（{round(deal_rate)}%）"

    # 「決め切る力」: クローザー＝クロージング力（契約率）、アポインター＝アポ力（アポ率）
    # 呼び名は違うが同じ閾値で評価する（ユーザー指示）
    close_bands = [(0, 1), (11, 2), (16, 3), (31, 4), (41, 5)]
    if is_closer:
        weekly_contracts = sum(row_number(r, "契約") for r in week_working_rows)
        weekly_deals_for_close = sum(row_number(r, "商談数") for r in week_working_rows)
        close_rate = (100 * weekly_contracts / weekly_deals_for_close) if weekly_deals_for_close > 0 else 0
        close = stars_text(close_rate, close_bands)
        close_line = f"クロージング力（契約率）\n{close}（{round(close_rate)}%）"
    else:
        weekly_taiwa = sum(row_number(r, "対話数") for r in week_working_rows)
        apo_rate = (100 * weekly_apo / weekly_taiwa) if weekly_taiwa > 0 else 0
        apo_power = stars_text(apo_rate, close_bands)
        close_line = f"アポ力（アポ率）\n{apo_power}（{round(apo_rate)}%）"

    if is_closer:
        # クローザーは商談に入った日は訪問が減るのが正常なので、日ごとの訪問数の波では測らない。
        # 「出勤日のうち、訪問・アポ・商談のどれかをした日の割合」＝稼働が途切れていないかで測る（ユーザー指示）
        def did_work(r: dict) -> bool:
            return any(row_number(r, c) > 0 for c in ("訪問数", "アポ数", "商談数"))

        def status(r: dict) -> str:
            sel = (r.get("properties", {}).get("出勤状況") or {}).get("select")
            return sel.get("name", "") if sel else ""
        # 出勤状況が空欄で活動も0の行は、休みの入力漏れと区別できないので判定しない
        judged = [r for r in week_working_rows if status(r) or did_work(r)]
        if judged:
            active = sum(1 for r in judged if did_work(r))
            active_pct = round(100 * active / len(judged))
            cont = stars_text(active_pct, CLOSER_CONTINUITY_BANDS)
            cont_line = f"継続力（稼働日率）\n{cont}（{active_pct}%・{active}/{len(judged)}日）"
        else:
            cont_line = "継続力（稼働日率）\n⭐⭐⭐☆☆（データ不足）"
        return "\n\n".join([
            "⚔️ 営業ステータス", action_line, deal_line, close_line, cont_line,
            f"※基準の詳細は「{STATUS_DEFINITION_TEXT}」と送ってください",
        ])

    visit_vals = [row_number(r, "訪問数") for r in week_working_rows]
    deal_vals = [row_number(r, "商談数") for r in week_working_rows]
    contract_vals = [row_number(r, "契約") for r in week_working_rows]
    cvs = [c for c in (cv_of(visit_vals), cv_of(deal_vals), cv_of(contract_vals)) if c is not None]
    if cvs:
        avg_cv = sum(cvs) / len(cvs)
        stability_pct = max(0, min(100, round((1 - avg_cv) * 100)))
        cont = stars_text(stability_pct, [(0, 1), (10, 2), (40, 3), (60, 4), (80, 5)])
        cont_line = f"継続力（安定度）\n{cont}（{stability_pct}%）"
    else:
        cont_line = "継続力（安定度）\n⭐⭐⭐☆☆（データ不足）"

    return "\n\n".join([
        "⚔️ 営業ステータス",
        action_line,
        deal_line,
        close_line,
        cont_line,
        f"※基準の詳細は「{STATUS_DEFINITION_TEXT}」と送ってください",
    ])


def build_status_definition_text(role: str) -> str:
    """「評価基準」と送られた時にReply APIで返す、⚔️営業ステータス各項目の
    ★の付け方一覧（build_status_blockの閾値と一致させる。低コスト運用: リッチメニューの
    ボタンを増やす代わりに、この合言葉テキストで確認できるようにした）。
    """
    is_closer = role == "closer"
    if is_closer:
        deal_def = "商談力（週間商談数）\n1件以下★1・2件★2・3件★3・4件★4・5件以上★5"
        close_def = "クロージング力（契約率＝契約÷商談数）\n10%以下★1・15%以下★2・30%以下★3・40%以下★4・41%以上★5"
    else:
        deal_def = "商談化力（商談作成率＝有効商談作成数÷アポ数）\n5%以下★1・15%以下★2・25%以下★3・40%以下★4・41%以上★5"
        close_def = "アポ力（アポ率＝アポ数÷対話数）\n10%以下★1・15%以下★2・30%以下★3・40%以下★4・41%以上★5"

    return "\n\n".join([
        "⚔️ 営業ステータスの評価基準",
        "行動力（週間アポ数）\n2件以下★1・3〜5件★2・6〜9件★3・10〜13件★4・14件以上★5",
        deal_def,
        close_def,
        ("継続力（稼働日率＝出勤日のうち訪問・アポ・商談のどれかをした日の割合。商談の日に訪問が減っても下がりません）\n"
         "50%未満★1・50〜69%★2・70〜84%★3・85〜94%★4・95%以上★5") if is_closer else
        ("継続力（安定度＝訪問数・商談数・契約の波の無さを0〜100%に変換）\n"
         "10%未満★1・10〜39%★2・40〜59%★3・60〜79%★4・80%以上★5"),
        "※すべて直近1週間（出勤日のみ）の実績が対象です",
    ])


def handle_status_definition_request(event: dict, closer: dict):
    """「評価基準」テキストへの応答。Reply APIのみ使用（配信数を消費しない）。"""
    reply_token = event["replyToken"]
    role = closer.get("role") or ""
    line_reply(reply_token, [{"type": "text", "text": build_status_definition_text(role)}])


# ③の数値目標。ラベルはtools/shuuji/deliver.pyのテンプレ文言と完全一致させる
# （アポインター向けテンプレは商談数・契約数に自アポ/他アポの区別がなく、その場合は
# _自アポ列にそのまま入れ、_他アポは0扱いにする＝webhook.py側の役割分岐は不要にしている）
PDCA_TARGET_LABELS = {
    "訪問数": "訪問数目標",
    "アポ数": "アポ数目標",
    "商談数（自アポ）": "商談数目標_自アポ",
    "商談数（他アポ）": "商談数目標_他アポ",
    "契約数（自アポ）": "契約数目標_自アポ",
    "契約数（他アポ）": "契約数目標_他アポ",
    "商談数": "商談数目標_自アポ",
    "契約数": "契約数目標_自アポ",
}


# 記入テンプレの見出し（新旧）。①②の行の残りは本文として拾うため、見出しをコピーしたまま
# 返信されても本文に混ざらないよう取り除く（tools/shuuji/deliver.pyのテンプレと揃える）
PDCA_PROMPTS = [
    "先週の振り返り・学び（うまくいったこと／いかなかったことと、その理由）", "先週の振り返り・学び",
    "今週の宣言を1つ（いつ・誰と・何を）", "今週の宿題を1つ（いつ・誰と・何を）", "今週の目標（数字で。日曜までの分）",
    "なぜ低いと思いますか？（原因）", "良くするために、今週何をしますか？（いつ・誰と・何を）", "今週の目標（数字で）",
]


def strip_pdca_prompts(text: str) -> str:
    for p in PDCA_PROMPTS:
        text = text.replace(p, "")
    return text.strip()


def first_int(value: str) -> int | None:
    """「180(14/16/17日 3日間稼働)」→180。全角数字も読む。最初の数字だけを使う
    （以前は行内の数字を全部つなげていたため1801416173のような値が保存されていた）。"""
    m = re.search(r"\d+", value.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    return int(m.group()) if m else None


def parse_pdca_reply(text: str) -> tuple[str, str, dict[str, int]]:
    """週次PDCAテンプレ返信（①原因／②アクションプラン／③今週の数値目標）を解析する。
    「①」「②」「③」の行を目印に、その後ろの文字を各項目とする。書式が多少崩れても
    （行が増える・数字と全角/半角が混ざる等）壊れず動くよう、大まかな目印判定に留める。
    ①が見つからなければ原因は空、②が見つからなければアクションプラン全体を
    残りのテキストとして拾う（本人の入力を極力活かし、無言で捨てない）。③は
    「ラベル：数字」の行だけを拾い、読めない行があってもスキップするだけで処理は止めない。
    """
    lines = text.splitlines()
    cause_lines: list[str] = []
    action_lines: list[str] = []
    targets: dict[str, int] = {}
    section = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(("①", "1)", "1.", "1、")):
            section = "cause"
            rest = strip_pdca_prompts(stripped.lstrip("①123456789).、. "))
            if rest:
                cause_lines.append(rest)
            continue
        if stripped.startswith(("②", "2)", "2.", "2、")):
            section = "action"
            rest = strip_pdca_prompts(stripped.lstrip("②123456789).、. "))
            if rest:
                action_lines.append(rest)
            continue
        if stripped.startswith(("③", "3)", "3.", "3、")):
            section = "targets"
            continue
        if section == "cause" and stripped:
            cause_lines.append(stripped)
        elif section == "action" and stripped:
            action_lines.append(stripped)
        elif section == "targets" and stripped:
            sep = "：" if "：" in stripped else (":" if ":" in stripped else None)
            if not sep:
                continue
            label, _, value = stripped.partition(sep)
            prop_name = PDCA_TARGET_LABELS.get(label.strip())
            number = first_int(value)
            if prop_name and number is not None:
                targets[prop_name] = number
    cause = "\n".join(cause_lines).strip()
    action = "\n".join(action_lines).strip()
    if not cause and not action and not targets:
        # ①②③の目印が見つからなかった場合、全文をアクションプランとして残す
        # （本人が書いた内容を消さない。原因欄は空のまま）
        action = text.strip()
    return cause, action, targets


def notion_create_pdca_page(member_name: str, week_start_iso: str, cause: str, action: str,
                             targets: dict[str, int], raw_text: str) -> None:
    """「📝 週次PDCA記録DB」に1行作成する。NOTION_TOKEN未設定時は何もしない。"""
    if not NOTION_TOKEN:
        return
    title = f"{member_name}_{week_start_iso}"
    properties = {
        "タイトル": {"title": [{"text": {"content": title}}]},
        "氏名": {"select": {"name": member_name}},
        "週初日": {"date": {"start": week_start_iso}},
        "原因": {"rich_text": [{"text": {"content": cause[:2000]}}]},
        "アクションプラン": {"rich_text": [{"text": {"content": action[:2000]}}]},
        "元メッセージ": {"rich_text": [{"text": {"content": raw_text[:2000]}}]},
    }
    for prop_name, value in targets.items():
        properties[prop_name] = {"number": value}
    body = json.dumps({
        "parent": {"type": "data_source_id", "data_source_id": PDCA_DATABASE_ID},
        "properties": properties,
    }).encode()
    req = urllib.request.Request(
        "https://api.notion.com/v1/pages", data=body, method="POST",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": NOTION_VERSION_V2,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20):
        pass


def handle_pdca_reply(event: dict, closer: dict):
    """週次PDCAテンプレへの返信を受け取り、Notionに保存する。
    tools/shuuji/deliver.pyが配信時にSupabase closer_line_users.pdca_pending_weekへ
    対象週の月曜日をセットしており、ここではそれが立っている間だけテンプレ返信として扱う
    （通常の録音受付フロー等より先に判定する。handle_eventの分岐順に注意）。
    """
    reply_token = event["replyToken"]
    text = event["message"]["text"]
    member_name = closer.get("closer_name") or ""
    week_start_iso = closer["pdca_pending_week"]

    cause, action, targets = parse_pdca_reply(text)
    try:
        notion_create_pdca_page(member_name, week_start_iso, cause, action, targets, text)
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        line_reply(reply_token, [{
            "type": "text",
            "text": "記入内容の保存に失敗しました。お手数ですが、今川さんに一言伝えてください。",
        }])
        return

    sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"pdca_pending_week": None})
    line_reply(reply_token, [{
        "type": "text",
        "text": "ありがとうございます、記録しました！来週のMTで振り返ります。",
    }])


def notion_query_latest_deal(closer_name: str) -> dict | None:
    """「DB 商談分析＆アポ分析（契約案件一覧）」DBから、指定クローザーの
    直近の商談日時1件を取得する。NOTION_TOKEN未設定、または該当行がなければNone。
    """
    if not NOTION_TOKEN:
        return None
    body = json.dumps({
        "filter": {"property": "クローザー", "select": {"equals": closer_name}},
        "sorts": [{"property": "商談日時", "direction": "descending"}],
        "page_size": 1,
    }).encode()
    req = urllib.request.Request(
        f"https://api.notion.com/v1/databases/{DEAL_DATABASE_ID}/query",
        data=body, method="POST",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        results = json.loads(r.read()).get("results", [])
    return results[0] if results else None


def notion_title_text(page: dict, prop_name: str) -> str:
    prop = page.get("properties", {}).get(prop_name) or {}
    return "".join(t.get("plain_text", "") for t in prop.get("title", []))


def notion_status_name(page: dict, prop_name: str) -> str:
    prop = page.get("properties", {}).get(prop_name) or {}
    status = prop.get("status")
    return status.get("name", "") if status else ""


def notion_rollup_status(page: dict, prop_name: str) -> str | None:
    """「在籍状況(名簿参照)」のような show_unique ロールアップ（selectの配列）から
    先頭の選択肢名を取り出す。未設定・空配列ならNone。
    """
    prop = page.get("properties", {}).get(prop_name) or {}
    rollup = prop.get("rollup") or {}
    for item in rollup.get("array", []):
        select = item.get("select")
        if select and select.get("name"):
            return select["name"]
    return None


def notion_query_month_deals(role_prop: str, name: str, month_start_iso: str) -> list[dict]:
    """「DB 商談分析＆アポ分析（契約案件一覧）」DBから、今月分（商談日時が月初以降）の
    本人の行を全件取得する。`role_prop`は"クローザー"または"アポインター"（本人の役割に
    応じてどちらの列で絞り込むかを切り替える）。契約/成約の集計に使う。
    """
    if not NOTION_TOKEN:
        return []
    body = json.dumps({
        "filter": {
            "and": [
                {"property": role_prop, "select": {"equals": name}},
                {"property": "商談日時", "date": {"on_or_after": month_start_iso}},
            ]
        },
        "page_size": 100,
    }).encode()
    req = urllib.request.Request(
        f"https://api.notion.com/v1/databases/{DEAL_DATABASE_ID}/query",
        data=body, method="POST",
        headers={
            "Authorization": f"Bearer {NOTION_TOKEN}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("results", [])


def count_contracts(deal_rows: list[dict]) -> tuple[int, int]:
    """月間の(契約件数, 成約件数)を返す。ユーザー指示: 「クーリングオフが来た場合、
    契約数に一旦カウントした上で、契約と成約を分けて出力」。
    - 契約（gross）: 結果が「契約」または「クーリングオフ」の件数
      （クーリングオフ発生時は結果が「契約」から「クーリングオフ」に書き換わるため、
      両方を合算することで「一旦契約になった件数」を保つ）
    - 成約（net）: 結果が今も「契約」のままの件数（クーリングオフで取り消された分を除く）
    """
    gross = sum(1 for r in deal_rows if notion_status_name(r, "結果") in ("契約", "クーリングオフ"))
    net = sum(1 for r in deal_rows if notion_status_name(r, "結果") == "契約")
    return gross, net


def contract_target(page: dict, role: str) -> int:
    """契約目標(月)。クローザーは`今月契約目標`の実数、アポインターは
    `今月予算万円 ÷ 65万円`（契約単価60〜70万円の中間値。ユーザー指示）で概算する。"""
    if role == "closer":
        t = raw_number(page, "今月契約目標")
        return int(round(t)) if t else 0
    budget = raw_number(page, "今月予算万円")
    return max(1, round(budget / 65)) if budget > 0 else 0


def build_progress_block(page: dict, role: str, gross_contracts: int, net_contracts: int) -> str:
    """📊 進捗（訪問・アポ・契約/成約の週/月の目標・実績・達成率）。
    契約行はNotion数式ではなく、その場で「DB 商談分析＆アポ分析」を集計して出す
    （クーリングオフを契約/成約に分けて出すため。notion_query_month_deals参照）。
    """
    visit_w_target = formula_number(page, "今週の必要訪問数")
    visit_w_actual = raw_number(page, "今週実績訪問数")
    visit_w_pct = round(100 * visit_w_actual / visit_w_target) if visit_w_target > 0 else 0
    visit_m_actual = raw_number(page, "今月訪問実績")
    visit_m_target = visit_m_actual + raw_number(page, "今月残り訪問数概算")
    visit_m_pct = round(100 * visit_m_actual / visit_m_target) if visit_m_target > 0 else 0

    apo_w_target = formula_number(page, "今週の必要アポ数")
    apo_w_actual = raw_number(page, "今週実績アポ数")
    apo_w_pct = round(100 * apo_w_actual / apo_w_target) if apo_w_target > 0 else 0
    apo_line = f"アポ: 週{int(apo_w_actual)}/{int(apo_w_target)}件({apo_w_pct}%)"
    if role == "appointer":
        apo_m_target = raw_number(page, "今月アポ目標概算")
        apo_m_actual = raw_number(page, "今月アポ実績")
        apo_m_pct = round(100 * apo_m_actual / apo_m_target) if apo_m_target > 0 else 0
        apo_line += f"　月{int(apo_m_actual)}/{int(apo_m_target)}件({apo_m_pct}%)"

    target = contract_target(page, role)
    pct = round(100 * net_contracts / target) if target > 0 else 0
    cooling = gross_contracts - net_contracts
    cooling_note = f"（うちクーリングオフ{cooling}件）" if cooling > 0 else ""
    contract_line = f"契約: 月{gross_contracts}件{cooling_note}／成約{net_contracts}/{target}件({pct}%)"

    return (
        "📊 進捗\n"
        f"訪問: 週{int(visit_w_actual)}/{int(visit_w_target)}件({visit_w_pct}%)　"
        f"月{int(visit_m_actual)}/{int(visit_m_target)}件({visit_m_pct}%)\n"
        f"{apo_line}\n"
        f"{contract_line}"
    )


# ---- イベント処理 ---------------------------------------------------------

# ---- 分析結果へのフィードバック（2026-10-22 ユーザー指示） ----
# 分析結果のLINEに付く「フィードバック 〇〇邸」ボタン（または同じ文言の送信）で開始し、
# 次に送った1通を、Notion「商談案件一覧」の該当ページ「フィードバック」列に追記する。
# 状態は deal_recordings の status='awaiting_feedback' の行で持つ（storage_pathは'feedback'の目印）。
# 日次Routine（商談録音分析スキル）が未報告分をまとめて今川さんに通知し、フィードバック報告済みを立てる。
FEEDBACK_TRIGGER = "フィードバック"
FEEDBACK_EXPIRE_MINUTES = 60
FEEDBACK_ASK_TEXT = ("{customer}の分析結果へのご意見ですね。次のメッセージで、具体的に教えてください。\n\n"
                     "・どの部分の評価か（採点／フェーズ別の★／断り文句／話者割合／次に試す一言 など）\n"
                     "・どう的外れか、実際はどうだったか\n"
                     "・意図してやったことがマイナス評価になっていれば、その狙いも")
FEEDBACK_THANKS_TEXT = "ご意見ありがとうございます！いただいた内容は、今後の分析の改善に活かします。"


def notion_page_id_of(url: str | None) -> str | None:
    m = re.search(r"([0-9a-f]{32})(?:\?|$)", (url or "").replace("-", ""))
    return m.group(1) if m else None


def recent_analyzed_deals(closer: dict) -> list[dict]:
    """その人が送った、またはクローザーとして関わった、分析済みの直近の商談（新しい順）。"""
    name = closer.get("closer_name")
    cond = f"line_user_id.eq.{closer['line_user_id']}"
    if name:
        cond += f",closer_name.eq.{urllib.parse.quote(name)}"
    rows = sb("GET", f"deal_recordings?or=({cond})&status=eq.done&notion_url=not.is.null"
                     "&order=received_at.desc&limit=30&select=id,customer_name,closer_name,notion_url,received_at") or []
    seen, out = set(), []
    for r in rows:  # 同じ商談の録音が複数あっても1件にまとめる
        if r["customer_name"] in seen:
            continue
        seen.add(r["customer_name"])
        out.append(r)
    return out


def notion_append_feedback(page_id: str, who: str, text: str) -> None:
    if not NOTION_TOKEN:
        raise RuntimeError("NOTION_TOKEN未設定")
    headers = {"Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": NOTION_VERSION_V2,
               "Content-Type": "application/json"}
    req = urllib.request.Request(f"https://api.notion.com/v1/pages/{page_id}", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as r:
        page = json.loads(r.read())
    old = "".join(t.get("plain_text", "") for t in page["properties"].get("フィードバック", {}).get("rich_text", []))
    today = datetime.now(timezone(timedelta(hours=9))).strftime("%m/%d")
    new = (old + "\n" if old else "") + f"【{who} {today}】{text}"
    chunks = [{"text": {"content": new[i:i + 1900]}} for i in range(0, len(new), 1900)][:100]
    body = json.dumps({"properties": {"フィードバック": {"rich_text": chunks},
                                       "フィードバック報告済み": {"checkbox": False}}}).encode()
    req = urllib.request.Request(f"https://api.notion.com/v1/pages/{page_id}", data=body, method="PATCH", headers=headers)
    with urllib.request.urlopen(req, timeout=20):
        pass


def handle_feedback(event: dict, closer: dict) -> bool:
    """フィードバックの開始・本文受け取りを処理する。処理したらTrue（他の分岐に回さない）。"""
    line_user_id = event["source"]["userId"]
    reply_token = event["replyToken"]
    text = event["message"]["text"].strip()
    if latest_pending_recording(line_user_id) is not None:
        return False  # 録音の確認フロー中は、その回答を優先する

    waiting = sb("GET", f"deal_recordings?line_user_id=eq.{line_user_id}&status=eq.awaiting_feedback"
                        "&order=received_at.desc&limit=1&select=*") or []
    if text.startswith(FEEDBACK_TRIGGER):
        deals = recent_analyzed_deals(closer)
        target = text[len(FEEDBACK_TRIGGER):].strip(" 　:：")
        match = next((d for d in deals if target and d["customer_name"] == to_customer_label(target)), None)
        if not match:
            if not deals:
                line_reply(reply_token, [{"type": "text", "text": "フィードバックの対象になる分析済みの商談が見つかりませんでした。"}])
                return True
            line_reply(reply_token, [{
                "type": "text", "text": "どの商談の分析結果についてですか？ボタンから選んでください。",
                "quickReply": quick_reply([f"{FEEDBACK_TRIGGER} {d['customer_name']}" for d in deals[:13]])}])
            return True
        for w in waiting:  # 前の待ち状態は閉じる
            sb("PATCH", f"deal_recordings?id=eq.{w['id']}", {"status": "feedback_cancelled"})
        sb("POST", "deal_recordings", {"line_user_id": line_user_id, "customer_name": match["customer_name"],
                                      "closer_name": match.get("closer_name"), "notion_url": match["notion_url"],
                                      "storage_path": "feedback", "status": "awaiting_feedback"})
        line_reply(reply_token, [{"type": "text", "text": FEEDBACK_ASK_TEXT.format(customer=match["customer_name"])}])
        return True

    if not waiting:
        return False
    row = waiting[0]
    received = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) - received > timedelta(minutes=FEEDBACK_EXPIRE_MINUTES):
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "feedback_expired"})
        return False  # 時間が経ちすぎた待ち状態は、通常のメッセージとして扱う
    page_id = notion_page_id_of(row.get("notion_url"))
    try:
        notion_append_feedback(page_id, closer.get("closer_name") or "不明", text)
    except Exception as e:
        print(f"feedback save error: {e}")
        line_reply(reply_token, [{"type": "text", "text": "保存に失敗しました。お手数ですが、今川さんに一言伝えてください。"}])
        return True
    sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "feedback_done"})
    line_reply(reply_token, [{"type": "text", "text": FEEDBACK_THANKS_TEXT}])
    return True



# ---- 毎朝の「今日の任された数字」カード（scripts/daily_mission.py）の「今日やる！」ボタン ----
# 宣言すると守りたくなる（一貫性）。返信だけで記録はしない（Reply APIは配信数に数えない）
DECLARE_TEXT = "今日やる！"


def handle_declaration(event: dict, closer: dict):
    name = closer.get("closer_name") or ""
    line_reply(event["replyToken"], [{"type": "text", "text": (
        f"{name}さん、宣言を受け取りました。🔥\n"
        "今日の数字は、あなたが任された数字です。最初の1件を、午前中に。\n"
        "終わったら、日報でその数字を報告してください。待っています。")}])



# ---- 毎朝カードからの「今月の進み具合を見る」と「目標を上げる」（scripts/daily_mission.py） ----
KPI_MONTH_TEXT = "今月の進み具合を見る"
TARGET_TRIGGER = "目標を上げる"
TARGET_EXPIRE_MINUTES = 60


def handle_kpi_month_request(event: dict, closer: dict):
    """朝のカードの「今月の進み具合を見る」。朝は今日の日報が無く単日KPIが空になるため、
    前日までの累計が入る月間ビューと、直近4週の推移ビューを返す。"""
    member_name = closer.get("closer_name")
    if not member_name:
        line_reply(event["replyToken"], [{"type": "text", "text": "お名前が未登録のため表示できません。"}])
        return
    token = make_kpi_token(member_name)
    base = f"{KPI_BASE_URL}/api/kpi?token={token}"
    line_reply(event["replyToken"], [{"type": "text", "text": (
        f"📊 {member_name}さんの今月の進み具合（48時間有効なリンクです）\n"
        f"・今月の累計（前日まで）\n{base}&view=month\n"
        f"・直近4週の推移\n{base}&view=trend")}])


def notion_set_declared_target(member_name: str, value: int, month: str) -> None:
    page = notion_query_member(member_name)
    if page is None:
        raise RuntimeError("KPIデータの行が見つかりません")
    body = json.dumps({"properties": {"宣言アポ目標": {"number": value},
                                       "宣言月": {"rich_text": [{"text": {"content": month}}]}}}).encode()
    req = urllib.request.Request(f"https://api.notion.com/v1/pages/{page['id']}", data=body, method="PATCH",
                                 headers={"Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": NOTION_VERSION,
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20):
        pass


def handle_target(event: dict, closer: dict) -> bool:
    """今月のアポ目標を、本人が宣言し直す。処理したらTrue。
    状態は deal_recordings の status='awaiting_target' の行で持つ（storage_pathは'target'の目印）。"""
    line_user_id = event["source"]["userId"]
    reply_token = event["replyToken"]
    text = event["message"]["text"].strip()
    if latest_pending_recording(line_user_id) is not None:
        return False
    name = closer.get("closer_name") or ""
    now = datetime.now(JST)
    waiting = sb("GET", f"deal_recordings?line_user_id=eq.{line_user_id}&status=eq.awaiting_target"
                        "&order=received_at.desc&limit=1&select=*") or []

    if text == TARGET_TRIGGER:
        for w in waiting:
            sb("PATCH", f"deal_recordings?id=eq.{w['id']}", {"status": "target_cancelled"})
        try:
            page = notion_query_member(name)
        except Exception:
            page = None
        cur = int(raw_number(page, "今月アポ目標概算") or 0) if page else 0
        done = int(raw_number(page, "今月アポ実績") or 0) if page else 0
        ideas = sorted({max(cur + 1, done + 2), max(cur + 2, round(done * 1.2) + 1), max(cur + 3, round(done * 1.5) + 1)})
        sb("POST", "deal_recordings", {"line_user_id": line_user_id, "storage_path": "target", "status": "awaiting_target",
                                      "customer_name": str(cur)})
        line_reply(reply_token, [{"type": "text",
            "text": (f"{name}さん、いいですね。今月のアポ目標は今{cur}件、ここまで{done}件。\n"
                     "いくつを目指しますか？数字だけ送ってください（下のボタンでも選べます）。\n"
                     "宣言した数字が、明日の朝からのカードの目標になります。"),
            "quickReply": quick_reply([f"{n}件" for n in ideas][:13])}])
        return True

    if not waiting:
        return False
    row = waiting[0]
    received = datetime.fromisoformat(row["received_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) - received > timedelta(minutes=TARGET_EXPIRE_MINUTES):
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "target_expired"})
        return False
    m = re.fullmatch(r"\s*(\d{1,3})\s*件?\s*", text.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
    if not m:
        if len(text) > 12:
            return False  # 長い文章は別の用件（日報・フィードバック等）なので横取りしない
        line_reply(reply_token, [{"type": "text", "text": "数字だけ送ってください（例: 30）。やめるときは何も送らなくて大丈夫です。"}])
        return True
    value, cur = int(m.group(1)), int(row.get("customer_name") or 0)
    if value <= cur:
        line_reply(reply_token, [{"type": "text", "text": f"今の目標は{cur}件です。それより大きい数字を送ってください。"}])
        return True
    try:
        notion_set_declared_target(name, value, now.strftime("%Y-%m"))
    except Exception as e:
        print(f"declared target save error: {e}")
        line_reply(reply_token, [{"type": "text", "text": "保存に失敗しました。お手数ですが、今川さんに一言伝えてください。"}])
        return True
    sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "target_done"})
    line_reply(reply_token, [{"type": "text", "text": (
        f"宣言、受け取りました。今月のアポ目標は{value}件です。🔥\n"
        "自分で決めた数字。みんなで見てるので、一緒に超えにいきましょう。\n明日の朝のカードから、この数字で出します。")}])
    return True



# ---- 新メニュー（困ったメモ・宣言の登録・うまくいったトーク・有力な共有・契約後の案件確認） ----
# 状態は deal_recordings のマーカー行（storage_path=種類、status='awaiting_種類'）で持つ。
# 手順は result 列、途中の入力は customer_name 列（JSON）、NotionページIDは notion_url 列に入れる。
TROUBLE_TRIGGER = "困ったメモ"
TROUBLE_REVIEW_TEXT = "困ったメモを見返す"
TALK_TEXT = "全員の商談のうまくいったトーク"
SHARE_TEXT = "最近の有力な共有"
POST_CONTRACT_TEXT = "契約後の案件確認"
FOLLOW_MENU_TEXT = "アフターフォロー確認"   # クローザーのメニュー（2026-12-16）。定義は下の「アフターフォロー確認・入金確認」の節
PAY_MENU_TEXT = "入金確認"
CLOSER_MT_TEXT = "クローザーMT"         # クローザーのメニュー。自分の振り返り・課題を、直近2週間ぶん見返す（2026-11-19 今川さん指示）
SELF_REVIEW_TEXT = "自分の振り返り"     # アポインターのメニュー。同上
REVIEW_RAW_PREFIX = "振り返り原文 "      # 「原文を見る」ボタン（振り返り原文 2026-11-18）
HW_TRIGGER = "宣言を登録する"
AP_VIEW_TEXT = "今週のアクションプランを見る"   # 月次カード（scripts/monthly_card.py）のボタン。未登録ならその場で宣言の登録に進む
HW_TRIGGER_OLD = "宿題を登録する"   # 旧ボタン（送信済みのメッセージに残っている）も受け付ける
MENU_TEXTS = {GOAL_BUTTON_TEXT, KPI_BUTTON_TEXT, ANALYSIS_BUTTON_TEXT, STATUS_DEFINITION_TEXT, DECLARE_TEXT,
              KPI_MONTH_TEXT, TARGET_TRIGGER, TROUBLE_TRIGGER, TROUBLE_REVIEW_TEXT, TALK_TEXT, SHARE_TEXT,
              POST_CONTRACT_TEXT, CLOSER_MT_TEXT, SELF_REVIEW_TEXT, HW_TRIGGER, AP_VIEW_TEXT, FOLLOW_MENU_TEXT, PAY_MENU_TEXT}
FLOW_EXPIRE_MINUTES = 60
# 宣言の登録は、途中で手が止まっても続きから再開できるよう長めにする（2026-11-05 今川さん指示）
FLOW_EXPIRE_MINUTES_BY_KIND = {"homework": 12 * 60, "postcheck": 3 * 60, "newyear": 12 * 60}
TROUBLE_DB = "406da094-9999-81ca-ab25-ff9f1b7933f5"   # 🆘 困ったメモ
TALK_DB = "406da094-9999-81e7-8615-d19651c1f165"     # 🗣 うまくいったトーク集（scripts/talk_share_sync.py が作る）
LEARN_DB = "1390f330-7195-4624-a22f-a2af7361e179"     # 📚 学び・共有ログDB
COOLING_OFF_DAYS = 8


def cancel_flows(line_user_id: str, keep: tuple = ()) -> None:
    """メニューが押されたら、途中だった質問（フィードバック・目標・困ったメモ。宣言は残す）は閉じる。
    keepに入れた種類は閉じない（宣言は、ほかのボタンを押しても消さず、あとから続きから再開できる）。"""
    kinds = ",".join(k for k in ("feedback", "target", "homework", "trouble", "postcheck", "payment", "holdlost", "holdwin", "safiecomment") if k not in keep)
    if kinds:
        sb("PATCH", f"deal_recordings?line_user_id=eq.{line_user_id}&storage_path=in.({kinds})"
                    "&status=like.awaiting*", {"status": "flow_cancelled"})


def flow_start(line_user_id: str, kind: str, step: str, data: dict | None = None, page_id: str | None = None) -> None:
    cancel_flows(line_user_id, keep=() if kind == "homework" else ("homework",))
    sb("POST", "deal_recordings", {"line_user_id": line_user_id, "storage_path": kind, "status": f"awaiting_{kind}",
                                  "result": step, "customer_name": json.dumps(data or {}, ensure_ascii=False),
                                  "notion_url": page_id})


def flow_active(line_user_id: str, kind: str) -> dict | None:
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{line_user_id}&storage_path=eq.{kind}"
                     f"&status=eq.awaiting_{kind}&order=received_at.desc&limit=1&select=*") or []
    if not rows:
        return None
    received = datetime.fromisoformat(rows[0]["received_at"].replace("Z", "+00:00"))
    if datetime.now(timezone.utc) - received > timedelta(minutes=FLOW_EXPIRE_MINUTES_BY_KIND.get(kind, FLOW_EXPIRE_MINUTES)):
        sb("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", {"status": f"{kind}_expired"})
        return {"expired": True}   # 呼び出し側で「時間が空いたので…」と返す（無言にしない）
    return rows[0]


def flow_update(row: dict, step: str | None = None, data: dict | None = None, status: str | None = None) -> None:
    patch = {}
    if step is not None:
        patch["result"] = step
    if data is not None:
        patch["customer_name"] = json.dumps(data, ensure_ascii=False)
    if status is not None:
        patch["status"] = status
    if patch:
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", patch)


def flow_data(row: dict) -> dict:
    try:
        return json.loads(row.get("customer_name") or "{}")
    except json.JSONDecodeError:
        return {}


def notion_call(method: str, path: str, body=None, version: str = NOTION_VERSION) -> dict:
    if not NOTION_TOKEN:
        raise RuntimeError("NOTION_TOKEN未設定")
    req = urllib.request.Request(
        "https://api.notion.com/v1/" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": version, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def rt(text: str) -> list:
    """Notionのrich_text（1ブロック2000字まで）。原文をそのまま、長ければ分けて入れる。"""
    return [{"text": {"content": text[i:i + 1900]}} for i in range(0, len(text), 1900)][:100] or [{"text": {"content": ""}}]


def plain(page: dict, name: str) -> str:
    p = (page.get("properties") or {}).get(name) or {}
    t, v = p.get("type"), p.get(p.get("type"))
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in v or [])
    if t in ("select", "status"):
        return (v or {}).get("name", "")
    if t == "multi_select":
        return "、".join(x.get("name", "") for x in v or [])
    if t == "date":
        return ((v or {}).get("start") or "")
    if t == "url":
        return v or ""
    if t == "number":
        return "" if v is None else str(v)
    return ""


def md(date_iso: str) -> str:
    """2026-10-25... → 10/25"""
    try:
        d = date.fromisoformat(date_iso[:10])
        return f"{d.month}/{d.day}"
    except ValueError:
        return ""


# ---------- 困ったメモ ----------
# 原文は要約せずそのままNotion「🆘 困ったメモ」に残す。本人にはまず自分で解決策を考えてもらい、
# 解決に向かわなかったものだけ「回答待ち」にする。今川さんへは毎晩21時にまとめて送る（scripts/trouble_digest.py）。
SCENES = ["入り・アポトーク", "ヒアリング", "価格提示", "切り返し", "クロージング", "その他"]
TROUBLE_ASK_TEXT = "どんな内容でお困りですか？\nここにテキストで送ってください。"
TROUBLE_IDEA_TEXT = ("メモしました。\n\nまずは自分で考えてみましょう。\n"
                     "この困りごとを解決するために、自分なら何を試せそうですか？思いつくことをそのまま送ってください。")
TROUBLE_CHECK_TEXT = "いい視点です。それを実際にやってみると、この困りごとは解決に向かいそうですか？"
EXPIRED_TEXT = "時間が空いたので、もう一度メニューからボタンを押して登録してください。"
HW_EXPIRED_TEXT = "時間が空いたので、もう一度下のボタンを押して登録してください。"


def trouble_wait_text(role: str, scene: str | None = None) -> str:
    where = "全員の商談のうまくいったトーク" if role == "closer" else "最近の有力な共有"
    head = f"「{scene}」の場面ですね。\n" if scene else ""
    return (f"{head}回答待ちとして残しました。\n次の終礼（19:30）で、解決策を一緒に考えます。\n"
            "回答はあとから、メニューの『困ったメモを見返す』でも見られます。\n\n"
            f"それまでの間、同じ場面でうまくいっている人の例はメニューの『{where}』で見られます。")


def trouble_create(name: str, text: str) -> str:
    now = datetime.now(JST)
    page = notion_call("POST", "pages", {"parent": {"database_id": TROUBLE_DB}, "properties": {
        "メモ": {"title": rt(f"{name} {now.strftime('%m/%d %H:%M')}")},
        "原文": {"rich_text": rt(text)},
        "投稿者": {"select": {"name": name}},
        "投稿日時": {"date": {"start": now.isoformat(timespec="seconds")}},
        "状態": {"select": {"name": "自己解決中"}},
    }})
    return page["id"]


def trouble_patch(page_id: str, props: dict) -> None:
    notion_call("PATCH", f"pages/{page_id}", {"properties": props})


def handle_trouble_review(event: dict, closer: dict) -> None:
    name = closer.get("closer_name") or ""
    res = notion_call("POST", f"databases/{TROUBLE_DB}/query", {
        "filter": {"property": "投稿者", "select": {"equals": name}},
        "sorts": [{"property": "投稿日時", "direction": "descending"}], "page_size": 8})["results"]
    blocks = []
    for p in res:
        state = plain(p, "状態")
        mark = {"解決": "✅解決", "自己解決": "✅自己解決", "回答待ち": "⏳回答待ち"}.get(state, "📝考え中")
        original = plain(p, "原文")
        b = f"■ {md(plain(p, '投稿日時'))} {mark}\n{original if len(original) <= 200 else original[:200] + '…'}"
        if plain(p, "本人の解決案"):
            b += f"\n【自分の解決案】{plain(p, '本人の解決案')[:150]}"
        if plain(p, "回答"):
            b += f"\n【回答】{plain(p, '回答')[:400]}"
        blocks.append(b)
    text = (f"🆘 {name}さんの困ったメモ（新しい順・本人だけに表示）\n\n" + "\n\n".join(blocks) if blocks
            else "まだ困ったメモはありません。\nメニューの『困ったメモ』から残せます。")
    try:
        shared = notion_call("POST", f"databases/{TROUBLE_DB}/query", {"filter": {"and": [
            {"property": "全員に共有OK", "checkbox": {"equals": True}}, {"property": "状態", "select": {"equals": "解決"}},
            {"property": "投稿者", "select": {"does_not_equal": name}}]},
            "sorts": [{"property": "投稿日時", "direction": "descending"}], "page_size": 3})["results"]
    except Exception:
        shared = []
    if shared:
        text += "\n\n――――――\n💡 みんなの解決済みQ&A（共有OKのもの・名前なし）\n\n" + "\n\n".join(
            f"Q. {_clip(plain(p, '原文'), 150)}\nA. {_clip(plain(p, '回答'), 250)}" for p in shared)
    line_reply(event["replyToken"], [{"type": "text", "text": text[:4900]}])


def handle_trouble(event: dict, closer: dict) -> bool:
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    name, role = closer.get("closer_name") or "", closer.get("role") or ""
    if text == TROUBLE_TRIGGER:
        flow_start(uid, "trouble", "text")
        line_reply(reply, [{"type": "text", "text": TROUBLE_ASK_TEXT}])
        return True
    row = flow_active(uid, "trouble")
    if not row or latest_pending_recording(uid) is not None:
        return False
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": EXPIRED_TEXT, "quickReply": quick_reply([TROUBLE_TRIGGER])}])
        return True
    step, page_id = row.get("result"), row.get("notion_url")
    if step == "text":
        try:
            page_id = trouble_create(name or "不明", event["message"]["text"])  # 原文はstripせずそのまま
        except Exception as e:
            print(f"trouble create error: {e}")
            line_reply(reply, [{"type": "text", "text": "保存に失敗しました。お手数ですが、今川さんに一言伝えてください。"}])
            return True
        flow_update(row, step="idea")
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"notion_url": page_id})
        line_reply(reply, [{"type": "text", "text": TROUBLE_IDEA_TEXT, "quickReply": quick_reply(["思いつかない"])}])
        return True
    if step == "idea":
        if text == "思いつかない":
            flow_update(row, step="scene")
            line_reply(reply, [{"type": "text", "text": "では、この困りごとが一番起きるのは、どの場面ですか？",
                                "quickReply": quick_reply(SCENES)}])
            return True
        trouble_patch(page_id, {"本人の解決案": {"rich_text": rt(event["message"]["text"])}})
        flow_update(row, step="check")
        line_reply(reply, [{"type": "text", "text": TROUBLE_CHECK_TEXT,
                            "quickReply": quick_reply(["解決に向かいそう", "まだ解決できない"])}])
        return True
    if step == "scene":
        if len(text) > 30:
            return False
        trouble_patch(page_id, {"起きる場面": {"rich_text": rt(text)}, "状態": {"select": {"name": "回答待ち"}}})
        flow_update(row, status="trouble_done")
        line_reply(reply, [{"type": "text", "text": trouble_wait_text(role, text)}])
        return True
    if step == "check":
        if text == "解決に向かいそう":
            trouble_patch(page_id, {"状態": {"select": {"name": "自己解決"}}})
            flow_update(row, status="trouble_done")
            line_reply(reply, [{"type": "text", "text": "その調子です。やってみた結果は、また『困ったメモ』で残してください。"}])
            return True
        if text == "まだ解決できない":
            trouble_patch(page_id, {"状態": {"select": {"name": "回答待ち"}}})
            flow_update(row, status="trouble_done")
            line_reply(reply, [{"type": "text", "text": trouble_wait_text(role)}])
            return True
        if len(text) > 15:
            return False
        line_reply(reply, [{"type": "text", "text": TROUBLE_CHECK_TEXT,
                            "quickReply": quick_reply(["解決に向かいそう", "まだ解決できない"])}])
        return True
    return False


# ---------- 宣言の登録（ボタンで答える） ----------
HW_OTHER = "その他（自分で書く）"
HW_CHOICES = {
    "appointer": ["アポ取りトークのロープレ", "訪問の入りのセリフ練習", "断られた場面の切り返し練習",
                  "できてる人に同行して学ぶ", "自分の録音を聞き返して直す", "訪問数を増やす", HW_OTHER],
    "closer": ["価格提示と切り返しの練習", "ヒアリングの掘り下げ練習", "クロージングの練習",
               "録音を聞き返して改善", "他の人の商談に同行して学ぶ", "契約後フォローの徹底", HW_OTHER],
}
# ---------- 宣言の「今週のアクションプラン例」（本人の先週の課題に合わせる。マニュアル/宣言アクションプラン例.md） ----------
HW_EXAMPLES = {   # 課題の種類 → [(ボタン名（20字まで）, 詳細＝宣言として登録される文)]
    "訪問→在宅率": [("在宅の多い時間帯に集中", "先週在宅に会えた時間帯をメモし、今週の訪問の半分以上をその時間に寄せる"),
                  ("会えた地区・家に寄せる", "在宅が多かった地区・家のタイプを3つ書き出し、今週はそこから回る"),
                  ("得意な人の回り方に同行", "在宅率の高い人の訪問に1回同行し、時間帯と順路を聞く")],
    "在宅→対面率": [("第一声のロープレ3回", "インターホンの第一声を、仲間と3回ロープレする"),
                  ("第一声を録音して聞く", "自分の第一声を録音して聞き返し、直す点を1つ決める"),
                  ("断られた一言をメモ", "インターホンで断られた一言を毎日3つメモし、言い換えを考えて試す")],
    "対面→対象率": [("2名在宅の聞き方を練習", "「ご夫婦そろってのお時間」の聞き方をロープレ3回やる"),
                  ("対象外の理由をメモ", "対象外になった理由を毎回メモし、週末に多いものを1つ直す"),
                  ("早めに条件を確認する", "会話の最初の3分で、在宅・主権者の条件を自然に確かめる順番に変える")],
    "対象→対話率": [("切り口を言い換える", "ハウクリ／メンテの切り口の言い方を2通り決め、交互に試して反応を比べる"),
                  ("最初の30秒を決める", "最初の30秒の話す順番を紙に書いて固定し、毎回その順で話す"),
                  ("できる人のトークを聞く", "対話率の高い人の録音（または同行）で、最初の一言を真似して1日試す")],
    "対話→アポ率": [("切り返しロープレ3回", "断られた直後の切り返しを、仲間と3回ロープレする"),
                  ("日程は2択で聞く", "「木曜と金曜、どちらがよいですか」の2択で日程を聞く形に統一する"),
                  ("録音を聞き返す", "自分のアポ取得の会話を録音して聞き返し、直す点を1つ決める")],
    "商談→契約率": [("価格提示後の沈黙練習", "金額提示のあと、自分から話さず待つ練習をロープレ3回やる"),
                  ("ネック別の返しを作る", "先週の保留・失注のネックを書き出し、それぞれの返しを1つずつ用意する"),
                  ("得意な人の商談に同行", "契約率の高いクローザーの商談に1回同行し、クロージングを見る")],
    "量": [("1日の訪問数を決める", "1日あたりの訪問数の目標を決め、毎晩の日報で達成を確認する"),
          ("稼働開始を前倒しする", "午前の訪問開始を30分早め、移動時間のムダを1か所減らす"),
          ("回るルートを先に決める", "前日夜に、翌日回るエリアと順路を決めてから出る")],
    "汎用_appointer": [("録音を聞き返して直す", "自分のアポ取りの会話を録音して聞き返し、直す点を1つ決めて試す"),
                     ("他の人のアポ取りに同行", "アポ取りのうまい人の訪問に同行し、第一声と切り返しから真似する1点を決める"),
                     ("ロープレを3回やる", "苦手な場面（断られた直後など）を仲間と3回ロープレする")],
    "汎用_closer": [("録音を聞き返して直す", "先週の商談録音を聞き返し、直す点を1つ決めて試す"),
                  ("他の人の商談に同行する", "契約率の高いクローザーの商談に同行し、真似する1点を決める"),
                  ("ロープレを3回やる", "苦手な場面（価格提示後・クロージング）を仲間と3回ロープレする")],
}
ISSUES_PATH = "weekly-issues/latest.json"   # 週次パイプライン（tools/shuuji/build_slides.py）が置く、人ごとの先週の課題


def weekly_issue(name: str) -> dict | None:
    """先週の課題（資料の「最優先の改善項目」と同じ）。まだ無い・古い・その人のデータが無いときはNone。"""
    try:
        raw = sb_storage_get("deal-recordings", ISSUES_PATH)
        if not raw:
            return None
        d = json.loads(raw)
        if (datetime.now(JST).date() - date.fromisoformat(d["generated"])).days > 6:   # 先週分のMT資料から作ったもの（7日以上前は古い）
            return None
        return (d.get("members") or {}).get(name)
    except Exception as e:  # noqa: BLE001 - 読めなくても宣言の登録は続ける
        print(f"weekly issue read error: {e}")
        return None


def hw_examples_for(issue: dict | None, role: str) -> tuple[str, list]:
    """(課題の種類, 例3つ)。データが無い・課題なしの人は汎用。"""
    label = (issue or {}).get("label") or ""
    if issue and issue.get("kind") in ("low", "grow"):
        if label in HW_EXAMPLES:
            return label, HW_EXAMPLES[label]
        if label.startswith("商談→契約率"):
            return "商談→契約率", HW_EXAMPLES["商談→契約率"]
        if label in ("訪問数", "アポ数", "商談数"):
            return "量", HW_EXAMPLES["量"]
    return "汎用", HW_EXAMPLES["汎用_closer" if role == "closer" else "汎用_appointer"]


HW_LOGIC = {   # 日報にトークの記載が無いときに出す、その項目の考え方（ロジック）。マニュアル/訪問営業.md の原則に沿う
    "訪問→在宅率": "在宅に会える確率を上げる考え方：在宅が多い時間帯・地区・家に寄せて回る。数を増やす前に、当たる場所に寄せる。",
    "在宅→対面率": "インターホンでの第一声で、用件（ハウクリ／メンテのご案内）を短く伝え、玄関先まで出てきてもらうことに集中する。",
    "対面→対象率": "商談は即決が前提のため、主権者2名（ご夫婦など）が揃う日程にできるかを、会話の早い段階で確かめる。",
    "対象→対話率": "最初の30秒の話す順番を決めておき、切り口（ハウクリ／メンテ）を相手に合わせて選ぶ。",
    "対話→アポ率": "断られた直後に引き下がらず、日程を2択で聞いて、ご夫婦そろって在宅の日に商談の場を設定する。",
    "商談→契約率": "その場での即決を目指し、迷っている相手には保証内容・サービス価値を丁寧に再説明する。保留は失注と同義と考える。",
    "量": "1日の訪問数・回るルートを前日に決め、毎晩の日報で達成を確認する。",
}


def hw_top_talk(issue: dict | None) -> str:
    """「うまくいったトーク」：この項目がいちばん高い人の日報（備考）にトークの記載があればそれを、無ければその項目の考え方（ロジック）を返す。"""
    if not issue or not issue.get("top_name"):
        return ""
    top, label = issue["top_name"], issue.get("label") or ""
    try:
        rows = notion_query_recent_performance(top, (datetime.now(JST).date() + timedelta(days=1)).isoformat(), 10)
        cutoff = (datetime.now(JST).date() - timedelta(days=14)).isoformat()
        hits = []
        for r in rows:
            if (row_date_iso(r) or "") < cutoff:
                continue
            for ln in notion_richtext_plain(r, "備考").splitlines():
                ln = ln.strip()
                if "獲得速報" in ln or not ln:
                    continue
                if re.search(r"「.{4,}」|トーク|セリフ|切り返し|第一声|一言", ln):
                    hits.append(ln[:160])
        if hits:
            return f"🗣 {top}さんの日報より\n" + "\n".join(f"・{h}" for h in hits[:2])
    except Exception as e:  # noqa: BLE001
        print(f"top talk read error: {e}")
    key = "商談→契約率" if label.startswith("商談→契約率") else label
    logic = HW_LOGIC.get(key)
    return f"🧭 {top}さんの日報にトークの記載はありませんでした。この項目の考え方\n{logic}" if logic else ""


def hw_issue_text(issue: dict | None, kind: str, examples: list) -> str:
    lines = []
    if issue and issue.get("kind") == "low":
        lines.append(f"📌 先週のあなたの課題\n{issue['label']}　{issue['mine']}%（全体平均 {issue['avg']}%）")
    elif issue and issue.get("kind") == "grow":
        lines.append(f"📌 先週は大きな課題はありません。伸ばすならここ\n{issue['label']}")
    else:
        lines.append("📌 先週の数字からは課題を出せませんでした。下の例から選ぶか、自分で決めてください。")
    if issue and issue.get("top_name"):
        lines.append(f"💡 この項目がいちばん高いのは{issue['top_name']}さん（{issue['top_rate']}%）。やり方を聞く・同行するのも近道です。")
    talk = hw_top_talk(issue)
    if talk:
        lines.append(talk)
    lines.append("\n今週のアクションプラン例")
    lines += [f"{chr(0x2460 + i)} {b}\n　{dtl}" for i, (b, dtl) in enumerate(examples)]
    lines.append("\n例を選ぶか、［自分で決める］で自分の言葉で宣言してください。")
    return "\n".join(lines)


HW_WHENS = ["木曜", "金曜", "木・金", "毎日", "土日"]
HW_WHOS = ["ひとりで", "リーダーと", "同じ代理店の仲間と"]
HW_METRICS = [("訪問数", "訪問数目標"), ("アポ数", "アポ数目標"), ("商談数", "商談数目標_自アポ"), ("契約数", "契約数目標_自アポ")]
APPOINTER_SKIP_METRICS = {"商談数"}   # アポインターは商談数を聞かない（実績DBでは0のため、おすすめが意味をなさない）


def hw_metrics_of(d: dict) -> list:
    """この人に聞く数字の項目。宣言登録の開始時に役割から決めて d["metrics"] に入れておく。"""
    labels = d.get("metrics") or [label for label, _ in HW_METRICS]
    return [m for m in HW_METRICS if m[0] in labels]
HW_DEFAULT_OPTS = {"訪問数": [20, 40, 60, 80], "アポ数": [3, 5, 8, 10], "商談数": [1, 2, 3, 5], "契約数": [0, 1, 2, 3]}
HW_QUESTION_Q1 = "📝 今週の宣言を登録します（約30秒・全5問）\n\n① 今週の宣言を1つ選んでください"


def recommended_targets(member: str) -> dict | None:
    """過去4週間の実績（出勤日）から、週あたりの平均を出す。データが無ければNone。"""
    today = datetime.now(JST).date()
    try:
        rows = notion_query_recent_performance(member, today.isoformat(), limit=60)
    except Exception as e:
        print(f"recommend error: {e}")
        return None
    rows = [r for r in rows if is_working_row(r) and (row_date_iso(r) or "") >= (today - timedelta(days=28)).isoformat()]
    if not rows:
        return None
    first = min(date.fromisoformat(row_date_iso(r)) for r in rows)
    weeks = min(4, max(1, -(-((today - first).days + 1) // 7)))
    prop = {"訪問数": "訪問数", "アポ数": "アポ数", "商談数": "商談数", "契約数": "契約"}
    return {label: int(round(sum(row_number(r, prop[label]) for r in rows) / weeks)) for label, _ in HW_METRICS}


HW_PACE_PROPS = {"訪問数": "今週の必要訪問数", "アポ数": "今週の必要アポ数", "商談数": "今週やるべき有効商談数", "契約数": "今週やるべき契約数"}
HW_OK_PAST, HW_OK_PACE, HW_CUSTOM = "過去データの数字でOK", "目標ペースでOK", "自分で決める"


def kpi_num(page: dict, prop_name: str) -> float | None:
    """KPIデータの数値（number・数式・ロールアップのどれでも）。無ければNone。"""
    p = (page.get("properties") or {}).get(prop_name) or {}
    t = p.get("type")
    if t == "number":
        return p.get("number")
    if t == "formula":
        return (p.get("formula") or {}).get("number")
    if t == "rollup":
        return (p.get("rollup") or {}).get("number")
    return None


def goal_pace(member: str) -> dict:
    """月目標から逆算した今週の必要数（📊個人別KPI逆算データ）。取れない項目は入れない。"""
    try:
        page = notion_query_member(member)
    except Exception as e:
        print(f"pace error: {e}")
        return {}
    if not page:
        return {}
    out = {}
    for label, prop in HW_PACE_PROPS.items():
        v = kpi_num(page, prop)
        if v is not None and v >= 0:
            out[label] = int(-(-v // 1))   # 切り上げ
    return out


def hw_options(label: str, rec: int | None, pace: int | None = None) -> list[str]:
    if rec is None and pace is not None:
        rec = pace
    if rec is None:
        return [str(n) for n in HW_DEFAULT_OPTS[label]]
    if pace is not None and pace != rec:
        return [str(n) for n in sorted({rec, pace, max(rec, pace) + max(1, round(max(rec, pace) * 0.2))})]
    if rec <= 5:
        return [str(n) for n in range(max(0, rec - 1), rec + 3)]
    return [str(n) for n in sorted({round(rec * 0.8), rec, round(rec * 1.2), round(rec * 1.5)})]


def hw_week_key(closer: dict) -> str:
    if closer.get("pdca_pending_week"):
        return closer["pdca_pending_week"]
    today = datetime.now(JST).date()
    return (today - timedelta(days=today.weekday() + 7)).isoformat()   # 先週の月曜（tools/shuuji/deliver.pyと同じ）


def hw_summary(d: dict) -> str:
    nums = "・".join(f"{label}{d.get('t_' + label, '-')}" for label, _ in hw_metrics_of(d))
    s = f"宣言：{d.get('what')}\nいつ：{d.get('when')}／誰と：{d.get('who')}\n数字：{nums}"
    if d.get("learn"):
        s += f"\n先週の学び：{d['learn']}"
    return s


def notion_save_homework(member: str, week_key: str, d: dict) -> None:
    props = {
        "アクションプラン": {"rich_text": rt(f"{d['what']}（{d['when']}／{d['who']}）")},
        "元メッセージ": {"rich_text": rt(hw_summary(d) if not d.get("source_text") else
                                       f"{d['source_text']}\n\n【Botの読み取り結果（本人確認済み）】\n{hw_summary(d)}")},
    }
    if d.get("learn"):
        props["原因"] = {"rich_text": rt(d["learn"])}
    for label, prop in hw_metrics_of(d):
        if d.get("t_" + label) is not None:
            props[prop] = {"number": int(d["t_" + label])}
    found = notion_call("POST", f"data_sources/{PDCA_DATABASE_ID}/query", {"filter": {"and": [
        {"property": "氏名", "select": {"equals": member}}, {"property": "週初日", "date": {"equals": week_key}}]},
        "page_size": 1}, NOTION_VERSION_V2)["results"]
    if found:   # 同じ週にもう行がある（議事録の反映など）ときは、重複させず上書きする
        notion_call("PATCH", f"pages/{found[0]['id']}", {"properties": props}, NOTION_VERSION_V2)
        return
    notion_call("POST", "pages", {"parent": {"type": "data_source_id", "data_source_id": PDCA_DATABASE_ID}, "properties": {
        "タイトル": {"title": rt(f"{member}_{week_key}")}, "氏名": {"select": {"name": member}},
        "週初日": {"date": {"start": week_key}}, **props}}, NOTION_VERSION_V2)


def hw_ask_number(reply: str, row: dict, d: dict, idx: int, prefix: str = "") -> None:
    label = hw_metrics_of(d)[idx][0]
    rec = (d.get("rec") or {}).get(label)
    pace = (d.get("pace") or {}).get(label)
    flow_update(row, step=f"num{idx}", data=d)
    hint = "（" + "／".join(x for x in [f"過去データ：{rec}" if rec is not None else "",
                                       f"目標ペース：{pace}" if pace is not None else ""] if x) + "）" if (rec is not None or pace is not None) else ""
    line_reply(reply, [{"type": "text", "text": f"{prefix}{label}の目標は？{hint}\n数字を送るか、ボタンで選んでください。",
                        "quickReply": quick_reply(hw_options(label, rec, pace))}])


def hw_ask_learn(reply: str, row: dict, d: dict) -> None:
    flow_update(row, step="learn", data=d)
    line_reply(reply, [{"type": "text", "text": "⑤ 先週の学びがあれば、一言どうぞ。\n（うまくいったこと／いかなかったこと、その理由。なければスキップ）",
                        "quickReply": quick_reply(["スキップ"])}])


def hw_ask_targets(reply: str, row: dict, d: dict, name: str, prefix: str = "") -> None:
    """④ 数字の目標。過去データのおすすめ・目標ペースをボタンで出す。"""
    keep = {label for label, _ in hw_metrics_of(d)}
    d["rec"] = {k: v for k, v in (recommended_targets(name) or {}).items() if k in keep}
    d["pace"] = {k: v for k, v in goal_pace(name).items() if k in keep}
    rec, pace = d["rec"], d["pace"]
    if not rec and not pace:
        hw_ask_number(reply, row, d, 0, prefix=prefix + "④ 今週の数字の目標です。過去データがまだ少ないので、1つずつ決めましょう。\n\n")
        return
    lines, buttons = [prefix + "④ 今週の数字の目標です。"], []
    if rec:
        lines.append("過去データに基づくあなたへのおすすめ：\n" + "・".join(f"{label}{rec[label]}" for label, _ in hw_metrics_of(d)))
        buttons.append(HW_OK_PAST)
    if pace:
        lines.append("月の目標に必要な今週のペース：\n" + "・".join(f"{label}{pace[label]}" for label, _ in hw_metrics_of(d) if label in pace))
        buttons.append(HW_OK_PACE)
    if rec and pace:
        lines.append("高い方を選ぶのがおすすめです。")
    buttons.append(HW_CUSTOM)
    flow_update(row, step="num_ok", data=d)
    line_reply(reply, [{"type": "text", "text": "\n\n".join(lines), "quickReply": quick_reply(buttons)}])


def hw_progress_text(d: dict) -> str:
    """宣言の登録で、何が済んでいて何がまだかを一覧にする（再開のときと、催促で使う）。"""
    labels = [label for label, _ in hw_metrics_of(d)]
    nums = [f"{label}{d['t_' + label]}" for label in labels if d.get("t_" + label) is not None]
    items = [("① 宣言", d.get("what")), ("② いつやるか", d.get("when")), ("③ 誰とやるか", d.get("who")),
             ("④ 数字の目標", "・".join(nums) if nums else None)]
    return "\n".join(f"{'✅' if v else '⬜'} {k}" + (f"：{v}" if v else "：まだ") for k, v in items)


def hw_resume_row(uid: str, closer: dict) -> dict | None:
    """途中まで進んだ宣言の登録があれば、その行を生き返らせて返す（取り消し・期限切れになった直近72時間のものも含む）。"""
    since = (datetime.now(timezone.utc) - timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&storage_path=eq.homework"
                     f"&status=in.(awaiting_homework,homework_expired,flow_cancelled)&received_at=gte.{since}"
                     "&order=received_at.desc&limit=5&select=*") or []
    week = hw_week_key(closer)
    for r in rows:
        d = flow_data(r)
        if d.get("week") == week and d.get("what"):
            sb("PATCH", f"deal_recordings?id=eq.{r['id']}",
               {"status": "awaiting_homework", "received_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
            r["status"] = "awaiting_homework"
            return r
    return None


def hw_log_unhandled(uid: str, reason: str, text: str) -> None:
    """宣言の登録に失敗した（読み取れなかった・横取りしなかった）文面を残す。あとから原因を追えるように。"""
    try:
        sb("POST", "deal_recordings", {"line_user_id": uid, "storage_path": "homework_log", "status": "logged",
                                       "result": reason, "customer_name": text[:300]})
    except Exception as e:  # noqa: BLE001 - 記録に失敗しても本処理は止めない
        print(f"hw_log_unhandled failed: {e}")


def hw_next(reply: str, row: dict, d: dict, name: str, choices: list, prefix: str = "") -> None:
    """まだ決まっていない項目を、①宣言→②いつ→③誰と→④数字→⑤学び→確認 の順に聞く。
    ボタンで1問ずつ答えた場合も、文面で送られた内容を読み取った場合も、同じ順で足りない所だけ聞く。"""
    labels = [label for label, _ in hw_metrics_of(d)]
    if not d.get("what"):
        flow_update(row, step="what", data=d)
        line_reply(reply, [{"type": "text", "text": prefix + "① 今週の宣言を1つ選んでください", "quickReply": quick_reply(choices)}])
    elif not d.get("when"):
        flow_update(row, step="when", data=d)
        line_reply(reply, [{"type": "text", "text": prefix + "② いつやりますか？", "quickReply": quick_reply(HW_WHENS)}])
    elif not d.get("who"):
        flow_update(row, step="who", data=d)
        line_reply(reply, [{"type": "text", "text": prefix + "③ 誰とやりますか？\n（名前を入力してもOKです）", "quickReply": quick_reply(HW_WHOS)}])
    elif not any(d.get("t_" + label) is not None for label in labels):
        hw_ask_targets(reply, row, d, name, prefix)
    else:
        d.setdefault("learn", "")   # 先週の学びは任意。聞かずに確認へ進める（2026-11-05 今川さん指示）
        missing = [label for label in labels if d.get("t_" + label) is None]
        if missing:   # 文面に一部の数字しか無いときは、過去データのおすすめで埋めて確認で見せる（違えば「やり直す」）
            rec = recommended_targets(name) or {}
            for label in missing:
                if rec.get(label) is not None:
                    d["t_" + label] = rec[label]
        flow_update(row, step="confirm", data=d)
        note = ("\n※" + "・".join(missing) + "は書かれていなかったので、過去データのおすすめを入れています。") if missing else ""
        line_reply(reply, [{"type": "text", "text": f"{prefix}{hw_summary(d)}{note}\n\n今週やり切れますか？",
                            "quickReply": quick_reply(["やり切る！", "やり直す"])}])


def hw_parse_text(text: str, labels: list) -> dict | None:
    """文面で送られた宣言・数字の目標を、Geminiで項目ごとに読み取る。宣言の話でなければ {"is_homework": False}。
    読み取れなかった（キー未設定・通信エラー）ときは None。"""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return None
    keys = {label: f"n{i}" for i, label in enumerate(labels)}   # 日本語のキーだと抜けることがあるため英数字のキーで聞く
    nums = "、".join(f'"{keys[label]}": {label}の目標（数字かnull）' for label in labels)
    prompt = (
        "訪問販売の営業メンバーが、週次ミーティングで決めた「今週の宣言」と「今週の数字の目標」をLINEで送ってきました。"
        "次のJSONだけを返してください。書かれていない項目は null にし、推測で埋めないでください。"
        "what は本人の言葉をできるだけそのまま短く（1文。宣言が複数あれば「、」でつなぐ）。数字は今週の目標の数（日報の実績報告ではない）。"
        "when・who は本文に書かれているときだけ入れる（「今週」はwhenに入れない）。\n"
        '{"is_homework": 今週の宣言か数字の目標を伝える文ならtrue（日報・質問・雑談ならfalse）, '
        '"what": 今週の宣言, "when": いつやるか, "who": 誰とやるか, ' + nums +
        ', "learn": 先週の学び・反省}\n\n文面:\n' + text)
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}],
                       "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": {
                           "type": "OBJECT", "required": ["is_homework"], "properties": {
                               "is_homework": {"type": "BOOLEAN"},
                               **{k: {"type": "STRING", "nullable": True} for k in ("what", "when", "who", "learn")},
                               **{keys[label]: {"type": "INTEGER", "nullable": True} for label in labels}},
                           "propertyOrdering": ["is_homework", "what", "when", "who", *keys.values(), "learn"]},
                                            "thinkingConfig": {"thinkingBudget": 0}}}).encode()
    # 無料枠は1モデル1日あたりの回数が少ない（2.5-flashは20回／日。録音分析でも使う）ため、軽いモデルから順に試す
    for model in ("gemini-2.5-flash-lite", "gemini-2.5-flash"):
        parsed = _gemini_json(model, key, body)
        if parsed is not False:
            if parsed:
                for label, k in keys.items():
                    parsed[label] = parsed.pop(k, None)
            return parsed
    return None


def _gemini_json(model: str, key: str, body: bytes):
    """GeminiにJSONで答えさせる。回数制限で使えなければ False（次のモデルを試す）、それ以外の失敗は None。"""
    req = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
        data=body, method="POST", headers={"Content-Type": "application/json"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out = json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(out)
            return parsed if isinstance(parsed, dict) else None
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:   # 短時間の回数制限なら、少し待って1回だけやり直す
                time.sleep(3)
                continue
            print(f"homework parse error ({model}): {e}")
            return False if e.code == 429 else None
        except Exception as e:  # noqa: BLE001
            print(f"homework parse error ({model}): {e}")
            return None
    return False


NY_TRIGGER = "新年の抱負を送る"          # 元日の挨拶（scripts/broadcast_text.py）のボタン
NY_UNTIL = date(2027, 1, 15)             # この日まで、抱負の返信を受け付ける


def handle_newyear(event: dict, closer: dict) -> bool:
    """新年の抱負の返信を受け取って保存する（2026-12-24 今川さん指示）。
    保存先は deal_recordings（storage_path=newyear_goal）。Notion「🎍 新年の抱負 2027」への登録は、今川さんのセッション側が取り込む
    （Notion連携のトークンはこのDBに権限が無いため）。ボタン→次の1通、または「抱負」で始まる1通を受け付ける。"""
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    if datetime.now(timezone(timedelta(hours=9))).date() > NY_UNTIL:
        return False
    name = closer.get("closer_name") or ""
    goal = None
    if text == NY_TRIGGER:
        flow_start(uid, "newyear", "text", {})
        line_reply(reply, [{"type": "text", "text": "新年の抱負を、そのまま1通で送ってください。（今年こうなりたい、これをやる、など自由に）"}])
        return True
    row = flow_active(uid, "newyear")
    if row and not row.get("expired") and len(text) <= 600 and text not in MENU_TEXTS:
        goal = text
        flow_update(row, status="newyear_done")
    elif text.startswith("抱負") and len(text) > 4:
        goal = text.lstrip("抱負").lstrip("：:　 \n")[:600] or text
    if not goal:
        return False
    sb("POST", "deal_recordings", {"line_user_id": uid, "storage_path": "newyear_goal", "status": "saved", "result": "pending_notion",
                                  "customer_name": json.dumps({"name": name, "goal": goal}, ensure_ascii=False)})
    line_reply(reply, [{"type": "text", "text": f"{name}さんの新年の抱負、受け取りました。登録しました。\n\n「{goal[:200]}」\n\n今年もよろしくお願いいたします。"}])
    try:
        admin = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
        if admin and name != ADMIN_NAME:
            line_push(admin[0]["line_user_id"], [{"type": "text", "text": f"🎍 {name}さんの新年の抱負\n{goal[:300]}"}])
    except Exception as e:  # noqa: BLE001
        print(f"newyear admin notify failed: {e}")
    return True


APO_REG_TRIGGER = "アポを登録"
APO_EDIT_TRIGGER = "アポ案件編集"
DEAL_EDIT_TRIGGER = "商談案件編集"
APO_REG_HOOKS = ["キッチン", "お風呂", "洗面所", "トイレ", "その他"]
APO_REG_WHO = ["奥様", "旦那様", "ご夫婦", "その他"]
APO_REG_AGES = ["20代", "30代", "40代", "50代", "60代", "70代以上"]
APO_REG_BUILT = ["新築〜5年", "5〜10年", "10〜20年", "20〜30年", "30年以上", "不明"]
APO_REG_BOILER = ["エコキュート", "エコジョーズ（都市ガス）", "エコジョーズ（プロパン）", "それ以外", "不明"]
# 給湯器の答え → (Notionの「給湯器」, Notionの「エネルギー」)。エコキュートはコンロがガスの可能性があるので、エネルギーは決めない
APO_REG_BOILER_MAP = {"エコキュート": (["エコキュート"], ""), "エコジョーズ（都市ガス）": (["エコジョーズ"], "都市ガス"),
                      "エコジョーズ（プロパン）": (["エコジョーズ"], "プロパンガス")}
APO_REG_JST = timezone(timedelta(hours=9))


def parse_apo_datetime(text: str, today: date) -> datetime | None:
    """「12/27 10:00」「12月27日 10時半」「明日 13時」などを読み取る（時刻が無ければ None）。"""
    t = text.strip().translate(str.maketrans("０１２３４５６７８９：／", "0123456789:/"))
    day = None
    m = re.search(r"(\d{1,2})\s*[/月]\s*(\d{1,2})\s*日?", t)
    if m:
        mo, dd = int(m.group(1)), int(m.group(2))
        yr = today.year
        try:
            day = date(yr, mo, dd)
            if (today - day).days > 60:
                day = date(yr + 1, mo, dd)
        except ValueError:
            return None
        t = t[:m.start()] + " " + t[m.end():]
    elif "明後日" in t:
        day = today + timedelta(days=2)
    elif "明日" in t:
        day = today + timedelta(days=1)
    elif "今日" in t:
        day = today
    else:
        m = re.search(r"(\d{1,2})\s*日", t)
        if m:
            dd = int(m.group(1))
            try:
                day = date(today.year, today.month, dd)
                if day < today:
                    day = date(today.year + (today.month == 12), today.month % 12 + 1, dd)
            except ValueError:
                return None
            t = t[:m.start()] + " " + t[m.end():]
    if not day:
        return None
    m = re.search(r"(\d{1,2})\s*(?::|時)\s*(\d{2}|半)?", t)
    if not m:
        return None
    hh = int(m.group(1))
    mm = 30 if m.group(2) == "半" else int(m.group(2) or 0)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=APO_REG_JST)


def apo_reg_summary(d: dict) -> str:
    when = datetime.fromisoformat(d["when"])
    return (f"【アポ登録の確認（テスト）】\n邸名：{d['name']}\n市区町村：{d['area']}\n"
            f"日時：{when.month}/{when.day}（{'月火水木金土日'[when.weekday()]}）{when:%H:%M}\n地図：{d['map'] or 'なし'}\n"
            f"フック：{d['hook']}／対応者：{d['who']}／年代：{d['age']}\n築年数：{d['built']}／給湯器：{d['boiler']}\nメモ：{d['memo'] or 'なし'}")


def apo_reg_create(d: dict, registrant: str) -> str:
    """商談DBに「商談予定」の行を作る。テスト中は邸名に【テスト】を付け、備考に印を残す（カレンダーにはまだ反映しない）。"""
    note = f"対応者：{d['who']}／フック：{d['hook']}／給湯器：{d['boiler']}" + (f"／メモ：{d['memo']}" if d["memo"] else "") + "／（LINEのアポ登録・テスト）"
    props = {
        "お客様名": {"title": rt("【テスト】" + d["name"])},
        "結果": {"status": {"name": "商談予定"}},
        "商談日時": {"date": {"start": d["when"]}},
        "アポインター": {"select": {"name": registrant}},
        "エリア": {"rich_text": rt(d["area"])},
        "住所": {"rich_text": rt(d["map"] or "")},
        "ハウクリ": {"checkbox": True},
        "アポ種別": {"select": {"name": "ハウクリ"}},
        "備考": {"rich_text": rt(note[:1900])},
    }
    if d["age"] in APO_REG_AGES:
        props["年齢層（世帯主）"] = {"select": {"name": d["age"]}}
    if d["built"] in APO_REG_BUILT:
        props["築年数"] = {"select": {"name": d["built"]}}
    boiler, energy = APO_REG_BOILER_MAP.get(d["boiler"], ([], ""))
    if boiler:
        props["給湯器"] = {"multi_select": [{"name": b} for b in boiler]}
    if energy:
        props["エネルギー"] = {"select": {"name": energy}}
    page = notion_call("POST", "pages", {"parent": {"database_id": DEAL_DATABASE_ID}, "properties": props})
    return page.get("url", "")


def handle_apo_register(event: dict, closer: dict) -> bool:
    """LINEでアポを登録する（2026-12-24 今川さん指示。今川さんだけで試す。登録先はNotion商談DBのみ。カレンダー反映はまだ）。
    質問は全部「返信」で進めるので、LINEの月の通数には数えられない。"""
    if closer.get("closer_name") != ADMIN_NAME:
        return False
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    if text == APO_EDIT_TRIGGER:   # 中身はこれから作る
        line_reply(reply, [{"type": "text", "text": f"【準備中】「{text}」はこれから作ります。\n過去の案件を探して、日時などをボタンで直せるようにします。",
                            "quickReply": quick_reply([APO_REG_TRIGGER])}])
        return True
    if text in (APO_REG_TRIGGER, "アポ登録"):
        flow_start(uid, "apo_reg", "name", {})
        line_reply(reply, [{"type": "text", "text": "【テスト】アポ登録を始めます。\n邸名を送ってください（例：田中邸）。\nやめるときは「キャンセル」と送ってください。"}])
        return True
    row = flow_active(uid, "apo_reg")
    if not row:
        return False
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。もう一度「アポを登録」と送ってください。",
                            "quickReply": quick_reply([APO_REG_TRIGGER])}])
        return True
    step, d = row.get("result"), flow_data(row)
    if text == "キャンセル":
        flow_update(row, status="apo_reg_cancel")
        line_reply(reply, [{"type": "text", "text": "アポ登録をやめました。"}])
        return True
    if text == "やり直す":
        flow_update(row, step="name", data={})
        line_reply(reply, [{"type": "text", "text": "最初からやり直します。邸名を送ってください。"}])
        return True
    if len(text) > 300 and step != "memo":
        return False   # 長い文章は別の用件（報告など）なので横取りしない

    def ask(next_step: str, msg: str, opts: list[str] | None = None) -> bool:
        flow_update(row, step=next_step, data=d)
        m = {"type": "text", "text": msg}
        if opts:
            m["quickReply"] = quick_reply(opts)
        line_reply(reply, [m])
        return True

    if step == "name":
        d["name"] = text if text.endswith("邸") else text + "邸"
        return ask("area", "市区町村を送ってください（例：西宮市）。")
    if step == "area":
        d["area"] = text
        return ask("when", "アポの日時を送ってください。\n例：12/27 10:00　／　明日 13時半")
    if step == "when":
        dtm = parse_apo_datetime(text, datetime.now(APO_REG_JST).date())
        if not dtm:
            return ask("when", "日付と時刻が読み取れませんでした。\n例：12/27 10:00　／　明日 13時半")
        d["when"] = dtm.isoformat()
        return ask("map", "地図リンクを貼ってください（なければ「なし」）。")
    if step == "map":
        d["map"] = "" if text == "なし" else text[:300]
        return ask("hook", "ハウスクリーニングのフックは？", APO_REG_HOOKS)
    if step == "hook":
        d["hook"] = text
        return ask("who", "対応してくれた人は？", APO_REG_WHO)
    if step == "who":
        if text == "その他":
            return ask("who_free", "対応してくれた人を送ってください（例：お母様、ご主人のお父様）。")
        d["who"] = text[:30]   # ボタン以外の答えも、そのまま登録する
        return ask("age", "世帯主の年代は？", APO_REG_AGES)
    if step == "who_free":
        d["who"] = text[:30]
        return ask("age", "世帯主の年代は？", APO_REG_AGES)
    if step == "age":
        d["age"] = text
        return ask("built", "築年数は？", APO_REG_BUILT)
    if step == "built":
        d["built"] = text
        return ask("boiler", "給湯器は？", APO_REG_BOILER)
    if step == "boiler":
        d["boiler"] = text
        return ask("memo", "人柄や話した内容など、メモがあれば送ってください（なければ「なし」）。")
    if step == "memo":
        d["memo"] = "" if text == "なし" else text[:600]
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": apo_reg_summary(d)[:4800], "quickReply": quick_reply(["この内容で登録", "やり直す", "キャンセル"])}])
        return True
    if step == "confirm":
        if text != "この内容で登録":
            line_reply(reply, [{"type": "text", "text": "「この内容で登録」「やり直す」「キャンセル」から選んでください。",
                                "quickReply": quick_reply(["この内容で登録", "やり直す", "キャンセル"])}])
            return True
        try:
            url = apo_reg_create(d, closer.get("closer_name") or ADMIN_NAME)
        except Exception as e:  # noqa: BLE001
            print(f"apo_reg create failed: {e}")
            line_reply(reply, [{"type": "text", "text": "登録に失敗しました。もう一度「この内容で登録」を押してください。", "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
            return True
        flow_update(row, status="apo_reg_done")
        line_reply(reply, [{"type": "text", "text": f"登録しました（テスト）。\n{url}\n\nカレンダーへの反映は、まだしていません。続けて登録するときは「アポを登録」と送ってください。",
                            "quickReply": quick_reply([APO_REG_TRIGGER])}])
        return True
    return False


DEAL_RESULTS = ["契約", "保留", "失注", "リスケ", "AC"]
DEAL_PRODUCTS = ["浄水器のみ", "バブルのみ", "浄水器＋バブル", "保証のみ", "その他"]
DEAL_PAYS = ["現金一括", "ローン", "月額", "その他"]


def deal_res_open_rows(name: str) -> list[dict]:
    """自分が関わった「商談予定」「保留」の案件（新しい順）。アポ登録した案件に、結果を紐づけるための一覧。"""
    f = {"and": [{"or": [{"property": "結果", "status": {"equals": "商談予定"}}, {"property": "結果", "status": {"equals": "保留"}}]},
                 {"or": [{"property": "アポインター", "select": {"equals": name}}, {"property": "クローザー", "select": {"equals": name}}]}]}
    return notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": f, "page_size": 10,
                       "sorts": [{"property": "商談日時", "direction": "descending"}]}).get("results", [])


DEAL_ACTIONS = ["結果を更新", "日時を直す", "工事日を直す", "金額を直す", "メモを追記"]


def deal_res_search(q: str) -> list[dict]:
    """邸名の一部で、全期間の案件を新しい順に探す（今川さんは全員分）。"""
    key = q.strip().rstrip("邸")
    if not key:
        return []
    return notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"property": "お客様名", "title": {"contains": key}},
                       "page_size": 8, "sorts": [{"property": "商談日時", "direction": "descending"}]}).get("results", [])


def deal_res_detail(row: dict) -> str:
    """誰アポの何日の何時の商談か、結果は何か（一覧に出す1行）。"""
    pr = row.get("properties") or {}
    nm = notion_title_text(row, "お客様名")
    start = ((pr.get("商談日時") or {}).get("date") or {}).get("start") or ""
    when = ""
    if len(start) >= 10:
        try:
            dt0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
            if "T" in start:
                dt0 = dt0.astimezone(APO_REG_JST)
                when = f"{dt0.month}/{dt0.day}({'月火水木金土日'[dt0.weekday()]}) {dt0:%H:%M}"
            else:
                when = f"{dt0.month}/{dt0.day}({'月火水木金土日'[dt0.weekday()]})"
        except ValueError:
            when = start[:10]
    ap = ((pr.get("アポインター") or {}).get("select") or {}).get("name") or "未設定"
    cl = ((pr.get("クローザー") or {}).get("select") or {}).get("name") or "未定"
    res = ((pr.get("結果") or {}).get("status") or {}).get("name") or "未設定"
    return f"{nm}｜{when}｜{ap}アポ｜クローザー:{cl}｜{res}"


def deal_res_label(row: dict) -> str:
    nm = notion_title_text(row, "お客様名")
    start = (((row.get("properties") or {}).get("商談日時") or {}).get("date") or {}).get("start") or ""
    md = f"{int(start[5:7])}/{int(start[8:10])}" if len(start) >= 10 else ""
    return f"{nm} {md}".strip()[:20]


def deal_res_amount(text: str) -> tuple[float, str | None] | None:
    """「150」「150万＋税」「165万税込」→（数字の万円, 税抜か税込か）。税込・税抜どちらとも書いてなければ None を返して聞き返す。"""
    m = re.search(r"\d+(?:\.\d+)?", text.translate(str.maketrans("０１２３４５６７８９．", "0123456789.")))
    if not m:
        return None
    t = text.replace("＋", "+")
    kind = "incl" if "税込" in t else ("ex" if ("税抜" in t or "税別" in t or "+税" in t or "+ 税" in t) else None)
    return float(m.group(0)), kind


def deal_res_money(v: float, kind: str) -> tuple[float, int]:
    """（税抜の万円, 税込の円）"""
    return (v / 1.1 if kind == "incl" else v), round((v if kind == "incl" else v * 1.1) * 10000)


def deal_res_summary(d: dict) -> str:
    r = d["result"]
    if r == "編集":
        return f"【編集の確認（テスト）】\n案件：{d['label']}\n{d['edit_label']}"
    lines = [f"【商談結果の確認（テスト）】\n案件：{d['label']}\n結果：{r}"]
    if r == "契約":
        lines += [f"商材：{d['product']}", f"金額：{d['ex_man']:g}万（税抜）／{d['yen']:,}円（税込）", f"支払方法：{d['pay']}",
                  f"工事希望：{d['w1_label']}" + (f"／第2 {d['w2_label']}" if d.get("w2_label") else ""), f"メモ：{d.get('memo') or 'なし'}"]
    elif r == "保留":
        lines += [f"再訪・連絡の予定：{d['revisit']}", f"保留の理由：{d['reason']}"]
    elif r == "失注":
        lines += [f"失注の理由：{d['reason']}"]
    elif r == "リスケ":
        lines += [f"新しい日時：{d['new_label']}"]
    return "\n".join(lines)


def deal_res_apply(d: dict, who: str) -> None:
    """選んだ案件（アポ登録した行）に、結果を書き込む。結果履歴にも残す。"""
    row = notion_call("GET", f"pages/{d['page_id']}")
    today = datetime.now(APO_REG_JST).date()
    r = d["result"]
    hist = notion_richtext_plain(row, "結果履歴")
    if r == "編集":   # 結果は変えずに、日時・工事日・金額・メモを直す
        k = d["edit"]
        eprops: dict = {}
        if k == "when":
            eprops["商談日時"] = {"date": {"start": d["val"]}}
        elif k == "work":
            eprops["工事予定日"] = {"date": {"start": d["val"]}}
        elif k == "money":
            eprops["売上金額"] = {"number": d["yen"]}
        elif k == "memo":
            note = notion_richtext_plain(row, "備考")
            eprops["備考"] = {"rich_text": rt(((note + "／") if note else "") + d["val"])}
        eprops["結果履歴"] = {"rich_text": rt(((hist + "\n") if hist else "") + f"{today.isoformat()} 編集：{d['edit_label']}（LINE）")}
        notion_call("PATCH", f"pages/{d['page_id']}", {"properties": eprops})
        return
    props: dict = {"クローザー": {"select": {"name": who}}}
    if r == "リスケ":
        props.update({"結果": {"status": {"name": "商談予定"}}, "商談日時": {"date": {"start": d["new_when"]}},
                      "再訪予定": {"rich_text": rt(d["new_label"])}})
        entry = f"{today.isoformat()} リスケ→{d['new_label']}（LINE登録）"
        props.pop("クローザー")
    else:
        props["結果"] = {"status": {"name": r}}
        entry = f"{today.isoformat()} {r}（LINE登録）"
        if r == "契約":
            props.update({"商材": {"multi_select": [{"name": d["product"]}]}, "売上金額": {"number": d["yen"]},
                          "支払方法": {"select": {"name": d["pay"]}}, "契約日": {"date": {"start": today.isoformat()}},
                          "工事予定日": {"date": {"start": d["w1"]}}})
            note = notion_richtext_plain(row, "備考")
            extra = (f"工事第2希望：{d['w2_label']}" if d.get("w2_label") else "") + (f"／メモ：{d['memo']}" if d.get("memo") else "")
            if extra:
                props["備考"] = {"rich_text": rt((note + "／" if note else "") + extra.strip("／"))}
        elif r == "保留":
            props.update({"再訪予定": {"rich_text": rt(d["revisit"])}, "ネック・保留理由": {"rich_text": rt(d["reason"])}, "初回登録時_保留": {"checkbox": True}})
        elif r == "失注":
            props["ネック・保留理由"] = {"rich_text": rt(d["reason"])}
    props["結果履歴"] = {"rich_text": rt(((hist + "\n") if hist else "") + entry)}
    notion_call("PATCH", f"pages/{d['page_id']}", {"properties": props})


def handle_deal_result(event: dict, closer: dict) -> bool:
    """商談案件編集：アポ登録した案件を選んで、結果（契約・保留・失注・リスケ・AC）を同じ行に登録する（2026-12-24 今川さん指示。今川さんだけで試す）。
    契約書が未記入の契約は、運用ルールどおり保留として扱う。質問は全部「返信」なので通数に数えられない。"""
    if closer.get("closer_name") != ADMIN_NAME:
        return False
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    who = closer.get("closer_name") or ADMIN_NAME
    if text == DEAL_EDIT_TRIGGER:
        flow_start(uid, "deal_res", "q", {})
        line_reply(reply, [{"type": "text", "text": "どの案件ですか？邸名を送ってください（例：田中邸）。\n自分の直近の案件から選ぶときは「直近の案件」。\nやめるときは「キャンセル」。",
                            "quickReply": quick_reply(["直近の案件"])}])
        return True
    row = flow_active(uid, "deal_res")
    if not row:
        return False
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。もう一度「商談案件編集」を押してください。"}])
        return True
    step, d = row.get("result"), flow_data(row)
    if text == "キャンセル":
        flow_update(row, status="deal_res_cancel")
        line_reply(reply, [{"type": "text", "text": "商談結果の登録をやめました。"}])
        return True
    if len(text) > 300:
        return False

    def ask(next_step: str, msg: str, opts: list[str] | None = None) -> bool:
        flow_update(row, step=next_step, data=d)
        m = {"type": "text", "text": msg}
        if opts:
            m["quickReply"] = quick_reply(opts)
        line_reply(reply, [m])
        return True

    today = datetime.now(APO_REG_JST).date()

    def ask_confirm() -> bool:
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": deal_res_summary(d), "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
        return True

    if step == "q":
        rows = deal_res_open_rows(who) if text == "直近の案件" else deal_res_search(text)
        if not rows:
            return ask("q", "その案件は見つかりませんでした。邸名をもう一度送ってください（例：田中邸）。", ["直近の案件"])
        rows = rows[:8]
        d["rows"] = {f"{i + 1}. {deal_res_label(r)}"[:20]: r["id"] for i, r in enumerate(rows)}
        lines = [f"{i + 1}. {deal_res_detail(r)}" for i, r in enumerate(rows)]
        flow_update(row, step="pick", data=d)
        line_reply(reply, [{"type": "text", "text": "どの案件ですか？選んでください。\n\n" + "\n".join(lines),
                            "quickReply": quick_reply(list(d["rows"]))}])
        return True
    if step == "pick":
        rows_map = d.get("rows") or {}
        pid = rows_map.get(text) or next((v for k, v in rows_map.items() if text == k.split(".")[0]), None)
        if not pid:
            return ask("pick", "一覧から選んでください。", list(rows_map)[:12])
        d["page_id"] = pid
        d["label"] = next(k for k, v in rows_map.items() if v == pid).split(". ", 1)[-1]
        d.pop("rows", None)
        return ask("action", f"「{d['label']}」をどうしますか？\n・結果を更新：契約・保留・失注・リスケ・ACを入れる\n・直す：日時・工事日・金額・メモを編集する", DEAL_ACTIONS)
    if step == "action":
        if text == "結果を更新":
            return ask("result", f"「{d['label']}」の結果は？\n（契約書が未記入の契約は「保留」にしてください）", DEAL_RESULTS)
        kinds = {"日時を直す": ("e_when", "商談の新しい日時を送ってください（例：12/27 10:00）。"),
                 "工事日を直す": ("e_work", "工事の日時を送ってください（例：12/27 14:00）。"),
                 "金額を直す": ("e_money", "金額を送ってください。（例：150万＋税、165万税込）"),
                 "メモを追記": ("e_memo", "追記するメモを送ってください。")}
        if text not in kinds:
            return ask("action", "ボタンから選んでください。", DEAL_ACTIONS)
        d["result"], d["edit_kind"] = "編集", text
        st, msg = kinds[text]
        return ask(st, msg)
    if step == "result":
        if text not in DEAL_RESULTS:
            return ask("result", "結果をボタンから選んでください。", DEAL_RESULTS)
        d["result"] = text
        if text == "契約":
            return ask("sign", "契約書は記入済みですか？", ["記入済み", "未記入（保留にする）"])
        if text == "保留":
            return ask("revisit", "いつ、どうやって連絡・再訪しますか？（例：12/25までに連絡、12/26 16時に再訪）")
        if text == "失注":
            return ask("reason", "失注の理由を一言で送ってください。")
        if text == "リスケ":
            return ask("new_when", "新しい日時を送ってください（例：12/27 10:00）。日時がまだ決まっていなければ「未定」。")
        d["confirm"] = True
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": deal_res_summary(d), "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
        return True
    if step == "sign":
        if text.startswith("未記入"):
            d["result"] = "保留"
            return ask("revisit", "契約書が未記入のため保留で登録します。\nいつ、どうやって契約書の記入・再訪をしますか？（例：12/26 16時に再訪）")
        d["signed"] = True
        return ask("product", "商材は？", DEAL_PRODUCTS)
    if step == "product":
        d["product"] = text if text in DEAL_PRODUCTS else "その他"
        return ask("amount", "金額を送ってください。（例：150 ＝150万円＋税。税込なら「165万税込」）")
    if step in ("amount", "e_money"):
        a = deal_res_amount(text)
        if not a:
            return ask(step, "金額が読み取れませんでした。例：150万＋税 ／ 165万税込")
        v, kind = a
        if kind is None:   # 税抜か税込か分からないときは、聞き返す
            d["amt_v"] = v
            return ask("tax_" + step, f"{v:g}万円は、税抜（＋税）ですか？税込ですか？", ["税抜（＋税）", "税込"])
        d["ex_man"], d["yen"] = deal_res_money(v, kind)
        if step == "e_money":
            d["edit"], d["edit_label"] = "money", f"売上金額を {d['ex_man']:g}万（税抜）／{d['yen']:,}円（税込）に変更"
            return ask_confirm()
        return ask("pay", "支払方法は？", DEAL_PAYS)
    if step in ("tax_amount", "tax_e_money"):
        if text not in ("税抜（＋税）", "税込"):
            return ask(step, f"{d['amt_v']:g}万円は、税抜（＋税）ですか？税込ですか？", ["税抜（＋税）", "税込"])
        d["ex_man"], d["yen"] = deal_res_money(d["amt_v"], "incl" if text == "税込" else "ex")
        if step == "tax_e_money":
            d["edit"], d["edit_label"] = "money", f"売上金額を {d['ex_man']:g}万（税抜）／{d['yen']:,}円（税込）に変更"
            return ask_confirm()
        return ask("pay", "支払方法は？", DEAL_PAYS)
    if step in ("e_when", "e_work"):
        dtm = parse_apo_datetime(text, today)
        if not dtm:
            return ask(step, "日付と時刻が読み取れませんでした。例：12/27 14:00")
        d["val"] = dtm.isoformat()
        d["edit"] = "when" if step == "e_when" else "work"
        d["edit_label"] = ("商談日時" if step == "e_when" else "工事予定日") + f"を {dtm.month}/{dtm.day} {dtm:%H:%M} に変更"
        return ask_confirm()
    if step == "e_memo":
        d["val"], d["edit"], d["edit_label"] = text[:300], "memo", f"メモを追記：{text[:60]}"
        return ask_confirm()
    if step == "pay":
        d["pay"] = text if text in DEAL_PAYS else "その他"
        return ask("w1", "工事の第1希望の日時を送ってください（例：12/27 10:00）。")
    if step == "w1":
        dtm = parse_apo_datetime(text, today)
        if not dtm:
            return ask("w1", "日付と時刻が読み取れませんでした。例：12/27 10:00")
        d["w1"], d["w1_label"] = dtm.isoformat(), f"{dtm.month}/{dtm.day} {dtm:%H:%M}"
        return ask("w2", "第2希望の日時は？（なければ「なし」）", ["なし"])
    if step == "w2":
        if text != "なし":
            dtm = parse_apo_datetime(text, today)
            if not dtm:
                return ask("w2", "日付と時刻が読み取れませんでした。例：12/28 10:00（なければ「なし」）", ["なし"])
            d["w2_label"] = f"{dtm.month}/{dtm.day} {dtm:%H:%M}"
        return ask("memo", "メモがあれば送ってください（なければ「なし」）。", ["なし"])
    if step == "memo":
        d["memo"] = "" if text == "なし" else text[:300]
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": deal_res_summary(d), "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
        return True
    if step == "revisit":
        d["revisit"] = text[:200]
        return ask("reason", "保留の理由（ネック）を一言で送ってください。")
    if step == "reason":
        d["reason"] = text[:300]
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": deal_res_summary(d), "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
        return True
    if step == "new_when":
        if text == "未定":
            d["new_when"], d["new_label"] = None, "日時未定"
        else:
            dtm = parse_apo_datetime(text, today)
            if not dtm:
                return ask("new_when", "日付と時刻が読み取れませんでした。例：12/27 10:00（未定なら「未定」）")
            d["new_when"], d["new_label"] = dtm.isoformat(), f"{dtm.month}/{dtm.day} {dtm:%H:%M}"
        flow_update(row, step="confirm", data=d)
        line_reply(reply, [{"type": "text", "text": deal_res_summary(d), "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
        return True
    if step == "confirm":
        if text != "この内容で登録":
            line_reply(reply, [{"type": "text", "text": "「この内容で登録」か「キャンセル」を選んでください。", "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
            return True
        try:
            if d["result"] == "リスケ" and not d.get("new_when"):
                d["new_when"] = None
            deal_res_apply(d, who)
        except Exception as e:  # noqa: BLE001
            print(f"deal_res apply failed: {e}")
            line_reply(reply, [{"type": "text", "text": "登録に失敗しました。もう一度「この内容で登録」を押してください。", "quickReply": quick_reply(["この内容で登録", "キャンセル"])}])
            return True
        flow_update(row, status="deal_res_done")
        line_reply(reply, [{"type": "text", "text": (f"直しました（テスト）。\n「{d['label']}」：{d['edit_label']}" if d["result"] == "編集" else f"登録しました（テスト）。\n「{d['label']}」を {d['result']} にしました。アポ登録した同じ行に結果が入っています。"),
                            "quickReply": quick_reply([DEAL_EDIT_TRIGGER, APO_REG_TRIGGER])}])
        return True
    return False


ACC_LIST_TEXT = "工事予定案件一覧"          # 経理（role=accounting）のメニューのボタン（2026-12-25 今川さん指示）
ACC_WORK_DS = "387d697b-920f-4baf-8e68-a20e5ac69d00"   # 施工案件一覧
ACC_WD = "月火水木金土日"


def acc_prop_text(page: dict, k: str) -> str:
    p = (page.get("properties") or {}).get(k) or {}
    t = p.get("type")
    if t in ("title", "rich_text"):
        return "".join(x.get("plain_text", "") for x in p.get(t) or [])
    if t in ("select", "status"):
        return (p.get(t) or {}).get("name", "")
    if t == "multi_select":
        return "・".join(x["name"] for x in p.get(t) or [])
    return ""


def acc_date(page: dict, k: str) -> str:
    return ((((page.get("properties") or {}).get(k) or {}).get("date")) or {}).get("start") or ""


def acc_when(iso: str) -> str:
    d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if "T" in iso:
        d = d.astimezone(JST)
        return f"{d.month}/{d.day}({ACC_WD[d.weekday()]}) {d:%H:%M}"
    return f"{d.month}/{d.day}({ACC_WD[d.weekday()]})"


def acc_query_all(path: str, body: dict, version: str) -> list[dict]:
    out, cur = [], None
    while True:
        b = dict(body, page_size=100)
        if cur:
            b["start_cursor"] = cur
        r = notion_call("POST", path, b, version)
        out += r.get("results", [])
        if not r.get("has_more"):
            return out
        cur = r.get("next_cursor")


def acc_upcoming_text() -> str:
    """今日以降に工事が入っている案件を、日付順にまとめてテキストにする（経理用。住所・電話番号は載せない）。"""
    today = datetime.now(JST).date()

    def base(n: str) -> str:
        return n.split("（")[0].split("(")[0].replace("邸", "").strip()

    def amount_of(deal: dict | None):
        return ((deal or {}).get("properties", {}).get("売上金額") or {}).get("number")

    items, seen = [], set()
    for r in acc_query_all(f"data_sources/{ACC_WORK_DS}/query", {"filter": {"and": [
            {"property": "進捗", "select": {"does_not_equal": "完工"}}, {"property": "進捗", "select": {"does_not_equal": "中止"}}]}}, NOTION_VERSION_V2):
        rel = [x["id"] for x in ((r.get("properties") or {}).get("商談案件") or {}).get("relation") or []]
        deal = notion_call("GET", f"pages/{rel[0]}", None, NOTION_VERSION_V2) if rel else None
        res = acc_prop_text(deal, "結果") if deal else ""
        if res and res != "契約":
            continue
        when = acc_date(r, "施工日時") or (acc_date(deal, "工事予定日") if deal else "")
        if not when or when[:10] < today.isoformat():
            continue
        items.append((when, acc_prop_text(r, "案件"), acc_prop_text(r, "市区町村"), (acc_prop_text(r, "営業担当") or "").split(" ")[0],
                      acc_prop_text(r, "施工内容"), amount_of(deal), acc_prop_text(r, "進捗")))
        seen.add(base(acc_prop_text(r, "案件")))
    for d in acc_query_all(f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"and": [
            {"property": "結果", "status": {"equals": "契約"}}, {"property": "工事予定日", "date": {"on_or_after": today.isoformat()}}]}}, NOTION_VERSION):
        nm = acc_prop_text(d, "お客様名")
        if base(nm) in seen:
            continue
        items.append((acc_date(d, "工事予定日"), nm, "", acc_prop_text(d, "クローザー"), acc_prop_text(d, "商材"), amount_of(d), "施工案件に未登録"))
    items.sort(key=lambda x: x[0])
    if not items:
        return f"{today.month}/{today.day}以降に工事が入っている案件は、ありません。"
    lines = [f"🏗 工事予定の案件（{today.month}/{today.day}以降） {len(items)}件"]
    for when, name, city, who, content, amt, prog in items:
        lines.append(f"・{acc_when(when)} {name}" + (f"（{city}）" if city and city not in name else "")
                     + f"｜{who or '担当不明'}｜{content or '内容未記入'}｜" + (f"{int(amt):,}円（税込）" if amt else "金額未入力") + f"｜{prog}")
    lines.append("\n※「日程調整中」は、まだ日時が確定していない案件です。")
    return "\n".join(lines)


def handle_accounting(event: dict, closer: dict) -> None:
    """経理（role=accounting）は、メニューのボタンだけ使う。完工連絡・中止連絡は scripts/accounting_notify.py が平日の朝などに送る。"""
    reply = event["replyToken"]
    text = (event.get("message", {}).get("text") or "").strip() if event.get("message", {}).get("type") == "text" else ""
    if text == ACC_LIST_TEXT:
        try:
            body = acc_upcoming_text()
        except Exception as e:  # noqa: BLE001
            print(f"accounting list failed: {e}")
            body = "一時的に取得できませんでした。少し待ってからもう一度お試しください。"
        chunks, cur = [], ""
        for ln in body.split("\n"):
            if len(cur) + len(ln) + 1 > 4500:
                chunks.append(cur)
                cur = ""
            cur += ln + "\n"
        chunks.append(cur)
        line_reply(reply, [{"type": "text", "text": c.strip()} for c in chunks[:4] if c.strip()])
        return
    line_reply(reply, [{"type": "text", "text": "メニューから、「案件管理ビュー」（案件の詳細）と「工事予定案件一覧」（今日以降の工事）が使えます。"}])


def handle_homework_text(event: dict, closer: dict) -> bool:
    """宣言・目標を文面で送ってきた人の内容を読み取り、足りない項目だけボタンで聞いて、確認してから登録する。
    宣言の話ではなかったら False（ほかの処理に回す）。"""
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    name, role = closer.get("closer_name") or "", closer.get("role") or "appointer"
    choices = HW_CHOICES["closer" if role == "closer" else "appointer"]
    labels = [label for label, _ in HW_METRICS if role == "closer" or label not in APPOINTER_SKIP_METRICS]
    parsed = hw_parse_text(text, labels)
    if parsed is None:   # 読み取りに失敗したときは、これまでどおりボタンへ案内する
        hw_log_unhandled(uid, "unparsed", text)
        line_reply(reply, [{"type": "text", "text": "宣言はボタンで登録します（質問に答えるだけで30秒）。下のボタンを押してください。",
                            "quickReply": quick_reply([HW_TRIGGER])}])
        return True
    if not parsed.get("is_homework"):
        hw_log_unhandled(uid, "not_homework", text)
        return False

    def clean(v):
        v = ("" if v is None else str(v)).strip()
        return "" if v.lower() in ("null", "none", "なし") else v[:200]

    d = {"week": hw_week_key(closer), "metrics": labels, "source_text": text[:1500]}
    for k in ("what", "when", "who"):
        if clean(parsed.get(k)):
            d[k] = clean(parsed.get(k))
    for label in labels:
        m = re.search(r"\d+", clean(parsed.get(label)).translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        if m:
            d["t_" + label] = int(m.group(0))
    d["learn"] = clean(parsed.get("learn"))   # 文面のときは学びを改めて聞かない
    flow_start(uid, "homework", "parsed", d)
    row = flow_active(uid, "homework")
    if not row or row.get("expired"):
        return False
    hw_next(reply, row, d, name, choices, prefix="📝 送ってくれた内容を宣言として読み取りました。\n\n")
    return True


def handle_homework(event: dict, closer: dict) -> bool:
    uid, reply, text = event["source"]["userId"], event["replyToken"], event["message"]["text"].strip()
    name, role = closer.get("closer_name") or "", closer.get("role") or "appointer"
    choices = HW_CHOICES["closer" if role == "closer" else "appointer"]
    metric_labels = [label for label, _ in HW_METRICS if role == "closer" or label not in APPOINTER_SKIP_METRICS]
    if text == HW_TRIGGER:
        resumed = hw_resume_row(uid, closer)
        if resumed:   # 途中まで入っている。何が済んでいて何がまだかを見せて、続きから聞く
            d = flow_data(resumed)
            hw_next(reply, resumed, d, name, d.get("choices") or choices,
                    prefix="📝 途中まで登録されています。\n" + hw_progress_text(d) + "\n\n続きから進めます。\n\n")
            return True
        plan = member_month_plan(name)   # 月次MTの改善ポイントがあれば、先に見せる
        msgs = [{"type": "text", "text": hw_plan_intro(plan)}] if plan else []
        try:   # 先週の課題＋アクションプラン例3つ（ボタン）＋自分で決める。作れなければ、これまでの選択肢にする
            issue = weekly_issue(name)
            kind, examples = hw_examples_for(issue, role)
            ex = {b: dtl for b, dtl in examples}
            q1 = [b for b, _ in examples] + [HW_OTHER]
            flow_start(uid, "homework", "what", {"week": hw_week_key(closer), "metrics": metric_labels, "choices": q1, "ex": ex})
            line_reply(reply, msgs + [{"type": "text", "text": hw_issue_text(issue, kind, examples)[:4800],
                                       "quickReply": quick_reply(q1)}])
            return True
        except Exception as e:  # noqa: BLE001
            print(f"hw examples failed: {e}")
        q1 = hw_choices_for(plan, choices) if plan else choices
        flow_start(uid, "homework", "what", {"week": hw_week_key(closer), "metrics": metric_labels, "choices": q1})
        line_reply(reply, msgs + [{"type": "text", "text": HW_QUESTION_Q1, "quickReply": quick_reply(q1)}])
        return True
    row = flow_active(uid, "homework")
    if not row or latest_pending_recording(uid) is not None:
        return False
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": HW_EXPIRED_TEXT, "quickReply": quick_reply([HW_TRIGGER])}])
        return True
    step, d = row.get("result"), flow_data(row)
    choices = d.get("choices") or choices
    long_ok = step in ("what", "what_free", "learn")   # 「ボタンから選ぶ」段階で長文を貼る人が多い（2026-11-25）。宣言として受け取る
    if len(text) > (300 if long_ok else 30):
        hw_log_unhandled(uid, f"too_long_at_{step}", text)
        return False   # 長い文章は別の用件（日報など）なので横取りしない

    if step == "what":
        if text == HW_OTHER:
            flow_update(row, step="what_free")
            line_reply(reply, [{"type": "text", "text": "宣言の内容を、そのまま送ってください。"}])
            return True
        if text not in choices and len(text) <= 30 and not d.get("source_text"):   # 文面から始まった人・長文は、宣言も文面で受け取る
            line_reply(reply, [{"type": "text", "text": "ボタンから選んでください。", "quickReply": quick_reply(choices)}])
            return True
        d["what"] = (d.get("ex") or {}).get(text, text)   # 例のボタンを選んだら、詳細（具体的な行動）を宣言として登録する
    elif step == "what_free":
        d["what"] = text
    if step in ("what", "what_free"):
        hw_next(reply, row, d, name, choices)
        return True

    if step == "when":
        if text not in HW_WHENS and not d.get("source_text"):
            line_reply(reply, [{"type": "text", "text": "ボタンから選んでください。", "quickReply": quick_reply(HW_WHENS)}])
            return True
        d["when"] = text
        hw_next(reply, row, d, name, choices)
        return True

    if step == "who":
        d["who"] = text
        hw_next(reply, row, d, name, choices)
        return True

    if step == "num_ok":
        rec, pace = d.get("rec") or {}, d.get("pace") or {}
        if text in (HW_OK_PAST, HW_OK_PACE, "この数字でOK"):
            base = pace if text == HW_OK_PACE else rec
            for label, _ in hw_metrics_of(d):   # 目標ペースに無い項目は過去データで埋める
                v = base.get(label, rec.get(label, pace.get(label)))
                if v is not None:
                    d["t_" + label] = v
            hw_next(reply, row, d, name, choices)
        elif text == HW_CUSTOM:
            hw_ask_number(reply, row, d, 0)
        else:
            line_reply(reply, [{"type": "text", "text": "ボタンから選んでください。", "quickReply": quick_reply(
                [x for x, ok in ((HW_OK_PAST, rec), (HW_OK_PACE, pace), (HW_CUSTOM, True)) if ok])}])
        return True

    if step and step.startswith("num") and step[3:].isdigit():
        idx = int(step[3:])
        m = re.fullmatch(r"\s*(\d{1,4})\s*", text.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        if not m:
            line_reply(reply, [{"type": "text", "text": "数字だけ送ってください（例：5）。"}])
            return True
        d["t_" + hw_metrics_of(d)[idx][0]] = int(m.group(1))
        if idx + 1 < len(hw_metrics_of(d)):
            hw_ask_number(reply, row, d, idx + 1)
        else:
            hw_next(reply, row, d, name, choices)
        return True

    if step == "learn":
        d["learn"] = "" if text == "スキップ" else event["message"]["text"].strip()
        hw_next(reply, row, d, name, choices)
        return True

    if step == "confirm":
        if text == "やり直す":
            flow_start(uid, "homework", "what", {"week": d.get("week") or hw_week_key(closer), "metrics": metric_labels})
            line_reply(reply, [{"type": "text", "text": HW_QUESTION_Q1, "quickReply": quick_reply(choices)}])
            return True
        if text != "やり切る！":
            line_reply(reply, [{"type": "text", "text": "今週やり切れますか？", "quickReply": quick_reply(["やり切る！", "やり直す"])}])
            return True
        try:
            notion_save_homework(name, d.get("week") or hw_week_key(closer), d)
        except Exception as e:
            print(f"homework save error: {e}")
            line_reply(reply, [{"type": "text", "text": "保存に失敗しました。お手数ですが、今川さんに一言伝えてください。"}])
            return True
        flow_update(row, status="homework_done")
        sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"pdca_pending_week": None})
        line_reply(reply, [{"type": "text", "text": "宣言、受け取りました！🔥\n来週のMTで『やった／やってない』を聞きます。今週、やり切りましょう。"}])
        return True
    return False


# ---------- Flexカード ----------
def _t(text: str, size: str = "sm", color: str | None = None, weight: str | None = None, margin: str | None = None) -> dict:
    node = {"type": "text", "text": text or " ", "size": size, "wrap": True}
    if color:
        node["color"] = color
    if weight:
        node["weight"] = weight
    if margin:
        node["margin"] = margin
    return node


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


def flex_bubble(label: str, label_color: str, title: str, body_lines: list[dict], source: str, url: str | None) -> dict:
    bubble = {"type": "bubble", "size": "mega",
              "header": {"type": "box", "layout": "vertical", "paddingAll": "12px", "backgroundColor": label_color,
                         "contents": [_t(label, "sm", "#FFFFFF", "bold")]},
              "body": {"type": "box", "layout": "vertical", "spacing": "md",
                       "contents": [_t(title, "md", None, "bold"), *body_lines]},
              "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                         "contents": [_t("出典：" + source, "xs", "#666666")]}}
    if url:
        bubble["footer"]["contents"].append({"type": "button", "style": "link", "height": "sm",
                                             "action": {"type": "uri", "label": "分析ページを開く", "uri": url}})
    return bubble


def flex_message(alt: str, bubbles: list[dict]) -> dict:
    return {"type": "flex", "altText": alt, "contents": {"type": "carousel", "contents": bubbles}}


TALK_PHASES = ["入り・信頼構築", "ヒアリング", "課題の言語化", "提案", "価格提示", "反論処理", "クロージング"]
TALK_PHASE_PREFIX = "トーク｜"
TALK_ALL = "すべての場面"


def handle_talk_share(event: dict, closer: dict) -> None:
    """まず場面を選んでもらう（場面は商談分析のAIが付けたもの）。"""
    line_reply(event["replyToken"], [{"type": "text", "text": "🗣 全員の商談のうまくいったトーク\nどの場面のトークを見ますか？",
                                      "quickReply": quick_reply([TALK_PHASE_PREFIX + x for x in TALK_PHASES + [TALK_ALL]])}])


def handle_talk_phase(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(TALK_PHASE_PREFIX):
        return False
    phase = text[len(TALK_PHASE_PREFIX):]
    if phase not in TALK_PHASES + [TALK_ALL]:
        return False
    try:
        picked, days = [], 14
        for days in (14, 60):   # 直近2週間に無ければ2か月分から探す
            cond = [{"property": "商談日", "date": {"on_or_after": (datetime.now(JST).date() - timedelta(days=days)).isoformat()}},
                    {"property": "採点", "number": {"is_not_empty": True}}]
            if phase != TALK_ALL:
                cond.append({"property": "フェーズ", "select": {"equals": phase}})
            res = notion_call("POST", f"databases/{TALK_DB}/query", {"filter": {"and": cond},
                "sorts": [{"property": "採点", "direction": "descending"}, {"property": "商談日", "direction": "descending"}],
                "page_size": 40})["results"]
            picked, per_deal = [], {}
            for p in res:
                key = plain(p, "取込キー").split("#")[0]
                if per_deal.get(key, 0) >= 2 or plain(p, "トーク") == "（引用なし）":
                    continue
                per_deal[key] = per_deal.get(key, 0) + 1
                picked.append(p)
                if len(picked) == 5:
                    break
            if picked:
                break
    except Exception as e:
        print(f"talk phase error: {e}")
        line_reply(event["replyToken"], [{"type": "text", "text": "一時的に取得できませんでした。少し待ってからもう一度お試しください。"}])
        return True
    others = quick_reply([TALK_PHASE_PREFIX + x for x in TALK_PHASES + [TALK_ALL] if x != phase])
    if not picked:
        line_reply(event["replyToken"], [{"type": "text", "quickReply": others, "text": (
            f"「{phase}」のうまくいったトークは、まだありません。\n毎晩21時ごろの商談分析で良いトークが見つかると、ここに追加されます。")}])
        return True
    bubbles = []
    for p in picked:
        who, cust = plain(p, "クローザー"), plain(p, "お客様名")
        score, when = plain(p, "採点"), md(plain(p, "商談日"))
        reason, react = plain(p, "理由"), plain(p, "お客様の反応")
        body = []
        if react:   # マニュアルに無いトークの、お客様の実際の反応を先に見せる（2026-11-01 今川さん指示）
            body += [_t("お客様の反応", "xs", "#888888", margin="md"), _t(_clip(react, 110), "sm", weight="bold")]
        if reason:
            body += [_t("刺さったポイント", "xs", "#888888", margin="md"), _t(_clip(reason, 110), "sm")]
        t = plain(p, "時刻")
        if t:
            body.append(_t(f"商談中の時刻：{t}", "xs", "#888888"))
        bubbles.append(flex_bubble(f"{plain(p, 'フェーズ') or '全般'}｜採点 {score}点", "#C0392B", _clip(plain(p, "トーク"), 110),
                                   body, f"{who}さん／{when} {cust}の商談分析（{score}点）", plain(p, "分析ページ")))
    span = "直近2週間" if days == 14 else "直近2か月（2週間に無かったため）"
    line_reply(event["replyToken"], [
        {"type": "text", "text": f"🗣 全員の商談のうまくいったトーク｜{phase}（{span}・採点の高い順）\n横にスワイプで見られます。"},
        {**flex_message(f"うまくいったトーク｜{phase}", bubbles), "quickReply": others}])
    return True


def appointer_names() -> set:
    names = set(KNOWN_APPOINTERS.values())
    try:
        names |= {r["closer_name"] for r in sb("GET", "closer_line_users?role=eq.appointer&select=closer_name") or []
                  if r.get("closer_name")}
    except Exception:
        pass
    return names


SHARE_SHOW = 3          # 1回に出す件数（重くしない。商談ページを読むのはこの件数まで）
SHARE_DAYS = 21
# 汎用性が低い（その場所・その家だけの話）ものは下げる／試す価値が高い（真似できる行動・言い回し）ものは上げる
SHARE_LOCAL_WORDS = ("エリア", "地域", "山の", "団地", "マンション", "この家", "近所")
SHARE_TRY_TYPES = ("刺さったトーク", "良かった切り返し", "真似して良かった", "パターン検証", "先輩の同行")


def share_score(p: dict) -> int:
    title, cats, types = plain(p, "学び（一文要約）"), plain(p, "カテゴリ"), plain(p, "共有タイプ")
    score = 2 * len(plain(p, "重要度"))
    if "成功事例" in cats:
        score += 2
    if any(t in types for t in SHARE_TRY_TYPES):
        score += 1
    if "「" in title:                      # 具体的な言い回しがある＝そのまま試せる
        score += 1
    if any(w in title for w in SHARE_LOCAL_WORDS) or "エリア特徴" in types:
        score -= 2
    if "ツール" in cats or "業務改善" in cats:
        score -= 1
    return score


def _bigrams(text: str) -> set:
    t = re.sub(r"\s", "", text)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def similar(a: str, b: str) -> bool:
    x, y = _bigrams(a), _bigrams(b)
    return bool(x and y) and len(x & y) / len(x | y) >= 0.4


def handle_share(event: dict, closer: dict) -> None:
    """アポインターの最近の有力な共有。重要度・汎用性・試す価値で点数を付けて上位から3件、新しい順に出す。
    似た内容と同じ人は1件まで。押すたびに前回までに見せたものを外し、出し切ったら最初に戻る。"""
    uid = event["source"]["userId"]
    since = (datetime.now(JST).date() - timedelta(days=SHARE_DAYS)).isoformat()
    res = notion_call("POST", f"databases/{LEARN_DB}/query", {
        "filter": {"property": "報告日", "date": {"on_or_after": since}},
        "sorts": [{"property": "報告日", "direction": "descending"}], "page_size": 100})["results"]
    names = appointer_names()
    pool = [p for p in res if plain(p, "報告者") in names and plain(p, "学び（一文要約）")]
    seen_rows = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&storage_path=eq.share_seen&limit=1&select=*") or []
    seen = set(json.loads(seen_rows[0]["customer_name"] or "[]")) if seen_rows else set()
    fresh = [p for p in pool if p["id"] not in seen]
    restarted = False
    if len(fresh) < SHARE_SHOW and pool:   # 出し切ったら最初から
        fresh, seen, restarted = pool, set(), True
    fresh.sort(key=lambda p: plain(p, "報告日"), reverse=True)   # 同点なら新しい方を先に
    fresh.sort(key=lambda p: -share_score(p))
    chosen = []
    for p in fresh:
        title = plain(p, "学び（一文要約）")
        if any(plain(c, "報告者") == plain(p, "報告者") or similar(plain(c, "学び（一文要約）"), title) for c in chosen):
            continue
        chosen.append(p)
        if len(chosen) == SHARE_SHOW:
            break
    if not chosen:
        line_reply(event["replyToken"], [{"type": "text", "text": (
            "直近3週間で共有できる事項は、まだありません。\n日報の共有が入ると、ここに追加されます。")}])
        return
    chosen.sort(key=lambda p: plain(p, "報告日"), reverse=True)   # 表示は新しい順
    bubbles = []
    for p in chosen:
        who, when = plain(p, "報告者"), md(plain(p, "報告日"))
        deal_url, source = None, f"{who}さんの日報の共有（{when}）"
        rel = (p["properties"].get("紐づく商談") or {}).get("relation") or []
        if rel:
            try:
                deal = notion_call("GET", f"pages/{rel[0]['id']}")
                source = f"{who}さん／{when} {plain(deal, 'お客様名')}の商談分析より"
                deal_url = deal.get("url")
            except Exception:
                pass
        bubbles.append(flex_bubble(f"{plain(p, 'カテゴリ') or '共有'}｜{plain(p, '重要度') or '⭐'}", "#2C3E50",
                                   _clip(plain(p, "学び（一文要約）"), 140), [], source, deal_url))
    seen |= {p["id"] for p in chosen}
    data = {"customer_name": json.dumps(sorted(seen))}
    if seen_rows:
        sb("PATCH", f"deal_recordings?id=eq.{seen_rows[0]['id']}", data)
    else:
        sb("POST", "deal_recordings", {"line_user_id": uid, "storage_path": "share_seen", "status": "share_seen", **data})
    head = "📣 アポインターの最近の有力な共有（直近3週間・重要度と真似しやすさで選んだ3件）"
    if restarted:
        head += "\n※新しい共有を出し切ったので、最初から表示しています"
    line_reply(event["replyToken"], [
        {"type": "text", "text": head + "\nもう一度押すと、別の共有が出ます。"},
        flex_message("最近の有力な共有", bubbles)])


def deal_signed_iso(p: dict) -> str:
    """契約日。未入力の行（平松邸など）は商談日を代わりに使う。"""
    return (plain(p, "契約日") or plain(p, "商談日時"))[:10]


BUILD_DONE_PREFIX = "完工報告 "


def handle_post_contract(event: dict, closer: dict) -> None:
    """未完了案件の確認。「契約」のうち、完工確認済みのチェックが付いていない案件を期間を区切らず全部出す。
    （当面は完工まで。入金は追わない。完工日は予定日として入ることがあるため、完了はチェックで確認する）"""
    if closer.get("role") != "closer":
        line_reply(event["replyToken"], [{"type": "text", "text": "この機能はクローザー限定です。"}])
        return
    name = closer.get("closer_name") or ""
    today = datetime.now(JST).date().isoformat()
    rows, cur = [], None
    while True:
        d = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"and": [
            {"property": "クローザー", "select": {"equals": name}}, {"property": "結果", "status": {"equals": "契約"}},
            {"property": "完工確認済み", "checkbox": {"equals": False}}]},
            "page_size": 100, **({"start_cursor": cur} if cur else {})})
        rows += d["results"]
        if not d.get("has_more") or len(rows) >= 300:
            break
        cur = d["next_cursor"]
    if not rows:
        line_reply(event["replyToken"], [{"type": "text", "text": "完工まで確認できていない契約案件はありません。"}])
        return
    rows.sort(key=lambda p: (plain(p, "完工日")[:10] or "9999", deal_signed_iso(p)))
    overdue = [p for p in rows if plain(p, "完工日")[:10] and plain(p, "完工日")[:10] < today]

    def line(p: dict) -> str:
        amount = plain(p, "売上金額")
        money = f"{float(amount) / 10000:g}万円" if amount else "金額未入力"
        built = plain(p, "完工日")[:10]
        work = ("完工日未定" if not built else f"完工予定{md(built)}" if built >= today
                else f"⚠完工予定{md(built)}を過ぎています")
        analyzed = ("✅分析済み " + (plain(p, "録音分析ページ") or p.get("url", ""))) if p["properties"]["分析済み"]["checkbox"] \
            else "⚠未分析（録音を送ると分析できます）"
        return f"・{plain(p, 'お客様名')}｜{md(deal_signed_iso(p))}契約｜{money}｜{work}\n  {analyzed}"

    text = (f"📋 {name}さんの未完了の契約案件（完工まで確認できていないもの {len(rows)}件）\n\n" + "\n".join(line(p) for p in rows)
            + "\n\n完工したら、下のボタン（または「完工報告 〇〇邸」）で報告してください。")
    chunks, cur_text = [], ""
    for ln in text.split("\n"):
        if len(cur_text) + len(ln) + 1 > 4800:
            chunks.append(cur_text)
            cur_text = ""
        cur_text += ("\n" if cur_text else "") + ln
    chunks.append(cur_text)
    msgs = [{"type": "text", "text": c} for c in chunks[:5]]
    targets = (overdue or rows)[:13]   # ボタンは完工予定日を過ぎたものを優先
    msgs[-1]["quickReply"] = quick_reply([_clip(BUILD_DONE_PREFIX + plain(p, "お客様名"), 18) for p in targets])
    line_reply(event["replyToken"], msgs)


def handle_build_done(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(BUILD_DONE_PREFIX.strip()):
        return False
    customer = text[len(BUILD_DONE_PREFIX.strip()):].strip(" 　…")
    if not customer:
        return False
    name = closer.get("closer_name") or ""
    found = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"and": [
        {"property": "クローザー", "select": {"equals": name}}, {"property": "結果", "status": {"equals": "契約"}},
        {"property": "完工確認済み", "checkbox": {"equals": False}},
        {"property": "お客様名", "title": {"contains": customer.replace("邸", "")}}]}, "page_size": 5})["results"]
    if len(found) != 1:
        line_reply(event["replyToken"], [{"type": "text", "text": (
            f"「{customer}」の未完了の契約が{'見つかりませんでした' if not found else '複数あります'}。"
            "『契約後の案件確認』のボタンから選んでください。")}])
        return True
    props = {"完工確認済み": {"checkbox": True}}
    if not plain(found[0], "完工日"):   # 完工日は、完工の連絡があって初めて記載する（2026-11-10 今川さん指示）。すでに入っている日付は変えない
        props["完工日"] = {"date": {"start": datetime.now(JST).date().isoformat()}}
    notion_call("PATCH", f"pages/{found[0]['id']}", {"properties": props})
    line_reply(event["replyToken"], [{"type": "text", "text": f"{plain(found[0], 'お客様名')}を完工済みにしました。お疲れさまでした！"}])
    return True


# ---------- 契約後の確認連絡（電話）の記録 ----------
# 契約したお客様へ電話で確認連絡をするのを必須の工程にし（2026-11-10 今川さん指示）、毎週水曜に scripts/post_contract_check.py が
# 工事日の前週の分をボタンつきのカードで催促する。ボタンの返事はここで受け、Notion（商談案件一覧・施工案件一覧）の更新まで行う。
#   確認した → 契約後確認＝確認済み
#   既にクーリングオフ／審査落ちだった → 「工事中止案件として処理します。よろしいですか？」→ はい で 結果を変更・施工の進捗を「中止」に確定
#   工事日延期 → 「日程が決まった／お客様と調整中」を選ばせ、決まった場合は新しい工事日を聞いて記録
# 施工側へは、グループなどへ自動では送らない。更新は「施工案件の更新」としてためておき、夜に scripts/construction_digest.py が
# 1日のまとめを作って今川さんに確認を求め、承認（「施工連絡 承認」）されたときだけ、施工担当（role＝construction）の個別LINEへ送る。
PC_PREFIX = "契約後確認 "
PC_ACTIONS = {"確認した": "ok", "クーリングオフ": "co", "審査落ち": "ng", "延期": "delay", "延期日": "delay_date", "調整中": "adjusting",
              "変更CO": "do_co", "変更審査": "do_ng", "取消": "cancel"}
PC_RESULT_OF = {"do_co": "クーリングオフ", "do_ng": "審査落ち"}
CONSTRUCTION_DS = "387d697b-920f-4baf-8e68-a20e5ac69d00"   # 施工案件一覧（施工案件管理ページ内。商談案件に紐づく）
CONSTRUCTION_EVENT = "construction_event"   # 施工側へ伝える更新のため先（deal_recordings。夜のまとめで使う）


def parse_postcheck_date(text: str, today: date) -> date | None:
    t = text.translate(str.maketrans("０１２３４５６７８９／－", "0123456789/-")).strip()
    m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", t)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.search(r"(\d{1,2})\s*[/月.]\s*(\d{1,2})", t)
        if not m:
            return None
        d = date(today.year, int(m.group(1)), int(m.group(2)))
        return d.replace(year=today.year + 1) if d < today - timedelta(days=30) else d
    except ValueError:
        return None


def pc_construction(deal_id: str) -> dict | None:
    """この商談に紐づく施工案件の行（なければNone）。見つからない・読めないときも、確認連絡の記録は止めない。"""
    try:
        rows = notion_call("POST", f"data_sources/{CONSTRUCTION_DS}/query", {"filter": {
            "property": "商談案件", "relation": {"contains": deal_id}}, "page_size": 3}, NOTION_VERSION_V2)["results"]
        return rows[0] if rows else None
    except Exception as e:  # noqa: BLE001
        print(f"postcheck: construction lookup failed: {e}")
        return None


def pc_note_construction(crow: dict | None, note: str, progress: str | None = None) -> bool:
    """施工案件の「次の確認」に営業からの報告を追記し、「要確認」を立てる（施工側が気づけるように）。progressがあれば進捗も変える。"""
    if not crow:
        return False
    try:
        old = plain(crow, "次の確認")
        props = {"次の確認": {"rich_text": [{"type": "text", "text": {"content": (old + "\n" if old else "") + note}}]},
                 "要確認": {"checkbox": True}}
        if progress:
            props["進捗"] = {"select": {"name": progress}}
        notion_call("PATCH", f"pages/{crow['id']}", {"properties": props}, NOTION_VERSION_V2)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"postcheck: construction note failed: {e}")
        return False


def pc_fmt_dt(iso: str) -> str:
    """2026-11-21T17:00:00+09:00 → 11/21 17:00（時刻がなければ 11/21）"""
    if not iso:
        return ""
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return ""
    t = iso[11:16] if len(iso) > 10 and iso[11:16] not in ("", "00:00") else ""
    return f"{d.month}/{d.day}" + (f" {t}" if t else "")


def pc_record_event(uid: str, kind: str, deal: dict, closer_name: str, crow: dict | None, detail: str = "") -> None:
    """施工側へ伝える更新を、夜のまとめ用にためる（この時点では誰にも送らない）。失敗しても本人への返信は止めない。"""
    try:
        data = {"kind": kind, "deal": deal["id"], "name": plain(deal, "お客様名"), "closer": closer_name,
                "work": pc_fmt_dt(plain(crow, "施工日時")) if crow else "", "shop": plain(crow, "施工店") if crow else "",
                "detail": detail}
        sb("POST", "deal_recordings", {"line_user_id": uid, "storage_path": CONSTRUCTION_EVENT, "status": "event_pending",
                                      "result": kind, "customer_name": json.dumps(data, ensure_ascii=False)})
    except Exception as e:  # noqa: BLE001
        print(f"postcheck: record event failed: {e}")


def pc_load(page_id: str, closer: dict) -> tuple[dict | None, str]:
    """案件を読み、この人の「契約」のままの案件か確かめる。戻り値: (案件, 問題があるときの返信文)"""
    try:
        p = notion_call("GET", f"pages/{page_id}")
    except Exception:
        return None, "案件が見つかりませんでした。『契約後の案件確認』のボタンから確認してください。"
    name = plain(p, "お客様名")
    if plain(p, "クローザー") != (closer.get("closer_name") or ""):
        return None, f"{name}は、あなたの案件ではありません。"
    if plain(p, "結果") != "契約":
        return None, f"{name}は、すでに結果が「{plain(p, '結果')}」になっています。催促が行き違いだったようです。変更は不要です。"
    return p, ""


def _pc_buttons(pairs: list) -> dict:
    return {"items": [{"type": "action", "action": {"type": "message", "label": label, "text": text}} for label, text in pairs]}


def handle_postcheck_button(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(PC_PREFIX):
        return False
    m = re.match(r"^契約後確認\s+(\S+)\s+([0-9a-fA-F-]{32,36})$", text)
    reply, uid = event["replyToken"], event["source"]["userId"]
    if not m or m.group(1) not in PC_ACTIONS:
        line_reply(reply, [{"type": "text", "text": "ボタンの内容が読み取れませんでした。『契約後の案件確認』のボタンから確認してください。"}])
        return True
    act, page_id = PC_ACTIONS[m.group(1)], m.group(2)
    today = datetime.now(JST).date()
    cname = closer.get("closer_name") or ""
    p, problem = pc_load(page_id, closer)
    if not p:
        line_reply(reply, [{"type": "text", "text": problem}])
        return True
    name = plain(p, "お客様名")
    if act == "ok":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"契約後確認": {"select": {"name": "確認済み"}},
                                                                 "契約後確認日": {"date": {"start": today.isoformat()}}}})
        pc_record_event(uid, "確定", p, cname, pc_construction(p["id"]))
        line_reply(reply, [{"type": "text", "text": f"✅ {name}の契約後の確認連絡を記録しました。案件の登録が更新されました。"}])
    elif act in ("co", "ng"):
        label = "クーリングオフ" if act == "co" else "審査落ち"
        line_reply(reply, [{"type": "text", "text": f"{name}は「{label}」になっているため、これは工事中止案件として処理します。よろしいですか？\n（結果が「{label}」に変わり、売上の数字に影響します）",
                            "quickReply": _pc_buttons([("はい、工事中止にする", f"{PC_PREFIX}{'変更CO' if act == 'co' else '変更審査'} {p['id']}"),
                                                       ("やめる", f"{PC_PREFIX}取消 {p['id']}")])}])
    elif act in PC_RESULT_OF:
        new = PC_RESULT_OF[act]
        history = plain(p, "結果履歴")
        note = f"{today.isoformat()} 契約→{new}（契約後確認で本人が報告）"
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {
            "結果": {"status": {"name": new}},
            "結果履歴": {"rich_text": [{"type": "text", "text": {"content": (history + "\n" if history else "") + note}}]}}})
        crow = pc_construction(p["id"])
        noted = pc_note_construction(crow, f"{today.isoformat()} 営業報告：{new}のため工事中止案件として処理", "中止")
        pc_record_event(uid, "中止", p, cname, crow, new)
        line_reply(reply, [{"type": "text", "text": f"{name}を「{new}」に変更し、工事中止案件として登録しました。案件の登録が更新されました。"
                            + ("\n今川さんにもクーリングオフの連絡が届きます。" if new == "クーリングオフ" else "")}])
    elif act == "cancel":
        line_reply(reply, [{"type": "text", "text": f"{name}は変更しませんでした。"}])
    elif act == "delay":
        line_reply(reply, [{"type": "text", "text": f"{name}の工事日が延期になったのですね。延期後の日程は決まっていますか？",
                            "quickReply": _pc_buttons([("日程が決まった", f"{PC_PREFIX}延期日 {p['id']}"),
                                                       ("お客様と調整中", f"{PC_PREFIX}調整中 {p['id']}")])}])
    elif act == "delay_date":
        flow_start(uid, "postcheck", "date", {"page": p["id"]})
        line_reply(reply, [{"type": "text", "text": f"{name}の延期後の工事日は、いつになりましたか？\n例: 11/25 または 2026-11-25"
                            "\n（やめるときは「やめる」と送ってください）"}])
    elif act == "adjusting":
        if plain(p, "契約後確認") == "工事日延期" and not plain(p, "工事予定日"):   # 「まだ調整中」の再確認。変更はないので、施工側へのまとめには載せない
            line_reply(reply, [{"type": "text", "text": f"{name}は引き続き「お客様と調整中」として確認しました。日程が決まったら、教えてください。"}])
            return True
        crow = pc_construction(p["id"])
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {
            "契約後確認": {"select": {"name": "工事日延期"}}, "契約後確認日": {"date": {"start": today.isoformat()}},
            "工事予定日": {"date": None}}})
        pc_note_construction(crow, f"{today.isoformat()} 営業報告：工事日が延期。お客様と日程を調整中", "延期・再調整")
        pc_record_event(uid, "調整中", p, cname, crow)
        line_reply(reply, [{"type": "text", "text": f"{name}は「お客様と調整中」として登録しました。案件の登録が更新されました。"
                            "\n日程が決まるまで、毎朝確認のメッセージを送ります。決まったら［日程が決まった］を押してください。"}])
    return True


def handle_postcheck_date(event: dict, closer: dict) -> bool:
    """「日程が決まった」を押したあとの、新しい工事日の返事。"""
    row = flow_active(event["source"]["userId"], "postcheck")
    if not row:
        return False
    reply = event["replyToken"]
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。もう一度『工事日延期』のボタンから進めてください。"}])
        return True
    text = event["message"]["text"].strip()
    if text in ("やめる", "キャンセル", "中止"):
        flow_update(row, status="postcheck_cancelled")
        line_reply(reply, [{"type": "text", "text": "やめました。"}])
        return True
    today = datetime.now(JST).date()
    if text in ("未定", "まだ未定", "調整中"):   # 工事日リスケで、日程がまだ決まっていない（毎朝の確認が続く）
        p0, problem0 = pc_load(flow_data(row).get("page"), closer)
        if not p0:
            flow_update(row, status="postcheck_cancelled")
            line_reply(reply, [{"type": "text", "text": problem0}])
            return True
        crow = pc_construction(p0["id"])
        notion_call("PATCH", f"pages/{p0['id']}", {"properties": {
            "契約後確認": {"select": {"name": "工事日延期"}}, "契約後確認日": {"date": {"start": today.isoformat()}}, "工事予定日": {"date": None}}})
        pc_note_construction(crow, f"{today.isoformat()} 営業報告：工事日がリスケ。日程は未定（お客様と調整中）", "延期・再調整")
        pc_record_event(event["source"]["userId"], "調整中", p0, closer.get("closer_name") or "", crow)
        flow_update(row, status="postcheck_done")
        line_reply(reply, [{"type": "text", "text": f"{plain(p0, 'お客様名')}の工事日は「未定（調整中）」として登録しました。日程が決まるまで、毎朝確認のカードをお送りします。"}])
        return True
    d = parse_postcheck_date(text, today)
    if not d:
        line_reply(reply, [{"type": "text", "text": "日付が読み取れませんでした。「11/25」や「2026-11-25」の形で送ってください（決まっていないときは「未定」）。"}])
        return True
    page_id = flow_data(row).get("page")
    p, problem = pc_load(page_id, closer)
    if not p:
        flow_update(row, status="postcheck_cancelled")
        line_reply(reply, [{"type": "text", "text": problem}])
        return True
    notion_call("PATCH", f"pages/{p['id']}", {"properties": {
        "契約後確認": {"select": {"name": "工事日延期"}}, "契約後確認日": {"date": {"start": today.isoformat()}},
        "工事予定日": {"date": {"start": d.isoformat()}}}})
    flow_update(row, status="postcheck_done")
    crow = pc_construction(p["id"])
    pc_note_construction(crow, f"{today.isoformat()} 営業報告：工事日が {d.month}/{d.day} に延期になりました", "延期・再調整")
    pc_record_event(event["source"]["userId"], "延期", p, closer.get("closer_name") or "", crow, f"{d.month}/{d.day}")
    line_reply(reply, [{"type": "text", "text": f"📅 {plain(p, 'お客様名')}の延期後の工事日を {d.month}/{d.day} に登録しました。案件の登録が更新されました。"
                        "\nその日の前の週の水曜に、もう一度確認の連絡をお願いします。"}])
    return True


# ---------- アフターフォロー確認・入金確認（2026-12-16 今川さん指示） ----------
# 【アフターフォロー】契約案件は「工事連絡の確定」「サービス品の手配連絡（ある場合）」、保留案件は「契約を促す連絡」を、
#   毎朝 scripts/followup_check.py がクローザーへ配信して確認する。できていない案件は翌朝もう一度催促し、できた案件はボタンで記録して催促をやめる。
#   ボタンの文言: 「アフター確認 工事連絡|サービス品|保留連絡 <ページID>」。メニューの「アフターフォロー確認」でも、いつでも一覧を見られる。
# 【入金確認】メニューの「入金確認」で、自分の契約案件のうち先月分から入金がまだのものだけを出す。経理が入金を確認できている最終日
#   （入金確認済の最新の入金日）を添え、それ以降の入金は「まだ分かっていない」ことが分かるようにする。
#   お客様から入金の連絡があった案件は、ボタンで「入金予定日」または「入金済みと連絡あり」を記録（経理も見られる）。
#   ボタンの文言: 「入金連絡 予定|済み <ページID>」。予定のときは続けて日付を聞く。
FOLLOW_TEXT = "アフターフォロー確認"
PAY_TEXT = "入金確認"
AF_PREFIX = "アフター確認 "
PAY_PREFIX = "入金連絡 "
AF_LOOKBACK_DAYS = 60
# 1枚のカード＝「案件×確認項目」。項目ごとに、できたボタン／まだ（翌朝もう一度出す）／その他の選択肢を付ける。
#   コード → 押したときの動き（文言は「アフター確認 <コード> <ページID>」）
AF_ITEMS = {
    "work": ("工事日は確定していますか？", [("工事日確定した", "確定"), ("工事日リスケ", "リスケ"), ("完工済み", "完工"), ("まだ", "まだ")]),
    "service": ("サービス品の手配について、お客様に進捗を連絡しましたか？", [("連絡した", "サービス品"), ("送付も完了した", "サービス品送付"), ("まだ", "まだ")]),
    "service2": ("サービス品はお客様への送付まで完了しましたか？（送付し終わるまで、毎朝確認します）", [("送付完了した", "サービス品送付"), ("まだ", "まだ")]),
    "subsidy": ("助成金について、お客様に進捗を連絡しましたか？", [("連絡した", "助成金"), ("まだ", "まだ")]),
    "hold": ("契約を促す連絡はできていますか？", [("連絡した", "保留連絡"), ("まだ", "まだ"), ("契約になった", "保留契約"), ("失注になった", "保留失注")]),
}
AF_CODES = {"確定", "リスケ", "完工", "まだ", "サービス品", "サービス品送付", "助成金", "保留連絡", "保留契約", "保留失注"}


def af_pending(name: str) -> list[tuple[dict, list[str]]]:
    """この人の案件のうち、アフターフォローがまだのもの。[(案件, [work|service|subsidy|hold...])]（scripts/followup_check.py と同じ決まり）"""
    since = (datetime.now(JST).date() - timedelta(days=AF_LOOKBACK_DAYS)).isoformat()
    out = []
    for result in ("契約", "保留"):
        cur = None
        while True:
            body = {"filter": {"and": [{"property": "クローザー", "select": {"equals": name}},
                                       {"property": "結果", "status": {"equals": result}},
                                       {"property": "商談日時", "date": {"on_or_after": since}}]},
                    "page_size": 100, **({"start_cursor": cur} if cur else {})}
            d = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", body)
            for p in d["results"]:
                kinds = []
                if result == "契約":
                    if p["properties"]["完工確認済み"]["checkbox"]:
                        continue
                    if plain(p, "契約後確認") != "確認済み":
                        kinds.append("work")
                    if p["properties"]["サービス品の有無"]["checkbox"] and not plain(p, "サービス品送付完了日"):
                        kinds.append("service" if not plain(p, "サービス品手配連絡日") else "service2")   # 連絡してから、送付が終わるまで毎朝確認する
                    if p["properties"]["助成金あり"]["checkbox"] and not plain(p, "助成金連絡日"):
                        kinds.append("subsidy")
                elif not plain(p, "保留フォロー連絡日"):
                    kinds.append("hold")
                if kinds:
                    out.append((p, kinds))
            if not d.get("has_more") or len(out) >= 200:
                break
            cur = d["next_cursor"]
    return sorted(out, key=lambda x: (plain(x[0], "結果") != "契約", plain(x[0], "商談日時")[:10]))


def af_bubbles(p: dict, kinds: list[str]) -> list[dict]:
    res = plain(p, "結果")
    amount = plain(p, "売上金額")
    sub = (f"{md(deal_signed_iso(p))}契約" + (f"｜{float(amount) / 10000:g}万円" if amount else "")) if res == "契約" else f"{md(plain(p, '商談日時'))}商談（保留）"
    out = []
    for k in kinds:
        ask, buttons = AF_ITEMS[k]
        title = {"work": "【契約・工事】", "service": "【契約・サービス品】", "service2": "【契約・サービス品の送付】", "subsidy": "【契約・助成金】", "hold": "【保留】"}[k]
        footer = [{"type": "button", "style": "secondary" if code == "まだ" else "primary", "height": "sm",
                   "color": "#1F3A5F" if code not in ("保留失注", "まだ") else ("#C0392B" if code == "保留失注" else "#999999"),
                   "action": {"type": "message", "label": label[:20], "text": f"{AF_PREFIX}{code} {p['id']}"}} for label, code in buttons]
        out.append({"type": "bubble", "size": "kilo",
                    "body": {"type": "box", "layout": "vertical", "spacing": "xs", "contents": [
                        {"type": "text", "text": title, "size": "xs", "color": "#888888"},
                        {"type": "text", "text": plain(p, "お客様名"), "weight": "bold", "size": "md", "wrap": True},
                        {"type": "text", "text": sub, "size": "xs", "color": "#888888"},
                        {"type": "text", "text": ask, "size": "sm", "wrap": True, "margin": "sm"}]},
                    "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": footer}})
    return out


def af_messages(name: str, items: list, head: str) -> list:
    """案件×項目のカード（横にスワイプ。1通に最大10枚。最大30枚＝3通）。契約案件（工事・サービス品・助成金）を先に、保留を後に出す。"""
    cards = [b for p, k in items for b in af_bubbles(p, k)]
    msgs = [{"type": "text", "text": head}]
    for i in range(0, min(len(cards), 40), 10):
        msgs.append({"type": "flex", "altText": "アフターフォロー確認", "contents": {"type": "carousel", "contents": cards[i:i + 10]}})
    if len(cards) > 40:
        msgs[0]["text"] += f"\n（カードは40枚まで。残り{len(cards) - 40}件は、先のものを片づけると出ます）"
    return msgs[:5]


def handle_followup_list(event: dict, closer: dict) -> None:
    if closer.get("role") != "closer":
        line_reply(event["replyToken"], [{"type": "text", "text": "この機能はクローザー限定です。"}])
        return
    name = closer.get("closer_name") or ""
    items = af_pending(name)
    if not items:
        line_reply(event["replyToken"], [{"type": "text", "text": "✅ アフターフォローが必要な案件はありません。すべて対応済みです。"}])
        return
    n_c = sum(1 for p, _ in items if plain(p, "結果") == "契約")
    line_reply(event["replyToken"], af_messages(name, items, (
        f"📞 {name}さんのアフターフォロー確認（{len(items)}案件）\n契約{n_c}案件・保留{len(items) - n_c}案件。"
        "できたものは「できた」のボタン、まだのものは「まだ」を押してください（まだの案件は、翌朝もう一度お知らせします）。")))


def _hold_days(p: dict, today: date) -> int:
    try:
        return (today - date.fromisoformat(plain(p, "商談日時")[:10])).days
    except ValueError:
        return 0


def af_history(p: dict, line: str) -> dict:
    old = plain(p, "結果履歴")
    return {"結果履歴": {"rich_text": rt((old + "\n" if old else "") + line)}}


def handle_followup_button(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(AF_PREFIX):
        return False
    m = re.match(r"^アフター確認\s+(\S+)\s+([0-9a-fA-F-]{32,36})$", text)
    reply, uid = event["replyToken"], event["source"]["userId"]
    if not m or m.group(1) not in AF_CODES:
        line_reply(reply, [{"type": "text", "text": "ボタンの内容が読み取れませんでした。メニューの『アフターフォロー確認』から押してください。"}])
        return True
    code, page_id = m.group(1), m.group(2)
    try:
        p = notion_call("GET", f"pages/{page_id}")
    except Exception:
        line_reply(reply, [{"type": "text", "text": "案件が見つかりませんでした。メニューの『アフターフォロー確認』から押してください。"}])
        return True
    name = plain(p, "お客様名")
    cname = closer.get("closer_name") or ""
    if plain(p, "クローザー") != cname:
        line_reply(reply, [{"type": "text", "text": f"{name}は、あなたの案件ではありません。"}])
        return True
    now = datetime.now(JST).date()
    today = now.isoformat()
    again = "\nまだの項目は、明日の朝もう一度お知らせします。"
    if code == "まだ":
        line_reply(reply, [{"type": "text", "text": f"了解しました。{name}は、明日の朝もう一度お知らせします。早めに連絡をお願いします。"}])
    elif code == "確定":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"契約後確認": {"select": {"name": "確認済み"}}, "契約後確認日": {"date": {"start": today}}}})
        pc_record_event(uid, "確定", p, cname, pc_construction(p["id"]))
        line_reply(reply, [{"type": "text", "text": f"✅ {name}の工事日は確定として記録しました。明日からこの項目の催促はありません。"}])
    elif code == "完工":
        props = {"完工確認済み": {"checkbox": True}}
        if not plain(p, "完工日"):
            props["完工日"] = {"date": {"start": today}}
        notion_call("PATCH", f"pages/{p['id']}", {"properties": props})
        line_reply(reply, [{"type": "text", "text": f"✅ {name}を完工済みにしました。お疲れさまでした！"}])
    elif code == "リスケ":
        flow_start(uid, "postcheck", "date", {"page": p["id"]})
        line_reply(reply, [{"type": "text", "text": f"{name}の工事日がリスケになったのですね。新しい工事日は、いつになりましたか？\n例: 12/25 または 2026-12-25\n決まっていないときは「未定」と送ってください。\n（やめるときは「やめる」）"}])
    elif code == "サービス品":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"サービス品手配連絡日": {"date": {"start": today}}}})
        line_reply(reply, [{"type": "text", "text": f"✅ {name}のサービス品の進捗は、お客様に連絡済みとして記録しました。\n送付が終わるまでは、毎朝「送付は完了しましたか？」とお知らせします。送り終えたら「送付完了した」を押してください。"}])
    elif code == "サービス品送付":
        props = {"サービス品送付完了日": {"date": {"start": today}}}
        if not plain(p, "サービス品手配連絡日"):
            props["サービス品手配連絡日"] = {"date": {"start": today}}
        notion_call("PATCH", f"pages/{p['id']}", {"properties": props})
        line_reply(reply, [{"type": "text", "text": f"✅ {name}のサービス品は、お客様への送付まで完了として記録しました。明日からこの項目の催促はありません。"}])
    elif code == "助成金":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"助成金連絡日": {"date": {"start": today}}}})
        line_reply(reply, [{"type": "text", "text": f"✅ {name}の助成金の進捗は、お客様に連絡済みとして記録しました。明日からこの項目の催促はありません。"}])
    elif code == "保留連絡":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"保留フォロー連絡日": {"date": {"start": today}}}})
        line_reply(reply, [{"type": "text", "text": f"✅ {name}は、契約を促す連絡をした（{md(today)}）として記録しました。明日からこの項目の催促はありません。"
                            "\n契約や失注になったら、このカードの「契約になった」「失注になった」か、商談報告で教えてください。"}])
    elif code == "保留失注":
        flow_start(uid, "holdlost", "reason", {"page": p["id"]})
        line_reply(reply, [{"type": "text", "text": f"{name}は失注になったのですね。理由を一言で教えてください（記録に残します）。\n例: 他社に決めた／金額が合わない／家族の反対\n（理由がなければ「なし」、やめるときは「やめる」）"}])
    elif code == "保留契約":
        flow_start(uid, "holdwin", "amount", {"page": p["id"]})
        line_reply(reply, [{"type": "text", "text": f"{name}は契約になったのですね。おめでとうございます！契約金額（税込・万円）を数字で教えてください。\n例: 132\n（やめるときは「やめる」）"}])
    return True


def handle_hold_result(event: dict, closer: dict) -> bool:
    """保留からの「失注になった（理由）」「契約になった（金額）」の返事。経緯（保留から何日・いつ結果が出たか）をNotionに残す。"""
    uid = event["source"]["userId"]
    for kind in ("holdlost", "holdwin"):
        row = flow_active(uid, kind)
        if row:
            break
    else:
        return False
    reply = event["replyToken"]
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。もう一度『アフターフォロー確認』のカードから押してください。"}])
        return True
    text = event["message"]["text"].strip()
    st = f"{kind}_cancelled"
    if text in ("やめる", "キャンセル", "中止"):
        flow_update(row, status=st)
        line_reply(reply, [{"type": "text", "text": "やめました。"}])
        return True
    try:
        p = notion_call("GET", f"pages/{flow_data(row).get('page')}")
    except Exception:
        flow_update(row, status=st)
        line_reply(reply, [{"type": "text", "text": "案件が見つかりませんでした。もう一度カードから押してください。"}])
        return True
    name = plain(p, "お客様名")
    if plain(p, "クローザー") != (closer.get("closer_name") or "") or plain(p, "結果") != "保留":
        flow_update(row, status=st)
        line_reply(reply, [{"type": "text", "text": f"{name}は、すでに結果が「{plain(p, '結果')}」になっているため、変更しませんでした。"}])
        return True
    now = datetime.now(JST).date()
    days = _hold_days(p, now)
    if kind == "holdlost":
        reason = "" if text in ("なし", "ない") else text[:200]
        props = {"結果": {"status": {"name": "失注"}},
                 **af_history(p, f"{now.isoformat()} 保留→失注（保留から約{days}日・アフターフォローで本人が報告）" + (f"　理由：{reason}" if reason else ""))}
        if reason:
            old = plain(p, "ネック・保留理由")
            props["ネック・保留理由"] = {"rich_text": rt((old + "\n" if old else "") + f"【保留→失注 {md(now.isoformat())}】{reason}")}
        notion_call("PATCH", f"pages/{p['id']}", {"properties": props})
        flow_update(row, status="holdlost_done")
        line_reply(reply, [{"type": "text", "text": f"📝 {name}を「失注」にしました（保留から約{days}日）。経緯もNotionに残しました。お疲れさまでした。"}])
        return True
    t = text.translate(str.maketrans("０１２３４５６７８９．，", "0123456789.,")).replace(",", "").replace("万円", "").replace("万", "")
    mm = re.search(r"\d+(?:\.\d+)?", t)
    if not mm or not (10 <= float(mm.group()) <= 2000):
        line_reply(reply, [{"type": "text", "text": "金額が読み取れませんでした。税込の金額を万円の数字で送ってください（例: 132）。"}])
        return True
    amount = round(float(mm.group()) * 10000)
    notion_call("PATCH", f"pages/{p['id']}", {"properties": {
        "結果": {"status": {"name": "契約"}}, "売上金額": {"number": amount}, "契約日": {"date": {"start": now.isoformat()}},
        **af_history(p, f"{now.isoformat()} 保留→契約（保留から約{days}日・{float(mm.group()):g}万円・アフターフォローで本人が報告）")}})
    flow_update(row, status="holdwin_done")
    line_reply(reply, [{"type": "text", "text": f"🎉 {name}を「契約」（{float(mm.group()):g}万円・税込）にしました（保留から約{days}日）。経緯もNotionに残しました。"
                        "\n明日の朝から、工事日の確定などのアフターフォローをお知らせします。"}])
    return True


def pay_unconfirmed(name: str) -> list[dict]:
    """この人の契約案件のうち、先月の1日以降で、経理が入金を確認できていないもの。"""
    t = datetime.now(JST).date()
    first = (t.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
    rows, cur = [], None
    while True:
        body = {"filter": {"and": [
            {"property": "クローザー", "select": {"equals": name}}, {"property": "結果", "status": {"equals": "契約"}},
            {"or": [{"property": "契約日", "date": {"on_or_after": first}}, {"property": "商談日時", "date": {"on_or_after": first}}]},
            {"property": "入金状況", "select": {"does_not_equal": "入金確認済"}}]},
            "page_size": 100, **({"start_cursor": cur} if cur else {})}
        d = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", body)
        rows += d["results"]
        if not d.get("has_more") or len(rows) >= 200:
            break
        cur = d["next_cursor"]
    rows = [p for p in rows if plain(p, "入金状況") != "入金不能"]
    return sorted(rows, key=deal_signed_iso)


def accounting_confirmed_until() -> str:
    """経理が入金を確認できている最終日（入金確認済の案件の、いちばん新しい入金日）。"""
    d = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"and": [
        {"property": "入金状況", "select": {"equals": "入金確認済"}}, {"property": "入金日", "date": {"is_not_empty": True}}]},
        "sorts": [{"property": "入金日", "direction": "descending"}], "page_size": 1})["results"]
    return plain(d[0], "入金日")[:10] if d else ""


def pay_line(p: dict, today: str) -> str:
    amount = plain(p, "売上金額")
    money = f"{float(amount) / 10000:g}万円" if amount else "金額未入力"
    pm = plain(p, "支払方法")
    built = plain(p, "完工日")[:10]
    work = "完工済" if p["properties"]["完工確認済み"]["checkbox"] else ("完工待ち" if not built else f"完工予定{md(built)}")
    contact = plain(p, "入金連絡")
    note = ""
    if contact == "入金済みの連絡あり":
        note = f"\n  📣 お客様から「入金済み」と連絡あり（{md(plain(p, '入金連絡の記録日'))}記録）→ 経理の確認待ち"
    elif contact == "入金予定の連絡あり":
        due = plain(p, "入金予定日（お客様連絡）")[:10]
        late = "　⚠入金予定日を過ぎています。お客様に確認を" if due and due < today else ""
        note = f"\n  📣 お客様から「{md(due)}に入金予定」と連絡あり（{md(plain(p, '入金連絡の記録日'))}記録）{late}"
    return f"・{plain(p, 'お客様名')}｜{md(deal_signed_iso(p))}契約｜{money}｜{pm or '支払方法未入力'}｜{work}{note}"


def pay_bubble(p: dict) -> dict:
    amount = plain(p, "売上金額")
    sub = f"{md(deal_signed_iso(p))}契約" + (f"｜{float(amount) / 10000:g}万円" if amount else "")
    return {"type": "bubble", "size": "kilo",
            "body": {"type": "box", "layout": "vertical", "spacing": "xs", "contents": [
                {"type": "text", "text": plain(p, "お客様名"), "weight": "bold", "size": "md", "wrap": True},
                {"type": "text", "text": sub, "size": "xs", "color": "#888888"},
                {"type": "text", "text": "お客様から入金の連絡があったら押してください", "size": "xs", "wrap": True, "margin": "sm"}]},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
                {"type": "button", "style": "primary", "height": "sm", "color": "#1F3A5F",
                 "action": {"type": "message", "label": "入金予定日の連絡あり", "text": f"{PAY_PREFIX}予定 {p['id']}"}},
                {"type": "button", "style": "primary", "height": "sm", "color": "#2E8B57",
                 "action": {"type": "message", "label": "入金済みと連絡あり", "text": f"{PAY_PREFIX}済み {p['id']}"}}]}}


def handle_payment_list(event: dict, closer: dict) -> None:
    if closer.get("role") != "closer":
        line_reply(event["replyToken"], [{"type": "text", "text": "この機能はクローザー限定です。"}])
        return
    name = closer.get("closer_name") or ""
    today = datetime.now(JST).date().isoformat()
    rows = pay_unconfirmed(name)
    until = accounting_confirmed_until()
    head = f"💴 {name}さんの入金確認（先月分から、入金がまだ確認できていない契約案件 {len(rows)}件）"
    head += (f"\n🧾 経理が入金を確認できているのは {md(until)} までです。それ以降の入金は、まだ分かっていません。" if until
             else "\n🧾 経理の入金確認日がまだ記録されていません。")
    if not rows:
        line_reply(event["replyToken"], [{"type": "text", "text": head + "\n\n✅ 入金待ちの案件はありません。"}])
        return
    text = head + "\n\n" + "\n".join(pay_line(p, today) for p in rows)
    chunks, cur_text = [], ""
    for ln in text.split("\n"):
        if len(cur_text) + len(ln) + 1 > 4800:
            chunks.append(cur_text)
            cur_text = ""
        cur_text += ("\n" if cur_text else "") + ln
    chunks.append(cur_text)
    msgs = [{"type": "text", "text": c} for c in chunks[:3]]
    todo = [p for p in rows if not plain(p, "入金連絡")] or rows
    msgs.append({"type": "flex", "altText": "入金の連絡を記録する",
                 "contents": {"type": "carousel", "contents": [pay_bubble(p) for p in todo[:10]]}})
    line_reply(event["replyToken"], msgs[:5])


def handle_payment_button(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(PAY_PREFIX):
        return False
    m = re.match(r"^入金連絡\s+(予定|済み)\s+([0-9a-fA-F-]{32,36})$", text)
    reply, uid = event["replyToken"], event["source"]["userId"]
    if not m:
        line_reply(reply, [{"type": "text", "text": "ボタンの内容が読み取れませんでした。メニューの『入金確認』から押してください。"}])
        return True
    kind, page_id = m.group(1), m.group(2)
    try:
        p = notion_call("GET", f"pages/{page_id}")
    except Exception:
        line_reply(reply, [{"type": "text", "text": "案件が見つかりませんでした。メニューの『入金確認』から押してください。"}])
        return True
    name = plain(p, "お客様名")
    if plain(p, "クローザー") != (closer.get("closer_name") or ""):
        line_reply(reply, [{"type": "text", "text": f"{name}は、あなたの案件ではありません。"}])
        return True
    today = datetime.now(JST).date().isoformat()
    if kind == "済み":
        notion_call("PATCH", f"pages/{p['id']}", {"properties": {"入金連絡": {"select": {"name": "入金済みの連絡あり"}},
                                                                 "入金連絡の記録日": {"date": {"start": today}}}})
        line_reply(reply, [{"type": "text", "text": f"📣 {name}は「お客様から入金済みと連絡あり」として記録しました。経理が確認します（経理の確認が済むまで、入金確認の一覧には残ります）。"}])
    else:
        flow_start(uid, "payment", "date", {"page": p["id"]})
        line_reply(reply, [{"type": "text", "text": f"{name}の入金予定日は、いつだとお客様から連絡がありましたか？\n例: 12/25 または 2026-12-25\n（やめるときは「やめる」と送ってください）"}])
    return True


def handle_payment_date(event: dict, closer: dict) -> bool:
    row = flow_active(event["source"]["userId"], "payment")
    if not row:
        return False
    reply = event["replyToken"]
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。もう一度『入金確認』のボタンから進めてください。"}])
        return True
    text = event["message"]["text"].strip()
    if text in ("やめる", "キャンセル", "中止"):
        flow_update(row, status="payment_cancelled")
        line_reply(reply, [{"type": "text", "text": "やめました。"}])
        return True
    today = datetime.now(JST).date()
    d = parse_postcheck_date(text, today)
    if not d:
        line_reply(reply, [{"type": "text", "text": "日付が読み取れませんでした。「12/25」や「2026-12-25」の形で送ってください。"}])
        return True
    page_id = flow_data(row).get("page")
    try:
        p = notion_call("GET", f"pages/{page_id}")
    except Exception:
        flow_update(row, status="payment_cancelled")
        line_reply(reply, [{"type": "text", "text": "案件が見つかりませんでした。もう一度『入金確認』のボタンから進めてください。"}])
        return True
    notion_call("PATCH", f"pages/{p['id']}", {"properties": {
        "入金連絡": {"select": {"name": "入金予定の連絡あり"}}, "入金予定日（お客様連絡）": {"date": {"start": d.isoformat()}},
        "入金連絡の記録日": {"date": {"start": today.isoformat()}}}})
    flow_update(row, status="payment_done")
    line_reply(reply, [{"type": "text", "text": f"📣 {plain(p, 'お客様名')}の入金予定日を {d.month}/{d.day} として記録しました。経理にも見えます。予定日を過ぎても入金が確認できないときは、入金確認の一覧で知らせます。"}])
    return True


# ---------- Safie（ウェアラブルカメラ）の担当日（2026-12-16 今川さん指示） ----------
# 関東に1台だけあるカメラを、関東稼働のアポインターから日替わりで割り当てる（scripts/safie_assign.py が選んで告知する）。
# 本人が答えるのは、①前日の夜に「準備できたか」（充電・持ち物）②その日の最後に「使って稼働できたか」。
# 準備できない・使えなかったときは、理由（充電不足／忘れた／その他＝コメント）まで聞く。記録は deal_recordings
# （storage_path=safie、customer_name＝JSON {date,name,prep,prep_reason,used,use_reason,use_comment,…}）。
SAFIE_PATH = "safie"
SAFIE_PREFIX = "safie "
SAFIE_REASONS = ("充電不足", "忘れた", "その他")


def safie_row(row_id: str) -> dict | None:
    rows = sb("GET", f"deal_recordings?id=eq.{row_id}&storage_path=eq.{SAFIE_PATH}&select=*") or []
    return rows[0] if rows else None


def safie_data(row: dict) -> dict:
    try:
        return json.loads(row.get("customer_name") or "{}")
    except json.JSONDecodeError:
        return {}


def safie_save(row: dict, data: dict) -> None:
    sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"customer_name": json.dumps(data, ensure_ascii=False)})


def _safie_reason_buttons(phase: str, row_id) -> dict:
    return {"items": [{"type": "action", "action": {"type": "message", "label": r, "text": f"{SAFIE_PREFIX}理由 {phase} {r} {row_id}"}} for r in SAFIE_REASONS]}


_SAFIE_NIGHT = {"夜承知": "承知しました！", "夜待ってた": "待ってました！", "夜任せて": "任せてください！", "夜不可": "明日はできません。"}
_SAFIE_NIGHT_REPLY = {"夜承知": "ありがとうございます！明日の朝は、Safieを持って出られるよう、今夜のうちに充電と持ち物の準備をお願いします。",
                      "夜待ってた": "その意気です！今夜のうちに充電と持ち物の準備をして、明日はSafieを首にかけてアポを回ってください。",
                      "夜任せて": "頼もしいです！充電と持ち物の準備をお願いします。明日の朝も、ここでお知らせします。"}


def handle_safie_button(event: dict, closer: dict) -> bool:
    text = event["message"]["text"].strip()
    if not text.startswith(SAFIE_PREFIX):
        return False
    reply, uid = event["replyToken"], event["source"]["userId"]
    m = re.match(r"^safie\s+(夜承知|夜待ってた|夜任せて|夜不可|朝OK|朝未準備|朝使えない|使えた|使えなかった)\s+(\d+)$", text)
    m2 = re.match(r"^safie\s+理由\s+(prep|use)\s+(\S+)\s+(\d+)$", text)
    if not m and not m2:
        line_reply(reply, [{"type": "text", "text": "ボタンの内容が読み取れませんでした。"}])
        return True
    row = safie_row((m or m2).group(2) if m else m2.group(3))
    if not row or row.get("line_user_id") != uid:
        line_reply(reply, [{"type": "text", "text": "この確認は、カメラ担当の本人だけが押せます。"}])
        return True
    d = safie_data(row)
    now = datetime.now(JST).isoformat(timespec="minutes")
    if m:
        act, rid = m.group(1), m.group(2)
        if act in _SAFIE_NIGHT_REPLY:    # 前の晩の告知への返事
            d.update({"ack": _SAFIE_NIGHT[act], "ack_at": now})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": _SAFIE_NIGHT_REPLY[act]}])
        elif act == "夜不可":
            d.update({"ack": _SAFIE_NIGHT[act], "ack_at": now, "declined": True})
            safie_save(row, d)
            flow_start(uid, "safiecomment", "decline", {"id": rid})
            line_reply(reply, [{"type": "text", "text": "了解しました。できない理由を一言で教えてください（別の人に担当を替えます）。"}])
        elif act == "朝OK":
            d.update({"prep": "ok", "prep_at": now})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": "✅ 準備OKで記録しました。Safieを首にかけて、アポを回ってください！稼働の最後に「使えたか」を聞きます。"}])
        elif act == "朝未準備":
            d.update({"prep": "ng", "prep_at": now})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": "準備ができていないのですね。出発前に、①充電 ②取り付けの確認をしてください。使えない場合は、あらためて「使えない」を押してください。"}])
        elif act == "朝使えない":
            d.update({"used": "no", "used_at": now, "unavailable_in_morning": True})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": "使えない理由を選んでください。", "quickReply": _safie_reason_buttons("use", rid)}])
        elif act == "使えた":
            d.update({"used": "yes", "used_at": now})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": "✅ Safieを使って稼働できたと記録しました。お疲れさまでした！撮影した内容は、アポの質の振り返りに使いましょう。"}])
        else:
            d.update({"used": "no", "used_at": now})
            safie_save(row, d)
            line_reply(reply, [{"type": "text", "text": "使えなかった理由を選んでください。", "quickReply": _safie_reason_buttons("use", rid)}])
        return True
    phase, reason, rid = m2.group(1), m2.group(2), m2.group(3)
    if reason not in SAFIE_REASONS:
        line_reply(reply, [{"type": "text", "text": "理由を選び直してください。"}])
        return True
    d[f"{phase}_reason"] = reason
    safie_save(row, d)
    if reason == "その他":
        flow_start(uid, "safiecomment", phase, {"id": rid})
        line_reply(reply, [{"type": "text", "text": "理由をコメントで教えてください（例: 機器の不具合、雨で中止 など）。"}])
    else:
        line_reply(reply, [{"type": "text", "text": f"「{reason}」で記録しました。次の担当日は、前日の夜に準備しておきましょう。"}])
    return True


def handle_safie_comment(event: dict, closer: dict) -> bool:
    row = flow_active(event["source"]["userId"], "safiecomment")
    if not row:
        return False
    reply = event["replyToken"]
    if row.get("expired"):
        line_reply(reply, [{"type": "text", "text": "時間が空いたので、いったん閉じました。"}])
        return True
    fd = flow_data(row)
    srow = safie_row(str(fd.get("id")))
    comment = event["message"]["text"].strip()[:300]
    phase = row.get("result")
    msg = "コメントを記録しました。ありがとうございます。"
    if srow:
        d = safie_data(srow)
        d[f"{phase}_comment"] = comment
        safie_save(srow, d)
        if phase == "decline":   # 担当をできない → 担当から外して、朝までに別の人に替える（scripts/safie_assign.py）。今川さんにも知らせる
            sb("PATCH", f"deal_recordings?id=eq.{srow['id']}", {"status": "safie_declined"})
            admin = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
            if admin:
                line_push(admin[0]["line_user_id"], [{"type": "text", "text": f"📷 {d.get('name')}さんが、{md(d.get('date', ''))}のカメラ担当をできません（理由：{comment}）。朝までに別の人に替えます。"}])
            msg = "了解しました。別の人に担当を替えます。理由もありがとうございます。"
    flow_update(row, status="safiecomment_done")
    line_reply(reply, [{"type": "text", "text": msg}])
    return True


GROUP_LABEL = "group_label"   # グループの名前付け（line_user_id＝グループID、customer_name＝{"shop": "G.L"|"AZ"}）


GP_PROGRESS = ["日程調整中", "施工予定", "施工中", "延期・再調整", "完工", "中止"]
GP_SHIP = ["発送先確認中", "発送準備中", "一部発送", "発送済み", "到着確認済み", "要確認", "対象外"]


def apply_group_proposal(row: dict) -> str:
    """施工グループの発言から作った提案を、施工案件一覧に反映する（今川さんが［反映］を押したときだけ呼ぶ）。戻り値: 結果の一文。"""
    q = json.loads(row["customer_name"])
    cid, name = q["cid"], q.get("name", "")
    page = notion_call("GET", f"pages/{cid}", None, NOTION_VERSION_V2)
    if plain(page, "進捗") in ("完工", "中止"):
        return f"{name}：すでに「{plain(page, '進捗')}」のため、反映しませんでした"
    ch = q.get("changes") or {}
    props, done = {}, []
    if ch.get("進捗") in GP_PROGRESS:
        props["進捗"] = {"select": {"name": ch["進捗"]}}
        done.append(f"進捗→{ch['進捗']}")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00", str(ch.get("施工日時") or "")):
        props["施工日時"] = {"date": {"start": ch["施工日時"]}}
        done.append(f"施工日時→{pc_fmt_dt(ch['施工日時'])}")
    if ch.get("機器発送状況") in GP_SHIP:
        props["機器発送状況"] = {"select": {"name": ch["機器発送状況"]}}
        done.append(f"機器発送→{ch['機器発送状況']}")
    note = (q.get("note") or "").strip()
    if note:
        today = datetime.now(JST).date()
        old = plain(page, "次の確認")
        props["次の確認"] = {"rich_text": [{"type": "text", "text": {"content": ((old + "\n") if old else "") + f"[{today.month}/{today.day} グループ] {note}"}}]}
        done.append("次の確認に追記")
    if not props:
        return f"{name}：反映する項目がありませんでした"
    if ch.get("進捗") == "完工":   # 経理への完工連絡のために、完工した日時を残す
        dd = str(q.get("done_date") or datetime.now(JST).date().isoformat())
        mt = re.search(r"(\d{1,2}):(\d{2})$", str(q.get("at") or ""))
        props["完工日時"] = {"date": {"start": f"{dd}T{int(mt.group(1)):02d}:{mt.group(2)}:00+09:00" if mt else dd}}
    notion_call("PATCH", f"pages/{cid}", {"properties": props}, NOTION_VERSION_V2)
    if ch.get("進捗") == "完工":   # 完工にしたら、紐づく商談案件にも完工日を入れる（施工側の退室の連絡の日）
        try:
            deal = [x["id"] for x in ((page.get("properties") or {}).get("商談案件") or {}).get("relation") or []]
            if deal:
                d = str(q.get("done_date") or datetime.now(JST).date().isoformat())
                notion_call("PATCH", f"pages/{deal[0]}", {"properties": {"完工日": {"date": {"start": d}}, "完工確認済み": {"checkbox": True}}}, NOTION_VERSION_V2)
                done.append(f"商談案件の完工日→{d}")
        except Exception as e:  # noqa: BLE001
            print(f"group proposal: 完工日の反映に失敗（{name}）: {e}")
            done.append("商談案件の完工日は未反映（要確認）")
    return f"{name}：" + "／".join(done)


def handle_group_proposal(event: dict, closer: dict) -> bool:
    """今川さんが、夜のまとめの［反映］［見送り］を押す。「施工反映 12」「施工反映 all」「施工見送り 12」「施工見送り all」。"""
    m = re.match(r"^施工(反映|見送り)\s+(all|\d+)$", event["message"]["text"].strip())
    if not m:
        return False
    if not is_admin(closer):
        return True
    reply, act, which = event["replyToken"], m.group(1), m.group(2)
    q = "deal_recordings?storage_path=eq.group_proposal&status=eq.proposal_pending&order=received_at.asc&select=*"
    rows = sb("GET", q if which == "all" else q + f"&id=eq.{int(which)}") or []
    if not rows:
        line_reply(reply, [{"type": "text", "text": "対象の提案が見つかりませんでした（反映済み・見送り済み、または保存期間が過ぎたかもしれません）。"}])
        return True
    results = []
    for r in rows:
        try:
            if act == "反映" and which == "all" and json.loads(r["customer_name"]).get("group_key"):
                results.append("⏭ " + json.loads(r["customer_name"]).get("name", "") + "：候補が複数あるため「すべて反映」では反映しません（個別に選んでください）")
                continue
            if act == "反映":
                results.append("✅ " + apply_group_proposal(r))
                sb("PATCH", f"deal_recordings?id=eq.{r['id']}", {"status": "proposal_applied"})
                gk = json.loads(r["customer_name"]).get("group_key")
                if gk:   # 時刻の突き合わせで候補が複数だったときは、1つ反映したら残りは見送りにする
                    for o in sb("GET", "deal_recordings?storage_path=eq.group_proposal&status=eq.proposal_pending&select=id,customer_name") or []:
                        if o["id"] != r["id"] and json.loads(o["customer_name"]).get("group_key") == gk:
                            sb("PATCH", f"deal_recordings?id=eq.{o['id']}", {"status": "proposal_skipped"})
            else:
                results.append("見送り：" + json.loads(r["customer_name"]).get("name", ""))
                sb("PATCH", f"deal_recordings?id=eq.{r['id']}", {"status": "proposal_skipped"})
        except Exception as e:  # noqa: BLE001
            print(f"group proposal {act} failed (id={r['id']}): {e}")
            results.append(f"⚠ {json.loads(r['customer_name']).get('name', '')}：うまくいきませんでした（Notionは変えていません）")
    head = "施工案件に反映しました" if act == "反映" else "見送りました（Notionは変えていません）"
    line_reply(reply, [{"type": "text", "text": (head + "\n" + "\n".join(results))[:4800]}])
    return True


def handle_group_register(event: dict, closer: dict) -> bool:
    """今川さんが、グループがG.LかAZかを教える。「グループ登録 a1b2 G.L」（a1b2＝夜のまとめに出るグループの末尾4文字）。"""
    m = re.match(r"^グループ登録\s+(\S+)\s+(G\.?L|AZ|アポ報告|商談報告)$", event["message"]["text"].strip(), re.I)
    if not m:
        return False
    reply = event["replyToken"]
    if not is_admin(closer):
        return True
    kind = m.group(2)
    code, shop = m.group(1).lower(), (kind if kind in ("アポ報告", "商談報告") else "AZ" if kind.upper() == "AZ" else "G.L")
    rows = sb("GET", f"deal_recordings?storage_path=eq.{GROUP_MESSAGE}&order=received_at.desc&limit=500&select=customer_name") or []
    gids = {json.loads(r["customer_name"]).get("group", "") for r in rows}
    hit = [g for g in gids if g and g.lower().endswith(code)]
    if len(hit) != 1:
        line_reply(reply, [{"type": "text", "text": f"末尾が「{code}」のグループが{'見つかりません' if not hit else '複数あります'}。夜のまとめに出た4文字を、そのまま送ってください。"}])
        return True
    gid = hit[0]
    sb("DELETE", f"deal_recordings?storage_path=eq.{GROUP_LABEL}&line_user_id=eq.{urllib.parse.quote(gid)}")
    sb("POST", "deal_recordings", {"line_user_id": gid, "storage_path": GROUP_LABEL, "status": "active",
                                  "customer_name": json.dumps({"shop": shop}, ensure_ascii=False)})
    if shop in ("アポ報告", "商談報告"):
        line_reply(reply, [{"type": "text", "text": f"グループ（…{gid[-4:]}）を「{shop}のグループ」として登録しました。"
                                                    "\n毎晩22:00に、この日の報告を整理して、今川さんだけにお送りします（Notionへの反映はまだしません）。"}])
        return True
    line_reply(reply, [{"type": "text", "text": f"グループ（…{gid[-4:]}）を「{shop}の施工グループ」として登録しました。"
                                                "\n今後のまとめでは、このグループの発言に「" + shop + "」と付けて知らせます。"}])
    return True


# ---------- 施工担当への1日のまとめ（今川さんの承認後だけ送る） ----------
DIGEST_KIND = "construction_digest"


def handle_construction_digest(event: dict, closer: dict) -> bool:
    """今川さん（管理者）が、夜のまとめの確認メッセージの［送る］［見送り］を押したとき。承認されたときだけ、施工担当の個別LINEへ送る。"""
    m = re.match(r"^施工連絡\s+(承認|見送り)\s+(\d+)$", event["message"]["text"].strip())
    if not m:
        return False
    reply = event["replyToken"]
    if not is_admin(closer):
        return True   # 管理者以外が送っても何もしない
    rows = sb("GET", f"deal_recordings?id=eq.{m.group(2)}&storage_path=eq.{DIGEST_KIND}&select=*") or []
    if not rows:
        line_reply(reply, [{"type": "text", "text": "該当するまとめが見つかりませんでした。"}])
        return True
    row, d = rows[0], flow_data(rows[0])
    if row["status"] != "awaiting_approval":
        line_reply(reply, [{"type": "text", "text": "このまとめは、すでに処理済みです。"}])
        return True
    event_ids = d.get("events") or []

    def mark(status_row: str, status_ev: str) -> None:
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": status_row})
        if event_ids:
            sb("PATCH", f"deal_recordings?id=in.({','.join(str(i) for i in event_ids)})", {"status": status_ev})

    if m.group(1) == "見送り":
        mark("digest_skipped", "event_skipped")
        line_reply(reply, [{"type": "text", "text": "施工担当へは送らず、見送りました。"}])
        return True
    staff = sb("GET", "closer_line_users?role=eq.construction&select=line_user_id,closer_name") or []
    if not staff:
        line_reply(reply, [{"type": "text", "text": "施工担当がbotに登録されていないため、送れません。登録できたら、もう一度［送る］を押してください。"}])
        return True
    ok = []
    for st in staff:
        try:
            line_push(st["line_user_id"], [{"type": "text", "text": d.get("text") or ""}])
            ok.append(st.get("closer_name") or "")
        except Exception as e:  # noqa: BLE001
            print(f"construction digest push failed ({st.get('closer_name')}): {e}")
    if not ok:
        line_reply(reply, [{"type": "text", "text": "送信に失敗しました。もう一度［送る］を押してください。"}])
        return True
    mark("digest_sent", "event_sent")
    line_reply(reply, [{"type": "text", "text": f"施工担当{len(ok)}名（{'、'.join(ok)}）に送りました。"}])
    return True


# ---- 施工部（大谷さん）への共有に対する返信：AZに振る案件（2026-12-21 今川さん指示） ----
# scripts/construction_share.py が施工担当へ共有文（番号つきの新規依頼）を送り、deal_recordings に share_list（status=share_active）を残す。
# 施工担当が「②⑤ AZ」「水谷邸はAZ」のように番号か案件名で返信 → 解析して、Notion「施工案件一覧」の施工店を設定し、今川さんに知らせる。
# 曖昧（以外・全部・番号が範囲外・会社名が両方・案件が特定できない 等）なときは、反映せずに今川さんへ確認する（［反映する］［見送る］）。
SHARE_LIST = "share_list"
SHARE_PENDING = "share_reply_pending"
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫"


def parse_share_reply(text: str, items: list[dict]) -> dict:
    """戻り値: {"selected": [item], "company": "AZ"|"G.L"|"", "ambiguous": [理由], "relevant": bool}"""
    import unicodedata
    t = unicodedata.normalize("NFKC", re.sub("[①-⑫]", " ", text or ""))   # 丸数字はNFKCで数字になってしまうので、先に外す（下で別に数える）
    amb: list[str] = []
    has_az = bool(re.search(r"AZ|エーゼット", t, re.I))
    has_gl = bool(re.search(r"G\.?L|ジーエル", t, re.I))
    company = "AZ" if has_az and not has_gl else ("G.L" if has_gl and not has_az else "")
    if has_az and has_gl:
        amb.append("AZとG.Lの両方が書かれています")
    t_nodate = re.sub(r"\d{1,2}/\d{1,2}|\d+\s*(?:日|月|時|分|件)", " ", t)
    sel: dict[int, dict] = {}
    for it in items:
        base_name = re.sub(r"[（(].*?[）)]", "", it["name"]).replace("邸", "")
        if base_name and base_name in t:
            sel[it["n"]] = it
    for ch in _CIRCLED:
        if ch in text:
            n = _CIRCLED.index(ch) + 1
            hit = [it for it in items if it["n"] == n]
            if hit:
                sel[n] = hit[0]
            else:
                amb.append(f"番号 {n} は一覧にありません")
    for m in re.finditer(r"(?<![\d.])(\d{1,2})(?![\d.])", t_nodate):
        n = int(m.group(1))
        hit = [it for it in items if it["n"] == n]
        if hit:
            sel[n] = hit[0]
        else:
            amb.append(f"番号 {n} は一覧にありません")
    if re.search(r"以外|全部|すべて|全て|残り|他は|ほか|どれか|かも|たぶん|多分|？|\?", t):
        amb.append("「以外・全部・残り」などの言い方や迷いの表現があります")
    relevant = bool(sel) or has_az or has_gl
    if relevant and not sel:
        amb.append("案件（番号か案件名）が特定できません")
    if relevant and not company:
        company = "AZ"   # 「AZに振る案件を返信」が決まりなので、会社名が無ければAZ
    return {"selected": [sel[k] for k in sorted(sel)], "company": company, "ambiguous": amb, "relevant": relevant}


def share_apply(assign: list[dict], company: str) -> list[str]:
    done = []
    for a in assign:
        if not a.get("page"):
            done.append(f"{a['name']}（Notionの施工案件が見つからず未反映）")
            continue
        notion_call("PATCH", f"pages/{a['page']}", {"properties": {"施工店": {"select": {"name": company}}}})
        done.append(a["name"])
    return done


def handle_share_reply(event: dict, closer: dict) -> bool:
    """施工担当（role=construction）からの、AZに振る案件の返信。"""
    if closer.get("role") != "construction":
        return False
    text = (event.get("message", {}).get("text") or "").strip()
    rows = sb("GET", f"deal_recordings?storage_path=eq.{SHARE_LIST}&status=eq.share_active&order=received_at.desc&limit=1&select=*") or []
    if not rows:
        return False
    items = (flow_data(rows[0]).get("items") or [])
    p = parse_share_reply(text, items)
    if not p["relevant"]:
        return False
    reply = event["replyToken"]
    admin = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
    admin_uid = admin[0]["line_user_id"] if admin else ""
    who = closer.get("closer_name") or "施工担当"
    names = "、".join(i["name"] for i in p["selected"]) or "（特定できず）"
    if not p["ambiguous"]:
        try:
            done = share_apply(p["selected"], p["company"])
        except Exception as e:  # noqa: BLE001
            print(f"share_apply failed: {e}")
            p["ambiguous"].append(f"Notionへの反映に失敗しました（{str(e)[:60]}）")
        else:
            if admin_uid:
                line_push(admin_uid, [{"type": "text", "text": f"🔧 {who}さんの返信を反映しました。\n施工店：{p['company']} ← {'、'.join(done)}\n（原文）{text[:200]}"}])
            line_reply(reply, [{"type": "text", "text": f"承知しました。{p['company']}に振る案件：{names}。今川にも共有しました。"}])
            return True
    # 曖昧：反映せず、今川さんに確認する
    pend = {"assign": [{"name": i["name"], "page": i.get("page")} for i in p["selected"]], "company": p["company"] or "AZ", "raw": text[:300], "who": who}
    made = sb("POST", "deal_recordings", {"line_user_id": admin_uid or "", "storage_path": SHARE_PENDING, "status": "share_pending",
                                          "customer_name": json.dumps(pend, ensure_ascii=False)})
    rid = (made[0] if isinstance(made, list) else made)["id"]
    msg = (f"❓ {who}さんの返信に、曖昧な点があります。\n（原文）{text[:200]}\n曖昧な点：{'／'.join(p['ambiguous'])}\n"
           f"私の読み取り：{p['company'] or 'AZ'} ← {names}")
    if admin_uid:
        msgd = {"type": "text", "text": msg}
        if p["selected"] and not any("一覧にありません" in x or "特定できません" in x for x in p["ambiguous"]):
            msgd["quickReply"] = quick_reply([f"施工店反映 承認 {rid}", f"施工店反映 見送り {rid}"])
        else:
            msgd["text"] += "\n（このままでは反映できません。大谷さんに聞き直すか、案件名と会社を教えてください）"
        line_push(admin_uid, [msgd])
    line_reply(reply, [{"type": "text", "text": "ありがとうございます。内容を確認してから反映します。"}])
    return True


def handle_share_reply_confirm(event: dict, closer: dict) -> bool:
    """今川さんが、曖昧だった返信の読み取りを［反映する］［見送る］で確定する。"""
    m = re.match(r"^施工店反映\s+(承認|見送り)\s+(\d+)$", event["message"]["text"].strip())
    if not m:
        return False
    if not is_admin(closer):
        return True
    rows = sb("GET", f"deal_recordings?id=eq.{m.group(2)}&storage_path=eq.{SHARE_PENDING}&select=*") or []
    if not rows or rows[0]["status"] != "share_pending":
        line_reply(event["replyToken"], [{"type": "text", "text": "この確認は、すでに処理済みか、見つかりませんでした。"}])
        return True
    d = flow_data(rows[0])
    if m.group(1) == "見送り":
        sb("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", {"status": "share_skipped"})
        line_reply(event["replyToken"], [{"type": "text", "text": "反映せずに見送りました。"}])
        return True
    try:
        done = share_apply(d.get("assign") or [], d.get("company") or "AZ")
    except Exception as e:  # noqa: BLE001
        print(f"share confirm apply failed: {e}")
        line_reply(event["replyToken"], [{"type": "text", "text": "Notionへの反映に失敗しました。もう一度お試しください。"}])
        return True
    sb("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", {"status": "share_applied"})
    line_reply(event["replyToken"], [{"type": "text", "text": f"反映しました。施工店：{d.get('company') or 'AZ'} ← {'、'.join(done)}"}])
    return True


def line_push(to: str, messages: list) -> None:
    if _DEFER_PUSH:   # 深夜に今川さんが答えた回答は、メモを書いた本人へも朝6:00以降に送る
        sb("POST", "deal_recordings", {"line_user_id": to, "storage_path": "deferred_push", "status": "deferred_pending",
                                      "customer_name": json.dumps(messages, ensure_ascii=False)})
        return
    _line_request("https://api.line.me/v2/bot/message/push", "POST", json.dumps({"to": to, "messages": messages}).encode(),
                  {"Content-Type": "application/json"})


ADMIN_NAME = "今川"
SILENT_DONE_WORDS = {"終礼で解決", "解決済み", "解決済"}   # 終礼でその場で解決したもの：記録だけして本人には送らない
SHARE_OK_TEXT, SHARE_NG_TEXT = "全員に共有OK", "共有しない"
ANSWER_PREFIX = re.compile(r"^回答\s*([^\s:：]+)\s*[:：\s]\s*(.+)$", re.S)


def deferrable(fn):
    """今川さんが深夜に質問へ答えたときだけ、返信と本人への送信を朝6:00以降に回す（上の _DEFER_TO / _DEFER_PUSH）。"""
    def wrapper(event: dict, closer: dict) -> bool:
        global _DEFER_TO, _DEFER_PUSH
        quiet = closer.get("closer_name") == ADMIN_NAME and in_quiet_hours()
        if quiet:
            _DEFER_TO, _DEFER_PUSH = event["source"]["userId"], True
        try:
            return fn(event, closer)
        finally:
            _DEFER_TO, _DEFER_PUSH = None, False
    return wrapper


def handle_admin_answer(event: dict, closer: dict) -> bool:
    """今川さんの回答を、困ったメモの本人へ送る。毎晩の共有（scripts/trouble_digest.py）の「回答待ち」メッセージに
    LINEの返信（引用）で答えるか、「回答 平井：本文」と送る。本人へ回答を届け、Notionの回答欄と状態（解決）を更新する。"""
    if closer.get("closer_name") != ADMIN_NAME:
        return False
    raw = event["message"]["text"].strip()
    quoted = event["message"].get("quotedMessageId")
    page_id, answer = None, raw
    if quoted:
        rows = sb("GET", f"deal_recordings?storage_path=eq.trouble_q&customer_name=eq.{quoted}&limit=1&select=notion_url") or []
        if not rows:
            return False
        page_id = rows[0]["notion_url"]
    else:
        m = ANSWER_PREFIX.match(raw)
        if not m:
            return False
        found = notion_call("POST", f"databases/{TROUBLE_DB}/query", {"filter": {"and": [
            {"property": "投稿者", "select": {"equals": m.group(1)}}, {"property": "状態", "select": {"equals": "回答待ち"}}]},
            "sorts": [{"property": "投稿日時", "direction": "descending"}], "page_size": 1})["results"]
        if not found:
            line_reply(event["replyToken"], [{"type": "text", "text": f"{m.group(1)}さんの回答待ちのメモは見つかりませんでした。"}])
            return True
        page_id, answer = found[0]["id"], m.group(2).strip()
    page = notion_call("GET", f"pages/{page_id}")
    member, original = plain(page, "投稿者"), plain(page, "原文")
    old = plain(page, "回答")
    if answer in SILENT_DONE_WORDS:
        notion_call("PATCH", f"pages/{page_id}", {"properties": {
            "回答": {"rich_text": rt((old + "\n" if old else "") + f"終礼で解決（{md(datetime.now(JST).date().isoformat())}）")},
            "状態": {"select": {"name": "解決"}}}})
        line_reply(event["replyToken"], [{"type": "text", "text": f"{member}さんのメモを「終礼で解決」として記録しました（本人には送っていません）。"}])
        return True
    notion_call("PATCH", f"pages/{page_id}", {"properties": {
        "回答": {"rich_text": rt((old + "\n" if old else "") + answer)}, "状態": {"select": {"name": "解決"}}}})
    users = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(member)}&select=line_user_id&limit=1") or []
    if not users:
        line_reply(event["replyToken"], [{"type": "text", "text": f"回答はNotionに保存しましたが、{member}さんのLINEが見つからず送れませんでした。"}])
        return True
    posted = plain(page, "投稿日時")
    when = f"{md(posted)} {posted[11:16]}" if posted else "以前"
    scene = f"（場面：{plain(page, '起きる場面')}）" if plain(page, "起きる場面") else ""
    idea = f"\n\n【あなたが考えた解決案】\n{_clip(plain(page, '本人の解決案'), 300)}" if plain(page, "本人の解決案") else ""
    line_push(users[0]["line_user_id"], [{"type": "text", "text": (
        f"💡 {when}に送ってくれた困ったメモ{scene}への回答です\n\n【あなたのメモ】\n{_clip(original, 1500)}{idea}\n\n"
        f"【今川さんからの回答】\n{answer}\n\nメニューの『困ったメモを見返す』でいつでも見返せます。\n\n"
        "同じことで困っている仲間のために、このQ&Aを全員に共有してもいいですか？（名前は出しません）")[:4900],
        "quickReply": quick_reply([SHARE_OK_TEXT, SHARE_NG_TEXT])}])
    sb("PATCH", f"deal_recordings?line_user_id=eq.{users[0]['line_user_id']}&storage_path=eq.share_ok&status=eq.awaiting_share_ok",
       {"status": "share_ok_cancelled"})
    sb("POST", "deal_recordings", {"line_user_id": users[0]["line_user_id"], "storage_path": "share_ok",
                                  "status": "awaiting_share_ok", "notion_url": page_id})
    line_reply(event["replyToken"], [{"type": "text", "text": f"{member}さんに回答を送りました。"}])
    return True


def handle_share_consent(event: dict, closer: dict) -> bool:
    """回答を受け取った本人が、そのQ&Aを全員に共有してよいか答える（7日以内の直近の回答が対象）。"""
    text = event["message"]["text"].strip()
    if text not in (SHARE_OK_TEXT, SHARE_NG_TEXT):
        return False
    uid = event["source"]["userId"]
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&storage_path=eq.share_ok&status=eq.awaiting_share_ok"
                     "&order=received_at.desc&limit=1&select=*") or []
    received = datetime.fromisoformat(rows[0]["received_at"].replace("Z", "+00:00")) if rows else None
    if not rows or datetime.now(timezone.utc) - received > timedelta(days=7):
        line_reply(event["replyToken"], [{"type": "text", "text": "対象の回答が見つかりませんでした。"}])
        return True
    ok = text == SHARE_OK_TEXT
    notion_call("PATCH", f"pages/{rows[0]['notion_url']}", {"properties": {"全員に共有OK": {"checkbox": ok}}})
    sb("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", {"status": "share_ok_done" if ok else "share_ok_declined"})
    line_reply(event["replyToken"], [{"type": "text", "text": (
        "ありがとうございます！名前を出さずに、全員の『困ったメモを見返す』に解決済みQ&Aとして載せます。" if ok
        else "了解しました。このQ&Aはあなただけが見られます。")}])
    return True


# ---------------------------------------------------------------- 月次MTの改善ポイントを、毎週の宣言に落とす（2026-11から）
# 月次MTで scripts/monthly_plan.py が出した「どこをどれだけ改善すれば何万円増えるか」（計画JSON）を、宣言の登録の
# 最初に見せ、その改善のための宣言（いつ・誰と・何を）を決めてもらう。月単位のアクションプランはイメージしにくいので、
# 毎週の宣言で回す（2026-10-29 今川さん指示）。宣言の実行日の前日夕方のリマインドと、実行日の夜の「できましたか？」は
# scripts/homework_reminder.py が送り、ここで返事を📝週次PDCAの「実行チェック」に記録する。
PLAN_PATH = "plans/{month}.json"   # Supabase Storage（deal-recordingsバケット。非公開）
HW_DONE, HW_NOT_DONE = "宣言やった！", "宣言できなかった"
HW_DONE_OLD, HW_NOT_DONE_OLD = "宿題やった！", "宿題できなかった"   # 旧ボタンも受け付ける
LEVER_TEXT = {"対面率": "訪問→対面", "対話率": "対面→対話", "アポ率": "対話→アポ", "アポ→契約率": "アポ1件あたりの契約",
              "商談→契約率": "商談→契約", "残る率": "契約が残る率"}
LEVER_SUGGEST = {   # 宣言①の選択肢の先頭に足す（ボタンの文字は20字まで）
    "対面率": ["時間帯を変えて回る", "インターホンの一言を変える"],
    "対話率": ["玄関先の最初の一言を変える", "ロープレで切り返しを練習"],
    "アポ率": ["同行してアポの取り切りを学ぶ", "アポトークを作り直して見てもらう"],
    "アポ→契約率": ["アポ時にご主人の同席を確認", "商談前日にフォローLINE"],
    "商談→契約率": ["自分の商談録音を聞き返して直す", "クロージングのロープレ"],
    "残る率": ["契約時にご主人の同意を必ず取る", "契約翌日にお礼の電話"],
}


def sb_storage_get(bucket: str, path: str) -> bytes | None:
    req = urllib.request.Request(f"{SUPABASE_URL}/storage/v1/object/{bucket}/{path}",
                                 headers={"Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            return None
        raise


def member_month_plan(name: str) -> dict | None:
    """今月の計画（月次MTの予算・目標・改善ポイント）。まだ無ければNone。"""
    try:
        raw = sb_storage_get("deal-recordings", PLAN_PATH.format(month=datetime.now(JST).strftime("%Y-%m")))
        return next((m for m in json.loads(raw).get("members", []) if m.get("name") == name), None) if raw else None
    except Exception as e:  # noqa: BLE001 - 計画が読めなくても宣言の登録は続ける
        print(f"month plan read error: {e}")
        return None


def plan_pct(x) -> str:
    return f"{x * 100:.1f}%" if isinstance(x, (int, float)) else "-"


def hw_plan_intro(m: dict) -> str:
    lines = ["📊 今月の改善ポイント（月次MTより）",
             f"予算{m['budget']:.0f}万／今の目標どおりだと約{m['proj_sales']:.0f}万"
             + (f"（あと{m['gap']:.0f}万）" if m.get("gap", 0) > 0 else "（予算に届く見込み）")]
    for i, lv in enumerate((m.get("levers") or [])[:2], 1):
        apo = f"アポ+{lv['gain_apo']:.0f}件→" if lv.get("gain_apo") else ""
        lines.append(f"{i}. {LEVER_TEXT.get(lv['key'], lv['key'])} {plan_pct(lv['now'])}→{plan_pct(lv['bench'])}で {apo}+{lv['gain_sales']:.0f}万")
    lines.append("\nここを良くするための宣言を、今週1つ決めましょう。")
    return "\n".join(lines)


def hw_choices_for(m: dict | None, base: list[str]) -> list[str]:
    extra = []
    for lv in (m or {}).get("levers") or []:
        extra += LEVER_SUGGEST.get(lv["key"], [])
    out = list(dict.fromkeys(extra[:4] + [c for c in base if c != HW_OTHER]))[:12]
    return out + [HW_OTHER]


def hw_check_week_key(today: date) -> str:
    """今やっている宣言の週初日（scripts/daily_mission.py の week_homework と同じ決め方）。"""
    monday = today - timedelta(days=today.weekday())
    return (monday - timedelta(days=7 if today.weekday() >= 2 else 14)).isoformat()


def handle_homework_check(event: dict, closer: dict) -> bool:
    """宣言の実行日の夜に聞いた「できましたか？」への返事を記録する。"""
    text = event["message"]["text"].strip()
    if text not in (HW_DONE, HW_NOT_DONE):
        return False
    name, reply = closer.get("closer_name") or "", event["replyToken"]
    today = datetime.now(JST).date()
    try:
        found = notion_call("POST", f"data_sources/{PDCA_DATABASE_ID}/query", {"filter": {"and": [
            {"property": "氏名", "select": {"equals": name}},
            {"property": "週初日", "date": {"equals": hw_check_week_key(today)}}]}, "page_size": 1}, NOTION_VERSION_V2)["results"]
        if not found:
            line_reply(reply, [{"type": "text", "text": "今週の宣言が見つかりませんでした。「宣言を登録する」から登録してください。",
                                "quickReply": quick_reply([HW_TRIGGER])}])
            return True
        log = plain(found[0], "実行チェック")
        mark = f"{today.month}/{today.day} {'やった' if text == HW_DONE else 'できなかった'}"
        lines = [x for x in log.splitlines() if x and not x.startswith(f"{today.month}/{today.day} ")] + [mark]
        notion_call("PATCH", f"pages/{found[0]['id']}", {"properties": {"実行チェック": {"rich_text": rt("\n".join(lines))}}},
                    NOTION_VERSION_V2)
    except Exception as e:
        print(f"homework check error: {e}")
        line_reply(reply, [{"type": "text", "text": "記録に失敗しました。少し待ってから、もう一度ボタンを押してください。"}])
        return True
    done = sum(1 for x in lines if x.endswith("やった"))
    line_reply(reply, [{"type": "text", "text": (
        f"ナイス！🔥 記録しました（今週{done}回目）。この積み重ねが数字に出ます。" if text == HW_DONE else
        "記録しました。できなかった理由を一言メモしておくと、来週のMTで話しやすくなります。\n"
        "次の実行日にやり切りましょう！")}])
    return True


def handle_ap_view(event: dict, closer: dict) -> None:
    """月次カードの「今週のアクションプランを見る」。登録済みなら内容を見せ、未登録ならその場で宣言の登録を始める。"""
    name, reply = closer.get("closer_name") or "", event["replyToken"]
    today = datetime.now(JST).date()
    found = []
    try:
        found = notion_call("POST", f"data_sources/{PDCA_DATABASE_ID}/query", {"filter": {"and": [
            {"property": "氏名", "select": {"equals": name}},
            {"property": "週初日", "date": {"equals": hw_check_week_key(today)}}]}, "page_size": 1}, NOTION_VERSION_V2)["results"]
    except Exception as e:  # noqa: BLE001
        print(f"ap view lookup failed: {e}")
    plan = plain(found[0], "アクションプラン").strip() if found else ""
    if not plan:   # 未登録 → 宣言の登録をその場で始める（①宣言→②いつ→③誰と→④数字）
        event["message"]["text"] = HW_TRIGGER
        if handle_homework(event, closer):
            return
        line_reply(reply, [{"type": "text", "text": "今週のアクションプランはまだ登録されていません。下のボタンから登録しましょう。",
                            "quickReply": quick_reply([HW_TRIGGER])}])
        return
    props = found[0].get("properties") or {}
    nums = [f"{label}{int(v)}" for label, k in (("訪問", "訪問数目標"), ("アポ", "アポ数目標"), ("商談", "商談数目標_自アポ"),
                                               ("契約", "契約数目標_自アポ")) if (v := (props.get(k) or {}).get("number")) is not None]
    log = plain(found[0], "実行チェック").strip()
    text = "📝 今週のアクションプラン（自分で決めた宣言）\n\n" + plan + (f"\n\n数字の目標：{'・'.join(nums)}" if nums else "")
    if log:
        text += "\n\n実行の記録：\n" + log
    text += "\n\n今日はこれを、1つ実行しよう。"
    line_reply(reply, [{"type": "text", "text": text[:4800]}])


# ---- 自分の振り返り（アポインター）／クローザーMT（クローザー）（2026-11-19 今川さん指示） ----
# 📚学び・共有ログDBの、本人の日報（【LINE原文】）を、日ごとにまとめて見返せるようにする。本人の分だけ。
# ・新しい解析はしない。DBにある共有タイプ・一文要約・タグをそのまま使い、本人の原文は「原文を見る」でそのまま返す。
# ・クローザーMT: 直近2週間でタグが繰り返し出ている課題を「最優先」にし、その日の商談（お客様名・エリア・アポインター・結果）を添える。
REVIEW_DAYS = 14
REVIEW_SECTIONS = [   # (見出し, 共有タイプの頭の記号)
    ("✅ うまくいったこと", "①③⑧"),
    ("⚠️ 課題・反省", "②"),
    ("💡 気づき", "⑩⑯"),
    ("➡️ 次にやること", "⑨"),
    ("🗣 共有・質問", "④⑤⑥⑦"),
]
JA_WEEKDAYS = "月火水木金土日"


def _review_orig(detail: str) -> str:
    t = detail
    if t.startswith("【LINE原文】"):
        t = t[len("【LINE原文】"):].lstrip("\n")
    i = t.find("\n\n【要約】")
    return (t[:i] if i >= 0 else t).strip()


def _review_section(type_name: str) -> str | None:
    if "先輩の同行" in type_name:
        return "💡 気づき"
    head = type_name.strip()[:1]
    for title, marks in REVIEW_SECTIONS:
        if head in marks:
            return title
    return None


def _review_reports(name: str, days: int = REVIEW_DAYS) -> list:
    """本人の報告を、日報1通ごとにまとめて新しい順に返す。[{date, orig, sections{見出し:[一文要約]}, tags}]"""
    since = (datetime.now(JST).date() - timedelta(days=days)).isoformat()
    rows, cursor = [], None
    for _ in range(3):
        body = {"filter": {"and": [{"property": "報告者", "select": {"equals": name}},
                                   {"property": "報告日", "date": {"on_or_after": since}}]},
                "sorts": [{"property": "報告日", "direction": "descending"}], "page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        res = notion_call("POST", f"databases/{LEARN_DB}/query", body)
        rows += res.get("results", [])
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    groups: dict = {}
    for p in rows:
        orig = _review_orig(plain(p, "詳細"))
        day = plain(p, "報告日")[:10]
        if not day or not orig:
            continue
        g = groups.setdefault((day, orig[:80]), {"date": day, "orig": orig, "sections": {}, "tags": set()})
        summary = plain(p, "学び（一文要約）").lstrip("🚨 ").strip()
        types = [x.get("name", "") for x in (((p.get("properties") or {}).get("共有タイプ") or {}).get("multi_select") or [])]
        tags = [x.get("name", "") for x in (((p.get("properties") or {}).get("タグ") or {}).get("multi_select") or [])]
        for tp in types:
            sec = _review_section(tp)
            if sec and summary and summary not in g["sections"].setdefault(sec, []):
                g["sections"][sec].append(summary)
            if sec in ("⚠️ 課題・反省", "➡️ 次にやること", "💡 気づき"):
                g["tags"].update(tags)
    return sorted(groups.values(), key=lambda g: g["date"], reverse=True)


def _review_deals(name: str, days: int = REVIEW_DAYS) -> dict:
    """そのクローザーの商談を、日付（日本時間）ごとに。{date: ['阪本邸（鴻巣市・岡野アポ）保留 ／ネック…']}"""
    since = (datetime.now(JST).date() - timedelta(days=days + 1)).isoformat()
    res = notion_call("POST", f"databases/{DEAL_DATABASE_ID}/query", {"filter": {"and": [
        {"property": "クローザー", "select": {"equals": name}},
        {"property": "商談日時", "date": {"on_or_after": since}}]},
        "sorts": [{"property": "商談日時", "direction": "descending"}], "page_size": 100}).get("results", [])
    out: dict = {}
    for p in res:
        start = plain(p, "商談日時")
        try:
            d = (datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(JST).date() if "T" in start
                 else date.fromisoformat(start[:10])).isoformat()
        except ValueError:
            continue
        result = plain(p, "結果")
        if result == "商談予定":
            continue
        who = plain(p, "アポインター")
        line = f"{plain(p, 'お客様名')}（{'・'.join(x for x in (plain(p, 'エリア'), (who + 'アポ') if who else '') if x)}）{result}"
        neck = plain(p, "ネック・保留理由")
        if neck and neck != "-" and result != "契約":
            line += f" ／{_clip(neck, 40)}"
        out.setdefault(d, []).append(line)
    return out


def _review_bubble(report: dict, deals: list, color: str) -> dict:
    d = date.fromisoformat(report["date"])
    body = []
    for title, _ in REVIEW_SECTIONS:
        items = report["sections"].get(title) or []
        if items:
            body.append(_t(title, "sm", "#333333", "bold", "md"))
            body += [_t("・" + _clip(s, 80), "sm", None, None, "sm") for s in items[:3]]
    if deals:
        body.append(_t("📋 この日の商談", "sm", "#333333", "bold", "lg"))
        body += [_t("・" + _clip(x, 90), "xs", "#555555", None, "sm") for x in deals[:6]]
    if not body:
        body = [_t("（要約はありません。原文を見てください）", "sm", "#666666")]
    return {"type": "bubble", "size": "mega",
            "header": {"type": "box", "layout": "vertical", "paddingAll": "12px", "backgroundColor": color,
                       "contents": [_t(f"{d.month}/{d.day}（{JA_WEEKDAYS[d.weekday()]}）の報告", "md", "#FFFFFF", "bold")]},
            "body": {"type": "box", "layout": "vertical", "spacing": "xs", "contents": body},
            "footer": {"type": "box", "layout": "vertical", "contents": [
                {"type": "button", "style": "link", "height": "sm",
                 "action": {"type": "message", "label": "原文を見る", "text": REVIEW_RAW_PREFIX + report["date"]}}]}}


def handle_review(event: dict, closer: dict) -> None:
    """「クローザーMT」「自分の振り返り」。本人の直近2週間の報告を、日ごとに見返す。本人の分だけ。"""
    name = closer.get("closer_name") or ""
    text = event["message"]["text"].strip()
    is_mt = text == CLOSER_MT_TEXT and closer.get("role") in ("closer", "admin")
    if not name:
        line_reply(event["replyToken"], [{"type": "text", "text": "お名前の登録がまだのため表示できません。登録が済むと見られます。"}])
        return
    reports = _review_reports(name)
    if not reports:
        line_reply(event["replyToken"], [{"type": "text", "text": (
            f"直近{REVIEW_DAYS}日の、{name}さんの報告はまだありません。\n日報（終礼の報告）が入ると、ここに出ます。")}])
        return
    deals = {}
    if is_mt:
        try:
            deals = _review_deals(name)
        except Exception as e:
            print(f"review deals failed: {e}")
    head = [f"📒 {name}さんの{'クローザーMT' if is_mt else '振り返り'}（直近{REVIEW_DAYS}日・{name}さんだけに表示）"]
    if is_mt:   # 課題のタグが、別の日にも繰り返し出ているものを「最優先」にする（出た日数が多い順）
        count: dict = {}
        for r in reports:
            for tg in r["tags"]:
                count[tg] = count.get(tg, 0) + 1
        top = sorted(((n, tg) for tg, n in count.items() if n >= 2), reverse=True)[:3]
        if top:
            head.append("\n🔥 最優先で解決したいこと\n" + "\n".join(f"・{tg}（{n}日で出ています）" for n, tg in top))
            tg0 = top[0][1]
            shown = []
            for r in reports:
                if tg0 in r["tags"]:
                    for sec in ("⚠️ 課題・反省", "➡️ 次にやること"):
                        for s in r["sections"].get(sec, [])[:1]:
                            shown.append(f"{md(r['date'])} {_clip(s, 70)}")
            if shown:
                head.append(f"\n「{tg0}」の、これまでの自分の言葉\n" + "\n".join("・" + s for s in shown[:4]))
        else:
            head.append("\n同じ課題が繰り返し出ているものは、まだありません。日ごとの課題と、次にやることを見てください。")
    head.append("\n下に、日ごとの報告をまとめています（左右にスワイプ）。")
    colors = ["#C0392B", "#D35400", "#B9770E", "#7D3C98"]
    bubbles = [_review_bubble(r, deals.get(r["date"], []), colors[i % len(colors)]) for i, r in enumerate(reports[:8])]
    line_reply(event["replyToken"], [{"type": "text", "text": "\n".join(head)[:4900]},
                                     flex_message(f"{name}さんの振り返り（直近{REVIEW_DAYS}日）", bubbles)])


def handle_review_raw(event: dict, closer: dict) -> None:
    """「原文を見る」。その日の本人の報告を、送ったままの文面で返す（本人の分だけ）。"""
    name = closer.get("closer_name") or ""
    day = event["message"]["text"].strip()[len(REVIEW_RAW_PREFIX):].strip()[:10]
    date.fromisoformat(day)   # 形が違えば例外→メニューのエラー表示
    origs = [r["orig"] for r in _review_reports(name) if r["date"] == day]
    if not origs:
        line_reply(event["replyToken"], [{"type": "text", "text": "その日の報告は見つかりませんでした。"}])
        return
    d = date.fromisoformat(day)
    msgs = [{"type": "text", "text": f"📄 {d.month}/{d.day}の報告（送った文面のまま）\n\n{o}"[:4900]} for o in origs[:5]]
    line_reply(event["replyToken"], msgs)


def handle_new_menu(event: dict, closer: dict) -> bool:
    """新メニューのボタンと、困ったメモ・宣言登録の質問への返信を処理する。処理したらTrue。"""
    text = event["message"]["text"].strip()
    views = {FOLLOW_MENU_TEXT: lambda e, c: handle_followup_list(e, c), PAY_MENU_TEXT: lambda e, c: handle_payment_list(e, c), TALK_TEXT: handle_talk_share, SHARE_TEXT: handle_share, POST_CONTRACT_TEXT: handle_post_contract,
             TROUBLE_REVIEW_TEXT: handle_trouble_review, CLOSER_MT_TEXT: handle_review, SELF_REVIEW_TEXT: handle_review}
    if text.startswith(REVIEW_RAW_PREFIX):
        try:
            handle_review_raw(event, closer)
        except Exception as e:
            print(f"review raw error: {e}")
            line_reply(event["replyToken"], [{"type": "text", "text": "一時的に取得できませんでした。少し待ってからもう一度お試しください。"}])
        return True
    if text in views:
        try:
            views[text](event, closer)
        except Exception as e:
            print(f"menu handler error ({text}): {e}")
            line_reply(event["replyToken"], [{"type": "text", "text": "一時的に取得できませんでした。少し待ってからもう一度お試しください。"}])
        return True
    return (deferrable(handle_admin_answer)(event, closer) or handle_share_consent(event, closer) or handle_homework_check(event, closer) or handle_newyear(event, closer) or handle_apo_register(event, closer) or handle_deal_result(event, closer)
            or handle_trouble(event, closer) or handle_homework(event, closer) or handle_talk_phase(event, closer)
            or handle_build_done(event, closer) or handle_postcheck_button(event, closer) or handle_postcheck_date(event, closer)
            or handle_followup_button(event, closer) or handle_safie_button(event, closer) or handle_safie_comment(event, closer) or handle_hold_result(event, closer) or handle_payment_button(event, closer) or handle_payment_date(event, closer)
            or deferrable(handle_construction_digest)(event, closer) or handle_share_reply_confirm(event, closer) or deferrable(handle_group_register)(event, closer)
            or deferrable(handle_group_proposal)(event, closer))


# ---- アポ録音（30分以内の短い録音）の受付・ベスト録音ライブラリ・チケット（2026-11-18 今川さん指示） ----
# ・録音をそのまま送るだけで登録できる。30分以内の録音は「アポの録音」とみなして、
#   誰の録音か→お客様→場所→アポが取れたか→（取れたら）その後（キャンセル／商談につながった／まだ）→（商談なら）契約・保留・失注・まだ、を聞く。
# ・登録するとチケット1枚。「ベスト録音」で他の人の録音の一覧が出て、チケット1枚で解説つきで聞ける（自分の録音は無料）。
# ・データは deal_recordings に入れる（新しいテーブルは作らない）:
#     アポ録音の行: storage_path="apo/…"、status=apo_*、appointer=話した人、customer_name=〇〇邸、result=結果、
#                   notion_url=メタ情報のJSON（area・dur・analysis）
#     チケットの行: storage_path="ticket"、result="+1"または"-1"、customer_name=録音のid
APO_MAX_SECONDS = 30 * 60
APO_ASK_STATUSES = ["apo_ask_speaker", "apo_ask_speaker_other", "apo_ask_customer", "apo_ask_area", "apo_ask_get", "apo_ask_after", "apo_ask_deal"]
APO_ASK_IN = ",".join(APO_ASK_STATUSES)
APO_Q = "🎙"   # アポ録音の質問ボタンの先頭に付ける（ほかの質問のボタンと取り違えないため）
APO_ROLES = ("closer", "appointer", "admin")
TICKET_PATH = "ticket"
LIB_COMMANDS = ("ベスト録音", "ベスト録音を聞く", "録音ライブラリ")
TICKET_COMMANDS = ("チケット", "チケットの使い方", "🎫チケット")
APO_UPDATE_COMMAND = "アポ結果を更新"
TICKET_GUIDE = (
    "🎫 ベスト録音チケットの使い方\n"
    "① アポの録音（30分以内）を、このトークにそのまま送る\n"
    "② 質問にボタンで答えて登録する → チケットが1枚もらえる\n"
    "③「ベスト録音」と送ると、みんなの録音の一覧が出る\n"
    "④ 聞きたい録音の「🎧聞く」を押す → チケット1枚で、解説つきで聞ける\n"
    "\n"
    "・自分の録音は、何度でも無料で聞ける\n"
    "・同じ録音は、聞いてから1週間（7日）は、何度でも聞き直せて無料\n"
    "・持っているチケットは「チケット」と送ると見られる\n"
    "・お客様のお名前は表示されません。録音は社内だけで使って、外には出さないでください"
)


def _mp3_seconds(b: bytes):
    """MP3（Layer III）の長さを、先頭のフレームのビットレートから見積もる（Xingヘッダがあればそのフレーム数）。分からなければNone。"""
    n, i = len(b), 0
    if b[:3] == b"ID3" and n >= 10:
        i = 10 + ((b[6] & 0x7F) << 21 | (b[7] & 0x7F) << 14 | (b[8] & 0x7F) << 7 | (b[9] & 0x7F))
    while i + 4 < n:
        if b[i] == 0xFF and (b[i + 1] & 0xE0) == 0xE0:
            ver, layer, br_idx, sr_idx = (b[i + 1] >> 3) & 3, (b[i + 1] >> 1) & 3, (b[i + 2] >> 4) & 15, (b[i + 2] >> 2) & 3
            if ver != 1 and layer == 1 and br_idx not in (0, 15) and sr_idx != 3:
                break
        i += 1
    else:
        return None
    mpeg1 = ver == 3
    brs = ([0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320] if mpeg1
           else [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160])
    srs = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}[ver]
    sr = srs[sr_idx]
    spf = 1152 if mpeg1 else 576
    mono = ((b[i + 3] >> 6) & 3) == 3
    side = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
    tag = b[i + 4 + side:i + 4 + side + 8]
    if tag[:4] in (b"Xing", b"Info") and (tag[7] & 1):
        frames = int.from_bytes(b[i + 4 + side + 8:i + 4 + side + 12], "big")
        if frames:
            return frames * spf / sr
    # Xingヘッダが無い（可変ビットレートかもしれない）ので、フレームを順にたどって長さを数える
    total, j, guard = 0.0, i, 0
    while j + 4 < n and guard < 2_000_000:
        guard += 1
        if b[j] != 0xFF or (b[j + 1] & 0xE0) != 0xE0:
            j += 1
            continue
        v, l, bi, si = (b[j + 1] >> 3) & 3, (b[j + 1] >> 1) & 3, (b[j + 2] >> 4) & 15, (b[j + 2] >> 2) & 3
        if v != ver or l != 1 or bi in (0, 15) or si == 3:
            j += 1
            continue
        pad = (b[j + 2] >> 1) & 1
        flen = (144 if mpeg1 else 72) * brs[bi] * 1000 // srs[si] + pad
        if flen < 4:
            j += 1
            continue
        total += spf / srs[si]
        j += flen
    return total or None


def _mp4_seconds(b: bytes):
    k = b.find(b"mvhd")
    if k < 0 or k + 32 > len(b):
        return None
    p = k + 4
    if b[p] == 1:
        scale, dur = int.from_bytes(b[p + 20:p + 24], "big"), int.from_bytes(b[p + 24:p + 32], "big")
    else:
        scale, dur = int.from_bytes(b[p + 12:p + 16], "big"), int.from_bytes(b[p + 16:p + 20], "big")
    return dur / scale if scale else None


def _wav_seconds(b: bytes):
    import io
    import wave
    try:
        with wave.open(io.BytesIO(b)) as w:
            return w.getnframes() / w.getframerate()
    except Exception:
        return None


def estimate_audio_seconds(content: bytes, ext: str):
    """録音の長さ（秒）。形式から読めないときはNone。"""
    try:
        e = (ext or "").lower()
        if e == "mp3":
            return _mp3_seconds(content)
        if e in ("m4a", "mp4", "aac", "caf", "3gp"):
            return _mp4_seconds(content)
        if e == "wav":
            return _wav_seconds(content)
        return _mp3_seconds(content) or _mp4_seconds(content)
    except Exception as e:
        print(f"estimate_audio_seconds error: {e}")
        return None


def _meta(row: dict) -> dict:
    t = row.get("notion_url") or ""
    if t.startswith("{"):
        try:
            return json.loads(t)
        except Exception:
            return {}
    return {}


def _save_meta(row_id, meta: dict, **cols):
    sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"notion_url": json.dumps(meta, ensure_ascii=False), **cols})


def ticket_balance(line_user_id: str) -> int:
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{line_user_id}&storage_path=eq.{TICKET_PATH}&select=result&limit=1000") or []
    total = 0
    for r in rows:
        try:
            total += int(r.get("result") or 0)
        except ValueError:
            pass
    return total


def ticket_add(line_user_id: str, delta: int, ref) -> None:
    sb("POST", "deal_recordings", [{"line_user_id": line_user_id, "storage_path": TICKET_PATH, "status": "ticket",
                                    "result": f"{delta:+d}", "customer_name": str(ref)}])


LISTEN_DAYS = 7   # 1回聞くと、この日数のあいだは同じ録音を何度でも無料で聞ける。再生リンクの有効期間も同じ（2026-11-18 今川さん指示: 24時間→1週間）


def sb_storage_sign(bucket: str, path: str, expires: int = LISTEN_DAYS * 86400) -> str:
    url = f"{SUPABASE_URL}/storage/v1/object/sign/{bucket}/{path}"
    req = urllib.request.Request(url, data=json.dumps({"expiresIn": expires}).encode(), method="POST", headers={
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}", "apikey": SUPABASE_SERVICE_ROLE_KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        signed = json.loads(r.read())["signedURL"]
    return f"{SUPABASE_URL}/storage/v1{signed}"


def _apo_label(row: dict) -> str:
    try:
        t = datetime.fromisoformat((row.get("received_at") or "").replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=9)))
        return f"【アポ録音 {t.month}/{t.day} {t:%H:%M}】"
    except Exception:
        return "【アポ録音】"


def _apo_msg(row: dict, text: str, labels: list) -> list:
    labels = [*labels[:12], APO_Q + "やめる"]   # どの質問からでも、登録をやめられる
    return [{"type": "text", "text": f"{_apo_label(row)}\n{text}", "quickReply": quick_reply(labels)}]


def apo_question(row: dict, status: str | None = None, prefix: str = "") -> list:
    st = status or row["status"]
    me = None
    try:
        u = find_closer(row["line_user_id"])
        me = (u or {}).get("closer_name")
    except Exception:
        pass
    if st == "apo_ask_speaker":
        names = [b for b in appointer_buttons(me) if b not in (OTHER_APPOINTER_LABEL,)]
        labels = [APO_Q + b for b in names[:10]] + [APO_Q + OTHER_APPOINTER_LABEL]
        if (u or {}).get("role") == "closer":
            labels.append(APO_Q + "商談の録音です")
        return _apo_msg(row, prefix + "短い録音なので、アポの録音として登録します。\nQ1. 誰の録音ですか？（アポを取った人）", labels[:13])
    if st == "apo_ask_speaker_other":
        return _apo_msg(row, "名前（苗字）を送ってください。", [])
    if st == "apo_ask_customer":
        return _apo_msg(row, "Q2. お客様はどなたですか？苗字を送ってください（例：山田 → 山田邸）。分からなければ「不明」を押してください。", [APO_Q + "不明"])
    if st == "apo_ask_area":
        return _apo_msg(row, "Q3. どのあたりのお客様ですか？市区町村を送ってください（例：刈谷市）。分からなければスキップ。", [APO_Q + "スキップ"])
    if st == "apo_ask_get":
        return _apo_msg(row, "Q4. アポは取れましたか？", [APO_Q + "取れた", APO_Q + "取れなかった"])
    if st == "apo_ask_after":
        return _apo_msg(row, "Q5. その後どうなりましたか？（まだ分からないときは「まだ」。あとで結果を更新できます）",
                        [APO_Q + "商談につながった", APO_Q + "キャンセルになった", APO_Q + "まだ"])
    if st == "apo_ask_deal":
        return _apo_msg(row, "Q6. 商談の結果は？", [APO_Q + "契約", APO_Q + "保留", APO_Q + "失注", APO_Q + "商談結果はまだ"])
    return []


def start_apo_flow(event: dict, closer: dict, content: bytes, ext: str, seconds, extra_messages=None):
    message = event["message"]
    uid = event["source"]["userId"]
    now = datetime.now(timezone.utc)
    path = f"apo/{now:%Y}/{now:%Y-%m-%d}_{uid}_{message['id']}.{ext}"
    sb_storage_upload("deal-recordings", path, content, mimetypes.guess_type(f"x.{ext}")[0] or "application/octet-stream")
    busy = bool(sb("GET", f"deal_recordings?line_user_id=eq.{uid}&status=in.({APO_ASK_IN})&select=id&limit=1")) or latest_pending_recording(uid) is not None
    meta = {"dur": int(seconds) if seconds else None}
    row = {"line_user_id": uid, "storage_path": path, "status": "apo_queued" if busy else "apo_ask_speaker",
           "received_at": now.isoformat(), "notion_url": json.dumps(meta)}
    created = sb("POST", "deal_recordings", [row])
    row = created[0] if created else row
    mins = f"（約{max(1, round(seconds / 60))}分）" if seconds else ""
    if busy:
        line_reply(event["replyToken"], [*(extra_messages or []), {"type": "text", "text": f"アポ録音{mins}を受け取りました。いま確認中の録音の登録が終わったら、続けてお聞きします。"}])
        return
    line_reply(event["replyToken"], [*(extra_messages or []), *apo_question(row, prefix=f"録音{mins}を受け取りました。\n")])


def handle_audio_dispatch(event: dict, closer: dict, extra_messages=None):
    """録音が届いたとき: 30分以内ならアポ録音として登録、それより長ければ従来の商談録音の登録に回す。"""
    message = event["message"]
    content = line_get_content(message["id"])
    if message["type"] == "file":
        name = message.get("fileName", "recording.mp3")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "mp3"
    else:
        ext = "m4a"
    seconds = (message.get("duration") or 0) / 1000 if message["type"] == "audio" and message.get("duration") else estimate_audio_seconds(content, ext)
    if closer.get("role") in APO_ROLES and seconds is not None and seconds <= APO_MAX_SECONDS:
        return start_apo_flow(event, closer, content, ext, seconds, extra_messages)
    return handle_audio_message(event, closer, extra_messages=extra_messages, audio_bytes=content)


def _apo_finish(row: dict, closer: dict, reply_token: str, result: str):
    meta = _meta(row)
    sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "apo_done", "result": result})
    first = not sb("GET", f"deal_recordings?storage_path=eq.{TICKET_PATH}&customer_name=eq.{row['id']}&result=eq.%2B1&select=id&limit=1")
    if first:   # 結果の更新で何度も通っても、チケットは最初の登録の1回だけ
        ticket_add(row["line_user_id"], 1, row["id"])
    bal = ticket_balance(row["line_user_id"])
    area = f"（{meta['area']}）" if meta.get("area") else ""
    text = (f"登録しました。\n・話した人：{row.get('appointer') or '—'}\n・お客様：{row.get('customer_name') or '—'}{area}\n・結果：{result}\n\n"
            + (f"🎫 チケットを1枚受け取りました（いま{bal}枚）。\n" if first else f"🎫 いまのチケットは{bal}枚です。\n")
            + "「ベスト録音」と送ると、みんなの録音を聞けます（チケット1枚で1本）。使い方は「チケット」で確認できます。\n"
              "分析が終わったら、あなたにだけフィードバックを送ります。")
    msgs = [{"type": "text", "text": text, "quickReply": quick_reply(["ベスト録音", "チケット"])}]
    nxt = sb("GET", f"deal_recordings?line_user_id=eq.{row['line_user_id']}&status=eq.apo_queued&order=received_at.asc&limit=1&select=*")
    if nxt:
        sb("PATCH", f"deal_recordings?id=eq.{nxt[0]['id']}", {"status": "apo_ask_speaker"})
        msgs += apo_question(nxt[0], "apo_ask_speaker", prefix="続いてこの録音について確認します。\n")
    line_reply(reply_token, msgs[:5])


def handle_apo_text(event: dict, closer: dict) -> bool:
    """アポ録音の質問への返事、ベスト録音・チケットのコマンドを処理する。処理したらTrue。"""
    uid = event["source"]["userId"]
    reply = event["replyToken"]
    raw = (event["message"].get("text") or "").strip()
    t = raw[len(APO_Q):].strip() if raw.startswith(APO_Q) else raw
    if closer.get("role") not in APO_ROLES:
        return False
    # ---- コマンド ----
    if raw in TICKET_COMMANDS:
        bal = "無制限（管理者）" if closer.get("closer_name") == ADMIN_NAME else f"{ticket_balance(uid)}枚"
        line_reply(reply, [{"type": "text", "text": f"いまのチケット：{bal}\n\n{TICKET_GUIDE}".replace("\n", "\n"), "quickReply": quick_reply(["ベスト録音"])}])
        return True
    if raw in LIB_COMMANDS:
        library_list(reply, uid, closer)
        return True
    m = re.match(r"^[🎙🎧]?聞く\s*No\.?\s*(\d+)$", raw)
    if m:
        library_play(reply, uid, closer, int(m.group(1)))
        return True
    if raw == APO_UPDATE_COMMAND:
        rows = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&status=eq.apo_done&result=like.*%E7%B5%90%E6%9E%9C%E5%BE%85%E3%81%A1*&order=received_at.desc&limit=10&select=*") or []
        if not rows:
            line_reply(reply, [{"type": "text", "text": "結果待ちのアポ録音はありません。"}])
            return True
        lines = [f"No.{r['id']}　{r.get('customer_name') or '—'}　{r.get('result')}" for r in rows]
        line_reply(reply, [{"type": "text", "text": "結果を更新する録音を選んでください。\n" + "\n".join(lines),
                            "quickReply": quick_reply([f"{APO_Q}更新 No.{r['id']}" for r in rows[:13]])}])
        return True
    m = re.match(rf"^{APO_Q}更新\s*No\.?\s*(\d+)$", raw)
    if m:
        rows = sb("GET", f"deal_recordings?id=eq.{int(m.group(1))}&line_user_id=eq.{uid}&status=eq.apo_done&select=*") or []
        if not rows:
            line_reply(reply, [{"type": "text", "text": "その録音は見つかりませんでした。"}])
            return True
        st = "apo_ask_deal" if "商談" in (rows[0].get("result") or "") else "apo_ask_after"
        sb("PATCH", f"deal_recordings?id=eq.{rows[0]['id']}", {"status": st})
        line_reply(reply, apo_question(rows[0], st))
        return True
    # ---- 質問への返事 ----
    rows = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&status=in.({APO_ASK_IN})&order=received_at.asc&limit=1&select=*") or []
    if not rows or raw in MENU_TEXTS:
        return False
    row = rows[0]
    st = row["status"]
    meta = _meta(row)
    if raw == APO_Q + "やめる":
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "apo_cancelled"})
        line_reply(reply, [{"type": "text", "text": "アポ録音の登録をやめました（チケットは増えません）。もう一度登録するときは、録音をそのまま送ってください。"}])
        return True
    if latest_pending_recording(uid) is not None and not raw.startswith(APO_Q):
        return False   # 商談録音の質問に答えている途中の文章は、そちらに任せる
    if st in ("apo_ask_speaker", "apo_ask_speaker_other"):
        if t == "商談の録音です" and closer.get("role") == "closer":
            sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "awaiting_appointer"})
            line_reply(reply, [appointer_question_message({**row, "_sender": closer.get("closer_name")}, prefix="商談の録音として登録します。\n")])
            return True
        name, why = resolve_appointer(t, closer.get("closer_name"))
        if why == "other":
            sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "apo_ask_speaker_other"})
            line_reply(reply, apo_question(row, "apo_ask_speaker_other"))
            return True
        if not name:
            line_reply(reply, apo_question(row, "apo_ask_speaker", prefix="名前として受け取れませんでした。ボタンから選んでください。\n"))
            return True
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"appointer": name, "status": "apo_ask_customer"})
        line_reply(reply, apo_question(row, "apo_ask_customer"))
        return True
    if st == "apo_ask_customer":
        if t == "不明":
            cust = "不明"
        elif check_customer_answer(t):
            line_reply(reply, apo_question(row, "apo_ask_customer", prefix="お客様の苗字として受け取れませんでした。\n"))
            return True
        else:
            cust = to_customer_label(strip_polite(t))
        sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"customer_name": cust, "status": "apo_ask_area"})
        line_reply(reply, apo_question(row, "apo_ask_area"))
        return True
    if st == "apo_ask_area":
        if t != "スキップ" and 0 < len(t) <= 20:
            meta["area"] = t
        _save_meta(row["id"], meta, status="apo_ask_get")
        line_reply(reply, apo_question(row, "apo_ask_get"))
        return True
    if st == "apo_ask_get":
        if t.startswith("取れなかった"):
            _apo_finish(row, closer, reply, "アポ取得なし")
        elif t.startswith("取れた"):
            sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "apo_ask_after"})
            line_reply(reply, apo_question(row, "apo_ask_after"))
        else:
            line_reply(reply, apo_question(row, "apo_ask_get", prefix="ボタンから選んでください。\n"))
        return True
    if st == "apo_ask_after":
        if t.startswith("キャンセル"):
            _apo_finish(row, closer, reply, "アポ取得→キャンセル")
        elif t.startswith("商談につながった"):
            sb("PATCH", f"deal_recordings?id=eq.{row['id']}", {"status": "apo_ask_deal"})
            line_reply(reply, apo_question(row, "apo_ask_deal"))
        elif t.startswith("まだ"):
            _apo_finish(row, closer, reply, "アポ取得（結果待ち）")
        else:
            line_reply(reply, apo_question(row, "apo_ask_after", prefix="ボタンから選んでください。\n"))
        return True
    if st == "apo_ask_deal":
        if t in ("契約", "保留", "失注"):
            _apo_finish(row, closer, reply, f"アポ取得→商談→{t}")
        elif t.startswith("商談結果はまだ"):
            _apo_finish(row, closer, reply, "アポ取得→商談（結果待ち）")
        else:
            line_reply(reply, apo_question(row, "apo_ask_deal", prefix="ボタンから選んでください。\n"))
        return True
    return False


def _lib_line(r: dict) -> str:
    meta = _meta(r)
    an = meta.get("analysis") or {}
    d = ""
    try:
        d = datetime.fromisoformat((r.get("received_at") or "").replace("Z", "+00:00")).astimezone(timezone(timedelta(hours=9))).strftime("%-m/%-d")
    except Exception:
        pass
    scene = an.get("scene") or ""
    return f"No.{r['id']}　{r.get('appointer') or '—'}　{d}　{r.get('result') or ''}" + (f"　［{scene}］" if scene else "") + (f"\n　{an['summary'][:40]}" if an.get("summary") else "")


def library_list(reply_token: str, uid: str, closer: dict, limit: int = 6):
    rows = sb("GET", f"deal_recordings?status=eq.apo_done&line_user_id=neq.{uid}&order=received_at.desc&limit=40&select=*") or []
    rows = [r for r in rows if (r.get("appointer") or "") != "不明"][:limit]
    bal = "無制限" if closer.get("closer_name") == ADMIN_NAME else f"{ticket_balance(uid)}枚"
    own = sb("GET", f"deal_recordings?status=eq.apo_done&line_user_id=eq.{uid}&order=received_at.desc&limit=3&select=*") or []
    if not rows and not own:
        line_reply(reply_token, [{"type": "text", "text": "まだ録音がありません。アポの録音を送って、最初の1本になりましょう。", "quickReply": quick_reply(["チケット"])}])
        return
    body = f"🎧 ベスト録音（いまのチケット：{bal}）\n聞きたい録音を選ぶと、チケット1枚で聞けます。\n\n" + "\n".join(_lib_line(r) for r in rows)
    if own:
        body += "\n\n【自分の録音（無料）】\n" + "\n".join(_lib_line(r) for r in own)
    labels = [f"🎧聞く No.{r['id']}" for r in (rows + own)][:12] + ["チケット"]
    line_reply(reply_token, [{"type": "text", "text": body[:4900], "quickReply": quick_reply(labels[:13])}])


def library_play(reply_token: str, uid: str, closer: dict, rec_id: int):
    rows = sb("GET", f"deal_recordings?id=eq.{rec_id}&status=eq.apo_done&select=*") or []
    if not rows:
        line_reply(reply_token, [{"type": "text", "text": "その録音は見つかりませんでした。"}])
        return
    r = rows[0]
    free = r["line_user_id"] == uid or closer.get("closer_name") == ADMIN_NAME
    if not free:
        since = (datetime.now(timezone.utc) - timedelta(days=LISTEN_DAYS)).isoformat()
        spent = sb("GET", f"deal_recordings?line_user_id=eq.{uid}&storage_path=eq.{TICKET_PATH}&customer_name=eq.{rec_id}&result=eq.-1&received_at=gte.{urllib.parse.quote(since)}&select=id&limit=1")
        if not spent:
            if ticket_balance(uid) < 1:
                line_reply(reply_token, [{"type": "text", "text": "チケットがありません。\nアポの録音を1本送って登録すると、チケットが1枚もらえます。\n\n" + TICKET_GUIDE}])
                return
            ticket_add(uid, -1, rec_id)
    url = sb_storage_sign("deal-recordings", r["storage_path"], LISTEN_DAYS * 86400)
    an = _meta(r).get("analysis") or {}
    lines = [f"🎧 No.{r['id']}　{r.get('appointer') or '—'}さんのアポ録音", f"結果：{r.get('result') or '—'}"]
    if an.get("scene"):
        lines.append(f"場面：{an['scene']}")
    if an.get("summary"):
        lines += ["", "【解説】" + an["summary"]]
    if an.get("good"):
        lines += ["", "【真似したいところ】"] + [f"・{g}" for g in an["good"][:3]]
    if an.get("listen"):
        lines += ["", "【聞きどころ】"] + [f"・{x.get('t', '')} {x.get('note', '')}".strip() for x in an["listen"][:3]]
    if not an:
        lines += ["", "（解説は分析が終わると追記されます。先に録音だけ聞けます）"]
    lines += ["", f"▶ 録音（{LISTEN_DAYS}日間有効）", url]
    bal = "無制限" if closer.get("closer_name") == ADMIN_NAME else f"{ticket_balance(uid)}枚"
    lines += ["", f"いまのチケット：{bal}"]
    line_reply(reply_token, [{"type": "text", "text": "\n".join(lines)[:4900], "quickReply": quick_reply(["ベスト録音", "チケット"])}])


def handle_audio_message(event: dict, closer: dict, extra_messages=None, audio_bytes=None):
    message = event["message"]
    message_id = message["id"]
    line_user_id = event["source"]["userId"]
    reply_token = event["replyToken"]

    if message["type"] == "file":
        file_name = message.get("fileName", "recording.mp3")
        ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else "mp3"
    else:  # audio
        ext = "m4a"
    content_type = mimetypes.guess_type(f"x.{ext}")[0] or "application/octet-stream"

    audio_bytes = audio_bytes if audio_bytes is not None else line_get_content(message_id)
    now = datetime.now(timezone.utc)
    storage_path = f"{now:%Y}/{now:%Y-%m-%d}_{line_user_id}_{message_id}.{ext}"
    sb_storage_upload("deal-recordings", storage_path, audio_bytes, content_type)

    # 既に確認中（または確認待ちで順番待ち中）の録音があれば、今回の録音は
    # 「queued」として積んでおき、今は質問を出さない。1件ずつ確実に区別して
    # 聞けるようにするため、2件以上を並行して質問しない設計にしている
    # （先の録音が「分析する/しない」まで終わったらhandle_text_messageが
    # 自動的にこのqueuedの録音を次に出す）
    in_progress = latest_pending_recording(line_user_id) is not None
    already_queued = sb(
        "GET", f"deal_recordings?line_user_id=eq.{line_user_id}&status=eq.queued&select=id",
    ) or []
    new_row = {"received_at": now.isoformat()}
    label = recording_label(new_row)  # この時点ではお客様名未確定なので受信時刻ラベル
    if in_progress or already_queued:
        ordinal = 1 + len(already_queued) + 1  # 確認中の1件 + 既にqueued済みの件数 + 今回
        sb("POST", "deal_recordings", [{
            "line_user_id": line_user_id,
            "storage_path": storage_path,
            "status": "queued",
            "received_at": now.isoformat(),
        }])
        line_reply(reply_token, [*(extra_messages or []), {
            "type": "text",
            "text": f"【{label}】を受け取りました（{ordinal}件目として予約しました）。"
                    f"先の録音の確認が終わったら、続けてこちらについてお聞きします。",
        }])
        return

    sb("POST", "deal_recordings", [{
        "line_user_id": line_user_id,
        "storage_path": storage_path,
        "status": "awaiting_appointer",
        "received_at": now.isoformat(),
    }])

    line_reply(reply_token, [*(extra_messages or []),
                             appointer_question_message({**new_row, "_sender": closer.get("closer_name")},
                                                        prefix="録音を受け取りました。\n")])


def start_next_queued_recording(line_user_id: str) -> list:
    """現在の録音の確認が完了した直後に呼ぶ。次に待っている録音（queued）が
    あれば確認を開始し、追加で送るメッセージ（1件）を返す。無ければ空配列。"""
    nxt = oldest_queued_recording(line_user_id)
    if not nxt:
        return []
    sb("PATCH", f"deal_recordings?id=eq.{nxt['id']}", {"status": "awaiting_appointer"})
    return [appointer_question_message(nxt, prefix="続いてこの録音について確認します。\n")]


def handle_text_message(event: dict):
    line_user_id = event["source"]["userId"]
    reply_token = event["replyToken"]
    text = event["message"]["text"].strip()

    row = latest_pending_recording(line_user_id)
    if not row:
        return  # 対象の録音がない状態でのメッセージ（雑談等）は無視

    status = row["status"]
    row_id = row["id"]

    # ---- 「修正」コマンド：確定済みの項目（アポインター／お客様名／結果）を
    # あとから言い直したい場合、自由記入の内容からの推測ではなく、必ずこの
    # コマンド経由で修正先の項目を選んでもらう（確実にどの項目の訂正かを
    # 取り違えないようにするため。自由記入だけで判定すると誤爆の恐れがある） ----
    if text in CORRECTION_WORDS and not status.startswith("correcting"):
        filled_labels = [label for label, col in CORRECTABLE_FIELDS.items() if row.get(col)]
        if not filled_labels:  # まだ何も確定していない（アポインター回答前）。何も保存せず、質問をもう一度出す
            line_reply(reply_token, [{"type": "text", "text": labeled_text(row, "まだ何も入力されていないので、直すものはありません。")},
                                     appointer_question_message(row)])
            return
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"status": "correcting_choose_field"})
        line_reply(reply_token, [{
            "type": "text", "text": labeled_text(row, "どの項目を修正しますか？"),
            "quickReply": quick_reply(filled_labels),
        }])
        return

    if text in CORRECTION_WORDS and status.startswith("correcting") and status != "correcting_choose_field":
        filled_labels = [label for label, col in CORRECTABLE_FIELDS.items() if row.get(col)]
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"status": "correcting_choose_field"})
        line_reply(reply_token, [{"type": "text", "text": labeled_text(row, "どの項目を修正しますか？"),
                                  "quickReply": quick_reply(filled_labels)}])
        return

    if status == "correcting_choose_field":
        filled_labels = [label for label, col in CORRECTABLE_FIELDS.items() if row.get(col)]
        if text not in CORRECTABLE_FIELDS:
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "ボタンから選んでください。"),
                "quickReply": quick_reply(filled_labels),
            }])
            return
        field_to_status = {
            "アポインター": "correcting_appointer",
            "クローザー": "correcting_closer",
            "お客様名": "correcting_customer",
            "結果": "correcting_result",
        }
        next_status = field_to_status[text]
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"status": next_status})
        if next_status == "correcting_result":
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "新しい結果を選んでください。"),
                "quickReply": quick_reply(RESULT_OPTIONS),
            }])
        elif next_status == "correcting_closer":
            line_reply(reply_token, [{"type": "text", "text": labeled_text(row, "正しいクローザー（商談をした人）を選んでください。"),
                                      "quickReply": quick_reply(closer_buttons(sender_of(row)))}])
        elif next_status == "correcting_appointer":
            line_reply(reply_token, [{"type": "text", "text": labeled_text(row, "正しいアポインターを選んでください（下のボタンか、苗字を入力）。"),
                                      "quickReply": quick_reply(appointer_buttons(sender_of(row)))}])
        else:
            line_reply(reply_token, [{"type": "text", "text": labeled_text(row, "新しいお客様の苗字を入力してください（例: 杉浦）")}])
        return

    if status == "correcting_appointer":
        appointer_name, why = resolve_appointer(text, sender_of(row))
        if why:
            line_reply(reply_token, reject_message(row, "appointer", why, text))
            return
        updated_row = {**row, "appointer": appointer_name}
        new_status = resume_status(updated_row)
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"appointer": appointer_name, "status": new_status})
        line_reply(reply_token, [
            {"type": "text", "text": labeled_text(updated_row, f"アポインターを「{appointer_name}」に修正しました。")},
            *prompt_messages_for_status(new_status, updated_row),
        ])
        return

    if status == "correcting_closer":
        closer_name, why = resolve_closer(text, sender_of(row))
        if why:
            line_reply(reply_token, reject_message(row, "closer", why, text))
            return
        updated_row = {**row, "closer_name": closer_name}
        new_status = resume_status(updated_row)
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"closer_name": closer_name, "status": new_status})
        line_reply(reply_token, [
            {"type": "text", "text": labeled_text(updated_row, f"クローザーを「{closer_name}」に修正しました。")},
            *prompt_messages_for_status(new_status, updated_row),
        ])
        return

    if status == "correcting_customer":
        if check_customer_answer(text):
            line_reply(reply_token, reject_message(row, "customer", "sentence", text))
            return
        customer_name = to_customer_label(strip_polite(text) if not text.strip().endswith("様") else text)
        updated_row = {**row, "customer_name": customer_name}
        new_status = resume_status(updated_row)
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"customer_name": customer_name, "status": new_status})
        line_reply(reply_token, [
            {"type": "text", "text": labeled_text(updated_row, f"お客様名を「{customer_name}」に修正しました。")},
            *prompt_messages_for_status(new_status, updated_row),
        ])
        return

    if status == "correcting_result":
        if text not in RESULT_OPTIONS:
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "ボタンから選んでください。"),
                "quickReply": quick_reply(RESULT_OPTIONS),
            }])
            return
        updated_row = {**row, "result": text}
        new_status = resume_status(updated_row)
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"result": text, "status": new_status})
        line_reply(reply_token, [
            {"type": "text", "text": labeled_text(updated_row, f"結果を「{text}」に修正しました。")},
            *prompt_messages_for_status(new_status, updated_row),
        ])
        return

    # ---- 通常フロー（アポインター→お客様名→結果→分析する/しない）。
    # 各回答の直後に「〇〇: 回答内容 で承知しました」と必ずオウム返しで確認し、
    # どの録音についての質問・確認かを【】で必ず明示する
    # （本人が送った内容と記録された内容がズレていないか、複数録音が同時進行
    # していてもどちらの件かが、その場で分かるようにする） ----
    if status == "awaiting_appointer":
        # フルネーム（スペースあり/なし）で返信されても、既知のクローザー・
        # アポインター名簿から苗字を特定して保存する（一致しなければ元のテキストのまま）
        appointer_name, why = resolve_appointer(text, sender_of(row))
        if why:  # 文章・質問・お客様名などは保存せず、聞き直す
            line_reply(reply_token, reject_message(row, "appointer", why, text))
            return
        updated_row = {**row, "appointer": appointer_name}
        sb("PATCH", f"deal_recordings?id=eq.{row_id}",
           {"appointer": appointer_name, "status": "awaiting_closer"})
        line_reply(reply_token, [closer_question_message(
            updated_row, prefix=f"アポインター: {appointer_name} で承知しました。\n\n")])

    elif status == "awaiting_closer":
        closer_name, why = resolve_closer(text, sender_of(row))
        if why:
            line_reply(reply_token, reject_message(row, "closer", why, text))
            return
        updated_row = {**row, "closer_name": closer_name}
        sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"closer_name": closer_name, "status": "awaiting_customer"})
        selfappo = "（自己アポ：アポインターと同じ人）" if closer_name == row.get("appointer") else ""
        line_reply(reply_token, [{
            "type": "text",
            "text": labeled_text(updated_row,
                                  f"クローザー: {closer_name}{selfappo} で承知しました。\n\nお客様の苗字を入力してください（例: 杉浦。「邸」は付けなくてOK）"),
            "quickReply": quick_reply([FIX_LABEL]),
        }])

    elif status == "awaiting_customer":
        if check_customer_answer(text):  # 文章・質問などはお客様名として保存しない
            line_reply(reply_token, reject_message(row, "customer", "sentence", text))
            return
        customer_name = to_customer_label(strip_polite(text) if not text.strip().endswith("様") else text)
        updated_row = {**row, "customer_name": customer_name}
        sb("PATCH", f"deal_recordings?id=eq.{row_id}",
           {"customer_name": customer_name, "status": "awaiting_result"})
        line_reply(reply_token, [{
            "type": "text",
            "text": labeled_text(updated_row, f"お客様名: {customer_name} で承知しました。\n\n商談の結果は？"),
            "quickReply": quick_reply(with_fix(RESULT_OPTIONS)),
        }])

    elif status == "awaiting_result":
        if text not in RESULT_OPTIONS:
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "ボタンから選んでください。"),
                "quickReply": quick_reply(with_fix(RESULT_OPTIONS)),
            }])
            return
        sb("PATCH", f"deal_recordings?id=eq.{row_id}",
           {"result": text, "status": "awaiting_confirm"})
        line_reply(reply_token, [{
            "type": "text",
            "text": labeled_text(row, f"結果: {text} で承知しました。\n\nこの商談を分析しますか？"),
            "quickReply": quick_reply(with_fix(["分析する", "分析しない"])),
        }])

    elif status == "awaiting_confirm":
        if text == "分析する":
            sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"status": "ready"})
            line_reply(reply_token, [{
                "type": "text",
                "text": labeled_text(row, ANALYSIS_ACCEPTED_TEXT),
            }, *start_next_queued_recording(line_user_id)])
        elif text == "分析しない":
            sb("PATCH", f"deal_recordings?id=eq.{row_id}", {"status": "skipped"})
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "承知しました。分析対象外として記録しました。"),
            }, *start_next_queued_recording(line_user_id)])
        else:
            line_reply(reply_token, [{
                "type": "text", "text": labeled_text(row, "ボタンから選んでください。"),
                "quickReply": quick_reply(with_fix(["分析する", "分析しない"])),
            }])


# ---- 新メンバーの名前あいさつ登録（2026-11-02 今川さん指示）-------------------------------
# 新メンバーは「あいさつ＋名前」を送る → 苗字でKNOWN_*と照合して役割まで自動で確定 →
# 続けて「フルネーム」「読み」を聞いて、答えをそのまま名簿DB（Notion）に登録する。
# 返信は、全角/半角・スペース・「です」「と申します」等のブレがあっても読み取る。
KANJI_RE = re.compile(r"[\u4e00-\u9fff々〆ヶ]")
GREETING_RE = re.compile(r"^(こんにちは|こんばんは|おはようございます|はじめまして|初めまして|お疲れ様です|お疲れさまです|よろしくお願いします|宜しくお願いします|よろしくお願いいたします)[、,\s]*")
ROSTER_DATA_SOURCE_ID = "e6f639d2-7d83-488a-a699-276f591c4c1c"   # 👥 営業メンバー名簿DB


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").strip()


def clean_name(text: str) -> str:
    """あいさつ・「です」「と申します」などを取り除いて、名前だけにする。"""
    t = _nfkc(text)
    for _ in range(3):
        t = GREETING_RE.sub("", t)
    t = re.sub(r"[、,。.!！\s]*(よろしく.*|宜しく.*)$", "", t)
    t = re.sub(r"(と申します|といいます|と言います|です|でーす|っす)?[。.!！\s]*$", "", t)
    return t.strip(" 、,。")


def match_known_member(text: str):
    """文中の苗字（姓のみ・姓名・スペース有無）をKNOWN_CLOSERS/APPOINTERS/ADMINSと照合する。
    一致すれば (登録名, role)。「小林」の中の「林」のように、漢字の途中にある一致は無視する。"""
    t = _nfkc(text)
    variants = [(t, False), (re.sub(r"\s+", "", t), True)]
    best = None
    for role, d in (("closer", KNOWN_CLOSERS), ("appointer", KNOWN_APPOINTERS), ("admin", KNOWN_ADMINS), ("construction", KNOWN_CONSTRUCTION)):
        for key, canon in d.items():
            k = _nfkc(key)
            for body, nospace in variants:
                kk = re.sub(r"\s+", "", k) if nospace else k
                if not kk or (nospace and len(kk) < 2):
                    continue
                for m in re.finditer(re.escape(kk), body):
                    i, j = m.start(), m.end()
                    if i > 0 and KANJI_RE.match(body[i - 1]):
                        continue
                    if len(kk) == 1 and j < len(body) and KANJI_RE.match(body[j]):
                        continue
                    if best is None or len(kk) > best[0]:
                        best = (len(kk), canon, role)
    return (best[1], best[2]) if best else None


def parse_role(text: str):
    """役割の返事の表記ゆれ（「アポインターです」「アポ」「ｱﾎﾟ」「クロ」「管理」など）を読み取る。"""
    t = _nfkc(text).lower()
    if "兼" in t or re.search(r"クロ|くろ|closer", t):
        return "closer"
    if re.search(r"アポ|あぽ|appo", t):
        return "appointer"
    if re.search(r"管理|admin", t):
        return "admin"
    return None


def update_roster_profile(surname: str, fullname: str, reading: str) -> bool:
    """名簿DB（Notion）の該当行の名前・読みを、本人から聞いたとおりに書く。見つからなければFalse。"""
    try:
        res = notion_call("POST", f"data_sources/{ROSTER_DATA_SOURCE_ID}/query",
                          {"filter": {"property": "名前", "title": {"contains": surname}}, "page_size": 20}, NOTION_VERSION_V2)
        for row in res.get("results", []):
            title = "".join(t.get("plain_text", "") for t in (row["properties"].get("名前") or {}).get("title", []))
            if _nfkc(title).replace(" ", "").startswith(surname):
                props = {"名前": {"title": [{"text": {"content": fullname}}]}}
                if reading:
                    props["読み"] = {"rich_text": [{"text": {"content": reading}}]}
                notion_call("PATCH", f"pages/{row['id']}", {"properties": props}, NOTION_VERSION_V2)
                return True
    except Exception as e:  # noqa: BLE001
        print(f"update_roster_profile failed: {e}")
    return False


def start_profile_flow(line_user_id: str, surname: str) -> None:
    flow_start(line_user_id, "profile", "fullname", {"surname": surname})


def handle_profile_flow(event: dict, closer: dict) -> bool:
    """登録直後の「フルネーム→読み」の質問。答えはそのまま名簿DBに登録する。処理したらTrue。"""
    message = event.get("message", {})
    if message.get("type") != "text":
        return False
    uid = event["source"]["userId"]
    row = flow_active(uid, "profile")
    if not row:
        return False
    reply_token = event["replyToken"]
    surname = closer.get("closer_name") or ""
    if row.get("expired"):
        start_profile_flow(uid, surname)
        line_reply(reply_token, [{"type": "text", "text": f"時間が空いたので、もう一度お願いします。フルネームを教えてください（例：{surname} ○○）。"}])
        return True
    raw = message.get("text", "").strip()
    data = flow_data(row)
    if row.get("result") == "fullname":
        if surname not in _nfkc(raw).replace(" ", ""):
            line_reply(reply_token, [{"type": "text", "text": f"フルネームは苗字（{surname}）から入れて送ってください。例：{surname} ○○"}])
            return True
        data["fullname"] = raw
        flow_update(row, step="reading", data=data)
        line_reply(reply_token, [{"type": "text", "text": "ありがとうございます。読み方（ひらがな）も教えてください。分からなければ「なし」と送ってください。"}])
        return True
    reading = "" if re.fullmatch(r"(なし|ない|不明|わからない|分からない|-|ー)", _nfkc(raw)) else raw
    data["reading"] = reading
    ok = update_roster_profile(surname, data.get("fullname", surname), reading)
    # 名簿DBに書けなかった時も答えを残す（status=profile_unsynced）。あとから反映できるように
    flow_update(row, data=data, status="profile_done" if ok else "profile_unsynced")
    line_reply(reply_token, [{"type": "text", "text": f"{data.get('fullname', surname)}さん、ありがとうございます。登録が完了しました。"
                              + ("" if ok else "\n（名簿への反映は今川さんが確認します）")}])
    return True


def handle_registration(event: dict, closer: dict, is_first_contact: bool) -> bool:
    """closer_name・role が未確定の相手からのメッセージをあいさつ登録フローで処理する。
    処理した（＝これ以上event側で扱う必要がない）場合True、
    登録済みで通常フローに進んでよい場合Falseを返す。
    """
    reply_token = event["replyToken"]
    message = event.get("message", {})

    if closer.get("closer_name") is None:
        hit = match_known_member(message.get("text", "")) if message.get("type") == "text" else None
        if hit and hit[0] in AMBIGUOUS_SURNAMES and not re.search("|".join(AMBIGUOUS_SURNAMES[hit[0]]), _nfkc(message.get("text", ""))):
            # 同じ苗字の人が2人いる（例: 福本凌・福本豊樹）。苗字だけでは別人として登録してしまうので、フルネームを求める
            line_reply(reply_token, [{"type": "text", "text": f"ご連絡ありがとうございます。{hit[0]}さんは2名いらっしゃるため、"
                                      f"フルネームで送ってください（例：{hit[0]}{AMBIGUOUS_SURNAMES[hit[0]][-1]}です。よろしくお願いします）。"}])
        elif hit:   # あいさつ＋名前から、苗字で照合できた。役割まで確定して、続けてフルネームを聞く
            canon, role = hit
            sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"closer_name": canon, "role": role})
            if role == "closer":
                link_closer_richmenu(closer["line_user_id"])
            elif role == "admin":
                link_admin_richmenu(closer["line_user_id"])
            start_profile_flow(closer["line_user_id"], canon)
            line_reply(reply_token, [{"type": "text", "text": f"{canon}さん、ご連絡ありがとうございます。{ROLE_WELCOME_MESSAGES[role]}\n"
                                      f"あと2つだけ教えてください。まず、フルネームを教えてください（例：{canon} ○○）。"}])
        elif is_first_contact:
            line_reply(reply_token, [{
                "type": "text",
                "text": "はじめまして。ユメイク営業分析botです。担当者確認のため、あいさつと一緒にお名前を送ってください（例：野間です。よろしくお願いします）。",
            }])
        elif message.get("type") == "text" and message.get("text", "").strip():
            name = clean_name(message["text"]) or message["text"].strip()
            sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"closer_name": name})
            line_reply(reply_token, [{
                "type": "text",
                "text": f"{name}さんですね。クローザー（商談録音を送る）・アポインター（週次の実績だけ受け取る）・"
                        "管理者（週次のチーム全体の結果だけ受け取る）、どちらですか？",
                "quickReply": quick_reply(["クローザー", "アポインター", "管理者"]),
            }])
        else:
            line_reply(reply_token, [{"type": "text", "text": "お名前（苗字）をテキストで送ってください。"}])
        return True

    if closer.get("role") is None:
        text = message.get("text", "") if message.get("type") == "text" else ""
        role = parse_role(text)
        if role:
            sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"role": role})
            if role == "closer":
                link_closer_richmenu(closer["line_user_id"])
            elif role == "admin":
                link_admin_richmenu(closer["line_user_id"])
            line_reply(reply_token, [{"type": "text", "text": ROLE_WELCOME_MESSAGES[role]}])
        else:
            line_reply(reply_token, [{
                "type": "text", "text": "クローザー・アポインター・管理者、どちらですか？ボタンから選んでください。",
                "quickReply": quick_reply(["クローザー", "アポインター", "管理者"]),
            }])
        return True

    return False


def make_kpi_token(member_name: str) -> str:
    """kpi.py（単日KPIダッシュボード）用の署名付きトークンを発行する。
    署名鍵はDEAL_LINE_CHANNEL_SECRETを流用する（kpi.py側のコメント参照。
    クロスファイルimportを避けるため、同じHMACロジックをここにも複製している）。
    """
    exp = int(datetime.now(timezone.utc).timestamp()) + KPI_TOKEN_TTL_SECONDS
    sig = hmac.new(LINE_CHANNEL_SECRET.encode(), f"kpi:{member_name}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{urllib.parse.quote(member_name)}.{exp}.{sig}"


def handle_kpi_request(event: dict, closer: dict):
    """「KPIを見る」への応答。本人専用の署名付きURL（48時間有効）をReply APIで返す。
    ページ自体の描画・Notion照会はkpi.py側で行う（ここではリンクを発行するだけ）。
    """
    reply_token = event["replyToken"]
    member_name = closer.get("closer_name")
    if not member_name:
        line_reply(reply_token, [{"type": "text", "text": "お名前が未登録のため表示できません。"}])
        return
    token = make_kpi_token(member_name)
    url = f"{KPI_BASE_URL}/api/kpi?token={token}"
    line_reply(reply_token, [{
        "type": "text",
        "text": f"📊 {member_name}さんの今日のKPIはこちら（48時間有効なリンクです）\n{url}",
    }])


def handle_goal_request(event: dict, closer: dict):
    """リッチメニュー「今日の目標を見る」タップへの応答。
    Notion「📊 個人別KPI逆算データ（参照用）」の役割に応じた通知本文を、その場で
    Reply APIで返す（Push APIは使わない＝メッセージ配信数を消費しない）。
    """
    reply_token = event["replyToken"]
    member_name = closer.get("closer_name")
    now = datetime.now(JST)

    # 連打防止（LINEの再送・素早い連打対策）。last_goal_reply_atカラムが未追加の
    # 環境ではcloser.get()がNoneを返すだけで安全にスキップされる。
    last_at = closer.get("last_goal_reply_at")
    if last_at:
        try:
            if now - datetime.fromisoformat(last_at) < timedelta(seconds=5):
                return
        except ValueError:
            pass

    if not NOTION_TOKEN:
        line_reply(reply_token, [{
            "type": "text",
            "text": "目標配信の設定が完了していません（NOTION_TOKEN未設定）。今川さんに確認してください。",
        }])
        return

    today_iso = now.date().isoformat()

    # REPLY_COUNTS_TOWARD_QUOTA=true の場合のみ、1ユーザー1日1回に制限し
    # 2回目以降は直近の内容を再送する（既定はfalse。今のLINE仕様ではReply APIは
    # メッセージ配信数にカウントされないため、既定では毎回最新値を取り直す）。
    if REPLY_COUNTS_TOWARD_QUOTA and closer.get("last_goal_reply_date") == today_iso:
        cached = closer.get("last_goal_reply_text") or "本日分は送信済みです。"
        line_reply(reply_token, [{
            "type": "text",
            "text": f"{cached}\n（本日2回目以降のため、直近の内容を再送しています）",
        }])
        try:
            sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", {"last_goal_reply_at": now.isoformat()})
        except urllib.error.HTTPError:
            pass  # last_goal_reply_at列未追加の環境では無視する
        return

    try:
        page = notion_query_member(member_name)
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError) as e:
        print(f"handle_goal_request: notion_query_member failed: {e}")
        line_reply(reply_token, [{
            "type": "text",
            "text": "一時的にデータの取得に失敗しました。少し待ってからもう一度ボタンを押してください。",
        }])
        return
    if page is None:
        line_reply(reply_token, [{
            "type": "text",
            "text": f"「{member_name}」のKPIデータが見つかりませんでした。今川さんに確認してください。",
        }])
        return

    status = notion_rollup_status(page, "在籍状況(名簿参照)")
    if status and status != "稼働中":
        line_reply(reply_token, [{"type": "text", "text": "現在このアカウントへの配信対象外です。"}])
        return

    text = notion_formula_text(page, "通知本文（LINE配信用）")
    if not text:
        text = "本日分の目標データがまだ準備できていません。しばらくしてから再度お試しください。"

    # 「📉 営業部 実績DB」の直近実績行をまとめて取得し、⚔️営業ステータスと
    # 「前回共有した内容」の両方に使い回す（Notion APIの呼び出しを1回にまとめる）
    try:
        recent_rows = notion_query_recent_performance(member_name, today_iso)
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        recent_rows = []

    # 平日のみ：前回のLINE日報（/shoudannhoukoku等）の「備考」欄に書かれた共有事項・
    # 意識するポイントを、次にタップした時に再確認できるよう添える（ユーザー指示。
    # 「前日」固定ではなく、間が空いていても直近の報告内容をそのまま出す＝
    # 水曜にタップしたら日曜の内容が出る、等）
    remark_block = ""
    if now.weekday() < 5:
        remark = latest_remark_from_rows(recent_rows)
        if remark:
            remark_block = f"📝 前回共有した内容\n{remark}\n\n"

    # 平日のみ：📊進捗（契約はクーリングオフを「契約」に含めつつ「成約」で別出しする。
    # ユーザー指示）。「DB 商談分析＆アポ分析」から今月分を集計する
    progress_block = ""
    if now.weekday() < 5:
        role = closer.get("role") or ""
        role_prop = "クローザー" if role == "closer" else "アポインター"
        month_start_iso = now.replace(day=1).date().isoformat()
        try:
            month_deals = notion_query_month_deals(role_prop, member_name, month_start_iso)
        except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
            month_deals = []
        gross, net = count_contracts(month_deals)
        progress_block = build_progress_block(page, role, gross, net) + "\n\n"

    # メッセージの最上部に⚔️営業ステータス（ゲーム性、ユーザー指示）を置く
    status_block = build_status_block(page, recent_rows, closer.get("role") or "", now)
    text = status_block + "\n\n" + progress_block + remark_block + text

    line_reply(reply_token, [{"type": "text", "text": text}])

    update = {"last_goal_reply_at": now.isoformat()}
    if REPLY_COUNTS_TOWARD_QUOTA:
        update["last_goal_reply_date"] = today_iso
        update["last_goal_reply_text"] = text
    try:
        sb("PATCH", f"closer_line_users?id=eq.{closer['id']}", update)
    except urllib.error.HTTPError:
        pass  # last_goal_reply_*列未追加の環境では無視する（本文の返信自体は既に成功している）


def _analysis_blocks(page_id: str, until_detail_chars: int = 0, max_calls: int = 2):
    """Notionページ本文のブロックを (type, text) で返す。until_detail_chars>0 のときは詳細用に多めに読む。"""
    out, cur, calls = [], None, 0
    while calls < max_calls:
        path = f"blocks/{page_id}/children?page_size=100" + (f"&start_cursor={cur}" if cur else "")
        r = notion_call("GET", path)
        calls += 1
        for b in r.get("results", []):
            t = "".join(x.get("plain_text", "") for x in (b.get(b["type"]) or {}).get("rich_text", []))
            if b["type"] in ("bulleted_list_item", "numbered_list_item"):
                t = "・" + t
            out.append((b["type"], t))
        if not r.get("has_more"):
            break
        if until_detail_chars and sum(len(t) for _, t in out) > until_detail_chars:
            break
        cur = r.get("next_cursor")
    return out


def analysis_sections(blocks) -> tuple[str, str]:
    """ブロックから SUMMARY と DETAIL の本文を取り出す。見つからなければ ("", "")。"""
    texts = [t.strip() for _, t in blocks]
    marks = {"SUMMARY": "SUMMARY", "===SUMMARY===": "SUMMARY", "DETAIL": "DETAIL", "===DETAIL===": "DETAIL"}
    si = next((i for i, t in enumerate(texts) if marks.get(t) == "SUMMARY"), None)
    if si is None:
        return "", ""
    di = next((i for i in range(si + 1, len(texts)) if marks.get(texts[i]) == "DETAIL"), None)
    summary = "\n".join(t for t in texts[si + 1:di if di is not None else len(texts)] if t)
    detail = "\n".join(t for t in texts[di + 1:] if t) if di is not None else ""
    return summary.strip(), detail.strip()


def handle_analysis_request(event: dict, closer: dict):
    """リッチメニュー「直近の商談分析結果を見る」タップへの応答（クローザー専用）。
    Notion「DB 商談分析＆アポ分析」から自分の最新1件を検索し、Reply APIで返す。
    """
    reply_token = event["replyToken"]
    if closer.get("role") != "closer":
        # クローザー用メニューからしか出現しないボタンだが、念のためサーバー側でも守る
        line_reply(reply_token, [{"type": "text", "text": "この機能はクローザー限定です。"}])
        return

    if not NOTION_TOKEN:
        line_reply(reply_token, [{
            "type": "text",
            "text": "商談分析結果の照会設定が完了していません（NOTION_TOKEN未設定）。今川さんに確認してください。",
        }])
        return

    try:
        page = notion_query_latest_deal(closer.get("closer_name"))
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError) as e:
        print(f"handle_analysis_request: notion_query_latest_deal failed: {e}")
        line_reply(reply_token, [{
            "type": "text",
            "text": "一時的にデータの取得に失敗しました。少し待ってからもう一度ボタンを押してください。",
        }])
        return
    if page is None:
        line_reply(reply_token, [{"type": "text", "text": "まだ商談分析の記録が見つかりませんでした。"}])
        return

    customer = notion_title_text(page, "お客様名") or "（お客様名未設定）"
    result = notion_status_name(page, "結果") or "-"
    score = page.get("properties", {}).get("採点", {}).get("number")
    score_line = f"採点: {score}点" if score is not None else "採点: 未算出"
    text = f"📋 直近の商談分析結果\n\n{customer}（{result}）\n{score_line}\n\n{page.get('url', '')}"

    # サマリーを先に出し、［詳細を見る］で詳細を続ける。取れないときは従来の返信のまま
    try:
        summary, _ = analysis_sections(_analysis_blocks(page["id"]))
    except Exception as e:  # noqa: BLE001
        print(f"handle_analysis_request: summary fetch failed: {e}")
        summary = ""
    if summary:
        body = f"📋 {customer}（{result}）\n{score_line}\n\n{summary}"
        msg = {"type": "text", "text": body[:4800],
               "quickReply": {"items": [{"type": "action", "action": {
                   "type": "message", "label": ANALYSIS_DETAIL_TEXT, "text": ANALYSIS_DETAIL_TEXT}}]}}
        line_reply(reply_token, [msg])
        return

    line_reply(reply_token, [{"type": "text", "text": text}])


def handle_analysis_detail(event: dict, closer: dict):
    """［詳細を見る］: 直近の商談分析の詳細（DETAIL）を、1通4500字までに分けて返す（最大5通）。"""
    reply_token = event["replyToken"]
    if closer.get("role") != "closer" or not NOTION_TOKEN:
        line_reply(reply_token, [{"type": "text", "text": "詳細を表示できません。今川さんに確認してください。"}])
        return
    page = None
    try:
        page = notion_query_latest_deal(closer.get("closer_name"))
        detail = analysis_sections(_analysis_blocks(page["id"], until_detail_chars=22000, max_calls=10))[1] if page else ""
    except Exception as e:  # noqa: BLE001
        print(f"handle_analysis_detail failed: {e}")
        detail = ""
    if not detail:
        line_reply(reply_token, [{"type": "text", "text": "詳細が見つかりませんでした。" + (f"\n{page.get('url', '')}" if page else "")}])
        return
    chunks, cur = [], ""
    for line in detail.split("\n"):
        if len(cur) + len(line) + 1 > 4500:
            chunks.append(cur)
            cur = ""
        cur += line[:4500] + "\n"
    if cur.strip():
        chunks.append(cur)
    msgs = [{"type": "text", "text": c.strip()} for c in chunks[:5]]
    if len(chunks) > 5:
        msgs[-1]["text"] = msgs[-1]["text"][:4300] + f"\n\n…続きはNotionで: {page.get('url', '')}"
    line_reply(reply_token, msgs)


# ---- 管理者向け「全員の数字」（2026-11-02 今川さん指示）----------------------------------
# 自動送信はせず、管理者が見たい時にボタン（管理者専用リッチメニュー）を押すと返す。
# 日次／週次／月次／直近3ヶ月。数字は「📉 営業部 実績DB」から集計する（週は水曜始まり）。
TEAM_TEXT = "全員の数字"
TEAM_PERIODS = ["日次", "週次", "月次", "直近3ヶ月"]
ADMIN_RICHMENU_NAME = "営業分析BOT 管理者用"   # scripts/admin_richmenu.py が作る
BUDGET_DATA_SOURCE_ID = "b1809b1a-e82d-4032-ac86-a32d165d475d"   # 💰 予算と達成率


def is_admin(closer: dict) -> bool:
    return closer.get("role") == "admin" or closer.get("closer_name") == ADMIN_NAME


def link_admin_richmenu(line_user_id: str) -> None:
    """役割が管理者に確定したユーザーに、全員の数字ボタンの専用リッチメニューを個別リンクする。"""
    try:
        menus = json.loads(_line_request("https://api.line.me/v2/bot/richmenu/list", "GET")).get("richmenus", [])
        target = next((m for m in menus if m.get("name") == ADMIN_RICHMENU_NAME), None)
        if target:
            _line_request(f"https://api.line.me/v2/bot/user/{line_user_id}/richmenu/{target['richMenuId']}", "POST")
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        pass


def _query_all(data_source_id: str, flt: dict, max_pages: int = 10) -> list[dict]:
    rows, cursor = [], None
    for _ in range(max_pages):
        body = {"filter": flt, "page_size": 100}
        if cursor:
            body["start_cursor"] = cursor
        res = notion_call("POST", f"data_sources/{data_source_id}/query", body, NOTION_VERSION_V2)
        rows += res.get("results", [])
        if not res.get("has_more"):
            break
        cursor = res.get("next_cursor")
    return rows


def _perf_rows(start: date, end: date) -> list[dict]:
    return _query_all(PERFORMANCE_DATABASE_ID, {"and": [
        {"property": "実績日", "date": {"on_or_after": start.isoformat()}},
        {"property": "実績日", "date": {"on_or_before": end.isoformat()}},
    ]})


def _member_of(row: dict) -> str:
    sel = (row.get("properties", {}).get("メンバー") or {}).get("select")
    return sel.get("name") if sel else ""


def _aggregate(rows: list[dict]) -> dict:
    agg: dict = {}
    for r in rows:
        name = _member_of(r)
        if not name:
            continue
        a = agg.setdefault(name, {"visit": 0.0, "apo": 0.0, "contract": 0.0, "amount": 0.0, "cancel": 0.0})
        a["visit"] += row_number(r, "訪問数")
        a["apo"] += row_number(r, "アポ数")
        a["contract"] += row_number(r, "契約")
        a["amount"] += row_number(r, "契約金額（万円）")
        a["cancel"] += row_number(r, "キャンセル金額（万円）")
    return agg


def _net(a: dict) -> float:
    return a["amount"] - a["cancel"]


def _budgets(month: str) -> dict:
    try:
        rows = _query_all(BUDGET_DATA_SOURCE_ID, {"property": "年月（YYYY-MM）", "rich_text": {"equals": month}})
    except Exception as e:  # noqa: BLE001 - 予算が取れなくても数字は返す
        print(f"_budgets failed: {e}")
        return {}
    out = {}
    for r in rows:
        name = _member_of(r)
        v = (r.get("properties", {}).get("予算（万円）") or {}).get("number")
        if name and v:
            out[name] = v
    return out


def _team_lines(agg: dict, budgets: dict | None = None) -> list[str]:
    tot = {"visit": 0.0, "apo": 0.0, "contract": 0.0, "amount": 0.0, "cancel": 0.0}
    for a in agg.values():
        for k in tot:
            tot[k] += a[k]
    lines = [f"■全体 訪問{tot['visit']:.0f}・アポ{tot['apo']:.0f}・契約{tot['contract']:.0f}件・実質売上{_net(tot):.1f}万"]
    if budgets:
        b = sum(budgets.values())
        lines[0] += f"（予算{b:.0f}万・{_net(tot) / b * 100:.0f}%）" if b else ""
    for name, a in sorted(agg.items(), key=lambda kv: (-_net(kv[1]), -kv[1]["apo"], -kv[1]["visit"])):
        if not (a["visit"] or a["apo"] or a["contract"] or a["amount"]):
            continue
        line = f"・{name} 訪問{a['visit']:.0f}・アポ{a['apo']:.0f}・契約{a['contract']:.0f}・売上{_net(a):.1f}万"
        if budgets and budgets.get(name):
            line += f"（{_net(a) / budgets[name] * 100:.0f}%）"
        lines.append(line)
    return lines


def team_numbers_text(period: str) -> str:
    today = datetime.now(JST).date()
    if period == "日次":
        rows, day = _perf_rows(today, today), today
        if not rows:   # 日報は夜に上がるため、まだなら直近の昨日を見せる
            day = today - timedelta(days=1)
            rows = _perf_rows(day, day)
        head = f"📊 全員の数字｜日次（{day.month}/{day.day}）"
        agg = _aggregate(rows)
        return "\n".join([head] + (_team_lines(agg) if agg else ["まだ報告がありません。"]))
    if period == "週次":
        start = today - timedelta(days=(today.weekday() - 2) % 7)   # 水曜始まり
        agg = _aggregate(_perf_rows(start, today))
        head = f"📊 全員の数字｜週次（{start.month}/{start.day}〜{today.month}/{today.day}）"
        return "\n".join([head] + (_team_lines(agg) if agg else ["まだ報告がありません。"]))
    if period == "月次":
        start = today.replace(day=1)
        agg = _aggregate(_perf_rows(start, today))
        head = f"📊 全員の数字｜月次（{start.month}月・{today.month}/{today.day}まで）"
        return "\n".join([head] + (_team_lines(agg, _budgets(start.strftime("%Y-%m"))) if agg else ["まだ報告がありません。"]))
    # 直近3ヶ月（今月を含む3暦月）
    y, m = today.year, today.month - 2
    if m < 1:
        y, m = y - 1, m + 12
    start = date(y, m, 1)
    rows = _perf_rows(start, today)
    by_month: dict = {}
    for r in rows:
        d = row_date_iso(r)
        if d:
            by_month.setdefault(d[:7], []).append(r)
    lines = [f"📊 全員の数字｜直近3ヶ月（{start.month}月〜{today.month}月）", "【月ごとの全体】"]
    for ym in sorted(by_month):
        t = _aggregate(by_month[ym])
        tot_net = sum(_net(a) for a in t.values())
        lines.append(f"・{int(ym[5:])}月 訪問{sum(a['visit'] for a in t.values()):.0f}・アポ{sum(a['apo'] for a in t.values()):.0f}"
                     f"・契約{sum(a['contract'] for a in t.values()):.0f}件・実質売上{tot_net:.1f}万")
    lines.append("【3ヶ月の合計（個人別）】")
    lines += _team_lines(_aggregate(rows))[1:]
    return "\n".join(lines)


def handle_team_numbers(event: dict, closer: dict) -> None:
    reply_token = event["replyToken"]
    text = event["message"]["text"].strip()
    period = text[len(TEAM_TEXT):].strip()
    if period not in TEAM_PERIODS:
        line_reply(reply_token, [{"type": "text", "text": "どの期間の全員の数字を見ますか？",
                                  "quickReply": quick_reply([f"{TEAM_TEXT} {p}" for p in TEAM_PERIODS])}])
        return
    try:
        out = team_numbers_text(period)
    except Exception as e:  # noqa: BLE001
        print(f"handle_team_numbers failed: {e}")
        out = "数字を取得できませんでした。少し待ってもう一度お試しください。"
    line_reply(reply_token, [{"type": "text", "text": out[:4800],
                              "quickReply": quick_reply([f"{TEAM_TEXT} {p}" for p in TEAM_PERIODS])}])


GROUP_MESSAGE = "group_message"   # グループの発言（読むだけ。status: group_pending → group_digested）


def classify_report_group(text: str) -> str:
    """発言の中身から、アポ報告グループか商談報告グループかを判断する（確かなときだけ。迷うときは空）。"""
    t = re.sub(r"[\u200b\u202a-\u202e\ufe0f]", "", text or "")
    apo = bool(re.search(r"💧\s*\d", t)) or ("訪問数" in t and "アポ数" in t)
    shodan = ("入ります" in t and bool(re.search(r"\d{1,2}時", t))) or (
        "邸" in t and bool(re.search(r"\d{1,2}時", t)) and bool(re.search(r"契約|保留|CLO", t)) and "施工" not in t and "@nobu" not in t)
    if apo and not shodan:
        return "アポ報告"
    if shodan and not apo:
        return "商談報告"
    return ""


def auto_label_group(gid: str, text: str) -> None:
    """ラベルのないグループの発言が、アポ報告・商談報告のものと確かに分かれば、自動で登録して今川さんへ知らせる（今川さん指示 2026-11-22）。"""
    try:
        kind = classify_report_group(text)
        if not kind:
            return
        if sb("GET", f"deal_recordings?storage_path=eq.{GROUP_LABEL}&line_user_id=eq.{urllib.parse.quote(gid)}&select=id&limit=1"):
            return
        sb("POST", "deal_recordings", {"line_user_id": gid, "storage_path": GROUP_LABEL, "status": "active",
                                      "customer_name": json.dumps({"shop": kind}, ensure_ascii=False)})
        other = "商談報告" if kind == "アポ報告" else "アポ報告"
        adm = sb("GET", f"closer_line_users?closer_name=eq.{urllib.parse.quote(ADMIN_NAME)}&select=line_user_id") or []
        if adm and not in_quiet_hours():
            line_push(adm[0]["line_user_id"], [{"type": "text", "text": (
                f"グループ（…{gid[-4:]}）の発言の中身から、「{kind}」のグループと判断して登録しました。\n"
                f"違うときは、「グループ登録 {gid[-4:]} {other}」と送ってください。")}])
    except Exception as e:  # noqa: BLE001
        print(f"auto_label_group failed: {e}")


def record_group_message(event: dict) -> None:
    """施工案件グループなどの文字の発言を、夜のまとめ用に記録する。グループへは何も返さない。失敗しても無視する。
    ELP_CONSTRUCTION_GROUP_ID が設定されていれば、そのグループの発言だけ記録する（未設定なら全グループ）。"""
    try:
        if event.get("type") != "message" or (event.get("message") or {}).get("type") != "text":
            return
        src = event.get("source") or {}
        gid = src.get("groupId") or src.get("roomId") or ""
        want = os.environ.get("ELP_CONSTRUCTION_GROUP_ID", "").strip()
        if not gid or (want and gid != want):
            return
        uid = src.get("userId") or ""
        name = ""
        if uid and src.get("groupId"):
            try:
                name = json.loads(_line_request(f"https://api.line.me/v2/bot/group/{gid}/member/{uid}", "GET")).get("displayName", "")
            except Exception:  # noqa: BLE001
                name = ""
        data = {"group": gid, "name": name, "text": event["message"]["text"][:600], "ts": event.get("timestamp"),
                "mid": event["message"].get("id"), "qid": event["message"].get("quotedMessageId")}   # qid: 返信（引用）元の発言ID
        sb("POST", "deal_recordings", {"line_user_id": uid or gid, "storage_path": GROUP_MESSAGE, "status": "group_pending",
                                      "customer_name": json.dumps(data, ensure_ascii=False)})
        if re.search(r"💧|訪問数|入ります|CLO|保留|契約", event["message"]["text"]):   # 迷う発言は調べない（問い合わせを減らす）
            auto_label_group(gid, event["message"]["text"])
    except Exception as e:  # noqa: BLE001
        print(f"record_group_message failed: {e}")


def handle_event(event: dict):
    global _DEFER_TO
    _DEFER_TO = None
    if event.get("source", {}).get("type") in ("group", "room"):
        if event.get("type") == "unsend":   # 送信取り消し：集計に入れない
            try:
                mid = str((event.get("unsend") or {}).get("messageId") or "")
                if mid:
                    for r in sb("GET", f"deal_recordings?storage_path=eq.{GROUP_MESSAGE}&status=eq.group_pending&order=received_at.desc&limit=500&select=id,customer_name") or []:
                        if str(json.loads(r["customer_name"]).get("mid") or "") == mid:
                            sb("PATCH", f"deal_recordings?id=eq.{r['id']}", {"status": "group_unsent"})
            except Exception as e:  # noqa: BLE001
                print(f"unsend handling failed: {e}")
            return
        record_group_message(event)   # グループは読むだけ（記録して夜に今川さんへ知らせる）。返信・送信は一切しない
        return
    if event.get("type") != "message":
        return  # フォロー/アンフォロー等は今回は無視
    line_user_id = event.get("source", {}).get("userId")
    if not line_user_id:
        return  # グループ・複数人トークは対象外（1:1のみの運用）

    closer = find_closer(line_user_id)
    is_first_contact = closer is None
    if closer is None:
        closer = register_unknown_sender(line_user_id)
        # KNOWN_CLOSERS/KNOWN_APPOINTERSに一致していればここでcloser_name・roleが
        # 確定しているので、手動登録やあいさつフローを待たずにこのメッセージ自体
        # （録音も含む）をそのまま処理する

    # 自動一致登録（上記）の場合、あいさつフローを経由しないため本来の登録完了
    # メッセージが一度も送られない。無言のままだと本人・今川さんから見て「登録
    # できていない」ように見える（実際に田村さんで発生）ため、初回メッセージへの
    # 返信として登録完了メッセージを送る。
    welcome_messages = []
    if is_first_contact and closer.get("closer_name") and closer.get("role"):
        welcome_messages = [{"type": "text", "text": ROLE_WELCOME_MESSAGES[closer["role"]]}]

    if closer.get("role") == "accounting":   # 経理は、メニューの2ボタンだけ（ほかの配信・機能は使わない）
        handle_accounting(event, closer)
        return
    if handle_registration(event, closer, is_first_contact):
        return
    if handle_profile_flow(event, closer):
        return   # 登録直後のフルネーム・読みの質問
    if closer.get("role") == "construction":   # 施工担当は、夜のまとめを受け取るだけ（ほかの機能は使わない）
        if event.get("message", {}).get("type") == "text" and handle_share_reply(event, closer):   # 共有した新規依頼への「AZに振る案件」の返信
            return
        line_reply(event["replyToken"], welcome_messages or [{"type": "text", "text": "施工担当として登録済みです。毎晩、その日に更新された施工案件のまとめが、このトークに届きます。"}])
        return
    if welcome_messages and is_first_contact:
        # LINE表示名で自動一致した新しい人にも、続けてフルネーム・読みを聞く（名簿DBにそのまま登録する）
        start_profile_flow(line_user_id, closer["closer_name"])
        welcome_messages[0]["text"] += f"\nあと2つだけ教えてください。まず、フルネームを教えてください（例：{closer['closer_name']} ○○）。"

    message_type = event.get("message", {}).get("type")
    if message_type == "text":   # 旧ボタン（宿題…）の文言は新しい文言（宣言…）に読み替える（2026-11-05 呼び方変更）
        old_new = {HW_TRIGGER_OLD: HW_TRIGGER, HW_DONE_OLD: HW_DONE, HW_NOT_DONE_OLD: HW_NOT_DONE}
        t = (event["message"].get("text") or "").strip()
        if t in old_new:
            event["message"]["text"] = old_new[t]
    if message_type == "text" and event["message"]["text"].strip() in MENU_TEXTS:
        cancel_flows(line_user_id, keep=("homework",))   # メニューが押されたら、途中だった質問は閉じる（宣言は残す）
    if message_type in ("audio", "file"):
        handle_audio_dispatch(event, closer, extra_messages=welcome_messages)
    elif welcome_messages:
        line_reply(event["replyToken"], welcome_messages)
    elif message_type == "text" and handle_apo_text(event, closer):
        pass  # アポ録音の質問への返事・ベスト録音・チケット（2026-11-18）
    elif message_type == "text" and event["message"]["text"] == GOAL_BUTTON_TEXT:
        # 録音登録フローの途中（awaiting_customer等）でタップされた場合も、
        # 目標確認を優先する（handle_text_messageの状態遷移より先に判定する）
        handle_goal_request(event, closer)
    elif message_type == "text" and event["message"]["text"] == KPI_BUTTON_TEXT:
        handle_kpi_request(event, closer)
    elif message_type == "text" and event["message"]["text"] == ANALYSIS_BUTTON_TEXT:
        handle_analysis_request(event, closer)
    elif message_type == "text" and event["message"]["text"].strip() == ANALYSIS_DETAIL_TEXT:
        handle_analysis_detail(event, closer)
    elif message_type == "text" and event["message"]["text"].strip().startswith(TEAM_TEXT) and is_admin(closer):
        handle_team_numbers(event, closer)   # 管理者だけ（自動送信なし。見たい時だけ）
    elif message_type == "text" and event["message"]["text"] == STATUS_DEFINITION_TEXT:
        handle_status_definition_request(event, closer)
    elif message_type == "text" and event["message"]["text"].strip() == DECLARE_TEXT:
        handle_declaration(event, closer)
    elif message_type == "text" and event["message"]["text"].strip() == KPI_MONTH_TEXT:
        handle_kpi_month_request(event, closer)
    elif message_type == "text" and event["message"]["text"].strip() == AP_VIEW_TEXT:
        handle_ap_view(event, closer)
    elif message_type == "text" and handle_new_menu(event, closer):
        pass  # 新メニュー（困ったメモ・宣言の登録・うまくいったトーク・有力な共有・契約後の案件確認）。処理済み
    elif message_type == "text" and handle_target(event, closer):
        pass  # 今月のアポ目標の宣言（開始・数字）。処理済み
    elif message_type == "text" and handle_feedback(event, closer):
        pass  # 分析結果へのフィードバック（開始・本文）。処理済み
    elif (message_type == "text" and latest_pending_recording(line_user_id) is None
          and (re.search(r"宣言|宿題", event["message"]["text"])
               or (closer.get("pdca_pending_week") and re.search(r"[①②③④]|目標", event["message"]["text"])))
          and handle_homework_text(event, closer)):
        # 宣言・数字の目標を文面で送ってきた場合は、Geminiで読み取って足りない項目だけボタンで聞き、確認してから登録する
        # （2026-10-28 今川さん指示。ボタンが基本だが、文面の人も取りこぼさない）。宣言の話でなければ下の通常処理へ。
        # 商談録音の確認フロー中（お客様名・結果ボタン待ち等）は、その回答を横取りしないよう対象外にする
        pass
    elif message_type == "text":
        handle_text_message(event)


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        signature = self.headers.get("X-Line-Signature", "")

        if not verify_signature(body, signature):
            self.send_response(403)
            self.end_headers()
            return

        payload = json.loads(body)
        for event in payload.get("events", []):
            try:
                handle_event(event)
            except Exception as e:  # 1件の失敗で他のイベント処理を止めない
                print(f"event handling error: {e}")

        # LINEの再送ループを防ぐため、内部エラーがあっても200を返す
        self.send_response(200)
        self.end_headers()
