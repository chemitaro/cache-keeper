---
種別: 実装報告書
ID: schedule
タイトル: 壁時計に合わせた5分巡回
最終更新: "2026-12-17"
依存: ["plan.md"]
---

# 壁時計に合わせた5分巡回 — 報告

## レビュー記録

2026-12-16、standard 仕様レビュー第1回で 80a1cbc583ff8a337bb057b855ff999ff3072790 に合格。対象は docs/specs/schedule/ の requirement.md、design.md、plan.md。

- 合否担当 Opus 5.5 / high は終了値0。結果は `.workbench/spec-review/schedule/round-1.json`、再検証も pass。P0・P1・P3 は各0件、P2 は2件。観測時に hint が共有予算を使い切ると一覧後方の会話を継続して判断できない可能性と、送信の残り時間が極端に短いと要求 ID のない unknown が残る可能性を記録した。
- 追加担当 Gemini 4 Neon は並行起動したが `gemini: queue_timeout` で未取得。送信後に DEADLINE_EXCEEDED、回収も queue_timeout。検証済み回答なし。実行規則により合否に含めず、元の予約と回収を統括へ引き継ぐ。記録は `.workbench/spec-review/schedule/gemini/state.json` と `.workbench/spec-review/schedule/review-response.md`。
- 作業ツリーの照合と `git diff --check b3453c9a8b99b57161dff73c4a518a1aee1d2944 HEAD` は成功。仕様のみ。稼働環境の変更、実装試験、導入後の評価は行っていない。

## 実装記録

S1〜S5 は仮 HOME、合成データ、偽 CLI と仮想時計で検証。T は `python3 -B -m unittest discover -s . -p 'test_*.py'`。開始時は66件成功。各段階の git diff --cached --check は成功。

16b95986888422b3c66f45c37feeaf5a4ce6eece S1　送信前の残量不足で架空の unknown が残る失敗を再現し、予約前検査で解消。python3 -B -m unittest test_schedule.Budget は6件、T は72件成功。既存 prefix 試験の CLI 差し替え先を更新。

2f053aaddd4a12083c8c71729d104a5a0371423f S2　重複会話の miss 消失と送信時の未保存を再現し、同一会話の再判断前と送信前後に確定。python3 -B -m unittest test_schedule.Batch は6件、T は78件成功。200件で7確定。

39972094aeb710b8fcfb8bcfca311b0a993eb694 S3　実行超過の飛ばし欠落と遅延復帰時の誤実行を再現し、境界と終了時刻から区別。python3 -B -m unittest test_schedule.Clock は4件、T は82件成功。12境界で判断間隔は最大345秒。

25ab93334ded6406ab30e85ca8ee13f437b3d139 S4　定期判断の予定欠落を再現し、実開始を共有して記録。python3 -B -m unittest test_schedule.Events は4件、T は86件成功。強制中断では開始だけが残ることを確認。

b27c171b5534437066470a7d48c4cf85857425be S5　--daemon 未受理、生成物の KeepAlive 欠落、旧テンプレート試験の StartInterval 参照を確認して更新。python3 -B -m unittest test_schedule.Daemon test_keeper.Distribution は8件、T は92件成功。合成 DB で12巡、設定再読込、排他、終了値0/1/2/64/75、記録不能と停止を確認。送信直前の中断も追加検証。

`git diff --check b3453c9a8b99b57161dff73c4a518a1aee1d2944 HEAD` は終了値0。仕様3文書は合格時と同一。実機の再起動や所要時間の改善は未評価。仕様レビューの P2 2件は残る。S6 と最終品質ゲートは後続担当。

f71ea239ca505f0a5c4babf830d7c283466fe5e8 S6　README.md に常駐と予定、CLI の上限、常駐の終了値、停止と本体更新時の再登録、旧版からの移行9手順（送信停止、bootout と解除確認、配置先・生成先の旧 plist の別名退避、旧本体の控え、新版確認と手動観測、生成と個別引数の引継ぎ・lint、未登録確認後の配置・bootstrap・print、複数予定の観測、送信再開判断）、旧版へ戻す手順、schedule.jsonl と一括保存の説明を追加。docs/evaluation.md に schedule.jsonl の項目、旧版との比較の指標・欠測処理・比較条件（連続12予定以上、評価不能、見逃しや欠落は改善完了としない、実機評価は配備後）、集計スクリプトと合成例を追加。test_schedule.py に Guide 2件（手引きの合成例の出力一致・旧版のみ・範囲指定・評価不能、README の引数引継ぎの成功・不一致時の非変更）と Daemon 1件（実際の常駐12巡の記録を手引きのスクリプトで集計）を追加。文書の期待出力と引継ぎ処理を一時的に壊すと Guide 2件が失敗することを確認して復元。python3 -B -m unittest test_schedule.Guide test_schedule.Daemon test_keeper.Distribution は11件成功、T は95件成功、D は終了値0、git diff --cached --check 成功。仕様3文書は合格時と同一。コード（keeper.py、テンプレート）は変更なし。launchctl の実際の出力（state = running など）と移行手順の実機での通し実行は未確認。自動生成のコミット件名は文書の変更を機能追加のように書いている。

## 最終品質ゲート

2026-12-17、候補 f71ea239ca505f0a5c4babf830d7c283466fe5e8 で第1回合格。基点 b3453c9a8b99b57161dff73c4a518a1aee1d2944 からの全差分を対象とした。Opus 5.5 / medium は機能の正しさ、要件の充足、試験の十分性をすべて確認し、終了値0。P0・P1・P2 は各0件、P3 は1件。T と D は各終了値0、試験記録の検証も終了値0。

Gemini 4 Neon は共有キューで初回・再試行ともに gemini: queue_timeout（終了値20、未送信）。有効な回答なし。仕様レビュー分は元の予約で recover を実施し queue_timeout（終了値20）。再送せず、後着は未回収。

### 残る制約

- 仕様 P2。観測用 hint も共通の上限に含める。上限に達すると巡回を中断し、定期実行では予算切れを記録する。毎回同じ順序で上限に達すると、後方の会話が未判断のまま残り得る。
- 仕様 P2。予約直前に残量を検査し、枯渇時には予約しない。わずかでも残量があれば送信を試みるため、タイムアウト時に要求 ID のない unknown が残り得る。予約を保持して重複送信を防ぐ。要求 ID がなければ自動照会で確定できない。
- 最終 P3。送信無効の単発実行で台帳確定後の hint 取得時に予算が切れると、その判断の stage1.jsonl 行が欠け得る。定期実行では判断と行を組で保留する。

実機への導入と導入前後の比較は未実施。
