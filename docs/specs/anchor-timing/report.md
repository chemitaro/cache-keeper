# Codex の起こし前の確認にかかった時間 — 報告

## レビュー記録

2026-12-18、standard の仕様レビュー（spec-review）第1回で合格。対象は `667c1f07ff2af46d6f586225c36fd668b2da949c` の `docs/specs/anchor-timing/` にある要件・設計・実装計画。

- 合否担当の Claude Opus 5.5 / high は P0、P1、P2、P3 が各0件。結果は `.workbench/spec-review/anchor-timing/round-1.json`。対象コミットと仕様3点を照合し、検証の終了値0、作業ツリーの変更なしを確認した。
- 常設枠の Gemini 4 Neon は本人確認が必要なため未取得（`HUMAN_VERIFICATION_REQUIRED`、終了値20、`not_sent`）。再送していない。追加審査の取得は合格条件に含めない。

実装・合成試験・費用の実測は Phase B に引き継ぐ。過去の遅延の原因は未確定。

## Phase B — S1 実装結果

2026-12-18、Codex GPT-6.3 Astra / medium。合格コミットと仕様3点の差分なし、記録の SHA-256 は追記前に `7e01773c2bcd654613cc8a4cf8363d0beb4146b0246dce18bde4494e0ab2be47` と照合した。S1 は `2569f2999d7ee9b02590f2bb4143b7cba9051fa5`。仕様変更なし。

- `keeper.py` に3段階×4区間を追加し、既存の集計と計測障害時の処理を再利用した。`test_codex_send.py`、`test_schedule.py` に合成試験を追加し、`README.md`、`docs/evaluation.md` に内訳の読み方を記した。
- `python3 -B -m unittest test_schedule.Events` は12キー不足で9件失敗後、16件合格。`python3 -B -m unittest test_codex_send.Patrol.test_patrol_timing` は候補の owners が0件で失敗後、候補5回、直前3回、配信4回で合格。基点の keeper.py をメモリ上に読み、追加の境界・加算失敗・時計失敗の3試験も内訳なし、障害の未発生で失敗することを確認した。
- `python3 -B -m unittest test_schedule test_codex_send test_keeper test_cost` は199件合格。例外時の区間、端数、別の持ち主、複数候補、履歴回復、計測障害と本処理例外の重複、台帳の pending と期限後の unknown、次回の独立性を確認。比較スクリプトは timing なし、従来11区間、23区間、混在で出力一致。
- `python3 -B -m unittest discover -s . -p 'test_*.py'` は開始時325件、S1 コミット後329件合格。`git diff --check 7532fb02f9f41178fde1e58e48639adf4ba8befd HEAD` は両方で終了値0。`git status --short` は空。

### 合成入力による費用と副作用の比較

`PYTHONPATH=. python3 -B .workbench/implement/anchor-timing/check.py`（作業用、Python 3.12.6）。同一プロセスで各版の ScheduleLog.run を通し、ファイル出力を JSON 化に置き換え、23区間を順に計2,000回、追加分は名前選択も含めた。1組予熱後、順序を交互に21組、外側の perf_counter_ns と終了行 UTF-8 長の差の中央値を計算した。

|対照|経過時間の増分|終了行の増分|
|---|---:|---:|
|計測導入前 32207f6 の空ループ|1.735208 ms|1,462 バイト|
|基点 7532fb0 の従来11区間のみ|0.958000 ms|816 バイト|

同じ合成巡回で基点と SQL 112件、lstat 17回、scandir 4回、open・fstat・解析各2回、偽 CLI 8回の順序・回数が一致。判断ログ1行、開始・終了行は計測値と所要時間を除いて一致した。実機の性能保証はなく、実送信・実環境の調査は行っていない。最終品質ゲートと公開は統括に引き継ぐ。

## Phase C — 最終品質ゲート

2026-12-18、合格コミット `2569f2999d7ee9b02590f2bb4143b7cba9051fa5`。基点からの全差分と仕様3点を対象に、機能、要件、試験、安全性の4観点で初回合格。Claude Opus 5.5 / medium は全観点を完了し、P0〜P3 は各0件。Gemini 4 Neon はプレビューで `unsafe_input`（終了値20）のため未送信・未取得。予約を取り消し、再送していない。

- `python3 -B -m unittest discover -s . -p 'test_*.py'` は終了値0。
- `git diff --check 7532fb02f9f41178fde1e58e48639adf4ba8befd HEAD` は終了値0。

実送信は行っていない。過去の遅延原因は未確定で、マージ後に統括が遅い巡回の内訳を確認する。
