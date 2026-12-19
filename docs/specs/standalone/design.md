> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# cache-keeper の独立配布 — 設計

## 方針

既存の標準ライブラリだけの単一スクリプトと試験をルートに移す。差分は場所の注入と公開用の表現・例に限定する。新しいパッケージや設定キーは不要で、未知キーを拒否する既存設定とも両立する。古い spec.md は互換条件をこの仕様へ一般化し、旧 report.md は移さない。旧版の実測や個別の運用・審査経緯は配布版の検証結果にならず、私的情報も含むため。新しい記録には公開できる検証情報だけを残す。

## 構成と責務

- `keeper.py` の main が引数を解釈し、load_config と tick に渡す。tick は従来の DB、状態、設定、CLI、時計の注入点を維持する。orca の実行ファイルだけをキーワード引数とし、全コマンドで同じ値を束縛する。シェルを介さず argv で実行し、`--json --environment local` と15秒のタイムアウトを維持する。
- `test_keeper.py` は合成 DB、固定時計、偽 CLI と subprocess の差し替えを使う。入力やログに本物の会話を使わない。
- `config.example.json`、`com.chemitaro.cache-keeper.plist.template`、`README.md` が導入手順を構成する。配布時の README は新規に書き、ルートの LICENSE に MIT の全文と著作権表示を置く。テスト用の設定を利用者の設定にしない。

## インターフェース

| 引数 | 省略時 | 指定時 |
|---|---|---|
| `--orca-cli` | `/Applications/Orca.app/Contents/Resources/bin/orca` | 実行ファイル |
| `--orca-dir` | `~/Library/Application Support/Orca` | agent-session-domain.db と orchestration.db の親。両方 mode=ro |
| `--state-dir` | `~/.local/state/cache-keeper` | tick.lock、keeper.sqlite3、stage1.jsonl の親 |
| `--config` | 手動は空の設定。定期起動は `~/.config/cache-keeper/config.json` を明示 | 指定 JSON だけを読む |

既定のホームは Path.home()。指定値はリテラルとし、例では絶対パスを渡す。実行ファイルは信頼するものに限る。指定先の失敗で別の場所に再試行しない。台帳と排他は状態ディレクトリ単位なので、同一対象を複数の場所から巡回しない。読み手にも同じ場所を設定する。

設定キーは send と owner_log_ready（真偽、既定 false）、verified（claude、codex の部分集合）、always と exclude（セッション ID）、start（整数53か54、既定53）、end（start より大きく59以下の整数、既定59）、idle（正整数、既定180）、message（既存の定型文が既定）。リストは空配列が既定で要素は空でない文字列。message は `[見張り番] ` で始まり、空白以外の本文を持つ印字可能な160文字以内。未知キーや型違いは拒否。終了値は正常0、取得・保存異常1、送信未確定・競合・失敗または引数誤り2、設定不正64、排他中75。途中の記録は消さない。

## 状態と処理

1. umask 077、状態ディレクトリ新設時0700。所有者違い、他者権限あり、ディレクトリ自体がシンボリックリンクなら拒否。tick.lock の非ブロッキング排他下で既存台帳を開く。版0は従来の初期化、1は継続、それ以外は拒否。worker 一覧の全ページと bot 情報、agent 一覧を取得し、不完全な一覧で送信しない。未確定分は観測中も照会を続ける。
2. Claude、Codex、Antigravity の chat が対象。更新時刻不正や epoch 不明は保留。停止・閉鎖 bot と done 以外を除く。更新から b 分が start 未満なら early、end 以上なら繰り越さない。同じ session・epoch・更新の前回が early のときだけ miss、それ以外は cold。
3. 窓内では同一世代の最後の可視 root status の compaction 印が実作業より新しいか、印だけあり実作業がなければ sleep。印不明なら次へ。Home → 稼働中の直属待ち（dispatched・live・in_progress）までは順に wake、終了 worker は sleep、残りは実作業から a 分が idle 未満で wake、以上で sleep。必要な依頼情報や a が不明なら該当判断を保留。まとめと照合済み起こし応答で a を戻さない。サイズや観測用 hint は使わない。
4. 同一世代に pending または unknown が残れば receipt_unknown とし送らない。判断後に exclude、稼働中の coord-pulse、always の順で最初の制御を適用。前二者は抑止。always は非停止の窓内 done で世代・受理が既知なら 圧縮済みの sleep も wake にできる。送信内容は message の定型文であり、圧縮コマンドを発行する処理はない。連続26応答以降は窓内 done で毎回 worker を再確認して警告を残す。取得不能なら送らず、回数だけでは止めない。
5. effective が wake、send と owner_log_ready が真、verified に claude があり対象が Claude の場合のみ送信候補。最新完了 turn（起こし応答等も含む）からの分 c が初回と直前の両方で 0 ≤ c < 60 を満たすこと。直前に一覧の完全性、一意性、種別、提供元、世代、更新、done、start ≤ b < end も再確認する。1巡最大10件。changed、duplicate、expired、unsafe_c は枠を消費しない。
6. 送信前に attempts の (session_id, epoch, updated_ms) を unknown で一意に確保。既存なら送らない。受領票の会話・世代を照合し pending として保存する。受理不明は再送せず、request のみなら wait、操作 ID もあれば再照合する。操作 ID と同一会話・世代で送信試行と root の user 入力（typedBy、from なし）を一意に対応できた時点で sends に一度だけ記す。応答の成功とは独立。wait と該当 turn の照合で pending、unmatched、race、failed、sent を区別し、既存の更新条件を保つ。

### 保存形式

SQLite の公開範囲は user_version=1 の sends のみ。全列 NOT NULL、先頭3列が複合主キー。順に session_id TEXT（接頭辞なし）、epoch TEXT、message_id TEXT（journal_items.item_id。要求・操作・応答 ID は不可）、sent_ms INTEGER（submitted_at の Unix ミリ秒）、kind TEXT（wake）。読み手は読み取り専用の同一トランザクションで版と3列・kind の完全一致を確認する。内部の decisions、attempts もそのまま保持する。

stage1.jsonl は UTF-8 追記、1判断1行。既存のキーと型、null、単位を保つ。時刻 tick_ms/at_ms/updated_ms、session_id/epoch/state/provider/role、a/b/c、compacted/mark_ms/hint、streak/warning、action/reason/control/effective、in_window/miss、safety/result、直前の時計確認時だけ send_ms/send_c を含む。send_ms は確認時刻。本文・CLI 出力は保存しない。SQLite と別書き込みで、異常終了時の原子性は保証しない。どちらも自動削除しない。

## 検証の方法と要件との対応

| 要件 | 受入 | 観測点 |
|---|---|---|
| R1 | AC1 | decide、controls、tick の偽時計と呼出列、DB の試行状態。移行前後の判断・送信関数の差分を確認する。 |
| R2 | AC2 | 旧 DDL で独立作成した合成 DB の PRAGMA、読み手の SELECT、既存と追記後のバイト列、JSON のキー・値。 |
| R3 | AC3 | main の argv と仮ホーム、tick の受取値、偽 subprocess の argv。空白入りパスも検査する。 |
| R4 | AC4 | plistlib で生成物を再読込し、README の手順と突合。ライセンス本文を照合。 |
| R5 | AC5 | 隔離試験の実行結果と workflow 定義を照合。実際のホスト上の CI 成否は公開後に確認する。 |
| R6 | AC6 | 計画末尾の全履歴検査と目視記録。 |
