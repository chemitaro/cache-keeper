# Codex の手動測定の実装計画

## 基点と方式

今回の phase_a_base と最終比較の基点は main `40e0322912dc6561ca73e4aa836224dc583a1d53`。方式は sdd。実装済みの入力選択、分布・費用計算、非送信の条件を維持し、行の分類と件数を改訂する。D2 の読み取り専用照合で出所を決めた。実機の件数は合否の閾値にしない。

## 実装step

順に合成試験の失敗、最小実装、成功、整理とコミットを記録する。T は `python3 -B -m unittest test_measure_codex`、F は下記の全件試験。仮 HOME、架空の時刻・計数・識別子、合成 SQLite と偽 CLI を使う。

|段階|振る舞い|条件|観測点|検証|完了条件|途中レビュー|
|---|---|---|---|---|---|---|
|S1|未知の種類をまたいで利用間隔を測る|AC2、5、7|D2 の project と pairs|T|下記の系列と計数が一致し、本文の復号なし|なし|
|S2|欠測と読み飛ばしを手動集計で見分ける|AC1〜7|D1、D3〜5 の CLI 出力、両手引き、既存回帰試験|T、F|下記の比較と手引きの確認が済み、入力選択・非送信も維持|なし|

- S1 では `test_missing_splits_series` の unknown 例だけを読み飛ばしの試験へ移し、他の欠測例は維持する。累計が1回分、2回分の通知を0秒と2秒に置き、間に token_usage_record、world_state、未列挙の種類（既知名に接尾辞を加えたものを含む）を各1行挟む。2秒の1組、読み飛ばし3、欠測・再通知・切断なしを確認する。ordinal 有無、先頭・末尾、偽の通知・復号不能バイトを含む後続、既知の非対象5通り、再通知と累計飛びも試す。
- 種類の欠落・空・非文字列・閉じ引用符や区切りの破損、行頭の順序違い、event_msg の payload や内側の type の欠落、token_count の不正を各1行挟むと、欠測1で前後は組にならず、次の正常な2通知で再開する。欠測の直後に未知の行を置いても前値は戻らない。
- S2 では複数ファイルの合算と、未知の行を除いた入力との差が `counts.skipped_types` だけであることを JSON 全体で照合する。空入力と既知だけなら0、未知だけの採用ファイルなら行数と `no_pairs`、未改行の未知行は `unfinished` だけに加算。種類名・原文が両出力に漏れず、入力と台帳は不変。README.md と docs/evaluation.md の counts 説明を更新し、両計数、前値への作用、利用量の出所と二重計上を避ける理由を合成例と照合する。

## 関門

- 途中のコードレビューはなし。最終品質ゲートは今回の基点から S2 完了候補までの全差分。要件・設計・計画を固定し、functional-correctness、requirements-closure に test-adequacy と security-baseline を加える。仕様・最終の両審査で非送信、本文の非取得・非保存、未知と破損の分岐、重複計上の防止と集計表への影響を確認する。
- test_commands は `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 40e0322912dc6561ca73e4aa836224dc583a1d53 HEAD`。同一候補で両方の終了値0を要する。
- record_paths は `docs/specs/codex/report.md` のみ。最終合格まで `.workbench/review-records/codex-fix/report.md` に蓄積し、仕様合格コミット、記録のパスと SHA-256 を引き継ぐ。最終合格後に既存の報告に一度だけ追記し、記録だけコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B は impl（codex GPT-6.3 Astra / medium）1担当に S1〜S2 と結合確認を割り当てる。標準ライブラリと合成記録で検証できるため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当、通常追加なし。
- 毎回 google Gemini 4 Neon（gemini-web、neon、推論指定なし）を共通キューで並行する。合格条件には含めず、得られた P0/P1 は修正または根拠をもって反論し、未取得理由を記録し再送しない。

## 後続への引き継ぎ

- 有効化前に間隔表、対象・欠測数、費用と感度、自然ヒットとの差を運用責任者に報告し、実際のモデル・保持・更新と便益を確認できなければ無効を維持する。日次24回では短い窓で終日維持できない点も検討する。
- Codex の週次帰属・費用は配送と対応付けが必要なので有効化 PR で実装する。その合格条件に B1 の UTC 日界・世代と提供元をまたぐ24予約上限、B1b の提供元別実績・週超過と連続2週欠測時の停止報告・同額手動判断、再起動・強制指定での迂回防止を含める。役割・状態、直前入力と競合、[評価手引き](../../evaluation.md)の全停止条件を検証する。
- [前段の判定表](../prefix-a2/requirement.md)の MCP 削除履歴、queued を送信済みとみなさない照合、外部収集停止と誤帰属を別々に起こす停止試験を後続設計に渡す。D1 では解決扱いにしない。
