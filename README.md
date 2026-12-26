# RACE INSIGHT RI3 | 中央・地方競馬

中央競馬（JRA）・地方競馬（NAR）の個人向け予想・研究分析システム。自動収集した公式データを照合・正式保存し、予想・結果検証・学習へ活用する。GASを一切使わない。投票・予想販売は対象外。

## 現行の正本・仕様
- [共通管理Page・最新所有者指示](https://chatgpt.com/space/page_6b0ad882339c81919a2f5fca77c85bb5)
- [非公開正本・現行仕様タブ](https://docs.google.com/spreadsheets/d/1pOure7IU_kS9EL1wmg4yDQaJGBw40YBagO3yfsxpcq4/edit)
- [公開サイト](https://umeume6162-ui.github.io/jra-insight/)

旧システムの指示・実行経路を現役として使用しない。旧競馬データは原本・出典・時点を保全してRI3へ移行する。移行と新規取得を区別する。過去のコード・作業記録はGit履歴で参照可能。

## 現行運用方針（2026-12-26）

正本「現行仕様」A14以降の所有者最新指示を優先する。RI3構築100％が最優先。JRA・NARは担当レースと原本管理のみ区分し、予想・研究・評価モデル・検証・敗因分析・学習方法は共通とする。競走条件の差は共通方式内の条件変数として扱い、取得済みデータと研究成果を相互利用する。サイト追加開発・公開反映・サイトAPI操作は休止し、既存資産は保全する。以下の構成表は既存実装の参照であり、公開再開や旧運用の復活を指示しない。

## 既存実装の構成

| 経路 | 実装 | 稼働条件 |
| --- | --- | --- |
| JRA確定結果 | ri3/jra_intake.py, jra_source.py | ri3-jra.yml：08:23/16:23/18:23/20:23/22:23 JST、実保存は別途確認 |
| JRA発走前 | ri3/jra_prerace.py, jra_prerace_ledger.py, jra_card_discovery.py | ri3-jra-prerace.yml：木〜日13:43〜23:43 JST、2時間ごと、金・土10:43 JST追加。馬番未掲載は保留（未保存）、発走前専用validatorで単一writerの保存・再読 |
| NAR | ri3/nar/ | ri3-nar.yml：CSV検査・限定受入・読取監査。定時収集・発走前正式保存は未確立 |
| JRA過去結果の新規取得 | ri3/jra_intake.py backfill | 所有者main pushの明示 `RI3-JRA-Backfill:` 行に確認済み公式結果URLを1〜5件、または `date=YYYY-MM-DD` を1日指定（公式結果一覧に掲載中の日付のみ、1回最大12件）。過去日限定・同じwriter・再読・未収録のみ。未掲載日は明示URL方式に戻す。定時処理・旧移行とは別区分。 |
| JRA馬ID限定補完 | ri3/jra_intake.py backfill | 所有者main pushの `RI3-JRA-Horse-ID:` 行に既存正式結果URL1件を明示。同じwriterで公式全頭・馬番馬名・着順・既存IDを照合し、空欄IDのみ補完、元観測・元payloadハッシュの復元検証と独立再読を行う。 |
| 旧JRAデータ移行 | ri3/jra_legacy_migration.py, migration-requests.md | RI3内の明示的な単発移行のみ。未移行・保留の診断に必要 |
| 集計公開 | ri3/jra_public_status.py, public-status.json | ri3-jra-public-status.yml：JRA・NARの監査済み集計のみ（NAR発走前は見出しのみ確認し未確立を明示） |
| Pages | ri3/index.html, status.js, pages_gate.py | ri3-pages.yml：公開許可リスト3ファイルのみ |

正本4台帳：RI3_JRA_RESULTS、RI3_JRA_PRERACE、RI3_NAR_RESULTS、RI3_NAR_PRERACE。正式収集書込はActions/Pythonの単一経路、収集タスクと研究タスクの担当・権限は正本の最新仕様を参照する。既存競馬研究・マスター・旧原本は削除しない。

## 品質・研究・公開
- 公式原典、レースキー、馬番・馬名、重複、保存後再読を確認。欠損付加項目は保全して補完待ちとする。取消・除外・同着は公式表記を維持。
- 発走前観測と確定結果を分離。取得時点不明・発走後の値は事前予想の入力にしない。公式IDのない同名馬を自動結合しない。ばんえいは競走条件として区分し、評価方法は共通とする。
- 収集・照合・保存・品質・結合・研究・予想・結果検証・学習を分けて記録。総合評価、母数・反例・不確実性を保存。研究機能・定時の実保存・実配信は実績で受入判定し、CI合格や対象0件を成功と数えない。
- 公式サイトの利用条件とrobotsを遵守し、拒否を迂回しない。認証情報、非公開正本、生データは公開しない。NARの取得条件と制約は [NAR仕様](ri3/nar/README.md) を参照。
- 重要変更は作業ブランチ・PRで検証後に統合。原本保全・排他・復旧可能性・公開条件を維持。

## 履歴・復旧
旧運用の変更履歴はGit履歴を参照する。過去の予想研究記録は正本に保全する。NAR受領原本の再処理は台帳照合後の未収録キーに限る。
