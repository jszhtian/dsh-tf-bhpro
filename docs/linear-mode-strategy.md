# TF-BHPRO × OSSM 载体：Linear → 档位 / 模式转换策略

状态：2026-12-21 已实现并端到端实测通过。算法与状态机位于 `buttplug/tf_bhpro_core.py`，调度与编排位于 `buttplug/tf_bhpro_engine.py`，HAL 位于 `buttplug/tf_bhpro_hal.py`，入口与兼容 facade 仍是 `buttplug/tf_bhpro_bridge.py`；分层说明见 `docs/architecture.md`。

## 1. 载体与数据流

- Intiface 3.2.2，Buttplug v4。用户配置（`buttplug/buttplug-user-device-config-v5.json`，安装见
  `buttplug/INSTALL.md`）把内置 `ossm` 协议绑到 Device Websocket 名 `TF-BHPRO`；
  base_id 用内置 OSSM 定义，不依赖会被 UI 保存清空的 `configurations`。
- Intiface 显示为 `Kinky Makers OSSM`，**单个特征**同时声明两个输出：
  `HwPositionWithDuration`（Value 0..100，Duration 0..100000）与 `Oscillate`（0..100）。
- 桥接连 Intiface Device Websocket Server `127.0.0.1:54817`（init `{identifier,address:TF-BHPRO,version:1}`），
  解码 OSSM ASCII 快照：`stream:{pos}:{dur}` → 活塞；`set:speed:{0..100}` → 振荡。
- 输出到设备：BLE 地址来自 `buttplug/bridge-config.json`（可用 `TF_BHPRO_ADDRESS` 覆盖；留空则按名称扫描），
  服务 `0000ffac`，写特征 `0000ffb7`；
  `MODE=0x1E`(1..4)、`LEVEL=0x1F`(1..15)、`RUN=0x1D=2` 停止；每次写后间隔 0.35s。
- 写 MODE 会让设备把 LEVEL 重置为 3，所以 MODE 变化后强制重写 LEVEL。
- 所有写入由 latest-wins 写入器完成（只保留最新目标值），不会排队积压。

## 2. Linear 样本与状态机

- 位置归一化 `p = pos/100`；记住上一次请求的位置 `prev_pos`（`reset_linear_to_idle` 也保留）。
- `|dp| <= DEADBAND(0.005)` → `holding`；否则 `moving`；窗口外的旧样本按 `WINDOW_S` 丢弃。
- `holding` 持续 ≥ `HOLD_GRACE(0.5s)` → 速度置 0 并停止（`[linear] hold ... -> stop`）。
- 恢复移动（新行程）时清空样本 / 翻转时间 / EMA，避免旧节奏污染。
- 空闲：超过 `IDLE_TIMEOUT(1.5s)` 没有 Linear 命令（长命令用 `duration+0.5s`）→ 停止并回 idle。

### 2.1 慢速移动 / 长 duration：边沿单次脉冲（2026-12-21 新增）

Intiface 的 Linear 面板点 **Toggle Oscillation**（Duration 3000ms、范围 0–100）时，每 3 秒只发一条
`stream:100:3000` / `stream:0:3000`：一条命令就代表整段移动，并不是连续的行程流。旧逻辑只在到达时打一个样本，
窗口内凑不出两个点，速度只闪一下 LEVEL 1 就归零，表现为“不响应”。

- **判定**：命令的 `duration` 不短于采样窗口（`duration >= EDGE_MIN_DUR_S`，默认等于 `WINDOW_S`，即 3000ms
  会触发、2999ms 仍走频率通道）。与上一次请求位置相比有实际变化（超出 `DEADBAND`）才算一个边沿；同位置命令是 holding。
- **触发**：每个改变的 target 只触发一次短脉冲，**上升沿（0→100）和下降沿（100→0）各一次**；不再用频率估算，
  不参与 AUTO_MODE 的振幅 / 节奏投票。设备没有原生“位置伺服 / 单次行程”命令，所以“单次作动”实现为
  **强制 MODE 1 + 按移动距离取 LEVEL + 定时 STOP** 的短连续脉冲（软件开环，不是到达某个物理位置）。
- **强度**：`level = clamp(round(|Δp| * 15), 1, 15)`；全行程 → LEVEL 15（speed 100），移动 60% → LEVEL 9。
- **时长**：不按请求里的 3000ms 持续运行。writer 执行完 `apply_speed`（MODE、LEVEL 两帧各带一次 `FRAME_GAP=0.35s` 的尾部等待）后才把 `pulse_until` 设为当前时间 + `TF_BHPRO_EDGE_PULSE=0.45s`，再由 processor 每 `TICK=0.15s` 检查到期并写 `RUN=2`。因此从 **LEVEL 帧写入到 STOP 约 0.8–0.95s**，从 **首帧 MODE 写入（实际开动）到 STOP 约 1.15–1.3s**；`EDGE_PULSE` 是驱动序列完成后的额外保持时间，不是物理总时长。
- **覆盖与取消**：脉冲期间来的新边沿覆盖旧脉冲（writer 按 generation 只给最新一次计时）；同位置 hold 到达会立刻结束
  脉冲；较短 duration 的新移动命令会退回频率通道并清掉脉冲超时；空闲保护 / 断线重连仍照常生效。
- **空闲启动的首个目标**：`prev_pos is None` 且第一条是慢速、非 0 目标时，按初始目标 0 → 该目标的上升沿**立即触发第一次脉冲**（Intiface 的 Linear 控件默认从 0 开始，Toggle 的首条即 100）；若首条慢速目标是 0 则只记基准，下一次上升到非 0 才触发。快时长首命令仍沿用原基准规则。
- **关闭**：`TF_BHPRO_EDGE_MIN_DUR=0` 关闭边沿分支（全部回旧频率逻辑）；`TF_BHPRO_EDGE_PULSE=0` 基本不保持脉冲。
- **日志**：`[edge] slow Linear move (3000 ms) at pos=0.000 -> Mode 1 level=15 pulse`，随后
  `[toy] ... 1e 01`（MODE 1）、`... 1f 0f`（LEVEL 15），到期 `[edge] pulse complete ... -> stop` 与 `... 1d 02`。
  离线回归见 `buttplug/tests/test_slow_linear_edge.py`（状态机 + 缩放的真实异步 writer/processor 四组脉冲写帧：首条 100 起算上升沿，随后 0/100/0）。
- **2026-12-21 19:30 真机实测**：v4 客户端（本地验证探针 `long_linear_probe.mjs`）以 3 秒间隔发送 `HwPositionWithDuration` 100 → 0 → 100 → 0，每条 Duration=3000。空闲后的第一条 100 立即按 0→100 上升沿触发，随后 0→100→0 的下降/上升/下降也各触发一组，共四组：`[edge] slow Linear move (3000 ms)` → MODE 1（`1e 01`）/ LEVEL 15（`1f 0f`）→ 设备状态通知 `1d=01 1e=01 1f=0f` → `[edge] pulse complete ... stop` → RUN=2（`1d 02`），四组写帧 sn=2..13。说明首条边沿、边沿映射与定时停止在真机上生效；主观手感 / 脉冲时长仍需按个人偏好调 `TF_BHPRO_EDGE_PULSE`。

## 3. 频率 → LEVEL（档位）

每个 `TICK_S(0.15s)` 计算一次，采样窗口 `WINDOW_S` 默认 3.0s（环境变量限制在 2..4s）：

- 振幅 `amp = 窗口内 max(p) - min(p)`；`amp < AMP_MIN(0.15)` 视为无运动，频率 0。
- 翻转通道：窗口内方向翻转时刻 `revs`（N≥2）：`freq_flip = ((N-1)/2) / span`；
  `span = revs[-1]-revs[0]`，下限 0.3s。（相邻转向点是半周期）
- 速度通道：只取最近 `VEL_FRESH_S(1.2s)` 的行程样本，`|p1-p0| / (2 * amp * dur_s)`，取最大值。
- `freq = max(freq_flip, freq_vel)`；EMA：`freq_ema = 0.5*freq + 0.5*freq_ema`（freq=0 时归零）。
- 档位：`level = 1 + round((min(freq, FREQ_MAX) - FREQ_MIN) / (FREQ_MAX-FREQ_MIN) * 14)`，
  夹在 1..15；`FREQ_MIN=1.0Hz`、`FREQ_MAX=2.5Hz`（与设备 1 档≈1-2Hz、15 档≈2-3Hz 对应）。
- 折算：`speed = level*100//15`，写入前 `level_from_speed(speed)` 回到 1..15；`0` 写 `RUN=2` 停止。
- `Oscillate set:speed:S` 走同一映射：`level = round(S*15/100)`（S=0 停止），与 Linear 取最新来源。

## 4. 模式（AUTO_MODE=1 默认开启）

每个 tick 求候选 `band`：

1. **节奏投票优先**：`rhythm_mode()` 非 0 时直接采用。
2. **无节奏证据**且 `freq>0`：按振幅分档 `mode_from_amplitude`：
   `amp>=0.78→MODE 1`，`>=0.50→MODE 2`，`>=0.29→MODE 3`，否则 `MODE 4`。
3. 候选需连续 3 个 tick 不变且距上次切换 ≥ `MODE_DWELL(2.0s)` 才写入（日志 `[mode] -> n (rhythm=... amp=... freq=...)`）。

### 4.1 暂停检测（从 Linear 命令本身推断，不靠计时猜测）

- `check_linear_pause`：`moving` 状态且距上一条命令结束 `quiet = now - (last_linear_time + last_linear_dur_s) >= PAUSE_MIN(0.35s)`
  → 进入 `in_pause`，`pause_start` 取上一条命令结束时刻。
- `in_pause` 后来了移动命令，或 `holding` 状态结束：`record_pause(now, 实际静默时长)`。
- `record_pause` 仅接受 `PAUSE_MIN <= dur <= PAUSE_MAX(3.0s)` 且 `turn_count >= 2`（这段行程至少 2 次方向翻转），
  存入 `(t_now, cycles=(turn_count+1)/2, dur)`，最多 8 条；随后 `turn_count=0`。

### 4.2 节奏投票 `rhythm_mode`

- 只看 30s 内的记录；若无记录或最新一条早于 `RHYTHM_STALE(12s)` → 返回 0（节奏记忆衰减，回落到振幅分档）。
- `len(rec) < MODE_VOTES(2)` → 0。
- 取最近 4 条 `rec[-4:]`，每条 `cycles` 找最近目标：`RHYTHM_TARGETS = ((2,3),(3,7),(4,10))`，
  误差 ≤ `max(0.75, target*0.12)` 才算命中并计票。
- 平票取最近出现（`last_seen` 较大）的模式；要求 `votes >= MODE_VOTES` 且 `votes*2 >= len(recent)`。
- 典型：3 循环→MODE 2；7→3；10→4；4 循环不投票。

设备事实：MODE 1 连续；MODE 2/3/4 分别每 3/7/10 个周期暂停 0.5-1s（基于 1 档的节奏）；
写入 MODE 2-4 后仍照常写 LEVEL。

## 5. 端到端实测（2026-12-21 18:32–18:33，真实 Intiface + 真机 BLE）

用 v4 客户端探针（OutputCmd HwPositionWithDuration，每段 300ms）：

| 阶段 | 波形 | 期望 | 实测桥接日志 |
|---|---|---|---|
| A | 3 循环 + 1.0s 暂停 ×3 | MODE 2 | `[mode] -> 2 (rhythm=2 amp=1.00 freq=1.67Hz)` |
| B | 7 循环 + 0.8s 暂停 ×2 | MODE 3 | `[mode] -> 3 (rhythm=3 ...)` |
| C | 10 循环 + 1.0s 暂停 ×3 | MODE 4 | `[mode] -> 4 (rhythm=4 ...)` |
| D | 等 12.5s 后连续 50↔100（amp 0.50） | MODE 2 | `[mode] -> 2 (rhythm=0 amp=0.50 freq=1.67Hz)` |
| E | 连续 0↔100（amp 1.00） | MODE 1 | `[mode] -> 1 (rhythm=0 amp=1.00 freq=1.67Hz)` |

备注：每段起始会有一次振幅默认档（如第一段开始 `[mode] -> 1`；D 段起始也有一个 1 档瞬态，等窗口内样本更新为 50↔100 后稳定到 2 档）。设备状态帧确认 1E=02/03/04/01、1F 档位随频率变化。
单测：`buttplug/tests/test_mode_strategy.py`、`buttplug/tests/test_bridge_logic.py`、
`buttplug/tests/test_slow_linear_edge.py` 全部通过。

## 6. 注意事项

- 只允许一个桥接实例（否则抢 BLE/WebSocket，Intiface 日志刷 `already connected` 风暴）。
- Intiface 12345 是单客户端；探针/测试客户端断开会让 Intiface 重建服务器并丢掉 WebSocket 设备记录：
  **先杀旧桥接 python，再重启 intiface_central.exe，再启动桥接**（重启后约 20s 出现 `Device Added: 0 - Kinky Makers OSSM`）。
- `TF_BHPRO_AUTO_MODE=0` 可关闭模式自动选择，回到固定 `TF_BHPRO_MODE`。
- 慢速边沿脉冲是开环“开一会儿再停”，不是定位；MODE 1 / LEVEL 取移动幅度，暂停风格由设备固有周期决定，不选 MODE 2–4。

## 7. 环境变量（全部可选）

| 变量 | 默认 | 作用 |
|---|---|---|
| TF_BHPRO_WS_URL | ws://127.0.0.1:54817 | Intiface Device Websocket |
| TF_BHPRO_IDENTIFIER | TF-BHPRO | WebSocket 设备标识 |
| TF_BHPRO_ADDRESS | 读 bridge-config.json | BLE 地址（直连失败则扫描名字） |
| TF_BHPRO_MODE | 1 | 固定模式（AUTO=0 时） |
| TF_BHPRO_AUTO_MODE | 1 | 1=按 Linear 自动选模式 |
| TF_BHPRO_FREQ_MIN / MAX | 1.0 / 2.5 | 频率→档位端点（Hz） |
| TF_BHPRO_WINDOW | 3.0 | 采样窗口秒（2..4） |
| TF_BHPRO_TICK | 0.15 | 处理周期秒 |
| TF_BHPRO_AMP_MIN | 0.15 | 最小振幅（0..1） |
| TF_BHPRO_DEADBAND | 0.005 | 同位置判定死区 |
| TF_BHPRO_HOLD_GRACE | 0.5 | 停住后多久停止 |
| TF_BHPRO_VEL_FRESH | 1.2 | 速度通道新鲜窗口秒 |
| TF_BHPRO_IDLE_TIMEOUT | 1.5 | 空闲停止秒（0=关） |
| TF_BHPRO_FRAME_GAP | 0.35 | BLE 写间隔秒 |
| TF_BHPRO_PAUSE_MIN / MAX | 0.35 / 3.0 | 计为一次暂停的静默时长范围 |
| TF_BHPRO_MODE_DWELL | 2.0 | 两次自动模式切换最短间隔秒 |
| TF_BHPRO_MODE_VOTES | 2 | 节奏投票最少票数 |
| TF_BHPRO_RHYTHM_STALE | 12.0 | 无新暂停多久后节奏记忆过期 |
| TF_BHPRO_EDGE_MIN_DUR | WINDOW_S（3.0） | duration ≥ 此秒数的 Linear 移动走边沿单次脉冲；0=关闭 |
| TF_BHPRO_EDGE_PULSE | 0.45 | 边沿脉冲写入成功后额外保持秒数，之后 STOP |
