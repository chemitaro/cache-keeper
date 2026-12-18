# 巡回の処理別の時間を残す — 実装計画

## 順序・依存

進め方は sdd。[要件](requirement.md) と [設計](design.md) の合格コミットと記録の SHA-256 を確認して着手する。既存の一行に全区間がそろって初めて内訳を読めるため、一つのステップで完成させる。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|常駐の終了行で一巡の処理別時間を読め、計測不能時も従来の巡回を続けられる|R1〜R4・AC1〜AC4|合成巡回の終了行、台帳、判断ログ、診断、偽 CLI、既存集計、費用比較| `python3 -B -m unittest test_schedule test_keeper test_prefix_change test_codex_send test_compact` |全区間と失敗時の対照が通り、読み手の互換と費用を確認し、説明を更新済み|なし|

## 検証

1. `test_schedule.py` を中心に既存の合成 fixture を使う。設計の対応表に従い、小さなケースごとに変更前の失敗理由を確かめてから `keeper.py` を変更する。まず集計と終了行、次に各区間の到達と保存、計測障害と本処理障害の重なりを確認する。既存の厳密な比較や送信制約を弱めない。
2. README と `docs/evaluation.md` の説明を更新し、リンク先の既存集計を旧・新・混在で実行する。合成入力、比較手順、費用測定のコマンド、Python 版、時間とバイト数、変更前後の試験結果を記録する。実環境の設定、DB、ログ、CLI、常駐プロセスには触れない。
3. 上表で関連試験を通し、実装・試験・説明を一緒にコミットする。判定や例外に差が出たら解消するまで進めず、仕様変更が必要なら統括に戻す。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは基点 `32207f6ad794622ba2493327dda31ca3757cedcd` から S1 完了までの全差分。
- `functional-correctness`、`requirements-closure` に `test-adequacy` を加える。既存ログと集計の互換、例外と終了値、記録への識別子・内容の混入防止、取引・送信の不変性、計測費用を確認する。
- `test_commands` は同一候補に次の順で実行し、ともに終了値0を求める。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 32207f6ad794622ba2493327dda31ca3757cedcd HEAD`
- `record_paths` は `docs/specs/patrol-timing/report.md` のみ。最終合格までは `.workbench/review-records/patrol-timing/report.md` に蓄積し、合格後に記録だけをコミットする。
- `second_opinion` は `none`。standard で通常の追加担当は置かない。`merge` は `owner`。

## モデルと推論

2026-12-18 の依頼による指定。判定を維持したまま既存の処理を計測する一つの変更を扱う。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1 全体を担当する。Phase C は codex GPT-6.3 Astra / medium。
- 合否担当は仕様レビューが anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常の追加担当と途中のコードレビューはいずれもなし。
- 両レビューの各回で google Gemini 4 Neon（gemini-web、推論レベル指定なし）を常設枠で並行実行する。取得自体は合格条件に含めない。合否担当の P0・P1 は解消し、常設枠の P0・P1 は修正または根拠を示して反論する。

## 復旧と引き継ぎ

問題時は S1 を取り消す。既存ログの削除、台帳の移行や送信のやり直しは不要。引き継ぎごとに仕様の合格コミット、記録の場所と SHA-256 を照合する。S1 のコミット、試験と費用の結果、残る制約を Phase C に渡す。
