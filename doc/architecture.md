# 服务端架构与仓库边界

`0-src/core/network/` 保存可嵌入原生客户端的信令服务、房间名和 ICE 校验；它们只依赖 Godot。`0-src/server/` 保存独立进程入口、TURN 凭据签发和 WSS 网关。`tool/` 保存构建与 Linux 配置生成器；`test/` 保存本机回归和显式远端探测。

基础信令项目独立运行，WSS 连接固定回环信令。Web 房主（peer 1）负责组房与选角，版本化战斗包提供独立的服务器权威模拟，玩家通过 WebRTC 连接战斗进程。战斗包从游戏工程导出，在服务端仓库的 `releases/linux-x86_64/` 随匹配的内容版本交付。服主可直接从此仓库构建完整部署包。

## 客户端内置信令

官方 Web 地区入口可将本机 WSS 的固定回环上游指向 `0-src/server/region_directory.py`。它聚合公开目录、请求私有节点预留房间并返回节点玩家入口。每个节点的独立 WSS 保持连接本机权威进程；权威游戏包在客户端项目导出。房间管理、战斗连接和 TURN 流量均在节点落地。自建单节点沿用原配置。

客户端为离线开发和原生导出保留一份受控源码副本，不依赖子模块或运行时下载。本仓库是以下文件的维护源，路径保持相同，UID 一并同步：

- `0-src/core/network/signaling/signaling_server.gd`
- `0-src/core/network/ice_configuration.gd`
- `0-src/core/network/room_name.gd`
- `test/core/network/` 下的 `signaling_server_test.gd`、`signaling_security_test.gd`、`room_name_test.gd`、`room_latency_test.gd`

服务专用的 TURN 签发测试与 WSS 网关不进入客户端。客户端 `InternetManager` 仍统一持有内置服务、发现和连接生命周期；不改变原生建房流程。

共享代码修改流程：先在服务端修改并运行本仓库测试、提交，再在客户端执行：

```sh
node tool/network/sync_server_core.mjs --server ../wuwa-brawl-server --update
node tool/network/sync_server_core.mjs --check
```

客户端清单记录服务端提交和每个文件的 SHA-256（统一 LF）。只检查客户端副本无需服务端 checkout；加 `--server` 可以核对两个仓库。更新拒绝覆盖尚未移植回服务端的本地改动，也拒绝使用未提交的服务源码。

随后运行客户端的 InternetManager、WebSocket、WebRTC 和原生局域网回归，提交客户端副本及清单。协议变更需要同时更新两仓库契约和兼容性检查；仅搬迁文件不增加协议/内容版本。

## 本次来源

初始代码来自客户端 `develop` 合并提交 `5b57617`。服务端使用新的独立历史，避免把游戏素材或历史部署资料带入未来公开仓库。构建严格按白名单收集运行文件、部署文档、配置生成器与 systemd 示例，不打包测试、缓存或私有配置。

2026-11-19 补齐自建服流程：通用配置生成器为每个实例创建独立入口令牌和 TURN 密钥，默认长期 WSS 地址；临时服仍支持到期断连。网页可手动添加该地址，准入时继续由服务签发短期 ICE 凭据。网关配置预检、部署包和独立进程回归见部署与防护文档。本次只修改服务专用代码与工具，未修改共享信令核心、协议格式或客户端副本。
