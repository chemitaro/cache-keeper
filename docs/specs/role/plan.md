# 役割と本人入力の検査計画

## 基点と方式

作成時の親は週次費用を含む 87369fd3652d6dc7cbcc5cbac551937b098295d3。関門の暫定基点は B1 の先頭 0ea4d50dfdeabc8c6eac138dacabb7875b16b55a。main への載せ替え後は実際の基点へ更新して再固定し、週次費用の変更を今回の差分に含めない。方式は sdd。既存の一覧、委任、本人入力時刻を読み直すだけで、未提供の原子的な受付は前提にしない。

## 実装step

仮 HOME、偽 CLI、合成 SQLite と時計を使う。各段階で失敗を確認してから実装し、成功、整理、コミットまで行う。

|段階|振る舞い|条件|観測点|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|---|
|S1|役割不明を上書きさせない|AC1、AC2 初回|D1 の判断と両記録|K、P|既知の優先順と不明の保留が一致|なし|
|S2|予約前に役割と停止を再確認する|AC2、AC4|D2、D4 の CLI、台帳差分、終了値|K、P、S、C|変化時に保留し、維持対象は一度だけ送れる|なし|
|S3|本人入力の直後を避け、運用者が保留を識別できる|AC3、AC4、全体結合|D3、D4 の両記録、予約、手引き|K、P、S、C、W|時刻境界と結合試験に合格し手順と記録が一致|なし|

K、P、S、C、W は順に `python3 -B -m unittest test_keeper`、`python3 -B -m unittest test_prefix_change`、`python3 -B -m unittest test_schedule`、`python3 -B -m unittest test_cost`、`python3 -B -m unittest test_window_docs`。

- S1 は終了2種と Home・親・always の単独と重複、圧縮済み、除外、pulse、open・別室・元統括・通常の180分前後と丁度を確認する。既存の親優先の期待を残す。配下0・1・複数・他社・exited・不明混在、委任なし・不明・再委任、26回再取得失敗を含める。
- S2 は初回後に委任完了・配下離脱・停止・閉鎖・所属消失・pulse 開始・非 done・世代変更を個別に注入する。例外存続、一覧の欠落・打ち切り・ページ送り、CLI 枠切れ、費用時計の再試行、送信無効、他社、先頭変更、未確定、日次24、週次停止を確認する。追加読取を偽 CLI に反映し旧検査の回数・順序の意図を保つ。
- S3 は host と device、0・59999・60000・60001 ms、未来・欠落・不正型・不正 JSON・読取失敗・逆行、複数行の順序逆転、別世代・別会話、自動入力、未完了・非表示・非 root、初回後の入力と always を試す。各保留で予約・週加算なし、後続10件の枠維持、正常時の単発送信と --now 不使用、機微情報の非出力を確かめる。README と評価手引きの理由一覧・集計例を合成記録で照合する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは上記更新済み基点から S3 完了候補までの全差分を対象に3文書を固定する。functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。仕様・最終の両審査で割り込み、費用、送信対象の拡大がないこと、例外の優先順、再確認後の競合を点検する。
- test_commands は順に `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 0ea4d50dfdeabc8c6eac138dacabb7875b16b55a HEAD`。載せ替え時に後者の基点も更新し同一候補で両方 exit 0 を要する。
- record_paths は `docs/specs/role/report.md` のみ。最終合格まで `.workbench/review-records/role/report.md` に蓄積し、仕様合格コミット、記録のパスと SHA-256 を引き継ぐ。最終合格後に記録だけをコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1〜S3 と結合検証を担当する。既存の Python と SQLite の境界で合成試験が可能。Phase C 担当も同じ選択。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当、通常追加ともになし。
- 毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通キューで並行実行する。取得は合格条件にせず、取得した P0/P1 は修正または証拠で反論し、未取得理由を記録する。

## 戻し方と引継ぎ

D4 に従い送信を停止し、台帳を残す。保留理由、競合の限界と要件の後続項目を引き継ぐ。実機への適用は含めない。
