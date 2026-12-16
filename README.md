# cache-keeper

Orca のローカルの会話を定期的に巡回し、プロンプトキャッシュの期限が近い Claude Code の会話にだけ、短い定型文を送って起こすための単一スクリプトです。初期設定は観測だけで、何も送信しません。

キャッシュの命中や費用の削減は保証しません。送信した定型文は通常の入力として扱われ、その応答にも利用料金や利用枠がかかります。

ライセンスは MIT です（[LICENSE](LICENSE)）。

## 構成

| ファイル | 内容 |
|---|---|
| `keeper.py` | 本体。1回の起動で1巡だけ巡回して終了する。標準ライブラリだけを使う |
| `test_keeper.py` | 合成のデータベースと偽の Orca CLI を使う試験 |
| `test_prefix_change.py` | 合成の Claude Code の記録と仮の設定ファイルを使う、先頭の変更の検査の試験 |
| `config.example.json` | 観測専用の設定例 |
| `com.chemitaro.cache-keeper.plist.template` | 300秒ごとに起動する LaunchAgent のテンプレート |
| `.github/workflows/tests.yml` | push と pull request で全試験を実行する GitHub Actions |

## 前提

- macOS（定期起動は launchd を使う）。Linux は試験の実行だけを想定しています。
- Python 3.10 以上。Python 付属の SQLite が JSON 関数（`json_extract`）を使えること。
- 起動中の Orca と、そのローカル CLI（既定は `/Applications/Orca.app/Contents/Resources/bin/orca`）。CLI は `--json --environment local` を付けて引数の配列で直接起動し、15秒で打ち切ります。
- Orca のデータベース `agent-session-domain.db` と `orchestration.db` を読み取り専用（`mode=ro`）で開きます。
- Claude Code の設定ディレクトリ（既定 `~/.claude`）と `~/.claude.json` を、先頭の変更の検査のために読み取り専用で参照します。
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
- 制御の後も wake で、c の安全確認を通った Claude の会話は、キャッシュの先頭に関わる変更を検査します（後述）。変更があれば `prefix_changed`、確かめられなければ `prefix_unknown` で送りません。`always` でも覆せません。

### 送信の条件

次をすべて満たすときだけ送ります。

- 判断の結果が wake。
- 設定の `send` と `owner_log_ready` が両方とも `true`。
- `verified` に `"claude"` があり、相手が Claude の会話。
- c が判断のときと送信の直前の両方で 0 以上60未満。
- 判断のときと送信の直前の両方で、キャッシュの先頭に関わる変更が見つからない。
- 送信の直前にもう一度、一覧が完全であること、会話が一意で種類・提供元・世代・更新時刻が変わっていないこと、状態が done で b が窓の中にあることを確かめる。最新の完了ターンが判断のときと変わっていれば `changed` で止める。
- その巡回でまだ10件送っていない。

### キャッシュの先頭の変更

Claude Code は、読み込んだ設定による道具の許可と MCP の構成で道具の一覧を作り、キャッシュの先頭に置きます。それらの設定が変わった後に先頭がまだ描き直されていなければ、次のリクエストで先頭が変わり、定期連絡だけのために文脈の大半を書き直すことがあります。そこで、先頭が最後に描き直された時刻より後に設定ファイルが更新されていれば、その会話を起こしません。

基準の時刻は次のように求めます。

1. Orca の現世代の、最新の完了したターンの ID が `legacy:claude:<UUID>:…` の形なら、その UUID の Claude Code の記録（`<--claude-dir>/projects/*/<UUID>.jsonl`）をちょうど1件探します。サブエージェントの記録は探しません。
2. 記録のうち、その会話の行（サイドチェーンを除く）から、次の2種類の最後の行をそれぞれ選びます。
   - 指示の読み込み（`type` が `attachment` で `attachment.type` が `instructions`）。`reason` の有無や値は問いません。
   - リクエストの形の記録（`type` が `api-request-shape`）。
3. 両方の時刻のうち新しい方を基準にします。リクエストの形の記録がなければ指示の読み込みの時刻です。作業場所は常に、最後の指示の読み込みの行の `cwd` です。

たとえば、設定を更新した後に `reason` のない指示の読み込みや `cwd` のないリクエストの形の記録が残っていれば、先頭は更新を反映して描き直されたとみなし、それ以前の設定の更新だけでは止めません。その後にスキルを更新しても止めません。逆に、最後の描き直しの後に設定を更新し、そのままターンが完了した会話は、`prefix_changed` で止めます。

基準より後に更新時刻（ナノ秒）が進んだものがあれば `prefix_changed` です。同じ時刻は通します。表のファイルがシンボリックリンクなら、リンク自身と参照先の両方の時刻を見ます。`--claude-dir`、作業場所、作業場所の `.claude` がリンクなら、リンク自身の時刻も見ます。ディレクトリ自体（リンクの参照先を含む）の更新時刻は見ません。

| 場所 | 調べるもの |
|---|---|
| `--claude-dir`（既定 `~/.claude`） | `settings.json`、`settings.local.json` |
| 作業場所 | `.claude/settings.json`、`.claude/settings.local.json`、`.mcp.json` |
| `--claude-json`（既定 `~/.claude.json`） | 全体または作業場所の `mcpServers` が空でないときだけ、ファイル自体の時刻 |

`--claude-dir/skills` と作業場所の `.claude/skills` 以下、`CLAUDE.md`、`AGENTS.md`、自動メモリーの `MEMORY.md` は調べません。これらの更新、消失、リンク切れでは止めず、保留もしません。表のファイルや `.claude` ディレクトリがないのは正常です。

次の場合は `prefix_unknown` で保留します。対応する形のターンで、ID が不正、記録が見つからない・複数ある・壊れている・読み取り中に変わった、指示の読み込みがない、どちらかの種類の最後の行の時刻が欠けている・不正・ターンの完了や判断の時刻より後、作業場所がない・ディレクトリでない・Orca の作業場所と一致しない、表のファイルがリンク切れ・通常のファイルでない・権限不足や走査中の消失で読めない、`--claude-json` の MCP 設定の形が不正な場合です。最後の行が不正なときに古い行へ戻ることはしません。保留はその会話だけで、ほかの会話は通常どおり判断します。変更と読み取りの失敗が両方あれば `prefix_changed` を優先します。

結果は `stage1.jsonl` と台帳の `decisions` の両方に、`action` が `none`、`reason` が `prefix_changed` または `prefix_unknown`、`effective` が `none`、`result` が `observe` で残ります。`control` は適用した制御のまま（`always` など）、元の判断の理由はこの理由で置き換わります。観測だけのときも送信を有効にしたときも同じで、送信の予約も1巡10件の枠の消費もありません。送信の直前には最新のターンを取り直して同じ基準で検査し、そこで止めた場合も同じ記録になり、`send_ms` と `send_c` は付きません。この理由だけで終了値は変わりません。

#### 検出の限界

- 更新時刻だけで比べます。設定ファイルの無関係な編集や `touch` でも止めます。特に MCP の設定があると、`~/.claude.json` は頻繁に書き換わり得るため、止まりやすくなります。
- 指示の読み込みかリクエストの形の記録のどちらか一方が追記されるだけで基準が進みます。Claude Code が実際には設定を読み直していなくても、それ以前の更新は見逃します。
- 描き直しの印が記録に残らなければ、古い時刻を基準にして止め続けることがあります。
- 削除、時刻を保った置き換え、時刻の丸め、設定を読んでから記録に残るまでの変更、親ディレクトリの指示、外部の MCP サーバー側の変更、ここに挙げていない読み込みは検出しません。
- 調べないファイル（スキル、`CLAUDE.md`、`AGENTS.md`、`MEMORY.md`）の変更だけで先頭が変わる版や構成があっても、検出しません。
- ターンの ID が `legacy:claude:` で始まらない従来の形の会話は、記録と結び付けられないため検査せず、従来どおり判断します。この形では変更を検出できません。
- 検査と送信は不可分ではなく、最後の検査の後の変更は防げません。キャッシュそのものを確かめた結果ではありません。

#### 保留が続くとき

1. `stage1.jsonl` で、その `session_id` の `reason` が `prefix_changed` か `prefix_unknown` かを確かめます。
2. `prefix_changed` なら、その会話の記録で最後の指示の読み込みとリクエストの形の記録の時刻を確かめ、上の表のファイルのうち、それより後に更新したものがないかを確かめます（`stat -f '%Sm %N' <ファイル>` など）。意図した変更なら、次のリクエストで先頭が変わるのは避けられないので、そのままにします。
3. 会話を Claude Code で再開して先頭が描き直され、記録に新しい指示の読み込みかリクエストの形の記録が残れば、それ以前の更新だけでは止めなくなります。
4. `prefix_unknown` が続くなら、`--claude-dir` と `--claude-json` が実際に使っている場所を指しているか、記録が移動・削除されていないか、記録の最後の行の時刻や `cwd` が正しいか、権限で読めないものがないかを確かめます。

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
| `--claude-dir` | `~/.claude` | Claude Code のユーザー設定と `projects` の親ディレクトリ |
| `--claude-json` | `~/.claude.json` | ユーザーとプロジェクトの MCP 設定を含むファイル |

- `--config` を省いた手動の実行は、送信できる設定ファイルがあっても読まずに観測だけを行います。定期起動の plist は `--config ~/.config/cache-keeper/config.json` の絶対パスを明示します。
- 指定した値はそのまま使い、失敗しても既定の場所で再試行しません。絶対パスで指定してください。`--claude-dir` と `--claude-json` は絶対パスでなければ終了値 `2` で終わります。`--claude-dir` の指定先がなければ、検査する会話は `prefix_unknown` で保留されます。`--claude-json` の指定先がなければ MCP の設定がないものとして扱います。
- `--claude-dir` と `--claude-json` は別々に既定へ戻ります。Claude Code の設定を既定と違う場所に置いている場合は両方を確かめ、定期起動の plist にも同じ引数を足してください。例：`python3 -B keeper.py --claude-dir /path/to/claude-config --claude-json /path/to/claude.json`
- Claude の記録や設定の内容、パス、Claude の識別子は記録にも出力にも残しません。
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
