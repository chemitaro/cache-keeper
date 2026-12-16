# キャッシュの先頭に関わる変更で起こしを止める — 設計

## 根拠と方針

読み取り専用で確認した Orca の journal_items では、完了 turn の item_id に Claude の UUID がある。紐付く JSONL で type=attachment の attachment.type=instructions に files（path と type、User・Project・AutoMem など）があり、CLAUDE.md、AGENTS.md、MEMORY.md を確認した。初期には reason がなく、再起動時には reason=session_start の差分もある。skill_listing、deferred_tools_delta、mcp_instructions_delta もある。type=api-request-shape の shape には system と tools があり、設定変更を挟んで tools だけが変わる例があった。

これらは観測した形式であり、全版の保証はない。shape は再出現し、起動との一対一対応を確認できない。最後の turn も設定を読み直した証拠にはならない。起動を直接示す情報を優先し、古めの基準による過剰抑止を許容する。現在のハッシュだけでは過去の内容と比較できないので、履歴の新設を避けて更新時刻で近似する。

## 入力と責務

keeper.py 内の読み取り専用の検査に分ける。main から tick、send に場所を渡す。既存の直接呼び出しも同じ既定で動かす。新たな依存や状態ファイルは不要。

| 引数 | 省略時 | 用途 |
|---|---|---|
| --claude-dir | ~/.claude | 設定・指示・スキルと projects の親 |
| --claude-json | ~/.claude.json | ユーザー・ローカル MCP 設定 |

各既定は実行時の Path.home() から独立に算出。指定は絶対パスに限り、違反は argparse の終了値 2。指定先がなくても既定に戻らない。既存の --orca-dir、--state-dir、--config と併用する。

## 会話と時刻の特定

1. turns(db, sid, epoch) の先頭を使う。journal_chat_state の現 epoch、同じ session_id、root=1、hidden=0、kind=turn、完了あり、turn_completed_at 降順、sequence 降順。attempts は keeper 自身の試行しか網羅しない。古い turn を探して補わない。
2. item_id が文字列で `legacy:claude:` から始まれば、次のコロンまでが ASCII の十六進 UUID（8-4-4-4-12、比較とファイル名は小文字）、続く部分は空でないことを要求する。不正・欠落は unknown。別形式の非空文字列は Claude 記録と結べないため対象外としてファイルに触れない。これは既存の送信経路が扱うプロバイダー情報のない turn との互換境界であり、将来形式が変わると検査が効かなくなる。
3. projects 直下の各実ディレクトリでその UUID.jsonl だけを探し、通常ファイルちょうど1件を要求する。プロジェクト名の符号化を推測しない。サブエージェント以下は探さず、プロジェクトのリンクは辿らない。候補ファイルのリンク、重複、探索失敗は unknown。
4. UTF-8 の JSON オブジェクトを行単位で読み、他セッション・isSidechain=true を除く。sessionId が一致する type=attachment、attachment.type=instructions のうち、最後の attachment.reason=session_start をファイル順で採用する。なければ最初の reason なしの instructions を使う。後続の reason なし、shape 単独では基準を進めない。採用行のトップレベル timestamp はタイムゾーン付き ISO 8601 を UTC に換算し、Unix epoch より後、最新 turn 完了以下かつ判定時刻以下を要求する。新しい起動印が不正でも古いものに戻さない。行の破損、基準なし、完了時刻不正、読み取り中のファイル差し替え・サイズ・mtime 変化は unknown。本文や shape を保持しない。
5. 作業場所 W は採用した行の絶対パス cwd。存在するディレクトリを要求する。agent の worktreeId に `::` 以降の絶対パスがあれば実体が一致することも確認し、不一致は unknown。AutoMem は採用行までの同じ会話の instructions.files から最後に確認できた type=AutoMem の絶対パスで末尾が MEMORY.md のものを使う。差分にない場合も拾う。なければ該当 JSONL の兄弟 memory/MEMORY.md。作業ツリーとメモリーの保存元が異なる場合に備える。

## 変更の判定

対象を次に限定する。通常ファイルの st_mtime_ns と基準を整数ナノ秒で比較し、厳密に大きければ changed。同じ時刻は通す。ファイルと対象ディレクトリのリンクはリンク自身の lstat と参照先の stat の両方を調べる。リンクされたスキルディレクトリの中も確認する。

| 場所 | 調べるもの |
|---|---|
| --claude-dir 直下 | settings.json、settings.local.json、CLAUDE.md |
| W | CLAUDE.md、AGENTS.md、.claude/CLAUDE.md、.claude/settings.json、.claude/settings.local.json、.mcp.json |
| 両方の skills（--claude-dir/skills と W/.claude/skills） | 非隠しの直下ディレクトリごとの SKILL.md。ディレクトリ自体がリンクの場合も含む。定義以外の参照資料やスクリプト、通常ディレクトリの mtime は除外 |
| 自動メモリー | 上記の MEMORY.md だけ |
| --claude-json | JSON オブジェクトの mcpServers または projects[W].mcpServers に非空の設定がある時だけファイルの時刻を採用。W は cwd の表記。該当キーの欠落は空扱い、対象のマップが不正なら unknown。値や他の情報を記録しない |

任意ファイルや任意の親の単純な不在は正常。記録で明示された AutoMem の消失、リンク切れ・循環、不正な種別、権限不足や走査中の消失は unknown。入力を実行せず、通常ファイル以外の内容を読まない。対象走査で changed と unknown が共存すれば確認できた changed を優先。基準特定に失敗した場合は走査しない。入出力・解析例外はこの検査内で閉じる。

設定ファイルは無関係の編集や touch でも抑止し得る。特に --claude-json は頻繁に変わり得るので MCP 設定のない場合を除いた。削除、時刻を保つ置換、時刻の丸め、起動から最初の記録までの変更、親階層の指示、外部 MCP サーバー側の変更、任意の追加読み込みは網羅しない。起動印の欠落で古い時刻を使えば変更済み状態が長引く。キャッシュ本体を検査した結果とは扱わない。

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
