# 週次費用の実装計画

## 順序・依存

main `4d4edc289a4d0d13746bc15f6ab3f693108580e3`（B1 の先頭 0ea4d50 と同じ tree をマージしたもの）を基点とする。方式は sdd。台帳の照合経路と公式価格を確認でき、記録形式が対応しない場合は欠測にするため、実機での介入実験を前提にしない。

## 実装step

同一担当が順にテストの失敗を確認し、最小実装、成功、整理、コミットまで行う。仮 HOME、合成時刻・ID・token、偽 CLI だけを使う。

|ID|振る舞い|受け入れ条件|観測点|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|合成した予約群から週の費用対、観測待ちまたは欠測を返す|AC1、AC2、AC4 の走査|D2、D3 の読取関数と整数計算|C、P|一意対応、境界、算例、読取回数が一致|いいえ|
|S2|予約を週に記録し、集計待ちでも送信し、超過・2週連続欠測で止める|AC3、AC4|D1、D4 の ledger、tick、send、週行と両記録|C、K、S、P|旧版移行、日界と週界、再起動、強制、照会、失敗時も予約・予算が一致|いいえ|
|S3|別ジョブで週を判定し、結果を確認して再開できる|AC1〜AC4 の結合|D4、D5 の CLI、plist、再接続、README、評価手引き|C、K、S、W と手順照合|週次実行から次の手動・常駐巡回、停止維持と解除まで再現|いいえ|

- C は `python3 -B -m unittest test_cost`、K は `python3 -B -m unittest test_keeper`、P は `python3 -B -m unittest test_prefix_change`、S は `python3 -B -m unittest test_schedule`、W は `python3 -B -m unittest test_window_docs`。
- S1 では複数会話・世代、同一ファイルの複数予約、複数要求と分割応答、sidechain、race・failed ごとの未配送ゼロと専用ターンへの帰属、相乗り、queued の未決着と遅延配送、request 有無別の unknown、pending からの決着、E+24時間の直前・丁度・直後、終端時刻とアンカー欠落、重複 ID、欠落、置換、非有限・負・真偽、作成内訳不一致、全単価、部分読取、圧縮、自然失効と各隣接差の60分前後1msと丁度、期限内利用なしを試す。ファイルを開いた回数を数える。
- S2 では旧8列と9列、同週の旧行、予約途中の失敗、週末前後1msと丁度、巡回中の週替わり、集計中の送信、停止確定前後の競合、単発・2週・3週連続の欠測、空週・正常週・他社を挟んだ非連続、遅延初回だけの警告、長期停止、予算10件、日次24件、送信無効、他社禁止を確認する。既存の列数依存 fixture を直し公開表検査を保つ。巡回に週次走査がなく週の索引が使われることを検査する。
- S3 では差の符号3種と空週・部分週・欠測、週越し利用と翌週の起こしに対する費用・便益の一回帰属、遅延配送、照会中の変更、並行確定、出力失敗後の再表示、競合、中断、誤週・二重解除、設定不正、識別子と本文の非出力を確認する。別ジョブの引数・周期・ラベル、開始前後、未実行後の追い付き、再表示、未解決会話を保った他会話の再開を試す。運用例は仮 HOME と偽 launchctl で実行し、常駐用 plist が不変であることを確認する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは上記基点から S3 完了候補までの全差分を新規キャンペーンで扱う。requirement.md、design.md、plan.md を固定する。
- functional-correctness、requirements-closure に test-adequacy、security-baseline を追加する。仕様・最終の両レビューで費用の定義と単価、反実仮想、照合、連続性と週界・同額の境界、欠測、計算量、停止と再開、報告の秘匿を確認する。
- test_commands は同一候補で順に `python3 -B -m unittest discover -s . -p 'test_*.py'`、`git diff --check 4d4edc289a4d0d13746bc15f6ab3f693108580e3 HEAD`。両方 exit 0 を要する。
- record_paths は `docs/specs/cost/report.md` のみ。最終合格まで `.workbench/review-records/cost/report.md` に蓄積し、引継ぎで絶対パス、SHA-256、仕様合格コミットを照合する。合格後に記録だけを一度コミットする。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-18 の依頼と方針 §2 の standard に従う。

- Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様だけを担当する。
- Phase B は impl（codex GPT-6.3 Astra / medium）が S1〜S3 を担当する。Python と SQLite の境界を合成試験で検証できる。Phase C 担当も同じ選択。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。通常追加はともになし。途中の担当なし。
- 常設の追加は毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通 FIFO で並行実行する。取得自体は合格条件にせず、取得した P0/P1 は修正または証拠で反論し、未取得時は理由を記録する。

## 戻し方と引継ぎ

D4 に従い送信を止め、台帳を保存する。欠測、比較の仮定、未配送の根拠、集計中の継続、連続欠測停止、遅延検知と別ジョブの登録手順を引き継ぐ。実機の配備・有効化は含めない。後続は B2、C、D1、D2 の順で別途仕様化する。
