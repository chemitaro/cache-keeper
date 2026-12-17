# Antigravity の手動測定の実装計画

## 基点と方式

基点は D1 の先頭 `be4152db739a9c03e7dda43e40c29f3e3c71596f`。main への載せ替え時に統括がこの基点と下の diff 検査を更新する。方式は sdd。要件確定前に送信禁止と usage 欠測時の扱い、設計選択前に実機の型・列・種類別件数、計画前に完了間隔の成立と公式単価を確認した。既存記録の非変更調査で足り、試作や送信実験は不要。

## 実装step

S1 から順に、仮 HOME、合成時刻・架空キー・合成 SQLite、偽 CLI だけを使う。T は `python3 -B -m unittest test_measure_agy`。各段階で失敗を確認し、最小実装、成功、整理、コミットを記録する。

|段階|振る舞い|条件|観測点|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|---|
|S1|全役割の対象 turn だけを一度選ぶ|AC1、5|設計 A の照合と SQL 許可列|T|重複・除外・副ファイル不変が一致|なし|
|S2|未知行を越えて完了間隔を集計する|AC2、3|設計 B の分布と除外数|T|合成例・全境界・欠測からの再開が一致|なし|
|S3|実測範囲を手動で確認し、費用例と区別できる|AC1〜6|設計 C、D の CLI、既存巡回、README.md、docs/evaluation.md|T と関門の全件試験|下記の結合試験と手順・算例の照合が完了|なし|

- S1 は全役割、他社、terminal 相当の DB のみの会話、別世代、混在提供元、不正キー、反復、非表示・子、未対応、末尾未完、WAL のみの追加、本体変化を検証する。SQLite authorizer 等で本文・許可外列の参照を拒む。
- S2 は時刻が整数と REAL の両方、欠落・小数・非数値・範囲外、同時刻・逆転、ordinal の重複・飛び・不正、空・単一 turn・複数世代、各正の下端±1ms と一致を含む。2 turn 間に既知9種・未知複数・NULL を挟み、無視件数だけが増え1組を保つこと、未知の stage1 タグも対応を壊さないこと、壊れた turn では切れることを確かめる。
- S3 は正常、再実行、空、引数、欠損、破損、権限エラーで終了値・両出力・null と0を照合し、通信、子プロセス、Antigravity のファイル取得、入力・副ファイル・設定・台帳変更を検出して失敗させる。手引きにコマンド、結果の読み方、公式出典と日付、算例、限界、復旧・停止、既存停止条件を残し、合成記録で手順と計算を再現する。
- 既存の単発・常駐で send、owner_log_ready、always を有効にした窓内と観測のみ、verified への不正追加の拒否、他社混在、再確認で Claude から対象への変更、既存の未確定照会を試す。偽 CLI の呼出し、判断行、attempts、window_attempts、sends、cost_weeks で対象の新規予約・送信・圧縮ゼロと他社の従来動作を確認する。実機の運用は変更しない。

## 関門

- 途中コードレビューなし。最終品質ゲートは基点から S3 完了候補までの全差分。要件・設計・計画を固定し、functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。両審査で非送信、agy・アプリの非起動、本文非取得・非保存、未知行の扱い、寿命の判定限界、価格・費用の数え方と公式出典を確認する。
- test_commands は `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check be4152db739a9c03e7dda43e40c29f3e3c71596f HEAD`。同一候補で両方の終了値0を要する。
- record_paths は `docs/specs/agy/report.md` のみ。最終合格まで `.workbench/review-records/agy/report.md` に蓄積し、仕様合格コミット、記録のパスと SHA-256 を引き継ぐ。最終合格後に記録だけコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1〜S3 と結合確認を一貫して担当する。標準ライブラリと合成記録で完結するため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当・通常追加なし。
- 常設の google Gemini 4 Neon（gemini-web、neon、推論指定なし）を毎回共通キューで並行する。合格条件には含めず、得られた P0/P1 は修正または根拠を示して反論する。未取得なら理由を残す。

## 後続への引き継ぎ

- 測定不調時は使用を止める。今回の分布と欠測理由を報告し、送信無効を維持する。安全な API 別計測、課金と実効保持の確認、自然ヒットとの差を含む便益の数値報告と有効化判断が先に必要。
- 後続の送信設計には役割・状態・競合、世代と提供元をまたぐ UTC 日次24予約上限、提供元別週次超過・連続2週欠測時の停止報告、同額手動判断と[評価手引き](../../evaluation.md)の停止条件を渡す。[前段の判定表](../prefix-a2/requirement.md)の MCP 削除履歴、queued を送信済みとみなさない照合、外部収集停止と誤帰属それぞれの停止試験は未解決のまま引き継ぐ。
