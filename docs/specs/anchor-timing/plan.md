# Codex の起こし前の確認にかかった時間 — 実装計画

## 順序・依存

進め方は sdd。現行の呼び出し、集計、合成試験で区間の境界と観測方法を決められる。遅延の再現は前提にしない。[要件](requirement.md)と[設計](design.md)を含む仕様の合格コミット、レビュー記録の場所と SHA-256 を照合してから着手する。3段階を同じ終了行で比べられることを一つの完了単位とする。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|巡回の終了行から Codex の確認時間の内訳を段階別に読め、計測できないときも従来の巡回を続けられる|R1〜R4・AC1〜AC4|合成巡回の終了行、台帳、判断ログ、診断、偽 CLI、既存集計、費用比較|`python3 -B -m unittest test_schedule test_codex_send test_keeper test_cost`|設計の全ケースと関連試験が通り、互換性と費用を確認し、説明を更新済み|なし|

## 検証

1. 仮のホームで `test_schedule.py` と `test_codex_send.py` を中心に、設計の対応表に従って合成試験を追加する。区間の帰属、境界、失敗の順に、小さなケースごとに変更前の失敗理由を確認してから `keeper.py` を変更する。既存の厳密な一致検査を維持する。
2. README と `docs/evaluation.md` に親との重なり、段階、未計測と未実行、再利用時の読み方を記す。既存の比較スクリプトを変更せず新旧で検証する。実データや実サービスを使わない。
3. 費用比較のコマンド、Python 版、時間、バイト数と、副作用の対照結果、変更前後の試験結果を記録する。表の検証を通して実装・試験・説明を一緒にコミットする。仕様との矛盾があれば統括に戻す。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは基点 `7532fb02f9f41178fde1e58e48639adf4ba8befd` から S1 完了までの全差分。
- `functional-correctness` と `requirements-closure` に `test-adequacy` を加える。既存ログの互換、識別子・内容の混入防止、例外と終了値、判定・送信の不変性、区間の帰属と重複、計測費用を確認する。
- `test_commands` は同一候補に次の順で行い、両方の終了値0を求める。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 7532fb02f9f41178fde1e58e48639adf4ba8befd HEAD`
- `record_paths` は `docs/specs/anchor-timing/report.md` のみ。最終合格までは `.workbench/review-records/anchor-timing/report.md` に蓄積し、合格後に記録だけをコミットする。
- `second_opinion` は `none`。standard で通常の追加担当は置かない。`merge` は `owner`。

## モデルと推論

2026-12-18 の依頼で指定された組み合わせを使う。既存の数値集計に区間を追加し、合成試験で検証できる変更である。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1 全体を担当する。Phase C は codex GPT-6.3 Astra / medium。
- 合否担当は仕様レビューが anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常の追加担当と途中のコードレビューはいずれもなし。
- 各レビューの各回に google Gemini 4 Neon（gemini-web、推論レベル指定なし）を常設枠で並行実行する。取得自体は合格条件に含めない。合否担当の P0・P1 は解消し、常設枠の P0・P1 は修正または根拠を示して反論する。

## 復旧と引き継ぎ

問題時は S1 を取り消す。過去の行の書き換え、台帳の移行、再送は不要。各引き継ぎで仕様の合格コミットと記録の場所・SHA-256 を照合する。S1 のコミット、試験と費用の結果、残る制約を Phase C に渡す。
