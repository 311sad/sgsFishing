# sgsFishing — 三国杀「阿超钓鱼」MuMu Nx 自动化控制台

基于 **MuMu Nx / MuMu 12 原生共享内存接口（`external_renderer_ipc.dll`）** 与 **OpenCV 视觉识别 + 在线自学习控制算法** 实现的轻量级自动化钓鱼工具。默认以纯命令行运行，不弹窗、不抢鼠标键盘、支持模拟器最小化后台运行。

> 本项目仅用于计算机视觉（OpenCV）、控制算法与模拟器 IPC 通信的学习与研究，严禁用于商业盈利或违规用途，详见文末[免责声明](#免责声明)。

---

## 已完成功能清单

### 1. MuMu Nx / MuMu 12 原生后台直采与触控（`src/mumu.py`）
- **显存直采**：直接调用本机 MuMu 安装目录内的 `external_renderer_ipc.dll`（自动兼容 Android 12 / Android 15 的 `nx_main/sdk` 与 `nx_device/*/shell/sdk` 路径），单帧采集耗时约 1~2ms，无 H.264 压缩色偏。
- **后台 IPC 触控**：通过原生 `nemu_input_event_*` 注入点击与滑动，不抢占宿主机鼠标键盘，模拟器可最小化或在后台窗口挂机。
- **任意 16:9 分辨率自适应**：自动将高分屏（如 `1280×720`、`1600×900`、`1920×1080`）归一化到 `800×450` 进行视觉分析，触控坐标自动线性映射回物理渲染分辨率。
- **Windows 1ms 高精度定时器**：提升提竿预约延迟精度。

### 2. 全流程自动化钓鱼闭环（`src/runner.py`、`src/vision/`）
- **抛竿与补抛校验**：自动识别待机「抛竿」按钮与结算「再来一竿」，切场就绪后上滑抛竿，未触发时自动补抛。
- **红心提竿精准预测与闭环校准（`src/vision/hook.py`）**：
  - 采用中央核心 + 两侧金翼双通道定位指针，抗红心遮挡；
  - `HookTracker` 以 2ms 级步进预测指针穿过红心的时刻并提前下发触控；
  - 结合提竿末段停稳落点进行跨竿延迟闭环自校准（自动持久化到 `adaptive_state.yaml`）。
- **在线自学习张力控线（`src/vision/tension.py`）**：
  - 滑动窗口实时回归单次点击增益 `g`、自然衰减 `d` 与指令延迟 `L`，结合在途点击预算与开局 `fast_ramp` 快速拉升张力；
  - `AdaptiveCeiling` 支持按鱼情自动微调控线上限并在偶发断线时回退降档锁定安全上限，默认封顶 `0.93`（实机验证连续多竿高效不断线）。
- **摆竿对抗与满爆发冲刺**：
  - 自动检测左右摆竿黄标与方向并执行对应滑动；
  - 满爆发能量条增加防抖确认（避免刚摸边抢滑导致游戏吞指令），与点收线严格互斥，并识别爆发演出期张力条定格状态，消除动画期间的重复空上滑。
- **多阶段大鱼无缝续接 & 三层抗干扰 8 键 QTE 斩杀（`src/vision/qte.py`）**：
  - 支持「终结一击」8 键（上下左右 + 风火雷电）识别与连点；
  - 结合霍夫圆检测、灰度 NMS 与 Sobel 梯度轮廓三层兜底，抵抗暗背景与特效光环干扰。
- **结算统计与缺饵自动换饵（`src/vision/result.py`）**：
  - 自动识别上鱼、断线、脱钩及未知结算，实时输出战绩统计与效率估算；
  - 检测到鱼饵耗尽弹窗后自动点击列表首个可用鱼饵的「使用」按钮并续钓。

### 3. 极简命令行交互与按需调试（`main.py`、`src/hotkey.py`、`src/debug_view.py`）
- **极简低依赖**：核心运行仅依赖 `opencv-python`、`numpy`、`PyYAML` 三个包。
- **默认无调试画窗**：直接运行即纯命令行控制；仅在排查问题时才按需通过 `--debug` 或快捷键 `F9` 弹出 OpenCV 实时叠框画窗（含张力红线爆发点与绿线控线上限）或按 `F10` 抓拍原图 + 诊断图。
- **聚焦防误触热键**：默认仅在控制台窗口聚焦时响应空格启停，防止切去聊天打字时按空格误触（可配置开启全局热键）。
- **环境自检与离线单测（`tests/test_core.py`）**：内置 `--check` 校验 17 张模板完整性、MuMu DLL 与运行实例；提供不依赖模拟器的完整离线 `pytest` 单元测试套件。

---

## 环境要求

- **操作系统**：Windows 10 / 11（64 位）
- **Python**：3.10 及以上（建议 3.11 / 3.12）
- **模拟器**：网易 MuMu 模拟器 12 / MuMu Nx（Android 12 / Android 15 均可）
- **游戏分辨率**：任意 **16:9 横屏**（推荐 `1280×720`、`1600×900` 或 `1920×1080`）

---

## 快速上手（使用方式）

### 第 1 步：下载代码并安装依赖
打开 PowerShell 或 CMD，进入项目目录后创建虚拟环境并安装依赖（仅首次需要）：

```bat
git clone https://github.com/311sad/sgsFishing.git
cd sgsFishing

python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

### 第 2 步：配置 MuMu 安装路径
复制模板文件为 `config.yaml`：

```bat
copy config.example.yaml config.yaml
```

用记事本打开 `config.yaml`，将 `mumu.install_dir` 修改为你本机的 MuMu 安装根目录（如果本身就在 `C:\Program Files\Netease\MuMu`，也可以跳过复制直接运行）：

```yaml
mumu:
  install_dir: 'D:\Program Files\Netease\MuMu'  # 改为你的实际安装路径
  instance_index: 0                             # 单开填 0；多开先跑 --check 查看编号
```

### 第 3 步：环境自检（推荐首次运行）
无需进入游戏，先验证模板与 MuMu SDK 路径是否正确：

```bat
run.bat --check
```

看到 `[OK] 视觉模板完整` 和 `[OK] MuMu IPC DLL: ...` 即表示环境就绪。

### 第 4 步：开始自动钓鱼
1. 启动 MuMu 模拟器（确保为 16:9 横屏），打开《三国杀移动版》并进入**「阿超钓鱼」鱼塘界面**（能看到「抛竿」按钮）；
2. 双击项目根目录下的 **`run.bat`**（或在终端运行 `run.bat`），此时为**纯命令行模式，不弹调试窗**；
3. 在弹出的黑色控制台窗口中按下 **`Space`（空格键）** 开始自动钓鱼，再按一次 **`Space`** 随时暂停；
4. 挂机期间可将模拟器最小化或切到后台，按 **`Esc`**、**`Q`** 或 **`Ctrl+C`** 安全退出。

---

## 命令行参数与快捷键

### 常用启动参数
```bat
run.bat                   :: 默认纯命令行启动（无调试窗口），按空格开始
run.bat --autostart       :: 连接 MuMu 后无需按空格直接开始钓鱼
run.bat --max-casts 50    :: 钓满 50 竿后自动暂停
run.bat --global-hotkey   :: 开启全局热键（切到其他窗口也能按空格启停）
run.bat --debug           :: 可选：启动时打开 OpenCV 实时调试画窗（排障用）
run.bat --check           :: 仅做环境与 MuMu 实例自检
```

### 快捷键（默认控制台聚焦时生效）

| 按键 | 功能 |
|---|---|
| `Space`（空格） | 开始 / 暂停自动钓鱼（暂停时保持 MuMu 连接，无需重连） |
| `Esc` / `Q` / `Ctrl+C` | 安全停止并释放 MuMu IPC 连接 |
| `F9` 或 `D` | 按需开关 OpenCV 实时调试画窗（平时可不用） |
| `F10` 或 `S` | 抓拍当前模拟器原图 + 叠框诊断图到 `debug_shots/` |

---

## 常用配置项说明（`config.yaml`）

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `mumu.install_dir` | `C:\Program Files\Netease\MuMu` | 本机 MuMu 安装根目录 |
| `mumu.instance_index` | `0` | 多开实例编号（`run.bat --check` 可查） |
| `mumu.cap_fps` | `30` | 显存采集帧率，机器性能富裕可调至 `60` |
| `fishing.tension_ceiling` | `0.93` | 控线上限封顶；若电脑掉帧导致偶发断线，可降至 `0.90~0.92` |
| `fishing.auto_tune` | `true` | 开启跨竿红心提竿校准与断线降档保底（学习参数存入 `adaptive_state.yaml`） |
| `fishing.hook_offset_ms` | `0` | 红心提竿手动微调（毫秒）：偏早填负值，偏晚填正值 |
| `fishing.auto_switch_bait` | `true` | 当前鱼饵用尽时自动切换列表首个可用鱼饵 |
| `hotkey.global_mode` | `false` | 设为 `true` 后切出控制台也能用空格启停 |
| `debug.show_window` | `false` | 默认不打开调试画窗，设为 `true` 才随启动弹出 |

---

## 目录结构

```text
sgsFishing/
├── main.py                 # 极简 CLI 入口与主循环
├── run.bat                 # Windows 一键启动脚本
├── config.example.yaml     # 配置模板（复制到 config.yaml 自定义）
├── requirements.txt        # Python 依赖清单
├── assets/                 # 17 张游戏界面视觉识别模板
├── src/
│   ├── config.py           # 配置加载与自学习状态原子持久化
│   ├── mumu.py             # MuMu Nx/12 IPC 显存直采与触控映射
│   ├── runner.py           # 钓鱼全流程状态机
│   ├── hotkey.py           # 聚焦防误触 / 全局快捷键轮询
│   ├── debug_view.py       # 可选 OpenCV 调试画窗与抓拍（默认关闭）
│   └── vision/             # 提竿、张力、QTE、结算与后台分析线程
├── tests/
│   └── test_core.py        # 离线单元测试
└── docs/
    └── CHANGELOG.md        # 版本迭代记录
```

---

## 离线单元测试

```bat
.venv\Scripts\python.exe -m pytest -v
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
