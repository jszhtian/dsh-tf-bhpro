# dsh-tf-bhpro

<p align="center"><img src="docs/qrcode.png" width="360" alt="QR code"></p>

A [DSH](https://github.com/deepseek-ai) (Cordis) plugin that controls a **TF-BHPRO** Bluetooth LE
device directly from the computer — no phone app, no cloud.

- **Panel** in the DSH sidebar: presets, mode/speed control, live status
- **Keyword router**: chat messages drive the device directly, so a small local model
  does not have to be good at tool calling
- **Editable keywords** in the panel: add a word by typing `/新词`
- **Optional model tool** (`exposeTool: true`) for models that do tool calling well

> 18+ only. This plugin controls an adult device; it contains no media and no
> explicit content, only Bluetooth control code.

---


## 快速安装（从 GitHub）

前提：本机有 Python 3.9+，并且装过一次 `bleak`：

```powershell
pip install bleak
```

然后在 DSH 里让 Agent 执行（一条命令，直接从 GitHub 装）：

```
plugin_manager install_bundle github:RadeyesDrosophilaProMax/dsh-tf-bhpro
```

**不需要填设备地址**：插件第一次动设备时会自动扫描附近设备，按名字
（TF-BHPRO / BHPRO / 春风…）找到它并把地址缓存到 `scripts/toy-device.json`。

想手动指定地址也可以：编辑装好后的 `cordis.patch.yml`，把 `address` 填成
`python scripts/scan.py` 扫描到的值，然后重新安装。

想用 git 开发：

```powershell
git clone https://github.com/RadeyesDrosophilaProMax/dsh-tf-bhpro.git
plugin_manager install_bundle <仓库所在路径>
```

## 1. Requirements

| Item | Notes |
|---|---|
| DSH with Cordis plugin support | any recent build |
| Windows 10/11 | the bundled Python script uses `bleak` (cross-platform, macOS/Linux should work too) |
| Python 3.9+ | `pip install bleak` |
| Bluetooth LE | built-in or USB dongle |

Pair the device with the computer once, and keep the phone app disconnected while
the plugin is driving it.

## 2. Find the device address

```bash
python scripts/scan.py
```

Look for a device named like `TF-BHPRO` and copy its address (`AA:BB:CC:DD:EE:FF`).

## 3. Install

1. Put this folder anywhere, e.g. `D:\plugins\dsh-tf-bhpro`.
2. Edit `cordis.patch.yml`:

```yaml
- insert:
    - id: toy-control
      name: dsh-tf-bhpro
      config:
        pythonPath: python            # or a full path to python.exe
        scriptPath: ""                # empty = bundled scripts/bt_toyctl.py
        address: "AA:BB:CC:DD:EE:FF"  # <- your device
        exposeTool: false
```

3. Install the bundle in DSH (plugin manager → install from folder, or
   `plugin_manager install_bundle <path>`).
4. The sidebar shows **外接躯体**; open it and press 启动.

## 4. Keywords

The router matches substrings in **your own messages** and drives the device,
independently of the model. Defaults:

| Group | Behaviour | Default words |
|---|---|---|
| `nearFinish` | speed up | XXXXX |
| `stop` | stop | 结束 / XXXX / XXXX |
| `faster` | + speed | 快一点 / 快点 / 加速 / 用力 / 使劲 / 再快 … |
| `slower` | − speed | 慢一点 / 慢点 / 减速 / 轻一点 / 轻柔 … |
| `status` | query only | 状态 / 什么状态 / XXX / 在动吗 … |
| `modeSwitch` | random other mode | 换个动作 / XXXX |
| `start` | start (random mode, slow gear) | XXXX / 动一下 / 继续动 / 别停 … |

Rules: one action per message, first match wins, in the order above. Every hit is
appended to `toy-calls.log` next to the script (`router: …`).

### Editing keywords

Open the **外接躯体** panel: the top section lists all seven groups. Words are
separated by `/`; append `/新词` to add one, then press 保存 for that group.
Changes take effect immediately and persist in `toy-keywords.json`.

## 5. Panel controls

- **Presets** — name + mode + speed, click to apply
- **Start / Stop / speed slider**
- **State** — plugin remembers the last applied mode/level in `toy-state.json`

## 6. Model integration (optional)

Set `exposeTool: true` to also register a `toy_control` tool for the model
(`start` / `stop` / `set` / `faster` / `slower` / `status`). Small models often
narrate instead of calling tools, which is exactly why the keyword router exists;
the two paths can be used together.

## 7. Protocol

See [docs/PROTOCOL.zh-CN.md](docs/PROTOCOL.zh-CN.md): service `0000ffac`,
write `0000ffb7`, notify `0000ffb8`, 7-byte frames with properties `0x1D`
(run/stop), `0x1E` (mode 1–4), `0x1F` (speed 0–15).

## 8. Troubleshooting

| Symptom | Fix |
|---|---|
| nothing happens | check `toy-calls.log`; if empty, BLE never connected |
| keywords ignored | log has no `router:` line → the word is not in the group |
| device stops immediately | phone app still connected |
| `ModuleNotFoundError: bleak` | `pip install bleak` |
| `TOY_ADDRESS is not set` | fill `address` in `cordis.patch.yml` |

## 9. Buttplug / Intiface bridge (optional)

`buttplug/` 目录提供一个**可选**的 Buttplug / Intiface 桥接插件：通过 Intiface Central 的 **Device Websocket Server**，让 Buttplug 客户端和游戏把 TF-BHPRO 识别为内置的 `ossm` 协议设备（通常显示为 **Kinky Makers OSSM**），再由桥接把命令转换成 TF-BHPRO 的 BLE 帧。桥接独立于 DSH 面板运行；不需要修改 Intiface 的安装目录或程序本体，只使用它的用户配置和 WebSocket 设备服务。

### 9.1 提供的能力

```text
游戏 / Buttplug 客户端
  │  ws://127.0.0.1:12345  (Buttplug JSON 协议，同一时间只接受一个客户端)
  ▼
Intiface Central (Buttplug Engine)
  │  ws://127.0.0.1:54817  (Device Websocket Server，双向二进制转发)
  ▼
buttplug/tf_bhpro_bridge.py（engine + HAL 等模块）──BLE GATT 0000ffac / 写 FFB7──▶ TF-BHPRO
```

| 对外输出 | 值域 | 桥接行为 |
| --- | --- | --- |
| `Oscillate` | 0–100 | 直接速度：映射到设备 1–15 档（`round(speed * 15 / 100)`，非零时下限 1 档）；速度 0 发送 STOP |
| `HwPositionWithDuration` | 位置 0–100，时长毫秒 | 行程模拟：短时长移动按运动频率选 1–15 档；长时长（≥ 窗口）的 target 变化按上/下沿各触发一次 MODE 1 短脉冲；v3 客户端的 `LinearCmd` 会由 Buttplug 转成该输出 |

- 设备类型是内置 `ossm` 单特征设备，同时声明 **Oscillate** 和 **HwPositionWithDuration (Linear)** 两种输出。
- 桥接采用“最新值优先（latest-wins）”，不积压命令队列；相邻两次 BLE 写帧至少间隔 `TF_BHPRO_FRAME_GAP=0.35s`。Oscillate 是直接速度，响应最快；Linear 需要采样窗口估算频率，刚起步时档位逐步爬升属于正常现象。
- 桥接同时监听 BLE 掉线与 Intiface WebSocket 连接，并按退避策略自动重连；同一时间请只运行一个桥接实例。

### 9.2 Linear 转换与自动模式

- **频率 → 档位（短于阈值的移动）**：默认用 3.0 秒窗口（`TF_BHPRO_WINDOW`，限制在 2–4 秒）估算往返频率，经 α=0.5 的 EMA 平滑后，把 `TF_BHPRO_FREQ_MIN`–`TF_BHPRO_FREQ_MAX`（默认 1.0–2.5 Hz）线性映射到设备的 LEVEL 1–15。
- **慢速移动 / 长时长边沿（Intiface Toggle Oscillation 的 3 秒方波）**：单条命令 duration ≥ `TF_BHPRO_EDGE_MIN_DUR`（默认等于采样窗口 3.0 秒）且位置相对上次命令有变化时，不再凑频率样本，而是上升沿、下降沿**各触发一次 MODE 1 单次脉冲**：LEVEL = `round(|Δ位置| × 15)`（全幅 15 档），writer 执行完 MODE / LEVEL 驱动序列及帧间隔后保持 `TF_BHPRO_EDGE_PULSE=0.45s` 再 STOP（首次 MODE 写入到 STOP 约 1.15–1.3s，LEVEL 写入后约 0.8–0.95s）；同位置 hold 可提前结束脉冲，新边沿覆盖旧脉冲。桥接空闲后的第一条慢速目标若非 0（例如 Toggle 的 100），按从初始目标 0 上升处理，立即触发第一次脉冲；若首条为 0 则只记基准，下一次上升触发。这是开环短脉冲，不是位置定位；日志以 `[edge]` 开头。
- **记住最后位置**：Linear 新命令落在上一位置附近（差值不超过 `TF_BHPRO_DEADBAND=0.005`）视为原地保持，等待 `TF_BHPRO_HOLD_GRACE=0.5s` 后停止；收到新的移动命令后自动恢复。
- **自动模式（默认开启）**优先做节奏投票：Linear 命令之间 0.35–3 秒的静默算一次暂停（此前至少要有 2 次方向翻转）；最近 4 条暂停记录中，对应 3 / 7 / 10 个循环的模式分别投给 MODE 2 / 3 / 4，至少 2 票且不少于最近记录的一半才采用。12 秒没有新暂停后，节奏记忆衰减回振幅分档。
- **振幅回退分档**（没有节奏证据时）：振幅 ≥0.78 → MODE 1，≥0.50 → MODE 2，≥0.29 → MODE 3，其余 → MODE 4。候选模式要连续 3 个 tick 成立、且距上次切换至少 2 秒（`TF_BHPRO_MODE_DWELL`）。
- **设备模式特性**：MODE 1 连续运行；MODE 2 / 3 / 4 分别每动 3 / 7 / 10 个周期暂停一次（约 0.5–1 秒）。刚进入新节奏时票数还没攒够，可能先按振幅给出临时模式，再稳定到目标模式。
- **空闲保护**：默认最后一条命令后 1.5 秒无新命令即发送 STOP（`TF_BHPRO_IDLE_TIMEOUT`；Linear 还会延长到 `max(1.5, 该命令时长 + 0.5s)`），设为 `0` 可关闭。

完整设计与端到端测试记录见 [docs/linear-mode-strategy.md](docs/linear-mode-strategy.md)；模块边界、公共 API 与并发不变量见 [docs/architecture.md](docs/architecture.md)。

### 9.3 首次安装与启动（Windows）

前提：Windows 10/11 蓝牙支持 BLE；Python 3.10+；[Intiface Central](https://intiface.com/central/) 3.2.2+（开发时用 3.2.2+46）；TF-BHPRO 已开机、靠近电脑且未被手机蓝牙占用。

1. **安装 Python 依赖**（在仓库根目录）：

   ```powershell
   py -3 -m pip install -r buttplug/requirements.txt
   ```

   依赖为 `bleak` 与 `websockets`（开发时实测 bleak 3.1.0、websockets 17.4）。

2. **准备本机 BLE 地址配置**：

   ```powershell
   Copy-Item buttplug/bridge-config.example.json buttplug/bridge-config.json
   ```

   编辑 `buttplug/bridge-config.json`，填入设备地址（`AA:BB:CC:DD:EE:FF` 为占位示例）：

   ```json
   {
     "address": "AA:BB:CC:DD:EE:FF"
   }
   ```

   `address` 留空则按设备名扫描（TF-BHPRO / BHPRO / 春风 / CHUNFENG 等）。优先级：环境变量 `TF_BHPRO_ADDRESS` > `bridge-config.json` > 扫描。`bridge-config.json` 已被 `.gitignore` 忽略，也不在 npm 文件白名单内，**不要提交真实地址**。

3. **写入 Intiface 用户配置**：完全退出 Intiface Central（包括托盘图标），备份 `%APPDATA%\com.nonpolynomial\intiface_central\config\buttplug-user-device-config-v5.json`（如果存在），再把本仓库的 [buttplug/buttplug-user-device-config-v5.json](buttplug/buttplug-user-device-config-v5.json) 复制到该位置。这个文件只给内置 `ossm` 协议增加名为 `TF-BHPRO` 的 websocket communication。**如果原配置还有其他自定义设备或配置，不要直接覆盖**：先备份，仅合并 `user_configs.protocols.ossm.communication` 中的 `{ "websocket": { "name": "TF-BHPRO" } }`，保留其余内容。

4. **开启 Intiface 的设备 WebSocket 服务**：在 Intiface Central 左侧 **App Modes**（引擎运行中先 Stop Engine 才能改）→ **Advanced/Experimental Settings** → 打开 `Device Websocket Server`；可按需打开 **Server Settings** → `Start Server when Intiface Central Launches`。端口保持默认：Buttplug Server `12345`，Device Websocket Server `54817`。然后启动引擎（Start Engine 或重启 Intiface Central）。

5. **启动桥接**：确保玩具已开机，然后双击 `buttplug/start_bridge.bat`，或在仓库根目录运行：

   ```powershell
   py -3 -u buttplug/tf_bhpro_bridge.py
   ```

   正常时桥接窗口会出现 `[config] ... -> address=...`、`[ws] connecting ws://127.0.0.1:54817`、`[ws] init sent: {"identifier": "TF-BHPRO", "address": "TF-BHPRO", "version": 1}`。Intiface 的 **Devices** 页面出现 **Kinky Makers OSSM** 卡片，日志包含 `Found protocol "ossm"`、`User device config found`、`Device Added: 0 - Kinky Makers OSSM` 即成功。

6. **日常使用**：玩具开机 → 启动 Intiface Central 并让引擎运行 → 启动 `start_bridge.bat` → 让游戏或 Buttplug 客户端连接 `ws://127.0.0.1:12345`，选择 **Kinky Makers OSSM**，输出类型选 `Oscillate` 或 `Linear`（活塞）。启动顺序不严格，桥接会自动重试；玩具没开机时桥接不会退出，而是按退避间隔重试扫描/直连。

更详细的图文步骤、配置字段与卸载方法见 [buttplug/INSTALL.md](buttplug/INSTALL.md)。

### 9.4 目录内容与常用配置

| 文件 | 说明 |
| --- | --- |
| [buttplug/tf_bhpro_bridge.py](buttplug/tf_bhpro_bridge.py) | 可执行入口 / 兼容 facade；旧 import 路径与可调参数名不变，业务逻辑已按职责拆分 |
| [buttplug/tf_bhpro_engine.py](buttplug/tf_bhpro_engine.py) | 编排层 `Bridge`：writer、Linear tick、空闲看门狗、最新值优先调度 |
| [buttplug/tf_bhpro_core.py](buttplug/tf_bhpro_core.py) | 纯算法与 `SharedState`：频率/振幅、节奏投票、慢速边沿脉冲；无 I/O |
| [buttplug/tf_bhpro_hal.py](buttplug/tf_bhpro_hal.py) | BLE HAL：原生帧、GATT 写锁、MODE/LEVEL/RUN 顺序、扫描与重连（唯一 import bleak） |
| [buttplug/tf_bhpro_intiface.py](buttplug/tf_bhpro_intiface.py) | Intiface Device WebSocket 适配：init、ping/pong、OSSM 命令解码 |
| [buttplug/tf_bhpro_settings.py](buttplug/tf_bhpro_settings.py) | 外部 JSON 地址 / 环境变量 → 各层共享的 `Settings` |
| [buttplug/start_bridge.bat](buttplug/start_bridge.bat) | Windows 启动器，自动选择 `py -3` 或 `python` |
| [buttplug/bridge-config.example.json](buttplug/bridge-config.example.json) | 外部 BLE 地址配置示例；复制为 `bridge-config.json` 后填写 |
| [buttplug/buttplug-user-device-config-v5.json](buttplug/buttplug-user-device-config-v5.json) | Intiface 用户配置：为内置 `ossm` 添加名为 `TF-BHPRO` 的 websocket 通信 |
| [buttplug/requirements.txt](buttplug/requirements.txt) | Python 依赖（`bleak`、`websockets`） |
| [buttplug/tests/](buttplug/tests/) | 桥接逻辑、模式策略、重连、并发安全、慢速边沿与架构边界回归测试（不需要真实设备） |
| [buttplug/INSTALL.md](buttplug/INSTALL.md) | 完整安装、FAQ、环境变量表与卸载指南 |

常用环境变量（可选，完整列表见安装指南）：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TF_BHPRO_WS_URL` | `ws://127.0.0.1:54817` | Intiface Device Websocket Server 地址 |
| `TF_BHPRO_IDENTIFIER` | `TF-BHPRO` | 桥接 hello 中的 identifier，必须与用户配置的 websocket name 一致 |
| `TF_BHPRO_ADDRESS` | 读取 `bridge-config.json` | 覆盖配置文件中的 BLE 地址；留空则按名称扫描 |
| `TF_BHPRO_CONFIG` | 脚本同目录 `bridge-config.json` | 指定另一个本地配置文件路径 |
| `TF_BHPRO_AUTO_MODE` | `1` | `1` 根据 Linear 数据自动选 MODE 1–4；`0` 固定用 `TF_BHPRO_MODE` |
| `TF_BHPRO_MODE` | `1` | 关闭自动模式时使用的固定模式（1–4） |
| `TF_BHPRO_WINDOW` | `3.0` | Linear 采样窗口秒数（限制在 2–4） |
| `TF_BHPRO_FREQ_MIN` / `TF_BHPRO_FREQ_MAX` | `1.0` / `2.5` | 映射到 LEVEL 1 / LEVEL 15 的频率（Hz） |
| `TF_BHPRO_IDLE_TIMEOUT` | `1.5` | 无新命令多少秒后自动 STOP；`0` 关闭空闲保护 |
| `TF_BHPRO_FRAME_GAP` | `0.35` | 相邻两次 BLE 写帧的最小间隔（秒） |
| `TF_BHPRO_EDGE_MIN_DUR` | `3.0`（等于 `TF_BHPRO_WINDOW`） | Linear 单条 duration ≥ 此值走边沿单次脉冲；`0` 关闭该分支、回到频率逻辑 |
| `TF_BHPRO_EDGE_PULSE` | `0.45` | writer 完成 MODE / LEVEL 驱动序列后额外保持的秒数，到期 STOP |

### 9.5 离线回归测试

在仓库根目录运行（不需要连接玩具或 Intiface）：

```powershell
py -3 buttplug/tests/test_bridge_logic.py
py -3 buttplug/tests/test_mode_strategy.py
py -3 buttplug/tests/test_reconnect_logic.py
py -3 buttplug/tests/test_async_safety.py
py -3 buttplug/tests/test_slow_linear_edge.py
py -3 buttplug/tests/test_architecture.py
```

六套测试分别覆盖帧编解码与速度/模式辅助函数、Linear 节奏与模式投票策略、BLE 断线重连、来源切换和 GATT 写串行化、慢速 Linear 的边沿单次脉冲写帧，以及模块导入边界、facade 公共契约与独立 HAL 状态机。慢速边沿脉冲另于 2026-12-21 在真机用 100→0→100→0（Duration=3000ms、每 3 秒一条）验证，下降沿、上升沿、下降沿各写出一组 MODE 1 / LEVEL 15 → STOP，并由设备通知确认。开发环境：Windows、Python 3.13、bleak 3.1.0、websockets 17.4、Intiface Central 3.2.2+46；开发时已用真机端到端验证 v4 的 Oscillate / HwPositionWithDuration 命令与 v3 的 `LinearCmd`。拆分后六套测试全部通过；另经新的模块入口做真机冒烟验证，v4 列出 `Kinky Makers OSSM`，`Oscillate` 40→0 与慢速 `HwPositionWithDuration` 命令收到 `Ok`，并观察到 MODE 1 / LEVEL 15 脉冲、STOP 及 FFB8 状态通知。

### 9.6 常见问题

- **找不到或连不上设备**：确认玩具已开机、手机 App 已断开蓝牙。桥接会打印 `[toy] connect failed: ...; retrying in Ns` 并按 1→2→4→8→10 秒退避，不会退出；开机后自动连上。地址变化时改 `bridge-config.json`，或把地址留空按名称扫描。
- **Intiface 里没有 `Kinky Makers OSSM`**：确认 `Device Websocket Server` 已开启且引擎已重启、用户配置位于上述路径且 JSON 合法、桥接日志有 `[ws] init sent`、Intiface 日志有 `Found protocol "ossm"`；同时确认只运行了一个桥接实例。
- **游戏能找到设备但游玩无响应**：先看桥接日志是否有 `[cmd] ossm set:speed=...` 或 `[piston]`。当前 OSSM 载体只声明 `Oscillate` 和 `HwPositionWithDuration`，没有 `Vibrate` 特征；客户端如果只发 `VibrateCmd` 会被 Buttplug 以 `UnhandledCommand` 拒绝，需要在客户端/游戏里改选 Oscillate 或 Linear（活塞）输出。另外 Buttplug Server 的 `12345` 端口同一时间只接受一个客户端，游戏连着时其他客户端连不上是正常的。
- **设备动一下就停**：这是默认 1.5 秒空闲保护；发送新命令即可恢复，长时长的 Linear 命令会自动延长等待。可调大 `TF_BHPRO_IDLE_TIMEOUT`，设为 `0` 关闭。
- **Intiface 里点 Toggle Oscillation / 3 秒方波没有反应**：滑条要把位置真正改变；桥接日志应有 `[edge] slow Linear move ... pulse` → `[toy] ... 1e 01` / `1f 0f` → `[edge] pulse complete ... stop` / `1d 02`。桥接空闲时首条非 0 慢速目标（如 Toggle 发出的 100）会立即按上升沿触发；首条为 0 时只记基准。每次短脉冲从首帧 MODE 写入到 STOP 约 1.15–1.3 秒（含 0.35 秒写帧间隔），可用 `TF_BHPRO_EDGE_PULSE` 调保持时间。若日志都没出现，确认运行的是本次修复后的桥接（上述六套离线测试应通过）。
- **速度变化有延迟**：Linear 依赖 2–4 秒窗口估算频率，起步时档位逐步爬升属正常；BLE 写帧有 0.35 秒最小间隔。Oscillate 为直接速度，响应更快。
- **Intiface 提示 `Device TF-BHPRO already connected, ignoring new device event` 或设备记录消失**：先关闭桥接，再退出并重启 Intiface Central，等引擎就绪后重新启动桥接。不要同时运行两个桥接。

## License

MIT — see [LICENSE](LICENSE).
