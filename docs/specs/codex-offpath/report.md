## レビュー記録

### 2026-12-19 仕様レビュー第1回

- standard。要件・設計・計画の合格コミットは `86af98a781b906a61c66e30d7d1aae14081ed066`。
- 合否担当 anthropic Claude Opus 5.5 / high が合格。P0 0件、P1 0件、P2 3件、P3 0件。結果は `.workbench/spec-review/codex-offpath/round-1.json`、検証は同じ場所の `round-1.check.json`。判定対象と作業ツリーの一致を確認した。
- 常設の google Gemini 4 Neon は専用ブラウザの背景タブを準備できず未取得（BROWSER_UNAVAILABLE）。送信前に予約を取り消した。

gemini: unavailable wait_id=cb0ecd09-3935-4772-97f8-871add5c00e5 cancelled=yes

P2 は以下の3件を未修正で引き継ぐ。

1. 予約確定後に直前確認で見送ると unknown が残り、同一世代の保留が続くほか、連続失敗による自動停止に数えられ得る。
2. 専用側が判断を保存する前に次巡回が古い early を参照すると、cold を miss と記録し得る。
3. 既存の評価手順では新しい保留理由が held に含まれず、窓内通過に数えられ得る。

仕様のみを審査した。実装、合成試験による動作確認、最終品質ゲートは後続工程で行う。

### 2026-12-19 仕様レビュー第2回

- 追加依頼により第1回の P2 3件を要件・設計・計画と試験計画に反映した。改訂後の合格コミットは `81131b975d925baccb83e7d65bc3f662320e00ea`。担当、モデル、推論レベルとステップの割り当ては変更なし。
- 合否担当 anthropic Claude Opus 5.5 / high が `--resume` で再審査し、3件とも仕様上解消と判定。P0 0件、P1 0件、P2 0件、P3 0件。結果は `.workbench/spec-review/codex-offpath/round-2.json`、検証は同じ場所の `round-2.check.json`。対象コミットと作業ツリーの一致を確認した。
- R7・D6 で確実な未送信を not_sent と undelivered に同時確定する。予約枠は維持し、受付不明の保留、停止の連続数、週次の不明に含めない。R8・D7 で仮行により判断の観測順を保ち、R9・D8 で新しい4理由を評価時の保留に加える。実装と合成試験は後続工程で行う。
- 常設の google Gemini 4 Neon は専用ブラウザの背景タブを準備できず未取得（BROWSER_UNAVAILABLE）。送信前に予約を取り消した。

gemini: unavailable wait_id=ccc599d1-723b-482e-a457-b7d05881d8a1 cancelled=yes

## 実装記録

2026-12-19 Phase B、指定の Codex GPT-6.3 Astra / medium。開始時に合格コミット・仕様差分なし・記録の SHA-256 を照合。mac-resources --task test は ok。計画の test_commands は開始時329件成功、差分検査成功。

### S1

- `f755d9877baafac5eaf71e62fa03f25f0a48b11a`。keeper.py と test_codex_send.py。独立した直前照合と予約境界、確実な未送信と週次分類を追加。
- `python3 -B -m unittest test_codex_send.OffpathSend` で経路未実装、別接続の更新後にも送信、予約後の中止が unknown、週次の不明1件、一時的な時計逆行後の予約を順次再現。実装後に解消。CLI 呼出後の例外と片側更新失敗は unknown を維持。
- `python3 -B -m unittest test_codex_send test_keeper test_cost` は170件成功。`git diff --check`、ステージ差分検査成功。常駐への接続は S2。

### S2

- `a8fa5b9d67a9fdd58ab2a6fd4ac8845c2381a2cf`。keeper.py、test_codex_send.py、test_keeper.py、test_window_docs.py、README.md、docs/evaluation.md。常駐だけ専用スレッドへ発行し、手動・解除と排他、仮行からの条件付き確定、予算引継ぎと後続巡回での計測回収を実装。
- `python3 -B -m unittest test_codex_send.OffpathDaemon` と個別試験で、主側での持ち主照会、配信の競合検査未実装、発行失敗の例外、送信中例外で予約済みを中止に誤分類、待機中の失敗通知遅れ、一覧取得中の失効が保留に分類されない状態を順次確認し、修正後に成功。候補・直前・送信後・未決着の各段階を Event で止め、後続2巡と他会話の送信を確認。実際の schedule でも偽時計で skip なし。停止・再起動はシグナルハンドラ呼び出しと永続状態の再読で検証。
- `python3 -B -m unittest test_window_docs.EvaluationScripts.test_delayed_codex_holds` で4理由×2スクリプトの保留漏れを再現し、修正後に成功。`python3 -B -m unittest test_schedule test_codex_send test_keeper test_cost test_window_docs` は状態ファイル一覧に新しい鍵を反映後、最終255件成功。
- 初回の全370件で test_prefix_change の状態ファイル一覧だけが codex.lock 未反映で失敗。追加コミット `fa756789ed0c3e98a43bc0052b15dfff9cad9e29` で test_prefix_change.py の完全一致の期待値を更新。`python3 -B -m unittest test_prefix_change.Command.test_prefix_recheck_config_and_private_outputs` 成功。
- 最終 HEAD で `python3 -B -m unittest discover -s . -p 'test_*.py'` は370件成功、`git diff --check 17e493b7a6cfe8aaafe18ee7b3292d140061d517 HEAD` は終了値0、`git status --short` は空。仕様変更なし。合成環境だけで実施し、実機の遅延頻度や終了待ち時間は未計測。最終品質ゲート・push・PR は後続担当。

## 2026-12-19 最終品質ゲート

- standard の第1回で合格。対象は `fa756789ed0c3e98a43bc0052b15dfff9cad9e29`。仕様合格時から要件・設計・計画に変更なし。
- anthropic Claude Opus 5.5 / medium（subscription）が機能、要件充足、試験、セキュリティの全4観点を確認。P0・P1・P2・P3 は各0件。再審査なし。
- Gemini 4 Neon は変更前の入力検査で拒否され、送信前に予約を取り消した。追加審査の結果は未取得。
- 合成データと偽 CLI で検証。実機での巡回時間と見送りの頻度はマージ後に確認する。

- `python3 -B -m unittest discover -s . -p 'test_*.py'` は終了値0。
- `git diff --check 17e493b7a6cfe8aaafe18ee7b3292d140061d517 HEAD` は終了値0。
