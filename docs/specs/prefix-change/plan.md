# キャッシュの先頭に関わる変更で起こしを止める — 実装計画

## 順序・依存

phase_a_base は `615eb6998855e8ea39aeb064038cf87e38fead81`。方式は sdd。記録形式、起動と更新の前後関係、既存の送信経路を読み取りで確認できた。以後は合成データだけを使う。S1 から順に、各段階の失敗を先に確認し、通過後に差分を点検してコミットする。既存の test_keeper.py は変更しない。

## 実装step

| ID | 振る舞い | 受け入れ条件 | 観測 | 検証 | 完了条件 | レビューの区切り |
|---|---|---|---|---|---|---|
| S1 | 現世代から起動基準を得る | AC1、AC4 | 合成 journal と JSONL に対する検査関数 | P | 基準、対象外、保留が表どおり | いいえ |
| S2 | 対象の更新を識別する | AC2、AC4 | 隔離したツリーでの検査結果 | P | 対象全行、リンク、障害、境界を通過 | いいえ |
| S3 | 巡回と送信直前の両方で起こしを止める | AC1、AC3〜AC6 | main、tick、偽 CLI、SQLite と JSONL | P、T | 指定先で動き、漏えい・送信・枠消費なし、互換確認済み | いいえ |
| S4 | 利用者が設定と抑止理由を確認できる | AC5 | README と引数・出力の照合 | H、T | 既定・例・障害・限界を照合済み | いいえ |

## 検証

P は `python3 -B -m unittest test_prefix_change`。追加試験は test_prefix_change.py に置く。ホームと時計を隔離し、仮の Orca DB、Claude 記録、台帳、偽 CLI を使う。実機の記録や会話を複製しない。H は `python3 -B keeper.py --help` と文書の目視照合。T と D は下記のとおり。

- S1　完了時刻同値の sequence、別世代、別 session、hidden、子、未完了、旧形式、不正 UUID・パス混入、重複・欠落・リンクの JSONL を試す。初回、複数回の session_start、後発の shape と通常の instructions、時差、未来、壊れた最終行、入れ替え、cwd 不一致を区別する。
- S2　設計表の各ファイルを独立に作り、os.utime の ns 指定で基準直前・同値・直後を作る。スキルのリンクと参照先、別の保存元の AutoMem と既定、MCP の有無と他プロジェクト、任意ファイル不在、資料だけの編集、リンク切れ・循環、権限エラーの注入、変更と障害の競合を含める。
- S3　小・大の両方で起動後かつ完了前の更新、再起動後の解除、対象外と欠損を両モードで比較する。Home・直属待ち・圧縮済み always、exclude・pulse・未確定・危険な完了時刻、他プロバイダーを含む。偽の再一覧で更新や世代交代を起こし、検査中の窓切れ、重複、既存照会の継続も検証。抑止1件の後に送信可能11件を並べ10件だけ送れることを確認する。
- S3　main で既定、引数単独・併用、相対指定、指定先欠落を試す。両記録、全台帳、標準出力・エラーに合成の秘密や Claude の識別子、私的なパスが出ないこと、入力不変、送信回数、終了値、v1 の PRAGMA と JSONL のキー集合を照合する。
- S4　README に候補、参照場所と上書き例、always との順序、新しい理由、旧形式を含む検出限界、保留時の点検方法を記す。実際の送信、登録・停止は行わない。

## 関門

- 仕様レビューは standard。途中のコードレビューの区切りはなし。
- 最終品質ゲートは phase_a_base から S4 完了の HEAD まで全差分。functional-correctness、requirements-closure に test-adequacy を加え、直前の再検査、ログの互換性と情報露出も確認する。同一 SHA でレビュー合格と全試験の終了値 0 が必要。
- test_commands は以下の順。
  1. T `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. D `git diff --check 615eb6998855e8ea39aeb064038cf87e38fead81 HEAD`
- record_paths は `docs/specs/prefix-change/report.md` のみ。合格までは `.workbench/review-records/prefix-change/report.md` に蓄積し、最終合格後に公開可能な記録だけを一括反映する。
- second_opinion は none。merge は owner。

## モデルと推論

2026-12-16 の依頼と standard の方針 §2 による。

| 役割 | provider、モデル、推論 | 担当と根拠 |
|---|---|---|
| 仕様作成 | codex GPT-6.3 Astra / high | 統括が起動した実績。仕様のみ |
| Phase B impl | codex GPT-6.3 Astra / medium | S1〜S3、合成試験で検証できる Python の処理 |
| Phase B docs | claude Opus 5.5 / medium | S4、利用者向けの文書 |
| 仕様レビュー合否 | anthropic Opus 5.5 / high | review-run、仕様作成と別の提供元 |
| 最終品質ゲート担当 | codex GPT-6.3 Astra / medium | 試験で検証できる実装が中心 |
| 最終品質ゲート合否 | anthropic Opus 5.5 / medium | review-run、実装は3対1で codex が多数 |

通常の追加担当は仕様・最終ともなし。コードレビューなし。全レビューの各回で常設の追加担当 google Gemini 4 Neon（review-run、gemini-web、neon、推論指定なし）を並行起動する。追加担当の P0/P1 は修正するか根拠を示して反論する。

## rollback と引き継ぎ

問題があれば候補の採用を保留して該当手順から修正する。稼働中の設定と台帳は変更しない。各担当はコミット、検証結果、未解決事項、レビュー記録の場所、SHA-256 と仕様の合格コミットを引き継ぐ。実機の送信可否は判定しない。
