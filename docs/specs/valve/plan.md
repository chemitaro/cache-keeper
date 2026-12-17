# 日次上限（B1）— 実装計画

## 順序・依存

基点 5cb68a690a5a76b5206b5fb0630076f1b0c6040e。standard、sdd。要件、方式、計画を決める際に既存の排他、予約、台帳と試験を照合した。日次はローカルで検証できる。週次は判断記録に使用量、単価、比較実測がないため分離した。

## 実装step

S1 → S2 の順に合成試験の失敗を先に確認し、最小の変更で通して結果を記録し、各段階でコミットする。実機の設定、会話、送信、常駐環境を使わない。

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|旧予約を含め会話ごとに25件目の予約を拒否する|AC1、AC2、AC4 の台帳|D1・D2、ledger、send、偽 CLI と再接続した SQLite|K、P、S|日界、移行、重複、失敗で両予約と呼出し回数が一致する|いいえ|
|S2|巡回で上限による保留を記録し、利用者が理由と再開を確認できる|AC3、AC4、AC1・AC2 の結合|D3、tick、両記録、README と評価手引き|K、S、P、W と文書照合|手動・常駐で後続の枠、停止、翌日復帰、文書の調査例が一致する|いいえ|

- K は `python3 -B -m unittest test_keeper`、P は `python3 -B -m unittest test_prefix_change`、S は `python3 -B -m unittest test_schedule`、W は `python3 -B -m unittest test_window_docs`。追加試験はこれらの中に置く。
- S1 で現行表への列数依存の INSERT と列一覧の期待値を更新し、旧8列の移行 fixture と既存の公開表・秘密情報の検査を維持する。新規、旧23/24/25件、移行失敗、列追加直後の中断、旧版による NULL 追加、翌日再起動を試す。日界と世代をまたぎ、結果が sent、pending、unknown、failed、race の行も数える。更新だけ・完了だけの重複、二つ目の INSERT 失敗、CLI 入口での予約確定と中断を確認する。
- S2 で always、重複、未確定、先頭・API 保留、send=false、owner_log_ready 無効、未検証、他社、巡回枠なしを組み合わせて優先順を確認する。上限の1会話に続く有効な10会話、別世代、直前の日替わり、照会だけの巡回を含める。判断記録と台帳の値、送信回数、SQL 例と集計例を合成データで照合する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは基点から S2 完了候補までの全差分を新規キャンペーンで扱う。仕様は requirement.md、design.md、plan.md の3点を固定する。
- functional-correctness、requirements-closure に test-adequacy と security-baseline を追加する。日界、二重予約、移行、停止と照会、費用の定義と境界（予約数から token 費用を推定しないこと、B1b との分担）を確認する。
- test_commands は同一候補で順に `python3 -B -m unittest discover -s . -p 'test_*.py'`（結合を含む全件）、`git diff --check 5cb68a690a5a76b5206b5fb0630076f1b0c6040e HEAD`。両方 exit 0 を要する。
- record_paths は `docs/specs/valve/report.md` のみ。最終合格まで `.workbench/review-records/valve/report.md` に蓄積し、引継ぎで絶対パス・SHA-256・仕様合格コミットを照合する。最終合格後に記録だけを一度コミットする。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-18 の依頼と方針 §2 の standard に従う。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様だけを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1、S2 を担当する。SQLite と Python の変更を合成試験で検証できる。Phase C 担当も同じ選択。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常追加はともになし。途中の担当なし。
- 常設の追加は毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通 FIFO で並行実行する。取得自体は合格条件にせず、取得した P0/P1 は修正または証拠で反論し、未取得時は理由を記録する。

## 戻し方と引継ぎ

D3 の手順で送信を停止し、台帳を維持して観測に戻す。各段階の検証、移行時の過剰な保留、日界をまたぐ配送の限界を引き継ぐ。配備・有効化は含めない。

## 後続

順序は下表の上から。依存欄は技術上の前提を示す。各段階を小さな PR として別途仕様化し、審査・実装後にマージを依頼する。

|段階|依存|範囲と判断条件|
|---|---|---|
|B1b 週次費用|B1|Claude の attempts.turn_id から会話記録の起こしターンの usage（cache read、cache creation、output）と次の最初の実利用の usage を機械的に照合する。利用までキャッシュがつながった場合だけ防いだ再読を数え、公式価格表の種別別相対単価で比較する。週の起こし費用が防いだ費用を超えれば停止・報告、同額は報告し手動判断。欠測週、対応の証明、連続起こしの重複排除、現行手引きの「以上」との整合は同段階で決める。|
|B2 全エージェント|B1・B1b|役割・状態と配下の数・稼働で判断し、終了 worker と忙しい会話を除く。MCP 削除履歴、queued を送信済みにしない照合、外部収集停止と誤帰属を別々に起こす停止試験を設計し、後続経路にも引き継ぐ。|
|C 圧縮候補|B2|本人の最終入力から15分以上、入力中でなく待ち行列なし、圧縮費用＋次回利用の上限が非圧縮の次回利用の下限未満なら候補だけ記録。実環境で割り込まないことを確認し運用責任者に報告するまで送らない。|
|D1 Codex|B2|送信無効で費用・寿命を測定。便益を示す数値を報告し共通の弁を適用してから有効化する。|
|D2 Antigravity|B2|D1 と同じ測定・報告・適用条件。承認済みの既存セッションに限り、agy は起動しない。|
