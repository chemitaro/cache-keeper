# Claude の設定変更による保留を絞る（A2）— 設計

## 方針と根拠

`keeper.py` の先頭検査に、設定の比較と、その巡回での再読判定を加える。比較できない初見を無条件に通すと本当の変更を隠す。台帳の列追加は旧版の INSERT と互換でなく、再読の承認を保存すると撤回の管理が必要になる。そこで既存の常駐プロセス内で直近の設定の要約だけを再利用する。

[Claude Code の設定範囲](https://code.claude.com/docs/en/settings)と[各キーの説明](https://code.claude.com/docs/en/settings-reference)、[API のキャッシュ対象・使用量](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)を参照（2026-12-17）。API の先頭は tools、system、messages の順。公式資料に全設定と先頭の対応表はない。次は誤って無視しないための分類で、すべての変更が必ずキャッシュを失効させるという意味ではない。

|トップレベルの項目|比較する理由・例外|
|---|---|
|permissions（allow、ask、deny、defaultMode など）、enabledPlugins|権限、利用可能なツールやスキルが変わり得る。|
|enableAllProjectMcpServers、enabledMcpjsonServers、disabledMcpjsonServers、allowedMcpServers、deniedMcpServers、managedMcpServers|サーバーの承認・制限・提供を通じてツールが変わり得る。|
|model、outputStyle、hooks、env|モデル選択、応答の指示、追加の文脈や起動環境に影響し得る。|
|idleCompaction|アイドル時や再開時の要約に関わる。先頭への影響を否定できず含める。|
|spinnerTipsEnabled が JSON 真偽値|[作業中のヒント表示](https://code.claude.com/docs/en/settings-reference#spinnertipsenabled)だけなのでこのキーだけ除く。追加・削除も同様。|
|上記以外の全項目|型違いの表示設定、tools、mcpServers、将来の未知キーを含め、全階層を比較する。|

## D1 設定の比較

- `load_config` に真偽値 `prefix_recheck` を追加。省略時 true。false は比較履歴を破棄し、二点とも基点版の mtime・API 検査に戻す。数値、文字列、null は他の不正設定と同じ終了値64。CLI 引数は増やさない。
- `ScheduleLog` が空で始まる比較用キャッシュを所有し、run_once → tick → check_prefix へ任意引数で渡す。単発実行は毎回空。キーは入力ルート、Orca 会話と epoch、Claude UUID、記録上の cwd、描画基準 T（最新 instructions と最新 api-request-shape の新しい方、後者なしなら前者）の組の SHA-256。可変長要素を区別して符号化する。直近256組までの LRU とし、消失時は初見と同じ。永続化しない。
- PrefixScan の既存4位置を固定順で扱う。通常ファイルは UTF-8 の JSON object とし、全階層の重複キー、非有限数、不正な形や読取失敗は検査不能。除外後のキーを再帰的に整列、空白を除き、配列順・文字列・型を保持する。数値は字句を型付きで保持して丸めによる一致を避ける。各位置で存在有無と正規化値の SHA-256 を比較する。値、パス、UUID、ハッシュをログや DB に追加しない。
- 既存の regular_reader、fingerprint を利用し、通常ファイルは開く前・開いた FD・読後の FD とパスの同一性を確認する。走査末にも存在と識別情報を照合し、不安定なら保留。設定位置自身または検査対象の親がリンクの場合はその経路を緩和せず、元のリンク・参照先検査を使う。通常とリンクの切替を観測したらその T では緩和しない。
- 各位置の直近の要約、実際の mtime、比較用変更時刻 M を保持。初見なら M は mtime（不在なら0）。要約が同じなら M は据え置く。異なる場合（新規出現を含む）は M = max(旧 M, mtime) とし、mtime が前回実測以下または T 以下ならさらに観測時刻と T+1ns を下限とする。既知の削除はその T では解除不能の変更として保持する。初見の不在だけでは削除と推定しない。検査不能の位置は比較情報を上書きしない。安定して観測した差は他の位置が不明でも反映する。
- T を超える M があれば D2 へ。再保存は未解消の変更を消さない。初見で mtime が T と同時なら従来どおり通す。検査の間に発生して戻った編集、過去時刻での置換や削除を再起動後まで検出する保証はない。

## D2 今回の設定用基準

`read_launch` の一度の走査から既存の時刻対と別に次の証拠を取り出す。launch_evidence の対象・作業場所検査を維持する。

1. 同じ sessionId（UUID の大小文字を区別しない）、主系列（isSidechain は欠落または false）の行に限定する。最後の api-request から末尾までに assistant がちょうど1行あり、その message.usage を使えること。異常な系列フラグ、要求と応答の対応不明、最新要求未完、重複応答、最新要求時刻の重複・逆行では再読を認めない。別会話・副系列・以前の成功を代用しない。
2. read = cache_read_input_tokens、write = cache_creation_input_tokens、input = input_tokens。すべて bool を除く非負整数で、read > 0 かつ **read ≥ 9 × (write + input)**。全入力の90%以上を読めたという仮説で、書き込みが0でも割り算はしない。公式の閾値ではない。
3. ナノ秒で max(M) < 要求開始 ≤ 応答 ≤ 最新完了 ≤ 現在、かつ既存 api_hold が通ること。比較は通常設定のみ。すべて成立した場合だけ今回の設定用基準を要求開始へ進める。T、M、窓、期限、MCP の基準、次巡の承認には反映しない。後続の弱い要求で再び保留するのは意図した制限。
4. 未解消の変更があれば prefix_changed、次に検査不能なら prefix_unknown、次に既存の api_hold の順。証拠不足は設定差の解除にだけ影響する。設定差がなければ従来の usage 条件を強化しない。通常設定以外の .mcp.json、ユーザー JSON の MCP、リンクの変更・不明は元の判定を独立に残す。

## D3 組み込みと検証

tick の既存候補と send 内の既存直前検査だけで評価する。比較用情報は各検査後に更新し、直前は候補時の観測からの差も調べる。既存の turn、API 時刻対、窓、期限の再検査を保つ。通常設定の存在・正規化値・T・cwd または解除に使った要求と応答・usage が変わればその巡回では進めない（検出した設定差は prefix_changed、解除根拠の不一致のみなら prefix_unknown。D2 の保留があればそちらを優先）。保留時の action/effective は none、result は observe。既存の予約トランザクション以降、停止、配送処理は変更しない。最終読取後の競合は残る。

### 合成試験（同一タイムゾーン、架空の連続2日）

各行で設定の mtime は当日 08:40:38。形の追記なし。08:55:00 の最初の要求と 08:55:30 の次の要求、各応答は開始の10秒後、input は各100。完了を各系列末の応答時刻とし、09:50 にそれぞれ独立に評価する。

|会話|T|最初の read / write|次の read / write|
|---|---|---|---|
|甲|前日20:02|13383 / 70000|84000 / 3200|
|乙|前日14:05|13383 / 96000|111000 / 2400|
|丙|前日20:24|13383 / 121000|142000 / 1800|
|丁|当日03:20|13383 / 144000|163000 / 3000|

丁には 08:46 の先行ヒット（96000 / 1000）も入れ、最新要求を優先する。各会話で初見の新しい設定と既知の idleCompaction 切替を試す。ほかの条件を満たせば次の要求の系列だけ wake、10:20 の初回判定では両系列とも窓外。

|要件・条件|観測点|
|---|---|
|R1・AC1|D1 の同一プロセスで連続検査し、M と保留理由を照合。|
|R2・AC2、AC3|D2 の比率・時刻の両側と等号、D3 の合成履歴で tick の判断と fake 配送数を照合。|
|R3・AC4|D3 の再検査前に差を挿入し、decisions、attempts、window_attempts と後続候補を確認。|
|R4・AC5|設定読込と単発・常駐の切替、台帳構造、JSONL、標準出力・エラーの合成固有値検査、文書照合。|
