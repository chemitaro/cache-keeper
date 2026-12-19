> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

---
種別: 設計書
ID: window
タイトル: Claude の起こし窓
最終更新: "2026-12-17"
依存: ["requirement.md"]
---

# Claude の起こし窓 — 設計

## 方針

現行の history が得る完了時刻を使う。更新と完了の新しい方では更新だけで窓が延びる。全会話の JSONL を毎巡読み通す方式は巡回を遅らせる。api-request-shape はリクエストごとにあるとは限らない。そこで完了で候補を絞り、送信候補の既存の prefix 読み取りに呼び出しの検査を相乗りさせる。

## 構成と責務

### D1 窓の選択

- turns の現世代・可視・root・完了済みという条件と並びを保つ。history の最新の (item_id, turn_completed_at) を固定する。正の有限な数値の時刻だけを使い、不正な先頭を古い行で補わない。未来の c は負の記録を残す。非有限値は欠測にして JSON に出さない。
- Chat.age は b のまま。tick で Claude は c、他は b を選び、窓判定用の Chat のコピー（age だけ置換）を decide と controls に渡す。worker 再取得も同じ値で判定。役割・warning を確定してからコピーし、未確定による work の消去も記録に反映する。単位は分、丸めず start <= 値 < end。設定値は既存の範囲。
- 更新値の既存検査（正の整数で現在以下）は全種必須。time_unknown、epoch_unknown、bot_inactive、not_done の既存優先順を保つ。Claude の done で c 欠測・負なら none/time_unknown、60以上は通常の上端以降の処理。safety は従来どおり safe(c) で ok / unsafe_c、worker 再取得不能なら worker_unknown が優先。更新無効時はコピーの age を欠測とし、always は無効な更新・世代・完了・受領を越えない。未確定による receipt_unknown と終了値2を維持する。
- miss は現行どおり同じ (session_id, epoch, updated_ms) の直近の decisions.reason が early で今回が上端以降のときの action。early と上端は採用時計で判断し、初見や再観測は cold。更新をまたいだ見逃しは D4 で別に測る。定期処理の同一会話の事前 flush を保つ。

### D2 Claude の裏付けと直前確認

1. effective=wake かつ safety=ok の Claude だけ、送信無効時も check_prefix 相当の検査を行う。legacy:claude: から始まる ID は従来の UUID・接尾辞・単一通常ファイル・主系列・cwd・読取中の変更検出を必須とする。不正な ID や読めない記録は prefix_unknown。空や非文字列も同じ。接頭辞のない従来の非空 ID は既存の prefix 検査対象外で記録と対応付けられないため、追加の安全条件として b も窓内のときだけ通す。ずれて b が窓外なら api_unknown。対応形式の失敗はこの例外に落とさない。
2. read_launch の1回の走査で従来の PrefixStart 用の値とは別に、同一 sessionId（大小無視）、isSidechain が true でない最後の api-request と最後の assistant をファイル順で保持する。後者は message.usage が非空の辞書であること。最新行が不正なら過去に戻らない。別会話や添付、形の記録で代用しない。欠落、最後の要求より後に応答がない、timestamp_ns で読めない、または 0 < 要求時刻 <= 応答時刻 <= 最新完了時刻 <= 現在 が成立しなければ api_unknown。比較は同じ単位に直し、要求から現在までが60分以上なら api_expired。これは時系列の整合確認であり、要求とターンの厳密な対応やサーバーの TTL を証明しない。
3. 指示・形による再描画時刻、設定・MCP・リンク検査は独立に保つ。要求や応答で再描画時刻を進めない。prefix_changed、prefix_unknown の既存結果を API 理由より優先。API の不備で設定検査を短絡しない。全保留は既存の prefix 保留と同様に action/effective=none、reason に理由、control 維持、result=observe、予約・枠消費なし、単独では終了値不変。読み取り例外を会話内に閉じる。
4. send は再取得した完全な一覧の一意性・種類・提供元・作業場所・世代・updatedAt・done と最新の組を照合し、不一致なら changed。D2 の読み取りと設定検査を再実行する。prefix 保留なら従来どおり send_ms と send_c は付けない。通過後の clock() で send_ms と send_c を記録し、safe 不成立は unsafe_c、採用窓外は expired。その後同じ send_ms で再読した API を検査し、初回と要求・応答の時刻組が変わっても api_unknown。直前の API 保留には送信時計を残す。いずれも予約前に止める。検査後の並行更新までは防げない。

### D3 予約

updatedAt は送信キーのまま。更新だけで別キーができるため、v1 に補助表 window_attempts(session_id TEXT, epoch TEXT, completed_ms NUMERIC) を追加し、全列 NOT NULL、3列で主キーとする。識別子は既存の会話・世代だけを使う。CLI の残り枠確認後、同一トランザクションでこのキーと従来の attempts キーの両方が未使用なら両方を予約し、確定後に一度だけ送る。どちらかが既存なら片方も追加せず duplicate。失敗・中断でも確定した予約は消さない。DB 異常時は送らず従来のエラー処理へ。settle、sends、連続回数の照合は従来キーのまま。

旧版の予約には起点の完了時刻がない。推測で補完せず、従来キーと未確定抑止を引き続き適用する。新版の追加保証は新版での予約から。切替・復旧時は送信停止と直近の試行の照合を行い、切替前の最後の試行から60分以上経過し未確定を解消するまで送信を再開しない。

### D4 記録と評価

stage1 の既存項目は型・有無の条件を維持し、updated_ms、b、decisions.age_min、in_window（有効な b が窓内）は更新基準を維持する。action、reason、effective、miss は実際の判定を示す。単発・常駐の全行に次を追加する。

| 項目 | 意味 |
|---|---|
| window_clock | Claude は completed、他は updated |
| window_ms | 採用元の時刻（ミリ秒）、欠測は null |
| window_in_range | 更新有効かつ採用経過が窓内の真偽。欠測は false。状態・送信可否とは独立 |

README と評価手引きの既存の b 集計は比較用に残す。両集計例に新版の実効窓の集計を追加する。新版の有効な done の行だけを (provider, session_id, epoch, window_clock, window_ms) でまとめ、at_ms と起点から設定窓の前・中・後を求める。前とその後の上端以降を観測した休みのうち、その間に窓内の観測がない数を分子とする。設定一定・時刻順の区間で比較し、旧行・欠測・不正行は別計数して補完せず、分母0は評価不能。窓内の保留は見逃しと分ける。途中で収集が欠けた区間は改善の証明に使わない。

## 検証の方法と要件との対応

| 要件 | 設計 | 観測 |
|---|---|---|
| R1 | D1、D2 | AC1・2 の時計、偽 CLI の worker-list と send 回数 |
| R2 | D1、D2 | AC3・4 の時刻・ファイル差替え、両ログ、予約なし |
| R3 | D3 | AC5 の再起動後の両予約、sends と CLI 履歴 |
| R4 | D1、D4 | AC6 の読み戻し、旧版混在の集計結果 |
