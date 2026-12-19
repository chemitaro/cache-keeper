# cache-keeper

Orca のローカルの会話を5分ごとに巡回し、プロンプトキャッシュの期限が近い Claude Code と Codex の chat に、短い定型文を送って起こすための単一スクリプトです。初期設定は観測だけで、何も送信しません。

キャッシュの命中や費用の削減は保証しません。送信した定型文は通常の入力として扱われ、その応答にも利用料金や利用枠がかかります。

ライセンスは MIT です（[LICENSE](LICENSE)）。

## 構成

| ファイル | 内容 |
|---|---|
| `keeper.py` | 本体。既定は1回の起動で1巡だけ巡回して終了する。`--daemon` を付けると常駐し、壁時計の5分ごとに巡回する。標準ライブラリだけを使う |
| `measure_codex.py` | Codex chat の自然利用を手動で集計する独立したスクリプト |
| `test_measure_codex.py` | 合成記録による手動集計と巡回の非送信の試験 |
| `test_cost.py` | 合成記録による週次費用・停止・再開の試験 |
| `com.chemitaro.cache-keeper.cost.plist.template` | 週次費用を毎時確認する別ジョブ |
| `test_keeper.py` | 合成のデータベースと偽の Orca CLI を使う試験 |
| `test_prefix_change.py` | 合成の Claude Code の記録と仮の設定ファイルを使う、先頭の変更の検査の試験 |
| `test_schedule.py` | 仮想の時計、偽の CLI、合成のデータベースを使う、常駐・CLI の上限・判断の一括保存・巡回の記録の試験 |
| `config.example.json` | 観測専用の設定例 |
| `com.chemitaro.cache-keeper.plist.template` | 常駐させる LaunchAgent のテンプレート（`KeepAlive`） |
| `.github/workflows/tests.yml` | push と pull request で全試験を実行する GitHub Actions |

## 前提

- macOS（常駐は launchd を使う）。Linux は試験の実行だけを想定しています。
- Python 3.10 以上。Python 付属の SQLite が JSON 関数（`json_extract`）を使えること。
- 起動中の Orca と、そのローカル CLI（既定は `/Applications/Orca.app/Contents/Resources/bin/orca`）。CLI は `--json --environment local` を付けて引数の配列で直接起動します。1巡の上限は後述の「CLI の上限」のとおりです。
- Orca のデータベース `agent-session-domain.db` と `orchestration.db` を読み取り専用（`mode=ro`）で開きます。
- Claude Code の設定ディレクトリ（既定 `~/.claude`）と `~/.claude.json` を、先頭の変更の検査のために読み取り専用で参照します。
- 送信先は許可した Claude Code と Codex の chat です。terminal と Antigravity には送りません。

本体は Orca の CLI の JSON 出力と、Orca のデータベースの表・列（`journal_items`、`journal_chat_state`、`journal_submission_attempts`、`journal_send_receipts` など）に依存します。Orca の更新でこれらが変わると、取得や照合に失敗して終了値 `1` または `2` で終わり、送信しません。更新後は手動の観測で結果を確かめてください。

## 費用

巡回そのものはローカルの CLI とデータベースだけを使い、外部の有料 API を呼びません。主巡回の待機中にも、Codex の確認や送信が続くことがあります。送信を有効にした場合だけ、1回の送信ごとに 送信先の1ターン分の利用料金または利用枠がかかります。1巡の送信は最大10件です。同じ台帳を使う手動・常駐を合わせて、1会話の新しい送信予約は UTC の1日につき最大24件です。予約数から token 数や週の費用は求められません。

常駐では、前の巡回の終了を待って300秒数える旧版より巡回の回数が増え得ます。送信の条件と1回あたりの料金は変わりませんが、窓を見る機会が増える分、送信の回数は増え得ます。

Claude の窓は最新の完了ターンからの時計で決めます（後述の「動き」）。更新だけが進んだ会話も窓の中で判断されるので、更新の時計で決めていた版より送信の回数は増え得ます。窓の中で送れても、キャッシュの命中は保証しません。

1回の起こしの入力は定型文だけではありません。Orca は会話を再開するとき、定型文に加えて、会話の指示や記憶、連携しているスキル、ほかの会話の近況、作業の一覧などを入力に含めることがあります。そのため1回の起こしで、キャッシュの書き込みと読み込みは定型文の長さよりずっと大きく増え、起こすたびに文脈も伸びます。現行の送信手段には同じ会話を保ったままこの再掲を省く方法がなく、定型文を短くしても送信の部分しか減りません。実際の費用は会話の使用量の記録で別に確かめてください（[docs/evaluation.md](docs/evaluation.md) の「送信を始めた後の照合」）。

## Codex の有効化

既定は無効です。旧設定に `verified: ["codex"]` があっても送りません。

1. 旧版で送信を止め、未確定の照会を終えて両ジョブを停止します。状態ディレクトリを副ファイルごと非公開の場所に保全してください。新版を `send=false` で一巡させると、既存の予約を Claude として残し、`attempts.provider` と `codex_wakes` が追加されます。再実行しても行は消えません。
2. [週次ジョブ](#5-週次費用のジョブを登録する)と外部の送信記録の読み手が稼働し、台帳と一致することを確認します。記録の場所が異なる場合は両ジョブに同じ `--codex-dir` を指定します。
3. 有効化する瞬間の UTC Unix ミリ秒を `python3 -IB -c 'import time; print(time.time_ns()//1000000)'` で取得し、台帳の外の運用記録に保存します。初回予約の時刻では代用できません。次は Codex だけの設定例です。既存の除外などを保ち、Claude も継続する場合は `verified` に `"claude"` も残します。

```json
{"send": true, "owner_log_ready": true, "verified": ["codex"], "codex_send": true}
```

次巡から全役割で、同じ完了と利用通知を確認できた候補だけが対象です。設定の `message` にかかわらず作業せず NO_REPLY だけを返す既定文を通常送信します。応答遵守や節約は未確認です。形式不一致や追記中は `codex_evidence`、全体で1件の未判定があれば `codex_pending` で保留し、窓を逃しても追送しません。毎回の結果は[初週報告](docs/evaluation.md#codex-の初週報告)で確認します。

**常駐中の確認**　主巡回の終了を記録した後、専用スレッドが一組だけ候補と配信を確認します。Claude が先に使った分を引き、一巡10件・CLI 256試行・合計180秒の残りを使います。次の巡回は確認を待ちません。前の組が残っていれば新しい候補は保留し、積み残しません。元の予定から5分、完了から24分、次巡開始のいずれかに達すれば新たに送りません。別会話の DB 更新でも直前確認に失敗することがあります。

確認中は台帳に `codex_checking` が残り、確定後に同じ行を更新して `stage1.jsonl` に追記します。後続の判断より遅れて届くことも、強制終了で欠けることもあります。[調査方法](docs/evaluation.md#遅れて確定する-codex-の判断)に従ってください。予約した後に CLI を呼ばなかったと確認できれば `codex_not_sent`（結果 `not_sent`）です。同じ窓の再送禁止と予約枠は残り、配信は `undelivered` として週次に含めます。連続失敗には加えず、前の連続数は維持します。旧版とは同時に動かさず、戻す場合も該当週の集計を対応版で確定してから週次ジョブを切り替えます。

**撤回と調査**　`codex_send=false` を明記し、次巡終了と新規予約がないことを確認します。照会と週次ジョブは続けます。混在台帳は旧版で開かず、下記の旧版に戻す手順も適用しません。本人入力との競合、道具使用、外部送信、誤帰属などは両社とも[事後の停止条件](docs/evaluation.md)に従います。

```sh
sqlite3 -readonly "$HOME/.local/state/cache-keeper/keeper.sqlite3" <<'SQL'
SELECT seq,state,stop,resumed_ms FROM codex_wakes WHERE state='pending' OR stop IS NOT NULL ORDER BY seq;
SELECT date(week/1000,'unixepoch'),status,stop,resumed_ms,cost_late FROM cost_weeks WHERE provider='codex' ORDER BY week;
SQL
```

**再開**　配送、利用通知の欠落、先頭の変化、費用を調べ、原因と対策を記録します。設定を明示 false のまま、該当する停止だけを解除します。数値と日付は例です。

- `codex_cache_streak` は未判定がなくなってから停止行の seq を指定します。例は `python3 -IB keeper.py --config "$HOME/.config/cache-keeper/config.json" --resume-codex-cache 2` です。
- `cost_over` または `cost_unknown_streak` は未解除の最古の週を指定します。例は `python3 -IB keeper.py --config "$HOME/.config/cache-keeper/config.json" --resume-cost 2026-12-14 --cost-provider codex` です。

終了値0と対象行の `resumed_ms` を確認します。失敗時は設定、停止行、排他を再確認します。互いの停止も Claude の停止も解除しません。両方の停止が解消した後だけ再有効化します。個別の未解決は引き続き保留します。

## Codex の手動測定

リポジトリのルートで、信頼できる自分の既定の記録だけを対象に実行します。

```sh
python3 -B measure_codex.py
```

既定の判断記録、Orca の DB と Codex の利用通知を読み、終了値0で JSON を1件表示します。`assumptions.send` が false であること、`counts.files` と `counts.pairs`、`insufficient` を確認し、[評価手引き](docs/evaluation.md#codex-の手動測定)で間隔と費用を比較してください。通知間隔から実際の失効時刻や請求額は確定できません。終了値1は入力・集計失敗、2は引数誤りです。

`counts.skipped_types` は種類を判別できた未知の行数です。前の通知と時刻は保持します。`counts.missing` は種類が判別できない、または必須部分が壊れていて前値を消した行数です。利用量は `event_msg` の `token_count` だけから取ります。`token_usage_record` は同じ利用を二重に数えるおそれがあるため読み飛ばします。

測定は毎回全件を読み直します。常駐せず、再実行をやめれば停止できます。設定変更、台帳更新、外部通信、未確定照会、送信、圧縮は行いません。この測定の `send=false` は巡回の設定を表しません。有効化後の測定には起こしも混じります。

## Antigravity の手動測定

信頼できる自分の既定の記録を使い、リポジトリのルートで実行します。

```sh
python3 -B measure_agy.py
```

終了値0で集計 JSON が1件出ます。`send_enabled=false` と `usage_status=unavailable` を確認し、[評価手引き](docs/evaluation.md#antigravity-の手動測定)に沿って `pairs` と `bands` を読みます。測れるのは Orca の turn 完了間隔です。キャッシュ寿命、費用、便益は不明です。終了値1は入力失敗、2は引数誤りです。停止は再実行をやめるだけです。

判断記録と Orca の DB だけを読み、設定・台帳を変更しません。Antigravity の記録や本文を読まず、外部通信、未確定照会、送信、圧縮、`agy` やアプリの起動を行いません。巡回で `wake` と判断しても Antigravity への送信は無効です。

## 両測定の DB 読み取りと再実行

各コマンドは Orca の DB を読み取り専用で開き、最初の読み取り時点で確定した追加・更新・削除を WAL 分も含めて全組に反映します。未確定の変更やその後の更新は含みません。JSONL の読取時点や終了時点とはずれることがあります。

- Codex は `assumptions.checkpoint_only=false` です。`counts.wal` は接続直前の `-wal` の有無です。
- Antigravity の `wal` は接続直前か切断直後に `-wal` があれば true です。接続中に SQLite が作った場合も含みます。

どちらのフラグも鮮度や反映件数を示しません。測定は DB を更新せず、チェックポイントを強制しません。SQLite が `-shm` の索引や読取位置を更新したり、権限に応じて `-shm` や `-wal` を作成したりすることがあります。

DB を読めない場合は自動再試行せず終了値1で止まり、標準出力は空です。標準エラーには Codex は `measurement failed`、Antigravity は `measure_agy: input unavailable` の1行だけが出ます。入力の有無と読取権限を確認し、副ファイルには触れず、更新が落ち着いてから同じコマンドで全件を再測定してください。

## 動き

1巡で次を行います。時刻はすべて Unix ミリ秒で扱います。

1. 状態ディレクトリを所有者だけが使える権限で用意し、`tick.lock` を排他で取ります。取れなければその巡回は終了値 `75` です。
2. 未確定の送信が台帳に残っていれば、観測中でも照会を続けます。
3. Orca の会話（Claude、Codex、Antigravity の chat）ごとに、更新からの分 b、実作業からの分 a、最新の完了したターンからの分 c を求め、起こすか（wake）、寝かせるか（sleep）、見送るかを判断します。判断は `stage1.jsonl` と台帳の `decisions` に残します。
4. 送信の条件をすべて満たした会話にだけ、Claude は `message`、Codex は固定の既定文を送ります。`/compact` などのコマンドは送りません。

#### 窓の時計

Claude の会話は、現世代の最新の完了ターンからの分 c で窓を決めます。Orca は API を呼ばずに会話の更新時刻を進めることがあり、b で決めると、c が窓の中にある巡回を早すぎとして通り過ぎ、b が窓に入るころには c が60分を過ぎて送れなくなるためです。更新だけが進んでも、同じ完了の窓は動きません。Codex は c の18分以上24分未満に固定し、Antigravity は b で観測だけを行います。以下の「窓の時計」はこの値で、Codex 以外の窓は `start` 以上 `end` 未満（分、丸めない）です。worker の再確認、常に起こす会話の制御、送信の直前も同じ時計で判断します。

#### 判断の順

上から順に、最初に当てはまったもので決まります。

1. 更新時刻が正の整数で現在以下でなければ `time_unknown`、世代が分からなければ `epoch_unknown` です。
2. bot が停止中なら `bot_inactive`、状態が done でなければ `not_done` です。
3. 窓の時計が分からない、または負（未来の完了）なら `time_unknown` です。Claude と Codex の完了が分からないときに b で代わりにしません。
4. Codex ではこの項の `start` と `end` を18と24に読み替えます。窓の時計が `start` 未満なら `early`（早すぎ）、`end` 以上なら `outside_window`（窓の外）です。同じ更新の前回の判断が `early` だったときだけ `miss`、それ以外は `cold` と記録します。
5. 窓の中では、圧縮済みなら sleep、Home と、稼働中の直属の worker を待つ会話は wake、終了した worker は sleep、残りは a が `idle` 未満なら wake、以上なら sleep です。依頼の情報や a が分からなければ保留します。26回以上続けて起こした会話は、窓の中で worker の一覧を取り直してから判断します。
6. 同じ世代に未確定の送信が残る会話は `receipt_unknown` で送りません。
7. `exclude`、稼働中の定期パルス、`always` の順で最初に当てはまる制御を適用します。前の二つは抑止です。`always` は、窓の時計で窓の中にあり、done で、世代と受理が分かっている会話を、圧縮済みでも wake にします。更新時刻・世代・完了の時刻が不正・不明な会話は覆しません。
8. c が0以上60未満でなければ `unsafe_c`、worker の取り直しに失敗すれば `worker_unknown` を `safety` に記録し、送りません。
9. ここまで wake で安全確認を通った Claude の会話は、キャッシュの先頭に関わる変更を検査します（後述）。未解消の変更があれば `prefix_changed`、確かめられなければ `prefix_unknown` です。続けて記録から最後の呼び出しと応答を確かめ（後述の「Claude の呼び出しの確認」）、確かめられなければ `api_unknown`、呼び出しから60分以上たっていれば `api_expired` で送りません。どれも `always` では覆せず、送信を無効にしているときも同じ検査をします。

### Claude と Codex の予約前の再確認

最新の委任が完了または失敗でも、Home、会社を問わず稼働中の直属の配下がいる親、`always` のいずれかなら上記の優先順を保ちます。圧縮済みを覆せるのはこのうち `always` だけです。最新の委任が不明なら `dispatch_unknown`、直属の配下に一つでも状態不明があれば `worker_unknown` とし、これらの例外でも送りません。

1. 初回に送信候補となり、週次の停止と巡回枠の確認を通った会話だけ、worker 全ページ、bot と所属会話、agent の順に一覧を取り直します。取得失敗や元の bot 所属の消失は `role_unknown`、agent の照合不一致は従来の `changed` です。追加の読み取りも巡回の CLI 上限に含み、予算切れなら終了値1で巡回を終えます。
2. 最新の完了と窓、Claude では先頭と呼び出し、Codex では利用通知を再確認し、直前の時刻で実作業からの経過を計算し直します。委任終了、配下の離脱、bot の停止・閉鎖、パルス開始などで wake の条件を失えば `role_changed` です。
3. 重複と日次上限を通った後、予約直前の時計で、同じ会話・世代の本人入力（host または device）を調べます。応答前や非表示も含め、0〜60,000 ms 前なら `recent_input` です。由来の構造が壊れている、本人入力の時刻が欠けている、不正、未来、時計が逆行した、または読み取れない場合は `input_unknown` を優先します。古い時刻欠落でもその世代の保留が続きます。

これらの保留では予約・週次加算・巡回枠の消費はありません。[評価の手引き](docs/evaluation.md)で理由ごとに数えます。入力途中の下書きや待ち行列は一覧から分かりません。通常の送信に `--now` は付けませんが、最終確認から送信までの入力や役割変更、キュー投入は防ぎ切れません。事後の停止条件に該当したら `send` を `false` にし、台帳を残して未確定の照会を続けます。

### 常駐と巡回の予定

`--daemon` を付けると常駐し、各時の00、05、…、55分（Unix ミリ秒で300000の倍数）を巡回の予定にします。前の巡回の終了から待ち時間を数えないので、処理時間の分だけ開始が遅れていくことはありません。`--daemon` を付けない手動の実行は、従来どおり1巡して終わります。

- 起動・再起動の後は、現在より後の最初の予定から始めます。起動より前の予定や、再起動で中断した巡回はやり直しません。
- 次の予定までは最大1秒ずつ待ち、そのたびに時計を読み直します。
- 巡回が次の予定を越えて続いたら、終了時刻より前の予定を飛ばし（`overrun`）、終了の直後に追いかけて実行しません。たとえば12:00に始めて12:07:51に終われば、12:05を飛ばして12:10に巡回します。予定ちょうどに終われば、その予定は実行します。
- 睡眠や時計の前進で予定を過ぎていたら、現在以前で最新の予定だけを実行し、それより古い予定は飛ばします（`delayed`）。まとめて連続実行はしません。時計が戻ったときは処理済みの予定を繰り返さず、次の予定まで待ちます。大きく戻ると、その分だけ巡回しない時間が続きます。
- 巡回ごとに設定を読み直します。Codex の専用スレッドは予約前と送信直前にも設定を読み直し、変化や読み取り失敗で見送ります。開始済みの送信は取り消せません。設定が不正ならその巡回は送信せずに終了値 `64` を記録し、前の設定も使いません。直せば次の巡回から再開します。
- 巡回の終了値（`0`、`1`、`2`、`64`、`75`）は記録して、次の予定へ進みます。
- 常駐同士は `daemon.lock` で排他します。巡回の中では手動の実行と同じ `tick.lock` を取るので、手動の実行と重なった側はその回を終了値 `75` で終えます。手動巡回と停止解除はさらに `codex.lock` を取り、専用側の送信・確定と競合すれば終了値 `75` で戻ります。手動巡回の照合は同期です。
- `SIGTERM` を受けると新しい巡回を始めず、専用側の新規送信を止めます。実行中の巡回・SQL・送信の後始末を待つため、終了に時間がかかることがあります。
- 巡回の記録（`schedule.jsonl`）を書けない、または想定外の例外が起きたときは、固定の診断を標準エラーに出して終了値 `1` で終わり、launchd の再起動に任せます。
- 常駐は起動したときの `keeper.py` を使い続けます。本体を更新したら、後述の「本体を更新したとき」の手順で登録し直します。

LaunchAgent は `KeepAlive` で常駐を保ち、終了すると終了値にかかわらず再起動します。短い間隔で終了を繰り返すと、launchd が再起動を遅らせます。`launchctl kill` やプロセスの終了だけでは再起動するので、止めるときは後述の「停止」の手順で登録を解除します。

### CLI の上限

手動・常駐とも、1巡のすべての Orca CLI の呼び出し（初期の一覧と全ページ、bot ごとの取得、未確定の照会、worker の再確認、手掛かり、送信直前の一覧、送信と待機）で次の上限を共有します。

- 試行は再試行を含めて最大256回、待ち時間は合計180秒です。各試行の打ち切りは、15秒と残り時間の短い方です。
- 読み取り（`orchestration worker-list`、`bot list`、`bot chats`、`agent list`、`agent read`、`agent wait`）がタイムアウトしたときだけ、同じ引数で直ちに1回やり直します。不正な応答やエラーの応答はやり直しません。送信（`agent send`）は理由を問わず一度だけです。
- 上限に達したら、その巡回の残りの判断をやめて終了値 `1` で終わります。取得途中の一覧では判断も送信もしません。送信の予約の前に送信1回分の枠と残り時間を確かめ、足りなければ送りません。予約した後の送信の応答が分からなければ、従来どおり未確定として次の巡回で照会します。

### 送信の条件

次をすべて満たすときだけ送ります。

- 初回と予約前の両方で、役割・停止の確認を経た判断が wake。予約直前に本人入力の検査も通る。
- 設定の `send` と `owner_log_ready` が両方とも `true`。
- `verified` に相手の提供元があり、Codex はさらに `codex_send=true`。
- c が判断のときと送信の直前の両方で 0 以上60未満（直前で外れれば `unsafe_c`）。
- Claude は判断のときと送信の直前の両方で、キャッシュの先頭に関わる未解消の変更がなく、呼び出しの確認を通る。送信の直前は、判断のときと同じ呼び出しと応答（時刻の組）であることも求め、先頭の検査を通っても時刻が違えば `api_unknown` で止める。
- 送信の直前にもう一度、一覧が完全であること、会話が一意で種類・提供元・作業場所・世代・更新時刻が変わっていないこと、状態が done であることを確かめる。最新の完了ターンが判断のときと変わっている、または更新時刻が現在より後なら `changed` で止める。直前の時刻で窓の時計が窓の外なら `expired` で止める。
- 同じ会話・世代で、同じ更新時刻にも同じ完了ターンにも、まだ送信を試みていない（試みていれば `duplicate`）。更新時刻だけが変わっても、同じ完了ターンには再び送らない。予約は両方を台帳に一度に確定してから送り、送信が失敗・中断しても消さない。
- その巡回でまだ10件送っていない。
- 同じ会話の当日の予約が24件未満。24件以上なら `daily_limit` で保留します。世代・役割・提供元・プロセスが変わっても `session_id` で合算し、`always` でも解除できません。日次上限だけを外す設定はありません。
- 週次費用の未解除の停止がなく、時計逆行による未来の未集計週がない。

### 日次上限と再開

送信設定や対象の条件を満たさない場合、未確定や先頭・呼び出しの検査で保留した場合、巡回枠がない場合（`limit`）は日次判定に進みません。直前の再確認と CLI 予算の確認を通った後、予約時にまず重複を調べ、次に日次上限を調べます。

基準は直前確認の `send_ms` です。UTC 0時（日本時間9時）から次の0時未満を1日とし、Claude は観測後に日付が変われば新しい日を使います。Codex は検査中に日付が変わると見送り、次巡に再判定します。確定や配送が翌日でも予約日は変わりません。日界を挟めば短時間に両日の枠を使えるため、任意の連続24時間や到着日ごとの上限は保証しません。正しい端末時計と同じ台帳の継続利用が前提です。

24件以上なら `decisions` と `stage1.jsonl` に `action=none`、`reason=daily_limit`、`result=observe` を記録します。後者は `effective=none` で、適用した `control`、`send_ms`、`send_c` が残ります。送信も予約もせず、巡回枠と終了値に影響しません。翌 UTC 日に自動で通常判定に戻り、重複や未確定による禁止は残ります。

調査時は `send` を `false` にして次巡から送信を止め、未確定の照会を続けます。状態ディレクトリで次の `sample` を対象の会話 ID に置き換え、読み取り専用で予約数と保留時刻を調べます。保留時刻は観測時刻で、日番号の根拠には使いません。

```sh
sqlite3 -readonly keeper.sqlite3 <<'SQL'
SELECT quota_day, count(*) FROM attempts
WHERE session_id='sample' GROUP BY quota_day ORDER BY quota_day;
SELECT at_ms, reason FROM decisions
WHERE session_id='sample' AND reason='daily_limit' ORDER BY at_ms;
SQL
```

時計、旧予約の取り込み、未確定と送信条件を確認し、必要な場合だけ送信を戻します。解除のために履歴を消さないでください。

### キャッシュの先頭の変更

Claude Code は、読み込んだ設定による道具の許可と MCP の構成で道具の一覧を作り、キャッシュの先頭に置きます。それらの設定が変わった後に先頭がまだ描き直されていなければ、次のリクエストで先頭が変わり、定期連絡だけのために文脈の大半を書き直すことがあります。最後の描き直しより後の変更を調べ、通常の設定ファイルについては、同内容の再保存と変更後の十分な再読を区別します。

基準の時刻は次のように求めます。

1. Orca の現世代の、最新の完了したターンの ID が `legacy:claude:<UUID>:…` の形なら、その UUID の Claude Code の記録（`<--claude-dir>/projects/*/<UUID>.jsonl`）をちょうど1件探します。サブエージェントの記録は探しません。
2. 記録のうち、その会話の行（サイドチェーンを除く）から、次の2種類の最後の行をそれぞれ選びます。
   - 指示の読み込み（`type` が `attachment` で `attachment.type` が `instructions`）。`reason` の有無や値は問いません。
   - リクエストの形の記録（`type` が `api-request-shape`）。
3. 両方の時刻のうち新しい方を基準にします。リクエストの形の記録がなければ指示の読み込みの時刻です。作業場所は常に、最後の指示の読み込みの行の `cwd` です。

たとえば、設定を更新した後に `reason` のない指示の読み込みや `cwd` のないリクエストの形の記録が残っていれば、先頭は更新を反映して描き直されたとみなし、それ以前の設定の更新だけでは止めません。その後にスキルを更新しても止めません。逆に、最後の描き直しの後に設定を更新し、十分な再読がないままターンが完了した会話は、`prefix_changed` で止めます。

初見では更新時刻（ナノ秒）が基準より後なら変更とみなし、同じ時刻は通します。表のファイルがシンボリックリンクなら、リンク自身と参照先の両方の時刻を見ます。`--claude-dir`、作業場所、作業場所の `.claude` がリンクなら、リンク自身の時刻も見ます。ディレクトリ自体（リンクの参照先を含む）の更新時刻は見ません。

| 場所 | 調べるもの |
|---|---|
| `--claude-dir`（既定 `~/.claude`） | `settings.json`、`settings.local.json` |
| 作業場所 | `.claude/settings.json`、`.claude/settings.local.json` |
| 作業場所 | `.mcp.json` の更新時刻 |
| `--claude-json`（既定 `~/.claude.json`） | 全体または作業場所の `mcpServers` が空でないときだけ、ファイル自体の時刻 |

**通常の設定ファイル4か所**（表の最初の2行）には、既定で次の2つの判定を使います。

1. **前回と内容が同じなら変更時刻を進めません。** 空白とオブジェクトのキー順に加え、最上位の `hooks`（値の型を問わず）と `spinnerTipsEnabled`（真偽値のみ）の追加・変更・削除を比較から除きます。たとえば `UserPromptSubmit` の設定から `async: true` を外しただけなら、送信直前でも新たに保留しません。hook の実行結果や副作用、次の要求のキャッシュ命中は保証しません。権限、ツール、MCP、`idleCompaction`、未知の項目も含め、ほかは配列順、型、数値の表記まで比較します。前回から内容が変われば同時刻や過去の時刻でも変更とみなし、再保存で未解消の変更は消えません。既知の削除や通常ファイルとリンクの切替は、同じ描き直しの基準で履歴が残る間は解除しません。
2. **変更後の最新要求で入力の90%以上をキャッシュから読めたら、今回だけ通常設定の保留を解きます。** 同じ会話の主系列で、最後の `api-request` から末尾までの `assistant` がちょうど1行であることが必要です。要求時刻の重複・逆行、異常な系列フラグ、未完や分割応答では解除しません。最後の変更時刻より厳密に後に要求が始まり、後述の呼び出しの確認も通る場合に限ります。次の要求が部分ヒットなら再び保留します。

たとえば8時40分に設定を変え、描き直しの記録が増えなくても、8時55分の要求で再読84,000、書込3,200、通常入力100なら、設定による保留を解けます。完了からの窓と要求開始からの60分の期限は変わりません。送信直前に設定の有無・比較した内容・描き直しの基準・作業場所が変われば `prefix_changed`、解除に使った要求と応答の時刻や使用量だけが変われば `prefix_unknown` で止めます。再検査で保留になった場合はその理由を優先します。

設定は UTF-8 の JSON オブジェクトとして読みます。古いファイルでも空・破損・重複キー・非有限数、読み取り中の置換は検査不能です。比較履歴は常駐プロセス内だけで、入力元、会話と世代、Claude の識別子、作業場所、描き直しの基準ごとに直近256組までです。単発実行、再起動後、履歴から外れた場合は初見です。初見では更新時刻で判定するため、`hooks` だけの編集でも保留することがあります。`.mcp.json`、ユーザー JSON の MCP、リンクを通る設定は従来の時刻検査を続け、再読で解除しません。

`--claude-dir/skills` と作業場所の `.claude/skills` 以下、`CLAUDE.md`、`AGENTS.md`、自動メモリーの `MEMORY.md` は調べません。これらの更新、消失、リンク切れでは止めず、保留もしません。初見で表のファイルや作業場所の `.claude` ディレクトリがない場合は削除とみなしません。

次の場合は `prefix_unknown` で保留します。対応する形のターンで、ID が不正、記録が見つからない・複数ある・壊れている・読み取り中に変わった、指示の読み込みがない、どちらかの種類の最後の行の時刻が欠けている・不正・ターンの完了や判断の時刻より後、作業場所がない・ディレクトリでない・Orca の作業場所と一致しない、表のファイルがリンク切れ・通常のファイルでない・権限不足や走査中の消失で読めない、`--claude-json` の MCP 設定の形が不正な場合です。最後の行が不正なときに古い行へ戻ることはしません。保留はその会話だけで、ほかの会話は通常どおり判断します。変更と読み取りの失敗が両方あれば `prefix_changed` を優先します。

結果は `stage1.jsonl` と台帳の `decisions` の両方に、`action` が `none`、`reason` が `prefix_changed` または `prefix_unknown`、`effective` が `none`、`result` が `observe` で残ります。`control` は適用した制御のまま（`always` など）、元の判断の理由はこの理由で置き換わります。観測だけのときも送信を有効にしたときも同じで、送信の予約も1巡10件の枠の消費もありません。送信の直前には最新のターンを取り直して同じ基準で検査し、そこで止めた場合も同じ記録になり、`send_ms` と `send_c` は付きません。この理由だけで終了値は変わりません。

#### 検出の限界

- 初見では `touch` でも変更とみなします。特に MCP の設定があると、`~/.claude.json` は頻繁に書き換わり得るため、止まりやすくなります。
- 指示の読み込みかリクエストの形の記録のどちらか一方が追記されるだけで基準が進みます。Claude Code が実際には設定を読み直していなくても、それ以前の更新は見逃します。
- 描き直しの印が記録に残らなければ、古い時刻を基準にして止め続けることがあります。
- 履歴に残らない削除や時刻を保った置き換え、観測の間に元に戻った編集、設定を読んでから記録に残るまでの変更、親ディレクトリの指示、外部の MCP サーバー側の変更、ここに挙げていない読み込みは検出しません。
- 調べないファイル（スキル、`CLAUDE.md`、`AGENTS.md`、`MEMORY.md`）の変更だけで先頭が変わる版や構成があっても、検出しません。
- ターンの ID が `legacy:claude:` で始まらない従来の形の会話は、記録と結び付けられないため検査しません。この形では変更を検出できません（後述の「従来の形の限界」）。
- 検査と送信は不可分ではなく、最後の検査の後の変更は防げません。キャッシュそのものを確かめた結果ではありません。

#### 保留が続くとき

1. `stage1.jsonl` で、その `session_id` の `reason` が `prefix_changed` か `prefix_unknown` かを確かめます。
2. `prefix_changed` なら、その会話の記録で最後の指示の読み込みとリクエストの形の記録の時刻を確かめ、上の表のファイルのうち、それより後に更新したものがないかを確かめます（`stat -f '%Sm %N' <ファイル>` など）。通常設定では同時刻の内容変更や削除も対象です。変更より後の最新要求と応答の数、下記の使用量も確かめます。
3. 会話を Claude Code で再開して先頭が描き直され、記録に新しい指示の読み込みかリクエストの形の記録が残れば、それ以前の更新だけでは止めなくなります。
4. `prefix_unknown` が続くなら、`--claude-dir` と `--claude-json` が実際に使っている場所を指しているか、記録が移動・削除されていないか、記録の最後の行の時刻や `cwd` が正しいか、権限で読めないものや不正な設定 JSON がないかを確かめます。

### Claude の呼び出しの確認

完了の時刻は、キャッシュを作った呼び出しより遅れることがあります。そこで Claude の会話は、窓の時計とは別に、記録から最後の呼び出しと応答を確かめます。先頭の変更の検査と同じ記録の1回の読み取りで行います。

1. 最新の完了ターンの ID が `legacy:claude:<UUID>:…` の形なら、先頭の変更の検査と同じ記録の、その会話の行（`sessionId` が一致し、サイドチェーンでない行）から、最後の `api-request` の行（呼び出し）と最後の `assistant` の行（応答）をファイルの順で選びます。`assistant` の行は `message.usage` が空でない辞書のときだけ応答とみなします。最後の行が条件を満たさなくても古い行には戻らず、最後の `api-request` より後に応答がなければ応答はないものとします。添付やリクエストの形の記録、ほかの会話の行では代わりにしません。
2. どちらかがない、時刻が読めない、または「0 < 呼び出し ≤ 応答 ≤ 最新の完了 ≤ 現在」が成り立たなければ `api_unknown` です。
3. 呼び出しから現在まで60分以上なら `api_expired` です。
4. 送信の直前にも記録を読み直し、送信の直前の時刻で同じ確認をします。呼び出しと応答の時刻の組が判断のときと違えば `api_unknown` です。

通常設定の保留を解くときだけ、`message.usage` の `cache_read_input_tokens`（再読）、`cache_creation_input_tokens`（書込）、`input_tokens`（通常入力）を調べます。すべて真偽値を除く非負整数で、再読が正、かつ再読 ≥ 9 ×（書込 + 通常入力）が条件です。90% はこのツールの仮説で、次回のヒットを保証しません。設定差がなければ従来の空でない辞書で足ります。

記録の残り方は先頭の変更の保留と同じで、`action`・`effective` が `none`、`reason` がこの理由、`result` が `observe`、`control` は適用した制御のままです。送信の予約も1巡10件の枠の消費もなく、ほかの会話には及ばず、この理由だけで終了値は変わりません。先頭の変更の結果（`prefix_changed`、`prefix_unknown`）があればそちらが優先です。送信の直前にこの理由で止めた行には、先頭の変更の保留と違い `send_ms` と `send_c` が付きます。

これは時刻の並びの確認です。呼び出しとターンの厳密な対応や、サーバーのキャッシュが残っていることは示しません。確認の後、送信までの間の変更も防げません。

`api_expired` は、最後の呼び出しから60分以上たった会話で、次に会話が使われるまで続きます。`api_unknown` が続くなら、その会話の記録の最後の `api-request` と `assistant` の行、それぞれの時刻と `usage`、最新の完了の時刻との前後を確かめます。従来の形の会話なら、次の限界によるものです。

#### 従来の形の限界

ターンの ID が `legacy:claude:` で始まらない従来の形の会話は、記録と結び付けられず、呼び出しを確かめられません。送信できる範囲を広げないよう、この形では c に加えて b も窓の中のときだけ通し、b が窓の外なら `api_unknown` で保留します。そのため従来の形では、更新だけが進んだ会話の見逃しは前の版と同じく残り、先頭の変更も検出しません。ID が空・文字列でない、`legacy:claude:` の後の形が不正などの場合はこの例外に当たらず、`prefix_unknown` です。

`owner_log_ready` は、送信記録（`sends`）を読む側の準備ができたことを示す設定です。送信記録を読む仕組みを用意し、後述の「記録の読み方」で確認してから `true` にしてください。

## 設定

設定は JSON で、次のキーだけを受け付けます。未知のキーや型の違いがあれば巡回せず、終了値 `64` で終わります。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `send` | 真偽 | `false` | 送信を許可する |
| `codex_send` | 真偽 | `false` | Codex への追加の送信許可 |
| `compact_observe` | 真偽 | `false` | Claude の圧縮候補を判断行に記録する |
| `prefix_recheck` | 真偽 | `true` | 通常設定の内容比較と変更後の再読判定を使う |
| `owner_log_ready` | 真偽 | `false` | 送信記録の読み手の準備ができた |
| `verified` | 文字列の配列（`"claude"`、`"codex"`） | `[]` | 動作を確かめた提供元。Codex は追加の許可も必要 |
| `always` | 文字列の配列 | `[]` | 窓の中なら圧縮済みでも起こす会話のセッション ID |
| `exclude` | 文字列の配列 | `[]` | 送らない会話のセッション ID |
| `start` | 整数（`53` または `54`） | `53` | 窓の始まり（Claude は完了から、Antigravity は更新からの分。Codex は固定） |
| `end` | 整数（`start` より大きく `59` 以下） | `59` | 窓の終わり（Claude は完了から、Antigravity は更新からの分。Codex は固定。上端を含まない） |
| `idle` | 正の整数 | `180` | 実作業からこの分を過ぎた会話は寝かせる |
| `message` | 文字列 | `[見張り番] 定期連絡です。作業せず NO_REPLY だけで答えてください。` | Claude に送る定型文 |

`prefix_recheck` を `false` にすると、次巡で比較履歴を破棄し、以前の更新時刻と呼び出しの検査に戻ります。送信自体を止めるには `send` を `false` にします。台帳の移行は不要です。

セッション ID は `orca agent list --json` の `orcaSessionId` の値で、接頭辞 `orca_session_id:` は付けません。`message` は `[見張り番] ` で始まり、空白以外の本文を含む、印字可能な160文字以内の文字列です。

### 圧縮候補の観測

`send` を `false` のまま `compact_observe` を `true` にし、次巡から `stage1.jsonl` の新しい行を確認します。手動・常駐とも Claude の chat で窓を逃した行、維持を保留した行、実作業から `idle` 分以上たって寝かせた行にだけ `compact` が付きます。[対象表と集計例](docs/evaluation.md#圧縮候補の観測)で `trigger` 別の判断件数と `reasons` 別の不足件数を確認できます。同じ会話の保留は巡回ごとに数えます。

本人入力からの経過はミリ秒、費用の三額は 10⁻⁸ 米ドル相当です。現在は入力中かどうか、待ち行列、比較費用が不明（`null`）なので `candidate` は常に `false` です。`/compact` は送りません。起こしの判断、日次24回の上限、週次費用による停止は変わりません。

`false` に戻すかキーを削除すると次巡から追記をやめ、過去行は残ります。旧版に戻す前には未知キーになるため必ず削除します。

## 引数と既定の場所

| 引数 | 省略したとき | 指定したとき |
|---|---|---|
| `--weekly-cost` | 集計しない | 週次費用を判定・再表示する。送信しない |
| `--resume-cost YYYY-MM-DD` | 解除しない | 最古の停止を解除する。明示した設定で送信無効が必要 |
| `--daemon` | 1巡して終了する | 常駐し、5分ごとの予定で巡回する |
| `--orca-cli` | `/Applications/Orca.app/Contents/Resources/bin/orca` | その実行ファイルを使う |
| `--orca-dir` | `~/Library/Application Support/Orca` | `agent-session-domain.db` と `orchestration.db` の親ディレクトリ |
| `--state-dir` | `~/.local/state/cache-keeper` | `tick.lock`、`codex.lock`、`keeper.sqlite3`、`stage1.jsonl`、`daemon.lock`、`schedule.jsonl` の親ディレクトリ |
| `--config` | 空の設定（観測だけ） | その JSON だけを読む |
| `--codex-dir` | `~/.codex` | sessions を含む絶対パス |
| `--claude-dir` | `~/.claude` | Claude Code のユーザー設定と `projects` の親ディレクトリ |
| `--claude-json` | `~/.claude.json` | ユーザーとプロジェクトの MCP 設定を含むファイル |

- `--config` を省いた手動の実行は、送信できる設定ファイルがあっても読まずに観測だけを行います。常駐の plist は `--config ~/.config/cache-keeper/config.json` の絶対パスと `--daemon` を明示します。
- 指定した値はそのまま使い、失敗しても既定の場所で再試行しません。絶対パスで指定してください。`--claude-dir` と `--claude-json` は絶対パスでなければ終了値 `2` で終わります。`--claude-dir` の指定先がなければ、検査する会話は `prefix_unknown` で保留されます。`--claude-json` の指定先がなければ MCP の設定がないものとして扱います。
- `--claude-dir` と `--claude-json` は別々に既定へ戻ります。Claude Code の設定を既定と違う場所に置いている場合は両方を確かめ、常駐の plist にも同じ引数を足してください（旧版からの移行では手順6で引き継ぎます）。例：`python3 -B keeper.py --claude-dir /path/to/claude-config --claude-json /path/to/claude.json`
- 先頭の比較用ハッシュ、会話本文や設定の内容、パスは出力しません。台帳内の対応付けに使う識別子は週次報告には含めません。
- `--orca-cli` には信頼できる実行ファイルだけを指定してください。
- 台帳と排他は状態ディレクトリごとです。同じ Orca を複数の状態ディレクトリから巡回しないでください。記録の読み手にも同じ状態ディレクトリを設定します。

## 終了値

| 値 | 意味 |
|---|---|
| `0` | 正常 |
| `1` | Orca の CLI・データベースからの取得、または状態の保存に失敗した。CLI の上限に達した |
| `2` | 送信が未確定・競合・失敗した、未確定の照会が終わっていない、または引数の誤り |
| `64` | 設定が不正 |
| `75` | ほかの巡回が実行中（排他を取れない） |

途中まで書いた記録は消しません。

上の表は手動の実行と、常駐の各巡回の終了値です。常駐の巡回の終了値は `schedule.jsonl` の `finish` に残ります。常駐そのものの終了値は次のとおりで、どれでも launchd が再起動します。

| 値 | 意味 |
|---|---|
| `0` | `SIGTERM` を受けて止まった |
| `1` | 状態ディレクトリ、`schedule.jsonl` の書き込み、または想定外の例外で続けられない |
| `75` | ほかの常駐が `daemon.lock` を持っている |

## 導入

以下はリポジトリを置いたディレクトリで実行します。

### 1. 手動で観測する

```sh
python3 -B keeper.py; echo "exit=$?"
tail -n 3 ~/.local/state/cache-keeper/stage1.jsonl
```

`--config` を付けないので送信しません。終了値と `stage1.jsonl` の判断を確かめます。

### 2. 設定を置く

既存の設定は上書きしません。ファイルがないときだけ設定例を写します。

```sh
mkdir -p -m 700 ~/.config/cache-keeper
test -e ~/.config/cache-keeper/config.json \
  || install -m 600 config.example.json ~/.config/cache-keeper/config.json
python3 -B keeper.py --config ~/.config/cache-keeper/config.json; echo "exit=$?"
```

設定例は `send` と `owner_log_ready` が `false`、`verified` が空なので、観測だけです。

### 3. plist を生成して検査する

テンプレートの `__PYTHON__`、`__KEEPER__`、`__CONFIG__` に、Python、`keeper.py`、設定の絶対パスを埋めます。生成先がすでにあれば上書きせずに失敗します。

```sh
python3 -I - <<'PY'
import plistlib
import sys
from pathlib import Path

assert sys.version_info >= (3, 10), "Python 3.10 以上が必要です"
repo = Path.cwd().resolve()
keeper = repo / "keeper.py"
config = Path.home() / ".config/cache-keeper/config.json"
out = Path.home() / ".config/cache-keeper/com.chemitaro.cache-keeper.plist"
if not keeper.is_file() or not config.is_file():
    sys.exit("keeper.py または設定がありません")
values = {
    "__PYTHON__": sys.executable,
    "__KEEPER__": str(keeper),
    "__CONFIG__": str(config),
}
job = plistlib.loads((repo / "com.chemitaro.cache-keeper.plist.template").read_bytes())
job["ProgramArguments"] = [values.get(a, a) for a in job["ProgramArguments"]]
if any("__" in a for a in job["ProgramArguments"]):
    sys.exit("置換されていない欄があります")
with out.open("xb") as f:
    plistlib.dump(job, f)
print(out)
PY
plutil -lint ~/.config/cache-keeper/com.chemitaro.cache-keeper.plist
```

生成された plist は、ラベル `com.chemitaro.cache-keeper`、Python の `-IB`、`--config` とその値の後ろの `--daemon`、常駐と再起動（`KeepAlive`）、`ProcessType` の `Standard` を指定します。旧版の `StartInterval` や `StartCalendarInterval` はなく、併用しません。

### 4. 登録する

同じラベルの二重登録はしません。旧版を登録している場合はここでなく、後述の「旧版からの移行」に従います。まず未登録で、配置先にファイルがないことを確かめます。

```sh
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper >/dev/null 2>&1 \
  && echo "登録済みです。先に停止してください"
test -e ~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist \
  && echo "配置先にファイルがあります"
```

どちらも表示されなければ配置して登録し、状態を確かめます。

```sh
mkdir -p ~/Library/LaunchAgents
install -m 644 ~/.config/cache-keeper/com.chemitaro.cache-keeper.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper
```

`launchctl print` の `state = running` と、次の予定から `schedule.jsonl` に `start` と `finish` が追記されることで常駐を確かめます。常駐は予定の間も待機して動き続けるので、待機中も `running` のままです。

### 5. 週次費用のジョブを登録する

先に旧版の送信を止め、未確定の照会を済ませます。旧版と併用しません。新版も `send=false` のまま巡回を一度完了させ、台帳を準備します。初期化は巡回だけが行います。以下はリポジトリ直下で既定の場所を使う例です。常駐版と同じ Python を使い、個別の設定や `--state-dir`、`--orca-dir`、`--claude-dir` を使う場合は、生成時の引数と手動実行の両方を常駐版にそろえてください。

<!-- cost-install -->
```sh
(
set -eu
label=com.chemitaro.cache-keeper.cost
domain=gui/$(id -u)
generated="$HOME/.config/cache-keeper/$label.plist"
dest="$HOME/Library/LaunchAgents/$label.plist"
test ! -e "$dest" && test ! -L "$dest" || exit 1
if launchctl print "$domain/$label" >/dev/null 2>&1; then exit 1; fi
python3 -IB - "$generated" <<'PY'
import json, plistlib, sys
from pathlib import Path
out = Path(sys.argv[1])
config = out.parent / "config.json"
keeper = Path.cwd().resolve() / "keeper.py"
if sys.version_info < (3, 10) or not keeper.is_file() or json.loads(config.read_text()).get("send") is not False:
    sys.exit("Python と本体、送信停止を確認してください")
job = plistlib.loads(Path(out.name + ".template").read_bytes())
paths = {"__PYTHON__": sys.executable, "__KEEPER__": str(keeper), "__CONFIG__": str(config)}
job["ProgramArguments"] = [paths.get(a, a) for a in job["ProgramArguments"]]
with out.open("xb") as f:
    plistlib.dump(job, f)
PY
plutil -lint "$generated"
mkdir -p "$HOME/Library/LaunchAgents"
install -m 644 "$generated" "$dest"
launchctl bootstrap "$domain" "$dest"
launchctl print "$domain/$label"
)
```

このジョブはログイン時と3600秒ごとに一度だけ動きます。常時 running である必要はありません。スリープ中や実行中に機会を逃した場合は次の起動で追いつきます。登録後は実行回数と最終終了値を確認し、次の手動実行の JSON と台帳を照合します。毎週月曜01:05 UTC 以降の最初の実行後にも確認します。

```sh
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper.cost
python3 -IB keeper.py --config "$HOME/.config/cache-keeper/config.json" --weekly-cost
sqlite3 -readonly "$HOME/.local/state/cache-keeper/keeper.sqlite3" <<'SQL'
SELECT report FROM cost_weeks WHERE provider='claude' AND status!='open' ORDER BY week DESC LIMIT 4;
SELECT week,cost_late FROM cost_weeks WHERE provider='claude' AND cost_late IS NOT NULL ORDER BY week DESC;
SELECT week FROM cost_weeks WHERE provider='claude' AND status='open' ORDER BY week LIMIT 1;
SELECT date(week/1000,'unixepoch'),stop FROM cost_weeks WHERE provider='claude' AND stop IS NOT NULL AND resumed_ms IS NULL ORDER BY week;
SQL
```

- UTC 月曜0時に終了して65分経った最古の未集計週を各提供元につき一回に一週ずつ処理します。対象がなければ直近の終了週を再表示します。空週は `empty` で0対0です。初回予約週は部分週です。予約前の旧行は遡って計上しません。
- 終了値0は `under`、`equal`、`empty` です。同額なら継続を手動で判断し、止めるなら設定を false にします。終了値2で JSON があれば `over`（超過）か `unknown`（欠測）です。JSON のない2は引数を確認します。64なら設定、1なら参照先・権限を修正します。75は競合か観測待ちなので次回を待ちます。
- 超過は `cost_over`、同一提供元で連続する2暦週の欠測は `cost_unknown_streak` で、新しい予約を止めます。空週は連続を切ります。単発欠測や未集計では送り続けます。既存の配送は取り消せません。強制指定や再起動でも停止は残ります。
- 週末から24時間以上 open なら巡回が最古の週に一度だけ `cost_late`（初回検知時刻）を記録します。期限どおりの観測待ちでも検知し得ます。標準エラーは保存されるとは限らないので上記 SQL で確認してください。未集計の間は超過を検出できません。登録・終了値を確認し、期限を過ぎた open がなくなるまで手動実行を繰り返します。古い形式で UUID を特定できない場合など、連続欠測の原因は[評価手引き](docs/evaluation.md#週次費用の読み方)に沿って調べます。

#### 停止後の再開

以下は Claude の手順です。Codex は[専用の解除手順](#codex-の有効化)を使います。

設定に `"send": false` を明記し、進行中の巡回終了を確認します。原因、対策、再開判断を記録し、上の SQL が返す最古の未解除の週初日だけを指定します。日付は例です。

```sh
python3 -IB keeper.py --config "$HOME/.config/cache-keeper/config.json" --resume-cost 2026-12-14
```

終了値0なら解除時刻を確認します。失敗時は設定・日付・巡回との競合を確認してください。別の停止が残っていないことを SQL で確かめてから送信設定を戻します。未決着の行は残し、該当会話の `receipt_unknown` は維持します。他の会話は再開できます。過去の欠測は残り、3週連続なら再び止まります。

#### 両ジョブの更新・撤回

送信を無効にして巡回終了を確認し、両方を登録した場合は以下で個別に解除します。エラー時は登録と配置の状態を確認し、解除済みのラベルに重ねて操作しません。退避先を控え、台帳と報告を保全します。

<!-- cost-remove -->
```sh
(
set -eu
domain=gui/$(id -u)
dir="$HOME/.config/cache-keeper"
backup=$(mktemp -d "$dir/jobs.XXXXXX")
echo "$backup"
for label in com.chemitaro.cache-keeper com.chemitaro.cache-keeper.cost; do
  launchctl bootout "$domain/$label"
  if launchctl print "$domain/$label" >/dev/null 2>&1; then exit 1; fi
  mv "$HOME/Library/LaunchAgents/$label.plist" "$backup/$label.plist"
  mv "$dir/$label.plist" "$backup/$label.generated.plist"
done
)
```

更新後は手順3〜5で再登録します。旧版に戻すときは週次の停止が効かないため、旧版での送信は無効のままにします。

### 6. 送信を有効にする

観測の結果と送信記録の読み手を確かめたうえで、設定の `send` と `owner_log_ready` を `true`、`verified` を `["claude"]` にして保存します。次の巡回から反映されます。

## 停止

週次ジョブも登録済みなら、完全停止と更新には上の「両ジョブの更新・撤回」を使います。以下の解除例は常駐だけの場合です。

停止は二段階です。どちらでも台帳、`stage1.jsonl`、`schedule.jsonl` は消しません。すでに送った定型文や、送信中のものは取り消せません。

1. 送信の停止：設定の `send` を `false` にして保存します。次の巡回から送らなくなります。実行中の巡回の送信は止まりません。観測と未確定の送信の照会は続きます。
2. 完全な停止：登録を解除し、解除を確かめてから plist を `~/Library/LaunchAgents` の外へ退避します。退避しないと、次のログインで再び登録されて常駐します。

```sh
launchctl bootout gui/$(id -u)/com.chemitaro.cache-keeper
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper >/dev/null 2>&1 \
  || echo "登録は解除されています"
mv ~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist ~/.config/cache-keeper/com.chemitaro.cache-keeper.plist.disabled
```

「登録は解除されています」が表示されなければ、plist を動かさずに原因を確かめます。解除すると常駐に `SIGTERM` が届き、待機中なら1秒以内に止まります。巡回の途中なら完了まで続くか、launchd の待ち時間を過ぎると強制終了されます。強制終了で残った未確定の送信は、再開後の巡回で照会します。

再開するときは、退避した plist を配置先に戻して「導入」の4と同じく登録します。

### 本体を更新したとき

常駐は起動したときの `keeper.py` を使い続けるので、本体を更新したら登録し直します。設定の変更だけなら不要です。テンプレートが変わった版では、「旧版からの移行」に従って plist も作り直します。

```sh
launchctl bootout gui/$(id -u)/com.chemitaro.cache-keeper
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper >/dev/null 2>&1 \
  || launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper
```

## 旧版からの移行

旧版（`StartInterval` で300秒ごとに起動する plist）を登録している環境を、同じ台帳と状態ディレクトリのまま常駐へ切り替える手順です。リポジトリを置いたディレクトリで、同じシェルで続けて実行します。各手順の確認が表示されなければ、先に進まずに止めます。台帳、記録、設定は消しません。

```sh
label=gui/$(id -u)/com.chemitaro.cache-keeper
agent=~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist
generated=~/.config/cache-keeper/com.chemitaro.cache-keeper.plist
config=~/.config/cache-keeper/config.json
backup=~/.config/cache-keeper/backup-$(date +%Y%m%d%H%M%S)
echo "$backup"
```

表示された退避先は、旧版へ戻すときに使うので控えます。

### 1. 送信を止める

設定の `send` を `false` にして保存し、確かめます。旧版では次の起動から反映され、実行中の巡回の送信は取り消せません。

```sh
python3 -I -c 'import json, sys; sys.exit(json.load(open(sys.argv[1])).get("send", False) is not False)' "$config" \
  && echo "送信は止まっています"
```

### 2. 登録を解除する

```sh
launchctl bootout "$label"
launchctl print "$label" >/dev/null 2>&1 || echo "登録は解除されています"
```

巡回の途中で解除すると、その巡回は中断されることがあります。未確定の送信は台帳に残り、次の巡回で照会します。

### 3. 旧版の plist を退避する

配置先と生成先の旧版の plist を、上書きせずに退避先へ移します。退避先がすでにあれば失敗します。

```sh
mkdir -m 700 "$backup" \
  && { test ! -e "$agent" || mv -n "$agent" "$backup/launchagents.plist"; } \
  && { test ! -e "$generated" || mv -n "$generated" "$backup/generated.plist"; } \
  && test ! -e "$agent" && test ! -e "$generated" \
  && ls "$backup" && echo "退避しました"
```

### 4. 旧版の本体を控える

```sh
cp -p keeper.py com.chemitaro.cache-keeper.plist.template "$backup/" && echo "本体を控えました"
git rev-parse HEAD > "$backup/version"
```

Git で取得していない場合、2行目の失敗は無視してかまいません。

### 5. 新版へ切り替える

新版を取得し（`git pull --ff-only` など）、常駐に対応していることを確かめます。続けて、旧版の plist と同じ引数で手動の観測を1回行います（手順1で送信は止めてあります）。

```sh
python3 -IB keeper.py --help | grep -q -- --daemon && echo "新版です"
python3 -B keeper.py --config "$config"; echo "exit=$?"
```

旧版の plist に `--state-dir` などの個別の引数があれば、手動の観測にも同じ引数を付けます。

### 6. 常駐の plist を生成し、個別の引数を引き継ぐ

「導入」の3の生成のスクリプトと `plutil -lint` を実行します（生成先は手順3で空けてあります）。続けて、旧版の plist で `--config` とその値の後ろに足していた引数（`--state-dir`、`--orca-cli`、`--orca-dir`、`--claude-dir`、`--claude-json`）を、同じ順で `--daemon` の後ろへ写します。状態ディレクトリを変えていた場合、同じ台帳を使い続けるにはこの引継ぎが必要です。旧版の plist が配置先になかった場合は、1つ目の引数を `"$backup/generated.plist"` にします。

```sh
python3 -I - "$backup/launchagents.plist" "$generated" <<'ARGS'
import plistlib
import sys
from pathlib import Path

old = plistlib.loads(Path(sys.argv[1]).read_bytes())["ProgramArguments"]
out = Path(sys.argv[2])
job = plistlib.loads(out.read_bytes())
new = job["ProgramArguments"]
if len(old) < 5 or old[1] != "-IB" or old[3] != "--config" or "--daemon" in old:
    sys.exit("旧版の plist の形が想定と違います。引数を手で確かめてください")
if old[4] != new[4]:
    sys.exit("設定の場所が旧版と違います")
job["ProgramArguments"] = new + old[5:]
out.write_bytes(plistlib.dumps(job))
print("引き継いだ引数:", old[5:])
ARGS
plutil -lint "$generated" && plutil -p "$generated"
```

### 7. 登録して確かめる

「導入」の4と同じく、未登録で配置先にファイルがないことを確かめてから、配置・登録します。

```sh
if launchctl print "$label" >/dev/null 2>&1; then
  echo "登録済みです。手順2に戻ります"
elif test -e "$agent"; then
  echo "配置先にファイルがあります。手順3に戻ります"
else
  install -m 644 "$generated" "$agent" \
    && launchctl bootstrap gui/$(id -u) "$agent" \
    && launchctl print "$label"
fi
```

`launchctl print` が表示されない、`state = running` でない、または引数に `--daemon` と引き継いだ引数がなければ、手順2から戻って原因を確かめます。

### 8. 複数の予定で観測する

予定を3回以上（15分以上）待ってから、同じ状態ディレクトリの記録を確かめます（既定以外の場所なら読み替えます）。

```sh
tail -n 8 ~/.local/state/cache-keeper/schedule.jsonl
tail -n 3 ~/.local/state/cache-keeper/stage1.jsonl
```

- `start` の `scheduled_ms` が300000の倍数で5分ずつ進み、`tick_ms` との差（実開始の遅れ）が数秒程度である。
- 各 `start` に同じ `tick_ms` の `finish` が続き、`exit_code` が `0` である（未確定の照会中は `2`）。`64` なら設定、`1` が続くなら Orca の CLI とデータベース、`75` が続くなら手動の実行やほかの登録との重なりを確かめる。
- `skip` があれば、`overrun` は巡回が次の予定を越えたこと、`delayed` は睡眠などで予定に遅れたことを示す。
- 常駐の判断の行に `scheduled_ms` が付いている。

長めの集計と旧版との比較は [docs/evaluation.md](docs/evaluation.md) の「旧版との比較」で行います。

### 9. 送信の再開を判断する

「導入」の5で週次ジョブを登録します。観測に問題がなく、未確定の送信の照会が終わり（`exit_code` が `2` でない）、送信記録の読み手が動いていることを確かめてから、設定の `send` を `true` に戻します。窓の時計の違う版をまたぐときは、「完了時計の版への切替と戻し」の再開の条件もそろえます。次の巡回から送信します。判断できなければ観測のまま続けるか、次の「旧版へ戻す」に従います。

## 旧版へ戻す

旧版は `prefix_recheck` を受け付けないため、設定からこのキーを外してから戻してください。移行の退避先を使い、旧版の本体と旧版の plist を対で戻します。この版から戻すときは、「完了時計の版への切替と戻し」の再開の条件も守ります。台帳、`stage1.jsonl`、`schedule.jsonl` は巻き戻さず、旧版は同じ台帳（`user_version` が `1`）で照会と観測を続けます。旧版は `daemon.lock` と `schedule.jsonl` を使いません。すでに送った定型文は取り消せません。リポジトリを置いたディレクトリで実行します。

```sh
label=gui/$(id -u)/com.chemitaro.cache-keeper
agent=~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist
generated=~/.config/cache-keeper/com.chemitaro.cache-keeper.plist
config=~/.config/cache-keeper/config.json
backup=~/.config/cache-keeper/backup-<移行の日時>
```

1. 送信を止め、登録を解除して確かめます。移行の1と2と同じです。
2. 常駐の plist を退避します。

   ```sh
   { test ! -e "$agent" || mv -n "$agent" "$backup/daemon-launchagents.plist"; } \
     && { test ! -e "$generated" || mv -n "$generated" "$backup/daemon-generated.plist"; } \
     && test ! -e "$agent" && test ! -e "$generated" && echo "退避しました"
   ```

3. 旧版の本体を戻し、控えと一致することを確かめます。Git で取得した場合は `git switch --detach "$(cat "$backup/version")"`、そうでなければ控えを写します。

   ```sh
   cp -p "$backup/keeper.py" "$backup/com.chemitaro.cache-keeper.plist.template" .
   cmp keeper.py "$backup/keeper.py" && echo "旧版の本体です"
   ```

4. 旧版の plist を戻して登録します。

   ```sh
   { test ! -e "$backup/generated.plist" || cp -p "$backup/generated.plist" "$generated"; } \
     && plutil -lint "$backup/launchagents.plist" \
     && install -m 644 "$backup/launchagents.plist" "$agent" \
     && launchctl bootstrap gui/$(id -u) "$agent" \
     && launchctl print "$label"
   ```

5. `launchctl print` と `stage1.jsonl` の追記で旧版の起動を確かめ、旧版での送信は無効のままにします。

## 日次上限の版への切替と戻し

切替・戻しのどちらでも `send` を `false` にして進行中の巡回が終わるのを待ち、常駐の登録解除と終了を確認します。同じ台帳で切替先だけを観測起動します。完了時計より前の版をまたぐときは次節の手順も守ります。

新版は観測だけでも旧予約を取り込みます。古い履歴だけで当日いっぱい止まることがあります。旧版は追加列を無視して読み書きできても日次上限がないので、送信停止を維持してください。再導入時にも日番号のない予約を取り込み、上記の調査と再開の手順に従います。

## 完了時計の版への切替と戻し

以下の相互利用は Codex 予約を含まない台帳に限ります。Claude の窓を完了の時計で決める版（この版）と、更新の時計で決めていた前の版（常駐の版と `StartInterval` の旧版）は、同じ台帳と状態ディレクトリを使えます。台帳の版（`user_version` が `1`）と `sends` は変わらず、`window_attempts` 表は消しません。ただし前の版は `window_attempts` を読まず、この版の予約を知りません。この版も前の版の予約に完了の時刻を補いません。そのため、どちらの向きに切り替えるときも、送信を止めてから次の手順で切り替え、再開の条件がそろうまで送信を再開しません。すでに送った定型文や、送信中のものは取り消せません。

1. 送信を止めます。設定の `send` を `false` にして保存し、「旧版からの移行」の1で確かめます。
2. 実行中の巡回の終了を待って登録を解除し、解除を確かめた時刻を控えます（「停止」の2の `launchctl bootout` と `launchctl print`）。
3. 本体を切り替えます。この版へは `git pull --ff-only` など、前の版へは控えた版（`git switch --detach <commit>` や「旧版へ戻す」の3）です。`StartInterval` の旧版との間を切り替えるときは、plist も「旧版からの移行」「旧版へ戻す」に従います。台帳と記録は消しません。
4. 「本体を更新したとき」の手順で登録し直し、送信を止めたまま観測と未確定の照会を続けます。
5. 次の条件がすべてそろってから、設定の `send` を `true` に戻します。
   - 手順2で解除を確かめてから60分以上たった。これで切替前の最後の送信の試行からも60分以上たち、その完了は窓を外れています。
   - 照会中の未確定（`pending` か、要求 ID の分かっている `unknown`）がない。次が `0` を表示します（既定以外の状態ディレクトリなら読み替えます）。

     ```sh
     sqlite3 -readonly ~/.local/state/cache-keeper/keeper.sqlite3 \
       "select count(*) from attempts where result='pending' or (result='unknown' and request is not null)"
     ```

   - 切り替えた後の観測で、`schedule.jsonl` の `finish` の `exit_code` が `0` で、`stage1.jsonl` の新しい行に、この版なら `window_clock` があり、前の版ならない。

判断できなければ観測のまま続けます。

## 記録

状態ディレクトリ（既定 `~/.local/state/cache-keeper`）は所有者だけが読み書きできる `0700` で作られ、ファイルは umask `077` で作られます。所有者が違う、ほかの利用者に権限がある、ディレクトリ自体がシンボリックリンクである場合は使わずに終了値 `1` で終わります。記録は自動では削除しません。必要に応じて利用者が保管・削除してください。

| ファイル | 内容 |
|---|---|
| `cost.lock` | 週次集計同士の排他 |
| `tick.lock` | 巡回の排他（手動と常駐の巡回で共通） |
| `daemon.lock` | 常駐同士の排他 |
| `keeper.sqlite3` | SQLite の台帳（`user_version` が `1`） |
| `stage1.jsonl` | 判断ごとの記録（UTF-8、1判断1行、追記だけ） |
| `schedule.jsonl` | 常駐の巡回ごとの開始・終了・飛ばしの記録（UTF-8、1事象1行、追記だけ） |

### 台帳 keeper.sqlite3

外部の読み手に公開する範囲は、`user_version=1` の `sends` 表だけです。全列 NOT NULL で、先頭3列が複合主キーです。

| 列 | 型 | 意味 |
|---|---|---|
| `session_id` | TEXT | Orca のセッション ID（接頭辞なし） |
| `epoch` | TEXT | 会話の世代 |
| `message_id` | TEXT | 送った入力の `journal_items.item_id`（要求・操作・応答の ID ではない） |
| `sent_ms` | INTEGER | 送信した時刻（`submitted_at`、Unix ミリ秒） |
| `kind` | TEXT | `wake` |

`sends` には、送信の試行と会話に入った利用者の入力が一つに対応づけられた時点で、一度だけ行を加えます。応答が成功したかどうかとは独立です。`decisions`（判断）、`attempts`（送信の試行）、`window_attempts`（Claude と Codex の完了ごとの送信の予約）は本体の内部用です。版が `0`（新規）なら初期化し、`1` なら継続し、それ以外なら使いません。

週次費用のため `attempts` に予約時刻 `cost_ms`、直前の完了 ID `cost_anchor`、終端確認時刻 `cost_done_ms` を追加します。内部表 `cost_weeks` に提供元と週ごとの予約数・判定・遅延・停止と解除を保存します。旧行に予約時刻は補いません。

内部表 `attempts` に `quota_day INTEGER` を加えます。Unix ミリ秒を86400000で床除算した UTC 日番号です。送信前に1枠を確定し、失敗・中断・未確定でも返しません。再照会や観測で新規予約は作りません。毎巡、送信処理の前に NULL の全行だけを取り込み時の当日に割り当てます。列追加後に中断しても次巡に再試行し、移行失敗時は送信しません。24件を超える旧履歴も保持します。移行日は実際の送信日や費用の証拠にはなりません。

`window_attempts` は `session_id`、`epoch`、`completed_ms`（窓の起点にした完了の時刻）の3列で、すべてが主キーです。送信の前に、`attempts` の同じ更新時刻の予約とこの表の同じ完了の予約がどちらもないときだけ、両方を同じトランザクションで加えます。どちらかがあれば送らず（`duplicate`）、片方だけを加えることもしません。送信が失敗・中断しても予約は消しません。この表を加えても版は `1` のままで、`sends` も変わりません。前の版はこの表を読まず、この版も前の版の予約に完了の時刻を補いません（後述の「完了時計の版への切替と戻し」）。

記録の読み方の例です。読み取り専用で開き、同じトランザクションで版と列を確かめてから読みます。

```sh
python3 -I - <<'EOF'
import sqlite3
from pathlib import Path

path = Path.home() / ".local/state/cache-keeper/keeper.sqlite3"
db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
with db:
    db.execute("begin")
    assert db.execute("pragma user_version").fetchone()[0] == 1
    columns = [r[1] for r in db.execute("pragma table_info(sends)")]
    assert columns == ["session_id", "epoch", "message_id", "sent_ms", "kind"]
    for row in db.execute("select session_id, epoch, message_id, sent_ms from sends where kind='wake' order by sent_ms"):
        print(row)
EOF
```

### 判断の記録 stage1.jsonl

1行が1回の判断で、本文や CLI の出力は残しません。主なキーは次のとおりです。

| キー | 意味 |
|---|---|
| `tick_ms`、`at_ms` | 巡回の実際の開始時刻、判断の時刻 |
| `scheduled_ms` | 常駐の巡回の予定の時刻。手動の実行の行にはない |
| `session_id`、`epoch`、`updated_ms` | 会話、世代、更新時刻 |
| `state`、`role`、`provider` | 会話の状態、役割、提供元 |
| `a`、`b`、`c` | 実作業・更新・最新の完了ターンからの分 |
| `compacted`、`mark_ms`、`hint` | 圧縮の印と時刻、観測用の手掛かり（判断には使わない） |
| `streak`、`warning` | 起こし応答の連続回数と、26回目以降の再確認の結果 |
| `action`、`reason`、`control`、`effective` | 判断、理由、適用した制御、最終の判断 |
| `window_clock`、`window_ms`、`window_in_range` | 窓の判断に使った時計（Claude と Codex は `completed`、Antigravity は `updated`）、その起点の時刻、更新時刻が有効で採用した時計の経過が窓の中か。この3項目のない行は前の版の行 |
| `in_window`、`miss` | b が窓の中か、同じ更新時刻で窓を逃したか。前の版と比べるため、Claude でも更新の時計のまま |
| `safety`、`result` | 送信前の安全確認、結果（`observe`、`sent`、`pending` など） |
| `send_ms`、`send_c` | 送信の直前に時刻を確かめたときだけ、その時刻と c |

値が分からないときは `null` です。全項目の定義と1週間の評価の仕方は [docs/evaluation.md](docs/evaluation.md) にあります。SQLite とは別に書くため、異常終了したときに両者がそろう保証はありません。

手動の実行は1判断ごとに台帳へ確定し、続けて `stage1.jsonl` に書きます。常駐の巡回は、判断を最大32件までまとめて台帳に確定してから、対応する行を順に `stage1.jsonl` へ追記します。同じ会話が巡回の中で再び出たとき、送信に進む前、巡回の終わりと取得の失敗のときにも確定します。送信の予約・受領の確定は従来どおりその場で行います。強制終了や電源断では確定前の最大32件の判断が両方から欠け、確定の後に `stage1.jsonl` だけが欠けることもあります。送信の根拠は台帳です。

### 巡回の記録 schedule.jsonl

常駐だけが、巡回ごとに次の行を追記します。会話や CLI の内容、パスは含みません。`scheduled_ms` は予定の時刻（Unix ミリ秒）です。

| `event` | 項目 |
|---|---|
| `start` | `scheduled_ms`、`tick_ms`（実際の開始時刻。設定を読む前に書き、判断の行の `tick_ms` と同じ） |
| `finish` | `scheduled_ms`、`tick_ms`、`duration_ms`（開始から終了までのミリ秒）、`exit_code`、`cli_calls`（CLI の試行数）、`cli_ms`（CLI の待ち時間の合計）、`retries`（再試行の数）、`budget_exhausted`（CLI の上限に達したか） |
| `skip` | `scheduled_ms`、`count`、`reason`（`overrun` または `delayed`）。`scheduled_ms` から300000ずつ `count` 回の予定を飛ばした |

`finish` には任意の `timing` も付きます。旧版や計測に失敗した回では省かれ、処理時間は不明です。`cpu_ms` は巡回中に本プロセスが使った CPU 時間です。各処理の `count` は実行回数、`total_ms` と `max_ms` は経過時間の合計と最長の1回（ミリ秒）です。未実行は3項目とも0です。1ミリ秒未満の端数は集計後に切り捨てるので、時間が0でも実行回数を確認してください。`history` に含まれる `turns` など、区間は重なります。[処理別の時間の読み方](docs/evaluation.md#処理別の時間の読み方) を参照してください。

Codex の確認が長いときは、候補時の `codex_candidate_*` と送信直前の `codex_pre_send_*`（ともに `codex_anchor` の内数）、配信確認の `codex_resolve_*`（`codex_resolve` の内数）を見ます。末尾は持ち主の照会が `owners`、履歴の取得が `journal`、ファイルの列挙が `paths`、解析が `events` です。列挙・解析の結果を再利用した場合、その処理の回数は増えません。旧版で内訳のキーがない場合は未計測です。親と内訳は合算しません。

`start` に同じ `tick_ms` の `finish` が続かない巡回は、強制終了されたか、終了を記録できなかったものです。成功には数えません。集計と旧版との比較は [docs/evaluation.md](docs/evaluation.md) にあります。

## 未確定の送信

送信の受理が確かめられないとき（`unknown`、`pending`）は再送しません。同じ世代の会話には送らず、終了値 `2` を返し、以降の巡回で照会を続けます。照会は `send` が `false` でも続きます。受理の要求 ID だけが分かっている場合は待ち、操作 ID も分かっていれば再び照合します。結果は `sent`、`unmatched`、`race`、`failed` などで台帳に残ります。

## 試験

```sh
python3 -B -m unittest discover -s . -p 'test_*.py'
```

試験は合成のデータベースと偽の CLI だけを使い、Orca、Claude Code、実際のデータ、送信、課金サービスを使いません。GitHub Actions も同じコマンドを実行します。
