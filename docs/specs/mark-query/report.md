# 巡回で圧縮の印を探す負荷を減らす — 報告

## レビュー記録

2026-12-18、standard の仕様レビュー第1回で合格。対象は `8e2d81cd2dd20d0fbc8957a1e9f3af50006398e5` の要件・設計・実装計画。両結果とも同じコミットで検証済み。

|担当|結果|P0|P1|P2|P3|結果ファイル|
|---|---|---|---|---|---|---|
|合否担当 Claude Opus 5.5 / high|合格|0|0|1|1|`.workbench/spec-review/mark-query/round-1.json`|
|常設の追加担当 Gemini 4 Neon|合格|0|0|0|0|`.workbench/spec-review/mark-query/gemini/spec-1.json`|

P2 は SQLite 3.46.0 以外での性能試験の自動判定基準、P3 は AC2 の例外の「発生箇所」の解釈。いずれも情報として記録し、合格した仕様を維持した。

仕様作成時の合成 DB では、位置索引による会話・世代の検索から、種類まで絞って集約・整列する計画に変わり、印なしの例で SQLite の100命令ごとの通知が701回から1回に減った。単項 `+` だけでは同順位と古い不正 JSON で結果が変わったため、この場合は旧照会に戻す設計とした。実装と回帰試験は Phase B、実機の計測はマージ後に行う。

## Phase B 実装 S1

2026-12-18、Codex GPT-6.3 Astra / medium。仕様合格時から契約の差分なし。実装コミットは `10e067b019c28d9d43a745b129ad8501c9c21a21`。変更は `keeper.py` と `test_keeper.py`。仕様変更は不要。

- 開始時の全件試験は307件成功。基点からの差分検査も成功。
- `python3 -B -m unittest test_keeper.MarkQuery` で変更前の履歴・巡回の対照が通り、処理量のみ失敗。基点の印 SQL を独立に固定し、本体が発行した SQL と引数を記録した。
- `python3 -B -m unittest test_keeper test_compact test_codex_send` は変更前に116件中性能試験のみ失敗（701回対701回）。変更後は116件成功。索引あり・なしで履歴の全項目、時刻の型、印検索中の例外種別と SQLite エラーコードを照合。送信直前の印追加は role_changed、破損は unknown で両方とも予約・偽配送ゼロ。
- `python3 -B -m unittest discover -s . -p 'test_*.py'` は312件成功。`git diff --check 4a7ebb0754e00f4ee9a71c8d27ad7b466f3f27fa HEAD` は終了値0、`git status --short` は空。

SQLite 3.46.0 の標準合成データで旧版は位置索引の session_id・epoch 検索、本体は種類索引の session_id・epoch・kind 検索と GROUP BY・ORDER BY の一時 B-tree。100命令ごとの進捗通知は対象試験・全件試験とも旧701回、本体2回。仕様作成時の1回とは異なるが、種類による絞り込みと通知減少の両方を確認した。別版では計画と回数を出力し、性能の自動判定は標準版に限定。実時間への効果は未測定。実機操作・実配送は行っていない。

## Phase C 最終品質ゲート

2026-12-18、standard の初回で実装コミット `10e067b019c28d9d43a745b129ad8501c9c21a21` が合格。仕様合格時から3文書の変更なし。機能の正しさ、要件の充足、試験の妥当性を Claude Opus 5.5 / medium が審査し、全観点を完了。P0・P1・P2 は各0件。P3 は不正 JSON と正常な印が同じ sequence に並ぶ試験例の不足1件。曖昧な候補は旧照会に戻す。試験の標準出力には SQLite の版・計画・通知回数が出るが、巡回の出力には影響しない。

追加担当 Gemini 4 Neon は送信前の入力検査で `unsafe_input`（終了値20）。共有キューの予約を取り消し、未送信・結果未取得。合否条件には含めていない。

- `python3 -B -m unittest discover -s . -p 'test_*.py'` は終了値0。
- `git diff --check 4a7ebb0754e00f4ee9a71c8d27ad7b466f3f27fa HEAD` は終了値0。

レビューと試験の検証はともに終了値0。合成環境での検証に限り、マージ後の実機計測は統括が行う。
