> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# Codex chat の起こしの設計

## D1 観測と選択

2026-12-18 の測定報告では0〜20分で15,928組中4組が読取ゼロ、20〜32分は22組とも読取あり。35分の1組はゼロ、59〜60分の4組は読取あり、65分の1組はゼロ。通知間隔と完了からの経過は異なる。帯の件数は提示された総数15,946と合わないため合算しない。少数例から失効時刻を断定しない。起こし約0.03〜0.10米ドル、再読約0.55〜4.8米ドルという試算を踏まえ、5分巡回の位相を一巡分と1分の余裕で覆う [18,24) 分を採用する。中心は21分で、30分の保持仮説にも余裕がある。遅れた巡回の追送はしない。

実機の Orca 1.4.312 で agent list の kind=chat、agent=codex を確認。agent send --help は提供元を限定せず chat のセッションを受け付け、terminal を拒否する。既存の通常送信を使い、--now、再試行、別経路を使わない。受理は応答を保証せず、競合時はキューに入る。既存 DEFAULT_MESSAGE の作業禁止・NO_REPLY のみという依頼は提供元に依存しないため Codex ではこの定数に固定する。message の上書きは Claude のみ。実機に送っておらず、受付形式と応答遵守は未確認。下書き、待ち行列、直前確認後の競合は排除できない。[手引き](../../evaluation.md)の事後停止条件（道具使用・外部送信・本人入力との競合・誤帰属など）を両社に適用する。

## D2 巡回と予約

- keeper.py に集約する。load_config に真偽値 codex_send（省略 false）を追加。既に verified が codex を許すため、単独では旧設定で意図せず送る。send、owner_log_ready、codex_send がすべて true かつ verified に codex があるときだけ新規送信。run_once の各読込時に反映する。Claude の条件は従来どおり。Antigravity は従来の観測だけ。
- tick、decide、controls の always 判定、長期連続時の再確認、send が同じ提供元別の窓を参照する。Codex は無効時の観測も固定18〜24分。Claude は start/end（既定53〜59分）。両者とも history の同一 session_id・現 epoch の可視 root turn の最新 turn_completed_at（起こしを含む、Unix ms）から計算。stage1 の window_clock=completed、window_ms、window_in_range と c に反映し、b は更新齢のまま。updatedAt も正の整数で現在以下を要する。完了欠落・不正・未来・最新の同着や未完了・世代不明は Codex を保留。直前には同一の最新 item_id と完了値、updatedAt、worktree、提供元、種別、世代、done を要する。完了後の更新だけで窓を延長しない。
- [B2](../role/requirement.md) AC1〜4 の優先順と再取得を共用。除外、停止・閉鎖、pulse、役割不明、未解決を always でも通さない。既知の always は圧縮済み・終了を上書き可能。それ以外は圧縮済みを除き Home、活動中の直属配下あり、終了 worker、通常の順。通常は実作業から idle 未満（既定180分）。実作業は起こし・compact を除く。Codex では復元できた race/failed の専用起こしも除き、起こしか判別不能なら当該世代を保留。初回から送れない候補を直前に昇格させない。Claude 専用の prefix・API・compact 評価を誤用せず、api と proof を分岐前に初期化する。
- tick.lock 下で照会と D4 の確定を先に行う。Codex は判断時と予約時に D3 のアンカー対応・利用通知が確認でき、変更がないことを要求する。時間のかかる読取後に B2 の一覧・役割・履歴を再取得し、BEGIN IMMEDIATE 内で時刻を取り直す。最新の窓、日・週界（跨げば予約せず再判定）、D4・D5 の停止、重複、日次枠を調べ、最後に input_hold で同一世代の host/device の observedAt が60,000 ms以内（含む）または確認不能なら保留。窓・日・週が検査中に変われば見送る。直前時刻を send_ms、cost_ms と日・週の基準にする。
- ledger の attempts に provider TEXT NOT NULL DEFAULT 'claude' を冪等に追加（旧版の送信は Claude のみ）。従来の主キーと window_attempts を維持し、日次は provider・epoch で分けず session_id と quota_day で数える。旧未日付行も従来どおり課金。attempts、window_attempts、提供元別 cost_weeks の加算、Codex なら D4 の行を一取引で確定してから一度だけ CLI を呼ぶ。失敗・未配送も枠を返さない。全社計10予約/巡。保留は decisions と stage1 に理由を残し枠を使わない。CLI 例外や不正な受付でも予約済みなら消費する。既存 settle と agent wait を使用。request のない不明も含め再送なし。

## D3 配送と利用の照合

1. 同一予約キーで [B1b D2](../cost/design.md) の operationId、submission、receipt、userItemId、可視 root turn を突合する。sent は非 queued、admitted_submitted、own 成功、台帳 turn_id と item_id の一致を要する。race/failed は専用ターンが一意に復元できる場合だけ同様に計上。共有、遅延配送の可能性、矛盾、未解決は不明。未配送は B1b の非 queued 終端証明を Codex に置換し、アンカー後から終端まで Orca に対応 turn・保留入力がなく完全な rollout に新しい開始・利用もなく、その後にも遅延配送の証拠がない場合だけ。証拠がなければゼロとしない。
2. Orca は readonly（mode=ro、WAL を含む）で必要な列と SQL で投影したメタデータのみ取得。turn_item_id が対象 item_id の同世代の可視 root message 群から一意な (codex_thread_id, codex_turn_id) を得る。両値がない行は証拠にせず、片側欠落・矛盾は不明。後者は turn.provider_turn_id と一致し、同じ組を別 turn に割り当てない。thread は全世代で所有者が一意、[D1 の測定設計](../codex/design.md)どおり UUID 末尾で唯一の通常 rollout に対応させる。2026-12-18 の読み取り専用の直近完了標本40件で、assistant message からこの対応と次の開始・終了、区間内の token_count を確認した。起こし固有の証明ではない。
3. --codex-dir（絶対パス、既定はホーム直下の .codex）の sessions 以下を使う。リンク・重複・別名を拒否。測定設計 D2 の行頭のみのバイト投影を keeper 側で行う。-IB 単体起動を保ち、測定コマンドを起動・変更しない。event_msg の task_started の turn_attribution.turn_id から task_complete の root_turn_id と turn_id がともに一致するまでをファイル順で一意に区切る。開始・完了の重複、入れ子、中断、不一致、別系列、予約より前の起こし開始、区間外に帰属不能な利用があれば不明。本文や行全体を展開しない。
4. event_msg.token_count の total_token_usage と last_token_usage を測定設計 D2 の6列・時刻・累計差規則で検査する。直前区間から前値を持ち越し、完全再通知は区間をまたいでも無視。系列先頭と確認できる場合のみ累計=last を初回とする。未知の種類は飛ばし、token_usage_record は加算しない。対象要求の基準不足、欠落、非増加、時刻範囲外、累計飛び、破損は不明。各ターンに新規要求が1件以上必要。アンカーには最後の有効要求を要する。追記途中・読取中の変更は採用せず次回へ。B1b 同様に対象 DB 行の再照合とファイルの fingerprint で変更を検出する。証拠が完全な直列記録を前提とし、時刻の近さでは補わない。探索結果は巡回内で共有し、対象外の本文、他会話の利用履歴を走査しない。

## D4 毎回の記録と自動停止

- 台帳に codex_wakes を追加。attempts と同じ複合主キー、state、first_input、first_cached、input_sum、cached_sum、decided_ms、stop、resumed_ms を持つ。追記ログでは遅延照会を重複計上しやすいため台帳だけを正本とする。予約時 pending、他列は NULL。配送確認後に初回要求の C>0 を hit、C=0 を miss とし、初回と全要求合計の I、C を保存する。後続の道具呼出しのヒットで最初の失敗を隠さない。undelivered と unknown の量は NULL。生の例外、本文、追加の外部識別子を残さない。
- Codex 全体で未判定を同時に1件までに制限。送信直後と毎巡の照会後（無効・停止中も）に pending を照合し、確定まで他の Codex は codex_pending で保留。次の候補が同巡でも再検査する。予約から10分（巡回2周期）以上の最初の照合でも不明なら unknown。記録不能・行欠落時は新規予約不可。再起動時も未確定から続行。終端更新と停止は一取引で一度だけ。遅着は attempts と週次の最新照合に反映し、確定済みの安全判定は上書きしない。
- 予約順（単一未判定、行の INTEGER PRIMARY KEY 相当の単調な連番を別途 UNIQUE NOT NULL で予約時に採番）で直近の解除以後を数える。hit でリセット、undelivered は無視、miss と unknown は各1失敗として連続2件目に stop=codex_cache_streak と判定時刻を保存、標準エラーにも固定理由を出す。不明は読取ゼロの統計には含めない。短い帯のゼロは4/15,928と稀だが独立性は仮定できない。単発の揺れは許し、3回目の費用を避ける。後続の全予約で未解除行を確認し同じ理由を記録する。Claude の枠・停止には作用しない。
- 運用者は codex_send=false にして反映を確認し、配送・記録欠損と費用を調査する。keeper.py --config CONFIG --resume-codex-cache N（N は停止行の連番）を使う。独立モード、tick.lock、既存台帳 mode=rw、BEGIN IMMEDIATE、設定再読込で明示 false・未解除の同一停止・未判定なしを確認し resumed_ms だけを記録。相違は非0・無変更。週次停止や個々の未解決は解除しない。原因解消後に再度有効化する。
- 記録は初週以後も継続。運用者が有効化時刻から7日間を UTC ms 半開区間で cost_ms により抽出し、12月23日にその時点までの件数、各回の初回・合計 I/C と状態、hit/(hit+miss)、停止と欠測、週次比較の確定状況を報告する。分母ゼロは算出不能。初週途中なら暫定と明記し7日後に補完。未導入なら未開始と記す。公開用には識別子を出さない。

## D5 提供元別の週次比較

- [B1b D1〜D4](../cost/design.md) の予約週（UTC 月曜起点）、スナップショット、期限、帰属、報告、停止を維持する。OPEN_WEEK、STOP_WEEK、cost_hold、detect_late、cost_snapshot（対象抽出と前後の試行も）、確定・解除の全 SQL を provider で分離。既存の --weekly-cost で各社最古の open を各1週まで独立に処理する。一方の待ち・欠測・資料障害でも他方を試みる。Claude の既存単一 JSON を維持し、Codex 予約履歴があるときだけ codex に同形式の報告を追加する。片側の未確定・障害はその側を status=pending/error とし他方の値を残す。終了値は設定不正64、処理失敗1、超過・欠測2、待ち・競合75、正常0の順に優先。Codex 未導入時は旧出力・終了規則を保つ。
- 巡回から全週を走査しない。週次は対象 thread ごとに一度読み D3 で再計測する。週末 E+65分から処理し、配送・追記・観測待ちは E+24時間まで open、期限でも不足があれば unknown。保管失敗・ロック競合は確定しない。対象の台帳行が変われば確定を見送る。初週 partial、丸1日遅延の cost_late、空週、再表示、停止中の集計を維持する。報告には提供元、rule=codex-astra-30m-v1、単位、予約・計測・未配送・不明の件数と理由、料金帯別 I/C/W/O 合計、連鎖数・週越し・節約 token、wake と saved、判定と停止・解除時刻を含める。比較不能時は金額を null とする。
- [測定時の固定価格 D4](../codex/design.md) の Astra Standard・30分書込シナリオに統一する。実モデル・請求額は断定しない。単位を B1b の 10⁻⁸ USD に合わせ、各要求の総入力 I が272,000以下なら通常・読取・書込・出力の重みを (800,40,1000,4000)、超なら全量 (1600,80,2000,6000) とする。起こしの全要求について (I−C−W)×通常 + C×読取 + W×書込 + O×出力 を予約週に整数加算。推論出力は重ねない。未配送確認済みだけ両額ゼロで除外する。
- P は直前の実利用の最終要求、Q は続く全起こしの全要求、U はその後の最初の実利用の初回要求。実利用は同じ会話・世代・thread の起こしでも compact でもない通常入力（自動も含む）。前後の週も追い、最初の U だけで閉じる。要求時刻は token_count の UTC 通知時刻。P 不明・帰属不明なら欠測。明確な圧縮・系列変更で切れた場合、隣接差が30分以上、Q または U の C=0、U−P が30分未満なら便益ゼロ。最後の Q から30分までに U がなく、未完了や未対応もなければゼロ。観測期間不足・期限内開始の未完了は待つ。失効後に連鎖を復活させない。
- それ以外は N=min(P の I、全 Q の各 C、U の C) とし、N×（U の通常単価−読取単価）を最後の起こしの予約週だけに加える。再書込の割増は含めない。翌週の起こしが先に確定すれば旧週の便益はゼロ、翌週は旧週の P と Q を含めて復元する。30分以上の自然ヒット、モデルや先頭の変更、実効保持の違いにより過大・過小になり得る。これは同じ先頭が続くという比較仮説。
- 例。P の I=10000、20分後 Q の (I,C,W,O)=(10000,9000,800,10)、40分後 U が8000読取（低料金帯）なら wake=1,360,000、saved=6,080,000。U が29分後なら saved=0。Q の20分後に同じ起こし、さらに20分後に U なら wake は倍、saved は同じ。起こし間に週界があれば各週1,360,000、便益は後週のみ。
- wake>saved または同社2暦週連続 unknown で当該社だけ停止。同額は手動判断、単発欠測・待ち・飛び週では停止しない。解除は --resume-cost YYYY-MM-DD に --cost-provider codex を追加（省略 claude、解除時のみ）。既存の最古停止との一致、ロック、設定確認を維持し、Codex の場合は send=false の代わりに codex_send=false の明示を要求。解除は対象会社のその週だけ。D4 の停止と独立に両方を検査する。

## D6 導入と検証

README、config.example.json、docs/evaluation.md で既定無効、週次ジョブと外部記録の稼働確認、台帳の保全、設定例、D4 の集計 SQL、解除・撤回を案内する。撤回は codex_send=false とし照会・週次を継続。旧版は全予約を Claude とみなすため混在台帳を旧版で開かない。実機設定や launchd は変更しない。

|要件・受け入れ条件|設計と観測箇所|
|---|---|
|R1/AC1、R2/AC2|D1〜2、設定再読込・合成時計・stage1 と fake CLI 引数|
|R3/AC3、R4/AC4|D2、二度の一覧・入力差し替えと台帳予約数|
|R5/AC5、R6/AC6|D3〜4、合成 journal・rollout、再起動後の台帳と解除コマンド|
|R7/AC7|D5、合成週次ジョブの JSON・終了値・次の予約|
|R8/AC8|D6、旧台帳と手引きの再現試験、既存回帰試験|
