# TF-BHPRO Buttplug 桥接架构

状态：2026-12-21。行为与参数说明见 [linear-mode-strategy.md](linear-mode-strategy.md)；首次安装见 [INSTALL.md](../buttplug/INSTALL.md)。

## 目标与边界

桥接只做一件事：把 Intiface 经设备 WebSocket 发来的 OSSM 命令，转换成一个 TF-BHPRO 能执行的 MODE / LEVEL / RUN 序列。它不修改 Intiface 本体，也不在本地保存设备状态之外的数据。

- **不引入 BLE 反馈闭环**：设备只回报属性状态，不回报真实位置/速度；Linear 是开环估算。
- **协议载体**：Intiface 用户配置给内置 `ossm` 协议增加 websocket 通信名 `TF-BHPRO`，因此设备显示为 **Kinky Makers OSSM**，一个 feature 同时有 `Oscillate` 与 `HwPositionWithDuration` 输出。
- **最新值优先**：桥接不重放历史命令队列，只把当前最需要的模式/档位写到硬件；采样和节奏策略是例外，它们需要一小段历史（窗口/暂停记录）。

## 分层与依赖

```text
游戏 / Buttplug 客户端
  │ ws://127.0.0.1:12345 （Buttplug JSON，同一时间一个客户端）
  ▼
Intiface Central Engine
  │ ws://127.0.0.1:54817 （Device WebSocket Server）
  ▼
buttplug/tf_bhpro_bridge.py      入口 / 稳定公共 facade
  ├─ tf_bhpro_intiface.py         WS 握手、ping、OSSM 文本解码（唯一 import websockets）
  ├─ tf_bhpro_engine.py           Bridge：调度、latest-wins、状态机 tick（唯一编排层）
  │    ├─ tf_bhpro_core.py        纯算法 + SharedState（无 I/O）
  │    ├─ tf_bhpro_hal.py         BLE 帧、GATT 锁、重连、硬件状态（唯一 import bleak）
  │    └─ tf_bhpro_intiface.py
  └─ tf_bhpro_settings.py         环境变量/JSON → 共享 Settings（不导入 I/O 驱动）
```

依赖方向为 facade → engine / 各层；HAL 不反向导入 engine、core 或 intiface，core 不导入 asyncio / json / os / 任何通信库。因此算法可以在不启动事件循环、不连蓝牙的情况下测试，也可以单独替换 HAL/适配器。

| 模块 | 负责 | 不负责 |
| --- | --- | --- |
| `buttplug/tf_bhpro_settings.py` | 读取外部 JSON 地址、环境变量，保存唯一的可变 `SETTINGS` / `Settings` | BLE、WebSocket、策略 |
| `buttplug/tf_bhpro_core.py` | `SharedState`；`analyze_window`、`mode_from_amplitude`、`rhythm_mode`、档位/速度换算；Linear 位置记忆、节奏投票、慢速边沿状态与脉冲计数 | 帧、网络、睡眠、写设备 |
| `buttplug/tf_bhpro_hal.py` | `TFBHPROHardware`：BLE 扫描/直连、通知、断线重连；`frame()`；`apply_output()` 串行化 MODE/LEVEL/RUN；`write_toy()` 原始帧 | 命令语义、Linear 估算、Intiface 协议 |
| `buttplug/tf_bhpro_intiface.py` | `IntifaceDeviceLink`：54817 连接、init JSON、文本/二进制消息、ping→pong、`decode_frame()` 解析 OSSM 命令 | BLE、状态机、速度策略 |
| `buttplug/tf_bhpro_engine.py` | `Bridge`：`writer_loop`、`processor_loop`、`idle_watchdog`、`process_commands`；把三路最新来源、模式、脉冲和 HAL 输出连起来 | 直接调用蓝牙、直接发 WebSocket、定义纯算法 |
| `buttplug/tf_bhpro_bridge.py` | 可执行入口；重导出公共 API；动态转发 v3 环境参数名到 `SETTINGS`；转发测试替身到 HAL | 新业务逻辑 |

## 一次 Linear / Oscillate 命令经过哪里

1. `IntifaceDeviceLink.run_ws()` 收到 Device WebSocket Server 的文本或二进制包；`ping` 在适配器内回 `pong`。其余内容交给 `on_commands`，不在这里决定如何驱动玩具。
2. `Bridge.process_commands()` 按行调用 `decode_frame()`：`set:speed:N` 更新 `osc_speed/last_osc_time`；`stream:pos:dur` 调用 `SharedState.on_linear_stream(now, pos, dur)`。任何 Linear 帧都会置位 `_pending`，即使它只是一个保持命令或第一条基准——由此确保从 Oscillate 切到 Linear 时会停止旧输出。
3. `writer_loop()` 被 `_pending` 唤醒，清事件，读取 `state.desired()`，经 `Bridge.apply_speed()` 算目标档位，再调用 HAL 的 `apply_output(mode, level)`。若期间又有新命令，只处理最新值；短间隔命令会被合并（coalesce），不排队。
4. HAL 在唯一的 `_gatt_lock` 里决定写 STOP 还是 MODE（必要时）/LEVEL，每次写后等待 `FRAME_GAP`，并在写成功后才更新 `state.running/mode/level`。
5. `processor_loop()` 每 `TICK_S`（默认 0.15 s）淘汰窗口外样本，检查 Linear 保持/慢速脉冲是否到期；在移动状态下用 `analyze_window()` 估频、EMA 平滑、选模式并更新 `linear_speed`，变化时置位 `_pending`。
6. `idle_watchdog()` 每 0.25 s 清除长时间没有新命令的直接速度来源，置位 `_pending`，由 writer 发 STOP。Linear 的等待上限会延长到 `max(IDLE_TIMEOUT, 最后命令 duration + 0.5s)`。

`SharedState` 是 v3 就存在的缓存，保留 `running/mode/level/linear_speed/osc_speed/...` 字段；HAL 只更新前三个，core 只做纯状态变化，engine 决定何时唤醒 writer。BLE 通知目前只打印 `[notify] ...`，不参与决策。

## 稳定 API 与 v3 兼容

旧脚本的入口与导入方式不变：

```python
from tf_bhpro_bridge import Bridge, SharedState, frame, decode_frame, analyze_window
import tf_bhpro_bridge as bridge
bridge.FRAME_GAP = 0.01      # 写入各层共用的 SETTINGS
assert bridge.ADDRESS == bridge.SETTINGS.ADDRESS
```

- `tf_bhpro_bridge.py` 仍可用 `py -3 -u buttplug/tf_bhpro_bridge.py` 直接运行，`start_bridge.bat`、Intiface 用户配置与 WebSocket name 无需改动。
- 环境变量/配置参数名（`WS_URL`、`ADDRESS`、`FRAME_GAP`、`WINDOW_S`、`EDGE_PULSE_S` 等）现在都是 `Settings` 字段。对 facade 的读取/赋值经模块代理落到同一个 `SETTINGS` 对象，不再有散落在脚本顶部、各模块各读一份的常量。环境变量只在模块导入时读一次；运行时改属性生效，改 `os.environ` 不会自动重载。
- `__all__` 保留旧的公共函数/常量并包含设置字段，`from tf_bhpro_bridge import *` 仍能看到测试/工具常用名。
- 为了旧离线测试，`bridge.BleakClient` / `BleakScanner` / `BleakError` 转发到 HAL；`bridge.asyncio` 的赋值同时作用于 HAL、engine 和 Intiface 适配器，`bridge.time` 指向 engine 使用的 time 模块。新代码应优先依赖构造参数（`TFBHPROHardware(settings, state, on_ready=...)`、`IntifaceDeviceLink(settings, on_commands=...)`），而不是依赖这些模块级测试钩子。
- `Bridge.client`、`ws`、`seq`、`_pending`、`_gatt_lock` 等属性保留，用于旧测试/诊断；其中 GATT 锁与硬件状态真正归 HAL 所有。

## 并发与顺序不变量

1. **所有 GATT 写都串行**：`write_toy()`、`apply_output()` 与连接初始化的 STOP 都持有同一个 `_gatt_lock`；写后的 `FRAME_GAP` 睡眠也在锁内，避免初始化 STOP 插队或两条命令背靠背写入。
2. **MODE 后补写 LEVEL**：真机写 MODE 会把档位重置到物理 3 档；HAL 在每次 MODE 写成功后把缓存 `level` 清零，因此同一原子操作内必然再写 LEVEL 目标值。停止只在缓存 `running=True` 时写 RUN=2；LEVEL=0 不是停止命令。
3. **失败不伪造成功状态**：写帧抛错时，该帧对应的缓存更新/`running=True` 不执行；writer 捕获错误并限频打印，等已缓存的最新值在重连后重放。
4. **latest-wins 与脉冲代次**：`_pending` 只是“去重看当前 desired”的唤醒事件；`_pulse_gen` 防止慢速边沿已被新边沿覆盖时，旧的写入返回误设脉冲截止时间。脉冲截止时间只在 MODE/LEVEL 实际写成功（含其帧间隔）后设置。
5. **纯 core 可重入测试**：算法函数只接收传入的状态/时间/可选显式参数；没有后台任务，不会自行写帧。

## 测试与修改指引

离线回归（均在仓库根目录、无需玩具或 Intiface）：

```powershell
py -3 buttplug/tests/test_bridge_logic.py
py -3 buttplug/tests/test_mode_strategy.py
py -3 buttplug/tests/test_reconnect_logic.py
py -3 buttplug/tests/test_async_safety.py
py -3 buttplug/tests/test_slow_linear_edge.py
py -3 buttplug/tests/test_architecture.py
```

- 前五套分别覆盖帧/辅助函数、Linear 节奏与模式投票、BLE 断线重连、来源切换及 GATT 串行化、慢速 Linear 边沿脉冲的真实异步写帧。
- `test_architecture.py` 用 AST 检查导入边界，用无硬件 Fake 验证 facade 的公共名/共享 Settings/时钟转发，以及 HAL 的 STOP→MODE→LEVEL 状态机与 Intiface 适配器的 ping/解码转发。
- 2026-12-21 拆分后另经 `buttplug/tf_bhpro_bridge.py` 新入口做了真机冒烟：Intiface v4 能列出 `Kinky Makers OSSM` 及 feature 0 的 `Oscillate` / `HwPositionWithDuration`；`Oscillate` 40→0 发出 MODE 1 / LEVEL 6 → STOP，慢速 Linear 发出 MODE 1 / LEVEL 15 脉冲并经 FFB8 状态通知确认后 STOP。此次冒烟只验证运行接入，不改动上面的算法行为。
- 新增 BLE 细节放 `tf_bhpro_hal.py`；新增 OSSM 文本命令或握手解析放 `tf_bhpro_intiface.py`；纯映射/阈值/状态机放 `tf_bhpro_core.py`；需要编排任务或跨层事件时改 `tf_bhpro_engine.py`。不要在新模块里复制一套常量；统一从 `SETTINGS` 读取。
- 改完至少运行上述六套测试与 `py -3 -m py_compile buttplug/tf_bhpro_*.py`。需要改公开 import 路径或环境变量名时，保留 `tf_bhpro_bridge.py` 的兼容层并更新本文件及 README 第 9 节。
