> 2026-12-18 に導入した予熱は、候補のない巡回でも全件読み取りが発生し、巡回時間が延びたため撤回しました。以下は導入時の記録です。

## レビュー記録

### 2026-12-18 仕様レビュー

- standard の第1回で合格。合格コミットは `152fdc287e95a0b83b0c883d19c309d1971c4ebd`。対象は `docs/specs/codex-owner/` の要件・設計・実装計画。
- 合否担当は anthropic Claude Opus 5.5 / high。`review-run run --kind spec` と再検証はいずれも終了0。P0、P1、P2、P3 は各0件。結果は `.workbench/spec-review/codex-owner/round-1.json`、検証は同所の `round-1.check.json`。
- 追加担当の google Gemini 4 Neon は専用ブラウザで背景タブを準備できず未取得（`doctor --kind task` で `BROWSER_UNAVAILABLE`、未送信）。予約は取り消し、未回収のコピーなし。
- 古い行の変更で別の持ち主が増える反例から、全件照会を維持して本照会のない対象巡回だけ末尾に予熱する案を採用した。予熱の結果は使わず、台帳の移行は不要。審査では実機の値を設計上の前提として扱った。実装、合成試験、運用時の短縮効果の確認は未実施。

## 2026-12-18 Phase B S1 実装

- Codex GPT-6.3 Astra / medium。開始時は仕様合格コミット `152fdc287e95a0b83b0c883d19c309d1971c4ebd`、clean。記録の SHA-256 は `43bcc9bfee53b9d564db671f72333ad9918220fd836e46522d98a905b7dea81b` と照合済み。要件・設計・計画の差分なし。
- `git-autocommit` で `704ca8f6ecdbc0bf0f037af03456fd2a251c2196` を作成。変更は keeper.py、test_codex_send.py、test_schedule.py、README.md、docs/evaluation.md。仕様変更不要。
- 常駐で送信設定が有効かつ本照会未試行の巡回だけ、判断を確定後に読み取り専用接続で同じ SQL を読み切る。照会結果を保存せず、各検証で全件を再取得する。予熱の失敗だけを隔離し、独立区間に失敗も数える。手動・週次の送信判定、台帳の版1と構造は変更なし。

### 合成試験

- 開始時の全試験329件成功、基点からの差分検査成功。仮のホーム・合成 DB と rollout・偽 CLI・偽時計を使用。実機 DB や実サービスには接続していない。
- `python3 -B -m unittest test_codex_send.Patrol` で変更前から予約直前に別接続で再表示した持ち主を検知し、予約・送信0件。個別に同クラスの `test_warmup_scope`（SQL 0回）、`test_warmup_after_flush`（書き出し0件）、`test_warmup_cursor_and_failures`（SQL 例外の漏出、次に区間キー欠落）を Red から Green にした。
- 従来 SQL と反例表の集合、同一番号の再利用と DB 再作成、複数候補、予約直前と配信確認の本照会失敗、期限前 pending・期限後 unknown を確認。予熱の実行・反復・終了の障害別に空処理の対照と台帳全体、判断、CLI、診断、終了値が一致。書き出し失敗は伝播。計時故障、11・23・24区間混在、終了値2、自動停止、偽の301秒で overrun 1回も確認。
- `python3 -B -m unittest test_schedule test_codex_send test_keeper test_cost` は209件成功。コミット後の `python3 -B -m unittest discover -s . -p 'test_*.py'` は339件、終了0。`git diff --check b7413dd7524159c3d506836c2d703581c817858d HEAD` は終了0、`git status --short` は空。

### 追加費用と復旧

`PYTHONPATH=. python3 -B .workbench/implement/codex-owner/bench.py` を実装前後で実行。Python 3.12.6、SQLite 3.46.0。合成 journal_items 50,000行、hidden=0 の部分索引 (session_id, epoch, kind, ordinal)、会話0件の常駐12巡回。両引数の EXPLAIN QUERY PLAN はともに `SCAN journal_items USING INDEX journal_items_kind`。本照会は前後とも0回。予熱は0→12回。巡回と試験側の終了行読み出しを含む合計経過時間は0.0208→0.7494秒、プロセス CPU は0.0195→0.7374秒、終了行は改行込みで1,620→1,688バイト（+68）。単発の合成比較であり、実機の短縮幅は未確認。

導入後は同期間で各段階の照会数・最大時間の分布、予熱の合計と最大、巡回時間、CPU、overrun を比較する。冷却や競合でロック保持と WAL 滞留が延び、予定を飛ばし得る。費用に見合わない場合は S1 を取り消す。台帳移行・過去行の修正・再送は不要。未解決の仕様指摘なし。最終品質ゲート、公開、実機確認は未実施。

## 2026-12-18 Phase C 最終品質ゲート

合格コミットは `b83efb22100f096062b51aacc7ddf771404971cf`。standard。仕様3点は仕様合格時から変更なし。証跡は `.workbench/final-quality-gate/codex-owner/` 配下。

- 第1回（704ca8f）は審査・規定試験とも終了0。追加の Python 3.15.2 で test_warmup_cursor_and_failures の巡回冒頭に gc.collect() を挟むと、未解放の SQLite 接続の ResourceWarning が stderr に混じり対照比較が失敗したため、合格を保留した。
- 試験の照合用接続を明示的に閉じ、診断捕捉中だけ未解放 DB の ResourceWarning を除外。同じ再現手順で成功し、stderr の空文字比較は維持した。本体の変更なし。他の試験で発生する既存の接続警告の解消は対象外。
- 第2回は同じ担当で全差分を再審査。両回とも anthropic Claude Opus 5.5 / medium、api_credit。4観点の確認完了、P0・P1・P2・P3 は各0件。外部原因分析なし。
- 両回とも Gemini 4 Neon は未取得。専用窓に背景タブを準備できず doctor --kind task が BROWSER_UNAVAILABLE（終了3）。未送信で予約を取り消し、queue gate は cancelled。プレビュー作成前で snapshot gc は no_series（20）、snapshot list は空。
- 各回の attempts/01/ と attempts/02/ に review.json、review.meta.json、review.check.json、review.validate.json、gemini.md、tests/manifest.json、tests/manifest.check.json、tests/py315.log を保存。審査・試験の検証は各回とも終了0。
- `python3 -B -m unittest discover -s . -p 'test_*.py'` は Python 3.12.6 で終了0。追加の Python 3.15.2 でも全試験終了0。
- `git diff --check b7413dd7524159c3d506836c2d703581c817858d HEAD` は終了0。

実送信・実機での効果測定は行っていない。マージ後、統括が遅い照会の頻度と予熱の負担を比較する。

## 2026-12-18 予熱の撤回

候補のない巡回でも全件を読み取る負担が大きかったため、巡回末尾の予熱と専用の計測を撤回した。本体と全試験、README、評価手順は b7413dd と一致する。上記の予熱仕様は履歴として残す。

- 最終品質ゲート（light）は 56144d1ba264fec2dc28be60ce2242363ed72a63 で合格。Claude Opus 5.5 / low は全3観点を確認し、P0〜P3 は各0件。
- Python 3.12.6 と 3.15.2 で各329件成功。差分の空白検査も成功。
- Gemini 4 Neon は本人確認が必要で未送信。実送信や実機での効果測定は行っていない。マージ後に統括が巡回時間を確認する。
