# Changelog

## 2026-12-25 — v0.1.5 MuMu 自动发现 + 交互式命令行 + Windows 成品打包

### 新增
- **MuMu 4 级自动发现链路 (`src/mumu.py`)**：
  - 默认 `mumu.install_dir: 'auto'`，按「正在运行的 MuMu 进程（Win32 Toolhelp32 + `QueryFullProcessImageNameW`）→ Windows 卸载注册表 → 固定盘常见安装目录 → 手动输入/拖入路径」顺序自动定位 MuMu Nx / MuMu 12 安装根目录；
  - 向上回溯时优先命中同时包含 `external_renderer_ipc.dll` 与 `MuMuManager.exe` 的根目录，并支持多开实例检测与管理员权限差异提示。
- **用户友好交互式命令行控制台 (`main.py`, `src/hotkey.py`, `src/config.py`)**：
  - 未启动 MuMu 时自动轮询等待，用户打开模拟器后即时匹配连接；多开时列出运行中实例编号供选；
  - 新增 `[M]` 设置与模拟器切换菜单，支持热改最大竿数、控线上限、自动换饵、自动调参、全局空格热键、重扫切换实例、重置自学习参数并一键原子保存至 `config.yaml`；
  - 默认完全隐藏 OpenCV 调试画窗与相关快捷键，仅开发者显式传入 `--debug` 参数时启用；打包版退出自动停顿防闪退。
- **PyInstaller 免安装压缩包构建 (`build_release.py`, `requirements-build.txt`, `src/config.py`, `src/vision/common.py`)**：
  - 分离只读打包资产目录（`sys._MEIPASS/assets`）与可写运行目录（`.exe` 同级目录存放 `config.yaml` 与 `adaptive_state.yaml`）；
  - 新增 `build_release.py` 构建 `--onedir` 免安装目录并输出 `release/sgsFishing-v0.1.5-win64.zip`；
  - 新增 `.github/workflows/release.yml`，推送 `v*` 标签后由 GitHub Actions Windows 环境自动测试、打包并发布 Release 压缩包与 `SHA256SUMS.txt`；
  - 升级 `run.bat` 支持源码用户首次双击自动创建 `.venv` 并安装依赖。

### 修复与优化
- **彻底静默 MuMu 底层 DLL 触控刷屏日志 (`src/mumu.py`, `src/runner.py`)**：
  - 在加载 `external_renderer_ipc.dll` 瞬间将 Win32 标准输出/错误句柄短暂指向 `NUL` 再恢复，零开销拦截 DLL 静态 CRT 打印的 `x: ..., rotation: ..., after convert, x_point: ...` 冗余刷屏且不影响程序自身命令行输出；
  - 普通运行模式隐藏「提竿诊断」「蓄力至 60% 用时」等开发期内部日志并将爆发提示精简为中文，完整诊断日志仅在 `--debug` 模式下输出。
- **修复 GitHub Actions Windows 打包编码异常 (`build_release.py`, `.github/workflows/release.yml`)**：
  - 统一 `build_release.py` 输出为 UTF-8 并在工作流设置 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`，解决云端 `cp1252` 环境打印中文触发 `UnicodeEncodeError` 的问题。

## 2026-12-25 — v0.1.4 开源发布整理

### 变更
- **配置模板与本机路径解耦 (`config.example.yaml`, `.gitignore`, `src/config.py`, `tests/test_core.py`)**：
  - 新增通用配置模板 `config.example.yaml`（默认 `C:\Program Files\Netease\MuMu` 与实测最优 `tension_ceiling: 0.93`），并将个人 `config.yaml` 纳入 `.gitignore`；
  - `load_config()` 在未创建 `config.yaml` 时自动回退读取 `config.example.yaml`，兼顾零改动拉取运行与本机路径隔离。
- **开源许可与文档完善 (`LICENSE`, `README.md`)**：
  - `LICENSE` 署名 `311sad` 并按 MIT 规范完整保留上游 `Copyright (c) 2026 nongwoluanlai` 版权声明；
  - 重写 `README.md`，补全已完成功能清单、完整安装与使用步骤、参数与快捷键说明、开源致谢及免责声明。

## 2026-12-25 — v0.1.3 封顶锁定 0.93 + 爆发演出期空滑去重

### 变更
- **控线上限封顶固定 (`config.yaml`)**：基于 v0.1.2 实机连续 22 竿 0 断线（22/22 红心全中、~105–110 条/h、0.93 档峰值触及 0.94–0.96）实测，将 `fishing.tension_ceiling` 从 `0.94` 收口至 `0.93`，保留 `auto_tune: true` 以维持红心提前量自校准与偶发断线降档止损。

### 优化
- **消除爆发动画期多余空上滑 (`src/runner.py`, `tests/test_core.py`)**：
  - 新增 `is_force_frozen()` 识别爆发演出期间张力条定格状态（0.45s 窗口波动 ≤ `0.008`），确认进入爆发演出后屏蔽动画内的重复上滑（保留未触发时的 `1.05s` 快速重滑与 `4.8s` 兜底重滑）。

## 2026-12-25 — v0.1.2 爆发首滑防抢跑修复 + 理论不断线极限探顶

### 修复
- **首次爆发滑空后锁死 5 秒问题 (`src/runner.py`)**：
  - 增加满格防抖（`burst >= 0.985` 持续 `0.25s` 后再滑），消除能量条刚摸边 98% 就抢滑导致游戏忽略的问题；
  - 爆发帧与点收线、摆竿彻底互斥（上滑前确保距上次点收线 ≥30ms，步延时 5ms → 8ms），并将未清空时的兜底重滑间隔从 `5.0s` 缩短至 `0.95s`；
  - 爆发日志补充现场 `burst`/`force`/`marker` 数值，便于实机追踪。

### 变更
- **理论不断线极限自动探顶 (`src/vision/tension.py`, `src/config.py`, `config.yaml`)**：
  - 放开 `AdaptiveCeiling.MAX_CEILING`、`config.py` 配置上限及满爆发临时上限至 `0.94`；
  - `≥0.88` 区间改为每次稳健上鱼 `+0.01` 精细探顶，若单竿峰值已触及 `0.935` 自动止步；一旦发生断线则回退 `-0.03` 并锁定当次会话安全上限 `break_cap = 断线值 - 0.01`，避免反复拉爆；
  - `TensionController` 超调刹车判定收紧至 `min(ceiling + 0.03, 0.94)`。

## 2026-12-25 — v0.1.1 实机调优（控线上限提至 0.88 + 上限绿线可视化）

### 变更
- **控线上限优化 (`config.yaml`)**：基于 MuMu Nx 15.0 实机 5 竿数据（超调仅 +0.01~+0.02），将 `fishing.tension_ceiling` 从 `0.85` 提升至 `0.88`，进一步压高遛鱼效率并保留 ~0.05 断线安全余量。
- **调试画窗增强 (`src/debug_view.py`)**：在张力条框内新增绿色竖线标出当前程序控线上限 `ceiling`，与红色游戏爆发竖针 `marker` 直观区分。

## 2026-12-25 — v0.1.0 初始版本（MuMu Nx 专版全流程搭齐）

### 新增
- **MuMu Nx 底层直采与触控 (`src/mumu.py`)**：通过 `external_renderer_ipc.dll` 实现显存直采、自动兼容 `nx_main/sdk` 与 `nx_device/*/shell/sdk`、原生 IPC 触控与 16:9 物理坐标线性缩放，并引入 Windows 1ms 高精度定时器。
- **视觉识别与控制算法 (`src/vision/`)**：
  - `hook.py`：中央核心 + 两侧金翼双通道指针定位、`HookTracker` 2ms 红心预测与末段停稳落点闭环校准；
  - `tension.py`：在线自学习张力控线（`g`/`d`/`L` 滑动窗口回归、在途点击预算、开局 `fast_ramp`）与 `AdaptiveCeiling` 跨竿微调；
  - `qte.py`：张力/爆发条与竖针检测、左上角沙漏、摆竿黄标及三层抗干扰 8 键 QTE 识别（霍夫圆 + 灰度 NMS + Sobel 梯度轮廓兜底）；
  - `result.py`：结算结果（上鱼/断线/脱钩/未知）、待抛竿校验与缺饵自动换饵按钮定位；
  - `analyzer.py`：事件驱动后台逐帧分析线程。
- **状态机与极简交互 (`src/runner.py`, `src/debug_view.py`, `src/hotkey.py`, `main.py`, `run.bat`)**：
  - 完整串通抛竿、提竿、遛鱼、摆竿、爆发、多阶段大鱼续接、QTE 斩杀、结算与自动换饵；
  - 支持 `Space` 启停（默认聚焦防误触，可切换全局模式）、`F9` 开关 OpenCV 调试画窗、`F10` 一键抓拍诊断图、`Esc` 安全退出。
- **测试与资产 (`assets/`, `tests/test_core.py`)**：引入 17 张 MIT 视觉模板，编写全链路离线单元测试套件。
