# 記録の評価の手引き

cache-keeper の判断の記録 `stage1.jsonl`、巡回の記録 `schedule.jsonl`、台帳 `keeper.sqlite3` を使って、1週間の動きと旧版との違いを評価する手順です。場所は既定で `~/.local/state/cache-keeper/`（`--state-dir` で変えた場合はそのディレクトリ）です。

## 処理別の時間の読み方

常駐の `schedule.jsonl` で、長かった巡回の `finish` にある `timing` を見ます。旧版や計測障害でこの項目がない回は未計測です。下の比較スクリプトはこの項目を使わず、新旧が混ざっても同じ基準で集計します。

常駐では主巡回の `finish.codex_submitted` が専用スレッドに渡す予定の候補数です。0 は配信確認だけを表します。後続の `finish.codex_offpath` のうち、内側の `scheduled_ms` と `tick_ms` が元の巡回と一致するものを探します。完了後に一度だけ付き、終了や再起動で未回収なら欠測です。起動できなかった場合は終了値1、呼び出し0です。

`codex_offpath` の `duration_ms`、`exit_code`、`cli_calls`、`cli_ms`、`retries`、`budget_exhausted`（0か1）、`timing` は専用側の分です。主巡回の `timing` で照合回数が0でも、専用側の同名区間を確認します。CLI の上限は元の巡回と共有します。並行区間のプロセス CPU 時間は重なるので合算できません。計測失敗時はその側の `timing` が欠けます。

各区間の `count` は処理に入った回数で、早期終了や失敗、送信直前の再検査も含みます。`total_ms` は経過時間の合計、`max_ms` は最長の1回です。例えば `turns` が200回で合計40,000 ms、最大35,000 ms なら、1回に時間が集中しています。未実行は3項目とも0です。合計と最大はそれぞれ集計後にミリ秒未満を切り捨てます。

| 区間 | 対象 |
|---|---|
| `history` | 履歴の確認全体 |
| `turns`、`mark` | 履歴のうちターンの逐次取得と判定、圧縮の印の検索。印の再照会は最初の検索と合わせて1回 |
| `codex_history`、`codex_recovery` | 履歴のうち Codex の完了順の検証、送信済みの照合 |
| `roles`、`prefix` | 役割の確認、起動根拠と設定の確認 |
| `codex_anchor`、`codex_resolve` | Codex の候補時と送信直前の照合、未決着分と送信後の配信確認・台帳更新 |
| `ledger_commit`、`stage1_flush` | 台帳の取引を確定する試行（失敗時の後始末を含む）、判断ログ1行ずつの書き出し |

`ledger_commit` は `codex_resolve` と重なることがあります。履歴の内数や計測外の処理もあるので、区間の総和は `duration_ms` と一致しません。`timing.cpu_ms` は子プロセスや待ち時間を除いた本プロセスの CPU 時間（ミリ秒）です。巡回時間との差だけでは待ちの原因は分かりません。CLI の待ち時間は従来の `cli_ms` で確認します。

Codex の確認に時間がかかったら、以下の接頭辞と処理名を組み合わせて `timing` 直下の値を読みます。

| 接頭辞 | 段階 | 親区間 |
|---|---|---|
| `codex_candidate_` | 候補を選ぶとき | `codex_anchor` |
| `codex_pre_send_` | 送信直前の予約前 | `codex_anchor` |
| `codex_resolve_` | 未決着分と予約後の配信確認をまとめたもの | `codex_resolve` |

- `owners` はスレッドごとの持ち主の照会から全件取得までです。例えば `codex_pre_send_owners.max_ms` が 70000 なら、送信直前の照会のうち最長の1回が70秒です。
- `journal` は履歴の取得（SQL 4本で1回）です。再検査のための取得も数えます。
- `paths` は日付階層をたどってファイルの一覧を作る処理全体で1回です。
- `events` は開いたファイルを読み、解析する処理で1回です。予約後に再解析した分は配信確認に入ります。

一覧や解析結果を再利用した分は数えません。例えば未決着分の確認で先に一覧を作ると、候補時の `paths` は未実行（3項目とも0）になり得ます。旧行で内訳のキーがなければ未計測です。内訳は親の一部なので合算せず、最大値同士も別の呼び出しの場合があるため差し引きません。処理ごとの CPU 時間や待ちの原因、対象の会話は特定できません。

## 前提

- 記録は巡回ごとに `stage1.jsonl` へ UTF-8 で追記します。1判断1行で、自動では削除しません。本文や CLI の出力は含みません。
- `stage1.jsonl` と SQLite の台帳は別々に書きます。異常終了した巡回（終了値 `1` など）があれば、件数と末尾の行が完全かを確かめます。常駐の巡回は判断を最大32件ずつまとめて確定するので、強制終了ではその分の行が欠けることがあります。
- `schedule.jsonl` は常駐だけが書き、手動の実行や旧版は書きません。
- 記録や CLI の出力は外部に配布しません。

### 遅れて確定する Codex の判断

`stage1.jsonl` は後続の巡回が先に書かれることがあります。`tick_ms` と `at_ms` で観測順を確かめます。`codex_busy` は前の組の処理中か排他競合、`codex_late` は期限切れ、`codex_cancelled` は中止で、いずれも結果は `observe` です。`codex_not_sent` は予約後の未送信で結果は `not_sent` です。4理由とも窓内の保留に数えます。

確認中の仮行は台帳だけに残ります。次の照会で、未確定の観測や予約後の未送信を調べます。強制終了で残った仮行は再開されず、確定済みでもログ追記前の停止で欠測し得ます。実際の送信は `attempts` と `sends` を照合します。受付情報の欠落だけでは未送信と判断できません。

```sh
sqlite3 -readonly "$HOME/.local/state/cache-keeper/keeper.sqlite3" <<'SQL'
SELECT d.rowid,d.at_ms,d.reason,d.result,a.cost_ms,a.result,w.state
FROM decisions d LEFT JOIN attempts a USING(session_id,epoch,updated_ms)
LEFT JOIN codex_wakes w USING(session_id,epoch,updated_ms)
WHERE d.reason IN ('codex_checking','codex_not_sent') ORDER BY d.rowid;
SQL
```

## stage1.jsonl の項目

時刻はすべて Unix ミリ秒、分は小数を含みます。値が分からない、取得できない、対象外のときは `null` です。

| 項目 | 意味 |
|---|---|
| `tick_ms`、`at_ms`、`updated_ms` | 巡回の実際の開始、判断、会話の最後の更新の時刻 |
| `scheduled_ms` | 常駐の巡回の予定の時刻（300000の倍数）。手動の実行と旧版の行にはない |
| `session_id`、`epoch` | 会話（接頭辞なし）と世代。`/clear` をまたいで照合しない |
| `state` | 会話の状態（`working`、`blocked`、`waiting`、`done`） |
| `provider` | 提供元（`claude`、`codex`、`antigravity`） |
| `role` | 役割。`home`（bot の Home）、`waiting`（稼働中の直属 worker を待つ統括）、`finished`（最新の依頼が completed/failed の worker）、`open`（依頼中の worker）、`former`（元統括）、`bot`（bot の別室）、`chat`（その他） |
| `a`、`b`、`c` | 実作業、更新、最新の完了 turn からの分。`c` は起こしの応答やまとめも含む。未来の時刻なら負 |
| `window_clock` | 窓の判断に使った時計。Claude と Codex は `completed`（最新の完了 turn）、Antigravity は `updated`（更新）。この項目のない行は窓の時計を更新に限っていた旧版の行 |
| `window_ms` | `window_clock` の起点の時刻。Claude と Codex は最新の完了 turn の時刻、Antigravity は `updated_ms`。分からなければ `null` |
| `window_in_range` | 更新時刻が有効で、採用した時計の経過が設定の窓（`start` 以上 `end` 未満）の中か。分からなければ `false`。状態や送信の可否とは独立 |
| `compacted` | 最後の圧縮の印が最後の実作業より新しい（まとめ後未使用）か。不明は `null` |
| `mark_ms` | 最後の圧縮の印の時刻 |
| `hint` | 観測時に `agent read --limit 1` の末尾が利用者の `/compact` か。判断には使わない。`done` で停止中でない会話を、`send` が true でないときだけ調べる |
| `streak` | 連続した照合済みの起こし応答の数。観測だけでは増えない。実作業でリセット |
| `warning` | 26回目以降の窓での worker の再確認の結果。`live_worker`、`no_live_worker`、`unavailable`、未実施は `null` |
| `action`、`reason` | 元の判断（`wake`、`sleep`、`none`、`miss`、`cold`）と理由（`home`、`workers`、`compacted`、`early`、`outside_window`、`not_done`、`bot_inactive`、`time_unknown`、`receipt_unknown`、`prefix_changed`、`prefix_unknown`、`api_unknown`、`api_expired`、`daily_limit` など）。`early`・`outside_window` は `window_clock` の時計で決まる。`prefix_changed` はキャッシュの先頭に関わる設定（Claude Code の設定ファイルと MCP の設定）が、記録に残る最後の描き直し（指示の読み込みかリクエストの形の記録の新しい方）より後に更新された、`prefix_unknown` はそれを確かめられなかったため送らなかった行。`api_unknown` は Claude の記録で最後の呼び出しと応答を確かめられなかった、`api_expired` は最後の呼び出しから60分以上たっていたため送らなかった行（README の「Claude の呼び出しの確認」）。どれも `action` は `none`、元の判断の理由は残らない |
| `control` | 適用した制御（`excluded`、`coord_pulse`、`always`）。なしは `null`。`prefix_changed`・`prefix_unknown`・`api_unknown`・`api_expired`・`daily_limit` の行でも適用した制御のまま |
| `effective` | 制御を適用した後の判断 |
| `in_window` | `b` が設定の窓（`start` 以上 `end` 未満）の中か。Claude でも更新の時計のままで、旧版の行と比べるために残す |
| `miss` | 同じ更新（`session_id`・`epoch`・`updated_ms`）の前回の判断が `early` で、今回が上端以降のときだけ1度真。`early` と上端は採用した時計で決まるが、単位は更新のままなので、更新をまたいだ見逃しは数えない（後述の実効窓で数える）。初見の古い更新、窓を見た後、既に報告した窓外は `action` が `cold` |
| `safety` | 送信前の安全確認。`ok`、`unsafe_c`（`c` が0分以上60分未満でない）、`worker_unknown`（再確認不能） |
| `result` | 処理結果。観測だけなら `observe`。送信時は `sent`、`pending`、`unknown`、`limit` など |
| `send_ms`、`send_c` | 送信の直前に `c` を取り直したときだけ付く、その確認時刻と `c`。送信の直前の先頭の検査（`prefix_changed`・`prefix_unknown`）で止めた行には付かず、呼び出しの検査（`api_unknown`・`api_expired`）で止めた行には付く。実際の送信時刻は台帳の `sends` を見る |

## 圧縮候補の観測

既定は無効です。`send=false` のまま設定に `"compact_observe": true` を加え、次巡以降の `stage1.jsonl` を調べます。手動・常駐とも Claude の chat の最終判断について、上から最初に一致した行だけに `compact` が付きます。

| 条件 | `compact.trigger` |
|---|---|
| `action=miss`（同じ会話・世代・更新の前回が `early`） | `miss` |
| `action=none` かつ `result=observe` で右記の理由 | `reason` の値。 `prefix_changed`、`prefix_unknown`、`api_expired`、`api_unknown`、`daily_limit`、`cost_over`、`cost_unknown_streak`、`cost_clock`、`role_changed`、`role_unknown`、`worker_unknown`、`dispatch_unknown`、`recent_input`、`input_unknown`、`work_unknown` |
| `effective=wake` で右記の結果 | `result` の値。 `limit`、`expired`、`unsafe_c` |
| `action=sleep`、`effective=sleep`、`reason=idle` | `idle` |

初見や繰り返しの `cold`、単に送信を無効にした起こし、配送済みや未確定の行は含みません。追加照会は対象行だけで、読取時間ぶん後続の判断時刻が進むことがあります。

- `reasons` は拒否理由をすべて含み、空のときだけ `candidate=true` です。役割・状態などの不適格は `ineligible`。Home や稼働中の直属の配下がいる親も停止・除外などの制約を受けます。`always` は圧縮条件を緩めません。
- `input_age_ms` は同世代の最新の本人入力（host または device）から判断までのミリ秒です。900000 未満は `input_recent`、読取失敗や不明は `input_unknown`。入力中の `typing` と待ち行列ありの `queued` は両方とも明示的に false の場合だけ通ります。不明は `null` で、現在は必ず `typing_unknown` と `queue_unknown` が付きます。
- `compact_cost`（圧縮費用）と `next_upper`（圧縮後の次回利用上限）の合計が `plain_lower`（未圧縮の次回利用下限）以上なら `not_cheaper` です。単位は 10⁻⁸ 米ドル相当。現在は比較根拠がなく三額とも `null`、`cost_unknown` なので候補はゼロです。

次の例はファイル全体の評価件数、候補件数、きっかけと拒否理由の件数を示します。保留は巡回ごとに数え、1件に複数の理由が付きます。固有会話数や節約額は求められません。

```sh
python3 -IB - "${1:-$HOME/.local/state/cache-keeper/stage1.jsonl}" <<'COMPACT'
import json, sys
from collections import Counter

triggers, reasons = Counter(), Counter()
candidates = 0
with open(sys.argv[1], encoding="utf-8") as rows:
    for line in rows:
        item = json.loads(line).get("compact")
        if item is not None:
            triggers[item["trigger"]] += 1
            reasons.update(item["reasons"])
            candidates += item["candidate"]
print(json.dumps(dict(evaluated=sum(triggers.values()), candidates=candidates,
                      triggers=triggers, reasons=reasons)))
COMPACT
```

観測は圧縮を送らず、起こしの判断、日次24回の上限、週次費用による停止も変えません。`compact_observe` を false に戻すか削除すると次巡から追記が止まり、過去行は残ります。旧版に戻す前にはキーを削除します。

## 1週間の集計

最初の `tick_ms` から7日間を切り出して数えます。Codex の完了窓は18〜24分に固定し、それ以外の窓の値は設定の `start`・`end`（既定 53・59）に合わせます。

- **窓の見逃し**：更新の時計による従来の集計で、旧版と比べるために残します。分母は、同じ `session_id`・`epoch`・`updated_ms` で窓の前（`b < start`）と上端以降（`b >= end`）の両方が見えた休みです。途中で更新された休みや、観測の始めか終わりで切れた休みは除きます。分子は、そのうち窓内を1度も見なかった休みです。分母が0なら評価できません。
- **実効窓の見逃し**：新版が実際に使った時計による集計です。`window_clock` のある done の行（`bot_inactive` を除く）を、`provider`・`session_id`・`epoch`・`window_clock`・`window_ms` の組ごとにまとめ、`at_ms − window_ms` が設定の窓の前・中・後のどれかを求めます。分母は前と上端以降の両方が見えた組、分子はそのうち窓内を1度も見なかった組です。更新だけが進んでも Claude の組は分かれないので、従来の集計では除かれる、更新をまたいだ見逃しも数えます。窓内の行が下記の役割・本人入力、先頭・呼び出し、日次上限の保留だけだった組は見逃しに数えず、「窓内の保留だけ」として別に数えます。
  - `window_clock` のない旧版の行は「旧行」、世代・`b`・`window_ms` が欠けた行や、`window_ms` が判断の時刻より後の行は「欠測・不正」として別に数え、補いません。旧行だけ、または分母が0なら評価不能です。
  - 設定の `start`・`end` が一定で、収集が途中で欠けていない区間で比べます。版の切替や設定の変更をまたぐ区間、記録が欠けた区間（「旧版との比較」の欠落）は改善の根拠に使いません。
- **手掛かりの見落とし・誤検出**：`compacted` と `hint` が両方とも既知の行だけを使います。見落としは「印ありで手掛かりなし」、分母は印あり。誤検出は「手掛かりありで印なし」、分母は手掛かりあり。
- **抑止と上書き**：`control` がある行で、`wake` → `none` は抑止、`wake` 以外 → `wake` は上書きです。`reason` が `prefix_changed`・`prefix_unknown`・`api_unknown`・`api_expired`・`daily_limit` または下記の役割・本人入力の保留の行は `action` も `none` になるので、制御の抑止・上書きに数えず、理由ごとに別に数えます。
- **役割と本人入力による保留**：初回と予約前に、委任不明は `dispatch_unknown`、直属の配下の状態不明は `worker_unknown` です。送信候補だけ一覧を取り直し、取得失敗や所属消失は `role_unknown`、停止や役割の変化で送れなくなれば `role_changed` です。追加読取も256回・180秒の巡回予算に含み、超過時は終了値1で打ち切ります。重複・日次上限の確認後、同世代の host/device 入力が予約直前の0〜60,000 ms 前なら `recent_input`、時刻や由来が判別不能、未来、時計逆行、読取失敗なら `input_unknown` が優先です。`typedBy` なし・null と、本人以外を示す空でない文字列の `by` は除きます。
- **数え方**：この6理由は初回の `role` と `control` を残し、`action` と `effective` が `none`、`result` が `observe` です。`send_ms` と `send_c` は算出後だけ付きます。週次の理由別件数と両集計の「窓内の保留だけ」に含め、送信や予約には数えません。保留だけなら終了値0です。
- **日次上限による保留**：`daily_limit` は同じ会話の当日の予約が24件以上で止めた行です。`send_ms` と `send_c` が付き、`effective` は `none`、`result` は `observe` です。週次集計では理由別に独立して数えます。両集計とも、窓内が `daily_limit` だけの組も「窓内の保留だけ」に含め、見逃しに含めません。予約数は配送件数や token 費用を示しません。
- **先頭の変更と呼び出しによる保留**：`reason` が `prefix_changed`・`prefix_unknown`・`api_unknown`・`api_expired` の行の数です。`api_unknown` が続けば、記録の形の変化や、従来の形の会話で更新の時計が窓の外にあることを疑います。会話ごとに続く期間と、`prefix_unknown` の割合も確かめます。`prefix_unknown` が多ければ参照先（`--claude-dir`、`--claude-json`）や記録の形の変化を疑います。`prefix_changed` は設定の無関係な編集でも起き（過剰な抑止）、描き直しの記録だけで基準が進むと設定の変更を見逃します。抽出した会話の内訳を README の「保留が続くとき」の手順で確かめ、説明できない抑止は別に数えます。
- **完了時計だけ窓内**：`c` は窓内だが `b` は窓の前という行の数です。新版の Claude ではこの行も窓内として判断します。
- **巡回の欠落**：`tick_ms` の間隔が5分より大きく空いていないかを確かめます。常駐では次の「旧版との比較」のスクリプトで、`schedule.jsonl` の飛ばし、予定の空白、終了のない開始を数えます。
- `open` で `180 <= a < 480` の窓内の行は、`idle` を長くする案と比べるための材料です。判断は設定の `idle` のままです。

次の例は分子と分母を表示します。場所は第1引数、窓は環境変数 `START`・`END` で変えられます。保留の行数は最後の `Counter` に理由ごとに出ます。

```sh
python3 -IB - "${1:-$HOME/.local/state/cache-keeper/stage1.jsonl}" <<'PY'
import collections, json, os, sys
start_min = float(os.environ.get("START", 53))
end_min = float(os.environ.get("END", 59))
HOLDS = ("prefix_changed", "prefix_unknown", "api_unknown", "api_expired", "daily_limit",
         "worker_unknown", "dispatch_unknown", "role_unknown", "role_changed",
         "recent_input", "input_unknown", "codex_pending", "codex_cache_streak",
         "codex_busy", "codex_late", "codex_cancelled", "codex_not_sent",
         "codex_evidence", "cost_over", "cost_unknown_streak", "cost_clock")
spells = collections.defaultdict(set)
windows = collections.defaultdict(set)
counts = collections.Counter()
first = None
with open(sys.argv[1], encoding="utf-8") as f:
    for line in f:
        r = json.loads(line)
        first = first or r["tick_ms"]
        if r["tick_ms"] >= first + 7 * 86400000:
            break
        if r["state"] != "done" or r["reason"] == "bot_inactive":
            continue
        if r["epoch"] and r["b"] is not None:
            key = r["session_id"], r["epoch"], r["updated_ms"]
            spells[key].add("in" if r["in_window"] else "pre" if r["b"] < start_min else "post")
        m, h = r["compacted"], r["hint"]
        if m is not None and h is not None:
            counts["印あり"] += m
            counts["見落とし"] += m and not h
            counts["手掛かりあり"] += h
            counts["誤検出"] += h and not m
        if r["reason"] in HOLDS:
            counts[r["reason"]] += 1
        elif r["control"]:
            counts[r["action"], r["control"], r["effective"]] += 1
        if r["in_window"]:
            counts[r["action"], r["safety"]] += 1
        lower, upper = (18, 24) if r.get("provider") == "codex" and r.get("window_clock") == "completed" else (start_min, end_min)
        if (r["c"] is not None and lower <= r["c"] < upper
                and r["b"] is not None and r["b"] < lower):
            counts["完了時計だけ窓内"] += 1
        if "window_clock" not in r:
            counts["旧行"] += 1
            continue
        w = r["window_ms"]
        if (r["window_clock"] not in ("completed", "updated") or not r["epoch"]
                or r["b"] is None or type(w) not in (int, float)
                or not 0 < w <= r["at_ms"]):
            counts["欠測・不正"] += 1
            continue
        age = (r["at_ms"] - w) / 60000
        key = r["provider"], r["session_id"], r["epoch"], r["window_clock"], w
        held = r["reason"] in HOLDS
        lower, upper = (18, 24) if key[0] == "codex" and key[3] == "completed" else (start_min, end_min)
        windows[key].add("pre" if age < lower else "post" if age >= upper
                         else "held" if held else "in")
full = [s for s in spells.values() if {"pre", "post"} <= s]
print("見逃し / 通過", sum("in" not in s for s in full), "/", len(full))
full = [s for s in windows.values() if {"pre", "post"} <= s]
if full:
    print("実効窓の見逃し / 通過", sum(not s & {"in", "held"} for s in full), "/", len(full),
          "窓内の保留だけ", sum("held" in s and "in" not in s for s in full))
else:
    print("実効窓の見逃し 評価不能")
print("実効窓の対象外 旧行", counts.pop("旧行", 0), "欠測・不正", counts.pop("欠測・不正", 0))
print(counts)
PY
```

台帳の日ごとの件数は README の「台帳 keeper.sqlite3」の読み方に加えて、次でも確かめられます。

```sh
sqlite3 -readonly "$HOME/.local/state/cache-keeper/keeper.sqlite3" <<'SQL'
SELECT date(at_ms/1000,'unixepoch','localtime'),action,reason,result,count(*)
FROM decisions GROUP BY 1,2,3,4;
SELECT date(sent_ms/1000,'unixepoch','localtime'),kind,count(*)
FROM sends GROUP BY 1,2;
SELECT result,count(*) FROM attempts GROUP BY result;
SQL
```

順に、巡回ごとの判断の数、照合できた入力の数、累積の応答の状態です。キャッシュの命中を示す数ではありません。`pending` は次の照会で確定しうるので、確定数を過去の `decisions.result` から推定しません。

## 巡回の記録 schedule.jsonl の項目

1行が1つの事象です。時刻は Unix ミリ秒、`scheduled_ms` は予定の時刻（300000の倍数）です。

| `event` | 項目 |
|---|---|
| `start` | `tick_ms`（実際の開始時刻。設定を読む前に書き、その巡回の判断の行の `tick_ms` と同じ） |
| `finish` | 同じ `tick_ms`、`duration_ms`（開始から終了までの単調時計の差）、`exit_code`、`cli_calls`、`cli_ms`、`retries`、`budget_exhausted`。排他の競合（`75`）は CLI を呼ばない |
| `skip` | `reason` が `overrun`（前の巡回が予定を越えた）か `delayed`（睡眠や時計の前進で予定を過ぎた）、`count` が正の整数。`scheduled_ms` から300000ずつ `count` 回の予定を飛ばした。開始時刻や所要時間はない |

## 旧版との比較

### 指標

旧版と新版で共通に `stage1.jsonl` から求める指標と、新版だけが `schedule.jsonl` から求める指標を分けます。

- 共通：判断の行の `tick_ms` ごとの開始差、`max(at_ms) − tick_ms`（一巡の所要時間の下限。終了時刻を含まない）、続く2つの巡回の両方で判断された会話の `at_ms` の間隔（判断間隔）と、そのうち360秒以上の数、窓の見逃しと実効窓の見逃し（1週間の集計と同じ定義）。実効窓は `window_clock` のある行だけで求めるので、旧版の記録では評価不能です。
- 新規：予定の数、実開始差、実開始の遅れ（`tick_ms − scheduled_ms`）、所要時間（`duration_ms`）、CLI の待ち時間（`cli_ms`）、終了値ごとの数、予算切れと再試行の数、飛ばし（`overrun`・`delayed`）の数。所要時間は全試行と、判断の行がある正常終了（`exit_code` が `0`）の回を分けます。

欠測は値を補わずに数えます。

- 解釈できない行、必要な時刻のない行は「壊れた行」として数え、集計から除きます。
- `start` の後に同じ `tick_ms` の `finish` がない回は「対応しない開始」です。強制終了か記録の欠落で、成功に数えず、所要時間にも入れません。前の `start` のない `finish` は「対応しない終了」です。
- 先頭の予定から最後の予定までの300000刻みのうち、`start` にも `skip` にもない予定は「予定の空白」です。常駐が止まっていた、記録が欠けたなどを示します。
- 予定がそれまでの最大の予定以下に戻った行は「逆行」です。再起動をまたぐ時計の逆行などで、評価から分けて扱います。送信の重複は台帳で防ぎます。
- 判断間隔は、続く2つの巡回の両方に現れた会話だけで求めます。片方にしか現れない会話は継続して観測できていないので数えません。

### 比較の条件

導入後に、会話の数、負荷、送信の設定、利用者の操作のない時間がそろった期間を旧版と新版で選び、それぞれ連続12予定以上（新版は予定の空白を含めて12以上）を比べます。両版の開始差と所要の下限、判断間隔の中央値と最大、360秒以上の判断間隔の数、失敗（終了値 `1`・`64` など）、欠落（対応しない開始、予定の空白、壊れた行）、飛ばし、窓の見逃しを報告します。

- 窓の前後を両方見た休みが1つもなければ、窓の見逃しは評価不能です。
- 窓の見逃しや欠落が1件でもあれば、改善の完了とは扱いません。原因を確かめてから期間を取り直します。
- 評価の範囲の最後の巡回が実行中なら、終わりの時刻（`TO_MS`）をその前にします。
- 実機での評価は配備した後に別に行います。試験は launchd、実際のデータ、実際の送信を使いません。

### 集計のスクリプト

第1引数に `stage1.jsonl`、第2引数に `schedule.jsonl` を渡します。旧版の記録は第1引数だけで、共通の指標だけを表示します。範囲は環境変数 `FROM_MS`・`TO_MS`（Unix ミリ秒、終わりを含まない。判断の行は `tick_ms`、巡回の記録は `scheduled_ms` で選ぶ）、窓は `START`・`END` で変えられます。

```sh
python3 -IB - "$HOME/.local/state/cache-keeper/stage1.jsonl" "$HOME/.local/state/cache-keeper/schedule.jsonl" <<'EVAL'
import collections, json, os, statistics, sys
INTERVAL = 300000
lo = int(os.environ.get("FROM_MS", 0))
hi = int(os.environ.get("TO_MS", 2**63))
start_min = float(os.environ.get("START", 53))
end_min = float(os.environ.get("END", 59))

def rows(path, *keys):
    good, broken = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                r = None
            if isinstance(r, dict) and all(type(r.get(k)) is int for k in keys):
                good.append(r)
            else:
                broken += 1
    return good, broken

def show(label, values):
    if values:
        print(label, "中央値 %.1f秒 最大 %.1f秒"
              % (statistics.median(values) / 1000, max(values) / 1000))
    else:
        print(label, "欠測")

decisions, broken = rows(sys.argv[1], "tick_ms", "at_ms")
ticks = collections.defaultdict(dict)
spells = collections.defaultdict(set)
windows = collections.defaultdict(set)
legacy = invalid = 0
for r in decisions:
    if not lo <= r["tick_ms"] < hi:
        continue
    ticks[r["tick_ms"]][r.get("session_id")] = r["at_ms"]
    if r.get("state") != "done" or r.get("reason") == "bot_inactive":
        continue
    if r.get("epoch") and r.get("b") is not None:
        key = r.get("session_id"), r["epoch"], r.get("updated_ms")
        spells[key].add("in" if r.get("in_window")
                        else "pre" if r["b"] < start_min else "post")
    if "window_clock" not in r:
        legacy += 1
        continue
    w = r.get("window_ms")
    if (r["window_clock"] not in ("completed", "updated") or not r.get("epoch")
            or r.get("b") is None or type(w) not in (int, float)
            or not 0 < w <= r["at_ms"]):
        invalid += 1
        continue
    age = (r["at_ms"] - w) / 60000
    key = r.get("provider"), r.get("session_id"), r["epoch"], r["window_clock"], w
    held = r.get("reason") in ("prefix_changed", "prefix_unknown", "api_unknown", "api_expired", "daily_limit",
         "worker_unknown", "dispatch_unknown", "role_unknown", "role_changed",
         "recent_input", "input_unknown", "codex_pending", "codex_cache_streak",
         "codex_busy", "codex_late", "codex_cancelled", "codex_not_sent",
         "codex_evidence", "cost_over", "cost_unknown_streak", "cost_clock")
    lower, upper = (18, 24) if key[0] == "codex" and key[3] == "completed" else (start_min, end_min)
    windows[key].add("pre" if age < lower else "post" if age >= upper
                     else "held" if held else "in")
order = sorted(ticks)
pairs = list(zip(order, order[1:]))
intervals = [ticks[b][s] - ticks[a][s] for a, b in pairs
             for s in sorted(ticks[a].keys() & ticks[b].keys(), key=str)]
full = [s for s in spells.values() if {"pre", "post"} <= s]
print("[共通] 判断のある巡回", len(order), "壊れた行", broken)
show("[共通] 開始差", [b - a for a, b in pairs])
show("[共通] 所要の下限", [max(ticks[t].values()) - t for t in order])
show("[共通] 会話の判断間隔", intervals)
print("[共通] 360秒以上の判断間隔", sum(v >= 360000 for v in intervals))
if full:
    print("[共通] 窓の見逃し / 通過", sum("in" not in s for s in full), "/", len(full))
else:
    print("[共通] 窓の見逃し 評価不能")
full = [s for s in windows.values() if {"pre", "post"} <= s]
if full:
    print("[共通] 実効窓の見逃し / 通過", sum(not s & {"in", "held"} for s in full), "/", len(full),
          "窓内の保留だけ", sum("held" in s and "in" not in s for s in full))
else:
    print("[共通] 実効窓の見逃し 評価不能")
print("[共通] 実効窓の対象外 旧行", legacy, "欠測・不正", invalid)
if len(sys.argv) < 3:
    print("[新規] schedule.jsonl がない（旧版）")
    sys.exit()

events, broken = rows(sys.argv[2], "scheduled_ms")
starts, done, covered = [], [], set()
skips = collections.Counter()
unmatched = orphan = reverse = 0
current = latest = None
for e in events:
    s = e["scheduled_ms"]
    if not lo <= s < hi:
        continue
    kind = e.get("event")
    if kind == "finish":
        if current and current["tick_ms"] == e.get("tick_ms"):
            done.append(e)
            current = None
        else:
            orphan += 1
        continue
    if kind == "start" and type(e.get("tick_ms")) is int:
        slots = [s]
        unmatched += current is not None
        current = e
        starts.append(e)
    elif kind == "skip" and type(e.get("count")) is int and e["count"] > 0:
        slots = [s + i * INTERVAL for i in range(e["count"])]
        skips[e.get("reason")] += e["count"]
    else:
        broken += 1
        continue
    reverse += latest is not None and s <= latest
    latest = slots[-1] if latest is None else max(latest, slots[-1])
    covered.update(slots)
unmatched += current is not None
span = (max(covered) - min(covered)) // INTERVAL + 1 if covered else 0
good = [e for e in done if e.get("exit_code") == 0 and e["tick_ms"] in ticks]
print("[新規] 予定", span, "開始", len(starts), "壊れた行", broken)
if span < 12:
    print("[新規] 連続12予定に満たないため比較に使えない")
show("[新規] 実開始差", [b["tick_ms"] - a["tick_ms"] for a, b in zip(starts, starts[1:])])
show("[新規] 実開始の遅れ", [e["tick_ms"] - e["scheduled_ms"] for e in starts])
show("[新規] 所要時間（全試行）", [e.get("duration_ms", 0) for e in done])
show("[新規] 所要時間（判断ありの正常終了）", [e.get("duration_ms", 0) for e in good])
show("[新規] CLI 時間", [e.get("cli_ms", 0) for e in done])
print("[新規] 終了値", dict(sorted(collections.Counter(e.get("exit_code") for e in done).items(), key=str)))
print("[新規] 予算切れ", sum(e.get("budget_exhausted") is True for e in done),
      "再試行", sum(e.get("retries", 0) for e in done))
print("[新規] 飛ばし overrun", skips["overrun"], "delayed", skips["delayed"])
print("[新規] 対応しない開始", unmatched, "対応しない終了", orphan,
      "予定の空白", span - len(covered), "逆行", reverse)
EVAL
```

### 合成例

次の合成の記録で、スクリプトの出力と欠測の扱いを確かめられます。空のディレクトリで実行し、上のスクリプトの2つの引数を `stage1.sample.jsonl schedule.sample.jsonl` に替えます。

```sh
cat > schedule.sample.jsonl <<'JSONL'
{"event": "start", "scheduled_ms": 300000, "tick_ms": 302000}
{"event": "finish", "scheduled_ms": 300000, "tick_ms": 302000, "duration_ms": 40000, "exit_code": 0, "cli_calls": 12, "cli_ms": 6000, "retries": 0, "budget_exhausted": false}
{"event": "start", "scheduled_ms": 600000, "tick_ms": 601000}
{"event": "finish", "scheduled_ms": 600000, "tick_ms": 601000, "duration_ms": 420000, "exit_code": 0, "cli_calls": 40, "cli_ms": 30000, "retries": 1, "budget_exhausted": false}
{"event": "skip", "scheduled_ms": 900000, "count": 1, "reason": "overrun"}
{"event": "start", "scheduled_ms": 1200000, "tick_ms": 1203000}
{"event": "finish", "scheduled_ms": 1200000, "tick_ms": 1203000, "duration_ms": 10000, "exit_code": 1, "cli_calls": 256, "cli_ms": 180000, "retries": 2, "budget_exhausted": true}
{"event": "start", "scheduled_ms": 1500000, "tick_ms": 1501000}
{"event": "start", "scheduled_ms": 2100000, "tick_ms": 2101000}
{"event": "finish", "scheduled_ms": 2100000, "tick_ms": 2101000, "duration_ms": 20000, "exit_code": 0, "cli_calls": 11, "cli_ms": 5000, "retries": 0, "budget_exhausted": false}
{"event": "fin
JSONL
cat > stage1.sample.jsonl <<'JSONL'
{"tick_ms": 302000, "at_ms": 305000, "session_id": "s2", "epoch": "e", "updated_ms": 1, "state": "done", "b": 49.0, "in_window": false, "reason": "early"}
{"tick_ms": 302000, "at_ms": 310000, "session_id": "s1", "epoch": "e", "updated_ms": 1, "state": "done", "b": 50.0, "in_window": false, "reason": "early"}
{"tick_ms": 601000, "at_ms": 605000, "session_id": "s2", "epoch": "e", "updated_ms": 1, "state": "done", "b": 54.0, "in_window": true, "reason": "home"}
{"tick_ms": 601000, "at_ms": 1000000, "session_id": "s1", "epoch": "e", "updated_ms": 1, "state": "done", "b": 61.5, "in_window": false, "reason": "outside_window"}
{"tick_ms": 1203000, "at_ms": 1205000, "session_id": "s2", "epoch": "e", "updated_ms": 1, "state": "done", "b": 64.0, "in_window": false, "reason": "outside_window"}
{"tick_ms": 2101000, "at_ms": 2102000, "session_id": "s3", "epoch": "e", "updated_ms": 2, "state": "done", "b": 10.0, "in_window": false, "reason": "early", "scheduled_ms": 2100000}
{"tick_ms": 2101000, "at_ms": 21
JSONL
```

出力：

```text
[共通] 判断のある巡回 4 壊れた行 1
[共通] 開始差 中央値 602.0秒 最大 898.0秒
[共通] 所要の下限 中央値 5.0秒 最大 399.0秒
[共通] 会話の判断間隔 中央値 600.0秒 最大 690.0秒
[共通] 360秒以上の判断間隔 2
[共通] 窓の見逃し / 通過 1 / 2
[共通] 実効窓の見逃し 評価不能
[共通] 実効窓の対象外 旧行 6 欠測・不正 0
[新規] 予定 7 開始 5 壊れた行 1
[新規] 連続12予定に満たないため比較に使えない
[新規] 実開始差 中央値 449.5秒 最大 602.0秒
[新規] 実開始の遅れ 中央値 1.0秒 最大 3.0秒
[新規] 所要時間（全試行） 中央値 30.0秒 最大 420.0秒
[新規] 所要時間（判断ありの正常終了） 中央値 40.0秒 最大 420.0秒
[新規] CLI 時間 中央値 18.0秒 最大 180.0秒
[新規] 終了値 {0: 3, 1: 1}
[新規] 予算切れ 1 再試行 3
[新規] 飛ばし overrun 1 delayed 0
[新規] 対応しない開始 1 対応しない終了 0 予定の空白 1 逆行 0
```

- 共通：判断のある巡回は4回で、最後の判断の行は途中で切れて壊れた行です。s1 は窓の前（50分）の次に窓の後（61.5分）を見て、窓内を見ていないので見逃し1、s2 は窓の前・中・後を見たので通過です。合成の行には `window_clock` がないので、6行とも旧行で、実効窓は評価不能です。判断間隔は s1 の690秒、s2 の300秒と600秒で、360秒以上は2つです。
- 新規：600000の予定は420秒かかり、900000を `overrun` で飛ばしました。1200000は CLI の上限に達して終了値 `1` です。1500000は `finish` のない対応しない開始、1800000は記録のない予定の空白、最後の行は壊れた行です。予定は300000から2100000までの7回で、12に満たないので比較には使えません。判断の行がある正常終了は、302000、601000、2101000に始まった3回です。

## 送信を始めた後の照合

送信日ごとに `session_id`・`epoch`・`updated_ms` で `attempts` と `decisions`（と `stage1.jsonl`）を突き合わせ、操作 ID から Orca の `journal_submission_attempts.message_id` を介して `sends` の入力 ID と送信時刻を引きます。再観測を送信件数に加えません。未確定は別に数えます。

入力途中の下書きや待ち行列は検出を保証できません。`--now` を付けない通常送信でも最終確認後の入力や役割変更は起き得ます。次の条件を事後にも確認し、該当すれば `send` を `false` にして台帳を残し、未確定の照会を続けます。

1件でも止めるもの：

- 同じ窓への二重送信（同じ更新か、Claude と Codex の同じ完了 turn への2回目の送信。更新だけが変わった再送を含む）
- `done` 以外、または抑止中の会話への送信（`prefix_changed`・`prefix_unknown` で保留した会話を含む）
- 送信の直前60秒以内の本人の入力（同じ世代の user の入力で、`typedBy.by` が host/device のものの `observedAt`）
- 起こしの応答による道具の使用や外部への送信
- 送信台帳 `sends` を読む別の記録の道具での、本人の入力との取り違えや収集の停止

割合・回数で止めるもの：

- 受理不明が日次5%超
- 1巡の上限10件に達する巡回が3巡連続
- 完了から送信までが60秒超の割合が日次1%超（`turn_id` と `journal_items.item_id` で応答を引き、完了時刻を送信時刻から引く）
- 応答が200 token 超の回、または未圧縮で文脈の半分超を書き込む回が、それぞれ日次1%超
- 週の起こしの費用が、防げた再読の費用を超えた場合、または同じ提供元で2暦週連続で欠測した場合
- 費用の中央値が想定の2倍超

前提が変わったとき：

- 料金、キャッシュの切れる時刻、自動まとめの時刻などの前提が変わった

費用や token の数は、会話の使用量の記録と料金・比較対象の実測で別に確かめます。判断の記録だけから効果を推定しません。

止めるときは設定の `send` を `false` に戻します。新しい送信は止まり、未確定の照会と観測は続きます。台帳や記録を消して再試行しません。

## 週次費用の読み方

[README の導入手順](../README.md#5-週次費用のジョブを登録する)に従い、別ジョブの最終終了値、手動の `--weekly-cost`、台帳の報告と停止行を毎週照合します。巡回の記録を集計した前節の数値とは別です。提供元別に予約時刻で UTC 月曜0時から翌月曜0時未満までをまとめます。初回の予約週は `partial=true` で、導入前の予約は含みません。

- `reservations` は日次枠を使った件数です。`measured` は配送を対応付けた件数、`undelivered` は未配送を確認できた件数、`unknown` は比較できない件数です。`race` や `failed` でも専用の完了ターンがあれば数えます。予約直後の検査で送信を始めず、台帳の `not_sent` と `undelivered` と送信識別子の欠落が一致した回も未配送に含めます。送信を試みた回は、非 queued の操作で終端まで新しい入力・要求・応答がなく、遅延配送や未対応の記録もないと確認できたものだけをゼロにします。日次の枠は返しません。
- `wake` は起こしの全要求の換算額で、`tokens` は Claude ではモデルごとに通常入力、5分作成、1時間作成、読取、出力の順です。`saved` は防げたと仮定した再読の換算額です。ともに1単位は10⁻⁸米ドル相当です。[固定単価と算例](specs/cost/design.md#d3-比較の単位と反実仮想)で検算します。契約上の請求額は別に確認します。
- `chains` は連なりの数です。Claude では前の実利用の最後の要求から次の実利用の最初の要求まで60分以上、各隣接差は60分未満で、モデルも同じ場合に限り、既存部分と各読取の最小量を `saved_tokens` に一度足します。圧縮や失効、期限内利用なしでは便益ゼロです。同じ先頭が続く仮定で通常入力と読取の単価差を使うため、共有や先頭の置換で過大にも過小にもなります。因果効果を証明できません。
- `crossing` は週越し件数です。費用は各予約週、便益は最終の起こしの予約週に寄るので、先行週が超過しやすくなります。利用だけが翌週なら便益は旧週に残ります。
- `unknown` の週は金額と token 内訳が null です。`reasons` の incomplete は未決着・資料不足、invalid は不正値や帰属の重複、source は会話データベースの読取失敗です。従来のターン ID から UUID が得られない場合や、相乗り・保留中の入力を区別できない場合は、会話の世代、操作と完了ターン、対応する記録の形式と欠落をローカルで調べます。識別子や本文を報告に写しません。変わり得る不足には週末から24時間まで待ち、確定後の遅着では再計算しません。
- 未集計や単発欠測では継続します。`cost_late` は初回の遅延検知時刻です。観測待ちもあり得るので未実行と決めつけず、登録・終了値・最古の open を確認します。超過または連続する2暦週の欠測で停止し、後の正常週でも自動解除しません。同額は手動判断です。調査と再開は README の「停止後の再開」に従います。

## Codex の初週報告

2026年12月23日に報告します。未導入なら「未開始」、有効化後7日未満なら「暫定」とし、7日経過後に補完します。初週後も記録は続きます。外部の有効化記録を失った場合は起点不明と明記します。

`sqlite3 -readonly "$HOME/.local/state/cache-keeper/keeper.sqlite3"` で `.parameter init` の後、`.parameter set :start_ms 1800000000000` と `.parameter set :as_of 1800086400000` の例を、記録した有効化時刻と集計時刻（ともに UTC Unix ミリ秒）に置き換えて実行します。予約時刻の上端を含めず、状態は実行時点の値です。遅着・解除で変わるため暫定出力も保全します。

```sql
SELECT a.cost_ms,coalesce(w.state,'missing'),w.first_input,w.first_cached,
       w.input_sum,w.cached_sum,w.decided_ms,w.stop,w.resumed_ms
FROM attempts a LEFT JOIN codex_wakes w USING(session_id,epoch,updated_ms)
WHERE a.provider='codex' AND a.cost_ms>=:start_ms
  AND a.cost_ms<min(:as_of,:start_ms+604800000) ORDER BY a.cost_ms;
SELECT count(*),count(CASE WHEN state='hit' THEN 1 END),
       count(CASE WHEN state='miss' THEN 1 END),
       count(CASE WHEN state='unknown' OR state IS NULL THEN 1 END),
       avg(CASE state WHEN 'hit' THEN 1.0 WHEN 'miss' THEN 0.0 END)
FROM attempts LEFT JOIN codex_wakes USING(session_id,epoch,updated_ms)
WHERE provider='codex' AND cost_ms>=:start_ms
  AND cost_ms<min(:as_of,:start_ms+604800000);
SELECT week,status,reservations,stop,resumed_ms,report FROM cost_weeks
WHERE provider='codex' AND week+604800000>:start_ms
  AND week<min(:as_of,:start_ms+604800000) ORDER BY week;
```

各回の初回と合計の入力・読取、状態、停止・解除、件数、欠測、命中率と週次の確定状況を報告します。公開時は識別子や本文を出しません。命中率は hit ÷ (hit + miss)、分母ゼロの NULL は算出不能です。初回読取ゼロが miss で、後続の読取では覆りません。未配送確認済みは undelivered、証拠待ちは pending、10分以上経った最初の照合でも不明なら unknown です。missing は台帳欠落で調査が必要です。miss と unknown が会話をまたいで連続2回なら停止し、hit で連続数を戻し、undelivered は飛ばします。遅着は週次に使い、安全判定を変更しません。

週次は初週と重なる暦週全体です。予約履歴があれば `--weekly-cost` の Claude 報告に `codex` が加わります。片側の pending・error でも他方を確認します。終了値は設定不正64、障害1、超過・欠測2、待ち75、正常0の順に優先します。`codex-astra-30m-v1` の tokens は standard（入力272,000以下）と long（超過）ごとの総入力・読取・書込・出力です。全要求を[固定価格](specs/codex-send/design.md#d5-提供元別の週次比較)で評価します。便益は実利用間が30分以上かつ各隣接差が30分未満のときだけ、前の最終入力と途中の全読取と次の初回読取の最小量に、次の通常単価と読取単価の差を掛けます。料金も保持期間も仮説です。

## 手動測定に共通する DB の読取時点

各測定は Orca の DB を `mode=ro` で開き、最初の読み取りで決まる同じ時点のデータを全組の照会に使います。WAL にだけある確定済みの追加・更新・削除も反映します。未確定の変更と後から確定した変更は含みません。JSONL と同じ時点の記録や測定終了時の最新状態は保証しません。

測定は DB を更新せず、チェックポイントを強制しません。SQLite はロックや索引、読取位置の管理で `-shm` を更新し、権限に応じて `-shm` や `-wal` を作成する場合があります。副ファイルの有無から反映件数や鮮度は分かりません。

ロック競合などで SQLite がエラーを返した場合も、部分結果を捨てて終了値1で止まります。標準出力は空で、標準エラーには Codex なら `measurement failed`、Antigravity なら `measure_agy: input unavailable` の1行だけが出ます。自動再試行はしません。副ファイルを操作せず、入力と読取権限を確認し、安定後に手動で全件を再測定します。

## Codex の手動測定

リポジトリのルートで `python3 -B measure_codex.py` を引数なしで実行します。信頼できる自分の記録を使います。設定や巡回とは独立しており、`--state-dir` などの変更は引き継ぎません。既存の送信停止条件はそのままです。測定を終了するには再実行をやめます。

### 集計に入った範囲を確かめる

成功時は終了値0で標準出力に集計 JSON が1件出ます。`assumptions` の `send=false` と `checkpoint_only=false` を確認し、まず `counts` を読みます。

1. `~/.local/state/cache-keeper/stage1.jsonl` の全期間から、全役割の Codex chat の会話と世代を重複なく数えます。`unknown_epoch` は世代不明の行数、`ambiguous_pairs` は他社と重なる組数、`targets` はこれらを除いた組数です。terminal は対象外です。
2. `~/Library/Application Support/Orca/agent-session-domain.db` の表示対象の root message で照合します。`invalid_threads` は形式不正、`ambiguous_threads` は複数の組に属するスレッド数、`unmapped` は有効な一意の対応がない対象組数です。本文列は取得しません。`counts.wal` は接続直前の `-wal` の有無です。[共通の読取時点](#手動測定に共通する-db-の読取時点)で帰属を判定します。
3. `~/.codex/sessions/YYYY/MM/DD/` の対応する rollout を使います。`missing_files` と `duplicate_files` は通常ファイルがないスレッド数と、複製や別名があるスレッド数です。`files` は採用ファイル数です。各ファイルを開いた時点まで読み、本文はデコードしません。追記だけを想定し、判断記録と利用通知の改行前の末尾は `unfinished` に数えます。
4. `skipped_types` は採用した全ファイルで、行頭の種類を判別でき、既知の5種類（`event_msg`、`response_item`、`turn_context`、`session_meta`、`compacted`）に当たらなかった行数です。0でも表示します。これらの未知の行は前値と時刻を保って読み飛ばします。`missing` は行頭の種類を判別できない、または既知の必須部分に破損や計数・時刻の不正があり、前値を消した行数です。
5. `repeated` は時計を進めなかった再通知数、`breaks` は同時刻・逆順や累計差不一致で基準を取り直した回数です。`pairs` は同一ファイルで隣接して時刻が増え、6計数の累計差が後の1回分と一致した組数です。記録されない要求や別経路の更新は分かりません。

利用量は `event_msg` の `token_count` だけから取ります。`token_usage_record` は同じ利用と重なるため、二重計上を避けて補完にも使いません。例えば0秒と2秒の連続した利用通知の間に `token_usage_record` と `world_state` が各1行あれば、`skipped_types` は2、`missing` は0で、2秒の1組を採ります。間に種類の欠けた行もあれば、`missing` が1増え、この組は採りません。

`insufficient` が `no_targets`、`no_files`、`no_pairs` なら、それぞれ対象、採用ファイル、有効な隣接組がありません。空の表を失効と解釈しません。引数誤りは終了値2、入力欠落、アクセス拒否、DB の読取失敗、判断記録の途中の不正 JSON などは終了値1で集計を返しません。

失敗時は既定の3か所の存在と読取権限を確認し、更新が落ち着いてから再実行します。途中破損が疑われる場合は原本を保持し、管理者が非公開の作業用コピーで改行済み行を検証します。本文や識別子を表示・共有せず、不正行の位置と件数だけを確認します。正常なバックアップがあれば別の仮 HOME に既定の配置を再現し、整合した静止時点の記録で再集計します。復旧不能なら測定を保留し、原本の行削除や台帳初期化で回避しません。

### 間隔と費用を比べる

`tables` の `below_1024` と `at_least_1024` は前後の入力の小さい方が1,024 token 未満と以上の表です。共通の先頭の長さは不明です。`minutes` 以上、次の下端未満で、最後は上限なしです。`n` と異なる会話数 `sessions`、後の入力・読取・書込の合計 `input, cached, written`、未読・部分・全読取の件数 `zero, partial, full` を見ます。`zero_rate` は未読件数と n、`read_share` は読取合計と入力合計の組です。率と平均は [分子, 分母]、空なら null です。

大きい方の表で `markers` の `first_zero`（未読の初出）、`half_zero`（未読が半数以上の初出）、`last_read`（最後の読取）の下端と n・会話数を確認します。該当なしは null です。通知時刻差には応答時間の差が入り得ます。要求開始の間隔とはずれるため境界付近を隣の帯と併せて見ます。

[保持条件](https://developers.openai.com/api/docs/guides/prompt-caching/)と[Standard 価格](https://developers.openai.com/api/docs/models/gpt-6.3-astra)は設計で2026-12-18に確認した比較前提です。GPT-6.3 Astra の可視入力の最小先頭は1,024 token、既定の最低保持は30分で、読取時に少なくとも30分更新され、さらに残ることもあります。Responses API は12時間も選べます。次の各境界で直前・直後・さらに後の回復を比較します。

| 比較する条件 | 境界（分） | 直前の帯の下端（同じ順） |
|---|---|---|
| 旧 in_memory の通常範囲と最長 | 5、10、60 | 1、5、59 |
| 既定の最低保持、旧 24h の通常値 | 30 | 29 |
| 12時間、旧 24h の最長 | 720、1440 | 360、720 |

例えば29分台で4組中1組が未読、30分台で2組中2組が未読、31分台で1組が全読取なら、30分以降に他の組がない場合、30分に達したのは3組です。直前の3/4で読めても、後の回復と会話数を併記します。各下端以降の n の和と、直前の帯の読取割合・費用を並べ、5分ごとの巡回がその帯を通り過ぎる場合も考慮します。同一会話の相関、短い道具利用への偏り、先頭変更・圧縮・経路変更もあり、ゼロや少数例から寿命や推奨窓は決めません。

各帯の `costs` は `30m` と `12h` 別の合計 `total` と1組平均 `average` です。1,000万で割ると米ドル相当です。[単価・式](specs/codex/design.md#d4-費用の比較)に従い、自然入力 `natural` は出力を除き、起こし `wake` は直前入力に32 token 追加、推論込み出力32 token、後の読取割合を転用し、未読分を全て書く仮定です。`failed` は読取ゼロの場合です。総入力272,000超の価格は要求ごとに全量に適用します。

前後とも入力2,000、後の読取1,500、書込400なら30分で自然入力54,000、起こし72,000、失敗216,000です。共通部分が最大なら再読 `reread` 200,000、全ヒット `hit` 8,000、差 `difference` 192,000でも、自然に読めた分を引いた `additional` は48,000です。12時間なら起こし125,200、差392,000です。次の利用がなくても起こし費用はかかります。実モデル・保持設定・請求額・週次の節約額は確定できません。便益や日次24回で維持できるかを別途確認するまで送信は無効のままです。

## Antigravity の手動測定

信頼できる自分の既定 HOME の記録を使い、リポジトリのルートで `python3 -B measure_agy.py` を引数なしで実行します。毎回全期間を集計し、終了値0で標準出力に JSON が1件出ます。`clock=turn_completed_at`、`usage_status=unavailable`、`send_enabled=false` を確認します。

### 観測範囲と偏り

1. `~/.local/state/cache-keeper/stage1.jsonl` の全役割の Antigravity chat が対象です。terminal は含みません。開いた時点までの改行済み行を使い、未完の末尾を `unfinished`、kind や type 付きの拡張行を `unknown_stage`、対象のキー不正を `invalid_keys` に数えて飛ばします。同じ会話・世代で提供元が混在または欠落した組を `ambiguous` として除きます。`targets` は残った組数、`sessions` は異なる会話数です。
2. `~/Library/Application Support/Orca/agent-session-domain.db` の非対象行と turn を[同じ時点](#手動測定に共通する-db-の読取時点)で数えます。`wal` は接続直前か切断直後に `-wal` があれば true です。接続中に SQLite が作成した副ファイルも検出し得ます。`turns` は可視の親 turn 数（順序判定前）、`unmatched` は該当 turn のない組数です。本文列と Antigravity 側の記録には触れません。
3. 同じ組で ordinal 順に見ます。既知の非対象行 `known_items` と未知行 `unknown_items` は数えるだけで、前の完了時刻を保ちます。turn の ordinal が重複または非整数なら組全体を `invalid_order` として除きます。時刻欠測・不正は `invalid_time` に数え、次の有効時刻から再開します。同時刻・逆行は `non_increasing` に数え、その時刻を新基準にします。
4. `pairs` は有効な隣接間隔の総数です。`bands` の各行は `minutes` 分以上、次の下端未満（末尾は上限なし）の `pairs` と異なる会話数 `sessions`、その下端以上の累計 `at_least` を示します。例えば5分、59分、24時間が各1組なら5分以上は3組、60分以上は1組です。0組は観測なしです。少数の会話への集中に注意し、53分以上59分未満や5分巡回との比較は頻度の確認に限ります。

完了間隔には処理時間や複数の要求が含まれ、削除、未記録、提供元変更も識別しきれません。保持を調べるには同じ系列の連続 API 時刻と入力・読取量を取得し、読取ゼロ・部分・全量・欠測を分け、先頭の一致、自然ヒットや経路変更を確かめる必要があります。`api_gap`、`input_tokens`、`cached_tokens`、`lifetime`、`recommended_window` は常に null です。

### 費用比較の合成例

[Gemini API 公式価格表](https://ai.google.dev/gemini-api/docs/pricing#gemini-4-neon)と[暗黙キャッシュの説明](https://ai.google.dev/gemini-api/docs/caching#implicit-caching)を設計で2026-12-18に確認した時点の仮定です。Gemini 4 Neon Standard 有料枠で最低入力4,096 token、RAM は最長24時間のベストエフォート、退避時に SSD に最長12時間残る場合があります。時間を足さず、明示キャッシュの TTL も使いません。保持や定期要求による延長の保証はありません。2027-01-12 からの書込1.25倍と既定最低5分の予告は適用していません。再利用前に公式条件を再確認してください。

100万 token あたり通常入力3米ドル、読取0.15米ドル、思考込み出力15米ドル、暗黙の書込加算・保存料なしとします。共通入力10,000 token のうち K を読めた起こし1要求に、通常入力32、総出力32を加えます。以下はマイクロ米ドルです。

- 起こしは `0.15 × K + 3 × (10000 − K + 32) + 15 × 32`。全量読取なら2,076、半分なら16,326、失敗して読取ゼロなら30,576です。
- 次回のほかの入出力が同じなら、共通部分の再読は30,000、全量読取は1,500で差は28,500です。起こし失敗時の費用はこの差を超えます。自然に全量読める場合や次回なしでは追加節約は0です。

実モデル・契約・請求、要求数、実際に防げた再読量は不明です。間隔の件数に算例の金額を掛けません。`wake_cost`、`reread_cost`、`savings`、`benefit` は常に null です。

### 失敗時と停止

終了値2なら引数を外します。終了値1なら結果を使わず、両入力の存在・読取権限と更新状況を確認し、安定後に手動で再実行します。破損時は原本を保ち、管理者に戻します。測定を止めるには再実行をやめます。設定や台帳の復元は不要です。

`agy` やアプリを起動せず、送信・圧縮は無効のままです。`wake` は配送を示しません。安全な API 別計測と実効保持・課金の確認、自然ヒットを差し引いた便益の数値報告と有効化判断が必要です。[既存の停止条件](#送信を始めた後の照合)は変わりません。会話ごとに世代・提供元をまたいで UTC 1日24予約までとし、提供元別の週次費用超過または連続2暦週欠測で停止・報告、同額は手動判断です。
