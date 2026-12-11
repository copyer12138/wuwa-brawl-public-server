# 为 Web 自建服安装战斗运行包

正式 Web 由服务器模拟战斗。当前仓库随附 `battle-v181-uppercut-release-facing` 的第二版 Linux x86_64 战斗运行包，引擎为 Godot 4.7.2。服主克隆服务端仓库即可取得匹配的战斗包和 SHA-256 清单。

## 安装

1. 在仓库根目录运行 `node tool/network/build_signaling_bundle.mjs --with-battle`。将输出的 `wuwa-server-*.tar.gz` 解压到 `/opt/wuwa-brawl-server`。按[部署说明](deployment.md)准备非 root 服务用户 `wuwa`、Python 环境、coturn、Linux Godot 引擎及与公网地址匹配的可信 TLS 证书。用 `configure_server.py` 生成本机的配置，安装到 `/etc/wuwa-brawl`。如果使用短期 IP 证书，续签钩子要将更新后的证书部署到网关和 TURN 读取的位置。
   单房测试配置在生成时加入 `--turn-allocation-bytes-per-second 40000 --turn-bytes-per-second 1000000`。这两个值分别是每个 TURN 分配和所有分配每方向的字节/秒预算，一名玩家可能占用多个分配。对已有安装，可在空房时核对 `turnserver.conf` 中的 `max-bps` 和 `bps-capacity`。保留私网及回环地址限制；采用公网 IPv4 的节点应有一条仅含自身公网 IPv4 的 `allowed-peer-ip`。同一节点上的两名房间成员需要能中继到对方的公网分配地址。
2. 在安装目录核对战斗归档，解压后校验文件。任一步失败都应停止安装。

   ```sh
   cd /opt/wuwa-brawl-server
   (cd releases/linux-x86_64 && sha256sum -c SHA256SUMS) &&
     sudo tar -xzf releases/linux-x86_64/wuwa-authority-battle-v181-uppercut-release-facing-r2-linux-x86_64.tar.gz &&
     sha256sum -c SHA256SUMS
   ```

3. 保持 `battle.pck`、`addons/webrtc_native/lib/` 的相对布局。引擎位于 `runtime/godot` 时，可在新的安装目录运行 `sudo ln -s ../addons runtime/addons`。安装基础包提供的三份 systemd 单元后，添加战斗服务启动配置。

   ```sh
   sudo install -o root -g wuwa -m 640 admission.example.json /etc/wuwa-brawl/admission.json
   sudo install -D -m 644 authority.conf /etc/systemd/system/wuwa-signaling.service.d/authority.conf
   sudo systemctl daemon-reload
   sudo systemctl enable --now wuwa-signaling wuwa-turn wuwa-wss
   ```

   如果基础信令已经启动，等待空房后重启 `wuwa-signaling` 以加载覆盖配置。日志出现 `BATTLE_AUTHORITY_READY` 表示战斗服务已经监听。样例准入配置允许同时创建一间房，达到上限时仍可按码加入已有房间。

## 发给玩家和验收

只分享配置生成器输出的 `server-address.txt`。玩家在网页大厅打开「服务器列表 → 新增服务器」，填写名称、粘贴整行 WSS 链接，保存后选中该服务器并加入。一名玩家开私房，另一名玩家在同一服务器里输入房间码，然后由建房者开局。检查双方进入战斗、能操作，并在退出后确认房间数回到零。

能刷新目录只验证了 WSS。若提示「该节点尚未启用服务器权威对战」，请核对 `wuwa-signaling` 的实际启动命令是否已加载 `battle.pck`。若能入房但迟迟未进战斗，再检查 TURN 端口、分配预算、证书有效期和两端内容版本。生成器重建配置会产生新链接，升级战斗包时保留现有配置即可沿用原链接。
