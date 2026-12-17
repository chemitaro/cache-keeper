## レビュー記録

2026-12-17 Phase A、standard。仕様合格コミット 46aecf0969c72aaec9347b4dd0351968b0b9bbef。基点 4a47d6163a1b4c7c081fef3b115f97e401657fd9 から docs/specs/prefix-a2/ の要件・設計・計画だけを追加。git diff --check 成功、審査前後の作業ツリーは clean で digest 一致。

- spec-review 第1回の合否担当 anthropic Claude Opus 5.5 / high は exit 0、再検証 valid、pass。結果は .workbench/spec-review/prefix-a2/round-1.json、検証は同所の round-1.check.json。P0 0件、P1 0件、P2 3件（分割応答時の有効性、AC1 の表示設定の表現と除外1キーの差、古い不正 JSON も保留する影響）、P3 1件（直前に T・cwd のみ変わる場合の理由分類）。非阻害指摘は未修正。
- 常設追加 google Gemini 4 Neon は gemini: queue_timeout。期限内の結果なし。送信済み STALLED、recover は queue_timeout、いずれも exit 20。追加の合格・完読は確認していない。再送禁止。残る予約と記録は .workbench/spec-review/prefix-a2/gemini/state.json、対応は .workbench/spec-review/prefix-a2/review-response.md。遅着回答は後続候補としてのみ扱う。
- Phase A は仕様のみ。実装、実機での効果確認、全試験、最終品質ゲートは未実施。

## Phase B 実装

2026-12-17、計画どおり Codex GPT-6.3 Astra / medium。開始時の記録 SHA-256 と仕様合格コミットを照合し、仕様3点の差分なし。計画の全件検査は開始時119件成功、基点からの git diff --check も成功。以後 P・K・W は plan.md 記載のコマンド、個別試験は P にクラス名・メソッド名を付けて実行。合成入力、仮のホーム、偽時計、fake CLI のみ。

### S1 52818c951d363c5ea4e58a2b074f0a9317c56f51

4位置の正規化と LRU、比較不能・削除・リンク切替の扱い、常駐と無効化を実装。Command.test_daemon_resaves_and_switch で同内容再保存が none になる失敗を確認し、既存 history との名前衝突を修正後に成功。Settings.test_four_positions_and_sticky_changes では削除を見逃す失敗から保持へ修正し成功。P 41件成功。直前の変更を試す既存例は同内容再保存と区別できるよう実際の内容を変更。git diff --cached --check 成功、git-autocommit 後に親・ブランチと clean を確認。

### S2 f24d9042fbb043ee76c3ca647cf1c229a78d2ecd

最新要求の主系列・時刻・使用量を一走査で検査し、設定保留の解除をその回に限定。Patrol.test_reread_threshold の90%で none、test_latest_reread_only の重複や逆行等6例で誤って wake、test_reread_rechecked_before_reservation の使用量差で fake send に到達する失敗を順に確認し、各修正後に成功。test_four_conversations の窓外初回は既存仕様に合わせ独立した台帳で cold / outside_window を確認（miss は前回 early の場合のみ）。4会話とも初見・既知の両方で大量書込は保留、十分な再読で wake、窓外で予約なし。P 48件、K 42件成功。git diff --cached --check 成功、git-autocommit 後に親・ブランチと clean を確認。

### S3 8eb954e574e85d30412fe7f75bc6dae1d1848f78

Command.test_prefix_recheck_config_and_private_outputs で設定例の既定値が欠落している失敗を確認し、true を明記後に成功。README の判断順・対象・例・調査・API 条件・設定・限界・旧版復帰を設定例と照合。P 49件、K 42件、W 41件成功。型違反は終了値64。合成の設定値・パス・UUID が標準出力・エラー、台帳・JSONL に出ないこと、状態ファイルと既存の台帳形式を確認。git diff --cached --check 成功、git-autocommit 後に親・ブランチと clean を確認。

### 実装担当の受け入れ確認

S3 の HEAD で `python3 -B -m unittest discover -s . -p 'test_*.py'` 132件成功、`git diff --check 4a47d6163a1b4c7c081fef3b115f97e401657fd9 HEAD` 成功（いずれも exit 0）。仕様合格時点から仕様3点に差分なし、git status --short は空。ファイル移動・改名なし。未解決の試験失敗なし。既存の予約以降・配送・台帳は変更なし。実運用の効果、履歴消失時の過去の差、最終検査後の競合は未検証または保証外。最終品質ゲート、push、PR は未実施。仕様審査の追加回答は再送・再取得していない。

## Phase C 最終品質ゲート

2026-12-17、standard、第1回で合格。対象は 4a47d6163a1b4c7c081fef3b115f97e401657fd9 から 8eb954e574e85d30412fe7f75bc6dae1d1848f78 までの全差分と、仕様合格時から変更のない要件・設計・計画。審査前後で作業ツリーは clean、digest 一致。以下の相対パスは .workbench/final-quality-gate/prefix-a2/ が起点。

- Claude Opus 5.5 / medium（anthropic、subscription）は exit 0。attempts/01/review.json、review.meta.json、review.check.json。再検証 exit 0、4観点の確認完了。P0・P1・P2 は各0件。P3 は初見でリンク経由の設定が走査中に消えると巡回が中断し得る競合（keeper.py 516–518行）の1件。情報提供として未修正。
- attempts/01/tests/manifest.json と manifest.check.json は同一コミットで検証 exit 0。
  - `python3 -B -m unittest discover -s . -p 'test_*.py'` は exit 0。
  - `git diff --check 4a47d6163a1b4c7c081fef3b115f97e401657fd9 HEAD` は exit 0。
- 常設追加 Gemini 4 Neon は gemini: queue_timeout。送信済みで STALLED、実行と recover はともに exit 20。仕様側の遅着も recover のみ実行し、worktree_changed、queue_timeout、exit 20。両方とも回答未取得、完読未確認、後続候補なし。再送・放棄なし。各系列の gemini/state.json に予約を保持。
- 通常追加なし、再審査・外部原因分析なし。実運用での効果はマージ後に統括が確認する。
