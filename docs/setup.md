# セットアップ手順

## A. 画面の起動とLAN公開

frontend の待ち受けアドレスは環境変数 `LAN_IP` / `TAILSCALE_IP`、ポートは `config/config.yaml` の `frontend.port` で決まる（producer-desk と同じ方式）。
バックエンドは常に `127.0.0.1` で待ち受け、LAN公開の対象にならない（ブラウザは frontend の `/api/*` 中継経由でアクセスする）。

`LAN_IP` / `TAILSCALE_IP` は、シェルの環境変数のほか、展開先ルートの `.env`（`KEY=VALUE` 形式。サンプルは配布物の `.env.example`）にも書ける。`.env` は `scripts/start.sh` / `scripts/service.sh` が読み込み、シェルで指定済みの環境変数が優先される。`.env` は `.gitignore` 対象。

プロセス名（`ps` でどのアプリか判別するため）は `.env` の `FRONTEND_PROCESS_NAME` / `BACKEND_PROCESS_NAME` で変えられる。未設定なら `deep-tracker-frontend` / `deep-tracker-backend`、空文字なら従来の名前（`next-server` / `python`）のまま。使える文字は英数字と `. _ -` のみ。動作確認用インスタンス（`scripts/dev-instance.sh`）は末尾に `-dev` が付く。停止は従来どおりPIDファイルで行い、名前では探さない（`pkill` / `killall` は使わない）。backend の名前反映には `setproctitle` が必要なため、既存の環境では `cd backend && uv sync` を再実行する（未実行でも従来の名前で起動し、ログに警告が出る）。確認は `ps -axo pid,comm,command`。

tarball での配布・更新（`dist/SETUP.md`、`dist/scripts/migrate.sh`）とリリース手順は `CONTRIBUTING.md` を参照。

```bash
cd backend && uv sync && cd ..
(cd frontend && npm install)
scripts/start.sh               # backend と frontend をバックグラウンドで起動
scripts/stop.sh                # 両方を停止（未起動でもエラーにならない）
scripts/backend_start.sh       # backend だけ起動（frontend_start.sh / backend_stop.sh / frontend_stop.sh も同様）
```

- `scripts/start.sh` は frontend が未ビルドなら自動で `npm run build` する。`/api/*` の中継先（`BACKEND_URL`）は実行時に読まれるため、`backend.port` を変えてもビルドし直しは不要開発サーバで起動するには `FRONTEND_MODE=dev scripts/start.sh`
- PID は `logs/deep-tracker.<instance>.{backend,frontend}.pid`、ログは `logs/{backend,backend.stderr,frontend}.log` に出る（[ログ](#6-ログ)の日次ローテーションを参照）。`instance` ごとにPIDが分かれるため、展開先を分ければ並行稼働できる
- `scripts/start.sh` / `stop.sh` は `{backend,frontend}_{start,stop}.sh` を順に呼ぶ（start は backend → frontend、stop は frontend → backend）。PID・ログ・環境変数（`FRONTEND_MODE` / `LAN_IP` / `TAILSCALE_IP`）は一括と個別で共通のため、片方だけの再起動や、一括起動→個別停止の混在ができる。プロセス単位で管理するツールへは個別スクリプトを登録する。launchd 登録中は個別 start も拒否される
- 二重起動は拒否される。異常終了でPIDファイルが残っていても、次の `scripts/start.sh` は起動できる

| 設定 | 動作 |
|---|---|
| 環境変数 | 動作 |
|---|---|
| 未指定（既定） | `127.0.0.1` で待ち受け、このマシンからのみ閲覧できる |
| `LAN_IP=<このマシンのLAN IP>` | そのIPで待ち受け、同じネットワーク内の別デバイスから `http://<IP>:<frontend.port>` で閲覧できる |
| `TAILSCALE_IP=<このマシンのtailnet IP>` | そのIPで待ち受け、tailnet内の別デバイスから閲覧できる |
| 両方を指定 | エラーで起動しない |

`0.0.0.0`（全インターフェース）では待ち受けない。

LAN公開する手順:

1. `scripts/stop.sh` で停止する
2. `LAN_IP=192.168.0.10 scripts/start.sh`（tailnet なら `TAILSCALE_IP=100.x.y.z scripts/start.sh`）で起動する。以前の `frontend.host` が `config.yaml` に残っているとエラーになるため、削除する
3. 別デバイスのブラウザから `http://<このマシンのIP>:3700` を開く。開けない場合は macOS のファイアウォール設定を確認する

> **リスク**: 本アプリに認証はない。`LAN_IP` / `TAILSCALE_IP` を指定すると、同じネットワーク（tailnet）に接続できる全員が購読フィードの閲覧・追加・削除、既読操作などを行える。
> 自宅などの信頼できるネットワーク内に限り、外出時は VPN 経由でアクセスすること。インターネットへ直接公開（ポート開放など）してはならない。

# 常時起動（backend / frontend）

`scripts/start.sh` は手動起動のため、Mac の再起動やクラッシュで止まる。launchd の per-user LaunchAgent に登録すると、ログイン時に自動で起動し、落ちても再起動する（定期実行バッチと同じ方式）。

## 1. 登録

```bash
cd backend && uv sync && cd ..
(cd frontend && npm install)
scripts/service.sh install     # LAN公開する場合は LAN_IP=192.168.0.10 scripts/service.sh install
```

- frontend が未ビルドなら先にビルドする。`backend/.venv/bin/python` と `node` を直接起動し、`nohup` / PIDファイルは使わない
- ジョブ名は `com.nosetech.deep-tracker.<instance>.{backend,frontend}`（instance ごとに別サービス）
- `LAN_IP` / `TAILSCALE_IP` / `DEEP_TRACKER_CONFIG` / `FRONTEND_PROCESS_NAME` / `BACKEND_PROCESS_NAME` は launchd に渡らないため、**install 時の値が plist に固定される**。変えるときは値を指定して `install` を再実行する
- `PATH` は install したシェルの値を引き継ぐ（`node` / `uv` / `claude` の場所のため）。`claude` が見つからない場合は `ai.command` に絶対パスを指定する
- 再実行で更新できる。`scripts/start.sh` で起動中のときは、先に `scripts/stop.sh` が必要

## 2. 操作

| コマンド | 動作 |
|---|---|
| `scripts/service.sh status` | 登録状況・状態・pid を表示する |
| `scripts/service.sh restart` | 再起動する（`config.yaml` の変更を反映する） |
| `scripts/service.sh stop` | 停止する（plist は残る。次回ログイン時に再び起動する） |
| `scripts/service.sh start` | `stop` したサービスを起動する |
| `scripts/service.sh uninstall` | 停止して登録を解除し、plist を削除する |

- 登録中は `scripts/start.sh` が「常時起動に登録されている」と表示して止まる（二重起動の防止）。手動起動したいときは `stop` か `uninstall` する
- 設定変更（`config.yaml`）は `restart` で反映する。バッチ（fetch / summary）は次回の起動から反映される

## 3. 複数バージョンの並行稼働

`config.yaml` の `instance` / ポート / DBパスを分けた別の展開先で `scripts/service.sh install` を実行する。Label に instance が含まれるため別サービスとして登録される。定期実行バッチとは別のジョブなので干渉しない。

## 4. ログ

`logs/backend.log` / `logs/backend.stderr.log` / `logs/frontend.log`（`scripts/start.sh` と同じ場所。ローテーションは下記「6. ログ」と同じ）。launchd の plist も `StandardOutPath` へ直接出さず、`bash -c` 経由でローテータへパイプする。

## 5. 注意

- LaunchAgent はユーザーがログインしている間だけ動く。ログイン前から動かす必要がある場合は LaunchDaemon が要るが、起動ユーザーや `claude` CLI のログイン状態に影響するため本機能の対象外
- Mac がスリープすると、LAN内の他端末やSlackのリンクから使えない。必要なら `caffeinate` や「システム設定 > 省エネルギー」でスリープを防ぐ（本機能の対象外）
- launchd 配下から `claude` を実行するため、サマリ生成で Keychain のログイン状態が引き継がれるかを実機で確認すること

# 定期取得バッチ

購読フィードを launchd で定期的に自動取得する手順。対象は macOS（per-user LaunchAgent）。

## 1. 前提

```bash
cd backend && uv sync
cp config/config.yaml.example config/config.yaml   # 展開先ルートで実行。必要に応じて編集
```

- `instance`: launchd ジョブ名に使われる。バージョンを並行稼働する場合は展開先ごとに別の値にする
- `db.path`: 展開先ごとに別のファイルにする
- `feed.fetch_interval_minutes`: フィードの既定の取得間隔（分）。フィード個別に指定した値があればそちらが優先される

## 2. 登録

```bash
scripts/fetch-job.sh install
```

- ジョブ名は `com.nosetech.deep-tracker.<instance>.fetch`。plist は `~/Library/LaunchAgents/` に生成される
- launchd は既定で300秒ごとにバッチを起動する（`FETCH_TICK_SECONDS=600 scripts/fetch-job.sh install` で変更可）。
  起動のたびに、取得間隔を過ぎた有効フィードだけを取得する。取得間隔より短い値にすること
- 設定ファイルを変更した場合は、次回のバッチ起動から反映される（バッチは毎回設定を読み直す）。
  `instance` を変えた場合は、旧 instance で `uninstall` してから `install` し直す

## 3. 操作

| コマンド | 内容 |
|---|---|
| `scripts/fetch-job.sh status` | 登録状況を表示する |
| `scripts/fetch-job.sh start` | 今すぐ1回実行する（取得間隔を過ぎたフィードのみ対象） |
| `scripts/fetch-job.sh stop` | 実行中のバッチを停止する（定期実行の登録は残る） |
| `scripts/fetch-job.sh run` | launchd を介さず、ターミナルで1回実行する（動作確認用） |
| `scripts/fetch-job.sh uninstall` | 登録を解除する |

## 4. 複数バージョンの並行稼働

展開先ディレクトリごとに `config/config.yaml` の `instance` と `db.path`・ポートを分け、それぞれの展開先で
`scripts/fetch-job.sh install` を実行する。ジョブ名に `instance` が含まれるため、別ジョブとして登録される。
多重起動防止のロックファイルは DB と同じディレクトリ（`<db.path の親>/fetch.lock`）に置かれ、
DBを分けていれば互いに干渉しない。

## 5. 多重起動の防止

バッチは起動時に排他ロックを取り、別のバッチが実行中ならスキップして正常終了する（ログに記録される）。
ロックはOSが管理するため、プロセスが異常終了しても残骸で止まることはない。

## 6. ログ

秘匿情報はログに残さない。`httpx` / `httpcore` のINFO（リクエストURLを出す）は止め、さらにログのハンドラで Slack Webhook URL・設定済みの `slack.webhook_url`・URLクエリの認証情報（`token` / `key` / `secret` / `password` / `auth` / `sig` を含むキーの値）を `***` に置換する。

| ファイル | 内容 |
|---|---|
| `logs/fetch.log` | バッチの実行結果。1回ごとに「有効・対象・新規記事・失敗」の件数と、失敗したフィードのURL・原因を記録する |
| `logs/fetch.launchd.log` | ログ設定前のクラッシュなど、launchd が受け取った標準出力・標準エラー（通常は空に近く、肥大化しない） |
| `logs/backend.log` | backend（uvicorn 含む）のログ |
| `logs/backend.stderr.log` | backend の標準出力・標準エラー（起動前のクラッシュ・未捕捉例外など、logging を経由しない出力） |
| `logs/frontend.log` | frontend（Next.js）の標準出力・標準エラー |
| `logs/summary.log` | サマリ生成バッチのログ |
| `logs/backup.log` | DBバックアップのログ |

いずれも **JST 0時に日次ローテーション**し、終わった日のファイルは `*.log.YYYY-MM-DD` になる。保持日数は `config.yaml` の `logging.retention_days`（既定 7、1以上の整数。不正値は起動時エラー）で、超えた世代は自動で削除される。変更の反映にはアプリの再起動が必要。

- `backend.log` は backend が logging で直接書く。`backend.stderr.log` / `frontend.log` は、本体の出力を `python -m deep_tracker.log_rotator --path <file>` へパイプして書き出す（`scripts/start.sh` も launchd の plist も同じ方式）。シェルの `>>` だと、ローテーション後も旧ファイルへ書き続けてしまうため使わない
- 以前のバージョンが作ったサイズ基準の世代（`*.log.1` 等）は自動削除の対象外。不要なら手で消す。ローテーション方式の変更前から残る `backend.log` / `frontend.log` は、次の起動時に前日付の `*.log.YYYY-MM-DD` として切り出される
- `scripts/dev-instance.sh`（動作確認用）は `.dev-run/` に出すだけで、ローテーションしない

```bash
tail -f logs/fetch.log
```

# サマリの定期実行

サマリを launchd で定期的に自動生成する手順。前提は「定期取得バッチ」と同じ（`config/config.yaml` を用意済みであること）。

## 1. 周期の設定

`config/config.yaml` の `summary.interval` で決める。既定は `weekly`。

| 値 | 生成される期間（ローカル時刻） | 生成の時期（最速） |
|---|---|---|
| `daily` | 前日 0:00〜当日 0:00 | 毎日 0:00 以降 |
| `weekly`（既定） | 前週の月曜 0:00〜今週の月曜 0:00（月曜〜日曜） | 毎週月曜 0:00 以降 |
| `monthly` | 前月 1日 0:00〜今月 1日 0:00 | 毎月1日 0:00 以降 |

実行時刻の指定はできない。期間の区切り（0:00）以降の最初のバッチ起動で生成される。サマリ画面のサイドバー下部には、この周期と次回実行予定（次の区切り）が表示される。

変更後は次回のバッチ起動から反映される（バッチは毎回設定を読み直す）。

## 2. 登録

```bash
scripts/summary-job.sh install
```

- ジョブ名は `com.nosetech.deep-tracker.<instance>.summary`（instance ごとに別ジョブ）
- launchd は既定で3600秒ごとに起動する（`SUMMARY_TICK_SECONDS=1800 scripts/summary-job.sh install` で変更可）。
  期間が終わった後の最初の起動で生成される。生成済みの期間は何もしない。失敗した期間は次回の起動で再試行する（3回連続で失敗したら止める。利用制限は回数に数えない）
- 操作（`uninstall` / `start` / `stop` / `status` / `run`）は `scripts/fetch-job.sh` と同じ
- launchd 経由のジョブは `PATH` が `/usr/bin:/bin:/usr/sbin:/sbin` に限られ、`claude` が見つからない。`config/config.yaml` の `ai.command` に `which claude` の絶対パスを指定する（例: `command: /Users/<user>/.local/bin/claude`）

## 3. 動作

- 同じ期間のサマリが成功済み・実行中の場合は二重に生成しない
- 対象期間に記事が無い場合は生成しない
- AI処理が失敗した場合は、`status=failed` のサマリを記録して終了する。その場では再試行せず、次回の起動で再試行する。同じ期間で3回連続して失敗したら、それ以降は再試行しない（ログに警告が出る）
- AIの利用制限に達した場合は、`status=rate_limited` のサマリを記録し、残りのグループは呼び出さずに中断する。失敗回数には数えず、解除されるまで起動のたびに再試行する（対象は直近に完了した期間なので、次の期間に入ると前の期間は再試行しない）。ログは ERROR ではなく WARNING になる
- 成功時は期間・トピック見出し・GUIへのリンクがSlack通知される（`slack.enabled: true` の場合）。失敗も通知されるが、`slack.notify_on_failure: false` で止められる。利用制限の通知は同じ期間につき1回だけ（解除予定を含む）。送信できなかった場合は次回の起動で再送する（通知済みの目印を兼ねる `rate_limited` の記録は、送れなければ残さない）
- 通知内のリンクは `slack.base_url` があればそれを、なければ `LAN_IP` / `TAILSCALE_IP`（未指定なら `localhost`）と `frontend.port` から作る。launchd 経由のジョブには `LAN_IP` / `TAILSCALE_IP` が渡らないため、LAN公開時は `base_url` にアドレスを指定する
- 多重起動は `<db.path の親>/summary.lock` で防ぐ

ログは `logs/summary.log`（日次ローテーション。「6. ログ」参照）。launchd が受け取った出力は `logs/summary.launchd.log`。

# 記事の翻訳

日本語以外の記事は、取得時にAIでタイトルと本文を日本語に翻訳する（AIジョブ `translate_article`。バックエンドが処理する）。設定は `config/config.yaml` の `translation`（変更はアプリの再起動で反映）。

| 項目 | 既定 | 説明 |
|---|---|---|
| `translation.enabled` | `true` | 取得時に日本語以外の新着記事を自動で翻訳ジョブに投入するか。`false` でも記事詳細の「日本語に翻訳」から手動で翻訳できる |
| `translation.max_per_fetch` | `20` | 1回の取得（1フィード）で自動投入する件数の上限（新しい順）。超過分は未翻訳のまま残り、手動で翻訳できる |

- 定期取得バッチ（launchd）が投入したジョブも、起動中のバックエンドが処理する。バックエンドが停止中は待機したまま残り、起動後に処理される
- 利用制限などで失敗しても自動リトライはしない。記事は原文のまま表示され、画面から再試行できる
- AIの利用制限に達した場合は、キューに残っているAIジョブ（翻訳と、画面の「今すぐサマリを生成」）も実行せずに止める（画面では利用制限として表示され、解除後に再試行できる）。定期サマリのバッチはキューを使わないため対象外
- 本文が長い記事（20,000文字超）は先頭のみ翻訳する

# おすすめ（記事のスコアリング）

興味情報とフィードバック履歴（興味コンテキスト）をもとに、AIが記事ごとに0〜100のスコアと理由を付け、スコアの高い記事を「おすすめ」として表示する。設定は `config/config.yaml` の `recommend`（変更はアプリの再起動で反映）。

| 項目 | 既定 | 説明 |
|---|---|---|
| `recommend.enabled` | `true` | おすすめを有効にするか。`false` なら取得時の自動採点をしない |
| `recommend.window_days` | `14` | 採点対象は直近N日に公開された記事（1以上） |
| `recommend.max_per_fetch` | `50` | 1回の取得処理（定期取得バッチの1回分、またはフィード登録・今すぐ取得の1回分）の後に自動採点する件数の上限（全フィード合計・新しい順、1以上）。超過分は画面の「再計算」で採点できる |
| `recommend.batch_size` | `10` | 1回のAI呼び出しで採点する記事数（1〜50） |
| `recommend.min_score` | `60` | おすすめとして表示するスコアの下限（0〜100）。画面のフィルタで一時的に変更できる |

- 自動採点は未採点の新規記事のみ。既存のスコアは自動では上書きしない（Claude Code の利用枠を節約するため）
- 興味情報・フィードバックを変更すると、それ以前のスコアは「古い」と表示される。画面の「再計算」で対象期間の全記事を採点し直せる
- 範囲外の値は起動時にエラーになる

# 調査指示（記事の調査依頼issue）

記事に対して調査内容を指示すると、AIが調査依頼のGitHub issueの案を作り、承認後に指定のリポジトリへissueを作成する。設定は `config/config.yaml` の `investigation`（変更はアプリの再起動で反映）。

| 項目 | 既定 | 説明 |
|---|---|---|
| `investigation.enabled` | `false` | 調査指示を有効にするか。`true` のときは `repository` が必須 |
| `investigation.repository` | なし | issueを作成するリポジトリ（`owner/name` 形式。形式が不正だと起動時にエラー） |
| `investigation.labels` | `[]` | 作成するissueに付けるラベル名のリスト（リポジトリに存在するラベルのみ） |
| `investigation.github_command` | `gh` | `gh` CLI の実行パス。launchd では PATH が限られるため、絶対パス（`which gh`）を推奨 |

- issueは設定ファイルのトークンではなく、`gh` CLI のログイン済み認証で作成する。事前に `gh auth login` で、`repository` にissueを作成できるアカウントでログインしておく（確認: `gh auth status`）。launchd で動かす場合も同じユーザーでログインしておくこと
- **公開範囲に注意**: `repository` が公開リポジトリの場合、記事の要約や調査の指示がそのまま誰にでも見える形で公開される。非公開リポジトリを指定することを推奨する。画面には投稿先リポジトリ名を常に表示する
- 必要な権限は、`repository` への issue 作成（`gh auth login` のアカウントが対象リポジトリに書き込み／issue作成権限を持つこと）。ラベルは自動作成しないため、`labels` に指定したラベルは事前にリポジトリへ作っておく（無いと `gh` が失敗し、承認し直せる）
- 再起動時に、計画作成中のまま残った調査指示は「失敗（アプリの再起動により中断されました）」、issue作成中のまま残ったものは「失敗（GitHub 上で作成済みか確認してください）」として整理される。後者は作成済みかを自動判定しないため、確認してから承認し直すこと

# DBバックアップ

DB（`db.path`）には記事・サマリ・既読状態・フィード購読・フィードバック履歴がすべて入っており、失うと復元できない。毎日3:00（既定。`install HH:MM` で変更可）に自動バックアップする。

## 1. 設定

`config/config.yaml` の `backup` セクション（変更は再起動ではなく、次回のバックアップ実行から反映される）。

```yaml
backup:
  dir: ~/Backups/deep-tracker # 保存先。相対パスは展開先基準
  retention_days: 30 # 保持日数（1以上の整数。不正値はエラー）
```

- 保存先は `<backup.dir>/<instance>/`、ファイル名は `deep-tracker-<instance>-YYYYmmdd-HHMMSS.db`（JST）。`instance` ごとに分かれるため、並行稼働するバージョン間で衝突しない
- `backup` セクションが無い設定ファイル（旧バージョンから移行したもの）でも、既定値で動作する

## 2. 登録・操作

```sh
scripts/backup-job.sh install
```

- ジョブ名は `com.nosetech.deep-tracker.<instance>.backup`（instance ごとに別ジョブ）。既定は毎日3:00に実行する（`install HH:MM` で変更可）
- 操作（`uninstall` / `start` / `stop` / `status` / `run`）は `scripts/fetch-job.sh` と同じ。今すぐ取るなら `scripts/backup-job.sh start`（または `run`）

## 3. 動作

- SQLite のオンラインバックアップAPIでコピーするため、アプリの稼働中でも整合したバックアップが取れる
- 一時ファイルに書いて `PRAGMA integrity_check` で検証してから確定する。失敗した場合は不完全なファイルを残さず、ログに記録し、`slack.notify_on_failure` が true ならSlack通知する
- `backup.retention_days` を超えたバックアップを削除する（自分の `instance` のファイル名パターンのみ）
- DBがまだ無い場合はスキップして正常終了する

ログは `logs/backup.log`（日次ローテーション。「6. ログ」参照）。launchd が受け取った出力は `logs/backup.launchd.log`。

## 4. リストア

```sh
scripts/service.sh stop      # または scripts/stop.sh。アプリを停止する
cp ~/Backups/deep-tracker/<instance>/deep-tracker-<instance>-<日時>.db <db.path>
rm -f <db.path>-wal <db.path>-shm    # 残っていれば削除する
scripts/service.sh start     # または scripts/start.sh
```

リストア用のスクリプトは用意していない。起動時にスキーマは自動で引き上げられる。
