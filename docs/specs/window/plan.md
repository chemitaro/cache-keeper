---
種別: 実装計画書
ID: window
タイトル: Claude の起こし窓
最終更新: "2026-12-17"
依存: ["requirement.md", "design.md"]
---

# Claude の起こし窓 — 実装計画

## 順序・依存

1件の変更として S1 → S2 → S3 → S4 の順に進める。窓の拡大に先立ち二重予約と古い要求を止める。途中版は配備しない。Phase B の各段階で対象の失敗を先に確認し、通過後に手順ごとにコミットする。

## 実装step

| ID | 振る舞い | 受け入れ条件 | seam・観測 | 検証 | 完了条件 | レビューの区切り |
|---|---|---|---|---|---|---|
| S1 | 更新だけで同じ完了に再送しない | AC5 | 仮の v1 台帳、偽送信、再起動 | K | D3 の両方の重複と中断を検出し、既存の受領照合を維持 | なし |
| S2 | 裏付けのない Claude の起こしを保留する | AC3、AC4 | 合成 JSONL、設定、読取中に進む時計、偽 CLI | P と K | D2 の二段階の保留と正常通過を確認 | なし |
| S3 | Claude の完了時計で判断から送信まで一貫して動く | AC1〜AC6 | 単発・常駐の tick、履歴、両ログ、偽 CLI | K、P、S | D1〜D4 を結合し、時計の逆転例と回帰が通る | なし |
| S4 | 利用者が新旧の窓を区別し切替・復旧できる | AC4〜AC6 | README と評価手引きの集計例を仮ファイルで実行 | E と D | 新旧・混在の期待値、停止・再開条件を確認 | なし |

## 関門

- standard、途中のコードレビューなし。最終品質ゲートは基点 6d50827cb3a803bec438d5d7248a620f777b178a から S4 完了候補までの全差分。functional-correctness、requirements-closure に test-adequacy を追加する。
- test_commands は同一候補で順に実行し両方終了値0とする。
  1. T `python3 -B -m unittest discover -s . -p 'test_*.py'`（結合試験・集計例を含む）
  2. D `git diff --check 6d50827cb3a803bec438d5d7248a620f777b178a HEAD`
- record_paths は `docs/specs/window/report.md` のみ。合格まで `.workbench/review-records/window/report.md` に蓄積し、最終合格後に公開可能な記録を一度だけ反映する。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-17 の依頼と方針 §2 の standard に従う。

| 担当 | provider・モデル・推論 | 根拠 |
|---|---|---|
| Phase A 仕様 | codex GPT-6.3 Astra / high | 統括による起動実績。実装しない |
| Phase B impl | codex GPT-6.3 Astra / medium | S1〜S3。Python と SQLite の合成試験・結合を担当 |
| Phase B docs | claude Opus 5.5 / medium | S4。運用手順と集計例、その実行試験を担当 |
| Phase C | codex GPT-6.3 Astra / medium | 実装の過半が検証可能な Python |
| 仕様レビュー合否 | anthropic Opus 5.5 / high | review-run、仕様担当と別の提供元 |
| 最終品質ゲート合否 | anthropic Opus 5.5 / medium | review-run、実装の多い impl と別の提供元 |

仕様・最終の通常追加はなし。コードレビューなし。全レビューの各回に常設追加の google Gemini 4 Neon（review-run、gemini-web、neon、推論指定なし）を並行起動。追加の判定自体は合格条件にせず、P0/P1 は修正または根拠を示して反論する。未取得は実行規則に従い記録する。

## 検証

K は `python3 -B -m unittest test_keeper`、P は `python3 -B -m unittest test_prefix_change`、S は `python3 -B -m unittest test_schedule`、E は `python3 -B -m unittest test_window_docs`（S4 で追加）。実機には接続しない。

- S1 で旧台帳からの起動、更新だけ変更した同一完了、同じ更新の別完了、一方だけ既存の予約、予約確定直後の例外、failed・race・pending・unknown、新世代、新しい完了と更新を検査する。旧3表の列・主キーと user_version を保持する。
- S2 で対応形式の正常 fixture に要求と応答を明示する。別会話・sidechain、複数要求、後続の未応答、不正な最新時刻・usage、完了超過、要求から60分の直前と境界、再読時の変更、prefix との同時異常、旧形式の追加検査単体で b の内外を試す。prefix 単体の既存検査を弱めない。保留の後も別会話で10件まで送れることを確認する。
- S3 では対応形式で AC1 の両方向、既定と start=54・end=58、AC2 の抑止・上書き、連続25/26回、worker 取得不能を確認。更新・完了不正、直前の更新差・同時刻別ターン・世代差、59分・60分への移動、窓前から上端への飛越しと再観測を含める。既存の b 前提の試験は時計を明示し、直前の unsafe_c は窓内から60分に進める。項目完全一致の期待値には新規3項目だけを加える。仮の状態先で台帳・ログの値と秘密の不在を確認する。
- S4 は両集計例を抜き出し合成入力で実行する。更新をまたぐ前・中・後と前・後のみの2例で実効窓の見逃しは1/2、旧行だけでは実効窓は評価不能。混在・欠測でも有効な組だけを数える。README の判断順、設定、記録、保留理由、再開入力の費用と旧形式の限界を照合する。

## rollback

送信を無効化し処理中の巡回を終了させて停止、旧本体へ戻す。同じ台帳を保持し補助表を削除しない。旧版は追加予約を認識しない。切替方向によらず D3 の待機と未確定の解消、観測結果の確認後にだけ送信を再開する。送信済みの取り消しはできない。

## exit / handoff

各担当は対象コミット、合格仕様の固定点、記録の絶対パスと SHA-256、検証結果、残る限界を引き継ぐ。Phase C は同一候補の試験とレビュー合格後に記録と PR を統括へ渡す。実機の評価・配備と Orca の変更は含めない。
