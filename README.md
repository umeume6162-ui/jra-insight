# RACE INSIGHT | 中央・地方競馬

中央競馬（JRA）と地方競馬（NAR）専用の個人研究システムです。旧競技のリポジトリ・台帳・公開フィードには依存しません。

- 新サイト予定先： https://umeume6162-ui.github.io/jra-insight/ （公開受入前。2026-12-16 21:05 JST の deploy は `configure-pages` の HTTP 404 で失敗、test は成功）
- 公開候補は `ri3/` の許可リスト内のみ。正式保存、保存後再読、実公開は別々に判定します。
- 旧競馬データは非公開原本で照合・移行し、確認済み件数以外は公開しません。発走前データと確定結果を分離し、取得時点不明の値を予想入力にしません。
- GAS への新規依存は作らず、GitHub Actions＋Pythonを優先します。

## 現行仕様

データ取得・正式保存・重要変更のPR運用は、Googleスプレッドシート正本の「現行仕様」タブを参照してください。

[HORSE RACING INSIGHT 正本](https://docs.google.com/spreadsheets/d/1pOure7IU_kS9EL1wmg4yDQaJGBw40YBagO3yfsxpcq4/edit)

## 取得安定化

2026-12-06: PR #16（main 61608d8、統合後CI #101合格）で、公式結果ページの一時的なHTTP 500/502/503/504・タイムアウト・途中切断に最大3試行（2秒、4秒間隔）を実装。robots確認失敗、403/429、リダイレクト、Retry-After指定は停止し、取得制限を回避しない。回帰テストは既存自己検査に含む。実原典取得・正式保存・再読および定期運用の成功は別途検証する。この履歴で述べる公式取得経路の対象はJRA中央競馬のみ。RI3ではNARの取得・保存を独立経路で検証します。

## P0移行：定時実行の段階別診断（2026-12-13）
既存runner時刻診断に加え、定時Python起動・仕様読取開始/完了・台帳読取開始/完了・書込条件判定時刻を `scheduled_stage_timing` として既存Actionsログに記録する。JST観測時刻と同日19:17との差、Python開始からの単調時計経過msを分離する。runner時刻との差はセットアップ等を含む観測間隔であり、GitHubが意図した予定実行・待機原因を証明しない。観測は権限判定に使用せず、19:17〜19:29 JST、現行仕様の有効許可行、時間外原典取得なし、既存書込直前再検査を維持する。合成検査で境界時刻・単位・不正段階を確認し、実定時ログによる受入は別途実施する。新規タスク、原典取得、台帳書込、GAS停止なし。正式仕様B12にPR #50の診断条件を同期済み。

## P0移行：公式取得障害の分類（2026-12-13）
12/12 main run48968640278/job150614129176 の失敗はJRA PC版robots.txt HTTP403と実ログで確認。既存のrobots不許可・HTTP403/429・リダイレクト時の取得停止、限定的な一時障害再試行、時間外取得禁止は維持する。通信断/TLS等のRequestExceptionは追加再試行せずSourceRetrievalErrorに統一し、robots UTF-8復号不能・結果ページUTF-8/CP932双方復号不能も同様に停止する。例外詳細・資格情報をログへ追加しない。結果復号失敗時は短時間のrobotsキャッシュを破棄する。既存self-testに6種の合成障害、アクセス回数、代替アクセスなし、キャッシュ破棄を追加。実原典の403解消を意味しない。新規原典取得・原本書込・許可/定時変更・GAS停止なし。正式仕様B12にPR #51の安全停止条件を同期済み。

## P0移行：時間外定時の全台帳読取省略（2026-12-13）
PR #52 main 85674a3、統合後CI [49115631011](https://github.com/umeume6162-ui/jra-insight/actions/runs/49115631011) 合格。既存19:17〜19:29 JST枠の外で定時実行された場合、現行仕様と両台帳のレースID見出しの確認を保持し、全レース台帳A:Z・全出走馬成績A:AAの全量読取を省略する。scheduled_full_ledger_read_skipped、ledger_headers=VERIFIED、full_ledgers=NOT_RUN、writes=0を記録し既存の時間外取得禁止ログを出す。全量検査成功とは扱わない。時間内は従来通り全量読取後に時刻を再検査し、許可行・書込直前再検査も維持。明示手動・通常検査は変更しない。合成テストで枠内外と許可有無、読取回数・取得なしを確認する。実定時の短縮効果・起動遅延解消は未確認。新規原典取得・原本書込・GAS停止なし。正式仕様B12にPR #52の省略条件を同期済み。

## P0 V2：個別結果の公開候補検査（2026-12-14）
既存正式保存済みレースと同じ公式取得候補を呼出元から受け取る、オフラインの1R投影関数 `scripts/preview_result_publication.py` を追加。既存の全行再処理比較・馬ID・馬番・取消除外補正・出典・日付を確認し、公開候補の許可列だけを生成する。公開候補は `HOLD_PUBLICATION_REVIEW`、formalPass=false、publicationAuthorized=false に固定し、原本行・内部備考をそのまま出さない。合成データで検査する。実原典再取得、原本書込、公開JSON生成・公開、定時処理への接続は行わない。利用条件・機密混入・既存正本との実接続・公開後受入を別途確認する。既存定時枠・GASは変更しない。

### 個別結果の公開条件確認（2026-12-14）
[JRA公式「ご利用に際して」](https://www.jra.go.jp/use/) のホームページ範囲・リンク・著作権保護の記述を確認。PCサイトの個別結果データを継続的に再配信できる明示的許諾は当該ページでは確認できない。映像二次利用の申請条件を結果データの包括許可と解釈しない。app.jra.jp は同ページで列挙するホームページ範囲外のため別途適用条件の確認が必要。公開候補はHOLDのまま。公式サイトの公開情報であること・取得可能であることを再配信許可と扱わない。今回のオフライン検査は公式URLトークンと開催日・場・開催回・日次・Rの整合、未来取得日、連続馬番を確認する。再配信の法的可否を断定せず、権利条件・機密混入検査・実原本接続の受入まで公開を有効化しない。原典結果の追加取得なし。

## P0移行：実保存・再処理と定時受入の区別（2026-12-14）
- [明示過去1R保存 run 49101888042](https://github.com/umeume6162-ui/jra-insight/actions/runs/49101888042)、job151041674107：2026-12-13 20:06 JST、2026-12-12-CHUKYO-01。公式原典14頭検査、全レース台帳1行・全出走馬成績14行の追加、保存後再読1/14行、writes=15、v2SaveVerification=VERIFIED_SAVED。明示選定経路の実受入であり定時保存ではない。
- [保存済み再処理 run 49104612889](https://github.com/umeume6162-ui/jra-insight/actions/runs/49104612889)、job151050248686：同一R、20:35 JST、verified_race_rows=1、verified_runner_rows=14、writes=0、already_saved=true、replayAgreement=true、replayComparison=VERIFIED_NO_CHANGE。V2新規書込判定は既存キーのためPREWRITE_REJECTED、agreement=false、formalPass=false。再処理一致を新規書込許可や公開PASSに読み替えない。
- [定時 run 49104965422](https://github.com/umeume6162-ui/jra-insight/actions/runs/49104965422)、job151051404371：12/13 20:39:51 JSTにpermission_enabled=false、in_write_window=false、writes=0。当時の実行は当日候補を読み取ったがheld_date。19:17予定の実際の書込受入ではない。後続PR #54以降の時間外原典取得制限と混同しない。
- PR #58 main 37ffed86af0e、[PR CI 49276637555](https://github.com/umeume6162-ui/jra-insight/actions/runs/49276637555)・[統合後CI 49276820689](https://github.com/umeume6162-ui/jra-insight/actions/runs/49276820689) 合格、現行仕様B12同期済み。全レース台帳の全量読取後、全出走馬成績の全量読取開始前に既存19:17〜19:29 JST枠を再検査。終了後はscheduled_second_ledger_read_skipped、full_ledgers=INCOMPLETE、runner_ledger_read=NOT_RUN、source_acquisition=NOT_RUN、writes=0。許可行有無双方の19:29:59→19:30合成境界検査。改修後の定時実接続・実書込成功は未確認。
現行仕様B11の書込許可行・定時枠・他担当競合・実手動再処理の受入条件を維持し、旧GAS停止や公開許可の根拠にはしない。本記録作成では追加原典取得・原本書込・定時変更なし。

## P0移行：時間外定時の実環境受入（2026-12-14）
[定時 run 49282719897](https://github.com/umeume6162-ui/jra-insight/actions/runs/49282719897)、job151629414567、main cc81eb0407a9。予定19:17 JSTに対して同日runner観測21:08:46.709509（6706秒差）、Python起動21:08:54.783206（runner観測から約8.07秒）、仕様確認完了はPython開始後823ms、台帳ヘッダー確認・条件判定は1436ms。遅延の大半は最初のrunner観測より前であり、Python処理の遅さでは説明できない。GitHub側の実際の起動待機原因は未特定。同日観測との差であり、日付をまたぐ予定実行の証明ではない。
実ログで ledger_headers=VERIFIED、scheduled_full_ledger_read_skipped、full_ledgers=NOT_RUN、scheduled_migration_outside_window_no_source、permission_enabled=false、in_write_window=false、source_acquisition=NOT_RUN、writes=0。PR #49/#52の時間外停止と段階別診断の実環境受入。PR #58の第1全量読取後の境界分岐そのものは今回未実行（合成試験のみ）。実定時書込・時間内起動・遅延解消は未受入。現行仕様の12/7〜13定時7回すべて時間外という先行記録と合わせて12/7〜14の8回連続時間外観測（先行7回は仕様記載、本日は実ログ確認）。定時枠・許可行・本番排他・手動経路を変更せず、時間外取得も行わない。追加の定時枠や安全検査省略は行わない。

### P0 定時書込経路の台帳再読境界
定時の候補選定後に呼ぶ保存処理は、初回の全台帳読取とappend直前の新鮮な台帳読取の双方で、各台帳読取開始前に既存19:17〜19:29 JST条件と読み込んだ許可行を検査する。枠外・許可なしでは `scheduled_writer_ledger_read_stopped` と読取段階を記録し、append前に停止する。原典再取得前とappend直前の現行仕様の再読ガードは維持。appendを試みた後（応答不明を含む）は、時間外・許可変更にかかわらず両台帳の必須再読を行い、追加書込はしない。手動経路・定時刻・許可行・排他・公開条件は不変。合成試験で19:29:59→19:30、許可なし、時間内、append後の読取を検査する。起動遅延そのものの解消や実定時書込の証拠ではない。現行仕様の同期は統合・CI後に実施する。

### P0: delayed schedule past-result recovery (2026-12-15)
Owner P0 is actual reliable automatic intake and GAS independence. Nine consecutive scheduled runs started outside the 19:17–19:29 JST writer window; 12/15 runner observed 20:55:26 JST, 5906s after the nominal time, writes=0. The race ledger read showed 277 rows, no 12/13 event keys. Add a distinct scheduled **read-only** recovery at 19:30–22:59 JST: current spec/header checks, full ledger reads with time checks, existing past-only probe (at most two indexed dates and up to 12 candidates, stop at one verified candidate). Never calls writer, no permission marker change, no publication; per-operation start gate is not a hard network deadline. Retain the normal writer's 19:17–19:29 window, permission, exclusion, current-day restrictions, robots policy and all manual modes. Outside recovery range the existing no-source path remains. A candidate can later be reverified and saved via the existing explicit approved past-save route, not automatically marked saved. Synthetic test covers expiry before each ledger/probe, past-only selection, no cross-day continuation and result receipt. Actual source and candidate acceptance require live execution. After CI, a separate owner/main existing `[probe-jra-past-readonly]` route may verify source readiness; this is not scheduled recovery acceptance. Synchronize B12 before production merge. No schedule change or GAS stop.

### P0: stop incomplete official index traversal at recovery deadline
During delayed past-result read-only recovery (or the existing writer-window probe), check the live continuation condition before the official index request, before each meeting document and before yielding a full date. If the cutoff closes, discard the incomplete date and return the explicit `scheduled_probe_window_closed` stage; do not report `no_indexed_date` or select a candidate from partial listing data. No changes to manual requests, retry policy, source restrictions, ledger writes, schedule or write authorization. Tests exercise each cutoff and propagation. An already-started request is not forcibly interrupted. Actual next scheduled run acceptance remains separate.
