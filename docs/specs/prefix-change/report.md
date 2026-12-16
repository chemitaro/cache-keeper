# キャッシュ先頭の変更検査の実施記録

S1〜S4 は旧仕様での経過。現行の判定は S5・S6 と最終品質ゲートを参照。

## レビュー記録

- 2026-12-16　仕様候補 8a7f7c5577d93bab7db135794e65591057c0ffb8。合否担当の起動失敗で未審査。Opus 5.5 / high は review-run exit 20（API circuit_open、隔離環境で subscription cli_failed）。Gemini 4 Neon は並行登録後、送信前に予約取消。記録は .workbench/spec-review/prefix-change/failed-runs/20261216T075735Z-8920a3a192d2.json。
- 2026-12-16　standard 仕様レビュー第1回合格。対象 8a7f7c5577d93bab7db135794e65591057c0ffb8、phase_a_base 615eb6998855e8ea39aeb064038cf87e38fead81。要件・設計・計画の3点を固定。合否 Opus 5.5 / high の .workbench/spec-review/prefix-change/round-1.json は exit 0、再検証 pass、P0=0、P1=0、P2=1、P3=0。P2 は MCP 設定があると ~/.claude.json の無関係な更新でも抑止し得る点。仕様変更なしで引き継ぐ。
- 常設追加 Gemini 4 Neon は同一コミットで並行登録し、入力確認・承認後に gemini: queue_timeout（1800秒、run exit 20、queue gate 確定、再送なし）。追加結果は未取得。合否担当の全範囲の検証済み結果で判定した。仕様上の判断待ちはなし。実装・試験・運用再開は行っていない。
- 2026-12-16　統括の指示で同じ系列・同じ 8a7f7c5577d93bab7db135794e65591057c0ffb8 に Gemini 4 Neon の追加審査を1回再試行。共通キューの混雑で送信前に再び gemini: queue_timeout（1800秒、run exit 20、queue gate は done）。.workbench/spec-review/prefix-change/gemini/state.json は回答0件、保留なし。追加審査結果は未取得。合否担当の round-1.json を再検証し pass（P0/P1 なし、P2 1件、P3 なし）を確認。仕様変更・再審査なし。

### 2026-12-16 仕様変更の新系列

- standard 第1回合格。対象 91c758f95ea927dfad6585407ee9484d1e1d9d1e。合否 Opus 5.5 / high の .workbench/spec-review/prefix-redraw/round-1.json は exit 0、再検証 pass、P0=0、P1=0、P2=0、P3=1。対象ディレクトリのリンク時刻を調べる範囲の明記不足を引き継ぐ。
- 追加 Gemini 4 Neon は並行登録し、共通キューの混雑で送信前に gemini: queue_timeout（1800秒、追加結果なし、保留なし、再送なし）。合否担当の検証済み結果で判定した。
- 設定と MCP に対象を絞り、最後の instructions と api-request-shape の時刻から新しい方を採用する。実機2例の送信前記録を読み取り専用で照合し、候補維持と抑止に分かれた。S1〜S4 は旧仕様の実績で担当変更なし。仕様変更は統括が起動した GPT-6.3 Astra / high。S5 を codex GPT-6.3 Astra / medium、S6 を claude Opus 5.5 / medium に追加割当。実装・統括による観測・新しい最終品質ゲートは未実施。

## 実装記録

仮 HOME と合成データで検証。P は python3 -B -m unittest test_prefix_change、T は python3 -B -m unittest discover -s . -p 'test_*.py'、D は git diff --check 615eb6998855e8ea39aeb064038cf87e38fead81 HEAD。開始 8a7f7c5 で T 40件と D が成功。各ステップで git diff --check、git diff --cached --check と差分確認後 git-autocommit を使用。
- S1 a8af9a7　P で関数未定義、重複・旧形式、再起動・差し替えの失敗を順に確認後、6件成功。既存 turns の先頭から初回または最後の明示起動を特定。未対応形式は対象外、対応形式の欠損は保留。
- S2 4731d3c　P で走査未実装、リンク先更新・障害、MCP 不正の見逃しを確認後、12件成功。対象表の各ファイルを基準の前後1 ns と同値で比較。MCP のキーには記録した cwd の表記を保持。変更と障害が重なると変更を優先。
- S3 da34281　P で旧版の wake/recent、直前更新後の送信、引数未認識、非標準 JSON の受理を確認後、23件成功。T は既存40件と追加23件の計63件成功、D と ruff check --no-cache keeper.py test_prefix_change.py も成功。既存試験・仕様は変更なし。
- S4 001d367　README に検査の対象と基準の求め方、--claude-dir・--claude-json の既定と上書き例、always・送信直前との順序、prefix_changed・prefix_unknown の記録、旧形式を含む検出の限界、保留時の点検手順を追記。docs/evaluation.md の reason・control・send_ms の説明、集計（制御の抑止と分けて数える）、停止条件を更新。H（--help と実装の照合）、T 63件成功、git diff --check 成功。合成の1行で集計例の実行を確認。追加差分に私的パス・メール・#数字なし。実際の送信、登録・停止は行っていない。

## 旧版との差分

従来は起動後に設定が変わっても起こし候補に残った。今回は Claude の安全な起こし候補に限り、観測時と送信予約直前に検査する。起動後かつ turn 完了前の更新も prefix_changed、対応形式の記録欠損や探索障害は prefix_unknown として両記録に none / observe を残す。always でも送らず、予約や枠消費はない。再一覧で turn や作業場所が変われば changed で止める。明示的な再起動後はそれ以前の更新だけでは止めない。--claude-dir と --claude-json で参照先を個別に指定できる。従来形式・他プロバイダーの判断、未確定照会、台帳 v1 と JSONL 項目は維持した。

実装上の判断待ちはなし。仕様の既知の限界として、MCP 設定がある場合は無関係な編集でも抑止し得る。時刻を保った置換、旧形式、最後の確認後の更新は検出を保証しない。実機での送信可否は未判定。最終品質ゲート以降は後続担当。

## 仕様変更後の実装記録

- S5 8d90e52（仕様合格 91c758f）。仮 HOME と合成データで P を実行し、test_redraw_after_settings_before_skill_update が wake / recent の期待に対して none / prefix_changed になることを確認。旧仕様を固定した試験を改訂し、最終行の不正や除外対象の更新による誤判定も再現した。最後の instructions と api-request-shape の各時刻を検証し、新しい方を基準に、作業場所は最後の instructions から取得。設定と MCP だけを調べる。走査中の親消失は python3 -B -m unittest test_prefix_change.Changes.test_settings_parent_disappears_during_scan で None を再現し、再確認を追加して prefix_unknown で成功。
- P 26件、T 66件、ruff check --no-cache keeper.py test_prefix_change.py、git diff --check、git diff --cached --check、D が成功。設計の2例、前後1 ns と同値、再一覧時の更新、両記録・予約・偽送信回数を確認。test_keeper.py と仕様は変更なし。S5 の判断待ちはなし。片方だけの追記で基準が進む場合の見逃しと MCP 設定がある場合の過剰抑止は設計上の限界。S6、実機観測、最終品質ゲートは後続担当。
- S6 37e05a6（仕様合格 91c758f、開始 8d90e52）。旧説明と S5 の相違を洗い出した：基準が最後の session_start（なければ最初の指示）、対象に CLAUDE.md・AGENTS.md・スキル・自動メモリー、保留条件に自動メモリーの消失、点検手順の「起動の印」、--claude-dir の用途、評価手引きの「最後の起動」。README の先頭の変更の節を、最後の instructions と api-request-shape の新しい方を基準、作業場所は最後の instructions の cwd、対象は設定2種・作業場所の設定と .mcp.json・MCP 設定のある --claude-json に改め、除外対象、設計の2例に当たる説明、保留条件、送信直前の再検査、過剰抑止と見逃しの限界、点検手順を keeper.py と照合して更新。docs/evaluation.md の reason の説明と保留の集計に過剰抑止と見逃しの確かめ方を追記。H、T 66件、D、追加差分の私的パス・メール・#数字の grep が成功。仕様・keeper.py・試験は変更なし。S6 の判断待ちはなし。統括による実機観測と最終品質ゲートは後続担当。

### 2026-12-16 仕様変更の追加審査の再試行

統括の指示で、同じ系列の 91c758f95ea927dfad6585407ee9484d1e1d9d1e を対象に Gemini 4 Neon（google、gemini-web、neon、推論指定なし）を1回だけ再試行した。3文書の写しと対象コミットの一致を確認し承認したが、共通キューの混雑で送信前に1800秒の期限に達した（gemini: queue_timeout、run exit 20、queue gate exit 0、phase=done）。.workbench/spec-review/prefix-redraw/gemini/state.json は回答0件、保留なし。回答ファイルはなく P0/P1 は評価できない。再送せず、先の合否担当の結果を維持した。並行作業後の HEAD は審査対象に含めていない。

## 最終品質ゲート

対象は 615eb6998855e8ea39aeb064038cf87e38fead81 から 37e05a691999456b74cba65f8dd3160ae664d1ff までの全差分。変更後の仕様 91c758f で新しいキャンペーンを開始し、第1回で合格した。

- Opus 5.5 / medium が機能、要件の充足、試験の妥当性を全範囲で確認。検証終了値 0、P0〜P3 は各0件。
- T（66件）と D はともに終了値 0。試験記録の検証も終了値 0。
- Gemini 4 Neon は初回と再試行の両方で共有キューの混雑により送信前に1800秒で期限切れ（gemini: queue_timeout、run exit 20）。回答0件、保留なし。追加審査は未取得。

### 統括の実機観測

統括が 8d90e52 の keeper.py を送信無効・空の state-dir で1回実行し、終了値は 0。試行0件、送信0件。prefix_changed は stage1.jsonl と decisions の両方で0件、prefix_unknown も0件。送信対象の範囲に入った Claude の会話は1件（role=home、wake）。37e05a6 までの変更は文書のみで、判定処理は同一。実送信は未検証。
