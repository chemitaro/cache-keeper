## レビュー記録

### 2026-12-18 仕様レビュー

- standard、sdd。要件・設計・計画の合格コミットは `b5cf0c8c5c13f4420ca14ffee8c8c23f6d54cc90`。D1 の先頭からの変更は仕様3ファイルのみ。
- 主審 anthropic Claude Opus 5.5 / high。第1回の終了値0、検証済み pass。P0・P1・P2・P3 は各0件。結果は `.workbench/spec-review/agy/round-1.json`。再検証と作業ツリーの照合も一致した。
- 追加の google Gemini 4 Neon は UI_CONTRACT_MISMATCH で送信前に停止（終了20、not_sent）。キュー終了を確認し、再送なし。主審のみで判定した。
- 実機の列・型・種類別件数と Gemini 公式資料は仕様担当が確認した。主審は設計に記した観測と単価を前提に整合性と算例を確認した。未知行は数えて飛ばし、前の時刻を保つ。測れるのは完了 turn 間隔までで、API 別の使用量、寿命、費用、便益、推奨窓は不明。送信は無効を維持する。

## 統括による載せ替え（2026-12-18）

- spec-review 合格 b5cf0c8c5c13f4420ca14ffee8c8c23f6d54cc90 を、D1 の squash マージ後の main 40e0322912dc6561ca73e4aa836224dc583a1d53 に rebase した（be4152d と main の tree は同一 bf3dae6caa11bd5ac62974a75885999553d1128a）。
- 合格後の変更は plan.md の基点の記述2か所だけ。要件・設計・振る舞いの変更はない。

## Phase B 実装（2026-12-18）

Codex GPT-6.3 Astra / medium。開始時の記録 SHA-256 は依頼値に一致。git diff b5cf0c8 HEAD -- docs/specs/agy で基点2か所以外の差分なし。開始時の仮 HOME で計画の test_commands は240件成功、差分検査も終了0。以下 T は仮 HOME で python3 -B -m unittest test_measure_agy。各段階で codebase-memory-mcp cli --quiet index_repository と参照先確認、git status -sb、git rev-parse、git diff --cached --check と staged 差分確認、git-autocommit、親と作業ツリーの確認を実施。

### S1 b4347871cafc2a827d73ab8311a1052f75645ba1

T で selection の targets 未定義、checkpoint の wal 未定義、本体変更と空選択時の列不足を拒否しない失敗を順に確認し、各修正後1、2、3、4件成功。全役割・重複・除外、許可列、WAL 未反映と副ファイル不変を合成入力で確認。コミット後 clean。

### S2 5886d9b61a34ca53b042de81ed28219ec457f1e6

T で known_items 未定義、順序不正の5世代で10組を誤計上、欠測時 TypeError を順に確認し、各修正後5、6、7件成功。全下端±1ms、世代間の切断と会話の重複排除、5分・59分・24時間の算例も加え9件成功。コミット後 clean。

S3 の手引きは README と評価手引きの差分を設計 C、D に照合し、記載コマンドを仮 HOME で実行、単価を整数換算して再計算する。

### S3 e88cb880eca213269e9f123b464a2fb35926c5cf

- T の Measurement.test_cli_empty_and_repeat は stdout 空、test_cli_errors_are_fixed は引数付きで終了0を確認して各修正後に成功。権限拒否、通信・プロセス・ファイルアクセスの監査と入力不変を含め12件成功。Patrol 4件は既存挙動の確認で初回から成功。合成の単発・常駐、混在、再確認、未確定照会、verified の拒否を確認。keeper.py は変更なし。
- SQLite の時刻が不正 UTF-8 の TEXT で終了1となる反例を追加。数値以外を復号せず欠測として再開し、T 17件成功。README と docs/evaluation.md の手順・出典・条件は設計 C、D と照合。仮 HOME で python3 -B measure_agy.py の出力を検査し、python3 -B の整数換算で起こし2076、16326、30576、再読30000、読取1500、差28500を照合。公式条件は仕様時点の仮定。
- 最終 HEAD で仮 HOME の python3 -B -m unittest discover -s . -p 'test_*.py' は257件成功、git diff --check 40e0322912dc6561ca73e4aa836224dc583a1d53 HEAD は終了0、git status --short は空。ファイル移動・改名なし。実機記録取得、送信、アプリ起動、Gemini 再送なし。
- 実装の未解決事項なし。API 別使用量、寿命、実費、便益と有効化判断は計画どおり後続。最終品質ゲート・公開は統括へ引き継ぐ。

## Phase C 最終品質ゲート（2026-12-18）

- standard。基点 `40e0322912dc6561ca73e4aa836224dc583a1d53` から `e88cb880eca213269e9f123b464a2fb35926c5cf` までの全差分と要件・設計・計画を対象に、初回で合格。仕様審査後の変更は計画の基点2か所のみと再確認した。
- 主審は anthropic Claude Opus 5.5 / medium（subscription）。機能、要件充足、試験、安全性の4観点を完了し、P0〜P3 は各0件。審査と試験の検証は同一コミットでともに終了値0。仮 HOME での全テスト、基点からの差分検査も各0。
- 追加の Gemini 4 Neon は共有キューで送信前に UI_CONTRACT_MISMATCH（終了値20、not_sent）。仕様審査分も recover で未送信を確認し、いずれも再送なし。主審と試験で判定した。
- 証跡は `.workbench/final-quality-gate/agy/closure.md` に記録。実運用の確認はマージ後に統括が行う。送信は無効のまま。

## レビュー記録

### 2026-12-18 両測定の DB 読取改訂（Phase A）

- standard、sdd。基点 `6d2941b5d01e1b338869c9ac1c50d800217e6680`。両仕様の要件・設計・計画を固定した合格コミットは `91955124ea00208c08baee661e87969d582da0ff`。
- spec-review 第1回、anthropic Claude Opus 5.5 / high。合格。P0 0件、P1 0件、P2 0件、P3 3件。結果は `.workbench/spec-review/dbopen/round-1.json`。同じ SHA で再検証し、`round-1.check.json` と一致した。審査前後の作業ツリーと入力は不変。
- P3 は Antigravity の wal が接続中に作られた副ファイルも反映し得る点、ロック待機の既定値の表現、Codex AC5 と AC8 の副ファイルに関する表現差。参考として記録し、仕様は変更していない。
- 追加の google Gemini 4 Neon は UI_CONTRACT_MISMATCH で送信前に終了した。共通キューの結果は not_sent。未取得、再送なし。状態は `.workbench/spec-review/dbopen/gemini/state.json`。
- 基点からの git diff --check は成功。実装と試験は Phase B、最終品質ゲートは Phase C で行う。

### Phase B S1

- 開始時の照合と全260件成功は .workbench/implement/dbopen/start.md に記録。仕様差分なし。
- 6e78410a47f722b38dc1c21648d861861043f182。python3 -B -m unittest test_measure_codex.Inputs.test_wal_ownership test_measure_codex.Inputs.test_mtime_change_is_harmless は旧 immutable で採用0件と OSError、mode=ro と比較廃止・出力修正後は2件成功。SQL 検査追加時に試験側の引数名衝突を修正後、BEGIN 欠落で失敗を確認。明示的に開始・終了し python3 -B -m unittest test_measure_codex は22件成功。接続拒否・SELECT 中の例外・排他ロックは再試行なし。git diff --cached --check 成功、git-autocommit 後 clean。
- git-autocommit がメッセージ生成時に primary: codex / gpt-6-luna (low) と表示した。測定・試験からの送信はない。生成先の扱いを統括へ確認。
- 統括回答によりメッセージ生成は通常利用可。非送信は巡回と測定からの起こしに適用する。

### Phase B S2

- ac1895b10c0fdb9b1ae3ccbd685930fa080b72a1。python3 -B -m unittest test_measure_agy.Measurement.test_wal_turns test_measure_agy.Measurement.test_mtime_change_is_harmless test_measure_agy.Measurement.test_db_failures は旧 immutable で1 turn・0組、mtime 変化で例外、排他中も終了0。mode=ro と比較廃止で3件成功。
- python3 -B -m unittest test_measure_agy.Measurement.test_one_snapshot_across_queries_and_sessions は BEGIN なしで非対象1・turn 4・5分帯2組と混在。単一トランザクションで当回0・2・0、次回2・4・2。python3 -B -m unittest test_measure_agy は19件成功。git diff --cached --check 成功、git-autocommit 後 clean。
- 両測定で合成 WAL の確定追加・更新・削除と未確定更新、接続 URI、SQL 順序、許可列、close、本体・既存 WAL・入力・設定・台帳の内容と mtime を検査。SQLite 管理の -shm だけ比較対象外。移動・改名なし。

### Phase B S3 の照合方法

- git diff と git grep で両手引きの本体限定・変化拒否の旧説明を検査し、各 main の終了値、出力キー、失敗行と、接続前後の wal 判定を直接照合する。計画の全件試験と基点からの差分検査を行う。

### Phase B S3 と完了確認

- d5e980eb03d9ca98eed7e4ca21db336e5d448419。README.md と docs/evaluation.md の読取時点、出力、復旧を照合。git grep で旧説明なし（終了1）。git diff --cached --check 成功、git-autocommit 後の同一 HEAD で仮 HOME の python3 -B -m unittest discover -s . -p 'test_*.py' は264件成功、git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD は終了0、git status --short は空。
- 仕様レビュー P3 ① Antigravity の wal は接続直前と切断直後の論理和であり SQLite が作成した場合も含み得ると両手引きに明記。② ロック待機は Python sqlite3.connect の既定を維持し、固定の待機時間は約束しない。試験だけ timeout=0 で実際の排他競合を確認。③ Codex AC5 の非更新と AC8 の SQLite 自身の副ファイル管理を区別し、直接操作なし、-shm 更新と副ファイル作成の可能性を明記。
- 仕様・巡回・台帳の実装は変更なし。合成入力のみで実機未検証。Gemini の再送・回収操作なし。Phase B の未解決事項なし。最終品質ゲート、正本への記録反映、push、PR は統括側に引き継ぐ。

### Phase C 最終品質ゲート

- 合格コミットは `d5e980eb03d9ca98eed7e4ca21db336e5d448419`。standard の第1回で全4観点を確認。anthropic Claude Opus 5.5 / medium（subscription）は合格、P0〜P3 は各0件、未審査・未解決なし。通常の追加担当なし。
- `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD` は各終了0。審査と試験の検証も各終了0。証跡は `.workbench/final-quality-gate/dbopen/attempts/01/` の review.check.json と tests/manifest.json、tests/manifest.check.json。
- 追加の Gemini 4 Neon は共有キューで送信前に UI_CONTRACT_MISMATCH となり未取得。仕様審査分も recover で未送信を確認。再送なし。実運用の確認はマージ後に統括が行う。
