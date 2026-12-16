## レビュー記録

2026-12-16、standard、spec-review。対象は docs/specs/standalone の要件・設計・実装計画。以下の結果は .workbench/spec-review/standalone/ を基準に示す。

- 初回 22728012e2bf0b49ac02febbcb936e9775c98bab。Opus 5.5 / high は round-1.json（P1 2件、P2 1件、P3 0件）、Gemini 4 Neon は gemini/spec-1.json（P1 2件、P2/P3 0件）。移行元の固定、公開範囲、圧縮後の送信条件を明文化した。初回の P2 は Python 3.10 の直接検証が CI にない点。
- 合格 7b4b225b110239059fc71c0d2a60aa301b6aead2。Opus 5.5 / high は round-2.json、Gemini 4 Neon は gemini/spec-2.json。両方とも検証済み pass、各 P0/P1/P2/P3 0件。初回の P2 は情報として残る。

## Phase B 実装記録

開始時 7b4b225 の T は未配置で0件（終了5）、D は終了0。指定記録2件と固定版5件の SHA-256 はすべて一致。

### S1 互換検査

- 本体と設定例は固定版の SHA-256 と一致し、判断・送信・記録関数の差分なし。plist は独立配置のためスクリプトと設定の欄を __KEEPER__ と __CONFIG__ に変更した。
- test_keeper.py は架空の bot 名に統一し、合成環境を TickFixture として共有。旧25件は bot 名を正規化した ast.dump で全件一致。追加6件で窓のミリ秒境界、直前の世代・更新、依頼不明、圧縮と抑止・c=0、状態拒否、既存 v1 からの連続巡回を検査。
- python3 -B -m unittest test_keeper.Compatibility.test_window_milliseconds は移入前のモジュール存在検査で1件失敗し、移入後1件成功。移入前の暫定検査を通常の import に戻し、T は31件成功。旧版に対する不具合修正はない。
- コミット 28a3084ae0d905d18f75898bf0285ddcc48e44d1。

### S2 引数検査

- 本体の旧版との差分は main の3引数、既定値を保つパス選択と partial、orca の実行ファイルのキーワード引数と定数のみ。既存の設定不正試験の子プロセスも仮 HOME に限定。
- python3 -B -m unittest test_keeper.Main.test_custom_cli、同 test_custom_database、同 test_custom_state は各引数追加前に argparse が未認識で終了2、個別追加後に各1件成功。手動・定期相当・併用・異常時を含め T は37件成功。git diff --cached --check 成功。

- コミット 9d6e2477e96da65376b15b6bdeffdf185a6cf5e5。

### S3 継続検証

workflow の起動条件・権限・環境・コマンドを目視照合し、git checkout-index で追跡ファイルだけを展開して空の仮 HOME で T を実行する。

- push、pull_request、contents: read、ubuntu-latest、checkout、setup-python 3.12、T の一致を確認。git diff --cached --check 成功。Python 3.12.6 で追跡ファイルのみのコピーと作業ツリーで各37件成功、仮 HOME は終了後も空。実サービスおよびホスト上の CI は未検証。
- コミット 8d3f603282555d63c783d3eca8c67a48a94678a7。S1〜S3 の各コミット後に親 SHA、ブランチ、作業ツリーが clean であることを確認。

### S4 導入検査

担当は Phase B docs（claude Opus 5.5 / medium）。開始時 8d3f603、report.md と source.md の SHA-256 は依頼書の値と一致。移行元は参照していない。

- README.md を新規に書き、目的、前提とバージョン依存、費用、設定全キーと既定値、引数と既定の場所、送信条件（読み手の準備を含む）、終了値、導入（手動観測、既存設定を上書きしない配置、plistlib による生成と plutil -lint、二重登録の確認、bootstrap と print）、停止の二段階、SQLite v1 と JSONL の意味・権限・保持、未確定の扱い、試験方法を記した。LICENSE に MIT の標準文と Copyright (c) 2026 chemitaro を置き、README に MIT を明記した。
- test_keeper.Distribution の3件を先に追加し、README と LICENSE の不在で3件とも失敗（FileNotFoundError）することを確認した後、追加して3件成功。README の生成手順をそのまま仮 HOME で実行し、設定がなければ失敗、ある場合は Label・-IB・StartInterval 300・絶対パス3つ・置換残りなしを plistlib で確認、再実行は失敗して既存の生成物を変えない。
- 仮 HOME で README の設定配置・生成手順を実行し plutil -lint は OK。README の台帳の読み方の例を合成 v1 台帳に対して実行し終了0。launchctl の登録・停止は目視に限定し、実行していない。
- T は40件成功、D は終了0。
- コミット 4f83e71b（4f83e7163d82de00d93d982ae025d9ff347719ad）。親 8d3f603、作業ツリー clean。

### S5 公開前点検

- 対象 HEAD 4f83e7163d82de00d93d982ae025d9ff347719ad と祖先7版、一意の blob 17。計画の手順1〜4で列挙、分類別の git grep（検査エラー0）、目視、作者・コミット本文、仕様の R6 区分を確認。一覧は .workbench/review-records/standalone/publication-check.md（SHA-256 dad55ef8184fc9b32598ec9ccd37626bb7947b961c9ea85d1d7e3f638e384738）。
- 判定：未確認・不適切な混入なし。メール、固有の絶対パス、内部課題番号、IP は0件。その他の一致は公開 ID、合成値、公開 DTD、動作仕様と開発手順の語。残件は HEAD の祖先にない refs/orca/checkpoints/ の3件で、公開時に送らないこと。
- 公開物の変更がないため S5 のコミットはない。T は40件成功、D は終了0、git status は空。

## 最終品質ゲート

2026-12-16、standard、campaign standalone。範囲は 28aa4982b25702b189d4c33c0c22e062b3bd2856..4f83e7163d82de00d93d982ae025d9ff347719ad の全差分。観点は functional-correctness、requirements-closure、test-adequacy、compatibility-regression と、公開情報の境界・v1 互換の確認事項。以下の結果は .workbench/final-quality-gate/standalone/ を基準に示す。

- attempt 1、4f83e7163d82de00d93d982ae025d9ff347719ad。合否担当 Opus 5.5 / medium は attempts/01/review.json（検証済み pass、coverage 完全、P0/P1/P2/P3 0件）。
- 追加担当 Gemini 4 Neon は初回の枠待ちが 300 秒の上限で未取得となり（attempts/01/gemini-not-obtained.md）、1回やり直して同じ 4f83e71 で取得した。gemini/attempt-01r.json（検証済み pass、coverage 完全、P0/P1/P2/P3 0件）。
- T は終了0（40件成功）、D は終了0（attempts/01/tests/manifest.json）。
- 修正なし。公開物が変わらないため公開前点検の再実施は不要。合格コミットは 4f83e7163d82de00d93d982ae025d9ff347719ad。
