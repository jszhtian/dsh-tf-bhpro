# TF-BHPRO ↔ Intiface Central 桥接安装指南

本目录是 TF-BHPRO（网易春风黑洞 Pro）的 Buttplug / Intiface 桥接插件（仓库的 `buttplug/` 目录）：
通过 Intiface Central 的 **Device Websocket Server**，让 Intiface 把设备识别为内置的 `ossm` 协议设备
（显示名 **Kinky Makers OSSM**，设备索引 0），再由桥接转成 TF-BHPRO 的 BLE 帧控制真机。

对外暴露的两个输出：

- **Oscillate**（0–100）：直接速度，映射到玩具的 1–15 档（`round(speed * 15 / 100)`，下限 1 档）。
- **HwPositionWithDuration**（位置 0–100 + 时长毫秒；v3 客户端的 `LinearCmd` 会被 Buttplug 转成它）：
  短时长行程按 2–4 秒滑动窗口估算运动频率 → 映射到 1–15 档，并根据节奏 / 振幅自动选择设备模式 1–4；
  长时长移动（默认 ≥3 秒，例如 Intiface Toggle Oscillation 的 3000ms 方波）则在每个位置变化（上升沿、下降沿各一次）触发一次 MODE 1 单次脉冲，驱动序列完成后保持 0.45 秒再自动 STOP，从首帧 MODE 写入到停止约 1.15–1.3 秒（开环，不是定位）。

数据流：

```
游戏 / Buttplug 客户端 ──ws://127.0.0.1:12345──▶ Intiface Central (Engine)
Intiface Central ──Device Websocket Server ws://127.0.0.1:54817──▶ tf_bhpro_bridge.py（入口 / facade）
tf_bhpro_engine.py + tf_bhpro_core.py + tf_bhpro_hal.py ──BLE GATT 服务 0000ffac / 写 FFB7──▶ TF-BHPRO
```

## 一、目录内容

| 文件 | 说明 |
| --- | --- |
| `tf_bhpro_bridge.py` | 可执行入口 / 兼容 facade（保持旧的 import、可调参数名和 `start_bridge.bat` 不改） |
| `tf_bhpro_engine.py` | 编排层 `Bridge`：writer、Linear tick、空闲看门狗、最新值优先调度 |
| `tf_bhpro_core.py` | 纯算法与 `SharedState`（频率/振幅、节奏投票、慢速边沿脉冲），无 I/O |
| `tf_bhpro_hal.py` | BLE HAL：原生帧、GATT 写锁、MODE/LEVEL/RUN 顺序、扫描与自动重连 |
| `tf_bhpro_intiface.py` | Intiface Device WebSocket 适配：握手、ping/pong、OSSM 命令解码 |
| `tf_bhpro_settings.py` | 外部 JSON 地址 / 环境变量，汇总为各层共享的 `Settings` |
| `start_bridge.bat` | Windows 启动脚本（自动找 `py -3` 或 `python`，退出时保留窗口） |
| `bridge-config.json` | 本机外部配置：玩具 BLE 地址（从 `bridge-config.example.json` 复制后填写）；已在 `.gitignore` 中，不随仓库提交 |
| `bridge-config.example.json` | 外部配置示例：地址默认留空，此时桥接按名称扫描设备 |
| `requirements.txt` | Python 依赖：`bleak`、`websockets` |
| `buttplug-user-device-config-v5.json` | Intiface 用户配置：只给内置 `ossm` 协议加一条 WebSocket 通信名 `TF-BHPRO` |
| `INSTALL.md` | 本安装指南 |

更完整的 Linear → 档位 / 模式转换设计与实测记录见仓库的 `docs/linear-mode-strategy.md`；分层、公共 API 与并发不变量见 `docs/architecture.md`。启动命令、用户配置、`bridge-config.json` 与 `start_bridge.bat` 均未变化；保留上面列出的全部 `.py` 文件在同一目录即可。

## 二、前提条件

- Windows 10 / 11，蓝牙已打开并支持 BLE。
- TF-BHPRO 已开机、靠近电脑、没有被手机 App 的蓝牙连接占用。设备空闲会自动休眠/关机；休眠后需重新开机。
- Python 3.10 及以上（本机实测 Python 3.13）。命令行里 `py -3 --version` 能输出版本号即可；安装 Python 时建议勾选 “Add python.exe to PATH”。
- Intiface Central 3.2.2 及以上（本机为 3.2.2+46）。官网下载：<https://intiface.com/central/> 。本机安装路径：`%APPDATA%\IntifaceCentral\intiface_central.exe`。
- 不需要管理员权限，也不需要修改 Intiface 安装目录或程序本体；只写它的“用户配置”。

## 三、首次安装

### 1. 安装 Python 依赖

在仓库的 `buttplug` 目录打开 cmd 或 PowerShell：

```powershell
cd /d path\to\dsh-tf-bhpro\buttplug
py -3 -m pip install -r requirements.txt
```

下载慢可加清华镜像：`py -3 -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt`。
依赖实测版本：bleak 3.1.0、websockets 17.4。

### 2. 写入 Intiface 用户设备配置

1. **完全退出 Intiface Central**（包括右下角托盘图标 → Quit；或在任务管理器结束 `intiface_central.exe`）。
2. 先备份已有的用户配置（如果存在）：
   `%APPDATA%\com.nonpolynomial\intiface_central\config\buttplug-user-device-config-v5.json`
   把它改名为 `buttplug-user-device-config-v5.json.bak`。
3. 把本目录的 `buttplug-user-device-config-v5.json` 复制到上述 `config` 目录。
   文件内容只做一件事：给内置 `ossm` 协议增加 `websocket` 通信名 `TF-BHPRO`，用来匹配桥接（不改内置设备定义，也不依赖自定义 device 条目）：

   ```json
   {
     "version": { "major": 5, "minor": 57 },
     "user_configs": {
       "protocols": {
         "ossm": {
           "communication": [{ "websocket": { "name": "TF-BHPRO" } }],
           "configurations": []
         }
       },
       "devices": []
     }
   }
   ```

   > 如果原文件里还有其它自定义设备，不要直接覆盖：先备份，再把 `protocols.ossm.communication` 合并进去。
4. 启动 Intiface Central。

### 3. 打开 Intiface 的两个开关

Intiface Central 左侧导航 **App Modes**（Engine running 时开关是灰的，先点 Stop Engine 停引擎）：

- **Server Settings** → `Start Server when Intiface Central Launches`：打开（建议，省得每次手动 Start）。
- **Advanced/Experimental Settings** → `Device Websocket Server`：打开（关键，桥接要连它）。
- 端口保持默认：Buttplug Server `12345`，Device Websocket Server `54817`。
- 然后点 **Start Engine**（或重启 Intiface Central）。

### 4. 启动桥接

先确保玩具已开机，然后：

- 双击 `start_bridge.bat`（推荐，窗口保持打开可看日志）；或
- 在 `buttplug` 目录运行：`py -3 -u tf_bhpro_bridge.py`。

正常时桥接窗口依次出现：

```
[ws] connecting ws://127.0.0.1:54817
[ws] init sent: {"identifier": "TF-BHPRO", "address": "TF-BHPRO", "version": 1}
```

Intiface Central 的 **Log** 页面（或 `%APPDATA%\com.nonpolynomial\intiface_central\logs\` 下最新日志）会出现：

```
Found protocol "ossm" ...
User device config found for UserDeviceIdentifier { protocol: "ossm", identifier: Some("TF-BHPRO"), ... }
Device Added: 0 - Kinky Makers OSSM
```

**Devices** 页面出现 `Kinky Makers OSSM` 卡片即成功。启动顺序不严格：先开桥接、后开 Intiface 也可以，桥接会自动重试。**玩具没开机时桥接不会退出**：会按 1→2→4→8→10 秒退避循环直连 / 扫描（窗口打印 `[toy] connect failed: ...; retrying in Ns`），开机后自动连上；只有 BLE 已连上后才会写帧。

> 桥接启动第一行会打印 `[config] <路径>\bridge-config.json -> address=...`，可用来确认读到的地址。BLE 地址来自同目录的 `bridge-config.json`，详见第五节。

### 5. 验证

- 用游戏或任意 Buttplug 客户端连 `ws://127.0.0.1:12345`，在设备列表选 `Kinky Makers OSSM`，发送 Oscillate 或 Linear / HwPositionWithDuration 命令（也可在设备页点 Toggle Oscillation 验证长 duration 的边沿脉冲）。
- 桥接窗口应出现 `[cmd] ossm set:speed=...`（Oscillate）或 `[piston] ... -> speed=...` / `[toy] sn=... frame=...`（Linear / BLE 写帧），同时设备有动作。
- 停止命令后约 1.5 秒无新命令，桥接会写 `RUN=2` 停下（idle 保护）。

## 四、日常使用流程

1. 玩具开机（设备空闲会自动休眠，休眠后重新开机）。
2. 启动 Intiface Central（已开启 Start Server on Startup 时会自动起引擎），确认显示 Engine running。
3. 启动 `start_bridge.bat`，确认出现 `[ws] init sent ...`，Intiface Devices 里出现 `Kinky Makers OSSM`。
4. 打开游戏 / 客户端连接 `ws://127.0.0.1:12345`，选择设备 `Kinky Makers OSSM`，输出类型选 Oscillate 或 Linear（活塞）。
5. 结束时关掉桥接窗口即可。

> Intiface 的 Buttplug Server（12345）同一时间只接受一个客户端；游戏连着时其它客户端连不上是正常的。桥接走的是另一个端口 54817。

## 五、设备地址配置与其它选项

### 设备地址：`bridge-config.json`（不在 Python 里写死）

BLE 地址从脚本同目录的 `bridge-config.json` 读取：

```json
{
  "address": "AA:BB:CC:DD:EE:FF"
}
```

- 换玩具或地址变化：直接改这个 JSON（UTF-8，带 BOM 也兼容），然后重启桥接。
- `address` 留空或删掉该键：不直连，改为按名字扫描（TF-BHPRO / TFBHPRO / BHPRO / TF-BH / 春风 / CHUNFENG 等，8 秒）。
- 优先级：环境变量 `TF_BHPRO_ADDRESS` > `bridge-config.json` 的 `address` > 扫描。
- 配置文件路径可用环境变量 `TF_BHPRO_CONFIG` 指向别处（例如 `D:\my\bridge-config.json`）。
- 首次使用：把 `bridge-config.example.json` 复制为 `bridge-config.json`，再填入设备地址（可用仓库根目录的 `scripts/scan.py` 扫描）；不填写则直接按名称扫描。

### 环境变量（可选）

在 cmd 里 `set 名称=值` 后再启动，或在 PowerShell 里 `$env:名称="值"` 后再运行；也可以把 `set 名称=值` 加进 `start_bridge.bat`。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `TF_BHPRO_WS_URL` | `ws://127.0.0.1:54817` | Intiface Device Websocket Server 地址 |
| `TF_BHPRO_IDENTIFIER` | `TF-BHPRO` | 桥接 hello 里的 identifier，必须与用户配置里的 websocket name 一致 |
| `TF_BHPRO_ADDRESS` | 读 `bridge-config.json` | 覆盖配置文件里的玩具 BLE 地址（含 `:` 时先直连）；不设置时用配置文件；为空则扫描 8 秒按名称（TF-BHPRO / BHPRO / 春风 / CHUNFENG 等）匹配 |
| `TF_BHPRO_CONFIG` | 脚本同目录 `bridge-config.json` | 外部配置文件路径 |
| `TF_BHPRO_MODE` | `1` | 固定模式 1–4（仅在关闭自动模式时生效） |
| `TF_BHPRO_AUTO_MODE` | `1` | `1` = 由 Linear 数据自动选模式 1–4；`0` = 固定用 `TF_BHPRO_MODE` |
| `TF_BHPRO_FREQ_MIN` | `1.0` | 频率下限 Hz（→ LEVEL 1） |
| `TF_BHPRO_FREQ_MAX` | `2.5` | 频率上限 Hz（→ LEVEL 15） |
| `TF_BHPRO_WINDOW` | `3.0` | Linear 采样窗口秒数（限制在 2–4） |
| `TF_BHPRO_TICK` | `0.15` | 处理周期秒数 |
| `TF_BHPRO_AMP_MIN` | `0.15` | 最小振幅（0–1），低于则视为无运动 |
| `TF_BHPRO_DEADBAND` | `0.005` | 位置差小于此值视为“保持原地” |
| `TF_BHPRO_HOLD_GRACE` | `0.5` | 原地保持后继续沿用上次速度的宽限秒数，之后停 |
| `TF_BHPRO_VEL_FRESH` | `1.2` | 速度通道只看最近多少秒的样本 |
| `TF_BHPRO_IDLE_TIMEOUT` | `1.5` | 无新命令多少秒后自动停（`0` 关闭；Linear 会延长到 max(本值, 该命令时长+0.5)） |
| `TF_BHPRO_FRAME_GAP` | `0.35` | 相邻两次 BLE 写帧的最小间隔秒数（决定最快响应） |
| `TF_BHPRO_PAUSE_MIN` | `0.35` | 能计入节奏投票的最短暂停秒数 |
| `TF_BHPRO_PAUSE_MAX` | `3.0` | 能计入节奏投票的最长暂停秒数（更长的不计票） |
| `TF_BHPRO_MODE_DWELL` | `2.0` | 两次自动切换模式之间的最短间隔秒数 |
| `TF_BHPRO_MODE_VOTES` | `2` | 节奏投票所需的最少暂停记录条数 |
| `TF_BHPRO_RHYTHM_STALE` | `12` | 多久没有新暂停后节奏记忆衰减回振幅分档 |
| `TF_BHPRO_EDGE_MIN_DUR` | 等于 `TF_BHPRO_WINDOW`（默认 `3.0`） | duration ≥ 此秒数的 Linear 移动走边沿单次脉冲；`0` 关闭该分支、全部回频率逻辑 |
| `TF_BHPRO_EDGE_PULSE` | `0.45` | writer 完成 MODE / LEVEL 驱动序列后额外保持的秒数，到期 STOP；从首帧 MODE 到 STOP 约 1.15–1.3s（含 0.35s 写间隔和 tick） |

### Linear 转换与模式策略（摘要）

- 采样窗口（默认 3 秒）内估算频率：方向翻转通道 `(转向点数-1)/2/span`，速度通道 `|Δp|/(2·振幅·时长)`，取最大值，再按 0.5 系数 EMA 平滑。
- 频率线性映射到 LEVEL 1–15（`FREQ_MIN`–`FREQ_MAX` Hz）；振幅低于 `AMP_MIN` 时停。
- 记住 Linear 最后要求的位置：新命令停在原位（差值 ≤ `DEADBAND`）视为 HOLD，`HOLD_GRACE` 后停；有新位置命令则恢复。
- 自动模式优先“节奏投票”：Linear 命令间 0.35–3 秒的静默（且之前至少 2 次方向翻转）算一次暂停；最近 4 条里 3 / 7 / 10 个循环的暂停对应 MODE 2 / 3 / 4，至少 2 票且过半；12 秒无新暂停后记忆衰减。
- 没有节奏证据时按振幅分档：≥0.78 → MODE 1，≥0.50 → MODE 2，≥0.29 → MODE 3，其余 → MODE 4。候选模式需连续 3 个 tick 且满足 2 秒间隔才切换。
- 设备能力：Mode 1 连续；Mode 2 / 3 / 4 分别每动 3 / 7 / 10 个周期暂停一次。
- 注意：刚进入新节奏时暂停票数还没攒够，会先按振幅给一个默认模式，之后才稳定到正确模式（正常瞬态）。
- **慢速 / 长时长 Linear（边沿单次脉冲）**：duration ≥ `EDGE_MIN_DUR` 且位置相对上次变化时，不再估算频率：上、下沿各触发一次短脉冲，强制 MODE 1，LEVEL = round(|Δ位置|×15)（全幅 15 档、移动 60% → 9 档）。writer 完成 MODE / LEVEL 驱动序列后保持 `EDGE_PULSE` 秒再 STOP（软件开环，不定位；从首帧到停止约 1.15–1.3 秒）；新边沿覆盖旧脉冲、同位置 hold 提前结束脉冲。桥接空闲时首条非 0 慢速目标（如 Toggle 的 100）立即按上升沿触发；首条为 0 才只记基准。日志：`[edge] slow Linear move ... pulse`、`[edge] pulse complete ... -> stop`。

## 六、常见问题

**1. 桥接一直打印 `[toy] connect failed: ...` / 找不到设备**
先确认玩具已开机、靠近电脑，并断开手机 App 的蓝牙连接。桥接不会退出，会按 1→2→4→8→10 秒退避反复尝试，开机后自动连上。若地址变了：改同目录 `bridge-config.json` 的 `address`（或临时设 `TF_BHPRO_ADDRESS` 环境变量），也可以把 `address` 留空让桥接按名称扫描。

**2. Intiface 里没有出现 `Kinky Makers OSSM`**
依次检查：Device Websocket Server 开关是否打开且引擎已重启；用户配置文件是否放在 `%APPDATA%\com.nonpolynomial\intiface_central\config\buttplug-user-device-config-v5.json` 且 JSON 合法；桥接窗口是否出现 `[ws] init sent ...`；Intiface 日志里是否有 `Found protocol "ossm"` 和 `User device config found`；是否只运行了一个桥接实例。

**3. Intiface 报 `Device TF-BHPRO already connected, ignoring new device event` 或设备记录消失**
已知现象：外部客户端（例如测试探针）断开后，Intiface 可能重建 Buttplug 子服务器并丢掉 WebSocket 设备记录，而桥接的连接还挂着。处理：结束桥接（关窗口或结束 `python.exe` 的 `tf_bhpro_bridge.py` 进程）→ 退出并重新启动 Intiface Central → 等引擎就绪 → 再启动桥接。

**4. 游戏能发现设备，但游玩时没反应**
看桥接窗口：若完全没有 `[cmd] ossm set:speed=` 或 `[piston]` 日志，说明游戏发的不是 Oscillate / Linear 命令。例如只发 `VibrateCmd`：OSSM 载体没有 Vibrate 特征，Buttplug 会拒绝（UnhandledCommand）。把游戏名和桥接日志发我，再评估换其它内置载体。

**5. 速度变化有延迟**
BLE 写帧有 `TF_BHPRO_FRAME_GAP=0.35s` 的最小间隔，桥接已做“最新值优先（latest-wins）”不会积压队列。Oscillate 是直接速度、响应最快；Linear 需要 2–4 秒窗口估算频率，刚起步时会看到档位逐渐爬升，属正常。

**6. 设备动了一下就停**
idle 保护：1.5 秒（`TF_BHPRO_IDLE_TIMEOUT`）无新命令会写 STOP；Linear 长时长命令会自动延长到“时长 + 0.5 秒”。发新命令即恢复。要关闭保护设 `TF_BHPRO_IDLE_TIMEOUT=0`。

**7. 不要同时开两个桥接**
两个实例会同时抢 BLE 和 WebSocket。任务管理器里确认只有一条 `tf_bhpro_bridge.py` 的 python 进程。

**8. 玩具中途休眠/断连**
桥接会通过 bleak 的断连回调 + 连接状态轮询发现掉线，打印 `[toy] link lost; reconnecting...`，复位 BLE 侧读写状态后自动重连（同样 1→2→4→8→10 秒退避）。桥接保持与 Intiface 的 WebSocket 连接，设备不会从列表消失；玩具重新开机并重连成功后，下一条命令会自动恢复控制，无需重启桥接或 Intiface。只有 Intiface 自己因为 Buttplug 客户端断开重建了服务器时，才按第 3 条重启桥接与 Intiface。

## 七、卸载 / 恢复

1. 关闭桥接窗口。
2. Intiface Central → App Modes → 关闭 `Device Websocket Server`。
3. 删除或用 `.bak` 备份还原 `%APPDATA%\com.nonpolynomial\intiface_central\config\buttplug-user-device-config-v5.json`。
4. 可选：`py -3 -m pip uninstall bleak websockets`。

## 八、本机已验证环境（供对照）

- Windows，Python 3.13，bleak 3.1.0，websockets 17.4，Intiface Central 3.2.2+46。
- 已用 v4 客户端（Oscillate / HwPositionWithDuration）与 v3 游戏客户端（LinearCmd）端到端验证，真机响应正常。
- 2026-12-21 追加真机验证长时长 Linear：100→0→100→0、每条 Duration=3000ms、每 3 秒一条；空闲后第一条 100 即按上升沿触发，四个边沿各触发一次 MODE 1 + LEVEL 15 + 自动 STOP，设备状态通知确认（sn=2..13）。
- 实测日志：Intiface `Device Added: 0 - Kinky Makers OSSM`；桥接 `[toy] sn=... frame=...` 写出 MODE / LEVEL / RUN 帧。
