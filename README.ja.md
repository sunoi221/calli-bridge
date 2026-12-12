# calli-bridge

[English](README.md) | **日本語**

calli の電話音声を **Telegram / Discord の通話**へ中継する、最小構成の**応用例**です。

calli 本体とは別プロジェクトです。calli のクレートや内部プロトコルには依存せず、
`phone audio` が公開している WebSocket（16 kHz mono PCM）だけを使います。
「calli の CLI / API が他言語・別プロジェクトから汎用的に使えるか」を確かめる
ための実装でもあります。

> **状態: 実験的（MVP）**
> calli 側は疑似音声で E2E 確認済みです。Telegram / Discord の実アカウント・
> 実通話での確認は、この開発環境ではアカウントを用意できないため未実施です。
> 手順と既知の制約をこの README と `docs/ja/` にまとめています。

## できること

```
Telegram 通話 (ユーザーアカウント / MTProto)
        │  PyTgCalls
        ▼
   calli-bridge  ◀── WebSocket ──▶  phone audio  ── pw-cat ── HFP SCO
        ▲
        │  discord.py + voice-recv
Discord 通話 (Bot)
```

- 電話の相手の声 → Telegram / Discord の通話参加者へ
- Telegram / Discord 側の声 → 電話の相手へ
- 電話が無音・未通話の間は、チャット側へ 20 ms ごとに無音を送って通話を維持
- チャットのコマンドで電話を操作（`/call` 発信、`/answer` 応答、`/reject` 拒否、
  `/hangup` 切断、`/status` 状態）。着信・通話開始・終了はチャットに通知
- `probe` / `loopback` で、チャットアカウントなしに calli 側だけを確認可能

Telegram と Discord は**どちらか一方**を選んで起動します（両方同時に使う場合は
同じ calli 音声に 2 クライアント接続することになるため、現状の `phone audio` では
できません。`phone audio` は 1 クライアント制限です）。

## チャットからの通話操作

`calli-bridge telegram` / `calli-bridge discord` は、音声の中継に加えて calli の
制御ソケット（`phone` CLI と同じ `phoned.sock`、calli の `docs/protocol.md`）で
電話を操作できます。

| コマンド | 動作 | calli での相当 |
|---|---|---|
| `/call <番号>` | 発信（`/dial` も可） | `phone dial <番号> --yes` |
| `/answer` | 着信に応答 | `phone answer` |
| `/reject` | 呼び出し中の着信を拒否 | 着信中の `phone hangup` |
| `/hangup` | 発信中・通話中の通話を切る | `phone hangup` |
| `/status` | calli と通話の状態 | `phone status` |
| `/help` | コマンド一覧 | |

通知の例（`phone watch` のイベントから作ります）:

```text
📞 着信: +819012345678
応答: /answer　拒否: /reject
🔊 通話開始: +819012345678（このボイスチャットに中継中。切る: /hangup）
📴 通話終了: +819012345678（1分23秒）
```

- コマンドはそのチャットに投稿できる人なら誰でも使えます。限定したい場合は
  チャットの参加者・チャンネル権限で制御してください。実際の電話番号から
  発信できる点に注意してください。
- calli は着信に自動応答しません（calli の方針）。`/answer` で応答します。
- 制御ソケットは `CALLI_SOCKET`、なければ calli と同じ既定パスを使います。
  `--calli-socket` でも指定できます。音声だけにする場合は `--no-commands`。

## 必要環境

- calli 側
  - `phoned --backend hfp --audio` が動いている
  - `phone audio` が動いている（既定 `ws://127.0.0.1:8765/ws`）
  - 電話が `active` になると PCM が流れる
  - calli の `/ws` は起動ごとのトークンで保護されています。`CALLI_AUDIO_URL` /
    `--calli-url` に `?token=<トークン>` を付けるか、`phone audio --token <トークン>`
    で固定した値を使ってください
- このプロジェクト側
  - Python 3.11 以上
  - [uv](https://docs.astral.sh/uv/)（推奨）または pip
- Telegram
  - `api_id` / `api_hash`（https://my.telegram.org/apps）
  - 通話に参加できる**ユーザーアカウント**（Bot は通話に参加できません）
  - グループ / チャンネルで**音声チャットを開始済み**であること
- Discord
  - Bot トークン
  - Bot を招待したサーバーの ID と、ボイスチャンネル ID
  - Bot に `Connect` / `Speak` 権限

## インストール

```sh
cd path/to/calli-bridge

# Telegram を使う場合
uv sync --extra telegram

# Discord を使う場合
uv sync --extra discord

# 両方入れる場合
uv sync --extra telegram --extra discord
```

pip の場合:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[telegram]'
```

## まず calli 側を確認する

calli リポジトリで:

```sh
cd path/to/calli
cargo build --release

# ターミナル 1
./target/release/phoned --backend hfp --audio

# ターミナル 2
./target/release/phone audio
```

calli-bridge 側で疎通確認:

```sh
cd path/to/calli-bridge
uv run calli-bridge probe
```

出力例:

```text
calli:  ws://127.0.0.1:8765/ws
status: waiting for an active call
audio:  0 frames in 5.0s (0.0s)
hint: audio only flows while a call is active; ...
```

電話を発信または応答して `active` にすると、`status` が
`in call (audio bridge connected)` になり、フレーム数が増えます。

### アカウントなしで音声を試す（loopback）

```sh
uv run calli-bridge loopback --seconds 10
```

- 電話の相手には 440 Hz のトーンが流れます
- 電話から戻ってきた音声のフレーム数とレベル（dBFS）をログに出します
- 通話を `active` にしてから実行してください

HFP の音声経路そのものを確認するのに使えます。Telegram / Discord の設定前に
ここが通れば、calli 側は準備できています。

## Telegram

### 1. API キーとアカウント

https://my.telegram.org/apps で `api_id` と `api_hash` を取得します。

### 2. 音声チャットを開始

対象のグループ / チャンネルで音声チャットを開始し、使うアカウントを参加させて
おきます。Bot は音声通話に参加できないため、このアダプタは**ユーザーアカウント**
として参加します。

### 3. 起動

```sh
export TELEGRAM_API_ID=123456
export TELEGRAM_API_HASH=abcdef0123456789
export TELEGRAM_CHAT_ID=-1001234567890   # または @username

uv run --extra telegram calli-bridge telegram
```

初回は電話番号・確認コード（必要なら 2 段階認証）を聞かれます。ログイン情報は
`calli-bridge.session` に保存されます（`.gitignore` 済み。**認証情報なので
コミット・共有しないでください**）。

起動後、calli 側で発信または応答します:

```sh
./target/release/phone dial +819012345678 --yes
```

`calli-bridge` のログに `telegram ready` とフレーム数が出れば中継されています。
同じグループのチャットで `/call +819012345678` と送っても発信できます
（`docs/ja/telegram.md`）。

### 注意

- **ブリッジ用と、聞く人用の 2 つの Telegram アカウントが必要です。** 1 つの
  アカウントは同じ通話に 1 か所からしか入れず、同じアカウントでアプリから入ると
  ブリッジが追い出されます。
- 聞き方は 2 通り: グループの音声チャット（`--chat-id`）か、電話がつながったら
  ブリッジが個人通話をかけてくる 1 対 1 モード（`--call-user`）。
  アカウント 1 つで試す実験用に `--join-as`（チャンネルとして参加）もあります。
  詳しくは `docs/ja/telegram.md`。
- 音声チャットが動いていなければ、ブリッジが開始します（権限が必要）。
- アカウントがミュート・発言禁止になっていないか確認してください。
- PyTgCalls は LGPL-3.0 です。未改変のランタイム依存として使っています。

## Discord

### 1. Bot を用意

Discord Developer Portal で Bot を作り、`bot` と `applications.commands` の
スコープ、`Connect` / `Speak` / `Send Messages` 権限を付けてサーバーへ招待します。
ボイスチャンネルの ID とサーバー（ギルド）ID は、Discord の「開発者モード」で
右クリック →「ID をコピー」で取得できます。

### 2. 起動

```sh
export DISCORD_BOT_TOKEN=...
export DISCORD_GUILD_ID=123456789012345678
export DISCORD_VOICE_CHANNEL_ID=234567890123456789

uv run --extra discord calli-bridge discord
```

Bot がボイスチャンネルに参加し、calli の音声を流します。スラッシュコマンド
（`/call` など）はそのサーバーに登録され、通知はボイスチャンネルのチャットに
投稿されます（`DISCORD_TEXT_CHANNEL_ID` で変更可）。受信には
`discord-ext-voice-recv` を使います（安定版 discord.py は送信専用のため）。

### 注意

- Discord は 48 kHz / ステレオ固定です。calli の 16 kHz / モノラルから変換します。
- Discord のボイスは DAVE（E2E 暗号化）されています。送信は discord.py が
  暗号化しますが、`discord-ext-voice-recv` 0.5.2 は受信の DAVE 復号をしません。
  本アダプタが discord.py の DAVE セッション（`davey`）で受信音声を復号します
  （`discord_voice.install_dave_receive`）。
- 複数人が同時に話した場合は、話者ごとにバッファしてミキシングしてから電話へ
  送ります。

## 音声形式

| 区間 | 形式 |
|---|---|
| calli `phone audio` ↔ 本アダプタ | 16 kHz mono s16le、20 ms = 320 samples = 640 bytes |
| 本アダプタ → Telegram | 48 kHz stereo s16le、10 ms = 1920 bytes ずつ（WebRTC の単位） |
| Telegram → 本アダプタ | 48 kHz stereo s16le（参加者ごと。ミキシングして 16 kHz へ） |
| 本アダプタ ↔ Discord | 48 kHz stereo s16le、20 ms = 3840 bytes |

リサンプリングは 48 タップの窓関数付き sinc フィルタ（ポリフェーズ）です。
48k→16k で 8 kHz 以上を落として折り返し雑音を防ぎ、16k→48k でイメージを
抑えます。フィルタの状態は 20 ms フレームをまたいで保持するので、継ぎ目に
クリック音が出ません。

Opus のエンコード / デコードは Telegram・Discord 側のライブラリが行います。

## コード構成

```text
src/calli_bridge/
├─ cli.py           # probe / loopback / telegram / discord
├─ calli.py         # phone audio WebSocket クライアント（再接続・状態・チャンク化）
├─ control.py       # phoned 制御ソケットのクライアント（dial/answer/hangup/watch）
├─ commands.py      # チャット共通の /call /answer /reject /hangup /status と通知
├─ bridge.py        # 20 ms 周期で双方向に PCM を流す
├─ audio.py         # PCM 定数、リサンプラ、ミキサ、ステレオ変換、トーン生成
├─ loopback.py      # アカウント不要の確認用トランスポート
├─ telegram.py      # Telethon + PyTgCalls
└─ discord_voice.py # discord.py + discord-ext-voice-recv
tests/              # リサンプラ、ミキサ、WebSocket、ブリッジ、コマンド、DAVE のテスト
docs/               # Telegram / Discord の詳細手順とトラブルシューティング
```

`transport.py` の `AudioTransport` を実装すれば、別の通話基盤（SIP、WebRTC など）
も同じブリッジに接続できます。

## calli 側へのフィードバック（汎用 CLI としての評価）

この別プロジェクトから使ってみた所感です。実アカウントでの通話は未検証ですが、
calli の公開インターフェースだけでブリッジを組めることは確認できました。

**良かった点**

- 音声は `phone audio` の WebSocket、通話操作は文書化された制御ソケット
  （NDJSON）だけで完結し、calli の Rust クレートには依存せずに済んだ。
  別言語・別リポジトリのアダプタ境界として十分使える。
- 16 kHz mono / 640 bytes / 20 ms という形式が固定で分かりやすく、フレーム処理が
  単純になった。
- `phone audio` は通話が `active` になるまで待つので、アダプタ側で通話状態を
  ポーリングしなくても音声だけを流せばよい。
- `phone audio --listen` と `CALLI_SOCKET` が分かれていて、テスト用の疑似環境を
  作りやすかった。

**あると嬉しいもの**

- 音声 WebSocket に機械可読な状態イベント（例: `{"event":"call_active",...}`）が
  あると、通話の開始・終了に合わせて Telegram / Discord へ自動参加・退出できる。
  現状のテキスト状態は人間には分かりやすいが、パースに頼る必要がある。
- 複数クライアント対応（ブラウザとアダプタの同時接続）。現状は 1 クライアント制限。
- Opus など圧縮音声の選択肢。PCM は実装が簡単な反面、WAN では帯域を使う。
- `phone audio` の接続先を CLI 引数だけでなく環境変数でも指定できると、
  コンテナや systemd から扱いやすい（`CALLI_AUDIO_URL` 相当）。

## テスト

```sh
uv run --extra dev pytest
```

実アカウント・実通話は不要です。calli の疑似音声を使った手動 E2E は
`docs/ja/troubleshooting.md` にあります。

## セキュリティと制約

- `phone audio` はトークンで保護された `127.0.0.1` バインドを前提です。LAN に
  直接公開しないでください。別マシンから使う場合は SSH トンネルを使います。
- Telegram のセッションファイルと Discord の Bot トークンは認証情報です。
  コミット・共有しないでください。Telegram は専用アカウントの利用を推奨します。
- `phone audio` は同時 1 クライアントです。ブラウザで開いている場合は閉じてください。
- 通話が `active` でない間は音声が流れません（チャット側には無音を送ります）。
- チャットのコマンドは、そのチャットに投稿できる人なら誰でも実際の電話番号で
  発信できます。必要な場合はチャットの参加者やチャンネル権限で制限してください。
- 自動で通話に参加 / 退出する機能はありません。`calli-bridge` を起動したまま
  通話を開始してください。
- エコーキャンセル、Opus のチューニング、長時間安定性は未対応・未検証です。

## コントリビューション

日本語・英語どちらのコントリビューションも歓迎します。共通のルールは calli の
[CONTRIBUTING.ja.md](https://github.com/sunoi221/calli/blob/main/CONTRIBUTING.ja.md)
を参照してください。

## ライセンス

このプロジェクトは Apache-2.0 です（`LICENSE`）。

実行時に使う主な依存:

| 依存 | ライセンス |
|---|---|
| websockets | BSD-3-Clause |
| Telethon | MIT |
| PyTgCalls / NTgCalls | LGPL-3.0 |
| discord.py | MIT |
| discord-ext-voice-recv | MIT |
| davey | MIT |
| PyNaCl | Apache-2.0 |

詳細は `THIRD_PARTY_NOTICES.md` を参照してください。LGPL のライブラリは
未改変のランタイム依存として import しており、本プロジェクトのコードには
含めていません。
