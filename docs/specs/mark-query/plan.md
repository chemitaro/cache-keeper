# 巡回で圧縮の印を探す負荷を減らす — 実装計画

## 順序・依存

[要件](requirement.md)と[設計](design.md)の合格コミットを確認して着手する。進め方は sdd。印の選択と処理量は同じ問い合わせで決まるため、一つのステップで検証する。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|従来と同じ圧縮判定を、印のない長い会話で少ない処理量で得る|R1〜R3・AC1〜AC4|history、合成巡回と送信直前、印 SQL の実行計画と進捗通知|`python3 -B -m unittest test_keeper test_compact test_codex_send`|全比較と既存試験が通り、標準データで絞り込みと処理量の減少を確認|なし|

## 検証

1. `test_keeper.py` の合成試験に設計の比較表、初回・直前の対照と性能の確認を追加する。変更前に互換性の対照が通り、標準環境で本体の印検索が旧版より軽くないため性能試験が失敗することを確認する。
2. `keeper.py` の印検索とコメントだけを変更し、同じコマンドで成功を確認する。対照が同じ SQL 同士の比較に退化していないことを、基点の SQL と発行記録で確認する。索引なしの例でも値・例外の比較を省かない。
3. SQLite 版、二つの計画、通知回数、コマンドと変更前後の結果を記録し、試験と変更を一緒にコミットする。結果差や標準環境での改善不足は統括に戻す。実機のデータや本物の送信は使わない。

## 関門

- 途中の区切りはなし。最終品質ゲートは基点 `4a7ebb0754e00f4ee9a71c8d27ad7b466f3f27fa` から S1 完了までの全差分を対象とする。
- `functional-correctness`、`requirements-closure` に `test-adequacy` を加える。特に同順位・破損時の値と例外、再検査、SQLite 版や索引構成で変わる計画、追加照会を含む処理量を確認する。
- `test_commands` は同一候補に次の順で実行し、両方の終了値0を求める。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 4a7ebb0754e00f4ee9a71c8d27ad7b466f3f27fa HEAD`
- `record_paths` は `docs/specs/mark-query/report.md` のみ。最終合格まで `.workbench/review-records/mark-query/report.md` に蓄積し、合格後に記録だけをコミットする。
- `second_opinion` は `none`。standard のため通常の追加枠は置かない。`merge` は `owner`。

## モデルと推論

2026-12-18 の依頼による指定。合成 DB で観測できる一つの検索が実装と最終検証の対象。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1 全体を担当する。Phase C は codex GPT-6.3 Astra / medium。
- 仕様レビューの合否担当は anthropic Claude Opus 5.5 / high。途中のコードレビューはなし。最終品質ゲートの合否担当は anthropic Claude Opus 5.5 / medium。通常の追加担当はいずれもなし。
- 両レビューの各回で google Gemini 4 Neon（gemini-web、推論レベル指定なし）を常設枠で並行実行する。取得自体は合格条件に含めない。合否担当の P0・P1 は解消し、常設枠の P0・P1 は修正または根拠を示して反論する。

## 復旧と引き継ぎ

問題時は S1 を取り消して従来の照会に戻す。移行やデータ復旧は不要。担当交代時に仕様合格コミット、記録の場所と SHA-256 を照合する。S1 のコミットと検証結果を Phase C に渡す。実際の短縮幅はマージ後に統括が確認する。
