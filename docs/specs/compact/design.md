> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# 圧縮候補の判断と記録

## D1 どの判断を評価するか

keeper.py の tick が最終的な record を作った後、JSON 化の前に評価を添える。手動と常駐で共通。設定 compact_observe が true かつ provider が claude の chat に限り、次の上から最初の一致を trigger にする。起こし側の再検査による理由の置換後の値を使う。

|既存行の条件|trigger|
|---|---|
|action=miss|miss|
|action=none、result=observe、reason が prefix_changed、prefix_unknown、api_expired、api_unknown、daily_limit、cost_over、cost_unknown_streak、cost_clock、role_changed、role_unknown、worker_unknown、dispatch_unknown、recent_input、input_unknown、work_unknown のいずれか|その reason|
|effective=wake、result が limit、expired、unsafe_c のいずれか|その result|
|action=sleep、effective=sleep、reason=idle|idle|
|その他|追加なし|

miss は同一会話・世代・更新の直前が early だった窓外判断に限る。cold から作り直さない。idle は役割上維持を終えた件数も見えるよう非候補として残す。除外等で miss が残る場合も D2 で拒否する。未確定・重複・変更で同一対象を確定できない場合、予約後の失敗、単に送信設定が無効な場合には追加しない。日次・週次の理由は実際に発生した場合だけ使い、追加で台帳を照会しない。繰り返す保留は巡回ごとの判断件数であり、固有会話数や節約回数ではない。

## D2 安全条件

判断は送信許可にならない。純粋な判定関数に D1 の trigger、既存の初回 Chat と役割の problem、制御、設定、以下の入力経過・入力中・待ち行列・費用を渡す。表示用 role や窓外の effective だけから役割の適格性を推定しない。

1. 役割と状態の不適格を一つにまとめる。done、停止・閉鎖なし、除外・稼働中の pulse なし、世代・更新・完了が既知で有効、compacted が明示的に false、problem なしをすべて要求する。role_changed、role_unknown、worker_unknown、dispatch_unknown、work_unknown、recent_input、input_unknown、cost_clock、unsafe_c の trigger は初回値で救済しない。終了 worker は Home または稼働する直属の配下がいる親を兼ねる場合だけその役割で扱う。それ以外の既知の役割は Home・親なら通し、open、別室、元統括、通常は実作業から0分以上 idle 未満だけ通す。always は起こし専用で、圧縮の拒否条件を覆さない。miss で完了から60分以上でも失効だけを理由に除外しない。
2. D1 の行に限り、同じ session_id と epoch の journal_items から [B2 の本人入力](../role/design.md#d3-本人入力) と同じ SQL 分類で、全 user message の host / device の最大 observedAt を求める。hidden、非 root、未完了を含め、順序に依存せず、本文を取り出さず逐次処理する。自動・本人以外を除き、該当なし、由来不明、破損、本人時刻が非数値・真偽・非有限・非正・at_ms より未来、読取失敗は一つでもあれば不明。世代不明も照会せず不明。at_ms との差をミリ秒のまま比較し、900000 以上を通す。既存 input_hold の60秒判定と予約直前の時計を変えない。
3. typing と queued はそれぞれ true（あり）、false（なし）、null（不明）。両方 false のみ通す。現行の入力源では両方 null 固定。done、本人入力からの経過、既存の hint、送信の結果から空とは推定しない。新しい CLI、本文取得、送信直前の再検査を追加しない。

## D3 費用

[B1b の標準価格と単位](../cost/design.md#d3-比較の単位と反実仮想)をそのまま使う。比較関数の入力は同一会話・世代・判断時点、同じ次回実利用の範囲で確定した三組の要求列。C は圧縮処理全体、U は圧縮後の次回利用の上限、L は未圧縮の次回利用の下限。各組は重複なく照合済みの全要求の model と usage を一要求一件で渡す。範囲・帰属・上下限の根拠が揃うことは呼出側の前提で、保証できなければ組を渡さない。過去の平均、最後の使用量、圧縮率の仮定、週次の再読便益を代入しない。現行の履歴にこの組はなく、tick は常に欠測を渡す。合成試験からのみ完全な組を与える。設定値や新規収集経路を作らない。

各組の各要求を cost_request で検査し、CostRequest.price を組別に整数加算する。通常入力、5分書込、1時間書込、再読、出力の順で COST_PRICES のモデル別係数を掛ける。単位は 10⁻⁸ 米ドル相当。未知モデル、空列、欠落、不正型、負数、書込合計不一致など一つでも検査不能なら三額とも null。正当なゼロは残す。判定は C + U < L。例えば claude-opus-5-5 で C の出力1、U の再読20、L の通常入力7（他はすべて0）は 2000 + 400 < 2800。L の入力6なら同額、5なら超過で通さない。

## D4 設定・出力と障害

load_config は compact_observe を省略可の真偽値として許す。既定 false、null や数値等は既存の設定エラー（64）。send と独立で、false・省略時は追加の照会も項目もない。対象の stage1.jsonl の一行にだけ compact オブジェクトを加える。

|キー|値|
|---|---|
|trigger|D1 の文字列|
|input_age_ms、typing、queued|D2 の数値または真偽値。不明は null|
|compact_cost、next_upper、plain_lower|D3 の C、U、L|
|reasons|以下の順で該当する全理由を重複なく並べた配列|
|candidate|reasons が空のときだけ true|

理由は D2 の順に ineligible、input_unknown または input_recent、typing_unknown または typing、queue_unknown または queued、最後に D3 の cost_unknown または not_cheaper。拒否が先にあっても他の結果を落とさない。追加読取の SQLite エラーや不正な費用入力は当該条件の不明に閉じ、例外文・時刻の原値・由来・本文・識別子を追加しない。既存の書込失敗や巡回中断は従来どおり。台帳、判断行数、照合、スケジュール、CLI 予算には手を加えない。追加読取には時間がかかり、後続の判断時計は進み得る。巡回時点の記録から将来の安全を保証しない。

README と docs/evaluation.md に有効化、対象表、項目・単位、欠測、件数の読み方、既存停止条件の維持を書く。send=false のまま compact_observe=true で次巡の該当行を確認し、false またはキー削除で次巡から戻す。過去行は残る。旧版へ戻す前は未知キーになるため削除する。

|要件・受入|設計|観測点|
|---|---|---|
|R1、AC1|D1|tick の既存行との対応|
|R2、AC2|D2|合成 journal_items、役割表と三値入力|
|R3、AC3|D3|要求列ごとの整数合計と理由|
|R4、AC4|D1、D4|設定読込、両巡回の JSON と手引き|
|R5、AC5|D1〜D4|偽 CLI 呼出列、台帳差分、終了値|
