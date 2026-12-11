# 信令协议 v2

统一账号网关在 `/account` 确认 `allowed` 后发送 `presence_ready`。支持该能力的 Web 客户端在同一连接上用 `{"type":"select","region":"<入口摘要>"}` 登记当前多人服务器；空字符串清除归属。入口摘要为带用途前缀的规范化玩家入口 SHA-256。每个获准账号最多计入一个入口，断线回收。查询 `{"type":"counts","id":1,"regions":[...]}` 最多携带 40 个摘要，回包包含相同的 `id` 和对应的整数 `counts`。旧客户端忽略能力通知，新客户端在旧网关上继续使用原登录协议。人数查询只返回合计。

本仓库维护独立信令。信令处理连接准入与生命周期摘要，Web 客户端和权威进程通过 WebRTC 同步战斗。下文的 `battle-v15-compact-sync` 是早期房主权威协议的示例内容版本。当前 Web 应选择与客户端匹配的战斗运行包，见[自建权威服](authority_runtime.md)。

## 信令协议 v2

在线客户端可在 `list_rooms` 中发送布尔字段 `measure_gateway=true`。通过鉴权和限流后，WSS 入口先回 `gateway_ack`（同一请求号，载荷为空对象），随后目录返回 `rooms` 或 `error`。首个回执仅供入口往返计时；房间和容量仍以有效的 `rooms` 为准。未请求测速的客户端只收到目录结果。旧入口没有回执时，客户端使用目录完整往返时间。

地区目录按需汇总节点状态；并发请求共享正在执行的查询，列表可复用最近一秒的汇总。建房和入房跳过已完成的缓存，建房仍须取得节点的实时预留票据。地区配置重新载入后使用新的缓存。

启用峰值线路保护的节点网关在转发 create_room、join_room 时覆盖私有字段 `_network_group`。它以进程内随机密钥对实际 TCP 来源前缀（IPv4 /24、IPv6 /64）计算短 HMAC，仅在内网传给权威进程。未启用时网关剔除此字段。节点仅在开启保护时统计该标记，不在玩家响应和质量日志中输出。玩家沿用现有协议 v2 与 v180 内容版本。

每条消息是 UTF-8 JSON 对象，使用 WebSocket 文本帧。公共信封如下：

```json
{
  "protocol": 2,
  "type": "create_room",
  "request_id": 7,
  "payload": {
    "content_version": "battle-v15-compact-sync",
    "capacity": 4,
    "visibility": "public"
  }
}
```

- `protocol` 固定为 2；`content_version` 当前为 `battle-v15-compact-sync`，v14 加入漂泊者色板与同角色配色互斥。v15 引入紧凑输入与关键帧差量快照，旧 v14 及更早版本不得入房。v13 新增玩家展示资料 RPC。v12 已新增共享选场字段。v11 已新增房主暂停权威快照及输入暂停代次。在三命、击杀统计与权威排名基础上，新增存活角色掉出下边界立即 KO 扣一条命、隐藏至少 2 秒再复活或淘汰的规则。已 HP 归零再落底不重复扣命；训练落底同样至少等待 2 秒，仍无限复活；侧面与顶部保留原回场。更长的自定义死亡 / 复活延迟仍保留，细节见 [房主权威战斗](https://github.com/copyer12138/wuwa-brawl/blob/develop/doc/host_multiplayer.md)。旧 v9 及更早客户端均不能加入，目录也须过滤；v4 底部回场规则已不兼容。v2 为公开 / 私人准入新增必填 visibility，拒绝旧 v1，避免旧服务忽略私人设置。v7 还覆盖关闭席位 RPC、未入席成员状态和恢复房主 CPU 选角；协议版本和内容版本仍须分别校验。
- 有响应请求使用正整数 `request_id`，响应回显同一值；通知、relay、room_status、leave_room 使用 0。客户端丢弃已取消或过期请求的响应。
- ID 和计数必须是没有小数部分的有限 JSON 数字，范围不超过 `2147483647`；不能用字符串、布尔值或小数代替。Godot 将 JSON 数字解析成浮点数，管理器会再校验转换。
- 信令适配器限制每条消息 64 KiB、每帧最多处理 32 条。服务端也必须限制大小、队列与发送频率，不能只依赖客户端。
- 公网网关按真实 TCP 来源限制连接、消息与刷新/建房/入房，重连不重置 IP 预算；信令再按连接限制操作与 SDP/ICE。请求超限沿用 `error`，原 request_id 配合 `reason=rate_limited`，不改变协议版本。消息信封限定四字段、载荷最多八字段、嵌套最多八层；详情及测试额度见 [联机服务防护](https://github.com/copyer12138/wuwa-brawl/blob/develop/doc/network_security.md)。
- 所有房间通知、relay 和房间生命周期命令带 `session_id`。旧 session 消息不得作用于新房间。

### 请求与响应

官方可选地区入口接受协议 v2 的列表、建房及加入。新客户端在建房／加入中声明 `region_routing=1`；地区以原请求号回送 `room_route`（`content_version`、`signaling_url`），建房增加单次 128 位十六进制 `ticket`。节点最终回送普通 `room_joined`，房间描述及 WebRTC 协议保持一致。节点通过码前缀处理私人房间，目录按公开房间 ID 处理列表加入。`region_full` 表示该区暂不能接新房，既有房间仍可加入；`invalid_reservation` 表示建房需要重新分配。只有私有回环控制链路接受 `region_control`；该消息不在公网 WSS 白名单内。

| 方向 | `type` | `payload` |
| --- | --- | --- |
| 客户端 → 服务端 | `list_rooms` | `{"content_version":"battle-v15-compact-sync","measure_latency":true}` |
| 服务端 → 客户端 | `rooms` | `{"rooms":[...],"can_create_room":true}`，回显列表请求号。地区节点池以可接新房的兼容节点计算此布尔值；旧入口可省略。`false` 仅暂停创建新房，查询与加入已有房间仍按原规则执行。 |
| 客户端 → 服务端 | `create_room` | `{"content_version":"battle-v15-compact-sync","capacity":4,"visibility":"public","name":"一起来玩"}`（或 `private`；name 可选） |
| 客户端 → 服务端 | `join_room` | `{"content_version":"battle-v15-compact-sync","room_id":"room-42"}` 或使用 `"code":"ABCD-12"` |
| 服务端 → 客户端 | `room_joined` | 下述房间描述，回显创建或加入请求号 |
| 服务端 → 客户端 | `error` | `{"reason":"room_full"}` 等失败原因，回显请求号 |

`create_room.payload.name` 为可选字符串。客户端副本和服务端共同使用 `core/network/room_name.gd` 校验，但服务端独立执行，不信任 UI：原始输入最多 64 字符，去除首尾空白后最多 16 个 Unicode 字符，空值 / 缺省为“一起来玩”；非字符串、超长及内嵌控制字符、换行均以 `invalid_room_name` 拒绝，不预留房间。每个房间独立保存规范名称，目录和入房响应的可选 `name` 返回该值。客户端校验目录 / 入房名称，兼容缺少 name 的旧响应。

房间名是 v13 时加入的兼容信令元数据扩展，当前信令仍为 2、客户端内容为 v15。旧请求未传名称时使用默认名；旧服务不保证保存新名称。昵称、角色配置、房间码与 session_id 不使用房间名替代。

`rooms` 示例：

```json
{
  "protocol": 2,
  "type": "rooms",
  "request_id": 6,
  "payload": {
    "rooms": [
      {
        "room_id": "room-42",
        "name": "练习房",
        "players": 1,
        "capacity": 4,
        "visibility": "public",
        "content_version": "battle-v15-compact-sync"
      }
    ]
  }
}
```

目录只展示 `visibility=public`、兼容内容版本且处于选角阶段的房间。服务接受容量 4 或 5；默认四人，房主打开观战席后变为五人。`players` 统计全部已准入连接，包括观战者，不是战斗席位数或 CPU 数。没有实现分页；目录延迟字段是信令估算，语义见下文。

加入客户端收到的 `room_joined` 示例；创建房间的响应把 `local_peer_id` 改为 1、`peers` 改为 `[1]`：

```json
{
  "protocol": 2,
  "type": "room_joined",
  "request_id": 7,
  "payload": {
    "room_id": "room-42",
    "session_id": "c8e66c6f-981a-4f53-981a-b84be9700191",
    "local_peer_id": 2,
    "host_peer_id": 1,
    "peers": [1, 2],
    "visibility": "public",
    "code": "ABCD-12",
    "capacity": 4,
    "content_version": "battle-v15-compact-sync"
  }
}
```

`room_id`、`session_id` 是非空字符串，最长 128 字符；`peers` 不重复、人数不超过 `capacity`、包含房主与本地 ID。`capacity` 为整数 4 或 5；为兼容早期描述，缺省按 4 处理，五人房间必须显式传 5。信令只决定连接准入，不分配战斗或观战角色；角色归属由 MatchSeats 的房主 WebRTC RPC 确认。服务端为每次新建房间分配唯一 session；同一 session 内 peer ID 不复用，重新加入用新 ID。不要依赖房间码作为会话安全边界。房间码 `code` 由服务端分配和解析，最多 16 字符，仅大写字母、数字及 `-`；公开房间通过 ID 加入时可省略，私人房间必须返回非空有效码；任何按码加入的响应都必须回显请求的 code。客户端同时校验 ID 加入的 room_id，不能用相关请求号返回另一房间。新建私人房使用六位随机十进制码，保留前导零；地区节点在前面加上稳定的数字路由前缀。目录按最后六位之前的前缀定位节点，继续支持旧房间码。选角页默认隐藏私人房号，点击后显示，再次点击或离开选角页即隐藏。

`visibility` 在创建请求及所有 `room_joined` 描述中必填，只能为 `public` 或 `private`。客户端核对建房响应与请求类型一致，否则释放预留；不能在缺省字段时把房间当作公开。每条目录摘要均须标明类型。显式请求 `include_private=true` 时才展示私人房的自定义名称、人数、容量和阶段；其 `room_id` 仅用于标识列表行。任何摘要都不含房间码。私人加入必须通过 `code` 查找与准入；客户端同时拒绝 ID 加入返回私人描述。

创建选择弹窗关闭时取消未完成请求，服务端应按下述连接关闭规则释放预留。房间类型只属于信令准入，不增加第二份战斗配置，选角、加载和重赛仍复用 WebRTC 权威流程。

### 成员与房间生命周期

以下消息公共信封均为 `protocol:2`、`request_id:0`：

| 方向 | `type` | `payload` |
| --- | --- | --- |
| 服务端 → 房间成员 | `peer_joined` | `{"session_id":"…","peer_id":3}` |
| 服务端 → 房间成员 | `peer_left` | `{"session_id":"…","peer_id":3}` |
| 服务端 → 房间成员 | `room_closed` | `{"session_id":"…"}` |
| 房主 → 服务端 | `room_status` | `{"session_id":"…","phase":"loading","capacity":5}` |
| 房主 → 服务端 | `reject_peer` | `{"session_id":"…","peer_id":3,"reason":"room_locked"}` |
| 任意成员 → 服务端 | `leave_room` | `{"session_id":"…"}` |

服务端必须实施以下规则：

1. WebSocket 连接绑定已认证或已分配的成员身份、peer ID 和当前 session。只有房主可修改 `room_status`、执行 `reject_peer`；成员不能冒充房主。
2. 只在房间为 `selection`、版本一致且未满员时接纳新人。`loading`、`playing` 和 `results` 拒绝加入；房主返回选角后才重新开放。host 的 `reject_peer` 是处理开局与入房交错的兜底，服务端必须撤销预留、通知新人和已有成员。
3. 处理 `leave_room` 与 WebSocket 关闭时，必须清除成员和预留资源；非房主退出广播 `peer_left`，房主退出广播 `room_closed` 并删除房间。
4. 请求已执行但响应丢失、客户端超时或取消时，也必须依靠连接关闭释放房间，不能留下幽灵房主。`leave_room` 是尽力发送，不能把收到它作为唯一清理条件。
5. 相同连接重复退出、超时清理或重复通知应安全处理。不得自动把另一名成员改成 peer 1。
6. 房间目录、加入许可、成员增减、phase 和 capacity 必须由服务端串行协调；不能只依赖客户端 UI 禁用按钮防止满员或战斗中加入。容量只能为 4 或 5，只允许在 `selection` 更改，且不能小于当前已准入人数。默认四人，不能看到五连接传输上限就默认接纳第五人。
7. `room_status.capacity` 只表示成员准入上限。是否开启观战、道具赛、具体观战者及四个战斗席位等规则全部经 MatchSeats 的 WebRTC RPC 同步，信令服务不维护第二份游戏规则。每次新成员的 `room_joined` 必须带当时的容量；已有客户端在接受房主规则快照后更新容量镜像。

### SDP / ICE 转发

客户端发送：

```json
{
  "protocol": 2,
  "type": "relay",
  "request_id": 0,
  "payload": {
    "session_id": "c8e66c6f-981a-4f53-981a-b84be9700191",
    "to_peer_id": 2,
    "data": {"kind": "description", "type": "offer", "sdp": "..."}
  }
}
```

服务端向目标转发时，把目标字段改为真实发送者字段：

```json
{
  "protocol": 2,
  "type": "relay",
  "request_id": 0,
  "payload": {
    "session_id": "c8e66c6f-981a-4f53-981a-b84be9700191",
    "from_peer_id": 1,
    "data": {"kind": "description", "type": "offer", "sdp": "..."}
  }
}
```

`from_peer_id` 必须由服务端根据 WebSocket 连接填写，忽略客户端自报的 sender。仅转发同一 session 内已获准的 `1 ↔ 客户端`，禁止客户端互相 relay 或向其他房间发送。

**服务端发送顺序是协议的一部分：** 新人必须先收到 `room_joined`，房主必须先收到对应 `peer_joined`，再向相应连接投递任何 SDP / ICE relay。两端据此预注册 PeerConnection。不同连接间的时序需通过服务端队列协调；不能先转发 offer 再补成员通知，否则客户端按未准入 peer 丢弃信息。房主作为 offer 发起方，新人只对已准入的房主应答。

`data` 的完整格式如下；ICE 消息替换上例的 `data`，信封不变：

```json
{"kind":"description","type":"offer","sdp":"..."}
```

```json
{"kind":"description","type":"answer","sdp":"..."}
```

```json
{"kind":"candidate","mid":"0","index":0,"candidate":"candidate:..."}
```

`index` 是 0–65535 的整数，`mid` 最多 256 字符，`candidate` 最多 4096 字符，每个 peer 最多缓存 / 接受 128 条候选。SDP 最多 65536 字符，但整个 JSON 文本帧仍受 64 KiB 限制，字符串转义和信封也计入大小。未知 peer 不自动创建，重复 SDP / ICE 会被拒绝；SDP 前到达的 ICE 有界缓存。信令服务只做受限转发，不执行 SDP、不把任意 JSON 转为 Godot 对象或资源。修改字段时必须同步客户端实现和协议。

WebRTC 连接、通道、场景就绪和加载屏障由客户端 InternetManager 统一管理。房主最多连接四名远端成员，其他成员只连接房主。服务端不创建 MultiplayerPeer，不处理战斗 RPC；通道契约见[客户端房主联机文档](https://github.com/copyer12138/wuwa-brawl/blob/develop/doc/host_multiplayer.md)。

## 手动刷新目录的延迟估算（v13）

只有 list_rooms 显式携带 measure_latency=true 且有可加入房间时，服务向请求者与各房主发 latency_probe（request_id=0，payload.nonce 为随机 16 位十六进制）。直连 WS 客户端原样带回 nonce 作为 latency_echo；测试 WSS 网关将此消息转换为 WebSocket 控制 Ping，浏览器网络栈回 Pong 后，网关只为相同连接当前匹配的 nonce 回 latency_echo。不依赖游戏逐帧轮询，避免游戏消息处理暂停导致误报；实际网络不通仍按时超时。错误、重复及旧连接 Pong 被忽略，普通客户端 Ping 仍正常应答。

服务按真实连接绑定 nonce，忽略重复、错误、迟到回声；每连接复用 2 秒内成功样本或 1500ms 内正在进行的探测，失败超时不再沿用成功缓存周期。单次目录最多等待 1500ms，不存在后台周期测量，也不建立房间 WebRTC。

rooms 每项可选 latency_kind=signaling_estimate、ping（整数毫秒，超时 -1）。数值是请求者→信令服务 RTT 与房主→信令服务 RTT 之和，包括处理排队；不是实际 P2P / TURN 对战 RTT。界面直接显示 `133ms`，不加“约”，仍保留内联估算说明。数据无效保留未知值；计时期间开局、关闭的房间不再返回，人数和容量使用完成时摘要。新目录 / 入房请求替换旧等待，断线清空探测状态，客户端仍校验请求号和连接代次。

每房间额外控制载荷约数百字节，另有 WebSocket / TLS / TCP 开销；首次建 WSS 的握手不属于这项新增测量。32 个房主约几到几十 KB / 次刷新，不含原房间目录、头像和游戏流量。多人同时刷新时共用短缓存。原生发现仍只广播地址，随后的 WS 目录也可测量；扫描窗口为 3.3 秒，最后 1.6 秒不新增地址探测，以容纳服务端超时。

展示资料经 feature 层 WebRTC RPC 同步，不进入信令摘要；字段、权限和缓存见 [Toy 入口与玩家资料](https://github.com/copyer12138/wuwa-brawl/blob/develop/doc/toy-web/access_and_profiles.md)。

WSS 网关可在可信上游返回的 `room_joined.payload` 增加可选能力 `route_log_v=1`。显式线路测试包据此发送协议 v2 的 `route_sample`，请求号固定为 0。网关消费该消息，不向 Godot 或其他玩家转发。载荷恰含 `session_id,peer,state,route,rtt_ms,tx,rx,connect_ms`。peer 表示远端，发送者取自该连接已获准的身份，只接受同房的房主—成员链路。状态为 WebRTC 连接状态或 unknown，路径为 direct、relay、unknown。时间单位为毫秒，收发为 DataChannel 累计字节，未提供的测量为 null。每连接另限突发 20 条、每秒恢复 2 条额度，过期和不合法的测量直接忽略。旧网页可忽略能力字段。

## 房间目录的阶段

大厅通过 `list_rooms.include_active=true` 请求展示正在加载、对战和结算的房间，另传 `include_private=true` 时也包含私人房，行摘要的 `phase` 分别为 `loading`、`playing`、`results`。缺省只返回选角中的公开房间。节点按实际阶段检查列表加入和按码加入，开局后返回 `room_locked`。
