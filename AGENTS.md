# 开发约定

Git 提交标题和正文使用中文。修改前阅读 `doc/architecture.md`、`doc/protocol.md`；部署相关同时阅读 `doc/deployment.md`。

- 本仓库维护 WebSocket 信令、WSS 网关和 TURN 凭据工具。`releases/linux-x86_64/` 保存与正式 Web 匹配的战斗运行包及 SHA-256，更新时一并校验完整部署包。
- Web 的独立战斗进程经 WebRTC 模拟战斗，房主 peer 1 管理房间。旧房主权威客户端保持原协议。不得经信令转发输入、位置、伤害或快照。
- 最多五名联网成员；信令只处理准入与容量摘要，不分配战斗/观战角色或维护选角配置。
- 验证真实连接、请求 ID、session、协议与内容版本，保持旧请求隔离、退出清理、限流和准入通知先于 relay 的顺序。
- `0-src/core/network` 中共享文件以本仓库为源；修改后按 `doc/architecture.md` 同步客户端副本并验证局域网。
- 源码、测试、工具分别放 `0-src`、`test`、`tool`；输出放忽略的 `build`。地址、令牌、TURN 共享密钥和证书只能进入忽略目录或服务器私有配置。
- 默认只启动回环信令，不自动部署云服务，不自动修改防火墙。真实 WebRTC、目标 Web/Toy 与跨设备验收不能由本机 WS 或 mock 测试代替。
