# Codex の確認が長引いても次の巡回を始める — 実装計画

## 順序・依存

進め方は sdd。既存の計測で待ち箇所を特定でき、同期を切る境界と合否をコードと合成試験で決められる。実機の性能推測を採否に使わない。仕様の合格コミット、記録の場所と SHA-256 を確認して着手する。[要件](requirement.md)と[設計](design.md)の送信安全・記録・排他が同時に成立して初めて常駐を切り替える。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|独立した確認で古くなった候補を送らない|R3・R4、AC3・AC4 の予約・送信境界|D3 の偽 CLI、別接続、時計、予約表| `python3 -B -m unittest test_codex_send test_keeper test_cost` |常駐用の確認・予約経路を直接試験し、有効時のみ1回送信、同期経路の回帰なし。常駐への接続は S2|なし|
|S2|確認中も他会話の巡回を続け、送信と記録を一度だけ完結する|R1〜R6・AC1〜AC6|D1〜D5 の常駐、排他、停止、台帳、両ログ、旧集計| `python3 -B -m unittest test_schedule test_codex_send test_keeper test_cost test_window_docs` |全観測点を通し、README と docs/evaluation.md で運用と調査を再現できる|なし|

## 検証

各段階で test_codex_send.py、test_schedule.py 等に仮のホーム、合成 DB と rollout、偽 CLI・時計による失敗例を先に置く。失敗理由を確認してから keeper.py を最小限変更し、表の関連試験を通して段階ごとにコミットする。移動・改名には semantic-refactoring を使う。実送信・実環境の変更はしない。既存検査を弱めず、専用側の試験では発行・解放・終了を明示的に同期する。手引きには遅着と欠測、共有予算、設定撤回、終了待ち、手動競合、旧版との切替を含める。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは基点 `17e493b7a6cfe8aaafe18ee7b3292d140061d517` から S2 までの全差分。
- `functional-correctness`、`requirements-closure` に `test-adequacy` を加える。独立した直前照合なしの送信、古い証拠の流用、並行時の二重予約・二重送信・二重記録がないこと、他会話の時刻と動作、日次・週次・自動停止、終了時の安全、計測の互換を確認する。
- `test_commands` は同一候補で次の順に実行し、双方の終了値0を求める。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 17e493b7a6cfe8aaafe18ee7b3292d140061d517 HEAD`
- `record_paths` は `docs/specs/codex-offpath/report.md` のみ。最終合格まで `.workbench/review-records/codex-offpath/report.md` に蓄積し、合格後に記録だけをコミットする。
- `second_opinion` は `none`。standard で通常の追加担当は置かない。`merge` は `owner`。

## モデルと推論

2026-12-19 の依頼指定。並行処理と送信の境界を一つの実装担当が通して検証する。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1、S2 を順に担当する。Phase C は codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様レビューが anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常の追加担当と途中のコードレビューはなし。
- 全レビューの各回で google Gemini 4 Neon（gemini-web、推論レベル指定なし）を常設枠で並行実行する。取得自体は合格条件に含めない。合否担当の P0・P1 は解消し、常設枠の P0・P1 は修正または証拠で反論する。

## 復旧と引き継ぎ

不具合時は新規送信を無効にし、常駐の終了と未確定予約を確認して旧版に戻す。台帳・ログは巻き戻さず、見送りや不明を再送しない。旧版では再び巡回が遅れ得る。仕様の矛盾は統括へ返す。各引き継ぎで合格コミットと記録の場所・SHA-256 を照合し、各段階のコミット、試験結果、残る制約を渡す。
