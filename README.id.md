[English](./README.md) | **Bahasa Indonesia**

![Hummingbot](https://github.com/user-attachments/assets/3213d7f8-414b-4df8-8c1b-a0cd142a82d8)

----
[![License](https://img.shields.io/badge/License-Apache%202.0-informational.svg)](https://github.com/hummingbot/hummingbot/blob/master/LICENSE)
[![Twitter](https://img.shields.io/twitter/url?url=https://twitter.com/_hummingbot?style=social&label=_hummingbot)](https://twitter.com/_hummingbot)
[![Youtube](https://img.shields.io/youtube/channel/subscribers/UCxzzdEnDRbylLMWmaMjywOA)](https://www.youtube.com/@hummingbot)
[![Discord](https://img.shields.io/discord/530578568154054663?logo=discord&logoColor=white&style=flat-square)](https://discord.gg/hummingbot)

Hummingbot adalah framework open-source yang membantu Anda merancang dan men-deploy strategi trading otomatis, atau **bot**, yang dapat berjalan di banyak exchange baik terpusat (centralized) maupun terdesentralisasi (decentralized). Selama setahun terakhir, pengguna Hummingbot telah menghasilkan volume trading lebih dari $34 miliar di lebih dari 140 venue trading yang berbeda.

Kode sumber Hummingbot gratis dan tersedia untuk publik di bawah lisensi open-source Apache 2.0. Misi kami adalah **mendemokratisasikan trading frekuensi tinggi (high-frequency trading)** dengan membangun komunitas global para trader algoritmik dan pengembang yang berbagi pengetahuan serta berkontribusi pada codebase.

## Tautan Cepat

* [Situs dan Dokumentasi](https://hummingbot.org): Situs resmi dan dokumentasi Hummingbot
* [Instalasi](https://hummingbot.org/installation/): Menginstal Hummingbot di berbagai platform
* [Discord](https://discord.gg/hummingbot): Tempat berkumpulnya komunitas global Hummingbot
* [YouTube](https://www.youtube.com/c/hummingbot): Video yang mengajari Anda memaksimalkan penggunaan Hummingbot
* [Twitter](https://twitter.com/_hummingbot): Dapatkan pengumuman terbaru tentang Hummingbot
* [Volume yang Dilaporkan](https://reporting.hummingbot.org/): Volume trading yang dilaporkan dari seluruh instance Hummingbot
* [Buletin](https://hummingbot.substack.com): Dapatkan buletin kami setiap kali kami merilis versi baru

## Memulai

### Condor (AI harness)

**[Condor](https://github.com/hummingbot/condor)** adalah AI harness untuk membangun dan menjalankan strategi agentik serta instance bot. Ia menghubungkan pengambilan keputusan berbasis LLM dengan eksekusi trade yang deterministik melalui API Hummingbot, dan dikendalikan lewat Telegram atau dasbor web-nya. Kunjungi **[condor.hummingbot.org](https://condor.hummingbot.org/)** untuk mulai menggunakannya.

### `hbot` CLI

Cara yang direkomendasikan untuk menjalankan klien Hummingbot secara langsung adalah **antarmuka baris perintah `hbot`**, yang diinstal
dari source. `hbot` menjalankan, mengendalikan, dan memantau bot trading secara non-interaktif: memulai/menghentikan bot, membuat
dan menyetel config, serta membaca trade, PnL, log, dan status — semua dapat diskrip, sebagai Markdown ringkas dengan
exit code yang stabil. Lihat **[panduan hbot CLI](hummingbot/cli/README.md)** untuk referensi lengkap.

Membutuhkan [Anaconda atau Miniconda](https://www.anaconda.com/download).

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

Untuk menggunakan `hbot` di luar lingkungan conda, jalankan `make link-cli` agar ia masuk ke PATH host Anda.

Pada penggunaan pertama, `hbot` akan meminta password keystore yang mengenkripsi API key exchange Anda — atur `HBOT_PASSWORD` atau oper `--password-stdin` untuk menjalankannya secara non-interaktif (mis. di dalam skrip atau alur kerja agent).

Selanjutnya buat sebuah config dan jalankan **skrip paper trading** `simple_pmm` — skrip ini mensimulasikan trading terhadap data pasar Binance yang live, sehingga tidak memerlukan API key:

```bash
hbot create simple_pmm --name conf_paper_bot.yml \
     --set exchange=binance_paper_trade --set trading_pair=BTC-USDT
hbot start conf_paper_bot.yml                          # run it (one bot per install)
hbot status                                            # check on it
hbot stop                                              # stop gracefully
```

Untuk trading **live**, hubungkan API key exchange Anda dan jalankan sebuah **strategy controller** seperti `pmm_mister` — strategi V2 yang dapat digunakan kembali, yang pengaturannya dapat disetel secara live saat bot berjalan:

```bash
hbot connect binance                                   # store API keys (encrypted)
hbot create pmm_mister --name conf_my_bot.yml \
     --set connector_name=binance --set trading_pair=BTC-USDT --set total_amount_quote=100
hbot start conf_my_bot.yml                             # run it (one bot per install)
```

Referensi perintah lengkap dan ontology: **[panduan hbot CLI](hummingbot/cli/README.md)**.

### Docker

Lebih suka container? `hbot` berfungsi dengan cara yang sama — instal [Docker Compose](https://docs.docker.com/compose/install/), lalu:

```bash
git clone https://github.com/hummingbot/hummingbot.git
cd hummingbot
make setup            # answer `y` to "Include Gateway?" to add the DEX middleware
make deploy           # start the container (interactive client by default)
make link-cli         # put the `hbot` command on your host PATH (dispatches into the container)

hbot --help           # same commands as the source install above
```

`make link-cli` memasang wrapper kecil yang menjalankan `hbot` di dalam container, sehingga setiap perintah
di atas sama persis, baik Anda menginstal dari source maupun dari Docker. (Atau lewati saja dan gunakan
`docker exec -it hummingbot hbot <command>`.) Untuk mendikasikan container tersebut bagi `hbot` dan bukan
klien interaktif, uncomment `command: tail -f /dev/null` di `docker-compose.yml` sebelum
`make deploy` — lihat [Menjalankan di Docker](hummingbot/cli/README.md#running-in-docker).

### Interactive Client (TUI)

Klien layar penuh klasik adalah default Docker:
`make deploy`, lalu `docker attach hummingbot` — atau jalankan dari source dengan
`make install && make run`. Dengan Gateway disertakan, klien berjalan dalam mode development
(HTTP tanpa enkripsi); untuk HTTPS produksi gunakan flag `DEV=false` dan jalankan `gateway generate-certs`.
Lihat [Mode Development vs Produksi](https://hummingbot.org/gateway/installation/#development-vs-production-modes).

---

Untuk petunjuk instalasi yang lengkap dan troubleshooting, kunjungi dokumentasi [Instalasi](https://hummingbot.org/installation/) kami.

## Strategi

Hummingbot menyediakan beberapa framework untuk membangun dan menjalankan strategi trading algoritmik — lihat [dokumentasi Strategi](https://hummingbot.org/strategies/) untuk gambaran lengkap:

* **[Skrip](./scripts)**: Strategi Python satu file — cara termudah membangun dan menyesuaikan bot Anda sendiri. Contoh: [`simple_pmm.py`](./scripts/simple_pmm.py), skrip market making dasar.
* **[Controller](./controllers)**: Strategi V2 yang dapat digunakan kembali, yang config-nya dapat di-backtest, di-deploy, dan disetel secara live saat berjalan. Contoh: [`pmm_mister.py`](./controllers/generic/pmm_mister.py), controller market making dengan fitur lengkap.
* **[Executor](./hummingbot/strategy_v2/executors)**: Blok bangunan mandiri yang mengelola siklus hidup order untuk pola-pola umum — position, DCA, grid, arbitrage, XEMM, TWAP, dan LP. Contoh: [`position_executor`](./hummingbot/strategy_v2/executors/position_executor), yang mengelola posisi directional dengan kontrol risiko triple-barrier.
* **[Strategi V1](./hummingbot/strategy)**: Strategi warisan klasik seperti Pure Market Making, Avellaneda Market Making, dan Cross-Exchange Market Making. Contoh: [`cross_exchange_market_making`](./hummingbot/strategy/cross_exchange_market_making), yang melakukan market making di satu exchange dan meng-hedge fill-nya di exchange lain.

## Konektor Exchange

Konektor Hummingbot menstandarkan antarmuka API REST dan WebSocket ke berbagai jenis exchange, sehingga Anda dapat membangun strategi trading canggih yang dapat di-deploy di banyak exchange dengan perubahan minimal.

### Jenis Konektor

Kami mengklasifikasikan konektor exchange ke dalam tiga kategori utama:

* **CLOB CEX**: Exchange terpusat dengan order book limit terpusat yang memegang dana Anda (custodial). Terhubung melalui API key.
  - **Spot**: Trading pasar spot
  - **Perpetual**: Trading pasar perpetual futures

* **CLOB DEX**: Exchange terdesentralisasi dengan order book limit terpusat on-chain. Non-custodial, terhubung melalui wallet key.
  - **Spot**: Trading pasar spot on-chain
  - **Perpetual**: Trading perpetual futures on-chain

* **AMM DEX**: Exchange terdesentralisasi yang menggunakan protokol Automated Market Maker. Non-custodial, terhubung melalui middleware Gateway.
  - **Router**: Agregator DEX yang menemukan rute swap optimal
  - **AMM**: Pool constant product (x*y=k) tradisional
  - **CLMM**: Pool Concentrated Liquidity Market Maker dengan rentang harga khusus

### Sponsor Exchange

Kami berterima kasih kepada exchange berikut yang mendukung pengembangan dan pemeliharaan Hummingbot melalui kemitraan broker dan sponsorship.

| Bursa | Jenis | Sub-Jenis | ID Konektor | Diskon |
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

### Konektor Exchange Lainnya

Saat ini, branch master Hummingbot juga mencakup konektor exchange berikut, yang dipelihara dan diperbarui melalui proses governance Hummingbot Foundation. Lihat [Governance](https://hummingbot.org/about/governance/) untuk informasi lebih lanjut.

| Bursa | Jenis | Sub-Jenis | ID Konektor | Diskon |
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

## Repositori Hummingbot Lainnya

* [Condor](https://github.com/hummingbot/condor): AI harness untuk membangun dan menjalankan strategi agentik serta instance bot
* [Hummingbot API](https://github.com/hummingbot/hummingbot-api): Hub pusat untuk menjalankan bot trading Hummingbot
* [Gateway](https://github.com/hummingbot/gateway): Klien API berbasis Typescript untuk konektor DEX
* [Hummingbot Site](https://github.com/hummingbot/hummingbot-site): Dokumentasi resmi Hummingbot - kontribusi di sini pun kami sambut!

## Mendapatkan Bantuan

Jika Anda mengalami kendala atau memiliki pertanyaan, berikut cara untuk mendapatkan bantuan:

* Pelajari [FAQ](https://hummingbot.org/faq/), [Panduan Troubleshooting](https://hummingbot.org/troubleshooting/), atau [Glosarium](https://hummingbot.org/glossary/) kami
* Untuk melaporkan bug atau mengusulkan fitur, ajukan sebuah [GitHub issue](https://github.com/hummingbot/hummingbot/issues)
* Bergabunglah dengan [komunitas Discord](https://discord.gg/hummingbot) kami dan ajukan pertanyaan di channel #support

Kami berkomitmen untuk tidak menggunakan informasi/data yang Anda berikan kepada kami untuk keperluan trading maupun membagikannya kepada pihak ketiga.

## Kontribusi

Arsitektur Hummingbot memiliki komponen modular yang dapat dipelihara dan diperluas oleh masing-masing anggota komunitas.

Kami menyambut kontribusi dari komunitas! Silakan tinjau [pedoman](./CONTRIBUTING.md) ini sebelum mengirimkan pull request.

Jika Anda mewakili sebuah exchange yang ingin memiliki konektor resmi Hummingbot, lihat [Cara Menambahkan Konektor Hummingbot](https://hummingbot.org/exchanges/#how-to-add-a-hummingbot-connector) untuk opsi integrasi yang tersedia.

## Legal

* **Lisensi**: Hummingbot open source dan dilisensikan di bawah [Apache 2.0](./LICENSE).
* **Pengumpulan data**: Lihat [Reporting](https://hummingbot.org/reporting/) untuk informasi tentang pengumpulan dan pelaporan data anonim di Hummingbot.