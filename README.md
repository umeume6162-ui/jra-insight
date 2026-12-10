# jra-insight
JRA競馬データ収集・AI研究システム

[競馬の予想前データ](https://umeume6162-ui.github.io/keirin-insight/jra-coverage.html)で保存済み検査の公開集計を確認できます。

## 現行仕様

データ取得・正式保存・重要変更のPR運用は、Googleスプレッドシート正本の「現行仕様」タブを参照してください。

[HORSE RACING INSIGHT 正本](https://docs.google.com/spreadsheets/d/1pOure7IU_kS9EL1wmg4yDQaJGBw40YBagO3yfsxpcq4/edit)

## 取得安定化

2026-12-06: PR #16（main 61608d8、統合後CI #101合格）で、公式結果ページの一時的なHTTP 500/502/503/504・タイムアウト・途中切断に最大3試行（2秒、4秒間隔）を実装。robots確認失敗、403/429、リダイレクト、Retry-After指定は停止し、取得制限を回避しない。回帰テストは既存自己検査に含む。実原典取得・正式保存・再読および定期運用の成功は別途検証する。対象はJRA中央競馬のみ。地方競馬の独立収集は対象外。
