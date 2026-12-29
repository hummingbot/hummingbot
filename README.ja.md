![Hummingbot](https://github.com/user-attachments/assets/3213d7f8-414b-4df8-8c1b-a0cd142a82d8)

----
[![License](https://img.shields.io/badge/License-Apache%202.0-informational.svg)](https://github.com/hummingbot/hummingbot/blob/master/LICENSE)
[![Twitter](https://img.shields.io/twitter/url?url=https://twitter.com/_hummingbot?style=social&label=_hummingbot)](https://twitter.com/_hummingbot)
[![Youtube](https://img.shields.io/youtube/channel/subscribers/UCxzzdEnDRbylLMWmaMjywOA)](https://www.youtube.com/@hummingbot)
[![Discord](https://img.shields.io/discord/530578568154054663?logo=discord&logoColor=white&style=flat-square)](https://discord.gg/hummingbot)

[English](./README.md) | 日本語

Hummingbotは、中央集権型または分散型の取引所で実行できる自動取引戦略（**ボット**）を設計・デプロイするためのオープンソースフレームワークです。過去1年間で、Hummingbotユーザーは140以上の取引所で340億ドルを超える取引量を生み出しました。

Hummingbotのコードベースは、Apache 2.0オープンソースライセンスの下で無料かつ公開されています。私たちのミッションは、知識を共有しコードベースに貢献するアルゴリズムトレーダーと開発者のグローバルなコミュニティを作ることで、**高頻度取引を民主化する**ことです。

## クイックリンク

* [ウェブサイトとドキュメント](https://hummingbot.org): Hummingbot公式サイトとドキュメント
* [インストール](https://hummingbot.org/installation/): さまざまなプラットフォームへのHummingbotのインストール
* [Discord](https://discord.gg/hummingbot): 世界中のHummingbotコミュニティの主要な交流の場
* [YouTube](https://www.youtube.com/c/hummingbot): Hummingbotを最大限に活用するための動画
* [Twitter](https://twitter.com/_hummingbot): Hummingbotに関する最新のお知らせ
* [報告された取引量](https://reporting.hummingbot.org/): すべてのHummingbotインスタンスの報告取引量
* [ニュースレター](https://hummingbot.substack.com): 新リリースごとにニュースレターをお届けします

## はじめに

### Condor（AIハーネス）

**[Condor](https://github.com/hummingbot/condor)** は、エージェント型の戦略とボットインスタンスを構築・実行するためのAIハーネスです。LLMによる意思決定を、Hummingbot APIを介した決定的な取引執行に接続し、TelegramまたはWebダッシュボードで制御します。始めるには **[condor.hummingbot.org](https://condor.hummingbot.org/)** をご覧ください。

### `hbot` CLI

Hummingbotクライアントを直接実行するための推奨方法は、ソースからインストールする **`hbot` コマンドラインインターフェース** です。`hbot` は取引ボットを非対話的に実行・制御・監視します。ボットの起動/停止、設定の作成と調整、取引・PnL・ログ・ステータスの読み取りを、すべてスクリプト可能で、コンパクトなMarkdownと安定した終了コードで行えます。完全なリファレンスは **[hbot CLIガイド](hummingbot/cli/README.md)** をご覧ください。

[AnacondaまたはMiniconda](https://www.anaconda.com/download) が必要です。

```bash
# Clone the repository
git clone https://github.com/hummingbot/hummingbot.git
cd hummingbot

# Create the conda environment, build extensions, and expose the `hbot` CLI
make install

# Activate the environment
conda activate hummingbot
hbot --help
```

`hbot` をconda環境の外で使うには、`make link-cli` を実行してホストのPATHに追加します。

初回使用時、`hbot` は取引所APIキーを暗号化するキーストアのパスワードを求めます。スクリプトやエージェントのワークフローなどで非対話的に実行する場合は、`HBOT_PASSWORD` を設定するか `--password-stdin` を渡してください。

次に設定を作成し、`simple_pmm` **ペーパートレードスクリプト** を実行します。これはライブのBinance市場データに対して取引をシミュレートするため、APIキーは不要です:

```bash
hbot create simple_pmm --name conf_paper_bot.yml \
     --set exchange=binance_paper_trade --set trading_pair=BTC-USDT
hbot start conf_paper_bot.yml                          # run it (one bot per install)
hbot status                                            # check on it
hbot stop                                              # stop gracefully
```

**ライブ** で取引するには、取引所のAPIキーを接続し、`pmm_mister` のような **戦略コントローラー** を実行します。これはボット実行中に設定をライブで調整できる再利用可能なV2戦略です:

```bash
hbot connect binance                                   # store API keys (encrypted)
hbot create pmm_mister --name conf_my_bot.yml \
     --set connector_name=binance --set trading_pair=BTC-USDT --set total_amount_quote=100
hbot start conf_my_bot.yml                             # run it (one bot per install)
```

コマンドの完全なリファレンスとオントロジー: **[hbot CLIガイド](hummingbot/cli/README.md)**。

### Docker

コンテナを使いたいですか？`hbot` は同じように動作します。[Docker Compose](https://docs.docker.com/compose/install/) をインストールし、次を実行してください:

```bash
git clone https://github.com/hummingbot/hummingbot.git
cd hummingbot
make setup            # answer `y` to "Include Gateway?" to add the DEX middleware
make deploy           # start the container (interactive client by default)
make link-cli         # put the `hbot` command on your host PATH (dispatches into the container)

hbot --help           # same commands as the source install above
```

`make link-cli` はコンテナ内で `hbot` を実行する小さなラッパーをインストールするため、上記のコマンドはすべてソースインストールでもDockerでも同一です。（または、スキップして `docker exec -it hummingbot hbot <command>` を使用してください。）コンテナをインタラクティブクライアントではなく `hbot` 専用にするには、`make deploy` の前に `docker-compose.yml` の `command: tail -f /dev/null` のコメントを外してください。詳細は [Dockerでの実行](hummingbot/cli/README.md#running-in-docker) をご覧ください。

### インタラクティブクライアント（TUI）

従来のフルスクリーンクライアントはDockerのデフォルトです:
`make deploy` の後、`docker attach hummingbot` を実行します。またはソースから `make install && make run` で実行します。Gatewayを含めると開発モード（暗号化されていないHTTP）で起動します。本番用のHTTPSには `DEV=false` フラグを使用し、`gateway generate-certs` を実行してください。
詳細は [開発モードと本番モード](https://hummingbot.org/gateway/installation/#development-vs-production-modes) をご覧ください。

---

包括的なインストール手順とトラブルシューティングについては、[インストール](https://hummingbot.org/installation/) ドキュメントをご覧ください。

## 戦略

Hummingbotは、アルゴリズム取引戦略を構築・実行するためのいくつかのフレームワークを提供しています。全体像は [戦略ドキュメント](https://hummingbot.org/strategies/) をご覧ください:

* **[スクリプト](./scripts)**: 単一ファイルのPython戦略で、独自のボットを最も簡単に作成・カスタマイズできます。例: [`simple_pmm.py`](./scripts/simple_pmm.py)（基本的なマーケットメイキングスクリプト）。
* **[コントローラー](./controllers)**: 設定をバックテストでき、実行中にライブでデプロイ・調整できる再利用可能なV2戦略。例: [`pmm_mister.py`](./controllers/generic/pmm_mister.py)（多機能なマーケットメイキングコントローラー）。
* **[エグゼキューター](./hummingbot/strategy_v2/executors)**: 一般的なパターン（ポジション、DCA、グリッド、アービトラージ、XEMM、TWAP、LP）の注文ライフサイクルを管理する自己完結型のビルディングブロック。例: [`position_executor`](./hummingbot/strategy_v2/executors/position_executor) は、トリプルバリアのリスク管理を備えた方向性ポジションを管理します。
* **[V1戦略](./hummingbot/strategy)**: Pure Market Making、Avellaneda Market Making、Cross-Exchange Market Makingなどの従来のレガシー戦略。例: [`cross_exchange_market_making`](./hummingbot/strategy/cross_exchange_market_making) は、ある取引所でマーケットメイキングを行い、別の取引所で約定をヘッジします。

## 取引所コネクター

Hummingbotのコネクターは、さまざまな種類の取引所向けのRESTおよびWebSocket APIインターフェースを標準化し、最小限の変更で多くの取引所に展開できる高度な取引戦略を構築できるようにします。

### コネクターの種類

取引所コネクターは3つの主要なカテゴリに分類されます:

* **CLOB CEX**: 資金をカストディする中央指値注文板を持つ中央集権型取引所。APIキーで接続します。
  - **Spot**: スポット市場での取引
  - **Perpetual**: 無期限先物市場での取引

* **CLOB DEX**: オンチェーンの中央指値注文板を持つ分散型取引所。ノンカストディアルで、ウォレットキーで接続します。
  - **Spot**: オンチェーンでのスポット市場取引
  - **Perpetual**: オンチェーンでの無期限先物取引

* **AMM DEX**: 自動マーケットメーカー（AMM）プロトコルを使用する分散型取引所。ノンカストディアルで、Gatewayミドルウェア経由で接続します。
  - **Router**: 最適なスワップルートを見つけるDEXアグリゲーター
  - **AMM**: 従来の定積（x*y=k）プール
  - **CLMM**: カスタム価格範囲を持つ集中流動性マーケットメーカープール

### 取引所スポンサー

以下の取引所が、ブローカーパートナーシップとスポンサーシップを通じてHummingbotの開発と維持を支援してくださっていることに感謝します。

| 取引所 | 種類 | サブタイプ | コネクターID | 割引 |
|------|------|------|-------|----------|
| [Backpack](https://hummingbot.org/exchanges/backpack/) | CLOB CEX | Spot, Perpetual | `backpack`, `backpack_perpetual` | [![Sign up for Backpack using Hummingbot's referral link!](https://img.shields.io/static/v1?label=Sponsor&message=Link&color=orange)](https://backpack.exchange/join/1tvdqfkk) |
| [Binance](https://hummingbot.org/exchanges/binance/) | CLOB CEX | Spot, Perpetual | `binance`, `binance_perpetual` | [![Sign up for Binance using Hummingbot's referral link for a 10% discount!](https://img.shields.io/static/v1?label=Fee&message=%2d10%25&color=orange)](https://accounts.binance.com/register?ref=CBWO4LU6) |
| [Bitget](https://hummingbot.org/exchanges/bitget/) | CLOB CEX | Spot, Perpetual | `bitget`, `bitget_perpetual` | [![Sign up for Bitget using Hummingbot's referral link!](https://img.shields.io/static/v1?label=Sponsor&message=Link&color=orange)](https://www.bitget.com/expressly?channelCode=v9cb&vipCode=26rr&languageType=0) |
| [Derive](https://hummingbot.org/exchanges/derive/) | CLOB DEX | Spot, Perpetual | `derive`, `derive_perpetual` | [![Sign up for Derive using Hummingbot's referral link!](https://img.shields.io/static/v1?label=Sponsor&message=Link&color=orange)](https://www.derive.xyz/invite/7SA0V) |
| [Gate.io](https://hummingbot.org/exchanges/gate-io/) | CLOB CEX | Spot, Perpetual | `gate_io`, `gate_io_perpetual` | [![Sign up for Gate.io using Hummingbot's referral link for a 20% discount!](https://img.shields.io/static/v1?label=Fee&message=%2d20%25&color=orange)](https://www.gate.io/referral/invite/HBOTGATE_0_103) |
| [Hyperliquid](https://hummingbot.org/exchanges/hyperliquid/) | CLOB DEX | Spot, Perpetual | `hyperliquid`, `hyperliquid_perpetual` | - |
| [KuCoin](https://hummingbot.org/exchanges/kucoin/) | CLOB CEX | Spot, Perpetual | `kucoin`, `kucoin_perpetual` | [![Sign up for Kucoin using Hummingbot's referral link for a 20% discount!](https://img.shields.io/static/v1?label=Fee&message=%2d20%25&color=orange)](https://www.kucoin.com/r/af/hummingbot) |
| [Meteora](https://hummingbot.org/exchanges/gateway/meteora/) | AMM DEX | CLMM | `meteora` | - |
| [OKX](https://hummingbot.org/exchanges/okx/) | CLOB CEX | Spot, Perpetual | `okx`, `okx_perpetual` | [![Sign up for OKX using Hummingbot's referral link for a 20% discount!](https://img.shields.io/static/v1?label=Fee&message=%2d20%25&color=orange)](https://www.okx.com/join/1931920269) |
| [Orca](https://hummingbot.org/exchanges/gateway/orca/) | AMM DEX | CLMM | `orca` | - |
| [XRP Ledger](https://hummingbot.org/exchanges/xrpl/) | CLOB DEX | Spot | `xrpl` | - |

### その他の取引所コネクター

現在、Hummingbotのmasterブランチには以下の取引所コネクターも含まれており、Hummingbot Foundationのガバナンスプロセスを通じて維持・更新されています。詳細は [ガバナンス](https://hummingbot.org/about/governance/) をご覧ください。

| 取引所 | 種類 | サブタイプ | コネクターID | 割引 |
|------|------|------|-------|----------|
| [0x Protocol](https://hummingbot.org/gateway/connectors/) | AMM DEX | Router | `0x` | - |
| [Aevo](https://hummingbot.org/exchanges/aevo/) | CLOB CEX | Perpetual | `aevo_perpetual` | - |
| [Architect](https://hummingbot.org/exchanges/architect/) | CLOB CEX | Perpetual | `architect_perpetual` | - |
| [Balancer](https://hummingbot.org/exchanges/gateway/balancer/) | AMM DEX | AMM | `balancer` | - |
| [BingX](https://hummingbot.org/exchanges/bing_x/) | CLOB CEX | Spot | `bing_x` | - |
| [Bitrue](https://hummingbot.org/exchanges/bitrue/) | CLOB CEX | Spot | `bitrue` | - |
| [Bitstamp](https://hummingbot.org/exchanges/bitstamp/) | CLOB CEX | Spot | `bitstamp` | - |
| [BTC Markets](https://hummingbot.org/exchanges/btc-markets/) | CLOB CEX | Spot | `btc_markets` | - |
| [Bybit](https://hummingbot.org/exchanges/bybit/) | CLOB CEX | Spot, Perpetual | `bybit`, `bybit_perpetual` | - |
| [Coinbase](https://hummingbot.org/exchanges/coinbase/) | CLOB CEX | Spot | `coinbase_advanced_trade` | - |
| [Curve](https://hummingbot.org/exchanges/gateway/curve/) | AMM DEX | AMM | `curve` | - |
| [Decibel](https://hummingbot.org/exchanges/decibel/) | CLOB CEX | Perpetual | `decibel_perpetual` | - |
| [Dexalot](https://hummingbot.org/exchanges/dexalot/) | CLOB DEX | Spot | `dexalot` | - |
| [DFlow](https://hummingbot.org/exchanges/gateway/jupiter/#other-solana-routers) | AMM DEX | Router | `dflow` | - |
| [dYdX](https://hummingbot.org/exchanges/dydx/) | CLOB DEX | Perpetual | `dydx_v4_perpetual` | - |
| [EVEDEX](https://hummingbot.org/exchanges/evedex/) | CLOB CEX | Perpetual | `evedex_perpetual` | - |
| [Foxbit](https://hummingbot.org/exchanges/foxbit/) | CLOB CEX | Spot | `foxbit` | - |
| [Gemini](https://hummingbot.org/exchanges/gemini/) | CLOB CEX | Spot | `gemini` | - |
| [GRVT](https://hummingbot.org/exchanges/grvt/) | CLOB CEX | Perpetual | `grvt_perpetual` | - |
| [HTX (Huobi)](https://hummingbot.org/exchanges/htx/) | CLOB CEX | Spot | `htx` | - |
| [Injective Helix](https://hummingbot.org/exchanges/injective/) | CLOB DEX | Spot, Perpetual | `injective_v2`, `injective_v2_perpetual` | - |
| [Jupiter](https://hummingbot.org/exchanges/gateway/jupiter/) | AMM DEX | Router | `jupiter` | - |
| [Kraken](https://hummingbot.org/exchanges/kraken/) | CLOB CEX | Spot | `kraken` | - |
| [Lambdaplex](https://hummingbot.org/exchanges/lambdaplex/) | CLOB DEX | Spot | `lambdaplex` | - |
| [Lighter](https://hummingbot.org/exchanges/lighter/) | CLOB DEX | Spot, Perpetual | `lighter`, `lighter_perpetual` | - |
| [MEXC](https://hummingbot.org/exchanges/mexc/) | CLOB CEX | Spot | `mexc` | - |
| [NDAX](https://hummingbot.org/exchanges/ndax/) | CLOB CEX | Spot | `ndax` | - |
| [OKX DEX](https://hummingbot.org/exchanges/gateway/jupiter/#other-solana-routers) | AMM DEX | Router | `okx` | - |
| [Pacifica](https://hummingbot.org/exchanges/pacifica/) | CLOB CEX | Perpetual | `pacifica_perpetual` | - |
| [PancakeSwap](https://hummingbot.org/exchanges/gateway/pancakeswap/) | AMM DEX | AMM | `pancakeswap` | - |
| [Raydium](https://hummingbot.org/exchanges/gateway/raydium/) | AMM DEX | AMM, CLMM | `raydium` | - |
| [Titan](https://hummingbot.org/exchanges/gateway/jupiter/#other-solana-routers) | AMM DEX | Router | `titan` | - |
| [Uniswap](https://hummingbot.org/exchanges/gateway/uniswap/) | AMM DEX | Router, AMM, CLMM | `uniswap` | - |

## その他のHummingbotリポジトリ

* [Condor](https://github.com/hummingbot/condor): エージェント型の戦略とボットインスタンスを構築・実行するためのAIハーネス
* [Hummingbot API](https://github.com/hummingbot/hummingbot-api): Hummingbot取引ボットを実行するための中央ハブ
* [Gateway](https://github.com/hummingbot/gateway): DEXコネクター向けのTypeScriptベースのAPIクライアント
* [Hummingbot Site](https://github.com/hummingbot/hummingbot-site): Hummingbot公式ドキュメント - こちらへのコントリビューションも歓迎します！

## ヘルプ

問題に遭遇した場合や質問がある場合のサポート方法:

* [FAQ](https://hummingbot.org/faq/)、[トラブルシューティングガイド](https://hummingbot.org/troubleshooting/)、[用語集](https://hummingbot.org/glossary/) をご確認ください
* バグの報告や機能の提案は [GitHub issue](https://github.com/hummingbot/hummingbot/issues) から行ってください
* [Discordコミュニティ](https://discord.gg/hummingbot) に参加し、#supportチャンネルで質問してください

当社は、提供された情報/データを取引目的に使用したり、第三者と共有したりしないことをお約束します。

## コントリビューション

Hummingbotのアーキテクチャは、個々のコミュニティメンバーが維持・拡張できるモジュラーコンポーネントを特徴としています。

コミュニティからのコントリビューションを歓迎します！プルリクエストを提出する前に、こちらの [ガイドライン](./CONTRIBUTING.md) をご確認ください。

公式のHummingbotコネクターを希望する取引所の方は、統合オプションについて [Hummingbotコネクターの追加方法](https://hummingbot.org/exchanges/#how-to-add-a-hummingbot-connector) をご覧ください。

## 法的情報

* **ライセンス**: Hummingbotはオープンソースで、[Apache 2.0](./LICENSE) の下でライセンスされています。
* **データ収集**: Hummingbotにおける匿名のデータ収集と報告については [Reporting](https://hummingbot.org/reporting/) をご覧ください。
