# 搭建独立联机服务

每台自建服有独立的玩家入口和房间目录。网页通过 WSS 网关访问回环信令。当前正式 Web 还需要[安装匹配版本的战斗运行包](authority_runtime.md)，玩家通过 WebRTC 接入该进程。下文说明共用的网关、信令、证书与 TURN 部署步骤。

本说明以一台 Linux 主机、IPv4、systemd、直接 TLS 为基线。所有示例域名、IP 与路径由服主替换。工具只生成文件，不获取证书、不改防火墙、不安装或启动系统服务。IPv6-only、容器、反向代理部署尚未提供经过验证的模板。

## 1. 准备环境和代码

### 官方地区入口与多台权威节点（可选）

每个地区保留一个稳定的玩家 WSS 地址，其网关的 `signal_port` 指向本机地区目录。每个节点另有一个独立的玩家 WSS 地址（同机可使用不同 TLS 端口），其网关指向该机的权威进程。节点使用本机的 TURN 凭据、出口和中继端口。公网证书覆盖玩家实际连接的地址。地区目录和节点控制端口均只绑定回环。跨机器时通过运维维护的私有加密隧道把节点信令端口映射到地区目录机器的回环端口。公网网关拒绝控制消息。节点注册密钥、完整私有配置仅放在部署机。

1. 生成每个节点独有的 32 字节随机密钥，以 64 位十六进制文本保存。为该区中的节点分配长期唯一的 1–4 位大写字母或数字 ID。现有房间仍在使用时保持其 ID、密钥和地址稳定。
2. 权威进程通过 `WUWA_REGION_NODE` 读取节点私有 JSON。必填字段为 `id`、`key`、`max_rooms`（1–32）。可设置 `max_physics_ms`（默认 14 毫秒）。正式容量按满房压测留出余量。配置 `load` 对象时，必填 `path`、`max_tx_mbps` 和 `max_relay_ports`；给同机负载采样服务设置 `WUWA_ADMISSION_LOAD` 指向相同的独立文件，采样账号有写权限，权威进程有读权限。样本超过 15 秒、TURN 未运行或达到任一阈值时停止接新房。省略 `load` 时只使用房间数和物理耗时，适用于本地试验。
3. 地区机器的私有注册文件为 JSON 数组，每个条目含 `id`、`key`、`control_port`（本机或隧道的回环端口）、`player_url`（节点的公开 WSS 地址）和可选 `drain`。运行 `python 0-src/server/region_directory.py /etc/wuwa-brawl/nodes.json --port 28809`，将地区网关上游指向 28809。两台网关各自沿用真实来源连接限制。地区入口和节点的 WSS 地址须不同。
4. 新机器部署完成后，将其条目写入临时注册文件，再原子替换原文件。地区目录在下次大厅操作时重读，验证节点 ID 和战斗内容版本，通过后即可自动分配。设置 `drain: true` 可停接新房，保留老房间按码或列表加入；房间清空后再移除该条目。地区入口短暂中断时，已经连接节点的对局继续。权威节点掉线会结束该机上的对局。

控制请求只交换容量、公开列表和短期建房预留。地区进程重启后，从节点重建公开目录，已签发的票据由原节点校验。更新服务端时保留匹配的 Web 版本；旧的单节点客户端对地区入口的建房请求会收到版本不兼容提示。

- 公网 IPv4，或能按原端口映射到服务器的公网 IPv4；`--bind-ip` 必须是机器实际拥有的网卡 IP，不能填 `0.0.0.0`。
- 域名解析到公网地址；只配置 IPv4 时不要发布不可用的 AAAA 记录。也可使用公网 IP，但证书必须包含该 IP 的 SAN。
- 对应域名/IP 的浏览器可信完整 TLS 证书链及私钥；HTTPS 游戏页不能依赖自签名证书或明文 `ws://`。
- Linux Godot 4.7.2 可执行文件、Python 3.12+ 与 venv、受维护并包含安全修复的 coturn。工具/测试另用 Node.js 22+。

克隆本仓库。为 Web 开房对战时，运行 `node tool/network/build_signaling_bundle.mjs --with-battle`，复制输出的 `wuwa-server-*.tar.gz`，核对构建输出的 SHA-256 后解压。按[战斗包安装步骤](authority_runtime.md)启用随附的权威进程。若只运行独立信令，省略该参数可生成精简的 `wuwa-signaling-*.tar.gz`。两种部署均需在主机安装 Godot 引擎和 TLS 证书。

以下统一把代码安装到 `/opt/wuwa-brawl-server`，Godot 放到 `runtime/godot`，私有配置放 `/etc/wuwa-brawl`。使用其他路径时修改 systemd 示例与证书路径。创建专用系统用户 `wuwa` 和同名组；已有用户则跳过创建步骤。代码与运行时由管理员持有，服务用户只读。

```sh
sudo useradd --system --user-group --home-dir /var/lib/wuwa-signaling --shell /usr/sbin/nologin wuwa
cd /opt/wuwa-brawl-server
sudo python3 -m venv .venv
sudo .venv/bin/python -m pip install -r requirements.txt
sudo chmod 755 runtime/godot
```

coturn 包如果自带默认服务，检查它是否占用了 3478/5349；同一组端口只应由你实际配置的实例监听。

峰值节点可在节点 WSS 网关和对应战斗进程的 systemd 单元同时设置 `Environment=WUWA_NETWORK_QUALITY=1`，使用本版 v180 战斗包。权威端依据多个网络的关键帧往返和实际快照落后量控制新房预留。至少两个网络连续三次五秒采样达到 350 ms，且覆盖半数有效网络时停接；最后一次确认持续恶化至少 60 秒后允许一张试房票据，试房连续六次质量良好再恢复。手动 drain、节点资源限额和已有房间码路由继续生效。通过私有节点 status 的 network_quality 查看状态与计数，使用 `journalctl -u wuwa-signaling -g NETWORK_QUALITY` 查看状态变化。仅启用在直接接收玩家 TCP 连接的可信网关，反向代理会把多个网络合并。

## 2. 生成自己的配置

在自己可写的工作目录执行；`private` 必须是一个不存在的新目录：

```sh
python3 /opt/wuwa-brawl-server/tool/network/configure_server.py \
  --output private --public-host game.example.com \
  --public-ip PUBLIC_IPV4 --bind-ip LOCAL_IPV4
```

有公网 IP 直接挂网卡时，两个 IP 相同，`--bind-ip` 可省略。云厂商做一对一 NAT 时，前者填公网 IP、后者填云主机内网 IP；生成器会为 coturn 写入对应的外部映射。NAT 必须保留 relay 端口，不支持随意改写 relay 端口的映射。

参数 `--help` 可查看端口与容量选项：默认 WSS 443、信令 28808、TURN 3478、TURN TLS 5349、relay UDP 49160–49223；默认总连接 16、单来源 8。`--wss-port 8443` 会同时改变配置和给玩家的地址。提高人数时应同时扩大 relay 范围及带宽，并进行实际容量测试；这些连接数包含在大厅的玩家，不只是正在战斗的人数。

| 生成文件 | 用途 / 分发范围 |
| --- | --- |
| `server-address.txt` | 完整 WSS 地址，可发给要加入该服的玩家 |
| `web-config.json` | 同一地址的机器可读格式，用于探测或可选的网页预置 |
| `gateway.json` | WSS 端口、入口令牌、期限、证书路径和容量，仅服主 |
| `turn-credentials.json` | Godot 签发 TURN 凭据的长期共享密钥，仅服务端 |
| `turnserver.conf` | coturn 使用的同一密钥、监听/映射、限额和目标限制，仅服务端 |
| `signaling.env` | systemd 使用的信令端口；始终绑定回环 |

输出目录在 POSIX 上为 `0700`，文件为 `0600`；Windows 上仍需维护自己的目录 ACL。不会把令牌或密钥打印到日志。重复运行拒绝已有目录，不会意外替换运行中的服务器地址。调整配置时保留原 `token` 与 TURN `secret`；不要为了改端口直接拿新配置覆盖旧配置。

默认 `gateway.json` 的 `expires: 0` 表示长期入口；对应 `web-config.json` **省略** `expires`，保持客户端兼容。需要临时活动服时加 `--entry-days 30`；到期后网关拒绝新连接并关闭已有连接，启动时也会拒绝已过期配置。长期入口不影响 TURN 的短期凭据，当前每次入房签发约 12 小时的凭据。

## 3. 安装配置和证书

首次安装示例；已有部署应先备份私有配置，不能盲目覆盖：

```sh
sudo install -d -o root -g wuwa -m 750 /etc/wuwa-brawl /etc/wuwa-brawl/tls
sudo install -o root -g wuwa -m 640 private/gateway.json private/turn-credentials.json \
  private/turnserver.conf private/signaling.env /etc/wuwa-brawl/
sudo install -o root -g wuwa -m 640 /YOUR/CERT/fullchain.pem /etc/wuwa-brawl/tls/fullchain.pem
sudo install -o root -g wuwa -m 640 /YOUR/CERT/privkey.pem /etc/wuwa-brawl/tls/privkey.pem
sudo -u wuwa /opt/wuwa-brawl-server/.venv/bin/python \
  /opt/wuwa-brawl-server/0-src/server/wss_gateway.py /etc/wuwa-brawl/gateway.json --check-config
```

`GATEWAY_CONFIG_OK` 表示字段、有效期、私钥与证书可加载；它不证明公网可达、证书域名/浏览器信任链正确或 TURN 可用。网关先校验配置才监听，错误日志不打印配置值。生产证书续期后要安全更新这两份文件并重启 WSS/coturn；示例不接管服主的证书申请与续期方案。

生成的 coturn 配置启用短期凭据、分配和带宽额度，拒绝中继到私网、回环、链路本地与 IPv4-mapped IPv6。不能把 TURN 自身公网 IP 加进拒绝表，否则同一实例上的两名 relay 玩家也无法互通。它面向公网玩家，不适用于刻意向内网目标中继的测试。`no-tcp-relay` 禁止 TCP relay 分配，不禁止玩家通过 TCP/TLS 连接 TURN。具体选项以 [coturn 官方配置说明](https://github.com/coturn/coturn/blob/master/examples/etc/turnserver.conf) 为准。

## 4. 启动和放通端口

仓库 `tool/network/linux/systemd/` 的三个单元采用上面的目录和 `wuwa` 用户，coturn 二进制为 `/usr/bin/turnserver`。先检查系统中的路径与资源限额，再安装：

```sh
sudo install -m 644 /opt/wuwa-brawl-server/tool/network/linux/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wuwa-signaling wuwa-wss wuwa-turn
sudo systemctl status wuwa-signaling wuwa-wss wuwa-turn
sudo journalctl -u wuwa-signaling -u wuwa-wss -u wuwa-turn -n 80 --no-pager
```

信令输出 `SIGNALING_READY`，网关在启动前执行配置检查。WSS 单元授予绑定 443 所需的能力，其余进程使用普通用户。若把 TURN 改到低于 1024 的端口，须按 WSS 单元方式为 TURN 单独配置绑定能力。三个服务均由 systemd 负责故障重启。

在主机防火墙、云安全组和存在的 NAT 规则中，只开放实际使用的端口：

| 默认端口 | 协议 | 用途 |
| --- | --- | --- |
| 443 | TCP | 网页连接 WSS |
| 3478 | UDP + TCP | TURN listener |
| 5349 | TCP | TURN TLS listener |
| 49160–49223 | UDP | TURN relay 分配范围 |
| 28808 | 仅回环 TCP，不公开 | Godot 信令上游 |

网关直接终止 TLS，根据 TCP 真实来源限额，忽略 `X-Forwarded-For`。不要未经改造就放在反向代理后：所有玩家可能被合并到代理 IP 的额度。普通 HTTP CDN 也不负责 TURN 的 UDP 流量。

## 5. 让玩家加入

给玩家 `server-address.txt` 中的一整行。玩家在现有网页版打开 **多人联机 → 服务器列表 → 新增服务器**，填写名称，粘贴完整 `wss://game.example.com/ws/令牌` 地址，保存后选择并“加入服务器”。非默认端口会包含在 URL 中；完整地址时不需再编辑端口。不要截断 `/ws/令牌`，不要把信令内网端口或网页 HTTPS 页面地址发给玩家。

服务器列表保存在客户端已有的本地/Toy 存档流程中；自建信令服务不读取 Toy 账号存档。玩家删掉条目后，用同一完整地址即可添加回来。一起游戏的人必须选择同一台服务器和兼容的游戏版本；另一台服务的房间码在这里无效。自建服务不会在所有玩家的列表里自动出现。

只有想把地址作为网页默认项时才需要客户端重新构建：在客户端仓库用 `tool/web/build_web.ps1 -OnlineConfigPath PRIVATE_WEB_CONFIG` 注入 `web-config.json`。普通玩家手动添加不需要这一步。TURN 长期密钥永远不提供给网页，只在准入时下发短期 ICE 凭据。原生 EXE/APK 仍只显示局域网入口。

## 6. 验收与排查

完整源码中执行（第二个路径是新的忽略输出文件）：

```sh
node test/web/signaling_wss_test.cjs private/web-config.json private/turn-test.json
```

该脚本通过正常 TLS 校验连接指定服务，检查错误令牌、私人/公开目录、创建加入、短期凭据与断线清理。它会短暂创建自己的测试房间。可选安装 Playwright 后运行：

```sh
npm install
npx playwright install chromium
node test/web/turn_relay_browser_test.cjs private/turn-test.json udp
node test/web/turn_relay_browser_test.cjs private/turn-test.json tcp
node test/web/turn_relay_browser_test.cjs private/turn-test.json tls
```

这是双端实际 relay 候选的数据回传，不等于完整游戏验收。最后用不同网络上的两台设备，在目标网页/Toy 容器里添加地址、入房、开局、重赛和退出。只看到“保存成功”不代表连接成功；只看到房间不代表 NAT 穿透正常。

| 表现 | 优先检查 |
| --- | --- |
| 添加失败 | 是否为完整 WSS 地址，名称/地址是否超长，列表是否已有同一地址 |
| 加入或延迟探测失败 | DNS/AAAA、证书域名/链/期限、WSS TCP 端口、服务状态、完整令牌与入口期限 |
| 返回 503 | 本机信令是否运行，`gateway.json.signal_port` 与 `signaling.env` 是否一致 |
| 返回 429 / 操作频繁 | 单来源连接与动作额度；同一路由器或运营商 NAT 的玩家共用 IP 配额 |
| 能看列表但入房/开局连不上 | TURN 密钥两份是否一致、系统时钟、3478/5349/relay 范围、外部 IP 映射 |
| 看不到朋友房间 / 房间码无效 | 是否同一服务器、同一内容版本；新版目录可展示私人房，加入时须使用房主分享的房间码 |

## 维护、更新与旧部署

多人实测时可启用[联机压测日志](load_logging.md)，按测试时段对照房间人数、对局阶段与中继带宽。

私有配置、证书和代码分开备份；升级只换代码包。先跑回归和测试实例，再在没有活动房间时重启。信令重启会丢失内存中的房间并使玩家离开，不提供房主迁移或自动恢复房间。回滚是恢复上一代码包，保留原配置并重启。改入口令牌意味着玩家需要重新添加新地址；不要在普通升级时轮换它。

`tool/network/linux/configure_test_service.py` 只保留给已有 `/opt/wuwa-online-test` 测试部署，新部署使用本页通用生成器。旧脚本依赖 root、`wuwa-test` 用户、固定 certbot 布局和 30 天期限；不要混用两套 systemd 单元。原有正整数期限配置继续有效，不会在升级后自动变成永久入口。

本机可信网络可直接运行 README 的 headless 命令；完整源码可用 `test/core/network/signaling_endpoint_test.gd` 探测自己的回环 WS。LAN 专用 `turnserver.conf.example` 仅用于可信测试，不替代公网配置。

入口链接是共享访问地址，不是玩家身份鉴权。当前仍是小规模服务，安全/容量边界见 [服务防护](security.md)，开源许可证仍由维护者确定。

## Toy 多人账号登录入口

官方 Web 在进入多人大厅时连接构建时指定的上海网关。仅在该网关配置中设置 `"account_sessions": true`，使用单一网关进程承接所有地区的登录。地区目录、战斗节点和玩家自建服继续提供各自的房间服务。

客户端通过 `/ws/{token}/account` 发送当前 Toy 账号的用途限定 SHA-256 摘要。网关在本进程内原子占用，首个连接收到 `allowed`，后来的连接收到 `occupied`。正常关闭或 WebSocket 心跳发现断线时释放。账号连接与战斗网关分别限额，登录不占用房间或 TURN 分配。网关重启将释放登录；新版玩家须重新进入多人大厅。不要对这个入口运行多个独立副本，除非先接入共享的原子会话存储。

该入口用于防止普通 Web 客户端多开。摘要不是平台签名，对直接构造的信令消息仍需保留原有准入、容量与限速保护。
