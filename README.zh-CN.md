[English](./README.md) | **简体中文**

![Hummingbot](https://github.com/user-attachments/assets/3213d7f8-414b-4df8-8c1b-a0cd142a82d8)

----
[![License](https://img.shields.io/badge/License-Apache%202.0-informational.svg)](https://github.com/hummingbot/hummingbot/blob/master/LICENSE)
[![Twitter](https://img.shields.io/twitter/url?url=https://twitter.com/_hummingbot?style=social&label=_hummingbot)](https://twitter.com/_hummingbot)
[![Youtube](https://img.shields.io/youtube/channel/subscribers/UCxzzdEnDRbylLMWmaMjywOA)](https://www.youtube.com/@hummingbot)
[![Discord](https://img.shields.io/discord/530578568154054663?logo=discord&logoColor=white&style=flat-square)](https://discord.gg/hummingbot)

Hummingbot 是一个开源框架，可帮助你设计并部署自动化交易策略（即**机器人**），这些策略可以运行在众多中心化或去中心化交易所上。过去一年中，Hummingbot 用户已在 140 多个不同的交易场所累计产生了超过 340 亿美元的交易量。

Hummingbot 代码库基于 Apache 2.0 开源许可证免费公开提供。我们的使命是通过建立一个由算法交易者和开发者组成的全球社区，让大家共享知识并共同为代码库做贡献，从而**推动高频交易大众化**。

## 快速链接

* [Website and Docs](https://hummingbot.org)：Hummingbot 官方网站与文档
* [Installation](https://hummingbot.org/installation/)：在各种平台上安装 Hummingbot
* [Discord](https://discord.gg/hummingbot)：全球 Hummingbot 社区的主要聚集地
* [YouTube](https://www.youtube.com/c/hummingbot)：教你充分利用 Hummingbot 的视频
* [Twitter](https://twitter.com/_hummingbot)：获取有关 Hummingbot 的最新公告
* [Reported Volumes](https://reporting.hummingbot.org/)：所有 Hummingbot 实例上报的交易量
* [Newsletter](https://hummingbot.substack.com)：每当发布新版本时获取我们的新闻通讯

## 入门

### Condor (AI harness)

**[Condor](https://github.com/hummingbot/condor)** 是用于构建和运行智能体策略与机器人实例的 AI 运行框架。它通过 Hummingbot API 将基于 LLM 的决策连接到确定性的交易执行，并可通过 Telegram 或其 Web 仪表盘进行控制。请访问 **[condor.hummingbot.org](https://condor.hummingbot.org/)** 开始使用。

### `hbot` CLI

直接运行 Hummingbot 客户端的推荐方式是使用从源码安装的 **`hbot` 命令行界面**。`hbot` 以非交互方式运行、控制和监控交易机器人：启动/停止机器人、编写并调整配置，以及读取交易、PnL、日志和状态——全部可脚本化，输出为紧凑的 Markdown，并具有稳定的退出码。完整参考请参阅 **[hbot CLI guide](hummingbot/cli/README.md)**。

需要 [uv](https://docs.astral.sh/uv/getting-started/installation/) 和 C 编译器（macOS 上为 Xcode Command Line Tools，Linux 上为 `build-essential`）——用于编译 Cython 扩展，以及编译在某些平台上缺少预构建 wheel 的依赖项（例如 `safe-pysha3`）。

```bash
# Clone the repository
git clone https://github.com/hummingbot/hummingbot.git
cd hummingbot

# Create the venv, build extensions, and expose the `hbot` CLI
make install

# Activate the venv
source .venv/bin/activate
hbot --help
```

要在虚拟环境之外使用 `hbot`，请运行 `make link-cli` 将其添加到主机的 PATH 中。

首次使用时，`hbot` 会提示输入用于加密交易所 API 密钥的 keystore 密码——可以设置 `HBOT_PASSWORD` 或传入 `--password-stdin` 以非交互方式运行（例如在脚本或代理工作流中）。

然后创建一个配置并运行 `simple_pmm` **模拟交易脚本**——它基于实时 Binance 行情数据模拟交易，因此无需 API 密钥：

```bash
hbot create simple_pmm --name conf_paper_bot.yml \
     --set exchange=binance_paper_trade --set trading_pair=BTC-USDT
hbot start conf_paper_bot.yml                          # run it (one bot per install)
hbot status                                            # check on it
hbot stop                                              # stop gracefully
```

要进行**实盘**交易，请连接你的交易所 API 密钥，并运行诸如 `pmm_mister` 的**策略控制器**——这是一种可复用的 V2 策略，可在机器人运行时实时调整其设置：

```bash
hbot connect binance                                   # store API keys (encrypted)
hbot create pmm_mister --name conf_my_bot.yml \
     --set connector_name=binance --set trading_pair=BTC-USDT --set total_amount_quote=100
hbot start conf_my_bot.yml                             # run it (one bot per install)
```

完整命令参考与概念体系：**[hbot CLI guide](hummingbot/cli/README.md)**。

### Docker

更喜欢使用容器？`hbot` 的用法完全相同——安装 [Docker Compose](https://docs.docker.com/compose/install/)，然后：

```bash
git clone https://github.com/hummingbot/hummingbot.git
cd hummingbot
make setup            # answer `y` to "Include Gateway?" to add the DEX middleware
make deploy           # start the container (interactive client by default)
make link-cli         # put the `hbot` command on your host PATH (dispatches into the container)

hbot --help           # same commands as the source install above
```

`make link-cli` 会安装一个小型包装脚本，在容器内运行 `hbot`，因此无论你是从源码安装还是使用 Docker 安装，上面的每条命令都完全相同。（也可以跳过它，直接使用 `docker exec -it hummingbot hbot <command>`。）若要让容器专用于 `hbot` 而不是交互式客户端，请在执行 `make deploy` 之前取消 `docker-compose.yml` 中 `command: tail -f /dev/null` 的注释——参见 [Running in Docker](hummingbot/cli/README.md#running-in-docker)。

### 交互式客户端 (TUI)

经典的全屏客户端是 Docker 的默认选项：
先执行 `make deploy`，然后执行 `docker attach hummingbot`——或者从源码运行 `make install && make run`。如果包含 Gateway，它会以开发模式（未加密的 HTTP）启动；生产环境使用 HTTPS 时，请使用 `DEV=false` 标志并运行 `gateway generate-certs`。
参见 [Development vs Production Modes](https://hummingbot.org/gateway/installation/#development-vs-production-modes)。

---

有关完整的安装说明和故障排除，请访问我们的 [Installation](https://hummingbot.org/installation/) 文档。

## 策略

Hummingbot 提供了多种用于构建和运行算法交易策略的框架——完整概述请参阅 [Strategies docs](https://hummingbot.org/strategies/)：

* **[Scripts](./scripts)**：单文件 Python 策略——构建和定制自己机器人的最简单方式。示例：[`simple_pmm.py`](./scripts/simple_pmm.py)，一个基础的做市脚本。
* **[Controllers](./controllers)**：可复用的 V2 策略，其配置可以回测、部署，并在运行期间实时调整。示例：[`pmm_mister.py`](./controllers/generic/pmm_mister.py)，一个功能完整的做市控制器。
* **[Executors](./hummingbot/strategy_v2/executors)**：自包含的构建模块，用于管理常见模式的订单生命周期——仓位、DCA、网格、套利、XEMM、TWAP 和 LP。示例：[`position_executor`](./hummingbot/strategy_v2/executors/position_executor)，它通过三重障碍风险控制来管理方向性仓位。
* **[V1 Strategies](./hummingbot/strategy)**：经典的传统策略，例如 Pure Market Making、Avellaneda Market Making 和 Cross-Exchange Market Making。示例：[`cross_exchange_market_making`](./hummingbot/strategy/cross_exchange_market_making)，它在一个交易所做市，并在另一个交易所对冲成交。

## 交易所连接器

Hummingbot 连接器为不同类型的交易所标准化了 REST 和 WebSocket API 接口，使你能够构建复杂的交易策略，并以极少的改动部署到众多交易所。

### 连接器类型

我们将交易所连接器分为三大类别：

* **CLOB CEX**：拥有中心化限价订单簿的中心化交易所，并托管你的资金。通过 API 密钥连接。
  - **Spot**：交易现货市场
  - **Perpetual**：交易永续期货市场

* **CLOB DEX**：拥有链上中心化限价订单簿的去中心化交易所。非托管，通过钱包密钥连接。
  - **Spot**：在链上交易现货市场
  - **Perpetual**：在链上交易永续期货市场

* **AMM DEX**：采用自动做市商（AMM）协议的去中心化交易所。非托管，通过 Gateway 中间件连接。
  - **Router**：寻找最优兑换路径的 DEX 聚合器
  - **AMM**：传统的恒定乘积（x*y=k）池
  - **CLMM**：支持自定义价格区间的集中流动性做市商（Concentrated Liquidity Market Maker）池

### 交易所赞助商

我们感谢以下交易所通过经纪商合作和赞助支持 Hummingbot 的开发与维护。

| 交易所 | 类型 | 子类型 | 连接器 ID | 折扣 |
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

### 其他交易所连接器

目前，Hummingbot 的 master 分支还包含以下交易所连接器，这些连接器通过 Hummingbot Foundation 的治理流程维护和更新。更多信息请参见 [Governance](https://hummingbot.org/about/governance/)。

| 交易所 | 类型 | 子类型 | 连接器 ID | 折扣 |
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

## 其他 Hummingbot 仓库

* [Condor](https://github.com/hummingbot/condor)：用于构建和运行智能体策略与机器人实例的 AI 运行框架
* [Hummingbot API](https://github.com/hummingbot/hummingbot-api)：运行 Hummingbot 交易机器人的中心枢纽
* [Gateway](https://github.com/hummingbot/gateway)：基于 TypeScript 的 DEX 连接器 API 客户端
* [Hummingbot Site](https://github.com/hummingbot/hummingbot-site)：Hummingbot 官方文档——我们也欢迎在此贡献内容！

## 获取帮助

如果你遇到问题或有疑问，可以通过以下方式获取帮助：

* 查阅我们的 [FAQ](https://hummingbot.org/faq/)、[Troubleshooting Guide](https://hummingbot.org/troubleshooting/) 或 [Glossary](https://hummingbot.org/glossary/)
* 报告缺陷或建议新功能，请提交 [GitHub issue](https://github.com/hummingbot/hummingbot/issues)
* 加入我们的 [Discord community](https://discord.gg/hummingbot)，在 #support 频道提问

我们承诺不会将你提供的信息/数据用于交易目的，也不会将其与第三方共享。

## 贡献

Hummingbot 架构采用模块化组件，可由社区成员个人维护和扩展。

我们欢迎社区贡献！在提交 pull request 之前，请先阅读这些 [guidelines](./CONTRIBUTING.md)。

如果你代表一家希望获得官方 Hummingbot 连接器的交易所，请参阅 [How to Add a Hummingbot Connector](https://hummingbot.org/exchanges/#how-to-add-a-hummingbot-connector)，了解可用的集成选项。

## 法律

* **许可证**：Hummingbot 是开源软件，基于 [Apache 2.0](./LICENSE) 许可证授权。
* **数据收集**：有关 Hummingbot 中匿名数据收集和上报的信息，请参阅 [Reporting](https://hummingbot.org/reporting/)。
