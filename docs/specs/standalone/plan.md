# cache-keeper の独立配布 — 実装計画

## 順序・依存

既存の本体・試験と配布例を読み取り専用の基準とする。方式は sdd。既存の関数境界と合成試験で差を判定できる。S1 から順に一つずつ検証し、対象ファイルを確認してコミットする。移入前にコメント、例、試験データも目視し、私的情報は最初のコミットにも入れない。作業中も実機の設定や状態を使用しない。

### 移行元の固定

次の5ファイルの SHA-256 を基準とする。所在・Git コミット・相対ディレクトリは非公開の `.workbench/review-records/standalone/source.md` に記録し、統括が記録のハッシュとともに実装・最終検証の各担当に渡す。各担当はその版の各ファイルを読み取り専用で取得し、表と照合する。欠落・不一致なら作業を止めて統括に戻す。S1 と最終ゲートの試験担当は同じ基準で差分と既存25試験の対応を確認し、変更箇所と理由、互換検査結果を記録する。旧資料や私的な所在を公開物・外部審査に含めない。

| ファイル | SHA-256 |
|---|---|
| README.md | `95447e4291fb960b9d52d59d81c03e0016fcf6ab42dce386b18aaed44be768a6` |
| com.chemitaro.cache-keeper.plist.template | `6628f5390bb6f40c3ecb724de596a882371c59e2162db55cafd559339986905f` |
| config.example.json | `963f3a0bd1e03807b0723c96540978f58cc70a943122b28bf278a8c9a46bd655` |
| keeper.py | `a9e238a3cc93f3b34e0e8463b2e94835600e187e1d6793fb8edb2f133d332ff4` |
| test_keeper.py | `8801774205c81e9ec8d848f62d94f76624932db185a53eec9962b4fcc006f686` |

## 実装step

| ID | 振る舞い | 受け入れ条件 | 観測 | 検証 | 完了条件 | レビューの区切り |
|---|---|---|---|---|---|---|
| S1 | 旧版と同じ判断で安全に巡回する | AC1, AC2 | 既存試験と合成 v1 での連続巡回 | T と下記互換検査 | 全試験成功、差分説明済み | いいえ |
| S2 | 指定先だけを使って巡回する | AC3 | main から偽 CLI、DB まで | T と下記引数検査 | 既定値と個別・併用指定が一致 | いいえ |
| S3 | 変更ごとに隔離試験を実行できる | AC5 | workflow とクリーンな作業コピー | T と定義の目視 | 実サービスなしで成功し CI と一致 | いいえ |
| S4 | 配布物から観測を設定し停止できる | AC4 | README の手順と生成 plist | T と下記導入検査 | 手順の照合完了、MIT の LICENSE を確認 | いいえ |
| S5 | 公開候補の混入物を検出できる | AC6 | 全版と検査一覧 | 下記公開前点検と D | 一覧作成、未確認・不適切な混入なし | いいえ |

### S1　互換検査

既存 test_keeper.py と追加の合成試験を先に配置して失敗を確認し、keeper.py、設定例とテンプレートを移す。既存例の相対配置を保ち、テンプレート内のスクリプトは独立した絶対パス用の置換欄にする。旧版の関数との差分を読み、テスト数とケースを突合する。以下は既存試験で不足する分を追加する。

- b の53直前・53・59直前・59、変更した窓、a の180前後、c の負・0・60・欠落、世代と更新の直前変更を検査。まとめと Home、直属待ち、終了、依頼不明、圧縮後の always による定型文送信とコマンド非送信、always と抑止の競合、連続26回、Claude 限定、解除条件の各欠落、11件目の抑止を含める。
- end のない設定、既存 sends・decisions・attempts と JSONL を用意。未確定の照会、同じ更新の再巡回、別の新規送信を偽装し、二重送信なし、入力 ID と時刻、列型・制約・版、JSONL 先頭保持と追記内容を確認。別世代や不一致は誤照合しない。不明な版、排他中、不正な権限でも送信しない。

### S2　引数検査

先に試験で引数未対応を確認し、設計の3引数と CLI の束縛を追加する。既存の --config を維持する。テストではホームと環境を隔離し、実プロセス起動を偽物で捕捉する。設定なし、設定例、送信可能な合成設定、壊れた設定、指定先欠落を比較し、既定への意図しないフォールバックを検出する。

### S3　継続検証

`.github/workflows/tests.yml` に push と pull_request、contents: read、ubuntu-latest、checkout、setup-python（3.12）、T を定義。秘密や有料 API は不要。空の仮ホームとリポジトリの追跡ファイルだけで試す。実際の Actions 起動はこの作業に含めない。

### S4　導入検査

README に目的、前提とバージョン依存、費用、設定全項目と既定値、読み手の準備を含む送信条件、終了値、SQLite v1 と JSONL の意味・権限・保持、未確定時の扱い、試験方法を記す。MIT の標準文と著作権表示（2026 chemitaro）を LICENSE に置き、README に MIT と明記する。

設定例は send=false、owner_log_ready=false、verified=[]。新規利用者向けに既存設定を上書きせず、手動観測、plistlib で Python・keeper.py・設定の絶対パスを埋める生成例、plutil -lint、ユーザーの LaunchAgents への配置、launchctl bootstrap と確認を書く。ラベル com.chemitaro.cache-keeper、-IB、StartInterval 300 を維持する。二重登録禁止。送信停止は send=false を保存して次回以降の観測と未確定照会を継続、完全停止は launchctl bootout と登録解除確認、plist の退避。進行中の送信は取り消せず、台帳は削除しない。仮ディレクトリで生成だけを再現し、plistlib で値と置換残りを検査。登録・停止コマンドは目視検査に限定する。

### S5　公開前点検

1. `git status --short --untracked-files=all`、`git rev-list HEAD`、各版の `git ls-tree -r <sha>` で初期版から全親を含む公開予定ファイルを列挙。作業記録、実設定、DB、ログ、リンク、バイナリを配布しない。作業ツリー外の履歴を取り込んでいないか確認する。
2. 全版で `git grep -I -l -E -e '<分類別の式>' <sha> --` を使う。メール形式、ユーザー・ボリューム固有の絶対パス、鍵・トークン・認証情報、内部課題番号、内部ドメイン・ホスト名、IPv4/IPv6、会話・セッション識別子、ログ断片を分類ごとに検査。終了1は一致なし、検査エラーは未確認。各一意の blob を目視して会話本文、owner-log の内容、内部決定・組織名、調査値、例とコメントも確認する。ファイル名、コミット本文、作者・コミッターも `git log --format=fuller HEAD` 等で確認。公開用の GitHub noreply と公開識別子は用途を確認して個人連絡先と区別する。
3. 仕様と記録も全版で R6 の公開区分に照らす。開発手順の記載や公開用識別子の一致は用途を確認して一覧に理由を残す。非公開の記録本文、個人固有の絶対パス、外部審査の生出力は含めない。
4. `.workbench/review-records/standalone/publication-check.md` に対象 SHA、検査日時、版・ファイル数、分類、方法、件数、判定理由、残件を一覧化。機微な値や原文は転記しない。疑いがあれば公開を止める。履歴に残る場合は履歴の作り直しを独断で行わず管理者に戻す。修正や記録追加のたび公開候補を再点検し、MIT の表示確認と公開判断を別に報告する。

## 関門

- 区切りはなし。最終品質ゲートは開始コミット `28aa4982b25702b189d4c33c0c22e062b3bd2856`（phase_a_base）から S5 完了時の HEAD までの全差分。functional-correctness、requirements-closure、test-adequacy に加えて公開情報の境界と v1 互換を確認する。
- test_commands は以下の順。全単体・結合・テンプレート試験を T に含める。同一 SHA で試験の終了0と審査合格が必要。
  1. T `python3 -B -m unittest discover -s . -p 'test_*.py'`
  2. D `git diff --check 28aa4982b25702b189d4c33c0c22e062b3bd2856 HEAD`
- record_paths は `docs/specs/standalone/report.md` のみ。合格までは `.workbench/review-records/standalone/report.md` に蓄積し、最終合格後に公開可能な記録を一括反映する。非公開の点検一覧は含めない。
- second_opinion は none。merge は owner。公開操作、push、PR 作成は行わない。

## モデルと推論

standard の担当区分に従う。

| 役割 | provider、モデル、推論 | 担当と理由 |
|---|---|---|
| 仕様作成 | codex GPT-6.3 Astra / high | 統括が起動した実績。仕様のみ |
| Phase B impl | codex GPT-6.3 Astra / medium | S1〜S3。試験で確認できる処理・CI |
| Phase B docs | claude Opus 5.5 / medium | S4〜S5。利用手順の執筆と配布資料の点検 |
| 仕様レビュー合否 | anthropic Opus 5.5 / high | review-run。仕様作成と別の提供元 |
| 最終品質ゲート合否 | anthropic Opus 5.5 / medium | review-run。実装は3対2で codex が多数 |

仕様・最終とも通常の追加担当なし。途中コードレビューなし。全レビューの各回に常設の追加担当 google Gemini 4 Neon（review-run、gemini-web、neon、推論指定なし）を並行起動する。追加担当の P0/P1 は修正または根拠を示して反論する。

## rollback

未公開の候補を保留し、失敗した手順を修正・再検証する。稼働環境には変更を加えず、既存データを消さない。

## exit / handoff

各担当はコミット、検証結果、未解決事項、記録のパスとハッシュを引き継ぐ。最終ゲートと点検が済んだ候補を公開判断に戻す。実機とホスト上の CI は未検証として区別する。

## 後続

旧設置の削除と稼働中の launchd の参照先変更は別作業とする。
