# 联机压测日志

Linux 节点可选启用 `wuwa-load-log.service`，客户端无需升级。记录器每五秒在 `/var/log/wuwa-load/load-YYYY-MM-DD.jsonl` 追加一条 JSON，文件按 UTC 日期划分，保留最近 14 个 UTC 自然日。测试时记下地区和开始、结束的北京时间。

```sh
# 最近半小时
sudo python3 /usr/local/lib/wuwa/load_log.py report
# 指定北京时间（左闭右开）
sudo python3 /usr/local/lib/wuwa/load_log.py report --since 2026-11-26T20:00+08:00 --until 2026-11-26T20:15+08:00
```

报告按匿名房间标识列出首次和末次采到的时间、房间阶段、最高联网成员数，并汇总网卡与中继速率、连接数、CPU 的峰值和 P95。取样覆盖公开及私人房间。多个房间同时运行时，吞吐属于整台节点；房间人数包括观战者。五秒速率是当次区间平均，窗口内无样本或部分字段缺失时不能据此判断服务器空闲。短于采样间隔的活动可能被漏掉。

| 原始字段 | 含义 |
| --- | --- |
| `connections`、`rooms` | 信令端当前连接数、每个房间的成员数和房主已上报的阶段。房间仅记录随机会话标识的 SHA-256 前 16 个十六进制字符。信令已停止或快照过期时写入 null。 |
| `nic_rx_mbps`、`nic_tx_mbps` | 默认 IPv4 路由网卡收发，含节点其他业务，可与云控制台带宽对照。 |
| `turn_rx_mbps`、`turn_tx_mbps` | systemd 对 TURN 服务进程组的 IP 字节计数差分，可能包含同机转发；与网卡指标分开解读。仅分配中继候选也可能产生流量。 |
| `relay_ports` | 配置的 UDP relay 范围中被占用的不同本地端口数，不能当作玩家数。 |
| `delta` | 本间隔的网卡字节、包、驱动报告的错误和丢弃计数，以及可用的 TURN 字节差。网卡丢弃不能代表玩家链路的丢包率。采样首行与计数器重置后无基线的字段留空。 |
| `cpu_pct`、`available_mib` | 节点总体 CPU 忙碌百分比与可用内存。 |

服务器侧无法测出直连的对战流量、异地实际操作延迟或端到端丢包率；诊断这些问题需要浏览器端数据。压测记录只包含上述汇总字段，原始游戏消息、房间名、房间码、玩家地址与凭据均不写入。

## 安装

升级独立信令入口到支持 `WUWA_ROOM_STATS` 的版本。在信令 systemd 单元的 `[Service]` 中增加 `RuntimeDirectory=wuwa-load-rooms` 和 `Environment=WUWA_ROOM_STATS=/run/wuwa-load-rooms/latest.json`。等待无活动连接时重启信令，避免中断现有房间。未设置该变量时信令按原方式运行。

将 `tool/network/linux/load_log.py` 安装到 `/usr/local/lib/wuwa/load_log.py`，并安装 `tool/network/linux/systemd/wuwa-load-log.service`。记录器使用信令账户读取私有快照；旧部署如使用 `wuwa-test`，应同步调整单元的 User 与 Group。默认 relay 范围为 49160–49223，自定义范围可在记录器单元中设置 `WUWA_RELAY_MIN`、`WUWA_RELAY_MAX`。

```sh
sudo systemctl set-property wuwa-turn.service IPAccounting=yes
sudo systemctl daemon-reload
sudo systemctl enable --now wuwa-load-log.service
sudo systemctl status wuwa-load-log.service
```

独立记录器不创建网络监听，也不采集网络包。若内核或 systemd 不提供服务 IP 计数，TURN 速率为空，仍可使用网卡计数。完整日志可按指定时间段用于后续对照。

### 异地网页线路记录

在 WSS 单元中设置 `Environment=WUWA_ROUTE_LOG=/var/log/wuwa-load/routes.jsonl`、`ReadWritePaths=/var/log/wuwa-load` 和 `UMask=0027`，确认网关账户可写该目录，再在空闲时重启 WSS。当前线路记录在 `routes.jsonl`，有样本时按 UTC 午夜轮转，保留最近 13 个归档。客户端时间之外，网关会给每条上报标记服务器 UTC 接收时间，按 `room` 对照整机五秒采样。房主方向取 `local=1`，`peer` 为对端成员编号。对战期间若改道，应按连续样本分段，跨路径切换的采样区间无法精确拆分字节。收发应用字节不等于网卡出口。接入前失败、客户端退出过快和信令断开都可能使服务器缺少末次记录。

### 可选的已解散房间中继回收

同一房间的 UDP、TCP 和 TLS 候选可能各占一份中继配额。华南使用 `room_turn_cleanup.py` 每两秒读取权威进程的房间快照。一个已观察到的房间消失满六秒后，清理进程列出本机 coturn 分配，再读取一次新鲜快照，用 TURN 用户名中的会话 ID 匹配房间摘要，按分配 ID 回收。活跃房间、未知凭据、缺失或超过四秒的快照均跳过。清理只记释放的数量。暂未观察到的短房间和仍有其他成员的房间继续按正常租期释放。

启用时先备份 coturn 配置并核对当前房间与连接数均为零。将本机生成的独立 64 位十六进制口令写至 `/etc/wuwa-room-turn/cli-password`（root 所有，目录 0700，文件 0600）。在 coturn 的现有配置中，用 `cli-ip=127.0.0.1`、`cli-port=5766` 和 `cli-password=<coturn 格式的口令摘要>` 替换 `no-cli`。保留既有内网、回环目的地址限制。重启后用 `ss -lnt` 核对该端口唯一监听地址为 `127.0.0.1`。

将 `tool/network/linux/room_turn_cleanup.py` 安装为 `/usr/local/lib/wuwa/room_turn_cleanup.py`，将 `tool/network/linux/systemd/wuwa-room-turn-cleanup.service.example` 安装为同名的 `.service`。示例使用能读房间快照的 `wuwa-test` 账户和 systemd 的 `LoadCredential`。运行 `systemctl daemon-reload` 和 `systemctl enable --now wuwa-room-turn-cleanup` 后，按连续两次四人开房、两间房同时在线时解散其中一间这两种情况复测。回退时先停用清理单元，再在空服时恢复原 coturn 配置并重启中继。
