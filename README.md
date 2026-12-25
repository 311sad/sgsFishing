# sgsFishing — 三国杀「阿超钓鱼」MuMu 专版自动化控制台

基于 **MuMu Nx / MuMu 12 原生共享内存接口（`external_renderer_ipc.dll`）** 与 **OpenCV 视觉识别 + 在线自学习控制算法** 实现的轻量级自动化钓鱼工具。免配置自动发现运行中的 MuMu 模拟器，默认纯命令行交互，不弹窗、不抢鼠标键盘、支持模拟器最小化后台挂机。

> 本项目仅用于计算机视觉（OpenCV）、控制算法与模拟器 IPC 通信的学习与研究，严禁用于商业盈利或违规用途，详见文末[免责声明](#免责声明)。

---

## 快速上手（免装 Python，下载即用）

### 方式一：使用 GitHub Releases 成品压缩包（推荐普通玩家）
1. 前往本仓库右侧 **Releases** 下载最新版 `sgsFishing-v0.1.5-win64.zip` 并解压到任意文件夹；
2. 打开 **MuMu 模拟器 12 / MuMu Nx**（任意 16:9 横屏，如 `1280×720`、`1600×900`、`1920×1080`），启动《三国杀移动版》并进入**「阿超钓鱼」鱼塘界面**（能看到「抛竿」按钮）；
3. 双击解压目录中的 **`sgsFishing.exe`** —— 程序会**自动匹配正在运行的 MuMu 模拟器**并建立后台连接（无需手动改路径；若未先开模拟器会自动等待，多开时会弹出实例编号供选择）；
4. 在命令行窗口中按 **`Space`（空格键）** 开始自动钓鱼，再按 **`Space`** 暂停，按 **`M`** 打开设置/切换实例菜单，按 **`Q` / `Esc`** 安全退出。

> **权限提示**：如果你以「管理员身份」启动了 MuMu 模拟器，请同样右键 `sgsFishing.exe` 选择「以管理员身份运行」，否则 Windows 会阻止后台连接。

### 方式二：从源码运行（适合开发者）
需要 Windows 10/11（64 位）与 Python 3.10+：

```bat
git clone https://github.com/311sad/sgsFishing.git
cd sgsFishing
run.bat
```

首次双击 `run.bat` 会自动创建 `.venv` 虚拟环境、安装依赖并启动（也可先运行 `run.bat --check` 做环境自检）。

---

## 已完成功能清单

### 1. MuMu 4 级自动发现与原生后台直采（`src/mumu.py`）
- **免配置自动发现**：按「**正在运行的 MuMu 进程** → **Windows 注册表** → **盘符常见目录** → **手动输入/拖入目录**」四级顺序自动定位 MuMu Nx / MuMu 12 根目录，兼容 Android 12 / Android 15，无需编辑配置文件。
- **等待启动与多开选择**：未提前打开模拟器时自动等待打开后匹配连接；单开自动选中运行中实例（即使不是 `#0`），多开自动列出所有运行中实例供选。
- **显存直采 + 后台 IPC 触控**：直接调用 `external_renderer_ipc.dll` 读取渲染显存（单帧 ~1~2ms，无 H.264 压缩色偏），通过原生 IPC 注入点击与滑动，不抢占宿主机鼠标键盘，模拟器可最小化挂机。
- **任意 16:9 分辨率自适应**：高分屏自动归一化到 `800×450` 做视觉识别，触控坐标线性映射回物理渲染分辨率，并启用 Windows 1ms 高精度定时器。

### 2. 全流程自动化钓鱼闭环（`src/runner.py`、`src/vision/`）
- **抛竿与补抛校验**：自动识别待机「抛竿」按钮与结算「再来一竿」，切场就绪后上滑抛竿，未触发时自动补抛。
- **红心提竿精准预测与闭环校准（`src/vision/hook.py`）**：
  - 采用中央核心 + 两侧金翼双通道定位指针，抗红心遮挡；
  - `HookTracker` 以 2ms 级步进预测指针穿过红心的时刻并提前下发触控；
  - 结合提竿末段停稳落点进行跨竿延迟闭环自校准（自动持久化到 `adaptive_state.yaml`）。
- **在线自学习张力控线（`src/vision/tension.py`）**：
  - 滑动窗口实时回归单次点击增益 `g`、自然衰减 `d` 与指令延迟 `L`，结合在途点击预算与开局 `fast_ramp` 快速拉升张力；
  - `AdaptiveCeiling` 支持跨竿自动微调控线上限并在偶发断线时回退降档锁定安全上限，默认封顶 `0.93`。
- **摆竿对抗与满爆发冲刺**：
  - 自动检测左右摆竿黄标与方向并执行对应滑动；
  - 满爆发能量条带防抖确认，与点收线严格互斥，并识别爆发演出期张力条定格状态，消除动画期间多余空上滑。
- **多阶段大鱼无缝续接 & 三层抗干扰 8 键 QTE 斩杀（`src/vision/qte.py`）**：
  - 自动识别「终结一击」8 键（上下左右 + 风火雷电）序列并连点；
  - 结合霍夫圆检测、灰度 NMS 与 Sobel 梯度轮廓三层兜底，抵抗暗背景与特效光环干扰。
- **结算统计与缺饵自动换饵（`src/vision/result.py`）**：
  - 自动识别上鱼、断线、脱钩及未知结算，实时输出战绩统计与效率估算；
  - 检测到鱼饵耗尽弹窗后自动点击列表首个可用鱼饵的「使用」按钮并续钓。

### 3. 极简命令行控制台与内置设置菜单（`main.py`、`src/hotkey.py`）
- **热键主导 + 菜单可调**：启动自动连接，按 `Space` 直接开钓/暂停；按 `M` 随时打开命令行设置菜单调整最大竿数、最高张力上限、自动换饵、全局热键、切换多开实例、重置自学习参数并一键保存到 `config.yaml`。
- **聚焦防误触**：默认仅在控制台窗口聚焦时响应空格启停，切去聊天打字不误触（可在 `M` 菜单中随时切换全局空格热键）。
- **默认无多余弹窗**：不弹出 OpenCV 调试画窗，异常退出前自动停顿提示不闪退；开发者排障时仍可通过 `--debug` 参数临时启用实时叠框画窗与抓拍。

---

## 控制台操作与命令行参数

### 运行时快捷键（默认控制台聚焦生效）

| 按键 | 功能 |
|---|---|
| `Space`（空格） | 开始 / 暂停自动钓鱼（暂停时保持 MuMu 连接，无需重连） |
| `M` | 打开设置与模拟器切换菜单（调竿数、张力上限、换饵、切换多开、保存配置） |
| `Q` / `Esc` / `Ctrl+C` | 安全退出并打印本轮战绩汇总 |

### 可选命令行启动参数（`sgsFishing.exe` 与 `run.bat` 通用）
```bat
sgsFishing.exe                   :: 默认启动：自动匹配 MuMu，按空格开始
sgsFishing.exe --autostart       :: 连接 MuMu 后直接开钓
sgsFishing.exe --max-casts 50    :: 钓满 50 竿后自动暂停
sgsFishing.exe --global-hotkey   :: 开启全局热键（切窗也可按空格启停）
sgsFishing.exe --check           :: 仅做模板与 MuMu 自动发现自检
sgsFishing.exe --debug           :: 开发者排障模式（启用 OpenCV 叠框画窗与 F9/F10）
```

---

## 常用配置项说明（`config.yaml`）

大多数情况下**不需要手动创建或编辑配置文件**，直接按 `M` 键在菜单里修改并保存即可自动生成 `config.yaml`；也可以复制 `config.example.yaml` 为 `config.yaml` 手动微调：

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `mumu.install_dir` | `auto` | `auto` 自动发现运行中进程/注册表/常见目录；也可填写固定目录路径 |
| `mumu.instance_index` | `0` | 多开首选实例编号（单开自动匹配，多开自动弹窗列表选择） |
| `mumu.cap_fps` | `30` | 显存采集帧率，机器性能富裕可调至 `60` |
| `fishing.tension_ceiling` | `0.93` | 控线上限封顶；若电脑掉帧偶发断线，可降至 `0.90~0.92` |
| `fishing.auto_tune` | `true` | 开启跨竿红心提竿校准与断线降档保底（学习参数存入 `adaptive_state.yaml`） |
| `fishing.hook_offset_ms` | `0` | 红心提竿手动微调（毫秒）：偏早填负值，偏晚填正值 |
| `fishing.auto_switch_bait` | `true` | 当前鱼饵用尽时自动切换列表首个可用鱼饵 |
| `hotkey.global_mode` | `false` | 设为 `true` 后切出控制台也能用空格启停 |

---

## 自行打包与离线测试

```bat
:: 运行离线单元测试（不依赖模拟器）
.venv\Scripts\python.exe -m pytest -v

:: 构建 Windows 免安装压缩包（输出至 release/sgsFishing-<ver>-win64.zip）
.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.venv\Scripts\python.exe build_release.py
```

---

## 目录结构

```text
sgsFishing/
├── main.py                 # 交互式命令行控制台与主循环
├── run.bat                 # 源码一键启动脚本（首次运行自动建 .venv）
├── build_release.py        # PyInstaller --onedir 成品压缩包构建脚本
├── config.example.yaml     # 配置参考模板（默认 auto 自动发现）
├── requirements.txt        # 运行依赖清单
├── requirements-build.txt  # 打包构建依赖清单
├── assets/                 # 17 张游戏界面视觉识别模板
├── src/
│   ├── config.py           # 配置读写、打包路径分离与自学习持久化
│   ├── mumu.py             # MuMu 4 级自动发现、IPC 显存直采与触控映射
│   ├── runner.py           # 钓鱼全流程状态机
│   ├── hotkey.py           # 聚焦防误触 / 全局快捷键轮询
│   ├── debug_view.py       # 开发者排障用 OpenCV 画窗（仅 --debug 启用）
│   └── vision/             # 提竿、张力、QTE、结算与后台分析线程
├── tests/
│   └── test_core.py        # 离线单元测试
└── docs/
    └── CHANGELOG.md        # 版本迭代记录
```

---

## 开源协议与致谢

- 本项目基于 **[MIT License](LICENSE)** 开源。
- `assets/` 中的实机视觉模板与部分核心视觉/控制算法参考自以下 MIT 开源项目，谨此致谢：
  - [`nongwoluanlai/SGSFishing`](https://github.com/nongwoluanlai/SGSFishing)（MIT License）
  - [`yanghao328427-arch/sgs-pro-fisher`](https://github.com/yanghao328427-arch/sgs-pro-fisher)（MIT License）

---

## 免责声明

1. 本项目仅供学习与研究计算机视觉（OpenCV）、自适应控制算法及模拟器 IPC 通信机制，**严禁用于任何商业盈利、倒卖或破坏游戏公平性的用途**。
2. 本项目仅通过外部图像识别与模拟触控交互，不读取/修改游戏内存或网络协议，但任何自动化脚本均可能违反游戏用户协议，使用本项目所产生的一切账号与财产风险均由使用者自行承担，作者不承担任何连带责任。
3. 本仓库不包含任何模拟器官方二进制文件；`assets/` 中的少量游戏界面局部截图仅用于视觉算法匹配示例，相关游戏素材著作权归原著作权方所有。如涉及侵权，请通过 GitHub Issue 联系，作者核实后将第一时间删除相关内容。
