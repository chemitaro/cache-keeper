# cache-keeper

Orca のローカルの会話を定期的に巡回し、プロンプトキャッシュの期限が近い Claude Code の会話にだけ、短い定型文を送って起こすための単一スクリプトです。初期設定は観測だけで、何も送信しません。

キャッシュの命中や費用の削減は保証しません。送信した定型文は通常の入力として扱われ、その応答にも利用料金や利用枠がかかります。

ライセンスは MIT です（[LICENSE](LICENSE)）。

## 構成

| ファイル | 内容 |
|---|---|
| `keeper.py` | 本体。1回の起動で1巡だけ巡回して終了する。標準ライブラリだけを使う |
| `test_keeper.py` | 合成のデータベースと偽の Orca CLI を使う試験 |
| `config.example.json` | 観測専用の設定例 |
| `com.chemitaro.cache-keeper.plist.template` | 300秒ごとに起動する LaunchAgent のテンプレート |
| `.github/workflows/tests.yml` | push と pull request で全試験を実行する GitHub Actions |

## 前提

- macOS（定期起動は launchd を使う）。Linux は試験の実行だけを想定しています。
- Python 3.10 以上。Python 付属の SQLite が JSON 関数（`json_extract`）を使えること。
- 起動中の Orca と、そのローカル CLI（既定は `/Applications/Orca.app/Contents/Resources/bin/orca`）。CLI は `--json --environment local` を付けて引数の配列で直接起動し、15秒で打ち切ります。
- Orca のデータベース `agent-session-domain.db` と `orchestration.db` を読み取り専用（`mode=ro`）で開きます。
- 送信先は Claude Code の会話だけです。

本体は Orca の CLI の JSON 出力と、Orca のデータベースの表・列（`journal_items`、`journal_chat_state`、`journal_submission_attempts`、`journal_send_receipts` など）に依存します。Orca の更新でこれらが変わると、取得や照合に失敗して終了値 `1` または `2` で終わり、送信しません。更新後は手動の観測で結果を確かめてください。

## 費用

巡回そのものはローカルの CLI とデータベースだけを使い、外部の有料 API を呼びません。送信を有効にした場合だけ、1回の送信ごとに Claude Code の1ターン分の利用料金または利用枠がかかります。1巡の送信は最大10件です。

## 動き

1回の起動で次を行います。時刻はすべて Unix ミリ秒で扱います。

1. 状態ディレクトリを所有者だけが使える権限で用意し、`tick.lock` を排他で取ります。取れなければ終了値 `75` で終わります。
2. 未確定の送信が台帳に残っていれば、観測中でも照会を続けます。
3. Orca の会話（Claude、Codex、Antigravity の chat）ごとに、更新からの分 b、実作業からの分 a、最新の完了したターンからの分 c を求め、起こすか（wake）、寝かせるか（sleep）、見送るかを判断します。判断は `stage1.jsonl` と台帳の `decisions` に残します。
4. 送信の条件をすべて満たした会話にだけ、`message` の定型文を送ります。`/compact` などのコマンドは送りません。

判断の主な規則は次のとおりです。

- 対象は状態が done の会話です。b が `start` 未満なら早すぎ、`end` 以上なら窓の外です。
- 窓の中では、圧縮済みなら sleep、Home と、稼働中の直属の worker を待つ会話は wake、終了した worker は sleep、残りは a が `idle` 未満なら wake、以上なら sleep です。
- 必要な情報（更新時刻、世代、依頼の情報、a など）が分からなければ判断を保留し、送りません。
- 同じ世代に未確定の送信が残る会話には送りません。
- 判断の後に `exclude`、稼働中の定期パルス、`always` の順で最初に当てはまる制御を適用します。前の二つは抑止です。`always` は、窓の中で done、世代と受理が分かっている会話を、圧縮済みでも wake にします。

### 送信の条件

次をすべて満たすときだけ送ります。

- 判断の結果が wake。
- 設定の `send` と `owner_log_ready` が両方とも `true`。
- `verified` に `"claude"` があり、相手が Claude の会話。
- c が判断のときと送信の直前の両方で 0 以上60未満。
- 送信の直前にもう一度、一覧が完全であること、会話が一意で種類・提供元・世代・更新時刻が変わっていないこと、状態が done で b が窓の中にあることを確かめる。
- その巡回でまだ10件送っていない。

`owner_log_ready` は、送信記録（`sends`）を読む側の準備ができたことを示す設定です。送信記録を読む仕組みを用意し、後述の「記録の読み方」で確認してから `true` にしてください。

## 設定

設定は JSON で、次のキーだけを受け付けます。未知のキーや型の違いがあれば巡回せず、終了値 `64` で終わります。

| キー | 型 | 既定値 | 意味 |
|---|---|---|---|
| `send` | 真偽 | `false` | 送信を許可する |
| `owner_log_ready` | 真偽 | `false` | 送信記録の読み手の準備ができた |
| `verified` | 文字列の配列（`"claude"`、`"codex"`） | `[]` | 動作を確かめた提供元。送信は `"claude"` のときだけ |
| `always` | 文字列の配列 | `[]` | 窓の中なら圧縮済みでも起こす会話のセッション ID |
| `exclude` | 文字列の配列 | `[]` | 送らない会話のセッション ID |
| `start` | 整数（`53` または `54`） | `53` | 窓の始まり（更新からの分） |
| `end` | 整数（`start` より大きく `59` 以下） | `59` | 窓の終わり（この分を含まない） |
| `idle` | 正の整数 | `180` | 実作業からこの分を過ぎた会話は寝かせる |
| `message` | 文字列 | `[見張り番] 定期連絡です。作業せず NO_REPLY だけで答えてください。` | 送る定型文 |

セッション ID は `orca agent list --json` の `orcaSessionId` の値で、接頭辞 `orca_session_id:` は付けません。`message` は `[見張り番] ` で始まり、空白以外の本文を含む、印字可能な160文字以内の文字列です。

## 引数と既定の場所

| 引数 | 省略したとき | 指定したとき |
|---|---|---|
| `--orca-cli` | `/Applications/Orca.app/Contents/Resources/bin/orca` | その実行ファイルを使う |
| `--orca-dir` | `~/Library/Application Support/Orca` | `agent-session-domain.db` と `orchestration.db` の親ディレクトリ |
| `--state-dir` | `~/.local/state/cache-keeper` | `tick.lock`、`keeper.sqlite3`、`stage1.jsonl` の親ディレクトリ |
| `--config` | 空の設定（観測だけ） | その JSON だけを読む |

- `--config` を省いた手動の実行は、送信できる設定ファイルがあっても読まずに観測だけを行います。定期起動の plist は `--config ~/.config/cache-keeper/config.json` の絶対パスを明示します。
- 指定した値はそのまま使い、失敗しても既定の場所で再試行しません。絶対パスで指定してください。
- `--orca-cli` には信頼できる実行ファイルだけを指定してください。
- 台帳と排他は状態ディレクトリごとです。同じ Orca を複数の状態ディレクトリから巡回しないでください。記録の読み手にも同じ状態ディレクトリを設定します。

## 終了値

| 値 | 意味 |
|---|---|
| `0` | 正常 |
| `1` | Orca の CLI・データベースからの取得、または状態の保存に失敗した |
| `2` | 送信が未確定・競合・失敗した、未確定の照会が終わっていない、または引数の誤り |
| `64` | 設定が不正 |
| `75` | ほかの巡回が実行中（排他を取れない） |

途中まで書いた記録は消しません。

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

生成された plist は、ラベル `com.chemitaro.cache-keeper`、Python の `-IB`、300秒ごとの起動（`StartInterval`）を保ちます。

### 4. 登録する

同じラベルの二重登録はしません。まず未登録で、配置先にファイルがないことを確かめます。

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

`launchctl print` の `last exit code` と `stage1.jsonl` の追記で、定期起動を確かめます。

### 5. 送信を有効にする

観測の結果と送信記録の読み手を確かめたうえで、設定の `send` と `owner_log_ready` を `true`、`verified` を `["claude"]` にして保存します。次の起動から反映されます。

## 停止

停止は二段階です。どちらでも台帳と `stage1.jsonl` は消しません。すでに送った定型文や、送信中のものは取り消せません。

1. 送信の停止：設定の `send` を `false` にして保存します。次の起動から送らなくなり、観測と未確定の送信の照会は続きます。
2. 完全な停止：登録を解除し、解除を確かめてから plist を退避します。

```sh
launchctl bootout gui/$(id -u)/com.chemitaro.cache-keeper
launchctl print gui/$(id -u)/com.chemitaro.cache-keeper >/dev/null 2>&1 \
  || echo "登録は解除されています"
mv ~/Library/LaunchAgents/com.chemitaro.cache-keeper.plist ~/.config/cache-keeper/com.chemitaro.cache-keeper.plist.disabled
```

## 記録

状態ディレクトリ（既定 `~/.local/state/cache-keeper`）は所有者だけが読み書きできる `0700` で作られ、ファイルは umask `077` で作られます。所有者が違う、ほかの利用者に権限がある、ディレクトリ自体がシンボリックリンクである場合は使わずに終了値 `1` で終わります。記録は自動では削除しません。必要に応じて利用者が保管・削除してください。

| ファイル | 内容 |
|---|---|
| `tick.lock` | 巡回の排他 |
| `keeper.sqlite3` | SQLite の台帳（`user_version` が `1`） |
| `stage1.jsonl` | 判断ごとの記録（UTF-8、1判断1行、追記だけ） |

### 台帳 keeper.sqlite3

外部の読み手に公開する範囲は、`user_version=1` の `sends` 表だけです。全列 NOT NULL で、先頭3列が複合主キーです。

| 列 | 型 | 意味 |
|---|---|---|
| `session_id` | TEXT | Orca のセッション ID（接頭辞なし） |
| `epoch` | TEXT | 会話の世代 |
| `message_id` | TEXT | 送った入力の `journal_items.item_id`（要求・操作・応答の ID ではない） |
| `sent_ms` | INTEGER | 送信した時刻（`submitted_at`、Unix ミリ秒） |
| `kind` | TEXT | `wake` |

`sends` には、送信の試行と会話に入った利用者の入力が一つに対応づけられた時点で、一度だけ行を加えます。応答が成功したかどうかとは独立です。`decisions`（判断）と `attempts`（送信の試行）は本体の内部用です。版が `0`（新規）なら初期化し、`1` なら継続し、それ以外なら使いません。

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
| `tick_ms`、`at_ms` | 巡回の開始時刻、判断の時刻 |
| `session_id`、`epoch`、`updated_ms` | 会話、世代、更新時刻 |
| `state`、`role`、`provider` | 会話の状態、役割、提供元 |
| `a`、`b`、`c` | 実作業・更新・最新の完了ターンからの分 |
| `compacted`、`mark_ms`、`hint` | 圧縮の印と時刻、観測用の手掛かり（判断には使わない） |
| `streak`、`warning` | 起こし応答の連続回数と、26回目以降の再確認の結果 |
| `action`、`reason`、`control`、`effective` | 判断、理由、適用した制御、最終の判断 |
| `in_window`、`miss` | 窓の中か、窓を逃したか |
| `safety`、`result` | 送信前の安全確認、結果（`observe`、`sent`、`pending` など） |
| `send_ms`、`send_c` | 送信の直前に時刻を確かめたときだけ、その時刻と c |

値が分からないときは `null` です。全項目の定義と1週間の評価の仕方は [docs/evaluation.md](docs/evaluation.md) にあります。SQLite とは別に書くため、異常終了したときに両者がそろう保証はありません。

## 未確定の送信

送信の受理が確かめられないとき（`unknown`、`pending`）は再送しません。同じ世代の会話には送らず、終了値 `2` を返し、以降の起動で照会を続けます。照会は `send` が `false` でも続きます。受理の要求 ID だけが分かっている場合は待ち、操作 ID も分かっていれば再び照合します。結果は `sent`、`unmatched`、`race`、`failed` などで台帳に残ります。

## 試験

```sh
python3 -B -m unittest discover -s . -p 'test_*.py'
```

試験は合成のデータベースと偽の CLI だけを使い、Orca、Claude Code、実際のデータ、送信、課金サービスを使いません。GitHub Actions も同じコマンドを実行します。
