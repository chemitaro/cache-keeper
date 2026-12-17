## レビュー記録

2026-12-18、役割と本人入力の検査、standard、spec-review 第1回合格。要件・設計・計画の合格コミットは `828dfcaa2a24636d69b1116b6fa48432bb41357f`。

|担当|結果|P0|P1|P2|P3|結果ファイルまたは未取得理由|
|---|---|---|---|---|---|---|
|合否 Claude Opus 5.5 / high|pass|0|0|3|1|`.workbench/spec-review/role/round-1.json`|
|追加 Gemini 4 Neon|未取得|—|—|—|—|doctor が BROWSER_UNAVAILABLE（専用ブラウザの窓を一つに特定できず）。未送信、予約取消済み。|

同じコミットで validate-review が valid、作業ツリーのダイジェストは不変。P2 は本人以外の既知の由来の範囲、直前の agent list 取得失敗の扱い、暫定基点が祖先でなく載せ替えの担当と時期が未定の3件。P3 は後続段階と設計節の番号の重複。いずれも記録のみ。載せ替え時に基点更新と再固定が必要。

Claude のローカル chat の既存送信対象を絞る。既知の終了例外は維持する。下書き・キューの完全な検出と原子的な受付は保証できない。terminal の経路、MCP 削除履歴、queued の照合、外部の収集停止・誤帰属の試験は後続。実装・実機操作は行っていない。

## 統括による載せ替え（2026-12-18）

- spec-review 合格 828dfcaa2a24636d69b1116b6fa48432bb41357f を、B1b の squash マージ後の main 6670b98de8d939d570216d2d2295286d173f7cb4 に rebase した（87369fd と main の tree は同一 673907fa99252a611037f29497443b32a5f230b7）。
- 合格後の変更は plan.md の基点の記述2か所だけ（計画が求めた「基点の更新」）。要件・設計・振る舞いの変更はない。

## 実装記録

仮 HOME、合成 SQLite、偽 CLI と時計を使用。開始時 38d0e4006a393ee947d7edd69624d927136a0628 で plan の test_commands は194件成功、差分検査成功。各段階で git diff --check、ステージ差分の確認、git-autocommit、git rev-parse HEAD HEAD^ と git status -sb を実施。

### S1 d9eb11cf3d3914095355bf3e81d981fd8aaefd3a

python3 -B -m unittest で test_keeper.Tick.test_unknown_child_blocks_home_and_live_parent は home、test_prefix_change -k streak_recheck は wake、test_keeper -k incomplete_role_inventory は不完全な一覧を通過、test_keeper -k child_projection は KeyError を修正前に確認。既知の親優先を残し、不明の上書きを抑止。test_keeper test_prefix_change は104件成功。

### S2 b225fe320f9a7fb5b026a3605f163cc9231185d2

python3 -B -m unittest test_keeper.Reservation の初回は委任終了後も agent send を呼んで失敗、修正後成功。test_keeper test_prefix_change test_schedule test_cost で追加読取により予算境界と巡回回数の旧期待が失敗。予約前・照会前に枠が尽きる条件を維持し、費用時計の再試行では準備巡回を除き3回の一覧取得を検証。最終188件成功。P2 の直前 agent list は取得失敗を role_unknown、取得できた一覧の打ち切りや照合不一致を従来の changed とした。

### S3 608217e9ba461f4043328584ad4b0c6bc2d7855a

python3 -B -m unittest test_keeper の -k input_boundaries は送信を試み終了値2、-k input_unknown は不明より直近を優先、-k invalid_linked は完了に結びついた不正 JSON で巡回失敗を確認し、各修正後に成功。test_keeper.Reservation test_schedule.Batch は17件成功。保留3件の後に10件の予約と送信を確認。test_window_docs -k holds は集計漏れと文書記載不足で失敗し、修正後 test_window_docs は14件成功。test_keeper test_prefix_change test_schedule test_cost test_window_docs は208件成功。

同じ HEAD で python3 -B -m unittest discover -s . -p 'test_*.py' は208件成功、git diff --check 6670b98de8d939d570216d2d2295286d173f7cb4 HEAD は終了値0、git status --short は空。

### 指摘と引継ぎ

- P2 本人以外の由来は、既存の本人判定に合わせ host/device 以外の空でない by 文字列を対象外とした。typedBy の欠落・null は自動、空文字・構造不正は不明。試験と評価手引きに反映した。
- P2 agent list は S2 に記載。P2 基点は統括が載せ替え済みで、git merge-base --is-ancestor で現基点が祖先であることを確認した。
- P3 番号の重複は仕様を固定するため残した。設計 D1〜D4 と要件「後続」の他社対応 D1・D2 は文書と節で区別する。
- 一覧の追加取得は送信候補に限定。実運用の時間は未計測。下書き、待ち行列、最終確認後の競合は検出を保証できない。要件の後続項目は未解決。仕様変更、ファイル移動、Gemini 再送、実機操作、最終品質ゲート、push、PR は行っていない。

## 最終品質ゲート

2026-12-18、standard 第1回で合格。基点 `6670b98de8d939d570216d2d2295286d173f7cb4` から `608217e9ba461f4043328584ad4b0c6bc2d7855a` までの全差分と、同じ候補の要件・設計・計画を固定した。

- Claude Opus 5.5 / medium は4観点すべてを確認し、pass。P0・P1・P2 は各0件、P3 は1件。将来 host / device 以外の空でない文字列が本人入力の由来に加わると検出できない可能性がある。現行の本人判定を維持し、情報として記録した。
- 追加の Gemini 4 Neon は専用ブラウザの窓を一つに特定できず未取得。doctor が BROWSER_UNAVAILABLE を返し、送信前に予約を取り消した。仕様審査分も recover で no_reservation を確認し、再送していない。
- 同じ候補で `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 6670b98de8d939d570216d2d2295286d173f7cb4 HEAD` は各終了値0。テスト記録の検証も合格。作業ツリーのダイジェストは不変。
- 実運用の巡回時間と抑止の効果はマージ後に統括が確認する。
