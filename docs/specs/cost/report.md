## レビュー記録

2026-12-18、B1b 週次費用、standard、spec-review 第1回合格。要件・設計・計画の合格コミットは `aef699781e79fc45ea569490a22f2b08fe5ce917`。

|担当|結果|P0|P1|P2|P3|結果ファイルまたは未取得理由|
|---|---|---|---|---|---|---|
|合否 Claude Opus 5.5 / high|pass|0|0|4|1|`.workbench/spec-review/cost/round-1.json`|
|追加 Gemini 4 Neon|未取得|—|—|—|—|送信済み。run と同一依頼の recover はともに STALLED、終了値20。gate は stalled。再送せず `.workbench/spec-review/cost/gemini/state.json` に回収状態を保存。|

合否結果を同じ SHA で再検証し、審査前後の作業ツリーと入力の一致を確認した。追加担当の検証済み回答はなく、合否担当のみで判定した。

情報として残す P2 は、一時的な未完了と観測待ちの区別、再開を妨げる未確定試行の範囲（照会不能の unknown を含むか）、週界の保留による失効と停止側への偏り、従来形式の turn_id で対応付けできない週の扱い。P3 は停止と引数不正の終了値2の重複。仕様は変更していない。

基点からの差分は docs/specs/cost/ の3文書のみ。git diff --check は成功。実機の会話内容・形式、実装と運用は未検証。週界から別コマンドで集計を確定するまで保留する設計であり、配備時に実行日程の設定が必要。

## 統括による載せ替え（2026-12-18）

- spec-review 合格 aef699781e79fc45ea569490a22f2b08fe5ce917 を、B1 の squash マージ後の main 4d4edc289a4d0d13746bc15f6ab3f693108580e3 に rebase した（0ea4d50 と 4d4edc2 の tree は同一 51634f89eb060cbc85f28d97a98c794d098fd114）。
- 合格後の変更は plan.md の基点 SHA の2か所だけ（計画が求めた「基点と検証コマンドの更新」）。要件・設計・振る舞いの変更はない。

## レビュー記録（運用条件の修正）

2026-12-18、B1b、standard。基点 `4d4edc289a4d0d13746bc15f6ab3f693108580e3`、修正前 `4596b92e3508a4c983ee8be46a4639255294cd8f`。3文書の新しい合格コミットは `a728d7ec64e64dccbd9c9198d52b1d0e34db737f`。モデル・担当の変更なし。

|担当|結果|P0|P1|P2|P3|結果ファイルまたは未取得理由|
|---|---|---|---|---|---|---|
|合否 Claude Opus 5.5 / high|pass|0|0|2|1|`.workbench/spec-review/cost/round-2.json`、--resume、resumed=true|
|追加 Gemini 4 Neon|未取得|—|—|—|—|前回の送信済み依頼を回収したが worktree_changed、late=true、follow_up=[]。旧台帳が未決着のため今回は送信せず待ち予約を解除。|

旧台帳は `.workbench/spec-review/cost/gemini/state.json` に保全し、再送していない。合否担当の結果を対象 SHA で再検証し、審査前後の入力と作業ツリーの一致を確認。基点からの変更は docs/specs/cost/ の3文書だけで git diff --check 成功。

前回の「週界から判定まで保留」は撤回。未配送確認分はゼロ、決着待ちは週末から24時間まで。集計待ち・未実行・単発欠測では送信を継続し、超過または2暦週連続欠測で停止する。週末から24時間の遅延は報告のみ。別の LaunchAgent の導入手順は設計 D5 に定め、実装 S3 で README に掲載する。実機の登録、実装、実際の競合2件の配送有無の照合は行っていない。

情報指摘は P2 が期限どおりの観測待ちも遅延検知され得る点と従来形式の turn_id が連続欠測につながり得る点。P3 は launchd からの標準エラーの保存先がなく、警告は台帳で確認する必要がある点。合格後の仕様変更なし。

## Phase B 実装記録

開始時の照合は合格 SHA と一致。仮 HOME の開始時試験143件と基点からの git diff --check は成功。開始記録は .workbench/implement/cost/start.md。以下の単体試験は python3 -B -m unittest に記載のモジュールまたは個別テスト名を付けて実行した。各段階で git status -sb、git rev-parse HEAD、git diff --check、ステージ差分の確認、git-autocommit、親と HEAD の照合を実施。

### S1 994e4eb04907a5b8f24aef2b5ce8c04c5ba02396

test_cost の Prices と Measurement を個別に実行。価格・連なり・集計関数未定義、分割行の二重計上、未配送・待ちの判別欠落、週越しの重複、圧縮後の便益、入力競合と非有限値の見逃し、探索3回を順に再現し修正。test_cost test_prefix_change は計64件成功。60予約、3ファイルを1回ずつ読んだ。実測時間の保証はない。-IB で単独起動するため関数群は keeper.py に置いた。

### S2 e19e573161526fe2f20826856462757cbbfe8cc2

test_keeper.Tick.test_send_receipt_and_dedup で cost_ms 欠落、旧行比較と列一覧で追加列の不一致を確認。旧列の値と公開表の検査を維持し、新列の NULL と旧版の列指定書き込みも確認。test_cost.Patrol で停止中・直前検査中の送信、遅延未記録、週替わりの旧週予約、連続欠測判定の欠落を再現し修正。test_cost test_keeper test_schedule test_prefix_change は152件成功。通常巡回で週次計算が呼ばれず、部分索引が使われることを確認。

### S3 90aa10b019e9022b07543868d841c3dcb9bd115d

test_cost.Weekly で週次・解除の引数未定義、test_cost.Installation でテンプレート不在を再現。結合時に、並行巡回の quota_day 補完や実利用後の追加だけで終了値75となる例、引数の表示、資料不足で終了値1になる例、過去の不備が後続週に及ぶ例も再現し修正。Measurement で競合入力、アンカー順序、圧縮後の連続性、専用ターンへの遅延配送を追加確認した。test_cost test_keeper test_schedule test_window_docs は144件成功。

仮 HOME と偽 launchctl・plutil で README の生成、登録、重複防止、両ラベルの解除と退避を実行した。plistlib で引数と周期を検査。git diff --exit-code a728d7ec64e64dccbd9c9198d52b1d0e34db737f HEAD -- docs/specs/cost com.chemitaro.cache-keeper.plist.template は成功。ファイル移動・改名はなく sem-refactor の実行なし。

### 受け入れ確認

chemitaro/ck-cost の S3 コミットで仮 HOME の python3 -B -m unittest discover -s . -p 'test_*.py' は194件成功（終了値0）。git diff --check 4d4edc289a4d0d13746bc15f6ab3f693108580e3 HEAD は終了値0、git status --short は空。開始時の既存失敗なし。全試験は合成記録と偽 CLI で、実機配備・実際の記録との適合性・実請求額を検証していない。週次と巡回の I/O 競合や確定時の短い書込み競合は残る。

### 仕様レビューの情報指摘と引継ぎ

- P2 観測待ちのまま期限に達した場合も cost_late とする仕様を維持。未実行との区別が必要なため README と評価手引きに登録・終了値・最古の open の照合を明記。
- P2 UUID を特定できない従来形式は誤帰属を避けるため欠測を維持。連続欠測で止まり得る点と調査方法を両文書に記載。旧予約を遡及計上しない。
- P3 標準エラー保存先は追加せず、遅延を台帳に残して読み取り専用 SQL で確認できるようにした。終了値2は JSON の有無と状態で区別する。
- 仕様逸脱なし。Gemini 再送・再回収なし。最終品質ゲート、記録の公開、push、PR、実機への登録は担当外。実機の予約や配送有無は未確認。

## Phase C 最終品質ゲート

2026-12-18、standard、新規キャンペーン cost の第1回で合格。仕様合格コミット `a728d7ec64e64dccbd9c9198d52b1d0e34db737f` と3文書の一致を確認した。基点 `4d4edc289a4d0d13746bc15f6ab3f693108580e3` から合格コミット `90aa10b019e9022b07543868d841c3dcb9bd115d` までの全差分を対象とした。

- Claude Opus 5.5 / medium（anthropic、subscription）は4観点すべて審査完了。P0・P1・P2 は各0件、P3 は1件。結果は `.workbench/final-quality-gate/cost/attempts/01/review.json`。検証と再検証は終了値0。
- P3 は keeper.py の measure_cost が確定済み usage の必須キー欠落を一時的な不足として扱う場合があること。最終的には欠測になるが、欠測と停止の確定が週末から最大24時間遅れる。情報指摘として残した。
- Gemini 4 Neon は共有予約後、doctor が専用ブラウザの窓を一つに特定できず BROWSER_UNAVAILABLE（終了値3）。送信前に予約を解除し、合否担当のみで判定した。仕様レビューの遅着は recover のみ実行し、worktree_changed（終了値20、late=true、follow_up=[]）で未取得。再送なし。
- 仮 HOME で `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check 4d4edc289a4d0d13746bc15f6ab3f693108580e3 HEAD` は順に終了値0、0。manifest.json の検証も終了値0。審査前後の HEAD と作業ツリーの一致を確認した。
- 本体の修正なし。マージ後の配備、別ジョブの登録と実運用での効果確認は統括が行う。
