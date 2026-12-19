> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# Claude の起こし直前の検査設計

## 方針

keeper.py の tick で絞った候補だけを send で再評価する。巡回冒頭の一覧だけでは途中の完了や停止を見逃す。表示用 role 一つでは親と終了の重なりを表せないので、既存の Chat の各属性から判定する。新しい台帳、常駐監視、配下の会社別の規則は不要。

## D1 役割の判定

既存の workers、bot_chats、roles と decide、controls を両時点で共用する。Claude にだけ次の拒否条件を加える。他社の観測規則を変えない。

- 最新の委任は dispatch_contexts の dispatched_at 降順、同値は id 降順の先頭。なしは通常、dispatched は open、completed / failed は finished。これ以外は dispatch_unknown。
- 自分が統括する run の直属 dispatched を全件調べる。従来どおり同じ dispatch と run の dispatched 投影で exited は除外、live かつ in_progress を1件以上確認すれば親。対応なし、矛盾、判定不能は worker_unknown。別の子が live でも不明を残す。既存の26回以上の再取得でも不明を送りに転じない。
- bot 一覧と各 bot の会話一覧が完全なら所属なしは通常。重複、不達、明示的な打ち切り、必須属性の欠落・不正を通常扱いしない。home、closed、paused は真偽値。pulse は既存の run と稼働確認を用いる。取得自体の失敗は D4 に従う。
- 既存の判断順（停止・状態・時刻・窓、圧縮済み、Home、親、終了、実作業、未確定、除外・pulse・always）と表示を保つ。roles の問題がある場合、既存の問題による保留に加え、制御適用後も wake になる場合を必ずその問題で保留する。未確定や窓外など元々送らない判断はそのまま。役割が既知で実作業時刻だけ不明の場合の always は従来どおり。

## D2 予約前の順序

1. tick の既存の送信条件、先頭と API、週の停止、巡回枠を満たしたときだけ send に orchestration の読取接続と初回の会話情報（bot 所属を含む）を渡す。cost_clock による再試行も最初から検査する。
2. 各候補ごとに workers の全ページと bot_chats を取り直し、続いて従来の agent list の完全性、一意性、種別・提供元・場所・更新・done・世代、最新完了の同一性を確認する。初回に所属した bot の情報が消えた場合は保留。親・終了・pulse・bot 関連の値を持ち越さず新しい Chat を作り、最新の runs と委任、pulse、bot の状態で D1 を再計算する。初回の設定は巡回単位で固定する。
3. 同じ世代の history を再読し、初回と同じ最新完了を要求する。既存の先頭と API の再検査、窓と安全時計の検査を残す。最終の send_ms を基準に実作業経過も更新し、Claude の窓は完了時計を使う。D1 で再び有効な wake にならなければ role_changed（不明なら D1 の理由）。例外が残る終了だけでは止めない。初回の不適格を再評価で救済しない。
4. 既存の CLI 残量確認、台帳の begin immediate、週境界、費用、重複、日次上限を維持する。最初の予約 INSERT の直前に D3 を実行する。Orca の読取は巡回冒頭のスナップショットに固定せず、先行する SELECT のカーソルを閉じてから新規に行う。通過後は従来の一括予約、通常送信、照合だけを行う。台帳ロック待ちを含め観測間には競合が残る。

## D3 本人入力

journal_items の同じ session_id と epoch の kind=message、message_role=user 全行を対象にする。root、hidden、完了 turn との結合、sequence の新旧で切らない。SQL で payload_json の $.body.typedBy.by と $.observedAt の型と値だけを調べる。本文は取り出さない。host / device のどれか一つでも、検査時の壁時計（ミリ秒、予約直前に再取得）との差が 0〜60000 ms なら recent_input。自動入力（typedBy なし・null）や他の既知の文字列の由来は対象外。該当なしは通す。

本人入力の時刻は正の有限な JSON 数値に限る。欠落・真偽・文字列・未来、壊れた JSON、由来を判別できない構造、読取失敗、時計が send_ms より逆行した場合は input_unknown として送らない。不明と直近が重なれば不明を優先する。直近の行に限らず時刻欠落が残る世代は保留が続き得る。照会は候補の当該世代に限定し、履歴を全件メモリに蓄積しない。

## D4 記録と失敗

- 新規の保留は decisions と stage1 に action=none、reason は上記理由、result=observe、stage1 は effective=none。初回の role と control を残し、send_ms、send_c は算出済みの場合だけ残す。理由は tick の既存の daily_limit 等と同様に処理し、予約も送信枠の減算もせず、保留単独なら終了値0。D2 の一覧・役割取得失敗は role_unknown。既存の agent 再照合の changed 等は維持する。
- 巡回冒頭の必須一覧の取得失敗・不完全は従来同様に巡回を中止する。CLI は追加読取も巡回合計256回・180秒、既存の再試行制限に従い BudgetExhausted は握りつぶさず終了値1。予約後の不明や照会、終了値2の扱いは変えない。
- README と docs/evaluation.md に適用順、理由、件数の数え方（新理由を保留として集計）、追加読取による予算切れ、競合と事後停止の限界を書く。異常時は send を false にして台帳を維持し、未確定の照会を継続する。ログに入力時刻・由来・識別子を追加しない。

## 対応と観測点

|要件|設計|観測|
|---|---|---|
|R1 / AC1|D1|decide、controls と tick の合成役割表|
|R2 / AC2|D1、D2、D4|偽 CLI と別接続の更新前後、両判断記録|
|R3 / AC3|D3|合成 journal_items、偽時計、送信呼出数|
|R4 / AC4|D2〜D4|attempts、window_attempts、cost_weeks、sends の差分、CLI の順序・枠と終了値|
