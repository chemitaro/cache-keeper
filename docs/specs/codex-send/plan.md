# Codex chat の起こしの実装計画

## 順序・依存

基点は 6d2941b5d01e1b338869c9ac1c50d800217e6680。既存資料と読み取り専用の照合で方式を選べたため sdd とする。測定 DB の mode=ro 修正とは別に開発し、そのマージ後に本変更をマージする。全 step を順番に行い、S5 まで実送信への分岐は閉じておく。実機への配備と初週の運用報告は運用者の後続作業。

## 実装step

各行で合成データと fake CLI による失敗を確認してから実装し、指定コマンドが成功し完了条件を満たせば記録してコミットする。実機の DB、設定、台帳、会話、外部送信を試験に使わない。

|ID|振る舞い|受け入れ条件|観測|検証|完了条件|レビューの区切り|
|---|---|---|---|---|---|---|
|S1|Codex の完了窓を観測する|AC2|tick の合成時計と stage1| `python3 -B -m unittest test_keeper test_window_docs test_codex_send` |両端±1 ms、更新のみ、同着、不明、always と他社の観測が D2 と一致。旧53分前提の Codex 試験は元の無送信検査も残す|なし|
|S2|起こしに対応する要求だけを数える|AC5 の照合|合成 journal・rollout| `python3 -B -m unittest test_codex_send test_measure_codex` |複数要求、再通知、累計飛び、別世代、重複、追記、未配送と競合を D3 どおり区別|なし|
|S3|毎回の結果から次の予約可否を決める|AC5、AC6|旧台帳、照会、解除 CLI| `python3 -B -m unittest test_codex_send test_keeper` |D2 の移行が冪等。初回ゼロ後のヒット、10分境界、遅着、成功リセット、停止の永続化・誤解除拒否を確認|なし|
|S4|週次比較で当該社だけを止める|AC7|費用ジョブと台帳| `python3 -B -m unittest test_cost test_codex_send` |D5 の算例、料金境界、週越し、期限、不明連続、同額、競合、両社同時停止と個別解除が一致|なし|
|S5|許可した安全な候補だけを送る|AC1〜7|設定・二度の一覧・fake CLI・予約行| `python3 -B -m unittest test_codex_send test_keeper test_cost test_schedule test_compact` |B2 全役割、直前変更、本人入力60秒境界、UTC 日界、混在24/25件・巡回10/11件、二重防止、照会、両停止と Claude 継続を結合確認|なし|
|S6|運用者が導入から撤回まで再現できる|AC8、AC5 の報告|手引きの設定・SQL を一時台帳で実行| `python3 -B -m unittest test_codex_send test_window_docs test_measure_agy test_measure_codex` |初週途中・終了・空、停止理由別の再開、既定無効と撤回を再現。測定専用の記述を現状と整合させる|なし|

## 関門

- 途中コードレビューなし。最終品質ゲートは基点から S6 完了までの全差分。functional-correctness、requirements-closure、test-adequacy、security-baseline。仕様・最終の両レビューで割り込みと競合、費用の帰属・上限、停止と解除の独立性、本文の非取得を重点確認する。
- test_commands は次の順に同じ候補で終了値0を要する。
  1. `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. `git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD`
- record_paths は `docs/specs/codex-send/report.md` のみ。最終合格までは `.workbench/review-records/codex-send/report.md` に蓄積し、仕様合格コミットと記録の SHA-256 を照合して引き継ぐ。最終合格後に記録だけをコミットする。
- second_opinion は none。merge は owner。

## モデルと推論

- 2026-12-18 の統括指定。Phase A は統括が起動した codex GPT-6.3 Astra / high。仕様のみ。
- Phase B の impl は codex GPT-6.3 Astra / medium。全 S1〜S6 と結合確認を一貫して担当する。既存の予約・費用規則を合成試験で段階的に拡張できるため。Phase C 担当も codex GPT-6.3 Astra / medium。
- review-run の合否担当は仕様が anthropic Claude Opus 5.5 / high、最終品質ゲートが anthropic Claude Opus 5.5 / medium。途中担当と通常の追加はなし。
- 常設の google Gemini 4 Neon（gemini-web、neon、推論指定なし）は毎回共有キューで並行。合格条件には含めず、P0/P1 は修正または根拠を示して反論する。未取得時は理由を記録し再送しない。
