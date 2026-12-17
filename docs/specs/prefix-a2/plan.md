# Claude の設定変更による保留を絞る（A2）— 実装計画

## 順序・依存

standard。基点 4a47d6163a1b4c7c081fef3b115f97e401657fd9。S1 → S2 → S3 を同じ担当で進める。各段階で合成データの失敗を先に確認し、最小の実装で通し、関連回帰を含めて記録・コミットする。実設定、実会話、実配送を使わない。

## 実装step

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|設定の同内容の再保存で保留を増やさない|AC1、AC4、AC5 の設定切替|D1、PrefixFixture と常駐の連続実行|下記 P|4位置の比較・初見・失敗・無効時の旧判定が通る|いいえ|
|S2|変更後の十分な再読だけで今回の設定保留を解く|AC2、AC3、AC4|D2・D3、tick と送信直前の fake CLI|P、K|合成4件と否定例、独立した保留、二重送信防止が通る|いいえ|
|S3|利用者が変更点と戻し方を確認し、旧形式のまま運用できる|AC5、AC4 の回帰|設定例、README、CLI、合成台帳・ログ|P、K、W と文書照合|既定と切替が一致し、追加記録と経路変更がない|いいえ|

- P は `python3 -B -m unittest test_prefix_change`、K は `python3 -B -m unittest test_keeper`、W は `python3 -B -m unittest test_schedule test_window_docs`。
- S1 では空ファイルを正常な設定として使う既存 fixture を有効な JSON に変更し、空・壊れた JSON、重複、非有限数、読取中の置換は別途保留を検証する。空白・キー順、表示の真偽値と型違い、未知キー、同時刻の差、削除、再保存で未解消の差を隠さないこと、リンク、再起動・追い出し・epoch 分離も確認する。
- S2 では read=90/89、write=9、input=1、全0、正の read だけ、欠落・負・bool、要求開始が変更の前・同時・1ns後、完了逆転、60分境界、別会話、副系列、重複・未完を試す。観測成功後に応答追加と次の弱い要求を巡回なしで追記する。MCP 変更と別の検査失敗の併発、直前の設定変更・usage 差、always、送信無効、後続の枠、再実行を確認する。
- S3 では config.example.json に既定値を示し、README の判断順、先頭検査・対象表・例・保留の調査、API 確認、設定、記録と限界を更新する。初見と既知、閾値、旧判定への復帰、窓と再読の独立性を明示する。既存の送信無効の例を維持する。合成 UUID・設定値・パスの追加保存がないことを確認する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは上記基点から S3 完了候補までの全差分を新規キャンペーンで扱う。現行の実行規則で requirement.md、design.md、plan.md の3点を固定し、過去の審査資料や記録を入力に混ぜない。
- functional-correctness、requirements-closure に test-adequacy、security-baseline を追加。比較履歴の寿命、再読の否定、既存の保留・配送・記録の互換性を確認する。
- test_commands は同じ候補で順に `python3 -B -m unittest discover -s . -p 'test_*.py'`（結合を含む全件）、`git diff --check 4a47d6163a1b4c7c081fef3b115f97e401657fd9 HEAD`。両方 exit 0 を要する。
- record_paths は `docs/specs/prefix-a2/report.md` のみ。合格まで `.workbench/review-records/prefix-a2/report.md` に蓄積し、引継ぎで絶対パス・SHA-256・仕様合格コミットを照合する。最終合格後に一度だけ記録コミットする。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-17 の依頼と方針 §2 の standard に従う。

- 仕様作成は統括が起動した codex GPT-6.3 Astra / high。実装しない。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1、S2、S3 を担当。合成試験で検証できる Python の一連の変更。Phase C 担当も同じ選択。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常追加は両方なし。途中の担当なし。
- 常設の追加は毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）。共通 FIFO で並行実行し、取得した P0/P1 は修正または証拠で反論する。取得自体は合格条件にせず、未取得理由を実行規則に従って記録する。

## rollback と引継ぎ

prefix_recheck を false にして次巡から旧検査へ戻せる。送信を止める場合は既存の send=false を使う。旧版に戻す前に追加キーを外す。DB 移行はない。各段階の結果と残る限界を引き継ぐ。実運用でのヒット率と後続の保護は別途確認する。
