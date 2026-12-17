# ets2BetterNavVoice

面向《欧洲卡车模拟 2》（ETS2）VR 及平屏玩家的 **无 UI、低开销、高德地图风格“啰嗦”中文实时语音导航**。

解决游戏原生导航语音报得太晚来不及变道的问题，不启动任何 Electron / 浏览器 / 地图渲染界面，全程仅显示一个轻量级终端仪表盘。

## 核心特性

- **零侵入上游架构**：只读拉取 [Rares-Muntean/TruckNav-Sim](https://github.com/Rares-Muntean/TruckNav-Sim) 到 `vendor/TruckNav-Sim/`，通过 `bridge/tsconfig.json` 直接导入上游纯计算 TS 算路模块，不打 patch、随时可一键同步上游更新。
- **单终端窗口 + 防孤儿进程**：Python 总控通过 Windows `CREATE_NO_WINDOW` 隐藏拉起 `TruckNavTelemetry.exe` 与无头 TS 算路桥，并绑定 Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)，无论按 `Q`、`Ctrl+C` 还是直接点 `X` 关闭窗口都不会残留后台进程。
- **高德风“啰嗦”中文播报**：
  - **车速自适应三级提前播报**：高速（≥70 km/h 或下高速）1000m 预告（含提前变道建议）→ 400m 二次提醒 → 120m 执行；普通道路 400m → 150m → 40m。
  - **环岛提前播报**：提前预告进入环岛及具体第几个出口。
  - **连续路口串联播报**：相邻路口间距 `< 250m` 自动合并播报（如“前方 300 米左转，左转后 150 米立即右转”）。
  - **行车状态碎嘴提醒**：长直道提示、限速骤降提醒、超速冷却提醒、低油量提醒、疲劳提醒、偏航重算与出发/到达播报，支持在 TUI 中一键切换“简洁 / 标准 / 详细”。
- **可插拔 TTS 引擎（热切换并自动保存 `config.json`）**：
  1. `sapi`：Windows 系统 SAPI5/OneCore（离线零延迟保底）
  2. `edge`：微软 Edge-TTS 自然中文语音
  3. `http`：OpenAI `/v1/audio/speech` 兼容接口（可对接本地 `sherpa-onnx`、`GPT-SoVITS`、`Kokoro` 等）
  4. `voice_pack`：自定义本地 `.wav`/`.ogg` 切片语音包（缺失词条自动回退到 TTS）

## 快速上手（Windows）

1. **首次安装 / 一键更新**：双击 `setup_update.bat`
   - 自动创建独立 `.venv` 并安装 Python 依赖
   - 自动拉取只读上游 `vendor/TruckNav-Sim/`（无 Git 自动回退 ZIP 下载）
   - 自动探测系统 Node.js（兼容 nvm）并本地安装 `tsx`；若无 Node 自动下载便携版 Bun 到 `.runtime/bun/`
   - 仅下载纯路网与城市/公司/货场离线数据到 `data/ets2/`（跳过数百 MB 地图渲染瓦片）
   - 自动检测 Steam 欧卡 2 目录并一键部署 `scs-telemetry.dll`
2. **启动语音导航**：双击 `start.bat`
3. 启动《欧洲卡车模拟 2》并接单即可自动规划路线并开始实时播报。

## TUI 快捷键

| 按键 | 功能 |
| :---: | :--- |
| `E` | 热切换 TTS 引擎 (`sapi` / `edge` / `http` / `voice_pack`) |
| `V` | 切换啰嗦等级 (`简洁` / `标准` / `详细`) |
| `+` / `-` | 调节播报音量 |
| `]` / `[` | 调节播报语速 |
| `M` | 静音 / 取消静音 |
| `T` | 触发测试播报 |
| `R` | 手动重算当前路线 |
| `Q` | 安全退出并清理所有后台子进程 |
