> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# Antigravity の手動測定の設計

## 取得できる範囲（R1〜R5）

2026-12-18 の実機で、判断記録の構造と件数、SQLite 本体のスキーマ・型・時刻・種類別件数を読み取り専用で確認した。個別 ID はメモリ内の照合に限った。次の数は一時点の観測であり、試験の期待値や実行時の定数にはしない。

- stage1 の Antigravity は kind/type のない判断1,944行、5会話・5組（Home を含む）。Orca の下記条件で turn 506件。ordinal は各組内で一意の整数、完了時刻は整数ミリ秒を表す REAL で順に増加し、501組の差が取れる。ほかは message 2,105、tool-call 2,077、bot-item-note 253、status 225、diff 113、agent-start 33、automation-saved 8、approval 6、question 1。turn 以外を挟むのが通常である。
- Orca の journal_items に API ごとの入力・読取 token 専用列はなく、対象の context_window の値域も 0 と 1 だけ。巡回更新時刻も API の時計にできない。
- `~/.gemini/antigravity-cli/conversations/*.db` 65件に共通して gen_metadata は idx、data、size のみ。data は型を集計した1,985件すべて BLOB。steps にも metadata、step_payload 等はあるが、独立した API 時刻・入力・読取列はない。ファイル名の幹と Orca 会話 ID の直接一致は0件。`~/.gemini/antigravity/conversations/` は空。両ルートの conversation_summaries.db に更新・最終入力時刻はあるが API 別の計数列はない。
- BLOB、要約、履歴、ログ、本文を含み得る JSON は開いて解析しない。内部に usage が存在しないとは断定しない。安全な項目の位置・意味と一意な帰属が確認できないため、実行時は Antigravity 側を一切開かない。時刻の近さやサイズからの対応付け、別 CLI の記録の転用も行わない。

## A 入力と照合（R1、R2、R5、R7）

`python3 -B measure_agy.py`。引数なし、標準ライブラリのみ。信頼できる自分の既定 HOME と正規の記録を前提にする。keeper・measure_codex を import しない。常駐・設定読込・ネットワーク・子プロセス・一時ファイル・DB 更新なし。

1. 本文を含まない `~/.local/state/cache-keeper/stage1.jsonl` を開いた時のサイズまで読み、改行済み UTF-8 JSON オブジェクトを使う。末尾未完は1件として数えて無視。短縮、途中の JSON 破損は全体失敗。通常の判断行には種類タグがない。トップレベルに kind または type がある拡張行は未知として1行1件を数えて飛ばす。既存形式の追加フィールドは無視。
2. keeper.tick が chat に限定して記録する provider=antigravity の非空文字列組 (session_id, epoch) を全期間で集合化する。役割・状態で絞らない。対象でキー不正は除外行数を返す。同じ組で提供元が異なるか欠けた判断もあればその組全体を除き、曖昧組数を返す。
3. `~/Library/Application Support/Orca/agent-session-domain.db` を [共通手順](../codex/design.md#orca-db-の共通手順) で読む。両入力の通常ファイル検査（DB は接続前に lstat）と `text_factory=bytes` を保つ。`measure` は全組の OTHER_ITEMS と TURNS を同じ読み取りトランザクションに収める。空集合でもその中で TURNS の LIMIT 0 により列を検査する。
4. 各組に session_id、epoch を束縛し journal_items の root=1、hidden=0 のみを照会。kind='turn' の ordinal、turn_completed_at だけを取得し、他は kind の比較による件数集計だけ。上記9種類を既知の非対象、残り（NULL を含む）を未知とし別計数。種類名自体は返さない。非対象・未知は前値に一切作用しない。列の欠落は全体失敗。ID は出力しない。

## B 間隔と窓（R2、R3）

- 対象組ごとに全履歴を ordinal 昇順で扱う。turn がなければ未対応組。ordinal が非整数または重複ならその組全体を順序不明として除く。番号の飛びは許す。残りで時刻は正の整数または整数値の有限 REAL（Unix ms、上限 2^53−1）。欠損・不正はその行を数え前値を消す。先頭の有効時刻を基準に、次が同時刻・逆行なら組を作らず切断を数える。厳密な増加なら差を1組とし、どちらも今回を新基準にする。
- 下端を分で 0, 1, 5, 10, 15, 30, 45, 53, 59, 60, 90, 120, 360, 720, 1440 とし、次の下端未満、末尾上限なし。整数 ms のまま分ける。各帯の pairs、異なる session_id 数、下端以上の pairs 累計を空でも0で出す。合成例で 5分、59分、24時間の差なら各該当帯に1、下端5分以上に3、60分以上に1。
- 完了間隔には処理時間や複数要求が含まれ、削除・未記録・提供元変更も識別しきれない。保持の観測には同一系列の連続 API 時刻と各回の入力 I、読取 C が必要。C=0、部分、全量と欠測を分け、同一先頭、自然ヒット、経路変更も考慮する必要がある。ここでは算出不能。既存53〜59分帯や5分巡回との比較は頻度の確認に限る。

## C 費用の読み方（R4）

[Gemini API 公式価格表](https://ai.google.dev/gemini-api/docs/pricing#gemini-4-neon)と[キャッシュの説明](https://ai.google.dev/gemini-api/docs/caching#implicit-caching)を2026-12-18に確認。Gemini 4 Neon Standard 有料枠の暗黙キャッシュを参考にする。最低入力4,096 token、RAM は最長24時間のベストエフォート、退避時に SSD に最長12時間残る場合もある。両時間は足さない。保持や定期要求による延長の保証はない。明示キャッシュの TTL は使わない。2027-01-12 からの Gemini 4 の書込1.25倍・既定最低5分は予告で、下の比較には適用しない。再利用前に公式条件を再確認する。

手引きだけで次の合成例を示す。実モデル・契約・請求は不明。100万 token あたり米ドルで通常入力3、読取0.15、出力15（思考込み）。この時点で暗黙の書込加算・保存料なし。共通入力 L=10000、起こし1要求で読めた量 K、追加通常入力32、総出力32 とする。以下はすべてマイクロ米ドル。

- 起こしは 0.15K + 3(L−K+32) + 15×32。K=10000 なら2076、5000 なら16326、0 なら30576。
- 次回の共通部分の再読は30000、全量読取は1500、差は28500。残りの入出力は同じ前提。自然に全量読める場合や次回なしでは追加節約0。複数要求や読み直しを実際に防げた量は不明。間隔にこの額を掛けない。

## D 出力と運用（R1〜R7）

- 成功は終了0、標準出力に JSON 1個、標準エラーなし。A、B の除外・無視件数、対象組数（曖昧除外後）、対象会話数、turn 数（順序判定前）、総 pairs、帯別集計、`wal`（接続直前か閉じた直後に -wal があれば true）と固定値 clock=turn_completed_at、usage_status=unavailable、send_enabled=false に限る。api_gap、input_tokens、cached_tokens、lifetime、wake_cost、reread_cost、savings、benefit、recommended_window は常に null。空入力でも DB の存在・構造を検査する。
- 引数ありは終了2、入力・読取・検証失敗は1。いずれも stdout 空、stderr は固定の使い方または入力失敗文だけ。原文・例外・パスを出さず、復旧は入力状態を確認し安定後に手動再実行する。破損時は結果を使わず管理者に戻す。停止は再実行をやめるだけ。
- 既存の verified は antigravity を拒否し、送信条件にも Claude 限定がある。判断の wake は配送を意味しない。手動集計から既存の照会・送信・圧縮を呼ばず、既存経路は合成試験で比較する。
