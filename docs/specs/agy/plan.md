# Antigravity の手動測定の実装計画

## 基点と方式

両測定の DB 読取改訂を一つの作業として扱う。phase_a_base は main `6d2941b5d01e1b338869c9ac1c50d800217e6680`。統括の読取障害の実測、巡回の接続方式、SQLite の仕様、既存の合成試験から変更と検証の方法を決められるため sdd とする。実機データは使わない。

## 実装step

両計画で同じ S1〜S3 を一度だけ行う。C は `python3 -B -m unittest test_measure_codex`、A は `python3 -B -m unittest test_measure_agy`。合成 HOME と一時 DB で失敗を先に確認し、各段階で修正後に再確認する。

|step|観測する振る舞いと設計|受入条件|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|
|S1|Codex の ownership が WAL の帰属を反映する（D1・D5）|Codex AC1・5・8|C|採用ファイル、counts.wal、checkpoint_only と失敗出力が一致|なし|
|S2|Antigravity の measure が全組を同一時点で数える（A・D）|Antigravity AC1・2・5・7|A|非対象数、turn 数、pairs、wal と失敗出力が一致|なし|
|S3|両 CLI の結果と復旧方法を手引きから確認できる|両仕様の全 AC|関門の全件試験と手順照合|README.md と docs/evaluation.md が両出力・読取時点・副ファイル・再実行を説明し、既存の分布・費用・非送信試験も通る|なし|

両コマンドに共通の試験条件と S2 の並行更新の手順は [S1・S2 の試験条件](../codex/plan.md#s1s2-の試験条件) に従う。

## 関門

- 途中コードレビューなし。最終品質ゲートは基点から S3 完了候補までの全差分。両仕様の要件・設計・計画を固定し、functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。WAL の反映、読取時点の混在防止、失敗時の出力、本文非取得、非送信を重点確認する。
- test_commands は `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD`。同一候補で両方の終了値0を要する。
- record_paths は `docs/specs/codex/report.md` と `docs/specs/agy/report.md`。最終合格まで `.workbench/review-records/dbopen/report.md` に蓄積し、仕様合格コミット、記録のパスと SHA-256 を引き継ぐ。最終合格後に両方の既存報告へ一度ずつ追記し、記録だけコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1〜S3 と結合確認を一貫して担当する。標準ライブラリと合成記録で完結するため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当・通常追加なし。
- 常設の google Gemini 4 Neon（gemini-web、neon、推論指定なし）を毎回共通キューで並行する。合格条件には含めず、得られた P0/P1 は修正または根拠を示して反論する。未取得なら理由を残し再送しない。

## 後続への引き継ぎ

- 測定不調時は使用を止める。今回の分布と欠測理由を報告し、送信無効を維持する。安全な API 別計測、課金と実効保持の確認、自然ヒットとの差を含む便益の数値報告と有効化判断が先に必要。
- 後続の送信設計には役割・状態・競合、世代と提供元をまたぐ UTC 日次24予約上限、提供元別週次超過・連続2週欠測時の停止報告、同額手動判断と[評価手引き](../../evaluation.md)の停止条件を渡す。[前段の判定表](../prefix-a2/requirement.md)の MCP 削除履歴、queued を送信済みとみなさない照合、外部収集停止と誤帰属それぞれの停止試験は未解決のまま引き継ぐ。
