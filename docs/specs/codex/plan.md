# Codex の手動測定の実装計画

## 基点と方式

両測定の DB 読取改訂を一つの作業として扱う。phase_a_base は main `6d2941b5d01e1b338869c9ac1c50d800217e6680`。統括の読取障害の実測、巡回の接続方式、SQLite の仕様、既存の合成試験から変更と検証の方法を決められるため sdd とする。実機データは使わない。

## 実装step

両計画で同じ S1〜S3 を一度だけ行う。C は `python3 -B -m unittest test_measure_codex`、A は `python3 -B -m unittest test_measure_agy`。合成 HOME と一時 DB で失敗を先に確認し、各段階で修正後に再確認する。

|step|観測する振る舞いと設計|受入条件|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|
|S1|Codex の ownership が WAL の帰属を反映する（D1・D5）|Codex AC1・5・8|C|採用ファイル、counts.wal、checkpoint_only と失敗出力が一致|なし|
|S2|Antigravity の measure が全組を同一時点で数える（A・D）|Antigravity AC1・2・5・7|A|非対象数、turn 数、pairs、wal と失敗出力が一致|なし|
|S3|両 CLI の結果と復旧方法を手引きから確認できる|両仕様の全 AC|関門の全件試験と手順照合|README.md と docs/evaluation.md が両出力・読取時点・副ファイル・再実行を説明し、既存の分布・費用・非送信試験も通る|なし|

### S1・S2 の試験条件

- 各 test_measure_*.py の本体限定・mtime 変化拒否の試験を更新する。書き手を開いたまま WAL 自動チェックポイントを止め、確定した追加・更新・削除を本体に反映する前に測る。Codex は追加した対応だけで1ファイルを採用し、削除後は不採用。Antigravity は本体の1 turn に WAL の1 turn を足し2 turn・1組。未確定の変更は両方で見えず、WAL なしでも成功する。mtime だけの変化は拒まない。
- S2 では最初の OTHER_ITEMS 取得後、TURNS の前に別接続で turn と非対象行を同時に追加・確定する。複数の対象組に追加して走査順への依存を避ける。当回は全組で追加前、次回は追加後の件数・間隔になることを同期的に確認する。
- 両方で接続引数・SQL トレース・authorizer で mode=ro、両 PRAGMA、単一 BEGIN と全照会の順序、終了・close、許可列、更新・チェックポイントなしを確認する。空選択の列検査も残す。書き手を静止した既存 WAL で本体・WAL・他入力・設定・台帳の不変を検査し、SQLite 管理の -shm だけをバイト・時刻比較から外す。
- 各 CLI で接続拒否、読取途中の DatabaseError、ロック競合を注入し、接続試行1回、終了1、stdout 空、固定 stderr のみ、詳細漏れなしを検証する。成功・空・引数誤りも既存契約と照合する。

## 関門

- 途中コードレビューなし。最終品質ゲートは基点から S3 完了候補までの全差分。両仕様の要件・設計・計画を固定し、functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。WAL の反映、読取時点の混在防止、失敗時の出力、本文非取得、非送信を重点確認する。
- test_commands は `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD`。同一候補で両方の終了値0を要する。
- record_paths は `docs/specs/codex/report.md` と `docs/specs/agy/report.md`。最終合格まで `.workbench/review-records/dbopen/report.md` に蓄積し、仕様合格コミット、記録のパスと SHA-256 を引き継ぐ。最終合格後に両方の既存報告へ一度ずつ追記し、記録だけコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）1担当に S1〜S3 と結合確認を割り当てる。標準ライブラリと合成記録で検証できるため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当、通常追加なし。
- 毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通キューで並行する。合格条件には含めず、得られた P0/P1 は修正または根拠をもって反論し、未取得理由を記録し再送しない。

## 後続への引き継ぎ

- 有効化前に間隔表、対象・欠測数、費用と感度、自然ヒットとの差を運用責任者に報告し、実際のモデル・保持・更新と便益を確認できなければ無効を維持する。日次24回では短い窓で終日維持できない点も検討する。
- Codex の週次帰属・費用は配送と対応付けが必要なので有効化 PR で実装する。その合格条件に B1 の UTC 日界・世代と提供元をまたぐ24予約上限、B1b の提供元別実績・週超過と連続2週欠測時の停止報告・同額手動判断、再起動・強制指定での迂回防止を含める。役割・状態、直前入力と競合、[評価手引き](../../evaluation.md)の全停止条件を検証する。
- [前段の判定表](../prefix-a2/requirement.md)の MCP 削除履歴、queued を送信済みとみなさない照合、外部収集停止と誤帰属を別々に起こす停止試験を後続設計に渡す。D1 では解決扱いにしない。
