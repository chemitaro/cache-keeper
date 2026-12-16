---
種別: 実装計画書
ID: schedule
タイトル: 壁時計に合わせた5分巡回
最終更新: "2026-12-16"
依存: ["requirement.md", "design.md"]
---

# 壁時計に合わせた5分巡回 — 実装計画

## 順序・依存

基点は b3453c9a8b99b57161dff73c4a518a1aee1d2944。仕様合格後に S1〜S6 を順に進める。S2〜S4 は内部で検証し、全保護がつながる S5 で常駐を公開する。各段階で対象試験の Red と Green、回帰、コミットを記録する。

## 実装step

下表の T は関門の全件コマンド。追加試験は test_schedule.py に置く。

| ID | 振る舞い | 受け入れ条件 | seam・観測 | 検証 | 完了条件 | レビューの区切り |
|---|---|---|---|---|---|---|
| S1 | 一巡の CLI を制限し読み取りを再試行する | AC3、AC4 | 偽 subprocess、単調時計、合成台帳 | `python3 -B -m unittest test_schedule.Budget` と T | 上限、失敗、未確定を含め送信の安全性を維持 | いいえ |
| S2 | 定期の判断をまとめて確定する | AC4、AC5 | SQLite trace、別接続、JSONL | `python3 -B -m unittest test_schedule.Batch` と T | 200件で7確定以内、行順・例外・既存台帳に合格 | いいえ |
| S3 | 壁時計に沿って実行と飛ばしを選ぶ | AC1、AC2 | 仮想時計、偽の一巡 | `python3 -B -m unittest test_schedule.Clock` と T | 境界列と飛ばしの全件一致、判断間隔360秒未満を所定の負荷例で確認 | いいえ |
| S4 | 一巡の経過を失敗時も記録する | AC5 | 一時ディレクトリで開始から終了まで読戻し | `python3 -B -m unittest test_schedule.Events` と T | 空、失敗、欠測を含め集計可能 | いいえ |
| S5 | 常駐起動と停止を配布設定までつなぐ | AC1〜AC6 | 仮 HOME、合成 Orca、実ファイル排他、plistlib | `python3 -B -m unittest test_schedule.Daemon test_keeper.Distribution` と T | 常駐の結合試験、手動互換と生成物に合格 | いいえ |
| S6 | 既存利用者が移行・停止・比較できる | AC5、AC6 | README.md、docs/evaluation.md と生成試験・合成記録 | T と D、下記の手順照合 | 旧説明を更新し移行と復旧を両方向に追える | いいえ |

全行のレビューの区切りは「いいえ」。

## 検証

- S1 で初期取得・ページ途中・bot・hint・worker 再取得・直前確認・send・wait を含める。256回目と257回目、残り15秒未満、180秒到達、タイムアウト後の成功・再失敗、不正応答、send 直前の不足、送信後の不足を分ける。予約済みの送信を繰り返さず、未確定は次の巡回で照会する。
- S2 で端数、重複会話の miss、途中の取得・保存失敗、送信前後の強制中断を模擬し、予約の永続性、10件制限、既存の v1・prefix 試験を確認する。
- S3〜S5 で境界前後1ms、終了がちょうど境界、471秒・601秒、複数境界の睡眠、時計の前進・逆行、再起動、停止を扱う。12回の負荷例は開始遅れと処理時間を交互に変え、毎回観測する同一会話の判断間隔と窓の両端を検証。S5 は模擬時間で実際の一巡に合成 DB と偽 CLI を通す。設定の有効→無効→不正→復旧、ロック競合、0/1/2/64/75、記録先異常、途中終了を含む。単発の既存検査を維持し、配布試験の旧 StartInterval と引数の期待値は置き換え、KeepAlive、Standard、旧キー不在、非上書きを検査する。
- S6 で送信無効化、既存登録の bootout と解除確認、配置先と生成先の旧 plist の別名退避、旧本体の版控え、新版への切替、個別引数の引継ぎ、同じ状態先での生成・lint・配置・bootstrap・print、複数境界の観測、送信再開判断を順に照合する。解除や検査失敗時は先に進めない。設定反映は次回で処理中の送信は取り消せない。常駐の再読込には本体更新後の再起動が必要。料金、待機中の状態、未確定照会、完全停止とログイン時の再登録防止を記載する。
- 評価手引きには合成例で旧版共通指標と新規指標の算出・欠測処理を示す。導入後は同程度の会話数・負荷・送信設定・無操作条件で連続12予定以上を比較し、間隔と所要の中央値・最大、360秒以上の判断間隔、失敗・欠落・飛ばし・窓の見逃しを報告。該当窓なしは評価不能。見逃しや欠落があれば改善完了と扱わない。実機評価は配備後に別途行い、試験では launchd、実データ、実送信を使わない。

## 関門

- standard。途中のコードレビューの区切りはなし。最終品質ゲートは基点から S6 完了 HEAD までの全差分。functional-correctness、requirements-closure に test-adequacy を追加。排他、重複送信、失敗時の記録、停止と復旧を含める。
- test_commands は同一候補で次の順に実行して両方終了値0とする。
  1. T `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. D `git diff --check b3453c9a8b99b57161dff73c4a518a1aee1d2944 HEAD`
- record_paths は `docs/specs/schedule/report.md` のみ。最終合格までは `.workbench/review-records/schedule/report.md` に蓄積し、合格後に公開可能な記録を一度だけ反映する。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-16 の依頼と方針 §2 の standard に従う。

| 担当 | provider・モデル・推論 | 範囲と理由 |
|---|---|---|
| Phase A 仕様 | codex GPT-6.3 Astra / high | 統括が起動した実績。実装しない |
| Phase B impl | codex GPT-6.3 Astra / medium | S1〜S5。合成試験で検証できる Python と配布設定、結合を担当 |
| Phase B docs | claude Opus 5.5 / medium | S6。利用者の操作・評価手引き |
| Phase C | codex GPT-6.3 Astra / medium | 試験で検証できる実装が中心 |
| 仕様レビュー合否 | anthropic Opus 5.5 / high | review-run、仕様担当と別の提供元 |
| 最終品質ゲート合否 | anthropic Opus 5.5 / medium | review-run、主な実装担当と別の提供元 |

通常の追加担当は仕様・最終ともなし。コードレビューなし。全レビューの毎回、常設の追加担当 google Gemini 4 Neon（review-run、gemini-web、neon、推論指定なし）を並行起動。追加の P0/P1 は修正または根拠を示して反論し、未取得は実行規則 §4 に従い記録する。

## rollback

導入前は候補の採用を止める。導入後は送信を無効化して bootout、解除確認、新 plist 退避後に旧本体と退避した旧 plist を対で戻し、同じ台帳で観測から再開する。台帳を巻き戻さない。既送信は取り消せない。

## exit / handoff

各担当は対象コミット、試験結果、未解決事項、仕様合格コミット、記録の絶対パスと SHA-256 を引き継ぐ。Phase C は同一 SHA で全試験とレビューに合格後、記録と PR を統括へ渡す。実機での時間短縮やマージ、配備はこの仕様の合格に含めない。
