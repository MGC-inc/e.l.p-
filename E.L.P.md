# E.L.P.md — 大元仕様書（エントリポイント）

> このリポジトリは **株式会社E.L.P（株式会社クリーンマン）の組織情報の単一情報源（Single Source of Truth）** です。
> 人・AI（Claude Code）の双方が、ここを起点に必要な情報へたどり着けるように設計されています。

## 1. E.L.P とは

- **正式名称**: 株式会社E.L.P
- **事業内容**: <!-- TODO: 事業内容を記載 -->
- **グループ会社**: 株式会社クリーンマン
- **拠点**: <!-- TODO -->
- **MGC inc. との関係**: AI受託開発・業務自動化パートナー

詳細は [事業内容.md](./事業内容.md) を参照。

## 2. ドキュメントマップ — どんな時に何を参照するか

| こういう時 | 参照するファイル |
|---|---|
| KPIの定義・現在値・Howへの落とし込みを知りたい | [KPI.md](./KPI.md) |
| 従業員が誰で、何を担当しているか知りたい | [従業員.md](./従業員.md) |
| イノベラ（電話録音）の要約・通知フローを知りたい | [イノベラ.md](./イノベラ.md) |
| 過去の打ち合わせ内容を踏まえたい | [議事録/](./議事録/) |
| 議事録の書き方・テンプレートを知りたい | [議事録/README.md](./議事録/README.md) |
| 過去の電話のやり取りを調べたい | [通話ログ/](./通話ログ/) |
| 商談録音の分析・営業PDCAの回し方を知りたい | [商談分析運用.md](./商談分析運用.md)（個別分析はNotion「DB 商談分析＆アポ分析」、週次レビューは [商談分析/](./商談分析/)） |
| 週次MT用PDF（代理店別配信・全社MT用）の集計・判定ロジックを知りたい | [tools/shuuji/README.md](./tools/shuuji/README.md)（商談分析運用.mdに全体設計、Notionエージェント版`/shuuji`は2026-09-29廃止） |
| 月次の粗利・報酬（PL）を作り直したい（管理者のみ） | [tools/pl/build_pl.py](./tools/pl/build_pl.py)（冒頭の説明を参照。料率は給与にあたるためリポジトリに置かず、`--rates`のJSONで渡す。出力は管理者だけが見られるNotionページに貼り、リポジトリには置かない） |
| 困ったメモの夜のまとめ・うまくいったトークの取り込み・LINEメニューを変えたい | [scripts/trouble_digest.py](./scripts/trouble_digest.py)（[workflow](./.github/workflows/trouble-digest.yml)）、[scripts/talk_share_sync.py](./scripts/talk_share_sync.py)、[scripts/deal_bot_richmenu.py](./scripts/deal_bot_richmenu.py)、管理者専用の「全員の数字」メニューは [scripts/admin_richmenu.py](./scripts/admin_richmenu.py)。仕様は [商談分析運用.md](./商談分析運用.md) の「LINEメニューと質問ボタン」 |
| 週次MTに「今川からのひとこと」を入れたい | `tools/shuuji/hitokoto/<配信する水曜の日付>.txt` を作る（1行目＝見出し、あとは空行区切りの段落）。MTスライドと配信PDFの最後に自動で入る。ファイルが無い週は何も出ない（例: [2026-11-04](./tools/shuuji/hitokoto/2026-11-04.txt)） |
| 週次MTスライドの「クローザー結果（自アポ・他アポ別）」ページ（契約・保留・失注の件数と契約率、前週・直近4週平均との比較、全体の傾向）を直したい | [tools/shuuji/closer_results.py](./tools/shuuji/closer_results.py)（`notion_to_csv.py`が作る`closer_deals.csv`から作る。`build_slides.py`が個人スライドの前に差し込む） |
| 週次MTのスライドに「今週の周知」を1ページ入れたい | `tools/shuuji/notice/<配信する水曜の日付>.json` を作る（クローザー向け・アポインター向け・全員向けに分けて1ページ。ファイルが無い週は何も出ない。例: [2026-11-18](./tools/shuuji/notice/2026-11-18.json)） |
| 週次MTのスライドに「アポ速報の時間帯（誰がどの時間帯に強いか）」を入れたい | `tools/shuuji/appo_hours/<配信する水曜の日付>.json` を作る（時間帯→メンバー→件数。ファイルが無い週は何も出ない。例: [2026-11-18](./tools/shuuji/appo_hours/2026-11-18.json)。時刻はLINE速報の送信時刻で、実際のアポ取得時刻ではない） |
| 週次MTの「先週のみんなの学び」を厳選して出したい | `tools/shuuji/learnings_pick/<配信する水曜の日付>.json` を作る（学び・共有ログDBの先週分から、コアな共有／今後の参考になる共有／当たり前だけど大切な共有に絞って書く。ファイルがある週はこれだけを出し、無い週は従来の一覧。例: [2026-11-18](./tools/shuuji/learnings_pick/2026-11-18.json)） |
| アポ録音の受付・ベスト録音ライブラリ・チケットの仕組みを知りたい／直したい | [商談分析運用.md](./商談分析運用.md) セクション「アポ録音」、Bot本体は `line-webhook/api/webhook.py` の `handle_audio_dispatch`・`handle_apo_text`、分析は [scripts/apo_recording_analyze.py](./scripts/apo_recording_analyze.py) |
| 月次MTのスライドを作りたい | [tools/shuuji/build_monthly_slides.py](./tools/shuuji/build_monthly_slides.py)（`scripts/monthly_plan.py --out` の計画JSONから作る。MT前日は `--lock` で確定済みの予算・目標を固定して実績だけ最新にする） |
| 月次MT用の個人計画（翌月の個人予算の配分・先月×110%の目標・どこをどれだけ改善すれば何万円増えるか）を出したい | [scripts/monthly_plan.py](./scripts/monthly_plan.py)（冒頭の説明を参照。予算表への書き込みは `--write-budget` で今川さんの確認後だけ） |
| 契約後の確認連絡（お客様への電話）の催促・ボタン更新を変えたい | [scripts/post_contract_check.py](./scripts/post_contract_check.py)（毎週水曜の催促カード）。ボタンの返事は line-webhook/api/webhook.py の handle_postcheck_button / handle_postcheck_date が受けて、商談案件一覧の「契約後確認」「契約後確認日」「工事予定日」「結果」を更新。仕様は [商談分析運用.md](./商談分析運用.md) の「契約後の確認連絡」 |
| 施工案件の更新まとめ（夜に今川さん確認→施工担当へ）を変えたい | [scripts/construction_digest.py](./scripts/construction_digest.py)（承認の受付は line-webhook/api/webhook.py の handle_construction_digest。施工担当の登録は `scripts/add_closer.py --role construction`）。仕様は [商談分析運用.md](./商談分析運用.md) の「契約後の確認連絡」 |
| 商談報告グループの結果をNotion商談案件一覧へ自動反映したい（22時のまとめ） | [scripts/deal_reflect.py](./scripts/deal_reflect.py)（`scripts/report_digest.py --apply` から呼ばれる。金額の上書きはせず、不一致・結果不明は要確認として今川さんに通知） |
| 契約・保留案件のアフターフォロー確認（毎朝）／入金確認（リッチメニュー）を変えたい | [scripts/followup_check.py](./scripts/followup_check.py)（朝の配信。ボタンの受付・入金確認の表示は line-webhook/api/webhook.py の「アフターフォロー確認・入金確認」の節。メニューは scripts/deal_bot_richmenu.py）。Notionの商談案件一覧に 保留フォロー連絡日・サービス品手配連絡日・入金連絡・入金予定日（お客様連絡）・入金連絡の記録日 の列がある |
| Safie（ウェアラブルカメラ）の担当日の自動割り当て・告知・使用確認を変えたい | [scripts/safie_assign.py](./scripts/safie_assign.py)（関東稼働のアポインターは `KANTO_APPOINTERS`。ボタンの受付は line-webhook/api/webhook.py の handle_safie_button。朝のカードへの一文は scripts/daily_mission.py の safie_today） |
| 施工案件の「浮き・足りない」（AZ未共有・浄水器/バブル未発送など）を確認したい | [scripts/construction_watch.py](./scripts/construction_watch.py)（毎晩19:47 JSTに今川さんだけへ。0件なら何も送らない） |
| 今川さん宛ての質問・確認を0:00にまとめて送りたい／深夜に答えた返信を朝6:00以降に返したい | [scripts/quiet_hours.py](./scripts/quiet_hours.py)（送信してよい時間帯の判定）＋ [scripts/flush_deferred.py](./scripts/flush_deferred.py)（保留した返信を朝に送る。毎朝6:07 JSTのRoutine） |
| 録音が見つからなかった保留転換の案件を、録音が届いたあとに分析し直したい | [scripts/hold_transition_retry.py](./scripts/hold_transition_retry.py)（録音待ちの登録と、毎日の再確認。保留転換検知Routineから呼ぶ） |
| 施工担当にbot登録してもらう説明文を見たい | [マニュアル/施工担当_bot登録のご案内.md](./マニュアル/施工担当_bot登録のご案内.md)（下書き。今川さんが確認して送る） |
| 録音が商談報告のお客様と合っているかの確認を変えたい | [scripts/report_match_check.py](./scripts/report_match_check.py)（手順はスキル 商談録音分析の3.5）。仕様は [商談分析運用.md](./商談分析運用.md) の「録音と商談報告の照合」 |
| 宣言の実行日のLINE（前日夕方のリマインド・実行日の夜の「できましたか？」）を変えたい | [scripts/homework_reminder.py](./scripts/homework_reminder.py)（宣言＝改善のためのアクションプラン。返事は line-webhook/api/webhook.py の handle_homework_check が📝週次PDCAの「実行チェック」に記録） |
| モデルを使わない定期処理（KPI反映・宿題リマインド・契約後の催促・施工の見落とし等）の時刻や中身を変えたい | [.github/workflows/routines.yml](./.github/workflows/routines.yml)（冒頭に時刻とスクリプトの一覧）。Geminiを使う処理・Notion MCPが必要な検知はClaudeのRoutineに残す |
| 毎朝の「今日の任された数字」カード（稼働日にLINEで各メンバーへ送る）を変えたい・確認したい | [scripts/daily_mission.py](./scripts/daily_mission.py)（冒頭の説明を参照）と [.github/workflows/daily-mission.yml](./.github/workflows/daily-mission.yml)。設計の考え方は [商談分析運用.md](./商談分析運用.md) の「毎朝の任された数字カード」 |
| 資料PDFを登録済み全員へLINEで一斉配信したい（Supabase weekly-pdcaに上げた公開URLを渡す） | [scripts/broadcast_pdf.py](./scripts/broadcast_pdf.py) |
| LINE報告とNotionの食い違いの自動点検（毎晩22時の処理の最後に自動実行。例外は tools/shuuji/audit_ignore.txt） | [scripts/report_audit.py](./scripts/report_audit.py)（実績DBの結果列の同期は [scripts/perf_from_deals.py](./scripts/perf_from_deals.py) `--overwrite`。呼び出しは [scripts/report_digest.py](./scripts/report_digest.py) の post_apply） |
| 誰が何時台にアポを取っているか（個人×時間帯のヒートマップ） | [scripts/apo_hour_heatmap.py](./scripts/apo_hour_heatmap.py) |
| 再訪予定・ハウクリだけ後日になった案件の日付の後追い（商談DBの「再訪予定日」「ハウクリ実施日」「後追い履歴」） | [scripts/revisit_backfill.py](./scripts/revisit_backfill.py) ＋ deal_reflect.py の revisit_props |
| 全代理店の比較表（クローザー側・アポインター側、ピタサチは催事アポ除外。`--write` で `商談分析/代理店比較/` に保存） | [scripts/agency_compare.py](./scripts/agency_compare.py) |
| TRYGROUP予実管理資料（過去実績・スキル・シミュレーション・1〜4月プラン・予算の全社比。打合せ用PDF） | [tools/shuuji/build_try_deck.py](./tools/shuuji/build_try_deck.py) |
| 上記TRY資料の編集できるPPTX版（グラフ・表・文字がPowerPointで編集可能） | [tools/shuuji/build_try_pptx.py](./tools/shuuji/build_try_pptx.py) |
| 契約・工事まわりの食い違い点検（商談DB×施工案件一覧。毎晩の処理に組み込み済み。前回と変わったときだけ今川さんへ） | [scripts/construction_audit.py](./scripts/construction_audit.py) |
| 施工グループ（G.L・AZ）のLINEとNotion施工案件一覧のズレを毎日点検し、今川さんへ報告（夜の処理から自動実行） | [scripts/construction_line_audit.py](./scripts/construction_line_audit.py) |
| 経理（臼井さん）への連絡：平日朝の完工連絡・クーリングオフ/審査落ち連絡・工事予定案件一覧／経理専用メニュー | [scripts/accounting_notify.py](./scripts/accounting_notify.py)・[scripts/accounting_richmenu.py](./scripts/accounting_richmenu.py) |
| 新しいリッチメニュー（アポ登録／アポ案件編集／商談案件編集）を今川さんだけで試したい・元に戻したい | [scripts/new_menu_test.py](./scripts/new_menu_test.py)（元に戻すのは scripts/admin_richmenu.py） |
| 文面（テキストファイル）を営業メンバー全員にLINEで一斉配信したい（年末の「休み中のひとこと」・元日の挨拶＋新年の抱負ボタン。`--to-admin`でテスト） | [scripts/broadcast_text.py](./scripts/broadcast_text.py)・[tools/shuuji/holiday/](./tools/shuuji/holiday/) |
| 画像（PNG）をLINEの画像メッセージで一斉配信（Supabase公開バケットにアップロード） | [scripts/broadcast_images.py](./scripts/broadcast_images.py) |
| 文面（テキストファイル）をLINEで1通送りたい（まず今川さんだけにテスト、確認後に --to 名前 --confirm で本番） | [scripts/send_text.py](./scripts/send_text.py) |
| 代理店中心の週次MT資料（期間指定。全社→代理店ごとに数字・評価・個人評価・予実とラスト1週の必要数）を作りたい（配信はしない） | [tools/shuuji/build_agency_deck.py](./tools/shuuji/build_agency_deck.py)（`python tools/shuuji/build_agency_deck.py 開始日 終了日 出力.pdf --month-end 月末`） |
| 個人スキルチャート（PDF）から各担当の課題・見込み・アクションプランを作り、朝のカードの3枚目に出したい | [scripts/skill_plan.py](./scripts/skill_plan.py)（入力 tools/shuuji/skill_plan/cards_日付.json → plan_日付.json）。表示は [scripts/daily_mission.py](./scripts/daily_mission.py) の skill_plan_bubble |
| 顧客が誰で、どんな取引状況か知りたい | [顧客一覧.md](./顧客一覧.md) |
| 未完了タスクを横断で確認したい | [タスク.md](./タスク.md) |
| 業務の標準手順・品質基準を知りたい | [マニュアル/](./マニュアル/) |
| 週次MTの進め方（スライドの見方・宣言の評価基準・木金の動き方）を知りたい | [マニュアル/週次MT.md](./マニュアル/週次MT.md) |
| 宣言の登録で出す「今週のアクションプラン例」（課題別の例・下書き）を知りたい | [マニュアル/宣言アクションプラン例.md](./マニュアル/宣言アクションプラン例.md) |
| 代理店リーダーが集まるリーダー会議の進め方を知りたい | [マニュアル/リーダー会議.md](./マニュアル/リーダー会議.md) |
| 使用しているAPI・外部サービスを知りたい | [API一覧.md](./API一覧.md) |
| 事業の全体像・サービス内容を知りたい | [事業内容.md](./事業内容.md) |
| GitHub×DB×アプリの全体設計を知りたい | [運用設計.md](./運用設計.md) |
| 週次MTGで個人ゴールの進捗図解を作る運用を知りたい | [ゴールマップ運用.md](./ゴールマップ運用.md) ＋ [tools/goalmap/](./tools/goalmap/) |
| Notion AIでゴールマップDBを再現するプロンプトが欲しい | [tools/goalmap/notion_setup_prompt.md](./tools/goalmap/notion_setup_prompt.md) |
| 会社→組織→チーム→個人と地図のようにズームして辿る組織全体のゴールマップを見たい | [tools/roadmap/README.md](./tools/roadmap/README.md) |
| ゴールマップ開発を新規セッションで引き継ぎたい | [引き継ぎ_組織ゴールマップ.md](./引き継ぎ_組織ゴールマップ.md) |
| 営業メンバー育成の「鯉→龍」9段階ロードマップ運用を知りたい | [育成ロードマップ_鯉龍.md](./育成ロードマップ_鯉龍.md)（正はNotion「🐉 育成ロードマップ運用（鯉→龍）｜基準書」） |
| Claude Codeからシステムを操作する手順を知りたい | [Claude操作マニュアル.md](./Claude操作マニュアル.md) |

## 3. システム構成（ホワイトボード設計の写し）

```
 LINE ──┐
 Slack ─┤
        ▼
  Claude Code ◄────► GitHub（このリポジトリ＝単一情報源）
                        ▲  ▲  ▲
                google ─┘  │  └─ タスク管理
                       イノベラ
```

- **GitHub（このリポジトリ）**: E.L.P事業内容・KPI・従業員情報・MTG議事録などの単一情報源
- **Claude Code**: 自然言語の指示でこのリポジトリを読み書きする
  - 例:「KPIをもとに〇〇さんのHowを詰めたい」→ `KPI.md` + `従業員.md` を参照
  - 例:「〇〇とのMTG議事録を踏まえて△△して」→ `議事録/` を参照
- **イノベラ**: 電話録音 → 要約 → LINEで担当者へ通知（フローは [イノベラ.md](./イノベラ.md)）

## 4. 運用ルール

1. **情報はこのリポジトリに集約する** — チャットやローカルメモに散らさない
2. **1ファイル1テーマ** — 肥大化したら分割する（例: `KPI.md` → `KPI/2026.md`）
3. **更新は都度コミット** — `docs(KPI): 6月目標を更新` のように Conventional Commits 形式
4. **APIキー・パスワード等のシークレットは絶対にコミットしない** — 保管場所の参照のみ `API一覧.md` に記載
5. **議事録は命名規則に従う** — `議事録/YYYY/YYYY-MM-DD_相手_テーマ.md`
