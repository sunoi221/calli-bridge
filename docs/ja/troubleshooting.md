[English](../troubleshooting.md) | **日本語**

# トラブルシューティング

まず `-v` を付けると、接続・状態・フレーム数のログが増えます。

```sh
uv run calli-bridge -v probe
```

## `probe` が `unavailable` になる

- `phone audio` が動いているか確認
- `CALLI_AUDIO_URL` が正しいか確認（既定 `ws://127.0.0.1:8765/ws`）
- `phone audio` を別ポートで起動した場合は `--calli-url` を合わせる
- calli の `/ws` は `phone audio` が表示するトークンが必要です。URL に
  `?token=<トークン>` を付けるか、`phone audio --token <トークン>` で固定した値を
  使ってください
- calli は `127.0.0.1` バインド + SSH トンネル前提。別マシンから直接
  `0.0.0.0` で公開しない

```sh
ss -ltnp | grep 8765
```

## `status: waiting for an active call` のまま

`phone audio` は通話が `active` になるまで PCM を流しません。

```sh
./target/release/phone status
./target/release/phone dial +819012345678 --yes
# または着信に phone answer
```

`phone watch` で状態を確認できます。

## `busy: another audio client is already connected`

`phone audio` は同時 1 クライアントです。ブラウザのタブや別の
`calli-bridge` を閉じてから再接続してください。

## 電話側に音が届かない / 電話の声が聞こえない

まず 5 秒ごとのログ行を見ると、どこで止まっているか分かります:

```text
calli=in call (audio bridge connected); phone->chat 250 frames (peak -23 dBFS),
chat->phone 180 frames (peak -30 dBFS); telegram: account speaking allowed, ...
```

| ログ | 意味 |
|---|---|
| `calli=busy: ...` / `this bridge receives NO phone audio` | 別のクライアント（ブラウザのタブ。VS Code のポート転送で開いたものも含む）が `phone audio` を使っている |
| `phone->chat 0 frames` で通話中 | calli から電話音声が来ていない（`phone audio` のログを確認） |
| `phone->chat ... (peak silent)` | 電話音声が無音で届いている |
| Telegram `account NOT in the voice chat` / `muted by an admin` | ブリッジのアカウントが音声チャットにいない・発言禁止 |
| Discord `NOT playing` / `SERVER-MUTED` / `SUPPRESSED` | Bot の再生が止まっている・ミュートされている |
| Discord `DAVE v1 NOT ready` が続く | E2E 暗号の鍵交換が終わっていない。Bot の音声は Discord に捨てられる。`davey` が 0.2 以上になっていないか確認（0.1.x 必須） |
| Telegram `NOT in the call (bridge connection lost)` / `The userbot is not in a call` | ブリッジが音声チャットから外れた。ほぼ「同じアカウントで Telegram アプリから参加した」のが原因 |
| `phone->chat ... N dropped` が多い | 電話音声の取りこぼし。ブリッジの CPU 負荷を確認 |

Telegram は**ブリッジと別のアカウントで聞いてください**。Telegram では
1 アカウントが同じ音声チャットに同時に 1 か所からしか参加できないため、
同じアカウントでアプリから参加すると、ブリッジが追い出されます。

- 通話が `active` か
- `phone audio` のログに `bridge started` が出ているか
- `loopback` で電話との往復ができているか
- HFP の SCO ノードが見えているか（calli の `docs/network-audio.md`）
- Telegram / Discord 側でミュート・発言禁止になっていないか

## チャットのコマンド（/call など）

### 「cannot connect to phoned」（daemon_unavailable）

- `phoned --backend hfp --audio` が動いているか
- `phone` CLI と同じソケットを見ているか。`CALLI_SOCKET` を使っているなら
  calli-bridge にも同じ値を渡す（`--calli-socket` でも可）

### Discord にスラッシュコマンドが出ない

- 招待 URL に `applications.commands` スコープを含めたか
- ログに `registered 6 slash commands` が出ているか
- Discord クライアントを再読み込み（Ctrl+R）

### Telegram でコマンドに反応しない

- 送ったのが `TELEGRAM_CHAT_ID` のグループか
- コマンドが `/call` のように `/` で始まっているか（`-v` で受信ログを確認）

## Telegram

### `no active group call` / 参加できない

- 対象のグループ / チャンネルで**音声チャットを開始**してから起動する
- アカウントがグループに参加しているか
- `TELEGRAM_CHAT_ID` が正しいか（`-100...` または `@username`）

### ログインできない

- `api_id` / `api_hash` が正しいか
- 初回の確認コード・2 段階認証を完了したか
- 壊れたセッションを削除してやり直す場合:

```sh
rm -f calli-bridge.session calli-bridge.session-journal
```

### 音声が片方向だけ

- 送信: `cannot send to Telegram (...)` が出ていないか（音声チャットが
  終わった・追い出された）。10 ms 単位で送るので、旧版で出ていた
  「Cannot Add 10 ms audio」系の失敗は起きない
- 受信: `stream_frame` のハンドラが登録されているか
- アカウントがミュートされていないか

## Discord

### Bot がチャンネルに参加しない

- `DISCORD_GUILD_ID` / `DISCORD_VOICE_CHANNEL_ID` が正しいか
- Bot に `Connect` 権限があるか
- Bot トークンが正しいか

### 受信が雑音・無音

- Discord の DAVE（E2E 暗号化）の影響。本アダプタが受信を復号します。
  `-v` で 5 秒ごとの `DAVE receive: N decrypted, M dropped` を確認:
  - decrypted が増えない・dropped だけ増える → 鍵交換が終わっていない。
    Bot を一度退出させて再起動
  - `Discord audio cannot be decrypted (DAVE)` の警告 → 理由がログに出る
- `discord.py>=2.7` と `davey` が入っているか:

```sh
uv pip list | grep -Ei 'discord|davey|pynacl'
```

- 送信だけなら DAVE の影響を受けません。まず電話 → Discord の片方向を確認

## アカウントなしで calli 側を E2E 確認する

calli の `scripts/fake-audio` と mock バックエンドを使うと、実機・実アカウント
なしで WebSocket とブリッジを確認できます。

```sh
# calli リポジトリで
cd path/to/calli
export PATH="$PWD/scripts/fake-audio:$PATH"
export CALLI_SOCKET=/tmp/calli-bridge-e2e/phoned.sock
export CALLI_FAKE_PLAYBACK=/tmp/calli-bridge-e2e/playback.pcm
export CALLI_AUDIO_TOKEN=test-token
rm -rf /tmp/calli-bridge-e2e && mkdir -p /tmp/calli-bridge-e2e

./target/debug/phoned --backend mock >/tmp/calli-bridge-phoned.log 2>&1 &
./target/debug/phone audio --listen 127.0.0.1:18766 >/tmp/calli-bridge-audio.log 2>&1 &
sleep 1
./target/debug/phone dial +819012345678 --yes
sleep 1

# calli-bridge 側で
cd path/to/calli-bridge
uv run calli-bridge --calli-url 'ws://127.0.0.1:18766/ws?token=test-token' loopback --seconds 3

# 書き込まれた PCM を確認（トーンが送られている）
wc -c /tmp/calli-bridge-e2e/playback.pcm
```

期待されるログ:

```text
INFO calli_bridge.calli: connected to ws://127.0.0.1:18766/ws?token=test-token
INFO calli_bridge.calli: calli status: in call (audio bridge connected)
INFO calli_bridge.bridge: bridge stopped (146 frames to chat, 146 frames to phone)
```

`playback.pcm` に 640 bytes の倍数でトーンが書き込まれていれば、
calli → 本アダプタ → calli の往復が動いています。

## テスト

```sh
uv run --extra dev pytest
```

実アカウント・実通話は不要です。テストは次を確認します:

- 16k ↔ 48k のリサンプリング長・定数信号の保持・8 kHz 以上の除去・
  フレーム境界の連続性
- 複数話者のミキシング
- 制御ソケット（疑似 phoned）での /call /answer /reject /hangup /status と通知
- DAVE 受信復号の差し込み（暗号化・平文・無音・鍵なし）
- ステレオ ↔ モノラル変換
- 640 bytes のフレーム分割（端数保持）
- `phone audio` WebSocket の状態・受信・送信・分割フレームの再構成
- ブリッジの双方向転送と無音の維持
