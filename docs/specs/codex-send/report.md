## レビュー記録

### 2026-12-18 仕様レビュー

- standard、sdd。要件・設計・計画の合格コミットは `a56c94930efdfef781605419ef90ae709649e184`。基点からの差分は docs/specs/codex-send/ の3文書のみ。git diff --check と作業ツリーの照合は成功した。
- 主審 anthropic Claude Opus 5.5 / high は第1回で合格（終了0、再検証一致）。P0 0件、P1 0件、P2 3件、P3 0件。結果は `.workbench/spec-review/codex-send/round-1.json`。割り込み、日次・週次の費用、停止と再開、本文の非取得を含めて確認した。
- 追加の google Gemini 4 Neon は UI_CONTRACT_MISMATCH で未取得（終了20、not_sent）。キュー終了を確認し再送なし。主審のみで判定した。
- P2 は3件とも情報として記録し、仕様を変更していない。開始・完了の識別子のバイト配置が未詳、全体で未判定1件のため複数会話が同時に窓に入ると取りこぼし得る、初週の有効化時刻は台帳に残らず外部記録に依存する。
- 主審は実機形式を検証していない。仕様担当の読み取り専用標本では、event_msg の payload の type 直後に task_started は turn_attribution の先頭の turn_id、task_complete は root_turn_id、turn_id の順で、いずれも本文の展開なしで完了40件を照合できた。通常送信の経路はヘルプと一覧で確認した。実機送信、実装、配備、初週の運用報告は行っていない。
- 91d2fbb98c68490ef810e19c477bc797d401246c S1 更新基準・同着で失敗後に修正。python3 -B -m unittest test_keeper test_window_docs test_codex_send は79件成功。開始時は計画の2コマンド成功（260件）。
- 93b12814e9aa857616b1976fd2c25f2906c2ac7d S2 codex_delivery 未実装、重複リンク受理、旧53分 fixture の失敗を修正。python3 -B -m unittest test_codex_send test_measure_codex は26件成功。P2 配置は標本の行頭順のみ扱い、違えば不明。実機未検証。
- ed8badfc6310fbd320de54183cf87e8b7b57bf36 S3 provider 列なしと移行比較の失敗を修正。python3 -B -m unittest test_codex_send test_keeper は71件成功。P2 同時未判定は全体1件に制限し、窓を逃しても追送しない。
- 8ea2f221f7ee7647905a2c26df3163c33904aaf7 S4 週次の codex 欠落・設定不正の終了1を修正。python3 -B -m unittest test_cost test_codex_send は66件成功。週越し、境界、競合、独立解除を含む。
- cf9cb21806e742d90543770a739f23bf4fb28b79 S5 予約なし、直前追記・日界で予約、race を実作業扱い、観測で本文照会の失敗を修正。python3 -B -m unittest test_codex_send test_keeper test_cost test_schedule test_compact は186件成功。fake のみ。
- 4977ffabcdc48237ba136ce8be646c6fd85ffc40 S6 既定キー欠落と従来の窓の説明試験の失敗を修正。python3 -B -m unittest test_codex_send test_window_docs test_measure_agy test_measure_codex は80件成功。P2 初週の起点は外部に記録し、不明時には推定しない。
- 61dd967136531476c669b238e729411109a8202c S6 後の回帰対応。全体289件中3件が旧窓・旧列の期待で失敗し、無送信検査を保って更新。python3 -B -m unittest test_prefix_change は50件成功。
- 639f0bd164c1282f75d9c61c14b02f4d32336cfc S2・S4 追加検証で後続の通常利用があると未配送が不明になる例と、race で未対応区間を飛ばす例が失敗。両方を修正し python3 -B -m unittest test_codex_send test_cost test_measure_codex は102件成功。

### Phase B 完了

- chemitaro/ck-codex-on の HEAD は 639f0bd164c1282f75d9c61c14b02f4d32336cfc。各ステップと追加対応で git diff --cached --check、git-autocommit、git rev-parse HEAD HEAD^、git status -sb を確認。移動・改名なし。
- 仮ホームで python3 -B -m unittest discover -s . -p 'test_*.py' は292件成功（終了0）。git diff --check 6d2941b5d01e1b338869c9ac1c50d800217e6680 HEAD は終了0、git status --short は空。仕様と両測定スクリプトは合格時から変更なし。
- 試験は合成データと fake CLI のみ。実機の受付、応答、実データでの照合と巡回時間、便益は未確認。配備と12月23日・初週報告は運用者の後続作業。最終品質ゲート、push、PR は未実施。Gemini の再送なし。

### Phase C 最終品質ゲート

- main の進行に伴い、計画の旧基点 6d2941b を a272e168b1272b12b9f4f5aa6666974d31a2e478 に更新して評価した。統合時に初週報告と手動測定の DB 読取時点を両方残した。仕様3文書は合格時と同一。
- 合格コミットは 002be2a2164396f6a3240848b0287d34b647b37e。standard、初回で全4観点の確認完了。主審 anthropic Claude Opus 5.5 / medium、終了0。P0・P1・P3 は各0件。
- P2 は FQG-weekly-config-exit の1件。Codex 未導入でも週次ジョブの設定不正時の終了値が1から64に変わる。手引きは64を記載している。情報として残し、修正なし。
- 追加の Gemini 4 Neon は UI_CONTRACT_MISMATCH で未送信（終了20）。仕様側も recover で遅着なしを確認。再送なし。
- 統合時の合成試験は296件成功。合格コミットで `python3 -B -m unittest discover -s . -p 'test_*.py'` と `git diff --check a272e168b1272b12b9f4f5aa6666974d31a2e478 HEAD` は順に終了0、0。実機の効果と巡回時間は配備後に統括が確認する。
