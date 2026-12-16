# 記録の評価の手引き

cache-keeper の判断の記録 `stage1.jsonl` と台帳 `keeper.sqlite3` を使って、1週間の動きを評価する手順です。場所は既定で `~/.local/state/cache-keeper/`（`--state-dir` で変えた場合はそのディレクトリ）です。

## 前提

- 記録は巡回ごとに `stage1.jsonl` へ UTF-8 で追記します。1判断1行で、自動では削除しません。本文や CLI の出力は含みません。
- `stage1.jsonl` と SQLite の台帳は別々に書きます。異常終了した巡回（終了値 `1` など）があれば、件数と末尾の行が完全かを確かめます。
- 記録や CLI の出力は外部に配布しません。

## stage1.jsonl の項目

時刻はすべて Unix ミリ秒、分は小数を含みます。値が分からない、取得できない、対象外のときは `null` です。

| 項目 | 意味 |
|---|---|
| `tick_ms`、`at_ms`、`updated_ms` | 巡回の開始、判断、会話の最後の更新の時刻 |
| `session_id`、`epoch` | 会話（接頭辞なし）と世代。`/clear` をまたいで照合しない |
| `state` | 会話の状態（`working`、`blocked`、`waiting`、`done`） |
| `provider` | 提供元（`claude`、`codex`、`antigravity`） |
| `role` | 役割。`home`（bot の Home）、`waiting`（稼働中の直属 worker を待つ統括）、`finished`（最新の依頼が completed/failed の worker）、`open`（依頼中の worker）、`former`（元統括）、`bot`（bot の別室）、`chat`（その他） |
| `a`、`b`、`c` | 実作業、更新、最新の完了 turn からの分。`c` は起こしの応答やまとめも含む。未来の時刻なら負 |
| `compacted` | 最後の圧縮の印が最後の実作業より新しい（まとめ後未使用）か。不明は `null` |
| `mark_ms` | 最後の圧縮の印の時刻 |
| `hint` | 観測時に `agent read --limit 1` の末尾が利用者の `/compact` か。判断には使わない。`done` で停止中でない会話を、`send` が true でないときだけ調べる |
| `streak` | 連続した照合済みの起こし応答の数。観測だけでは増えない。実作業でリセット |
| `warning` | 26回目以降の窓での worker の再確認の結果。`live_worker`、`no_live_worker`、`unavailable`、未実施は `null` |
| `action`、`reason` | 元の判断（`wake`、`sleep`、`none`、`miss`、`cold`）と理由（`home`、`workers`、`compacted`、`early`、`outside_window`、`not_done`、`bot_inactive`、`receipt_unknown`、`prefix_changed`、`prefix_unknown` など）。`prefix_changed` はキャッシュの先頭に関わる設定（Claude Code の設定ファイルと MCP の設定）が、記録に残る最後の描き直し（指示の読み込みかリクエストの形の記録の新しい方）より後に更新された、`prefix_unknown` はそれを確かめられなかったため送らなかった行で、`action` は `none`、元の判断の理由は残らない |
| `control` | 適用した制御（`excluded`、`coord_pulse`、`always`）。なしは `null`。`prefix_changed`・`prefix_unknown` の行でも適用した制御のまま |
| `effective` | 制御を適用した後の判断 |
| `in_window` | `b` が設定の窓（`start` 以上 `end` 未満）の中か |
| `miss` | 同じ更新の前回の判断が `early` で、今回が上端以降のときだけ1度真。初見の古い更新、窓を見た後、既に報告した窓外は `action` が `cold` |
| `safety` | 送信前の安全確認。`ok`、`unsafe_c`（`c` が0分以上60分未満でない）、`worker_unknown`（再確認不能） |
| `result` | 処理結果。観測だけなら `observe`。送信時は `sent`、`pending`、`unknown`、`limit` など |
| `send_ms`、`send_c` | 送信の直前に `c` を取り直したときだけ付く、その確認時刻と `c`。送信の直前の先頭の検査で止めた行には付かない。実際の送信時刻は台帳の `sends` を見る |

## 1週間の集計

最初の `tick_ms` から7日間を切り出して数えます。窓の値は設定の `start`・`end`（既定 53・59）に合わせます。

- **窓の見逃し**：分母は、同じ `session_id`・`epoch`・`updated_ms` で窓の前（`b < start`）と上端以降（`b >= end`）の両方が見えた休みです。途中で更新された休みや、観測の始めか終わりで切れた休みは除きます。分子は、そのうち窓内を1度も見なかった休みです。分母が0なら評価できません。
- **手掛かりの見落とし・誤検出**：`compacted` と `hint` が両方とも既知の行だけを使います。見落としは「印ありで手掛かりなし」、分母は印あり。誤検出は「手掛かりありで印なし」、分母は手掛かりあり。
- **抑止と上書き**：`control` がある行で、`wake` → `none` は抑止、`wake` 以外 → `wake` は上書きです。`reason` が `prefix_changed`・`prefix_unknown` の行は `action` も `none` になるので、制御の抑止・上書きに数えず、次の項目で別に数えます。
- **先頭の変更による保留**：`reason` が `prefix_changed`・`prefix_unknown` の行の数です。会話ごとに続く期間と、`prefix_unknown` の割合も確かめます。`prefix_unknown` が多ければ参照先（`--claude-dir`、`--claude-json`）や記録の形の変化を疑います。`prefix_changed` は設定の無関係な編集でも起き（過剰な抑止）、描き直しの記録だけで基準が進むと設定の変更を見逃します。抽出した会話の内訳を README の「保留が続くとき」の手順で確かめ、説明できない抑止は別に数えます。
- **完了時計だけ窓内**：`c` は窓内だが `b` は窓の前という行の数です。
- **巡回の欠落**：`tick_ms` の間隔が起動の間隔より大きく空いていないかを確かめます。
- `open` で `180 <= a < 480` の窓内の行は、`idle` を長くする案と比べるための材料です。判断は設定の `idle` のままです。

次の例は分子と分母を表示します。場所は第1引数、窓は環境変数 `START`・`END` で変えられます。

```sh
python3 -IB - "${1:-$HOME/.local/state/cache-keeper/stage1.jsonl}" <<'PY'
import collections, json, os, sys
start_min = float(os.environ.get("START", 53))
end_min = float(os.environ.get("END", 59))
spells = collections.defaultdict(set)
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
        if r["reason"] in ("prefix_changed", "prefix_unknown"):
            counts[r["reason"]] += 1
        elif r["control"]:
            counts[r["action"], r["control"], r["effective"]] += 1
        if r["in_window"]:
            counts[r["action"], r["safety"]] += 1
        if (r["c"] is not None and start_min <= r["c"] < end_min
                and r["b"] is not None and r["b"] < start_min):
            counts["完了時計だけ窓内"] += 1
full = [s for s in spells.values() if {"pre", "post"} <= s]
print("見逃し / 通過", sum("in" not in s for s in full), "/", len(full))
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

## 送信を始めた後の照合

送信日ごとに `session_id`・`epoch`・`updated_ms` で `attempts` と `decisions`（と `stage1.jsonl`）を突き合わせ、操作 ID から Orca の `journal_submission_attempts.message_id` を介して `sends` の入力 ID と送信時刻を引きます。再観測を送信件数に加えません。未確定は別に数えます。

次のどれかに当たれば送信を止めます。

1件でも止めるもの：

- 同じ窓への二重送信
- `done` 以外、または抑止中の会話への送信（`prefix_changed`・`prefix_unknown` で保留した会話を含む）
- 送信の直前60秒以内の本人の入力（同じ世代の user の入力で、`typedBy.by` が host/device のものの `observedAt`）
- 起こしの応答による道具の使用や外部への送信
- 送信台帳 `sends` を読む別の記録の道具での、本人の入力との取り違えや収集の停止

割合・回数で止めるもの：

- 受理不明が日次5%超
- 1巡の上限10件に達する巡回が3巡連続
- 完了から送信までが60秒超の割合が日次1%超（`turn_id` と `journal_items.item_id` で応答を引き、完了時刻を送信時刻から引く）
- 応答が200 token 超の回、または未圧縮で文脈の半分超を書き込む回が、それぞれ日次1%超
- 週の起こしの費用が、防げた再読の費用以上
- 費用の中央値が想定の2倍超

前提が変わったとき：

- 料金、キャッシュの切れる時刻、自動まとめの時刻などの前提が変わった

費用や token の数は、会話の使用量の記録と料金・比較対象の実測で別に確かめます。判断の記録だけから効果を推定しません。

止めるときは設定の `send` を `false` に戻します。新しい送信は止まり、未確定の照会と観測は続きます。台帳や記録を消して再試行しません。
