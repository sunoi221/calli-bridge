[English](../discord.md) | **日本語**

# Discord 通話へのブリッジ

Discord のボイスチャンネルへ、calli の電話音声を中継します。

## 前提

- Python 3.11+
- `uv sync --extra discord`
- Discord Bot トークン
- Bot を招待したサーバー（ギルド）ID
- ボイスチャンネル ID
- Bot の権限: `Connect`、`Speak`、`Send Messages`（通知用。必要なら `Use Voice Activity`）
- 招待時のスコープ: `bot` と `applications.commands`（スラッシュコマンド用）
- calli 側で `phoned --backend hfp --audio` と `phone audio` が動作している

## Bot の準備

1. https://discord.com/developers/applications で Application / Bot を作成
2. Bot トークンを取得（他人に見せない）
3. OAuth2 URL Generator で `bot` と `applications.commands` スコープ、
   `Connect` / `Speak` / `Send Messages` を選び、サーバーへ招待
4. Discord の設定 → 詳細設定 →「開発者モード」を ON
5. サーバー名とボイスチャンネルを右クリック →「ID をコピー」

## 起動

```sh
export DISCORD_BOT_TOKEN=...
export DISCORD_GUILD_ID=123456789012345678
export DISCORD_VOICE_CHANNEL_ID=234567890123456789
# 任意: 通知先（既定はボイスチャンネルのチャット）
# export DISCORD_TEXT_CHANNEL_ID=456789012345678901

uv run --extra discord calli-bridge discord
```

ログ例:

```text
INFO calli_bridge.discord: registered 6 slash commands
INFO calli_bridge.discord: joining Discord voice channel 234567890123456789
INFO calli_bridge.discord: discord ready (48 kHz stereo, DAVE v1)
INFO calli_bridge.bridge: calli=in call (audio bridge connected); ...
```

## コマンドで電話を操作する

スラッシュコマンドは起動時に**そのサーバーだけ**に登録されるので、すぐ使えます。

| コマンド | 動作 |
|---|---|
| `/call number:<番号>` | 発信 |
| `/answer` | 着信に応答 |
| `/reject` | 呼び出し中の着信を拒否 |
| `/hangup` | 切断 |
| `/status` | calli と通話の状態 |
| `/help` | 一覧 |

- スラッシュコマンドは、そのコマンドを使えるサーバーメンバーなら誰でも実行
  できます。限定したい場合は Discord の「サーバー設定 → 連携サービス」で
  コマンド権限を調整してください。
- 着信・発信・通話開始・終了は通知チャンネルに投稿されます。
- 通話が `active` になると、音声は自動でこのボイスチャンネルに流れます。

例: 着信を受ける

1. 通知「📞 着信: +81...」が出る
2. `/answer`
3. 電話の相手の声がボイスチャンネルに流れる。終わったら `/hangup`

## 仕組み

- 送信: `discord.AudioSource` を実装し、20 ms ごとに 48 kHz stereo s16le
  （3840 bytes）を返す。Discord の音声スレッドから `read()` が呼ばれる。
  送信キューは 120 ms までにして、時計のずれで遅延が溜まらないようにする。
- 受信: `discord-ext-voice-recv` の `VoiceRecvClient` と `AudioSink` を使う。
  `AudioSink.write()` は別スレッドから話者ごとに呼ばれるので、話者別の
  バッファ（40 ms 溜まってから再生開始、最大 100 ms）に入れる。
- 20 ms ごとに全話者をミキシング → 16 kHz に変換 → 640 bytes に
  チャンク化して calli へ送る。

## DAVE（E2E 暗号化）について

Discord のボイスは DAVE で E2E 暗号化されています。

- 送信: discord.py 2.7 以降が `davey` で暗号化する（そのまま動く）
- 受信: `discord-ext-voice-recv` 0.5.2 は輸送層の暗号しか外さないので、
  そのままだと Opus デコーダに DAVE の暗号文が渡り、**雑音か無音**になる

本アダプタは `install_dave_receive()` で voice-recv の受信経路
（`PacketRouter.feed_rtp`）に復号処理を足し、discord.py が持っている DAVE
セッションで話者ごとに復号してから Opus デコードさせます。

- 暗号化されていないフレーム（移行中など）と無音フレームはそのまま通す
- 鍵がまだない・話者が分からないパケットは捨てる（Opus の欠損補間が効く）
- `-v` を付けると 5 秒ごとに `DAVE receive: N decrypted, ...` を出す。
  復号に失敗し続けると警告を出す

```sh
uv pip list | grep -Ei 'discord|davey|pynacl'
```

**`davey` は 0.1.x にしてください**（`pyproject.toml` で `<0.2` に固定済み）。
davey 0.2 は鍵の切り替えに `prepare_transition` / `execute_transition` の
呼び出しを必要としますが、discord.py 2.7 はそれを呼びません。そのため DAVE
セッションが ready にならず（ログに `DAVE v1 NOT ready`）、discord.py は Bot の
音声を暗号化せずに送り、Discord に捨てられます。参加者には何も聞こえません。

voice-recv は Opus のデコードに 1 回失敗すると受信スレッドごと止まるので、
本アダプタはその 1 パケットを無音に置き換えて受信を続けます。

## 制限

- Bot は 1 つのボイスチャンネルにのみ参加します。
- DAVE の受信復号は voice-recv の内部（`PacketRouter.feed_rtp`）に差し込んで
  います。voice-recv が DAVE に正式対応したら、この差し込みは不要になります。
- 実アカウントでの動作はこの環境では未検証です。
- Discord の仕様変更（DAVE など）の影響を受けます。

## 確認チェックリスト

- [ ] `calli-bridge probe` で `phone audio` に接続できる
- [ ] `calli-bridge loopback` で電話との音声が往復する
- [ ] `discord ready` がログに出る（`DAVE v1` か `off`）
- [ ] `/status` に応答がある
- [ ] `/call <自分の別の電話>` で発信でき、通知が出る
- [ ] 電話が `active` のとき、Discord 側で相手の声が聞こえる
- [ ] Discord 側で話すと、電話の相手に届く（`-v` で `DAVE receive` の
      decrypted が増えている）
- [ ] 2 人同時に話しても、電話側で両方の声が聞こえる
- [ ] `/hangup` で切れ、「通話終了」が通知される
- [ ] 通話終了後も `calli-bridge` が落ちず、次の通話で再び流れる
