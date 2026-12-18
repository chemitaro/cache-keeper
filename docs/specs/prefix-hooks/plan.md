# hooks だけの編集で起こしを保留しない — 実装計画

## 順序・依存

[要件](requirement.md)と[設計](design.md)の仕様レビュー合格後に進める。既存の4位置と送信直前の比較は同じ要約を使うため、一つの変更で検証する。公式文書と既存試験で境界を定められるため、進め方は sdd とする。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|比較可能な通常設定で最上位の hooks だけの差による新しい保留を防ぐ|R1〜R3・AC1〜AC4|設定の連続観察と送信直前の判定・予約・偽の配送、README| `python3 -B -m unittest test_prefix_change` |設計の全例と既存試験が通り、説明と挙動が一致する|なし|

`test_prefix_change.py` に合成例を加え、変更前に hooks だけの編集で不要な保留が起きることを確認する。`keeper.py` の比較を最小限変更し、同じ試験で解消を確認する。対照例が引き続き保留されることを検証し、README を更新して一緒にコミットする。

## 関門

- 区切りはなし。最終品質ゲートは基点 `8043e5b7d2eece8c2b4a4d683a030fca9468bb4c` から S1 完了までの全差分を対象とする。
- `functional-correctness`、`requirements-closure` に `test-adequacy` を加える。公式の根拠が対象とする設定と実行結果の違い、最上位だけの除外、他の差や検査不能を隠さないこと、4位置・直前検査・初見の対照例を確認する。
- `test_commands` は次の順で同一候補に対し両方とも終了値0を求める。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 8043e5b7d2eece8c2b4a4d683a030fca9468bb4c HEAD`
- `record_paths` は `docs/specs/prefix-hooks/report.md` のみ。最終合格まで `.workbench/review-records/prefix-hooks/report.md` に蓄積し、合格後に記録だけをコミットする。
- `second_opinion` は `none`。通常の追加枠は置かない。`merge` は `owner`。

## モデルと推論

2026-12-18 の依頼で指定。実装と最終検証は合成試験で確認できる小さな比較処理が対象。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1 全体を担当する。Phase C は codex GPT-6.3 Astra / medium。
- 仕様レビューの合否担当は anthropic Claude Opus 5.5 / high。途中のコードレビューはなし。最終品質ゲートの合否担当は anthropic Claude Opus 5.5 / medium。通常の追加担当はいずれもなし。
- 両レビューの各回で google Gemini 4 Neon（gemini-web、推論レベル指定なし）を常設枠で並行実行する。取得は合格条件に含めない。合否担当の P0・P1 は解消し、常設枠の P0・P1 は修正または根拠を示して反論する。

## 復旧と引き継ぎ

問題時は S1 の変更を取り消せば従来の比較に戻る。台帳移行は不要。各担当は合格仕様のコミット、記録の場所と SHA-256 を照合し、S1 のコミットと変更前後の検証結果を最終品質ゲートへ渡す。初回観察の限界は要件の後続に残す。
