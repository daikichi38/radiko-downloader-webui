# Radiko Downloader WebUI

`radiko.jp` の番組を毎日自動でチェック・ダウンロードし、Emby の「オーディオブック」ライブラリ向けに `.m4a`（MP4メタデータ・カバーアート・チャプター埋め込み済み）＋ `folder.jpg` として保存するアプリに、**ブラウザから番組や設定を管理できる WebUI** を追加したものです。

GitHub でのソース管理（GitHub Actions による GHCR イメージ自動ビルド対応）と **Portainer Stacks** での運用を前提に構成しています。

## 主な機能

- **単発ダウンロード（複数URL・一覧ページ対応）**
  - 個別のタイムフリー URL（`https://radiko.jp/#!/ts/...`）だけでなく、放送回一覧ページ（`https://radiko.jp/r_seasons/...`）も複数行でまとめて指定可能（掲載されている全エピソードを一括ダウンロード）
  - フォルダ名空欄なら番組情報から自動作成（既存フォルダの入力補完・先頭URLの`情報取得`プレビュー・アーカイブ記録ON/OFF対応）
- **番組管理 WebUI**
  - 番組の追加・編集・削除・有効/無効（一時停止）トグル
  - URL からの番組情報自動取得テスト（`情報取得` ボタン）
  - 番組ごとの保存済みファイル数・合計サイズ・最新ファイルの表示
  - 「今すぐ全件チェック」および番組単位の「今すぐ確認」＋「停止リクエスト」
- **保存ファイル / アーカイブ管理**
  - `/downloads` 配下の音声ファイル一覧（フォルダ絞り込み対応）
  - `archive.txt` の検索・個別エントリ削除（0B ファイルや再取得したい回のやり直しに便利）
- **実行ログビューア**
  - 実行中は自動で最新ログをリアルタイム追尾（`OK` / `INFO` / `SKIP` / `WARN` / `ERROR` 色分け）
  - タイムフリー30対象外（1週間以上前の過去回）は `SKIP` として見やすく分類
  - ログは `/config/app.log` にもローテーション保存
- **設定 & 連携**
  - 実行時刻（JST `HH:MM`）・起動時実行の ON/OFF（コンテナ再起動なしで即反映）
  - `config.json` はアトミック書き込みのため、JSON 構文エラーで起動しなくなる事故を防止
  - **Emby 連携**（任意）: 新規保存完了後にライブラリ自動スキャン実行＋テストボタン
  - **ntfy 通知**（任意）: 新規保存やエラー発生時に通知＋テスト送信ボタン
  - **radiko プレミアム**（任意）: エリアフリー / タイムフリー30対応
  - 機密情報（APIキー・パスワード）は環境変数での上書きにも対応
- **既存フォーマット完全互換**
  - 保存パス: `/downloads/<folder>/S{YYYY}E{MMDD}.{番組名}_{YYYY-MM-DD}_{HHMM}.m4a`（長時間番組の分割配信でも上書きされません）
  - タグ: `©nam` = `{YYYY-MM-DD} {HH:MM} {放送回タイトル}`（JST 変換済み）、`©alb` = `{番組名}`、`©day` = `{YYYY-MM-DD}`
  - カバーアート埋め込み + `folder.jpg` 自動生成
  - 既存の `/opt/radiko-dl/config/config.json` と `archive.txt` をそのまま引き継げます

---

## 1. GitHub へ配置する

```bash
git init
git add .
git commit -m "Initial commit: Radiko Downloader WebUI"
git branch -M main
git remote add origin https://github.com/<あなたのユーザー名>/radiko-downloader-webui.git
git push -u origin main
```

Push すると `.github/workflows/docker-publish.yml` が自動実行され、Docker イメージが GitHub Container Registry に公開されます。

```text
ghcr.io/<あなたのユーザー名>/radiko-downloader-webui:latest
```

> **補足**: `yt-dlp` / `yt-dlp-rajiko` を最新に保つため、毎週日曜 03:00 JST にも自動再ビルドされます。リポジトリをプライベートにした場合は、Portainer の Registries に GitHub の Personal Access Token (`read:packages`) を登録してください。パブリックリポジトリであれば認証不要で pull できます。

---

## 2. Portainer でデプロイする

### 方法 A: GHCR イメージを使う（推奨・起動が高速）

1. Portainer の **Stacks → Add stack** を開きます。
2. Name に `radiko-downloader` と入力します。
3. **Web editor** に `docker-compose.yml` の内容を貼り付け、以下の 2 箇所を環境に合わせて書き換えます。
   - `image: ghcr.io/<あなたのユーザー名>/radiko-downloader-webui:latest`
   - `- /path/to/your/emby/radio:/downloads`（実際の Emby ラジオフォルダのパス）
4. **Deploy the stack** をクリックします。

### 方法 B: Portainer の Git Repository から直接ビルドする

1. Portainer の **Stacks → Add stack → Repository** を選択します。
2. Repository URL に `https://github.com/<あなたのユーザー名>/radiko-downloader-webui.git`、Compose path に `docker-compose.yml` を指定します。
3. `docker-compose.yml` の `image:` 行をコメントアウトし、`build: .` のコメントを外して push しておきます。
4. **Deploy the stack** をクリックします。

---

## 3. 既存環境（`/opt/radiko-dl`）からの移行ポイント

- 既存の `config.json` に構文エラー（カンマ抜けなど）があってもコンテナは落ちず、WebUI 上部にエラーバナーが表示されます。WebUI から番組を確認・保存すると、壊れたファイルを `config.json.broken.bak` に退避したうえで自動修復されます。
- 旧構成で使っていた `/opt/radiko-dl/config/downloader.py` と `/opt/radiko-dl/pip-cache` は不要になります（イメージ内に `ffmpeg`・`yt-dlp`・`yt-dlp-rajiko`・`mutagen` を同梱しているため起動が高速です）。
- `network_mode: bridge` を維持しているため、`all predefined address pools have been fully subnetted` エラーを回避できます。
- ブラウザから `http://<NASまたはサーバーのIP>:8085` にアクセスすると WebUI が開きます。

---

## 4. 注意事項（セキュリティ）

- この WebUI にはログイン認証機能を含めていません。**自宅 LAN 内など信頼されたネットワークでのみ公開**してください。インターネットへ公開する場合は、リバースプロキシ（Nginx Proxy Manager / Cloudflare Access / Caddy 等）で認証をかけてください。
- `PUID` / `PGID`（デフォルト `1000:1000`）は、ホストの Emby フォルダを所有するユーザー（例: `microserver`）に合わせて調整してください。
