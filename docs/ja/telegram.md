[English](../telegram.md) | **日本語**

# Telegram 通話へのブリッジ

calli の電話音声を Telegram に中継します。Bot は音声通話に参加できないため、
**ユーザーアカウント**（MTProto / Telethon）を使います。

## 最初に: アカウントは 2 つ必要です

Telegram では、1 つのアカウントが同じ通話に入れるのは **1 か所からだけ**です。

- ブリッジがアカウント A で通話に入っているとき、同じ A で Telegram アプリから
  入ると、ブリッジが追い出されます（ログに `The userbot is not in a call`）。
- 自分のアカウントが送った音声は、自分には聞こえません。

なので「ブリッジ用のアカウント」と「聞く人のアカウント」を分けてください。
ブリッジ用にはサブアカウント（別の電話番号）を推奨します。メインのアカウントを
自動操作（userbot）に使わずに済みます。

| モード | 起動オプション | 聞き方 |
|---|---|---|
| グループ（既定） | `--chat-id` | グループの音声チャットに参加して聞く。複数人で聞ける |
| 1 対 1 | `--call-user` | 電話がつながると、ブリッジが Telegram の個人通話をかけてくる |
| グループ + チャンネルとして参加（実験的） | `--chat-id` + `--join-as` | 下の「join_as の実験」参照 |

## 前提

- Python 3.11+
- `uv sync --extra telegram`
- https://my.telegram.org/apps の `api_id` / `api_hash`
- ブリッジ用アカウントがグループに参加していて、発言できる（グループモード）
- 音声チャットが動いていなければブリッジが開始します（開始する権限が必要。
  なければ先に手動で開始しておく）
- calli 側で `phoned --backend hfp --audio` と `calli audio` が動作している

## 起動

```sh
export TELEGRAM_API_ID=123456
export TELEGRAM_API_HASH=abcdef0123456789
export TELEGRAM_CHAT_ID=-1001234567890   # または @username

uv run --extra telegram calli-bridge telegram
```

初回起動時:

1. 電話番号を聞かれる
2. Telegram に届く確認コードを入力
3. 2 段階認証が有効ならパスワードを入力

成功すると `calli-bridge.session` が作られます。次回以降は再利用されます。

起動ログの例:

```text
INFO calli_bridge.telegram: joining Telegram voice chat -1001234567890
INFO calli_bridge.telegram: telegram ready (48000 Hz stereo); ...
INFO calli_bridge.bridge: calli=in call (audio bridge connected); ...
```

## 1 対 1 モード（`--call-user`）

```sh
export TELEGRAM_CALL_USER=@your_main_account   # 聞く人（ブリッジとは別のアカウント）
unset TELEGRAM_CHAT_ID                         # 任意: 設定するとコマンドはそのグループで受ける

uv run --extra telegram calli-bridge telegram
```

1. 聞く人がブリッジ用アカウントとの**個人チャット**で `/call +81...` を送る
   （聞く人はコマンドを自動で許可されます）
2. 電話がつながると、ブリッジが聞く人に Telegram 通話をかける。出ると相手の声が流れる
3. 電話が切れると、Telegram 通話も切れる
4. 着信の通知もこの個人チャットに届く。`/answer` で出ると、Telegram 通話がかかってくる

- Telegram 通話に 45 秒出ない・拒否した場合は、個人チャットに通知します
  （電話はつながったまま。`/hangup` で切れます）。
- Telegram 通話だけ切った場合も同じく通知します。
- 先に一度、聞く人からブリッジ用アカウントへメッセージを送っておくと、
  ユーザー名の解決や通話の許可で困りにくくなります。

## join_as の実験（`--join-as`）

アカウントが 1 つしかないときの実験用オプションです。ブリッジが、そのアカウントが
管理している**チャンネル**として音声チャットに参加します。

`TELEGRAM_JOIN_AS` には、その音声チャットで Telegram が許している名義
（アプリの「表示名を選択」に出るもの）の ID を入れます。自分が管理する
チャンネルや、管理者ならグループ自身（匿名管理者として参加）が候補になります。
候補は次で確認できます:

```sh
uv run --extra telegram calli-bridge telegram-chats --join-as-for <TELEGRAM_CHAT_ID>
```

グループとチャンネルの ID 一覧は次で出せます
（ブリッジを止めた状態で実行。同じセッションファイルを使うため）:

```sh
uv run --extra telegram calli-bridge telegram-chats
```

```text
              id  kind     role    title
  -1001234567890  channel  owner   example-channel   ← TELEGRAM_JOIN_AS
  -1001234567891  group    owner   example-group          ← TELEGRAM_CHAT_ID
```

```sh
export TELEGRAM_CHAT_ID=-1001234567890      # 音声チャットのあるグループ
export TELEGRAM_JOIN_AS=@your_channel        # 自分が作ったチャンネル

uv run --extra telegram calli-bridge -v telegram
```

その後、Telegram アプリから**同じアカウント本人として**同じ音声チャットに入ります。

- **動けば:** ブリッジはチャンネル名で参加者一覧に出て、アプリ側で相手の声が聞こえる
- **動かなければ:** ブリッジかアプリのどちらかが追い出される。ブリッジ側なら、ログに
  `cannot send to Telegram` / `NOT in the call` が出る

**実験結果（2026-12-11）: アカウント 1 つでは動きませんでした。** グループ自身の
名義（匿名管理者）でブリッジが参加した後、同じアカウント本人としてアプリから
参加した瞬間に、ブリッジが追い出されました（`The userbot is not in a call`）。
Telegram は名義に関係なく、1 アカウントにつき同じ音声チャットへの接続を 1 つに
制限しています。

`--join-as` は、2 つ目のアカウントでブリッジを動かすときに「ブリッジをグループ名や
チャンネル名で表示したい」場合には使えます。

## 通話の開始

calli 側で発信するか、着信に応答します:

```sh
./target/release/calli dial +819012345678 --yes
# または
./target/release/calli answer
```

電話が `active` になると、Telegram 側に相手の声が流れ、Telegram 側の声が
電話の相手へ流れます。

### チャットのコマンドで操作する

同じグループのチャットに次のメッセージを送ります。

| メッセージ | 動作 |
|---|---|
| `/call +819012345678` | 発信 |
| `/answer` | 着信に応答 |
| `/reject` | 呼び出し中の着信を拒否 |
| `/hangup` | 切断 |
| `/status` | calli と通話の状態 |
| `/help` | 一覧 |

- コマンドはそのチャットに投稿できる人なら誰でも使えます。限定したい場合は
  グループの参加者や権限で制御してください。
- 返事はそのメッセージへの返信として、ブリッジのアカウントが投稿します。
- 着信・発信・通話開始・終了はグループに通知されます。

## 仕組み

- `pytgcalls.MediaStream(ExternalMedia.AUDIO, AudioParameters(48000, 2))` で
  外向きの音声ストリームを開く
- `pytgcalls.RecordStream(True, AudioParameters(48000, 2))` で受信を開始
- 受信フレームは `filters.stream_frame(Direction.INCOMING, Device.MICROPHONE)`
  で受け取り、48 kHz stereo → 48 kHz mono → 16 kHz mono に変換して calli へ
- 受信フレームは参加者ごと（ssrc ごと）に届くので、**ミキシングしてから**変換する
- calli から来た 16 kHz mono フレームは 48 kHz mono → 48 kHz stereo に変換し、
  **10 ms（1920 bytes）ずつ** `send_frame(chat_id, Device.MICROPHONE, pcm)` で送信。
  NTgCalls は外部音声を WebRTC の `Add10MsData` に渡すため、10 ms 単位でないと
  受け付けられない
- 送信に失敗したとき（音声チャットが終わった等）と復帰したときはログに出す

## 制限

- **聞く側はブリッジと別の Telegram アカウントが必要です**（冒頭参照）。
- 1 対 1 モードはブリッジ側から発信するだけです。Telegram の着信を受けて電話に
  つなぐことはしません。
- アカウントがミュート / 発言禁止だと音声が届きません。
- Telegram 側の Opus エンコード / デコードは PyTgCalls に任せています。
- 1 つの `calli-bridge` プロセスは 1 つのグループか 1 人のユーザーだけを扱います。
- 実アカウントでの動作はこの環境では未検証です。

## 確認チェックリスト

- [ ] `calli-bridge probe` で `calli audio` に接続できる
- [ ] `calli-bridge loopback` で電話との音声が往復する
- [ ] `telegram ready` がログに出る
- [ ] グループで `/status` を送ると返信がある
- [ ] `/call <自分の別の電話>` で発信でき、通知が出る
- [ ] 電話が `active` のとき、Telegram 側で相手の声が聞こえる
- [ ] Telegram 側で話すと、電話の相手に届く
- [ ] `/hangup` で切れ、「通話終了」が通知される
- [ ] 通話終了後も `calli-bridge` が落ちず、次の通話で再び流れる
