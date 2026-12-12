# Tkn YouTube Note Pipeline — YouTube 動画の字幕から要約ノートを作る CLI

`tkn-youtube-note` に YouTube 動画の URL を1つ渡すと、字幕を取得して保存し、生成AIで要約した Markdown ノートを作ります。

- **何が得られるか**：論点別に整理された要約ノートと、字幕全文を読みやすく整えた文字起こしノート。要点には動画の該当時刻へのリンクが付くので、元の発言をすぐ確認できます。
- **何を使うか**：字幕の取得に [yt-dlp](https://github.com/yt-dlp/yt-dlp)、要約に生成AI（既定は Codex CLI の GPT-6.2 Sol。Claude Code・GitHub Copilot・Ollama・Azure OpenAI なども選択可）。字幕のない動画や、字幕の誤りが気になる動画は、有効にすれば、別の CLI の [tkn-audio-transcriber](https://github.com/tuckn/tkn_audio_transcriber) で音声を文字起こしして、字幕の代わりに使えます。
- **言語**：要約は既定で日本語。設定またはオプションで英語にも切り替えられます。

> [!NOTE]
> 動作確認は Windows のみです。本文のパスも Windows 形式で記載しています。

初めて使う場合は「[できること・できないこと](#できることできないこと)」で用途に合うかを確かめ、「[クイックスタート](#クイックスタート)」または「[セットアップ](#セットアップ)」から「[基本的な使い方](#基本的な使い方)」まで進めてください。
コマンド・設定・エラーへの対処は、「[コマンドリファレンス](#コマンドリファレンス)」以降を必要なときに参照してください。

## できること・できないこと

### 要約ノートの形

要約ノートは、Frontmatter（ノート先頭の YAML メタデータ）・タイトル・元動画への参照に続き、次の5節で構成されます。
上から順に「全体像 → 結論 → 根拠 → 構造 → 用語」と、必要な深さまで読み進められる並びです。
1〜3節は、前の節を読んだ人に向けて書き、前の節の主張・理由・例を繰り返しません。

1. `Summary`：動画の主張と、それを導く主な理由（2〜3文。20秒ほどで読める長さ）
2. `Conclusion`：その主張から話し手が引き出す判断・行動と、それが成り立つ条件・限界
3. `Key points`：要約と結論の根拠になる、具体的な事実・数値・仕組み・例（時刻リンク付き）
4. `Structuring (from abstract to concrete)`：抽象から具体への構造化（全体の詳しい整理。1〜3節の主張・根拠も、文脈ごと含みます）
5. `Technical terms`：用語の解説

Frontmatter の `description` は、`Conclusion` の冒頭から作ります。

次は構成を示すための抜粋例です（実際の生成結果ではありません）。`<video-url>` は元動画の URL です。

```markdown
## 1. Summary

バックアップは、保存できただけでは役に立たず、必要なときに戻せて初めて意味があると動画は主張する。
保存の成功と復元の成功は別の事柄で、復元は試さなければ確かめられないためだ。

## 2. Conclusion

バックアップの運用では、保存の成否ではなく、定期的に復元を試して戻せたかを確認の基準にするよう勧める。
ただし、すべてを毎回戻す必要はなく、重要なデータから順に試せばよいという。

## 3. Key points

- [2:10](<video-url>&t=130s) 保存は毎日成功と記録されていたのに、復元に使う鍵を失っていたため戻せなかった事例を挙げる。
```

### 処理の流れと保存されるもの

`ingest` コマンドを1回実行すると、次の3段階を順に実行します。生成AIを使うのは最後の要約作成だけです。

```mermaid
flowchart LR
    URL["動画 URL"] --> Acquire["① 字幕と動画情報を取得"]
    Acquire --> Raw[("取得データ<br>raw")]
    Raw --> Source["② 文字起こしノートを作成"]
    Source --> SourceNote[("文字起こしノート<br>source")]
    SourceNote --> Summary["③ 生成AIで要約"]
    Summary --> SummaryNote[("要約ノート<br>summary")]
```

| 保存されるもの             | 内容                                                                                   | 役割                                                         |
| -------------------------- | -------------------------------------------------------------------------------------- | ------------------------------------------------------------ |
| 取得データ（raw）          | 動画情報 JSON、字幕 JSON3、取得条件とハッシュを記録した `manifest.json`                | ノートを作り直すための原本。上書きせず取得のたびに追加保存   |
| 文字起こしノート（source） | 字幕全文を時刻付きの段落に整えた Markdown                                              | 人が読むための全文。要約の入力にもなる                       |
| 要約ノート（summary）      | 生成AIが整理した Markdown                                                              | 主な成果物。元動画と文字起こしノートへの参照を持つ           |
| 実行レポート               | 各段階の結果・作成ファイルの場所・失敗理由を記録した JSON                              | 失敗時の調査と再開の手がかり                                 |

3段階を分けて保存しているのは、途中で失敗しても完了した段階から再開でき、YouTube に再アクセスせずにノートを作り直せるようにするためです。

### 対応範囲

| 項目       | 対応                                                                                                           | 非対応                                               |
| ---------- | -------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| URL        | `youtube.com/watch?v=...`、`m.youtube.com/watch?v=...`、`youtu.be/...`（`t`・`list` などのパラメーターは無視） | `/shorts/...`、`/live/...` の直接指定                |
| 対象数     | 1回の実行で1本                                                                                                 | プレイリスト・チャンネル一括取得、常駐監視           |
| 字幕       | YouTube の字幕（手動・自動）。有効にすれば、字幕のない動画や、字幕のある動画でも、音声認識の結果（[字幕のない動画](#字幕のない動画を音声認識で要約する)・[字幕のある動画](#字幕のある動画を音声認識で要約する)）。音声認識の結果の固有名詞・用語は、生成AIで直せる（[生成AIで直す](#音声認識の結果を生成aiで直す)） | YouTube の字幕の誤りの補正、言い回し・句読点の整え |
| 要約の根拠 | 動画タイトル・URL・字幕全文（または音声認識の全文）                                                            | 映像の解析、話し方・声の調子の解析                   |
| 長さ       | 選択したモデルが一度に扱える量まで                                                                             | 長い動画を分割して要約する処理                       |

動画本体はダウンロードしません。字幕を取得できなかった場合、要約までは進みません。
ただし、音声認識を使うとき（選べる字幕が1つもない動画で音声認識を有効にしたとき、または `--transcribe-audio-always`・`audio_transcription.when: always` のとき）だけ、音声だけをダウンロードして文字起こしします。

## クイックスタート

[uv](https://docs.astral.sh/uv/) と、認証済みの [Codex CLI](https://github.com/openai/codex) がある前提の最短手順です。

```shell
# 1. インストール（リポジトリのフォルダで実行）
cd "C:\path\to\tkn_youtube_note_pipeline"
uv tool install .

# 2. 設定ファイルを作成
tkn-youtube-note config init

# 3. 通信せずに実行計画だけ確認
tkn-youtube-note ingest "https://www.youtube.com/watch?v=<video-id>" --dry-run

# 4. 実行して要約ノートを作成
tkn-youtube-note ingest "https://www.youtube.com/watch?v=<video-id>"
```

最後に表示される一覧の `path` が要約ノートの場所です。
`config init` で作った設定では、保存先は `~/.tkn/youtube_note_pipeline/data/` 以下です（`~` はユーザーのホームフォルダ）。

> [!IMPORTANT]
> 手順4では、動画タイトル・URL・**字幕全文**が生成AIの接続先へ送信されます。利用するサービスの料金や利用枠を消費する場合があります。

## セットアップ

### 必要なもの

- Python 3.11 以上と [uv](https://docs.astral.sh/uv/)
- 要約に使う生成AIの利用環境（既定は認証済みの Codex CLI）
- 字幕付きの YouTube 動画

### インストール

```shell
cd "C:\path\to\tkn_youtube_note_pipeline"
uv tool install .
tkn-youtube-note --version
```

バージョンが表示されればインストール完了です。コマンド一覧は `tkn-youtube-note --help` で確認できます。

### 設定ファイルを作成する

```shell
tkn-youtube-note config init
```

`~/.tkn/youtube_note_pipeline/config.yaml` が作成され、その絶対パスが `path=...` と表示されます。
すでに同じ内容のファイルがあれば `unchanged`、編集済みのファイルがあれば上書きせずにエラーで停止します（手元の編集は保護されます）。

### 生成AIの接続先を設定する

生成AIへの接続は、共通ライブラリ [tkn_genai_bridge](https://github.com/tuckn/tkn_genai_bridge)（以下 **Bridge**）を通して行います。
Bridge はこの CLI の依存として一緒にインストールされます。Bridge を別にインストールしたり、Bridge の設定ファイル（`~/.tkn/genai_bridge/config.yaml`）を作ったりする必要はありません。
接続先とモデルは、この CLI の設定ファイルだけで決まります。Bridge の設定ファイルがあっても読みません。

**既定は Codex CLI の GPT-6.2 Sol です。** 認証済みの Codex CLI があれば、設定を変えずに使えます。

接続は、設定ファイルの次の2つの節で決めます。

| 節                    | 決めるもの                                                         | 例                                 |
| --------------------- | ------------------------------------------------------------------ | ---------------------------------- |
| `genai_profiles`      | 接続先（provider）・モデル・推論の強さ・待機上限                   | `codex-gpt62sol`、`claude-default` |
| `generation.profiles` | どの接続先と、どの要約プロファイル（言語・構成）を組み合わせるか   | `default`                          |

別の接続先を既定にする例（Claude Code）です。

```yaml
# ~/.tkn/youtube_note_pipeline/config.yaml（一部）
genai_profiles:
  claude-default:
    provider: claude-code
    model: null                     # null は CLI 側の既定モデル
generation:
  default_profile: claude           # 既定で使う生成プロファイル（下の profiles のキー）
  profiles:
    default:
      genai_profile: codex-gpt62sol
      prompt_profile: default-ja
    claude:                         # この CLI 内での呼び名（任意の名前）
      genai_profile: claude-default # genai_profiles のキー
      prompt_profile: default-ja
```

- `genai_profiles` の各項目は、Bridge の接続プロファイルと同じ書き方です（[Bridge の設定仕様の共通項目](https://github.com/tuckn/tkn_genai_bridge/blob/27ac8e48c8038ee86e029f5b845cd41f6da121af/docs/reference/configuration.md#共通項目)）。トークンやパスワードは書けません。CLI の接続先は、その CLI の既存のログインを使います。
- `generation.profiles` のキー（`default`、`claude`）は、この CLI の中だけで使う名前です。1回だけ変えるときは `--profile claude` のように指定します。
- 要約プロファイル（`prompt_profile`）は、接続先とは関係なく要約の言語と構成を決めます。[要約の言語と構成](#要約の言語と構成)を参照してください。

### 保存先を変える（任意）

保存先は `sources` の節に、名前を付けてまとめます。`config init` で作った設定には、`youtube` という source があります。
たとえば要約ノートだけを Obsidian Vault などに置きたい場合は、`summary_notes.dir` を書き換えます（他の項目はそのまま残します）。

```yaml
sources:
  youtube:
    summary_notes:
      dir: 'C:\path\to\vault\YouTube'
```

- 相対パスは、その設定ファイルのフォルダを基準にします。
- 保存先の組を複数持つときは、source を足して `--source <名前>` で選びます。省略時は `default_source`、それもなければ唯一の source を使います。

### 設定を確認する

```shell
tkn-youtube-note config list
```

既定では `git config --list` のように、1行に1つの `key=value` を表示します。
この操作は読み取り専用で、生成AIの呼び出しや通信、設定・state・cache・レポートの作成・更新は行いません。
Windows のパスは引用符や二重の backslash を付けず、そのままコピーできます。
入れ子のキーは `.`、配列の要素は `[0]` などで表示し、空の配列・mapping は `[]`・`{}`、
boolean は `true` / `false`、未設定値は `null` と表示します。改行などの制御文字は escape します。

```text
values.sources.youtube.summary_notes.dir=C:\path\to\vault\YouTube
values.generation.default_profile=default
values.genai_profiles.codex-gpt62sol.model=gpt-6.2-sol
selected.source=youtube
selected.genai_profile=codex-gpt62sol
winning_sources.generation.default_profile=built-in defaults
effective_schema_version=2.3.0
```

自動処理で JSON が必要な場合は、次のように指定します。

```shell
tkn-youtube-note config list --json
```

主な見どころは次のとおりです。どちらの形式でも secret は表示せず、ログは標準エラーへ出します。

| キー                       | 確認すること                                                                                |
| -------------------------- | ------------------------------------------------------------------------------------------- |
| `values`                   | 読み込んで統合した設定（すべての source・`genai_profiles`・`generation`）                   |
| `selected`                 | このコマンドが使う source と保存先（`raw_dir` など）、生成プロファイル、接続先               |
| `selected_from`            | `selected` の各値が、どの設定ファイル・CLI オプション・既定値から決まったか                  |
| `sources`                  | どの設定ファイルが読み込まれたか                                                            |
| `winning_sources`          | `values` の各項目が、どのファイル・既定値から決まったか                                     |
| `source_schema_versions`   | 読み込んだファイルの `schema_version` と `migrated`（移行の有無）                           |
| `effective_schema_version` | 内部で使う設定スキーマの版                                                                  |
| `generationResolved`       | 最終的に使われる接続先・モデル・待機上限                                                    |
| `selection_error`          | source が複数あって選べないときなど、`selected` を決められなかった理由                       |

作業フォルダの `./.tkn/youtube_note_pipeline/config.yaml` も読み込まれるため、想定外の値が出たら[設定の優先順位](#設定の優先順位)を確認してください。
現在は設定の migration を行わないため `migrated` は `false` です。
`schema_version` のない設定ファイルは読み込まず、エラーにします。

## 基本的な使い方

以下、`<video-url>` は対象動画の URL に置き換えてください。

### 1. 事前確認する（dry-run）

```shell
tkn-youtube-note ingest "<video-url>" --dry-run
```

`--dry-run` は設定と入力を検証し、実行計画を表示するだけです。YouTube への通信、生成AIの呼び出し、ファイル作成は行いません。
`status=planned` と表示されれば計画は正常です。

ただし、字幕の有無や生成AIの認証は実際に通信するまで分からないため、dry-run の成功は本番の成功を保証しません。

### 2. 要約を作成する

```shell
tkn-youtube-note ingest "<video-url>"
```

取得 → 文字起こし → 要約を続けて実行します。個別のコマンド（`acquire` など）を先に実行する必要はありません。
成功すると標準エラーに `[SUCCESS]` が表示され、標準出力に次のような一覧が出ます（主な項目）。

```text
status=created
path=C:\path\to\vault\YouTube\2026\20260901_バックアップの基本_70a1a332.md
report=C:\path\to\reports\20260925T120000+0900_abcd1234.json
counts.created=3
outcome=success
```

| キー     | 意味                                               |
| -------- | -------------------------------------------------- |
| `status` | `created`（新規作成）、`updated`、`unchanged` など |
| `path`   | 要約ノートの場所                                   |
| `report` | 実行レポートの場所                                 |

### 3. 結果を確認する

`path` の Markdown を開いて内容を確認します。必要に応じて、時刻リンクや文字起こしノートと照らし合わせてください。

> [!NOTE]
> 保存時にはノートの**形式**を自動検証しますが、要約**内容**の正確さは保証しません。

保存済みノートの形式をあらためて検証するには `validate` を使います。`valid: true` かつ `errors` が空なら形式上は正常です。

```shell
tkn-youtube-note validate "<summary-note>"
```

### 英語で要約する

```shell
tkn-youtube-note ingest "<video-url>" --prompt-profile default-en
```

変わるのは要約の言語と構成だけで、取得する字幕の言語は変わりません。
日本語版と英語版は別ノートとして保存されるため、同じ動画で両方を持てます。
常に英語にしたい場合は、設定ファイルで使う生成プロファイルの `prompt_profile` を `default-en` にします（例：`generation.profiles.default.prompt_profile`）。

### 字幕のない動画を音声認識で要約する

選べる字幕（手動・自動・`fallback_languages`）が1つもない動画は、そのままでは `No allowed complete caption track was available` で止まります。
音声認識を有効にすると、音声だけをダウンロードし、[tkn-audio-transcriber](https://github.com/tuckn/tkn_audio_transcriber) で文字起こしして、字幕の代わりに使います。文字起こしノートと要約ノートの作り方は、字幕のある動画と同じです。

1. tkn-audio-transcriber を別にインストールし、`tkn-audio-transcriber --version` が動くことを確かめます。音声認識の設定（プロファイル・モデル・GPU）は tkn-audio-transcriber 側の設定で決めます。
2. この CLI の設定の `audio_transcription.profile` に、使うプロファイルを `local/NAME` か `cloud/NAME` の形で書きます（既定は `local/local-small`）。tkn-audio-transcriber 側の既定のプロファイルには任せません。その実行だけ別のプロファイルを使うときは、`--transcription-profile MODE/NAME` を付けます（音声認識が有効でないときに付けると、プロファイルが使われないため、止まります）。
3. 1回だけ使うときは `--transcribe-audio` を付けます。常に使うときは、設定の `audio_transcription.enabled` を `true` にします（その実行だけ止めるときは `--no-transcribe-audio`）。

```shell
tkn-youtube-note ingest "<video-url>" --transcribe-audio --dry-run   # 計画を確認
tkn-youtube-note ingest "<video-url>" --transcribe-audio
```

- 音声認識に進むのは、選べる字幕トラックが1つもないときだけです。字幕があれば、今までどおり字幕を使います（字幕があっても音声認識を使うときは、[字幕のある動画](#字幕のある動画を音声認識で要約する)）。字幕のダウンロードに失敗したとき（`HTTP Error 429` など）は、音声へ進みません（制限中に、より重い取得をしないため）。
- 動画の長さが `audio_transcription.max_duration_seconds`（既定 7200秒）を超えるとき、または長さが分からないときは、音声をダウンロードせずに止めます。
- `cloud/NAME` のプロファイル（Azure Speech など）は、音声を外部のサービスへ送ります。実行のたびに `--allow-cloud-upload` を付けたときだけ進み、付けなければ音声をダウンロードする前に止めます。この承認は設定ファイルに書けません。
- 文字起こしノートの Frontmatter には `transcriptSource: speech-recognition` と、使ったツール・版・プロファイル・モデル（`transcriber`）が入り、本文の先頭に、音声認識から作ったことと、聞き取りの誤りがありうることの注記が入ります。取得データの `manifest.json` にも記録します（[取得データの構造](#取得データの構造)）。
- 要約を作るとき、生成AIには、本文が音声認識から作ったもので、数字・固有名詞などに聞き取りの誤りがありうることを伝えます。それでも、誤った数字や名前が要約に入ることがあります。重要な値は元の動画で確かめてください。
- 同じ動画をもう一度 `ingest` しても、同じプロファイル・言語で、プロファイルの認識の設定（モデル・言語・`locale`・Azure のエンドポイントとリージョン・話者分離・用語リストなど。tkn-audio-transcriber の `config list` で読みます）も同じ音声認識の取得データがあれば、音声を取り直さずに使います。設定を変えたプロファイルや、動画の長さが変わった（同じ ID のまま編集された）動画では、文字起こしし直します。`--refresh` を付けたときだけ、音声を取り直して新しい取得データを作ります。前の失敗で残った音声は、承認・長さなどの確認が通った後にだけ消し、消せなければ止めます。ただし、音声とプロファイルの設定が前と同じなら、tkn-audio-transcriber が自分の完了済みの結果を使うことがあります（同じ入力からは同じ結果になるため）。`--force` はノートの置き換えだけで、文字起こしはし直しません。
- 音声の言語は、`local/NAME` のプロファイルでは、`audio_transcription.language`、ダウンロードした音声トラックの言語、動画情報の言語の順に探し、見つかったものを `--language` で渡します（`en-US` は `en` のように、言語の部分だけにします）。音声トラックの言語を動画情報より先にするのは、動画情報の言語が吹き替えの音声を指すことがあるためです。どれもなければ、プロファイルの言語を使います。`cloud/NAME` のプロファイルには言語を渡さず、プロファイルの `locale` を使います（tkn-audio-transcriber では `--language` はローカル専用のため）。
- 音声認識の結果は、最後の発話から動画の終わりまでが長くても（無音や音楽）、欠落とは見なしません。代わりに、認識した音声の長さが動画の長さより120秒を超えて短いとき（音声のダウンロードが途中で切れたときなど）は、取得の失敗にし、作業フォルダを消して、次の実行で音声を取り直します。
- ダウンロードした音声と tkn-audio-transcriber の出力は `~/.cache/youtube_note_pipeline/audio/<video-id>/` に置き、取得データを保存した後に消します。失敗したときは残し、次の実行で、ダウンロード済みの音声と tkn-audio-transcriber の途中の記録を使います。tkn-audio-transcriber が自分の state フォルダに作る作業用の WAV・FLAC は、`--no-keep-working-files` を渡して、成功の後に消させます（再開用の記録は tkn-audio-transcriber の決まりどおり残ります）。
- 同じ動画を、別々の実行で同時に音声認識しないでください。作業フォルダは動画ごとに1つで、片方の `--refresh` や後片付けが、もう片方の音声を消すことがあります。
- 音声のダウンロードは字幕よりずっと重い通信です。続けて何本も処理しないでください（[YouTube の取得制限](#youtube-の取得制限http-429)）。

### 字幕のある動画を音声認識で要約する

YouTube の字幕があっても、音声認識の結果を使えます。自動字幕は、聞き取れない語を文脈に合う別の語（有名な作品名など）で埋めることがあり、文として自然なため、要約に入っても気づきにくいからです。

```shell
tkn-youtube-note ingest "<video-url>" --transcribe-audio-always --dry-run   # 計画を確認
tkn-youtube-note ingest "<video-url>" --transcribe-audio-always
tkn-youtube-note ingest "<video-url>" --transcribe-audio-always --transcription-profile cloud/<name> --allow-cloud-upload
```

- `--transcribe-audio-always` を付けると、その実行だけ、字幕を選ばず、ダウンロードもせずに、音声認識を使います。常にそうするときは、設定の `audio_transcription.enabled` を `true`、`audio_transcription.when` を `always` にします（既定の `no_captions` は、選べる字幕が1つもないときだけ）。`when: always` の設定のまま、その実行だけ字幕を使うときは、`--no-transcribe-audio` を付けます。
- 音声認識に失敗しても、字幕には切り替えません。表示された理由を確かめて再実行するか、オプションを外して字幕で取り込みます。
- ほかの決まり（`--transcription-profile`、動画の長さの上限、`cloud/NAME` の承認、出どころの記録、取得データの再利用、作業フォルダ）は、[字幕のない動画](#字幕のない動画を音声認識で要約する)と同じです。取得データの `manifest.json` は同じく `schema_version` `1.1`（[生成AIで直した](#音声認識の結果を生成aiで直す)ときは `1.2`）で、動画情報（`metadata.info.json`）には、YouTube にあった字幕トラックの一覧が残ります。
- 字幕から作った文字起こしノートがすでにあるときは、`--force` を付けないと、ノートを置き換えずに止まります（`source collision`）。`--force` を付けると、文字起こしノートと要約ノートを、音声認識の結果から作り直します。
- 音声認識の結果は、字幕で取り込み直した後も再利用します。オプションなしで取り込み直すと字幕の取得データができ、その後にもう一度 `--transcribe-audio-always` で取り込むときは、前の音声認識の結果を使います（音声は取り直しません）。
- 設定を `when: always` にすると、どの動画でも音声をダウンロードします。字幕だけの取得よりずっと重い通信なので、続けて何本も処理しないでください。

### 音声認識の結果を生成AIで直す

音声認識は、人名・会社名・作品名などの固有名詞をよく聞き誤ります。設定の `audio_transcription.correction.enabled` を `true` にすると（その実行だけなら `--correct-transcript`）、音声認識の後に、tkn-audio-transcriber の `correct`（`transcribe --correct`）で、固有名詞・人名・製品名・専門用語とその表記の誤りを直します。参考テキストには、動画のタイトル・チャンネル名・概要欄を渡します。言い回し・語順・言いよどみ・句読点は直しません。

```shell
tkn-youtube-note ingest "<video-url>" --transcribe-audio-always --correct-transcript --dry-run   # 計画を確認
tkn-youtube-note ingest "<video-url>" --transcribe-audio-always --correct-transcript
```

- 生成AIの接続先は、tkn-audio-transcriber の設定の `genai_profiles` から選びます（この CLI の `genai_profiles` ではありません）。`audio_transcription.correction.genai_profile` に名前を書くか、`null`（既定）なら tkn-audio-transcriber の `generation.genai_profile` を使います。どちらの名前も、`config list` で読んで、音声をダウンロードする前に確かめます。tkn-audio-transcriber は、`correct` のある版が要ります。
- 生成AIのサービスには、音声認識の本文と、動画のタイトル・チャンネル名・概要欄を送ります（Ollama など `local_only: true` の接続先を除く）。音声は送りません。
- 直すのは、文字起こしノートと要約ノートの元になる字幕の代わりの本文です。取得データには、音声認識の元の区間（`transcription.jsonl`）と、tkn-audio-transcriber の変換ログ（`transcription.corrections.json`。置換の前後・理由・退けた置換）を残し、`manifest.json`（`schema_version` `1.2`）の `transcription.correction` に、接続先・モデル・置換の数・参考テキストの SHA-256 を記録します。`validate` は、元の区間に変換ログの置換を当てると、字幕の代わりの本文と一致することを確かめます。
- 文字起こしノートの Frontmatter には、`transcriber` の次に、直した接続先（`genai_profile`・provider・モデル）を `transcriptCorrector` として書きます（例：`transcriptCorrector: "codex-high codex gpt-6.2-sol"`）。直さなかったノートには、この項目はありません。`transcriber` は、音声認識のツール・プロファイル・モデルのままです。本文の先頭の注記にも、生成AIで直したことと接続先が入ります。
- 直すのに失敗したときは、ノートを作らずに止めます（直さない本文で進めることはしません）。音声認識の結果は作業フォルダに残るので、次の実行では、音声認識をし直さずに、直すところから始めます。その実行だけ直さずに進めるときは、`--no-correct-transcript` を付けます。
- 取得データは、直すのに使う接続先が同じときだけ再利用します。比べるのは、接続先の名前と、tkn-audio-transcriber の `config list` が示すその `genai_profiles` の設定（provider・モデル・推論の強さ・エンドポイントなど。待機上限と料金は除く）です。接続先を変えたとき、直すのを止めたとき、直し始めたときは、文字起こしし直します（取得データには、tkn-audio-transcriber が直すのに使うファイルが残らないため）。概要欄が変わっただけでは、直し直しません。
- 前の実行が直した後に失敗していたとき（取得データを保存する前など）は、その実行がこの CLI の作業フォルダに残した記録（`correction.json`）と、接続先・参考テキストが同じときだけ、その結果を使います。違えば、`correct --redo` で直し直します。直さない実行（`--no-correct-transcript`）でその文字起こしを使うときは、`correct --revert` で元に戻してから使います。
- 認識した音声の長さは、直す前に確かめます。途中で切れた音声の結果は、生成AIに送りません。直している間に tkn-audio-transcriber の `genai_profiles` が変わったときは、記録を残さずに止めます（次の実行で直し直します）。
- 直した語も、正しいとは限りません。重要な名前・数字は、元の動画で確かめてください。

### 取得済みの動画を一覧表示する

```shell
tkn-youtube-note list
```

取得に成功した動画を、新しく取得した順に1動画1件で表示します。各項目には最新の取得データ、取得回数、対応する文字起こし・要約ノートのパスが含まれます。
読み取れないファイルは `warnings` に表示され、残りの項目は通常どおり表示されます。

### 同じ動画をもう一度実行する

再実行しても、内容が変わっていなければ既存のファイルを再利用します（毎回作り直すわけではありません）。挙動はオプションで変えられます。

| 実行方法                   | 取得データ                                 | 文字起こし・要約ノート                           |
| -------------------------- | ------------------------------------------ | ------------------------------------------------ |
| `ingest`                   | 取得し直し、内容が同じなら既存を再利用     | 既存を検証し、再利用・更新・停止のいずれかを判定 |
| `ingest --refresh`         | 内容が同じでも新しく保存                   | 同上                                             |
| `ingest --force`           | `ingest` と同じ                            | **両方を再生成して置き換え**                     |
| `ingest --refresh --force` | 新しく保存                                 | **両方を再生成して置き換え**                     |

取得データの「内容が同じ」は、字幕（音声認識なら、その区間データと manifest）・選んだ字幕トラック・動画情報が、最新の成功の取得データと同じことです（`acquire` も同じです）。動画情報では、動画が変わらなくても取得のたびに変わる項目を比べません。取得時刻（`epoch`）・yt-dlp の版（`_version`）・配信形式とその署名付き URL（`formats` など）・字幕トラックとサムネイルの URL・再生数や高評価数などです。保存する `metadata.info.json` には、これらも取得したまま残します。題名・説明・章などが変わったとき（前の状態に戻ったときも）や、同じ字幕を別のトラック（言語）から選んだとき、最新の取得データのファイルが記録したハッシュと合わないときは、新しい取得データを作ります。`import-raw` では、取り込む動画情報のファイル全体を比べます。

要約の再利用・再生成の判定基準は[要約が再生成される条件](#要約が再生成される条件)を参照してください。

> [!WARNING]
> `--force`（別名 `--overwrite`）は、手作業で編集した内容も置き換えます。

要約だけを作り直したいときは、保存済みの文字起こしノートを入力に `build-summary` を使います（YouTube には再アクセスしません）。

```shell
tkn-youtube-note build-summary "<source-note>" --force --dry-run   # 計画を確認
tkn-youtube-note build-summary "<source-note>" --force             # 生成AIを呼び出して再生成
```

再生成した要約の Frontmatter は `reviewStatus: unreviewed`（未確認）に戻ります。

## コマンドリファレンス

すべてのコマンドは `tkn-youtube-note <command>` の形式で実行します。詳しい引数は `tkn-youtube-note <command> --help`（`config` は `config init --help` のように操作まで指定）で確認できます。

### コマンド一覧

| 分類     | コマンド                                             | 内容                                                                                   |
| -------- | ---------------------------------------------------- | -------------------------------------------------------------------------------------- |
| 一括実行 | `ingest "<video-url>"`                               | 取得・文字起こし・要約をまとめて実行                                                   |
| 個別実行 | `acquire "<video-url>"`                              | 字幕と動画情報だけを取得して保存（ノートは作らない）                                   |
|          | `import-raw --metadata "<file>" --captions "<file>"` | 別途用意した動画情報・字幕ファイルを取得データとして取り込む（[入力形式](#取得データの構造)） |
|          | `build-source "<manifest>"`                          | 取得データから文字起こしノートを作成                                                   |
|          | `build-summary "<source-note>"`                      | 文字起こしノートから要約ノートを作成（生成AIを使用）                                   |
| 確認     | `list`                                               | 取得済みの動画と対応ノートを一覧表示                                                   |
|          | `validate "<file>"`                                  | manifest またはノートの形式を検証                                                      |
|          | `status "<note>"`                                    | 形式の検証に加え、現在の要約プロファイルとの差分を表示                                 |
|          | `migrate-notes`                                      | 古いノートの参照と形式宣言を修復、発信者を補完                                         |
| 設定     | `config init`                                        | 設定ファイルを作成（編集済みなら上書きしない）                                         |
|          | `config list`                                        | 有効な設定と決定元を `key=value` で表示（`--json` で JSON）                                                 |

`acquire`・`import-raw` も `--refresh` に対応し、`build-source`・`build-summary` も `--force` に対応します。
`ingest`・`acquire` は、音声認識の `--transcribe-audio`・`--transcribe-audio-always`・`--no-transcribe-audio`・`--transcription-profile`・`--correct-transcript`・`--no-correct-transcript`・`--allow-cloud-upload` にも対応します。

### 主な共通オプション

オプションはコマンド名の後に指定します（例：`ingest "<video-url>" --profile local`）。

| オプション                                                            | 内容                                                         |
| --------------------------------------------------------------------- | ------------------------------------------------------------ |
| `--json` | 最終結果を一覧の代わりに JSON で表示 |
| `--full-output` | 移行の変更なし・対象外を含む全明細を表示（形式とは独立） |
| `--dry-run`                                                           | 書き込み・通信・生成AI呼び出しをせず、計画だけを表示         |
| `--config <file>`                                                     | 追加で読み込む設定ファイル                                   |
| `--source <name>`                                                     | 使う source（保存先の組）をその実行だけ変更                   |
| `--state-dir <folder>`                                                | 実行レポートの保存先（`<folder>/reports`）をその実行だけ変更 |
| `--prompt-profile default-ja\|default-en`                             | 要約の言語・構成をその実行だけ変更                           |
| `--profile <name>`                                                    | 使う生成プロファイルをその実行だけ変更                       |
| `--genai-profile <name>` / `--model <name>` / `--provider-timeout-seconds <秒>` | 接続先、またはモデル・待機上限をその実行だけ変更 |
| `--transcribe-audio` / `--no-transcribe-audio`                       | 音声認識（既定では字幕のない動画だけ）を、その実行だけ有効 / 無効にする（`ingest`・`acquire`） |
| `--transcribe-audio-always`                                           | 字幕のある動画でも、その実行だけ音声認識を使う（`ingest`・`acquire`。上の2つとは同時に指定できない） |
| `--transcription-profile <MODE/NAME>`                                 | 音声認識のプロファイル（`local/NAME` か `cloud/NAME`）を、その実行だけ変更（`ingest`・`acquire`。音声認識が有効でなければ止まる） |
| `--correct-transcript` / `--no-correct-transcript`                    | 音声認識の結果を生成AIで直すかを、その実行だけ変更（`ingest`・`acquire`。`--correct-transcript` は音声認識が有効でなければ止まる） |
| `--allow-cloud-upload`                                                | `cloud/NAME` の音声認識で、音声の送信をその実行だけ承認する（`ingest`・`acquire`） |
| `-q` / `--quiet`、`-v` / `--verbose`                                  | 進捗表示を省略 / 詳細な診断情報を表示（同時指定不可）        |

### dry-run の範囲

`ingest`・`acquire`・`import-raw`・`build-source`・`build-summary`・`config init`・`migrate-notes` が `--dry-run` に対応します。
いずれも設定とローカルファイルの読み取りだけを行い、ファイル・レポート・バックアップの作成、外部への通信、生成AIの呼び出しはしません。

- `build-summary --dry-run` で生成が必要な場合は、入力・スキーマ・接続設定を検証し、入力ハッシュや token 数の概算を `details.bridge_plan` に表示します。
- `ingest --dry-run` は字幕を取得しないため、接続設定と要約スキーマの確認までです（token 数の概算は出ません）。
  音声認識の計画（有効か、使う場面 `when`、プロファイル、送信の承認の要否、tkn-audio-transcriber が見つかるか、生成AIで直すか `correction`）は `details.audio_transcription` に出ます。`when` が `no_captions` のときは、字幕の有無が分からないため、実際に音声認識へ進むかは本番まで決まりません（`always` なら、有効なときは必ず進みます）。tkn-audio-transcriber も呼びません。
- `details.action: "require_force"` は「実行すると既存ノートを保護するため停止する」という計画で、終了コードは `1` です。

### 出力と終了コード

すべてのコマンドの最終結果は**標準出力**へ、既定では1行1項目の `key=value` で出します。
`--json` を指定すると、同じ結果を1つの妥当な JSON document として出します。
進捗・警告・診断は**標準エラー**へ分離します。引数・設定・実行時エラーや中断も、可能な限り選択した形式で結果を返します。
`--help` と `--version` は通常の案内を表示します。

`--json`・`--full-output`・`--quiet`・`--verbose` はコマンドの前後に指定できます。
多段コマンドでは `tkn-youtube-note --json config list`、`config --json list`、`config list --json` が同じ形式になります。
TTY・パイプ・リダイレクトによる形式の自動切替はありません。quiet/verbose はログ量だけを変え、最終結果を抑制しません。

人向けにはそのまま実行し、自動処理では `--json` を明示します。

```shell
tkn-youtube-note validate "<source-note>"
tkn-youtube-note validate "<source-note>" --json
```

PowerShell で結果を解析する例です。失敗時も JSON を読み取ったうえで終了コードを確認します。

```powershell
$result = tkn-youtube-note --json validate "<source-note>" | ConvertFrom-Json
$code = $LASTEXITCODE
$result.path
$result.errors
if ($code -ne 0) { throw "Validation failed (exit $code)" }
```

`status` は作成・更新など既存の処理状態、`outcome` はコマンド全体の `success` / `failed` / `partial_failure` です。
件数は `counts`、処理の各段階は `stages`、エラー理由は `error` / `errors` / `reason`、対象は `path` / `targets` で確認できます。
`migrate-notes` は既定で `unchanged` / `skipped` の明細を件数へまとめ、`--full-output` で全件を表示します。
失敗・要確認の明細は省略しません。動画を探す `list` は全件を表示します。
詳細なキー・型・コマンド別の契約は [CLI 出力仕様](docs/cli-output.md) を参照してください。

| ログ        | 意味                                                             |
| ----------- | ---------------------------------------------------------------- |
| `[INFO]`    | 処理の開始・進行状況                                             |
| `[SUCCESS]` | 対象の保存・検証が完了（途中段階の成功は要約完了を意味しない）   |
| `[ERROR]`   | 処理を完了できなかった                                           |

各段階の `status` は次のいずれかです。manifest と実行レポート全体の `status` は `success` / `failure` です。

| `status`    | 意味                 |
| ----------- | -------------------- |
| `created`   | 新しいファイルを作成 |
| `updated`   | 既存ファイルを更新   |
| `unchanged` | 既存ファイルを再利用 |
| `failed`    | 処理に失敗           |
| `planned`   | dry-run の計画       |

| 終了コード | 意味                                                                   |
| ---------- | ---------------------------------------------------------------------- |
| `0`        | 正常終了                                                               |
| `1`        | 処理・検証の失敗、`require_force`、`migrate-notes` で `blocked` が残った |
| `130`      | 中断（既に完了した書き込みは自動で戻しません） |
| `2`        | コマンドの引数エラー                                                   |

## 設定リファレンス

### 設定の優先順位

下にあるものほど優先されます（前の値を上書きします）。

1. 組み込みの既定値
2. ユーザー共通の `~/.tkn/youtube_note_pipeline/config.yaml`
3. 作業フォルダの `./.tkn/youtube_note_pipeline/config.yaml`
4. `--config` で指定したファイル
5. 個別の CLI オプション

- 設定ファイルには変更したい項目だけを書けば十分です。`sources`・`genai_profiles`・`generation.profiles` は名前ごと・項目ごとに統合され、リストは全体が置き換わります。
- 各ファイルは、統合する前にそれぞれ検証します。`schema_version` がない、知らないキーがある、YAML のキーが重複している、といったファイルはエラーにします（YAML のマージキー `<<` は使えます）。
- `genai_profiles` の一部の項目（例：別のファイルで定義した Ollama のプロファイルの `ollama.context_tokens`）だけを書き換えるファイルも読めます。provider と固有の設定の組み合わせは、統合した後に検証します。
- 設定ファイルの相対パスは、**その設定ファイルのフォルダ**を基準に解決します。CLI オプションの相対パスは、コマンドを実行したフォルダが基準です。
- 前の場所の `./.tkn/config.yaml` は読みません。ホームフォルダで実行すると、作業フォルダの設定はユーザー設定と同じファイルになるため、ユーザー設定として1回だけ読みます。
- 自動で探す2つのファイルは、なければ読み飛ばします。`--config` で指定したファイルがないときはエラーにします。
- Bridge の設定ファイル（共有設定・作業フォルダの設定）は読みません。

### 設定項目

[config.example.yaml](src/youtube_note_pipeline/resources/config.example.yaml) の内容（コメントの一部を省略）です。

```yaml
schema_version: "2.3.0"

default_source: null
sources:
  youtube:
    raw:
      dir: ~/.tkn/youtube_note_pipeline/data/raw
    source_notes:
      dir: ~/.tkn/youtube_note_pipeline/data/source
    summary_notes:
      dir: ~/.tkn/youtube_note_pipeline/data/summary
    generation:
      profile: null

fallback_languages: []
state_dir: null

audio_transcription:
  enabled: false
  when: no_captions
  executable: tkn-audio-transcriber
  config: null
  profile: local/local-small
  language: null
  max_duration_seconds: 7200
  correction:
    enabled: false
    genai_profile: null

genai_profiles:
  codex-gpt62sol:
    provider: codex
    model: gpt-6.2-sol
    reasoning_effort: null
    timeout_seconds: 1800
  codex-default:
    provider: codex
    model: null
  # claude-default・copilot-default・antigravity-default も同じ形

generation:
  default_profile: default
  profiles:
    default:
      genai_profile: codex-gpt62sol
      prompt_profile: default-ja
```

| 項目                                    | 内容                                                                                                 |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `schema_version`                        | この設定ファイルの形式の版（`"2.3.0"`。2.0.x～2.3.x を読みます。`audio_transcription` は 2.1.0 で、`audio_transcription.when` は 2.2.0 で、`audio_transcription.correction` は 2.3.0 で加わりましたが、それより前の版のファイルにも書けます。ノートの `schemaVersion` とは無関係） |
| `default_source`                        | `--source` を省略したときに使う source。`null` なら、source が1つのときはそれを使います               |
| `sources.<name>.raw.dir`                | 取得データの保存先。`list` の検索範囲でもある                                                        |
| `sources.<name>.source_notes.dir`       | 文字起こしノートの保存先。既存ノートの検索範囲でもある                                               |
| `sources.<name>.summary_notes.dir`      | 要約ノートの保存先。既存ノートの検索範囲でもある                                                     |
| `sources.<name>.generation.profile`     | この source で使う生成プロファイル。`null` なら `generation.default_profile`                          |
| `fallback_languages`                    | 動画の原語の字幕が使えないときに試す言語（順序どおり）。`[]` は代替なし、`[en]` なら英語を許可       |
| `state_dir`                             | 実行レポートと保守コマンドのバックアップを置くフォルダ。レポートはその下の `reports/` に保存します。`null` は `~/.tkn/youtube_note_pipeline/state` |
| `audio_transcription.enabled`           | 音声認識で文字起こしするか。`--transcribe-audio` / `--no-transcribe-audio` でその実行だけ変えられる |
| `audio_transcription.when`              | 音声認識を使う場面。`no_captions`（既定）は選べる字幕が1つもない動画だけ、`always` は字幕のある動画でも（字幕はダウンロードしない）。`--transcribe-audio-always` は、その実行だけ `enabled: true`・`when: always` にする |
| `audio_transcription.executable`        | tkn-audio-transcriber の実行ファイル。コマンド名なら PATH から探し、パスなら設定ファイルのフォルダを基準にする |
| `audio_transcription.config`            | tkn-audio-transcriber に `--config` で渡す設定ファイル。`null` は tkn-audio-transcriber のユーザー設定だけ |
| `audio_transcription.profile`           | tkn-audio-transcriber のプロファイル。`local/NAME` か `cloud/NAME` で必ず書く。`cloud/` は実行ごとに `--allow-cloud-upload` が要る。`--transcription-profile` でその実行だけ変えられる |
| `audio_transcription.language`          | 音声の言語（`ja` など）。`local/NAME` のときだけ使う。`null` は動画情報の言語、それもなければプロファイルの言語。`cloud/NAME` はプロファイルの `locale` を使う |
| `audio_transcription.max_duration_seconds` | 音声認識する動画の長さの上限（秒）。超える動画と、長さの分からない動画は音声をダウンロードしない |
| `audio_transcription.correction.enabled` | 音声認識の結果の固有名詞・用語を、生成AIで直すか（[音声認識の結果を生成AIで直す](#音声認識の結果を生成aiで直す)）。`--correct-transcript` / `--no-correct-transcript` でその実行だけ変えられる |
| `audio_transcription.correction.genai_profile` | 直すのに使う、tkn-audio-transcriber の設定の `genai_profiles` の名前。`null` は tkn-audio-transcriber の `generation.genai_profile` |
| `genai_profiles.<name>`                 | 生成AIの接続先（次節）                                                                               |
| `generation.default_profile`            | 既定で使う生成プロファイル                                                                           |
| `generation.profiles.<name>.genai_profile`  | この生成プロファイルが使う `genai_profiles` の名前                                               |
| `generation.profiles.<name>.prompt_profile` | 要約プロファイル（`default-ja` または `default-en`）                                             |

- source の名前と生成プロファイルの名前には、英小文字・数字・`.`・`_`・`-` を使います。
- source が1つもないときは、`default` という source として、`~/.tkn/youtube_note_pipeline/data/` の `raw`・`source`・`summary` を使います。source の中で書かなかったフォルダも、同じ既定のフォルダになります。
- source が複数あり、`default_source` もないときは、`--source` を付けないとエラーになります（`config list` は設定を表示し、`selection_error` に理由を示します）。

> [!WARNING]
> 保存先を変更しても既存ファイルは移動しません。移動しないと古い保存先のノートが検索対象から外れ、重複作成の原因になります。

### 要約の言語と構成

生成プロファイルの `prompt_profile` で、同梱の**要約プロファイル**を選びます。要約プロファイルとは、生成指示（`prompt.md`）・AI の応答形式（`output.schema.json`）・保存する Markdown の形（`template.md`）の3点セットです。

| 値           | 内容             |
| ------------ | ---------------- |
| `default-ja` | 日本語で要約（既定）。見出しは要約・結論・要点・構造（抽象から具体へ）・専門用語 |
| `default-en` | 英語で要約       |

両プロファイルとも、本題と関係のない広告・プロモーション・セミナー案内などは、要約・結論・重要点・用語を含む全項目から除外するよう指示しています。本題の説明と宣伝が混在する場合は説明だけを残し、商品やセミナー自体が解説・レビューの主題である場合は、その理解に必要な内容を残します。

また、要約・結論・要点を、上から読んで分かったところで読み終えられるように書き分けさせています（[要約ノートの形](#要約ノートの形)）。要約は日本語で150〜250字ほど、結論は200〜350字ほどです。結論の冒頭の1文は、`description` になっても意味が通るように、どんな場面・対象についての結論かと、判断を左右する条件を含め、150字ほどまでに収めます。この1文に限り、誤解を防ぐのに要る条件（数値の上限など）は、要約と重なっても書きます。話し手の判断が主張そのものなら、要約と重なっても冒頭でその判断を短く書き、判断も勧めも述べない事実の説明だけの動画なら、話し手の判断に仕立てずに、動画が示す中心の内容を短く書きます。どちらも、後にはまだ書いていないことだけを続けます（なければそこで終えます）。原典にない含意や助言では埋めません。

任意のプロンプトを設定ファイルから指定する機能はありません。プロファイルの追加方法は[要約プロファイルを変更する](#要約プロファイルを変更する)を参照してください。

### 生成プロファイルと接続先

混同しやすい「プロファイル」が3種類あります。役割と、1回だけ変えるオプションの対応は次のとおりです。

| 種類                                  | 設定する場所                                | 選ぶもの                         | 1回だけ変えるオプション                 |
| ------------------------------------- | ------------------------------------------- | -------------------------------- | --------------------------------------- |
| 生成プロファイル（この CLI 内の名前） | `generation.profiles.<name>`                | 下の2つの組み合わせ              | `--profile`                             |
| 要約プロファイル                      | `generation.profiles.<name>.prompt_profile` | 要約の言語・構成                 | `--prompt-profile`                      |
| 接続先（GenAI プロファイル）          | `genai_profiles.<name>`                     | provider・モデル・推論・待機上限 | `--genai-profile`                       |
| （接続先の部分上書き）                | ―                                           | モデル・待機上限                 | `--model`、`--provider-timeout-seconds` |

生成プロファイルは「`--profile` → source の `generation.profile` → `generation.default_profile`」の順に決まります。
接続先の値は「`genai_profiles` の値 → CLI オプション」の順に上書きされます。CLI オプションはその実行だけを変え、設定ファイルの値は変えません。

`genai_profiles` で使う主な項目です。項目と値は Bridge の規則で検証されます（[Bridge の設定仕様](https://github.com/tuckn/tkn_genai_bridge/blob/27ac8e48c8038ee86e029f5b845cd41f6da121af/docs/reference/configuration.md)）。

| 項目               | 内容                                                                                          |
| ------------------ | --------------------------------------------------------------------------------------------- |
| `provider`         | `codex`・`claude-code`・`github-copilot`・`antigravity`・`ollama`・`azure-openai`             |
| `model`            | モデル名。`null` は CLI 側の既定モデル（API の接続先では必須）                                |
| `reasoning_effort` | 推論の強さ（例：`high`）。`null` は接続先の既定。使える値は接続先ごとに異なります             |
| `timeout_seconds`  | 1回の生成の待機上限（秒）。0 より大きく 86400 以下。既定の `codex-gpt62sol` は 1800            |
| `cli.executable`   | CLI の実行ファイル。パスで書いた場合は設定ファイルのフォルダを基準にします                    |

最終的な接続条件は `config list` の `generationResolved` で確認できます。

#### 例：推論を強めた GPT-6.2 Sol を使う

```yaml
genai_profiles:
  codex-high:
    provider: codex
    model: gpt-6.2-sol
    reasoning_effort: high
    timeout_seconds: 1800
generation:
  profiles:
    default:
      genai_profile: codex-high
```

#### 例：ローカル LLM（Ollama）を使う

接続先を追加し、それを使う生成プロファイルを作ります（モデル名は導入済みのものに置き換えます）。

```yaml
# ~/.tkn/youtube_note_pipeline/config.yaml
genai_profiles:
  local-notes:
    provider: ollama
    model: <installed-local-model>
    local_only: true
    ollama:
      base_url: http://127.0.0.1:11434
generation:
  profiles:
    local:
      genai_profile: local-notes
      prompt_profile: default-ja
```

```shell
tkn-youtube-note config list --profile local
tkn-youtube-note build-summary "<source-note>" --profile local --dry-run
```

## トラブルシューティング

### 途中で失敗したときの再開

`ingest` は失敗した段階で止まり、それまでに完了したファイルは残します。エラーに表示された実行レポート（`report`）の `error` と `stages` で、どこまで完了したかを確認してください。
YouTube から取り直す必要がなければ、残りの段階だけを個別コマンドで実行できます。

| 手元に残っているもの              | 次に実行するコマンド                             |
| --------------------------------- | ------------------------------------------------ |
| 取得に成功した `manifest.json`    | `tkn-youtube-note build-source "<manifest>"`     |
| 文字起こしノート                  | `tkn-youtube-note build-summary "<source-note>"` |

`build-source` の結果の `path`（文字起こしノート）を、次の `build-summary` に渡します。個別コマンドは後続の段階を自動では実行しません。
レポートが残っていない場合（OS による強制終了など）は、`list` と `validate` で保存済みファイルを確認してください。

### よくあるエラー

| 症状                                     | 原因と対処                                                                                                                                                                             |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 字幕を取得できない                       | 動画に原語の字幕があるか確認します。別の言語でもよければ `fallback_languages` を設定して再実行します。字幕のない動画は `--transcribe-audio` で音声認識を使えます（[字幕のない動画](#字幕のない動画を音声認識で要約する)）。 |
| 字幕の固有名詞や作品名が、話している語と違う | YouTube の自動字幕の誤りです。`--transcribe-audio-always` で、字幕の代わりに音声認識の結果を使えます（[字幕のある動画](#字幕のある動画を音声認識で要約する)）。既にノートがあれば `--force` も付けます。音声認識でも人名などを誤るときは、`--correct-transcript` で、概要欄などを参考に直せます（[生成AIで直す](#音声認識の結果を生成aiで直す)）。 |
| `genai_profiles.<name> is not defined in tkn-audio-transcriber's config` | 直すのに使う接続先の名前が、tkn-audio-transcriber の設定にありません。`tkn-audio-transcriber config list` で `genai_profiles` を確かめ、`audio_transcription.correction.genai_profile` を直します（この CLI の `genai_profiles` の名前ではありません）。 |
| `speech recognition failed: ... Correction failed` | 生成AIで直すのに失敗しました。音声認識の結果は残っているので、もう一度実行すると、直すところから始めます。その実行だけ直さずに進めるときは `--no-correct-transcript` を付けます。 |
| `speech recognition failed: ...`         | 音声認識で止まりました。`was not found` は tkn-audio-transcriber が見つからない（`audio_transcription.executable` を確認）、`--allow-cloud-upload` は `cloud/NAME` の承認がない、`max_duration_seconds` は動画が長すぎる、`tkn-audio-transcriber exited with ...` は tkn-audio-transcriber 側の失敗です。最後の場合は、表示された理由と tkn-audio-transcriber の README を確認し、同じコマンドで再実行すると、ダウンロード済みの音声を使って再開します。 |
| `HTTP Error 429: Too Many Requests`      | YouTube が取得を制限しています。ブラウザで再生できても字幕取得だけ失敗することがあります。連続実行をやめ、時間を置いて再試行してください。`--force` では解消しません。                 |
| `source collision` / `summary collision` | 既存ノートと入力・形式が一致しません。`validate` と `--dry-run` で確認し、置き換えてよい場合だけ `--force` を使います。                                                                 |
| 同じ識別情報のノートが複数ある           | 保存先に重複があります。表示された候補を確認して整理してください（CLI は自動で1件を選びません）。                                                                                       |
| 生成AIの起動・生成に失敗する             | `config list` の `selected` と `generationResolved` で、使われる生成プロファイル・接続先を確かめ、接続先の実行ファイル・認証・モデルを確認します。詳細はレポートの `provider_error.code` と `provider_error.generation_record` にあります。 |
| 生成がタイムアウトする                   | 使う `genai_profiles` の `timeout_seconds` を延ばすか、`--provider-timeout-seconds` を指定します。レポートで `submission_unknown` が `true` の場合、接続先で処理・課金が完了したか不明なため、確認してから再実行してください。 |

### サムネイル画像について

ネット取得時は、言語別画像ではなく通常の JPEG を、`maxresdefault.jpg` → `sddefault.jpg` → `hqdefault.jpg` の順に確認して選びます。最高解像度の画像がない動画でも、取得できるサイズを `cover` に記録します。画像確認に失敗した場合は通常サイズの URL を使い、警告を表示します。

`import-raw` は画像確認のための通信を行わず、`hqdefault.jpg` を使います。`build-source` は取得データの通常 JPEG を引き継ぎ、言語別画像などの場合は通常サイズに置き換えます。要約は文字起こしノートの `cover` を引き継ぎます。既存ノートの `cover` は自動では変更しません。

### 字幕取得について補足

- メタデータの言語に非翻訳字幕があれば優先し、なければ `ja-orig` などの原語表示を持つ自動字幕から原語候補を探します。各言語では非翻訳の手動字幕、自動字幕の順です。原語表示は利用可能な非翻訳 JSON3 があるものだけを使い、複数ある場合は取得情報の順で探します。これらがなければ、従来どおりメタデータの言語（翻訳を含む）、`fallback_languages` の順で探します。自動翻訳字幕には、通常の回数制限とは別に429が報告されています（[詳細と調査資料](docs/youtube-rate-limits.md)）。
- ブラウザの Cookie は読み取りません。
- 字幕取得に失敗した場合も、取得できた動画情報と選択した字幕の情報は取得データに記録されます。
- YouTube 側の仕様変更や制限により、取得できなくなる場合があります。まず [CLI を更新](#cli-を更新する)して依存ライブラリ（yt-dlp）を最新にしてください。単体の `yt-dlp.exe` を更新しても、この CLI 内の yt-dlp は更新されません。

### YouTube の取得制限（HTTP 429）

YouTube の Web 字幕取得について、「何本まで取得できるか」「何分待てば解除されるか」を保証する公式の数値は、2026-10-13の調査では確認できませんでした。429は要求が拒否されたことを示しますが、エラーだけで回数超過・字幕の種類・接続元やセッションの問題を区別できません。YouTube Data API の公開quotaは、本CLIの取得方式には適用できません。

まず連続取得を止め、実行レポートの失敗段階と、取得データの `manifest.json` にある字幕言語を確認してください。動画情報の取得は成功し、字幕だけ失敗する場合もあります。[yt-dlpの開発者報告](https://github.com/yt-dlp/yt-dlp/issues/13831)には、自動翻訳字幕に固有の429が記載されています。

| 状況 | 対処 |
| --- | --- |
| 保存済みの字幕・文字起こしがある | `build-source` / `build-summary` で再開します。`ingest` は再実行のたびにYouTubeへ取得要求を送ります。 |
| 字幕の取得で429 | 自動翻訳字幕かを確認し、取得間隔だけが原因だと決めつけないでください。`fallback_languages` は原語候補が選べた後のダウンロード失敗には使われません。 |
| 回数超過が疑われ、待機時間の指示もない | 暫定運用案として30〜60分休止し、1本だけ再試行します。続くなら数時間〜翌日に延ばし、字幕の種類やyt-dlpの既知不具合を調べます。この時間はYouTubeの仕様でも回復保証でもありません。 |
| `--force` / `--refresh` を使おうとしている | どちらも制限を解除しません。`--force` は既存ノートの上書き、`--refresh` は新しい取得データの保存に関する指定です。 |

本CLIには取得間隔・429後の自動再開を設定する機能はありません。yt-dlp単体の `--sleep-subtitles` や `--sleep-requests` は、本CLIの引数としては使えません。

実測例として、2026-10-13には約15分間で15本成功した後、16本目の字幕で429になりました。取得開始間隔は約51〜74秒でしたが、失敗時には英語への自動翻訳字幕が選ばれていました。この例は「15本が上限」の根拠にはなりません。確認済み事項・推測・出典の区別と、現在の字幕選択の注意点は [YouTube字幕取得制限の調査メモ](docs/youtube-rate-limits.md) を参照してください。

## 仕組み

この章は、挙動を詳しく知りたい場合や、保存先を手作業で整理する場合の参考情報です。

### 保存構造

パスは既定値です。設定を変えた場合は、選んだ source の `raw.dir`・`source_notes.dir`・`summary_notes.dir` と `state_dir` が基準になります。

| 保存場所                                      | 内容                           | 消した場合の影響                                                                   |
| --------------------------------------------- | ------------------------------ | ---------------------------------------------------------------------------------- |
| `~/.tkn/youtube_note_pipeline/data/raw/`      | 取得データ                     | 同じ取得時点のデータから文字起こしを作り直せなくなる                               |
| `~/.tkn/youtube_note_pipeline/data/source/`   | 文字起こしノート               | raw から再作成できるが、ノート ID や手作業の編集は失われる                         |
| `~/.tkn/youtube_note_pipeline/data/summary/`  | 要約ノート                     | 再作成に生成AIが必要で、同じ文章になるとは限らない                                 |
| `~/.tkn/youtube_note_pipeline/state/reports/` | 実行レポート、保守時のバックアップ | 過去の診断情報を失う（ノート生成には影響しない）                                   |
| `~/.cache/youtube_note_pipeline/yt-dlp/`      | yt-dlp のキャッシュ            | 影響なし（必要に応じて再作成）                                                     |
| `~/.cache/youtube_note_pipeline/audio/`       | 音声認識の作業フォルダ（音声と tkn-audio-transcriber の出力） | 失敗した音声認識を再開するときに、音声を取り直す。成功すると自動で消える |

フォルダは必要になった時点で自動作成されます。

#### 取得データの構造

内容が前と変わったとき（[同じ動画をもう一度実行する](#同じ動画をもう一度実行する)）と `--refresh` のときに新しいフォルダを作り、過去の取得データは上書きしません。`<captured-at>` は UTC の取得日時です。

```text
<raw.dir>/<video-id>/<captured-at>/
├── metadata.info.json          # 動画情報（yt-dlp 形式）
├── captions.<language>.json3   # 字幕
└── manifest.json               # 形式の版、ハッシュ、字幕の選択条件、ツールの版、成否
```

音声認識から作った取得データには、次の2つが加わります。`captions.<language>.json3` は、認識結果を字幕と同じ形式に直したものです。音声そのものは保存しません。

```text
├── transcription.jsonl          # tkn-audio-transcriber の区間データ（そのまま）
└── transcription.manifest.json  # tkn-audio-transcriber の manifest（ツールの版・プロファイル・モデル・設定）
```

この取得データの `manifest.json` は `schema_version` が `1.1` で、`caption.kind` が `transcribed`、`caption.source_kind` が `audio_transcription` です。`transcription` に、ツール・版・プロファイル・mode（`local` / `cloud`）・provider・モデル・言語と、ダウンロードした音声の形式・バイト数・SHA-256 を記録します。字幕から作る取得データは `1.0` のままで、`transcription` を持ちません。

[生成AIで直した](#音声認識の結果を生成aiで直す)取得データには、tkn-audio-transcriber の変換ログ `transcription.corrections.json` も加わり、`schema_version` は `1.2` になります。`captions.<language>.json3` は、`transcription.jsonl` に変換ログの置換を当てた本文から作ります。`transcription.correction` に、接続先（`genai_profile`・provider・モデル・推論の強さ）・変換ログの実行 ID・置換と退けた置換の数・参考テキスト（タイトル・チャンネル名・概要欄）の SHA-256 と、再利用の判断に使う接続先の設定（`connection`。`config list` が示す `genai_profiles` の項目から、待機上限と料金を除いたもの）を記録します。`validate` は、変換ログで今当てている実行（`applied`）がこの実行 ID であることと、件数・参考テキストの SHA-256、`transcription.manifest.json` も同じ実行と変換ログを記録していることも確かめます。

`import-raw` で取り込む場合も同じ形式の入力を使います。字幕の言語は `--language` で明示でき、省略時はファイル名 `captions.<language>.json3` か動画情報から判定します。元ファイルは変更しません。

```shell
tkn-youtube-note import-raw --metadata "<metadata-file>" --captions "<captions-file>" --language ja
```

#### ノートの保存場所と識別方法

| ノート     | 新規作成時の保存先                                                  | 既存ノートの見つけ方                               |
| ---------- | ------------------------------------------------------------------- | -------------------------------------------------- |
| 文字起こし | `<source_notes.dir>/<公開年>/<公開日など>_<タイトル>.md`            | `source_notes.dir` 以下の Frontmatter `url`（動画 ID） |
| 要約       | 文字起こしのファイル名 ＋ プロンプト ID の先頭8桁                   | `summary_notes.dir` 以下の `url` と `promptId` の組    |

ファイル名ではなく Frontmatter で識別するため、同じ保存先の中であれば**ファイル名の変更やフォルダ移動をしても追跡されます**。
既存ノートを再生成するときは `noteId` と `created` を保持し、`updated` を更新します。
要約は文字起こしノートへの参照（`source`）を持つため、文字起こしノートを移動した場合は [`migrate-notes`](#古いノートの参照と形式宣言を修復する) で参照を修復してください。

### 要約が再生成される条件

要約ノートには、生成に使った要約プロファイル（プロンプト・出力スキーマ・テンプレート）それぞれの ID・版・SHA-256 ハッシュが記録されています。通常の実行ではこれを現在のプロファイルと比べ、次のように判定します。

| 既存要約の状態                                                           | 通常実行での動作           |
| ------------------------------------------------------------------------ | -------------------------- |
| 同じ動画・同じプロンプト ID の要約がない                                 | 新規生成                   |
| 生成条件が一致し、形式の検証も通る                                       | 再利用（`unchanged`）      |
| プロンプトの版だけが上がり、出力スキーマとテンプレートは同じ             | 自動で再生成               |
| 同じ版のままプロンプトが変わった、または出力スキーマ・テンプレートが変わった | 停止し `--force` を要求    |
| 形式の検証に失敗する                                                     | 上書きせず停止             |

> [!WARNING]
> プロンプトの版が上がったことによる自動再生成でも、手作業の編集は置き換わり、`reviewStatus: unreviewed` に戻ります。CLI を更新した後は、先に `build-summary "<source-note>" --dry-run` で計画を確認すると安全です。

モデルや接続先を変えただけでは、既存要約は再生成されません。新しい条件で作り直す場合は `build-summary --force` を使います。

### 設定から保存までの詳細な流れ

新しい動画1本を `ingest` で処理し、正常に完了する場合の内部の流れです。4つの図は連続した1回の実行を段階ごとに分けたもので、図ごとに別のコマンドを実行するわけではありません。実線の矢印は呼び出しや読み書き、破線の矢印は応答を表します。

#### 1. 設定を読み込む

```mermaid
sequenceDiagram
    actor User as 利用者
    participant App as tkn-youtube-note
    participant Config as 設定ファイル

    User->>App: ingest 動画URL と CLI オプション
    App->>App: 組み込みの既定値を用意
    App->>Config: 存在する config.yaml を優先順に読む
    Note over App,Config: ユーザー共通 → 作業フォルダ → --config の指定先
    Config-->>App: sources・genai_profiles・generation・字幕取得設定
    App->>App: ファイルごとに検証して統合し、CLI オプションを適用
    Note over App: source（保存先）・生成プロファイル・接続先を決定
```

#### 2. 字幕を取得し、文字起こしノートを作る（生成AIは使わない）

```mermaid
sequenceDiagram
    participant App as 取得・文字起こし処理
    participant YouTube as YouTube
    participant Transcriber as tkn-audio-transcriber
    participant Raw as raw.dir
    participant Source as source_notes.dir

    App->>YouTube: yt-dlp で動画情報を要求
    YouTube-->>App: 動画情報と字幕トラック一覧
    App->>App: 原語と fallback_languages から字幕を選択（when: always なら選ばない）
    alt 選べる字幕があり、when: always でない
        App->>YouTube: 選択した字幕 JSON3 を要求
        YouTube-->>App: 字幕データ
    else 字幕がないか when: always で、音声認識が有効
        App->>YouTube: 音声だけを要求
        YouTube-->>App: 音声
        App->>Transcriber: 設定のプロファイルで文字起こし
        Transcriber-->>App: 区間データと manifest
        App->>App: 字幕と同じ JSON3 に直す
    end
    App->>Raw: 動画情報・字幕・manifest.json を保存
    App->>Raw: 読み戻してハッシュを検証
    App->>App: 時刻付き段落に整形し、字幕全文との一致を検証
    App->>Source: 文字起こしノートを保存し、取得データと照合
```

#### 3. 生成AIで要約する

```mermaid
sequenceDiagram
    participant App as 要約処理
    participant Profile as 要約プロファイル
    participant Source as source_notes.dir
    participant Bridge as Bridge
    participant AI as 生成AI（CLI / API）

    App->>Profile: prompt.md・output.schema.json・template.md を読む
    App->>App: 版とハッシュを検証
    App->>Source: 文字起こしノートを検証して読む
    Source-->>App: 動画タイトル・URL・字幕全文
    App->>Bridge: 設定の接続プロファイルを渡し、生成を要求
    Bridge->>AI: 生成を要求（1回のみ。自動再試行・接続先の切り替えはしない）
    AI-->>Bridge: 生成結果
    Bridge->>Bridge: JSON を出力スキーマで検証
    Bridge-->>App: 要約データと実行記録
    App->>App: 要約固有の内容制約を検証
```

接続先の呼び出し・認証・タイムアウト・JSON の検証は Bridge が、接続先の設定・プロンプトの管理・内容の検証・保存と再利用の判定はこの CLI が担当します。

#### 4. 要約ノートと実行レポートを保存する

```mermaid
sequenceDiagram
    participant App as tkn-youtube-note
    participant Summary as summary_notes.dir
    participant Reports as state_dir/reports
    actor User as 利用者

    App->>App: template.md で Markdown に整形し、形式を検証
    App->>Summary: 要約ノートを保存
    App->>Reports: 各段階の状態・出力パス・生成条件を JSON で保存
    App-->>User: 標準エラーに完了ログ、標準出力に status・path・report
```

再実行時に要約を再利用できる場合は、手順3（生成AIの呼び出し）が丸ごと省略されます。

### 品質のための検証と生成方針

- 字幕と文字起こしの全文が一致するかを検証します。動画の長さが分かる場合、字幕の末尾と動画の終わりが120秒以上離れていれば停止します。ただし、字幕自体の誤りは文字起こしと要約にもそのまま影響します。
- 文字起こしノートの段落は、文末の記号（`。`・`.` など）で区切ります。別々の文を1つの段落にまとめるとき、`.`・`!`・`?` の後に英字か数字が続くなら、間に空白を入れます（`2.` と `3 more` が `2.3 more` にならないように）。数字に挟まれた `.`（`22.9%` など）は小数点として扱い、文末にしません。字幕の区切りをまたぐ場合（`22.` と `9%`）は、2つの字幕の間に1秒を超える間がないときだけ、小数点と見なします。音声認識の結果は句読点が少ないため、認識の区間の境目も文の境目として扱い、段落の時刻が実際に測った区間の始まりになるようにします。
- 同梱の生成指示は、発言者の主張と事実・例・比喩を区別し、外部知識や根拠のない推測を加えず、論点別に整理するよう求めています。本題と無関係な広告や行動喚起（チャンネル登録の呼びかけなど）は除きます。
- 実行レポートには、生成条件・入力・スキーマのハッシュ、要求モデルと応答モデル、利用量、参考コストなどを取得できた範囲で記録します。不明な値は `null` です。プロンプト・字幕・応答本文を含む生の通信ログは保存しません。

## 既存ノートの保守とアップデート

### CLI を更新する

リポジトリを更新したら、同じフォルダで再インストールします。

```shell
cd "C:\path\to\tkn_youtube_note_pipeline"
uv tool install . --reinstall
tkn-youtube-note --version
```

実行ファイルの競合などで再インストールに失敗する場合に限り、`uv tool install . --force` を使います。

更新で要約プロファイル（出力スキーマやテンプレート）が変わった場合、既存要約を新しい条件で作り直すには `--force` が必要です（[要約が再生成される条件](#要約が再生成される条件)）。作り直さなくても、既存ノートは古い形式のまま検証できます。

### 設定を 2.0.0 に移す

設定ファイルの形式 `1.0.0` は読まなくなりました。`schema_version: "1.0.0"` の設定を読むと、移し先のキーを示してエラーで止まります。
次の表のとおりに書き換え、`schema_version` を `"2.0.0"` にします。ノート・取得データの形と保存場所は変わらないため、作り直しは要りません。

| 1.0.0 のキー                                       | 2.0.0 のキー                                                                      |
| -------------------------------------------------- | --------------------------------------------------------------------------------- |
| `raw_root`                                         | `sources.<name>.raw.dir`                                                          |
| `source_root`                                      | `sources.<name>.source_notes.dir`                                                 |
| `summary_root`                                     | `sources.<name>.summary_notes.dir`                                                |
| `reports_root`                                     | `state_dir`（レポートは `<state_dir>/reports`。既定の場所のままなら書かない）     |
| `generation.active_profile`                        | `generation.default_profile`                                                      |
| `generation.summary_profile`                       | `generation.profiles.<name>.prompt_profile`                                       |
| `generation.profiles.<name>.bridge_profile`        | `generation.profiles.<name>.genai_profile`（`genai_profiles` の名前）              |
| `generation.profiles.<name>.overrides`             | `genai_profiles.<name>` の項目                                                    |
| Bridge の `~/.tkn/genai_bridge/config.yaml` の接続 | `genai_profiles.<name>` に同じ項目を書き写す                                      |

例えば、次の 1.0.0 の設定と Bridge の `codex-high` は、

```yaml
schema_version: "1.0.0"
summary_root: 'C:\path\to\vault\YouTube'
generation:
  summary_profile: default-ja
  active_profile: codex-high
  profiles:
    codex-high:
      bridge_profile: codex-high
```

2.0.0 では次のようになります。

```yaml
schema_version: "2.0.0"
sources:
  youtube:
    summary_notes:
      dir: 'C:\path\to\vault\YouTube'
genai_profiles:
  codex-high:            # Bridge の設定から書き写す
    provider: codex
    model: gpt-6.2-sol
    reasoning_effort: high
    timeout_seconds: 1800
generation:
  default_profile: codex-high
  profiles:
    codex-high:
      genai_profile: codex-high
      prompt_profile: default-ja
```

書き換えたら、`tkn-youtube-note config list` で `selected` と `generationResolved` を確かめてください。
1.0.0 の設定ファイルの相対パスは、コマンドを実行したフォルダが基準でした。2.0.0 では設定ファイルのフォルダが基準です。

CLI オプションも変わりました。`--raw-root`・`--source-root`・`--summary-root` は `--source` と source の設定に、`--reports-root` は `--state-dir` に、`--bridge-profile` は `--genai-profile` に、`--summary-profile` は `--prompt-profile` に替わります。

### ノートの状態を確認する

```shell
tkn-youtube-note validate "<summary-note>"
tkn-youtube-note status "<summary-note>" --prompt-profile default-ja
```

| コマンド   | 確認すること                                                                                                   |
| ---------- | -------------------------------------------------------------------------------------------------------------- |
| `validate` | ノートが、自身の宣言する形式の版の規則に従っているか（要約ノートは版 1.0、1.1、2.0、3.0、4.0、5.0 に対応）      |
| `status`   | `validate` に加え、指定した要約プロファイルと生成条件が一致するか（`currency.is_current`・`currency.differences`） |

古い版のノートでも、その版の規則に従っていれば `valid: true` です。`currency.is_current: false` は「現在のプロファイルとは異なる」という情報であり、エラー扱いにはなりません。

### 発信者で要約を絞り込む

新しく作る要約ノートは、文字起こしノートの `author` を Frontmatter に引き継ぎます。YouTube から取得した場合は投稿元のチャンネル名です。動画の出演者を生成AIに推測させる項目ではありません。

```yaml
author: "Example Channel"
```

文字列または文字列の配列をそのまま引き継ぎ、文字起こしに保存された `[[リンク]]` 表記も保持します。取得できない場合、新規要約では `null` になります。チャンネル名の変更や表記揺れの名寄せは行いません。[Obsidian のプロパティ検索](https://help.obsidian.md/plugins/search#Search%20properties)では、例えば `[author:Example]` のように発信者名で絞り込めます。

既存の要約には、次の操作で不足する `author` だけを補えます。YouTube への再取得や生成AIによる再要約は行いません。

```shell
tkn-youtube-note migrate-notes --authors-only --dry-run --json --full-output
```

表示された JSON を `.local/data/<datetime_work-id>/author-plan.json` へ UTF-8 で保存し、`planned` の変更内容を確認してから適用します。

```shell
tkn-youtube-note migrate-notes --authors-only --apply-plan ".local/data/<datetime_work-id>/author-plan.json" --backup-root .local/backups/20261013T090000_summary-authors --state-dir .local/state/20261013T090000_summary-authors
```

- 選んだ source の `source_notes.dir` と `summary_notes.dir` 内で、動画 URL とノート ID・参照先を照合します。`.local` 配下のバックアップは走査しません。
- 欠落・`null`・空文字・空配列だけを補完します。既に同じ値があれば変更しません。異なる既存値、発信者不明、対応元の重複や矛盾は `blocked` として保持します。
- `--authors-only` は参照修復や形式宣言の変更を行いません。本文、他の項目、日時、レビュー状態、生成時のプロファイル情報も保持します。形式の宣言がない古い要約も補完対象です。
- `author` は過去の要約にも追加できる任意項目です。ノートの `schemaVersion` は維持し、新規生成用テンプレートの版だけを更新しています。補完済みの古いノートを `status` で確認すると、生成時の版を保持しているため現在のテンプレートとは異なると表示される場合があります。
- 計画作成後にノートや文字起こしが変わっていれば適用を拒否します。`--backup-root` に変更前の原本、`--state-dir` の `reports/` に計画と適用結果を保存します。`--backup-root` を省略した場合は従来どおりレポートと同じ実行フォルダにバックアップを保存します。

### 古いノートの参照と形式宣言を修復する

`migrate-notes` は、選んだ source の `source_notes.dir` と `summary_notes.dir` の中を検索し、要約から文字起こしへの参照（`source`）の修復と、一部の古い形式宣言の更新を行います。

> [!WARNING]
> 通常実行はファイルを書き換えます。必ず先に計画を保存して確認してください。

1. 計画を表示します。

   ```shell
   tkn-youtube-note migrate-notes --dry-run --json --full-output
   ```

2. `<datetime_work-id>` は作業開始時の日時と短い作業名に置き換えます。表示された JSON 全体を、UTF-8 の `.local/data/<datetime_work-id>/migration-plan.json` として保存します（進捗メッセージは含めない）。
3. 各項目の状態を確認します。`planned` は変更対象、`blocked` は候補が曖昧・矛盾しているため適用できない項目、`skipped` は対象外です。
4. 確認した計画を適用します。

   ```shell
   tkn-youtube-note migrate-notes --apply-plan ".local/data/<datetime_work-id>/migration-plan.json"
   ```

| 修復対象                                 | 変更内容                                                                                             |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| 文字起こしへの `source` 参照             | 動画 URL・ノート ID・`sourceNoteId`・ファイルの実在を照合し、一意に特定できた場合だけ修復             |
| 修復時の `sourceNoteId`                  | 特定した文字起こしのノート ID を記録                                                                 |
| 版 1.0 を宣言している `type: summary`    | 版 1.1 に変更（欠けているプロンプト情報は補わない）                                                  |
| 版 2.0 を宣言している `type: summary`    | 版 3.0 に変更                                                                                        |
| 形式の宣言がないノート                   | 参照だけを修復（版は推測で付けない）                                                                 |

- 変更するのは計画に載った Frontmatter の項目だけです。本文、独自に追加した項目、`reviewStatus`・`noteId`・`created`・`updated`、BOM、改行コードは保持します。
- 適用時には計画を再計算してファイルのハッシュを照合します。計画後にノートを編集した場合は、計画を作り直してください。
- `blocked` が残っていても `planned` の項目は適用されますが、終了コードは `1` になります。
- 原本のバックアップと対象の対応は `<state_dir>/reports/migrations/` の `result.json` に記録されます。結果を確認し終えるまでバックアップは残してください。修復後にもう一度計画を作り、`unchanged` になっていることを確認すると確実です。

## 開発

### 開発環境

```shell
cd "C:\path\to\tkn_youtube_note_pipeline"
uv sync --locked
uv run pytest
uv run mypy
uv run ruff check .
uv build
```

テストは人工データと差し替えた生成処理で動くため、テストが通っても YouTube への通信や生成AIの認証・品質までは確認できません。

ソースの変更をインストール済みの CLI にすぐ反映したい場合は、editable インストールを使います。

```shell
uv tool install -e . --reinstall
```

通常のソース変更は再インストールなしで反映されます。依存関係・パッケージ定義・エントリーポイントの変更、リポジトリの移動や名前変更の後は、同じコマンドで再インストールしてください。

### Bridge の更新

Bridge は `pyproject.toml` に固定したコミットの ZIP URL から取得し、この CLI と一緒にインストールされます。接続先の設定は、この CLI の `genai_profiles` が持ちます。更新するときは次の順に行います。

1. `pyproject.toml` の URL に含まれるコミット ID を変更する
2. `uv lock` で `uv.lock` を更新する
3. テストを実行し、CLI を再インストールする

### 要約プロファイルを変更する

要約プロファイルはパッケージに同梱されています。

```text
src/youtube_note_pipeline/summary_profiles/
├── default-ja/
│   ├── prompt.md            # 要約の品質基準・出典に忠実であるための規則・各項目の内容
│   ├── output.schema.json   # 生成AIが返す JSON の項目・型・階層
│   └── template.md          # Markdown の Frontmatter・見出し・順序・時刻リンク
└── default-en/
    └── （同じ3ファイル）
```

- プロファイルを追加するときは、同じ構成の3ファイルを用意し、`summary_resources.py` の `BUILT_IN_SUMMARY_PROFILES` に名前を登録します。読み込み・描画・検証をあわせて確認してください。
- 各ファイルの ID・版・SHA-256 は Python 側で検証され、その3つからプロファイル全体のハッシュが計算されます。内容を変えたら版も上げてください（[要約が再生成される条件](#要約が再生成される条件)）。
- 過去の要約ノートの検証規則は [summary_contracts.json](src/youtube_note_pipeline/resources/summary_contracts.json) に保持しています。新しい形式を追加するときは、既存の規則を書き換えずに追記してください。

## 関連資料

- [CLI 出力仕様](docs/cli-output.md)

- [設定例（config.example.yaml）](src/youtube_note_pipeline/resources/config.example.yaml)
- 要約の生成指示：[日本語](src/youtube_note_pipeline/summary_profiles/default-ja/prompt.md) ／ [英語](src/youtube_note_pipeline/summary_profiles/default-en/prompt.md)
- [CLI の定義（cli.py）](src/youtube_note_pipeline/cli.py)
- [過去の要約形式の検証規則（summary_contracts.json）](src/youtube_note_pipeline/resources/summary_contracts.json)
- [tkn_genai_bridge](https://github.com/tuckn/tkn_genai_bridge)
- [テスト](tests/)

## ライセンス

[MIT License](LICENSE)

### YAML の表記

日時・日付はダブルクォート、Windows パスはシングルクォートで囲みます。URL スキーム付きの値はパスの規約から除外します。生成日時は `created`、更新日時は `updated` です。旧 `date` は読み込み時に `created` として扱います。既存日時のオフセットと小数秒は保持します。
