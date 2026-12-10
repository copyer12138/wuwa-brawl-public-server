# wuwa-brawl-server

鸣潮大乱斗的独立联机服务。为当前 Web 搭建服务器时，在仓库根目录运行 `node tool/network/build_signaling_bundle.mjs --with-battle`。生成的部署包包含信令、WSS 网关、TURN 配置工具以及与玩家版本匹配的 Linux x86_64 战斗运行包。安装步骤见[自建权威服](doc/authority_runtime.md)。

- Godot headless 信令：房间目录、公开/私人房间、成员准入、SDP/ICE 转发和生命周期摘要。
- Python WSS 网关：TLS、入口令牌、连接/消息限额和目录延迟探测。
- TURN REST 凭据：准入时生成短期凭据；coturn 独立运行，长期密钥只留在服务端。

旧房主权威客户端由玩家房主（peer 1）模拟战斗。当前 Web 由房主管理房间，独立战斗进程通过 WebRTC 接收输入并同步结果。

## 本机启动

已验证 Godot 4.7.2。将下方 `godot` 换成本机可执行文件路径，在仓库根目录执行：

```sh
godot --headless --path . --script res://0-src/server/main.gd -- 28808 127.0.0.1
```

出现 `SIGNALING_READY` 表示信令监听成功。默认绑定回环地址；可信局域网测试可显式传入本机 LAN IP。程序不会自动开启 UDP 广播发现。Web 的 HTTPS 页面应连接配置好可信证书的 WSS 网关。

Linux 可从任意目录运行：

```sh
GODOT_BIN=/absolute/path/godot sh /absolute/path/wuwa-brawl-server/tool/network/linux/run_signaling.sh
```

## 验证和打包

Node.js 22+ 运行工具，Python 3.12+ 和 aiohttp 运行网关及其测试；只有可选浏览器 TURN 测试需要 Playwright。

```sh
python -m venv .venv
# Linux: .venv/bin/python；Windows: .venv/Scripts/python.exe
.venv/bin/python -m pip install -r requirements.txt
node tool/test/run_tests.mjs --godot /absolute/path/godot --python .venv/bin/python
node tool/network/build_signaling_bundle.mjs
```

测试只使用本机临时连接。日志与含 SHA-256 清单的部署包输出到忽略的 `build/`。测试无需公网服务器或游戏资源。

另有 `python test/core/network/self_host_test.py --godot GODOT_PATH --openssl OPENSSL_PATH`：将白名单包解压到隔离目录，用实际 Godot 和 WSS 验证启动、TLS、准入和 TURN 签名。需要本机 OpenSSL、Node、tar；不会启动 TURN 或访问公网，不代替多设备验收。Windows 传入实际 Godot 引擎 `.exe`，避免用另启子进程的 console 包装器。

## 搭建与客户端接入

完整步骤见 [部署说明](doc/deployment.md)，协议见 [信令契约](doc/protocol.md)，防护及容量边界见 [服务防护](doc/security.md)。当前默认网关最多 16 个连接，信令最多 64 个连接；这不是大规模并发验收结论。

服主准备公网 IPv4、域名/对应证书、Godot、Python 和 coturn 后，用通用生成器创建私有配置：

```sh
python3 tool/network/configure_server.py --output private \
  --public-host game.example.com --public-ip PUBLIC_IPV4 --bind-ip LOCAL_IPV4
```

示例域名与 IP 占位符须换成自己的值。默认入口长期有效，TURN 凭据仍在入房时短期签发；指定 `--entry-days 30` 可生成限时入口。再次运行不会覆盖已有目录或更换地址。详细的证书、systemd、端口与验收步骤见 [部署说明](doc/deployment.md)。

**给玩家的是 `private/server-address.txt` 中的完整 `wss://…/ws/…` 地址。** 玩家在网页版游戏中打开“多人联机 → 服务器列表 → 新增服务器”，填写自选名称、粘贴完整地址并保存，然后选择该服务器加入。完整地址包含端口和路径，无需另填端口，也不需要重新构建或托管客户端。不要发送 TURN 密钥、证书私钥或整个配置目录。

不同服务器的房间目录和房间码彼此独立；一起玩的玩家需要添加并选择同一服务器。添加服务器成功只表示地址已保存，不代表服务可达。加入后由服务下发临时 ICE 凭据，跨网连接仍需要可用的 TURN。

信令使用协议 v2。服主按玩家 Web 的内容版本选择战斗包，给玩家分享本机生成的地址即可。客户端源码见 [wuwa-brawl](https://github.com/copyer12138/wuwa-brawl)。

原生客户端的内置信令核心是本仓库的固定版本副本。战斗运行包随仓库按内容版本交付，包含已导出的游戏脚本、资源和原生 WebRTC 库。公开分发前需由维护者确定许可。信令源码的来源、同步方法及回归要求见[架构](doc/architecture.md)。
