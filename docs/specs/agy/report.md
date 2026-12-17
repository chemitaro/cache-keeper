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
