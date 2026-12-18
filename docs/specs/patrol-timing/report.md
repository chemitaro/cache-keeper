# 巡回の処理別の時間を残す — 報告

## レビュー記録

2026-12-18 に standard の仕様レビュー（spec-review）第1回で合格した。対象は `efeee3df2abadef3fef5c1574fd510099c661979` の要件・設計・実装計画。

|担当|結果|P0|P1|P2|P3|結果ファイル|
|---|---|---|---|---|---|---|
|合否担当 Claude Opus 5.5 / high|合格|0|0|0|0|`.workbench/spec-review/patrol-timing/round-1.json`|
|常設枠 Gemini 4 Neon|合格|0|0|0|0|`.workbench/spec-review/patrol-timing/gemini/spec-1.json`|

両結果とも対象コミットと仕様一式の一致を確認し、検証に成功した。Gemini の対象は仕様3点のみ。実装、合成試験、計測費用の実測はこのレビューに含まない。

## S1 実装結果

2026-12-18、Codex GPT-6.3 Astra / medium。仕様合格時の HEAD と記録の SHA-256（`1a57459d0ffd9808c9214264c19ce46258e3da38466475650cc207dda3b31d88`）を照合した。仕様変更なし。親は仕様合格コミット。実装は `83bc81496cbcb69ffbc727a1f911c98e577d9e2f`（feat: 巡回ログに処理別の時間を記録）。

- `keeper.py` で常駐の一巡だけ11区間と CPU を計測し、計測障害時は追加項目全体を省く。SQL、取得順、送信条件、取引境界は維持した。
- `test_schedule.py`、`test_codex_send.py` で偽時計、合成 SQLite、fake CLI を用いた。仮の HOME で実行し、実機の設定・DB・ログ・送信・常駐には触れていない。
- `README.md`、`docs/evaluation.md` で省略とゼロ、内数、単位を説明。集計スクリプトは変更なし。

### 検証

- 開始時と実装後に `python3 -B -m unittest discover -s . -p 'test_*.py'` を実行。312件から325件になり、ともに成功した。実装後の `python3 -B -m unittest test_schedule test_keeper test_prefix_change test_codex_send test_compact` は218件成功。
- `python3 -B -m unittest` に個々のテストを指定して変更前の失敗と実装後の成功を確認した。`test_schedule.Events` の `test_empty_and_failed_read` は timing 欠落、`test_history_and_recheck` は roles が0回、`test_batch_totals_and_rounding` は commit と出力が0回、`test_codex_send.Patrol.test_patrol_timing` は codex_history が0回だった。`test_timing_failure_drops_only_optional_fields` は計測例外の伝播と不正値の記録、`test_transaction_probe_failure_preserves_commit` は取引状態の参照例外の伝播を再現した。
- 33件で commit 2回・出力33回。重複、送信前後、未決着、履歴の途中終了、印の再照会、取引失敗、出力失敗、計測障害と本処理障害の重なり、次回のリセットを確認した。合成の不正 JSON に対し計測障害の有無で SQL トレース・診断・既存終了項目が一致した。`test_schedule.Guide.test_evaluation_sample_matches_documented_output` では手引きの合成例の finish 4行のうち0、4、2行に timing を付け、壊れた行を維持して同じ集計の標準出力が見本と一致した。
- `git diff --check 32207f6ad794622ba2493327dda31ca3757cedcd HEAD` は開始時と S1 コミット後とも終了値0。`git diff --cached --check`、`git-autocommit` 成功。コミット後の `git status --short` は空。

### 費用

Python 3.12.6。同一プロセスで旧版と実装版の ScheduleLog.run を各1回予熱し、順番を交互に21組計測した。ファイル出力はメモリ上の JSON 化に置換し、区間2,000回と空ループを比較した。追加時間の中央値は 1.607416 ms、最終組の終了行は UTF-8 で657バイト増。目安の20 ms と2 KiB 以内。実環境の待ち時間や遅延原因は未確認。次は統括の Phase C で最終品質ゲートを行う。

```sh
python3 -B - <<'PY'
import json, statistics, time, types, sys, subprocess
import keeper
old = types.ModuleType("baseline")
sys.modules["baseline"] = old
exec(subprocess.check_output(["git", "show", "efeee3df:keeper.py"]), old.__dict__)
def empty(*args, **kw):
    for i in range(2000):
        pass
    return 0
def measured(*args, **kw):
    for i in range(2000):
        with keeper.measured(keeper.PatrolTiming.sections[i % 11]):
            pass
    return 0
def sample(module):
    lines = []
    log = module.ScheduleLog(types.SimpleNamespace(orca_cli="fake"), None, lambda: 0)
    log.write = lambda event, **kw: lines.append(json.dumps(dict(event=event, **kw)).encode())
    start = time.perf_counter_ns()
    log.run(0, 0)
    return time.perf_counter_ns() - start, len(lines[-1])
old.run_once, keeper.run_once = empty, measured
sample(old), sample(keeper)
diffs = []
for i in range(21):
    order = (old, keeper) if i % 2 == 0 else (keeper, old)
    pair = {m: sample(m) for m in order}
    diffs.append(pair[keeper][0] - pair[old][0])
print(statistics.median(diffs)/1e6, pair[keeper][1]-pair[old][1])
PY
```

## Phase C 最終品質ゲート

2026-12-18、`83bc81496cbcb69ffbc727a1f911c98e577d9e2f` で第1回合格。仕様3点は仕様レビュー合格時と同一。Claude Opus 5.5 / medium が機能、要件の充足、試験、セキュリティの4観点をすべて確認し、P0〜P3 は各0件。追加の Gemini 4 Neon は送信前の入力検査で `unsafe_input`（終了値20）となり未取得。予約を取り消し、再送しなかった。

- `python3 -B -m unittest discover -s . -p 'test_*.py'` は終了値0。
- `git diff --check 32207f6ad794622ba2493327dda31ca3757cedcd HEAD` は終了値0。
- 合成データと偽 CLI で確認した。実環境で遅い巡回の内訳はマージ後に統括が確認する。
