> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# キャッシュの先頭に関わる変更で起こしを止める — 設計

## 根拠と方針

Claude Code の記録では、先頭の形を示す api-request-shape の shape に system と tools がある。指示ファイルと自動メモリーの索引は instructions、スキル一覧は skill_listing として会話内の attachment に現れ、再開時には差分も追記される。観測した形式では、これらのファイルの更新だけで先頭が変わるとは判断できない。設定による道具の許可と MCP の構成が先頭を変え得るため、その入力に検査を絞る。

### 送信前の記録との照合

同日・日本時間の2例を読み取り専用で照合した。各判断時点までの記録に限定し、後から送信に伴って追記された行は使わない。どちらも reason なしの instructions の数十ミリ秒後に、同じ会話の api-request-shape があり、後者には timestamp があるが cwd はなかった。設定の更新は13:57。下表の判定は対象を絞った時刻比較の結果であり、読み書きの割合は実際の送信後の観測値。

| 送信前の最後の描き直し | 最終完了 | 検査結果 | 送信後の観測 |
|---|---|---|---|
| 14:05 | 17:14 | 更新を反映済みとみなし、起こし候補に残す | 18:10 に約96%を再利用 |
| 08:44 | 14:55 | 更新が後なので prefix_changed で止める | 15:48 に約88%を書き直し。設定で道具が禁止され、前の形と比べ system は同じで tools だけが変化 |

最後の session_start だけでは前者の描き直しを拾えず、最終完了を使うと後者の変更を見逃す。さらに前者では15:43にスキル定義3件が更新されており、旧対象のままでは基準だけ直しても止まる。現在のハッシュから過去の内容は復元できないため、履歴を新設せず、記録の時刻と設定の更新時刻で近似する。

## 入力と責務

keeper.py 内の読み取り専用の検査に分ける。main から tick、send に場所を渡す。既存の直接呼び出しも同じ既定で動かす。新たな依存や状態ファイルは不要。

| 引数 | 省略時 | 用途 |
|---|---|---|
| --claude-dir | ~/.claude | 設定と projects の親 |
| --claude-json | ~/.claude.json | ユーザー・ローカル MCP 設定 |

各既定は実行時の Path.home() から独立に算出。指定は絶対パスに限り、違反は argparse の終了値 2。指定先がなくても既定に戻らない。既存の --orca-dir、--state-dir、--config と併用する。

## 会話と時刻の特定

1. turns(db, sid, epoch) の先頭を使う。journal_chat_state の現 epoch、同じ session_id、root=1、hidden=0、kind=turn、完了あり、turn_completed_at 降順、sequence 降順。attempts は keeper 自身の試行しか網羅しない。古い turn を探して補わない。
2. item_id が文字列で `legacy:claude:` から始まれば、次のコロンまでが ASCII の十六進 UUID（8-4-4-4-12、比較とファイル名は小文字）、続く部分は空でないことを要求する。不正・欠落は unknown。別形式の非空文字列は Claude 記録と結べないため対象外としてファイルに触れない。これは既存の送信経路が扱うプロバイダー情報のない turn との互換境界であり、将来形式が変わると検査が効かなくなる。
3. projects 直下の各実ディレクトリでその UUID.jsonl だけを探し、通常ファイルちょうど1件を要求する。プロジェクト名の符号化を推測しない。サブエージェント以下は探さず、プロジェクトのリンクは辿らない。候補ファイルのリンク、重複、探索失敗は unknown。
4. UTF-8 の JSON オブジェクトを行単位で読み、トップレベルの sessionId が UUID と一致する行（大小文字を無視）だけを使い、isSidechain=true を除く。次の2種類について、ファイル順で最後の行から必要な項目だけを保持する。
   - I は type=attachment かつ attachment.type=instructions。attachment.reason の有無・値を問わず、トップレベルの timestamp と cwd を取る。attachment.files は参照しない。
   - S は type=api-request-shape。トップレベルの timestamp だけを取る。shape の内容・ハッシュ・cwd は使わない。
5. I は必須。S がなければ I、あれば I と S の時刻の大きい方を基準とする。同値でも作業場所は常に I から取る。各種類の最終行を選んでから、両方の時刻（S がなければ I のみ）をタイムゾーン付き ISO 8601 から UTC の整数ナノ秒に換算し、Unix epoch より後、最新 turn 完了以下かつ判定時刻以下を要求する。いずれかの欠損・不正・範囲外では古い行に戻らず unknown。JSON 行の破損、完了時刻不正、読み取り中のファイル差し替え・サイズ・mtime 変化も unknown。本文や shape を保持しない。
6. 作業場所 W は I の絶対パス cwd。存在するディレクトリを要求する。agent の worktreeId に `::` 以降の絶対パスがあれば実体が一致することも確認し、不一致は unknown。S 単独では W を決められないので unknown。read_launch と prefix_start から走査に渡すのは基準時刻と W だけとし、AutoMem の探索とスキルの走査を廃止する。

## 変更の判定

対象を次に限定する。通常ファイルの st_mtime_ns と基準を整数ナノ秒で比較し、厳密に大きければ changed。同じ時刻は通す。ファイルと対象ディレクトリのリンクはリンク自身の lstat と参照先の stat の両方を調べる。通常のディレクトリ自体の mtime は使わない。

| 場所 | 調べるもの |
|---|---|
| --claude-dir 直下 | settings.json、settings.local.json |
| W | .claude/settings.json、.claude/settings.local.json、.mcp.json |
| --claude-json | JSON オブジェクトの mcpServers または projects[W].mcpServers に非空の設定がある時だけファイルの時刻を採用。W は cwd の表記。該当キーの欠落は空扱い、対象のマップが不正なら unknown。値や他の情報を記録しない |

--claude-dir/skills と W/.claude/skills 以下、CLAUDE.md、AGENTS.md、MEMORY.md は検査せず、不在や異常も判断に使わない。対象の任意ファイルや任意の親の単純な不在は正常。対象のリンク切れ・循環、不正な種別、権限不足や走査中の消失は unknown。入力を実行せず、通常ファイル以外の内容を読まない。対象走査で changed と unknown が共存すれば確認できた changed を優先。基準特定に失敗した場合は走査しない。入出力・解析例外はこの検査内で閉じる。

設定ファイルは無関係の編集や touch でも抑止し得る。特に --claude-json は頻繁に変わり得るので MCP 設定のない場合を除いた。削除、時刻を保つ置換、時刻の丸め、設定を読んでから記録するまでの変更、親階層の指示、外部 MCP サーバー側の変更、任意の追加読み込みは網羅しない。描き直しの印が欠ければ過剰に止め得る。逆に片方だけの追記でも基準が進むので、設定を読み直していない場合は変更を見逃し得る。CLAUDE.md など除外したファイルの変更だけでキャッシュを失った例はまだ観測していない。別の版や構成で先頭に影響しても検出できない。キャッシュ本体を検査した結果とは扱わない。

## 判定の順序と記録

- tick は未確定照会、decide と既存の補正、controls、safety を維持する。Claude で effective=wake かつ safety=ok のときだけ送信設定・残枠判定より前に検査する。除外・パルス・未確定・安全条件違反を上書きしない。always 適用後なので再度 controls を通さない。
- changed / unknown はそれぞれ Decision("none", "prefix_changed") / Decision("none", "prefix_unknown") とし、effective=none、control は元のまま、miss=false、result=observe。decisions にも同じ action、reason、result を書く。単独では終了値 0。問題なし・対象外なら元の判断をそのまま通す。
- send では既存の一覧・世代再確認を通った後、最新 turn を再取得して再検査する。最初に検査した turn の識別子・完了時刻または worktreeId が変わっていたら既存の changed として中止する。検査で抑止する場合は専用の内部戻り値で tick に伝え、上と同じ記録にする。既存の result=unknown（受理不明）と混ぜない。抑止は attempts 挿入前で、予算を消費しない。
- 検査後に従来の直前時刻を取り、send_ms、send_c、窓と完了後60分未満を確認してから予約・送信する。検査で止めた場合はこの任意2項目を足さない。検査と送信は原子的でなく、最後の確認後の変更は残る。既存の settle と v1 スキーマには手を加えない。

## 要件との対応と観測点

| 要件 | 設計 | 観測 |
|---|---|---|
| R1 | 会話と時刻の特定 | AC1、AC4　合成 DB と JSONL から選ぶ基準 |
| R2 | 変更の判定 | AC2　仮ファイルとリンクの時刻、検査結果 |
| R3 | 判定の順序と記録 | AC3、AC4　偽 CLI の履歴、両記録、予約件数 |
| R4 | 入力と責務 | AC5　main の参照先、出力と文書 |
| R5 | 判定の順序と記録 | AC6　既存試験、台帳と JSONL の比較 |
