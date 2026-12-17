## レビュー記録

### 2026-12-18 仕様レビュー

- standard、sdd。要件・設計・計画の合格コミットは `a29c6fe6e7f93453630cca7a47b58860436cc0e6`。
- 主審 anthropic Claude Opus 5.5 / high。再実行の round 1 は終了値0、検証済み pass。P0 0件、P1 0件、P2 1件、P3 0件。結果は `.workbench/spec-review/codex/round-1.json`。P2 は stage1 の途中に破損行がある場合の回復手順不足。仕様変更なし。
- 再実行開始後に先行実行の結果も回収した。同じコミットで pass。P0 0件、P1 0件、P2 1件（通知時刻差の誤差）、P3 1件（段階名と設計の節名の重複）。`.workbench/spec-review/codex/previous/round-1.json` に保全し、再実行の件数には合算していない。
- 追加の google Gemini 4 Neon は UI_CONTRACT_MISMATCH で送信前に停止（not_sent）。未取得、再送なし。主審のみで判定した。

## 統括による載せ替え（2026-12-18）

- spec-review 合格 a29c6fe6e7f93453630cca7a47b58860436cc0e6 を、C の squash マージ後の main 7c8ca37f08f76b65b008ec631623b909d0b75124 に rebase した（0c6dd15 と main の tree は同一 8366fa6a3ab6626906c04ddde76b9ca32016c842）。
- 合格後の変更は plan.md の基点の記述2か所だけ（計画が求めた基点と関門のコマンドの更新）。要件・設計・振る舞いの変更はない。

## Phase B 実装（2026-12-18）

指定の GPT-6.3 Astra / medium。開始時の照合値は 18844ddbe6993ddc8acdd902be5de684f071b4ba70a81bd0d34cc6c70fad0e4b、合格版との git diff は上記の基点2か所のみ。仮 HOME で開始時の全件223件と基点からの diff 検査が成功。T は python3 -B -m unittest test_measure_codex、F は python3 -B -m unittest discover -s . -p 'test_*.py'、D は git diff --check 7c8ca37f08f76b65b008ec631623b909d0b75124 HEAD。各段階で git status -sb、git rev-parse HEAD、明示パスの git add、git diff --cached --check と git diff --cached、git-autocommit、git rev-parse HEAD HEAD^ で確認。

### S1 入力選択（設計 D1）

940714b03bf58f5a9b508b2427de3db3eabf4b22。T で選択関数なし、多重帰属の展開失敗、wal 未出力を順に確認し、実装後3件成功。仮ホームの実体パスで比較。許可列以外を拒む authorizer、WAL 限定追加、本体変更、リンクと重複を検証。git-autocommit の生成表示は primary codex / gpt-6-luna。測定・巡回の試験に実 CLI を使っていない。

### S2 通知と間隔表（設計 D2・D3）

5d36cac8d37324f85f7398107f4a2ac41ba0b94f。T で pairs 未定義、不明行の例外、summarize 未定義を確認後7件成功。固定の先頭だけをバイト照合し、本文位置の不正 UTF-8 と埋込イベントを無視。再通知、欠測、逆順、累計リセット、正の下端の前後1msと一致、会話数・率・回復を確認。0ms は同時刻で切断。未完末尾は S4 の実コマンドでも検証する。

### S3 費用表（設計 D4）

e4e73253c63858819cf9a5e72250845bfe1830c2。T で costs 未定義、長文の通常入力 21760004 と期待値 43520008 の不一致、区間の costs 欠落を確認後10件成功。両保持、直前入力+32 と後の入力の独立境界、切捨て、異なる価格行の合計と空欄を確認。

### S4 手動集計と巡回の隔離（設計 D5）

de349a3ac95234817ee93084403f578cc7d33d06。T で標準出力なし、不足理由なし、バッファに残る短縮を検知しない失敗を再現。終了時のサイズ照合を追加した。混在時の cost_weeks は Claude の予約1件が正しく、既存の予約処理に照らして試験の期待を訂正した。T 17件成功。最終 HEAD で F 240件成功、D 終了0、git status --short は空、git diff --exit-code 97002d3 HEAD -- keeper.py docs/specs/codex は終了0。

- 仮 HOME で python3 -B measure_codex.py 相当を合成記録で実行し、再実行、未完末尾、空、引数、破損、欠落、監査フックによる権限拒否、通信・子プロセス・書込禁止、DB 副ファイルと設定・台帳の不変を確認。README と評価手引きの算例を照合。実データでの測定なし。
- 偽 CLI と偽時計で単発・常駐の有効・無効、混在、提供元の変更、未確定照会を確認。Codex の判断が wake でも予約・送信・圧縮なし。Claude の未確定照会は維持。移動・改名なし。全段階でコミット生成に限り指定の git-autocommit を使用した。
- 仕様レビュー P2 の途中破損は評価手引きに原本保全、非公開コピーでの確認、仮 HOME での復旧、不能時の保留を追記。先行審査の通知時刻差の誤差は隣接帯との比較に明記。節名の重複は仕様を維持し、この報告で実装 S と設計 D を区別。Gemini は既報の送信前停止のまま、再送・追加審査なし。
- 実装の未解決事項なし。実際のモデル・保持・便益は未確定で送信無効を継続。最終品質ゲート、公開、送信有効化は本段階の対象外。

## D1 最終品質ゲート（2026-12-18）

- 合格コミットは de349a3ac95234817ee93084403f578cc7d33d06。standard の初回で全4観点を完了し、未審査範囲なし。P0、P1、P2、P3 は各0件。修正・再審査なし。
- .workbench/final-quality-gate/codex/ を起点に、主審の結果は attempts/01/review.json、確認は attempts/01/review.check.json と attempts/01/review.validate.json。終了値0、pass。attempts/01/review.meta.json の provider は anthropic、billing_tier は subscription、Claude Opus 5.5 / medium。通常の追加担当なし。
- Gemini 4 Neon は共有キューで UI_CONTRACT_MISMATCH により送信前停止（終了20、not_sent、再送なし）。attempts/01/google.log と attempts/01/gate.json に記録。仕様審査も recover のみで同じ未送信状態を確認した。追加意見は未取得。
- 同一コミットの attempts/01/tests/manifest.json は検証終了0、attempts/01/tests/manifest.check.json は pass。
  - `python3 -B -m unittest discover -s . -p 'test_*.py'` は終了0。
  - `git diff --check 7c8ca37f08f76b65b008ec631623b909d0b75124 HEAD` は終了0。
- 実運用での測定はマージ後に統括が行う。便益を示す数値を CTO に報告するまで送信は無効のまま。

## レビュー記録

### 2026-12-18 D1 改訂（未知の行の読み飛ばし）

- standard、sdd。要件・設計・計画の合格コミットは `2088516d5fd153bd9fe2ed7ae76fb2cf2dfe9906`。
- 主審 anthropic Claude Opus 5.5 / high は初回で合格。終了値0、検証済み pass、P0・P1・P2・P3 は各0件。結果は `.workbench/spec-review/codex-fix/round-1.json`、検証は同じ場所の `round-1.check.json`。審査前後で作業ツリーと入力の一致を確認した。
- 追加の google Gemini 4 Neon は共有キューで UI_CONTRACT_MISMATCH により送信前停止（終了20、not_sent、再送なし）。`.workbench/spec-review/codex-fix/gemini/state.json` に記録。追加意見は未取得で、主審のみで判定した。
- Phase A は仕様のみ。実装、合成試験、手引きの改訂と最終品質ゲートは後続で行う。

## Phase B 実装記録

仮 HOME と合成入力で検証。開始時の全240件と基点からの git diff --check は終了0。以下 T は `python3 -B -m unittest test_measure_codex`、F は `python3 -B -m unittest discover -s . -p 'test_*.py'`。

### S1 509eee4c6f9f671c41c5a15516f25698d0a02920

- `python3 -B -m unittest test_measure_codex.Notifications.test_unknown_types_preserve_interval` は修正前に4例とも期待した2秒の1組が0組で失敗（終了1）。行頭の種類を先に確定し、未知の行は前値を維持して行数だけを加算。同じ試験は終了0。
- T は19件成功。既知の非対象、偽の通知、復号不能な後続、前後の欠測、再通知、累計飛びを確認。git grep で project、pairs、report の利用箇所を照合し、git diff --check は終了0。仕様変更・移動・改名なし。
- S2 の手引きは git diff と git grep で両計数、前値、利用量の出所と重複の説明を合成例に照合する。

### S2 8bdf55bb3b3720e09b952130fb9e45eb6b5e1874

- `python3 -B -m unittest test_measure_codex.Inputs.test_empty_and_errors` は空入力で KeyError（skipped_types、終了1）。report で0を初期化後、同じ試験は終了0。
- T は20件、F は243件成功（終了0）。合成2ファイルで未知3行の有無による JSON 全体の差は skipped_types だけ。未知のみでは改行済み2行、未完1行、欠測0、no_pairs。種類名・原文の非出力、入力・台帳の不変、既存の非送信試験も確認した。
- README.md と docs/evaluation.md の git diff、git grep で、両計数と前値の扱い、token_count のみ採用して重複を避ける理由を合成例と照合した。仕様・巡回は変更なし。
- `git diff --check 40e0322912dc6561ca73e4aa836224dc583a1d53 HEAD` は終了0、`git status --short` は空。実装の未解決事項なし。実機測定、最終品質ゲート、push、PR は実施していない。

## Phase C 最終品質ゲート（2026-12-18）

- 合格コミット `8bdf55bb3b3720e09b952130fb9e45eb6b5e1874`。standard、初回で4観点すべて確認済み。主審 anthropic Claude Opus 5.5 / medium（subscription）は終了0、P0〜P3 は各0件。
- 同じコミットで F と `git diff --check 40e0322912dc6561ca73e4aa836224dc583a1d53 HEAD` は各終了0。審査前後の HEAD、作業ツリーのダイジェストと既存ファイル一覧は一致。
- 追加の Gemini 4 Neon は共有キューで UI_CONTRACT_MISMATCH（終了20、not_sent）。仕様審査も recover で同じ送信前停止を確認した。再送なし。追加意見は未取得で、主審と試験で判定した。
- 証跡は `.workbench/final-quality-gate/codex-fix/closure.md`。運用上の効果はマージ後に統括が再測定して確認する。
