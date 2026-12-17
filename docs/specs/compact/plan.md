# 圧縮候補の記録の実装計画

## 基点と方式

Phase A の基点は B2 の先頭 `7a272346907fffe9e4480260de5083ede7b2b25c`。B2 が main に入った後、統括が載せ替え時に基点と下記コマンドを更新し、差分を照合して仕様を再固定する。B1〜B2 はこの変更に含めない。

方式は sdd。要件確定時に既存一覧と費用記録で確認できない条件を特定した。設計ではその欠測自体を観測対象とし、計画時点でも実機での取得可否によって今回の合否は変わらない。実験を要する送信経路は後続に分ける。

## 実装step

S1 から順に各段階で合成試験の失敗、最小実装、成功、整理とコミットを記録する。仮 HOME、偽 CLI、固定時計、合成 SQLite と架空の要求だけを使う。実環境の台帳・設定・サービスに触れない。

|段階|振る舞い|条件|観測点|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|---|
|S1|圧縮の費用条件を判定する|AC3|D3 の関数と三額|T、C|不等号と欠測が算例に一致|なし|
|S2|維持できない判断から安全条件と費用の全理由を返す|AC1〜3|D1〜D4 の判定関数と本人入力照会|T、K|対象表と境界が一致し、全条件を満たす合成例のみ候補|なし|
|S3|設定に応じて既存行にだけ追記し、運用者が確認・解除できる|AC1〜5|tick、設定、両巡回の行・台帳・CLI、README、評価手引き|T、K、C、S、P、W|有効・無効の結合比較と手順確認に合格|なし|

T、K、C、S、P、W は `python3 -B -m unittest` に順に `test_compact`、`test_keeper`、`test_cost`、`test_schedule`、`test_prefix_change`、`test_window_docs` を指定する。

- S1 は D3 の3例、全5種の重み、複数要求とモデル、ゼロ、各組の欠落・空列、未知モデル、負数、真偽値、書込合計不一致を調べる。
- S2 は対象表全件と非対象、Home・親・終了の重なり、他の各役割、idle 境界、除外、pulse、停止、非 done、不明、圧縮済み、always を試す。host / device の 899999・900000・900001 ms、逆順複数、別会話・世代、非表示・非 root・未完、自動のみ、由来・時刻不正、未来、破損、読取失敗と、入力中・待ち行列の三値の全組合せを確かめる。他を成立させ各拒否条件を単独でも試す。
- S3 は省略・false・true・不正型、次巡の切替、early → miss → cold、日次24・週次停止・巡回枠切れ・予約直前保留、未確定照会、他社・terminal、正常 wake と送信無効を比較する。既存の行から追加項目を除いた結果、CLI 呼出列、attempts、window_attempts、sends、cost_weeks、decisions、終了値を対照と突き合わせる。現行入力で候補ゼロでも両方の未確認と費用欠測が残ること、追加情報に機微値がないこと、判定を合成の真に差し替えても圧縮送信ゼロを確認する。手引きの集計と戻し方を合成記録で照合する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは載せ替え後の基点から S3 完了候補までの全差分。要件・設計・計画を固定し、functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。仕様・最終の両審査で候補の対象と拒否、費用の上下限・欠測、割り込みの判断、送信・状態追加がないことを確認する。
- test_commands は順に `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 4d4edc289a4d0d13746bc15f6ab3f693108580e3 HEAD`。後者の B1 先頭は指定された仮値で、最終実行前に統括が main 上の基点に置き換える。両方とも同一候補で終了値0を要する。
- record_paths は `docs/specs/compact/report.md` のみ。最終合格まで `.workbench/review-records/compact/report.md` に蓄積する。仕様合格コミット、記録のパスと SHA-256 を引き継ぎ、最終合格後に記録だけコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）1担当が S1〜S3 と結合確認を担当する。既存の Python の判定と記録の範囲で合成検証できるため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当、通常追加ともになし。
- 毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通キューで並行する。取得は合格条件にせず、得られた P0/P1 は修正または根拠をもって反論し、未取得理由を記録する。

## 後続

|対象|引き継ぐ条件|
|---|---|
|圧縮の実送信・terminal|下書きと行列の確実な検査、比較可能な費用の根拠、競合時の保護を設計する。忙しい会話に割り込まない実地の証拠を運用責任者に報告してから実送信を扱う。terminal は通常の agent send が使えず別経路を要する。|
|D1 Codex、D2 Antigravity|送信無効で寿命と費用を測り、便益の数値を報告後に有効化する。全社の役割・状態、日次・週次条件を保つ。agy 起動禁止。|
|[前段の判定表](../prefix-a2/requirement.md)の未解決事項|検査不能と重なる MCP 削除・復元の履歴、queued の証拠と矛盾する sent の照合、外部収集停止と本人への誤帰属を別々に起こして停止後の配送ゼロを検証する試験を後続設計に渡す。|
