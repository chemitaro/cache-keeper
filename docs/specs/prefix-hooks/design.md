> 2026-12-19 の全 chat 化と 12-20 の簡素化で置き換え済み

# hooks だけの編集で起こしを保留しない — 設計

## 除外の根拠

2026-12-18 に Claude Code 公式文書で次の点を確認した。

- [Extend Claude Code の Context cost by feature と Hooks の説明](https://code.claude.com/docs/en/features-overview#context-cost-by-feature)では、hooks は発火時に主会話の外で動く。既定で主会話に読み込むものはなく、実行結果がメッセージとして追加された場合にコンテキストを使う。
- [Hooks reference](https://code.claude.com/docs/en/hooks#userpromptsubmit)では、設定はイベントに対応する処理を定義し、例えば UserPromptSubmit は送信時に追加の文脈を渡したり、処理を止めたりできる。
- [How Claude Code uses prompt caching](https://code.claude.com/docs/en/prompt-caching#how-the-cache-is-organized)では、通常の継続時は新しい内容を末尾に加え、既存の先頭と一致する部分を再利用する。

従って、設定の定義自体は主会話のシステム指示・ツール定義・既存メッセージに含まれず、その編集だけで既存の先頭が変わったとは判定しない。A2 で懸念した追加の文脈は実行時の効果である。hook が別の設定を書き換えるなどの副作用や、次の要求のキャッシュ命中まで保証しない。特定のイベントや async だけに絞る理由はなく、ファイル全体を除外すると権限変更まで見落とす。

## 比較処理と境界

1. `keeper.py` の `settings_digest` は通常ファイルの同一性を確認し、従来どおり全体を JSON オブジェクトとして読む。全階層の重複キー・非有限数の拒否、読取前後と走査末の検査を残す。
2. 読取検査後、`canonical` に渡す直前に最上位の完全一致キーを `data.pop("hooks", None)` で除く。値の型を問わず、欠落していてもよい。hook のスキーマ検証は加えない。`spinnerTipsEnabled` の真偽値判定、他の階層のキー、配列順・型・数値表記の比較は維持する。空オブジェクトにも要約があり、不在とは異なる。
3. `prefix_changes` の4位置で同じ関数を使う。`observe_setting` は同じ要約なら実測 mtime を更新しても比較用の `changed` を据え置く。初見は mtime、新規出現・削除・リンク切替は既存の処理に従う。履歴が空のときの初見と、比較無効時の時刻検査を区別する。
4. `check_prefix` は既存の履歴と `PrefixProof.contents` の両方にこの要約を使う。前回から残る変更、十分な再読の証拠と直前の再照合、変更・検査不能の優先順はそのまま。関数の引数・戻り値、CLI、台帳、ログを変えない。README の通常設定4か所の説明に除外条件と初見の限界を明記する。

## 検証の方法と要件との対応

`test_prefix_change.py` の一時ディレクトリと合成履歴を使う。各独立例は履歴とファイルを初期化し、連続観察では同一の履歴・会話・描き直し基準 T を使う。十分な再読を示す usage は与えない。

|要件と条件|観測点と操作|期待結果|
|---|---|---|
|R1・AC1|Settings の `inspect_settings` で mtime = T の通常ファイルを観測し、T より後に順に合成の command hook を追加、async を削除、hooks を削除。4位置を個別に試す。真偽値の表示設定との同時編集も試す。|毎回保留なし。|
|R2・AC2|同じ手順で hooks と `permissions.deny` を同時変更し、続いて hooks のみ変更。別例で別ファイルの変更、`x.hooks`、`Hooks`、`spinnerTipsEnabled` の数値への変更を各々組み合わせる。|各変更と未解消の再保存で `prefix_changed`。|
|R1・R2・AC3|Patrol の直前検査の例に倣い、履歴を有効にして候補判定後、再検査前に安定した通常ファイルを更新。判断行、偽の送信回数、試行・窓の予約を照合。|hooks のみなら wake・1回。権限差もあれば none・observe、理由は `prefix_changed`、予約・配送なし。|
|R3・AC4|hooks 内に重複キー、非有限数を入れた例を個別に試す。hooks だけのファイルを T より後の初見、観測済みからのファイル削除、`prefix_recheck=false` での更新に分ける。既存のリンク・再読・不安定な読取の試験も維持する。|検査不能は `prefix_unknown`、後の3例は `prefix_changed`。README と差分で範囲・互換性を確認。|
