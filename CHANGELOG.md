# Changelog

このプロジェクトの主な変更を、新しい順に記録します。
過去の履歴は Git のコミットと `pyproject.toml` のバージョン変更から整理しています。
日付はリリース公開日ではなく、該当変更のコミット日です。
同じバージョンのまま追加された変更も、そのバージョンの項目に含めます。

## Unreleased

### 変更（互換性なし）

- 設定ファイルの形式を `2.0.0` にし、後に作った tkn_img_note などの CLI と同じ
  `sources`・`genai_profiles`・`generation` の区分にそろえました。`1.0.0` の設定は読まず、
  移し先のキーをエラーで示します。移し方は README の「設定を 2.0.0 に移す」にあります。
  ノート・取得データの形と保存場所は変わらないため、作り直しは要りません。
  - 保存先は `sources.<名前>` の `raw.dir`・`source_notes.dir`・`summary_notes.dir` にまとめます。
    コマンドは `--source <名前>` で選び、省略時は `default_source`、それもなければ唯一の source を使います。
    source が1つもなければ、これまでの既定と同じ `~/.tkn/youtube_note_pipeline/data/` を使います。
  - 実行レポートの保存先 `reports_root` は `state_dir`（既定 `~/.tkn/youtube_note_pipeline/state`）に替わり、
    その下の `reports/` に保存します。既定の場所は変わりません。
  - 生成AIの接続（provider・model・推論の強さ・待機上限）は、この CLI の `genai_profiles` に書きます。
    tkn-genai-bridge の設定ファイル（`~/.tkn/genai_bridge/config.yaml`）は読まなくなり、
    Bridge を別に入れて設定する手順も要りません。Bridge は、依存として固定したライブラリとしてだけ使います。
    接続の設定が他のツールと共有の設定に分かれていると、この CLI だけでは接続先が決まらず、
    設定を読み違えやすかったためです。
  - `generation.active_profile` は `generation.default_profile` に、`generation.summary_profile` は
    `generation.profiles.<名前>.prompt_profile` に、`bridge_profile` は `genai_profile` に替わりました。
    `overrides` はなくなり、接続の値は `genai_profiles` に書きます。
  - 設定ファイルの相対パスは、コマンドを実行したフォルダではなく、その設定ファイルのフォルダを基準にします。
  - `schema_version` のない設定ファイル、重複した YAML のキー、`--config` で指定した存在しないファイルを、
    読み飛ばさずにエラーにします（YAML のマージキー `<<` は使えます）。設定のエラーには、そのファイルのパスを示します。
  - 1つのファイルは、別のファイルで定義した `genai_profiles` の一部の項目だけを書き換えられます。
    provider と固有の設定の組み合わせは、統合した後に検証します。
- 既定の生成AIを、Codex CLI の GPT-6.2 Sol（`genai_profiles.codex-gpt62sol`、待機上限1800秒）にしました。
  これまでは Bridge の `codex-default`（Codex CLI の既定モデル、待機上限300秒）でした。
  モデルが変わっても、既存の要約は再生成しません。
- CLI オプションの `--raw-root`・`--source-root`・`--summary-root`・`--reports-root`・`--bridge-profile`・
  `--summary-profile` をなくし、`--source`・`--state-dir`・`--genai-profile`・`--prompt-profile` を足しました。
  `--profile`・`--model`・`--provider-timeout-seconds` は残します。
- `config list` は、統合した設定（`values`。すべての source と `genai_profiles` を含む）に加え、
  このコマンドで使う source・保存先・生成プロファイル・接続先（`selected`）と、それぞれの決定元（`selected_from`）を表示します。
  要約プロファイルの来歴は `values.summary_profile_details` から `prompt_profile_details` に移りました。
  source を選べないときも設定を表示し、`selection_error` に理由を示します。

## 0.4.0 — Unreleased

### 変更

- tkn-genai-bridge を 0.10.0（9cf534e）から 27ac8e4（0.11.0）に更新。
  Claude Code で生成するたびに `~/.claude/projects` へ空のフォルダが増えないようにし、
  強制終了で残った一時フォルダは次の実行の最初の生成で消します。以前の版の Bridge が残したフォルダは消しません。
- 全コマンドの既定の標準出力を、人向けの `key=value` 一覧へ統一。
  機械処理用 JSON は `--json` で表示。件数・対象・全体結果を追加。
- `--json` はコマンドの前後と多段コマンドの各階層で指定可能。
  引数エラー（2）、設定・処理失敗（1）、中断（130）も選択した形式で返します。
- `migrate-notes` の変更なし・対象外の明細は既定で件数へ集約。
  保存して適用する計画の取得には `--dry-run --json --full-output` を指定してください。

### 出力とログ

- `--quiet` / `--verbose` はログ量だけを制御し、出力形式や最終結果の有無を変えません。
- 副作用、dry-run、成功・失敗の判定、既存の終了コード、Python API、
  保存する manifest・ノート・JSON レポートは維持。CLI の表示形式を選ぶだけで成果物は変わりません。
- 現在の出力契約は [CLI 出力仕様](docs/cli-output.md) に記載。

## 0.3.8 — 2026-10-07

- ノート生成日時を `created` に変更。旧 `date` の読み込みに対応。
- YAML の日時をダブルクォート、Windows パスをシングルクォートで出力。
- 既存日時の表記・精度を保持。テンプレートを日本語 1.3・英語 1.4 に更新。

## Unreleased — 0.3.6

### 変更

- `config show` を `config list` に変更。既定では `git config --list` のような
  `key=value` 形式で表示し、`--json` で従来の JSON 項目と追加情報を取得できます。
  各設定値の決定元、source と effective の schema version、migration の有無を表示。

- 日本語テンプレートを 1.2 に更新し、5つの見出しを日本語化。
  既存ノートの見出しだけを日本語化した場合も、生成時の来歴を保持して検証可能。

- 日本語・英語の要約プロンプトをそれぞれ 2.4・1.4 に更新。
  本題と関係のないプロモーションやセミナー案内を全項目から除外し、
  本題に必要な説明と宣伝が混在する場合の扱いを明確化。

- `tkn-genai-bridge` を 0.7.0 から 0.10.0 に更新し、依存コミットを固定。
  本CLIの要約入力は引き続き字幕テキストのみで、画像入力は使用しません。

### 削除

- `generation` 配下を使わない旧設定の互換読み込みと、README の設定移行手順を削除。

- 既存ノートの節順を変更する `reorder-notes` コマンドを削除。
  新規要約の Conclusion を先に置く構成と、旧形式の検証対応は維持。

### ドキュメント

- `CHANGELOG.md` を追加。

## 0.3.5 — 2026-09-26

### 変更

- 日本語・英語の要約テンプレートを、Summary → Conclusion → Key points →
  Structuring (from abstract to concrete) → Technical terms の順に変更。
- 節の抽出と検証を更新し、旧テンプレートの来歴を検証しながら新しい節順にも対応。
- README を用途、クイックスタート、保存データ、コマンド・設定の説明に沿って再整理。

### 追加

- AI による再生成を行わず、バックアップ付きで既存要約の節を並べ替える
  `reorder-notes` コマンドを追加（0.3.6 で削除予定）。

## 0.3.4 — 2026-09-25

### 修正

- 原語字幕と翻訳字幕の判別・選択を改善し、自動字幕の言語バリエーションに対応。

## 0.3.3 — 2026-09-25

### 変更

- 字幕取得を yt-dlp のダウンロード処理に統一し、メタデータ取得と同じセッションの
  Cookie、HTTP ヘッダー、ブラウザー偽装設定を引き継ぐように変更。
- 依存関係を `yt-dlp[curl-cffi]>=2026.8.19` に更新。

### 修正

- 取得した字幕を JSON3 として検証してから保存。
- 取得失敗時に処理段階と取得済みメタデータを保持し、HTTP 429 の案内を改善。

## 0.3.2 — 2026-09-25

### 修正

- サムネイル URL を動画 ID から組み立てる標準形式に統一。

## 0.3.1 — 2026-09-25

### 変更

- 生成AIの呼び出しを `tkn-genai-bridge` に統合し、プロバイダーと生成設定を拡張。
- README を日本語の `README.md` に集約。

### 追加

- インストール済みのバージョンを表示する `--version` オプションを追加。

## 0.2.0 — 2026-09-25

### 追加

- 書き込み系コマンドに、ファイル保存・データ取得・AI 呼び出しを行わない
  `--dry-run` を追加。
- ノートの妥当性と要約プロファイルの新旧を確認する `status` コマンドを追加。
- バックアップ付きで既存ノートを移行する `migrate-notes` と、確認済み計画を適用する
  `--apply-plan` を追加。
- Codex 実行のタイムアウト設定と、タイムアウト時の診断情報を追加。

### 変更

- 要約テンプレートと出力スキーマの契約を管理し、履歴に基づく検証に対応。
- 要約の `description` を生成AIの出力項目から外し、Conclusion から設定する方式に変更。
- `build-source` と `build-summary` で `--force` を利用可能に変更。

## 0.1.0 — 2026-07-25〜2026-08-12

### 追加

- YouTube の字幕・動画情報の取得、raw の保存、文字起こしノートと要約ノートの生成。
- 保存済みデータの取り込み、ノートの検証、実行レポート、設定の初期化・表示。
- カスタム要約プロンプト、日本語・英語の要約プロファイル、テンプレートと出力スキーマ。
- 取得済み字幕と対応ノートを確認する `list` コマンド。
- 生成AIの失敗時の診断ログと、読みやすい JSON 出力・進捗表示。

### 変更

- CLI 名を `youtube-notes` から `tkn-youtube-note` に変更。
- 要約の Frontmatter、ファイル名、構造化・結論の生成指示を改善。
- 設定・データ・キャッシュの保存先と、インストール手順を整理。

### 修正

- 動画 URL のプレイリスト情報など、動画識別に不要なパラメーターを正規化時に除外。

### 削除

- GitHub Actions の CI ワークフローを削除。
