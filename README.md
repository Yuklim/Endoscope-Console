# 内窥镜采集 Console（课程项目 A）

随内窥镜设备交付的桌面采集控制软件教学原型，完成「患者建档与检查录入 → 内窥镜实时预览与静态采集 → DICOM 编码与本地保存 → C-STORE 发送至 PACS」闭环。

> 边界声明：本项目为医学影像信息学课程教学原型，不宣称已取得医疗器械注册证，不作为临床诊断依据；演示数据必须为虚构资料。

---

## 结课汇报与演示

- [系统技术报告](docs/技术报告.md)覆盖临床操作场景、数据链路、图像处理、UID、DICOM、传输与测试。
- [28 页汇报与答辩手册](docs/汇报与答辩手册.md)提供分工、逐页讲解、源码定位、36 个问答和现场演示脚本。
- [PPT 素材目录](docs/答辩素材/README.md)包含 14 张技术图的 SVG 与高清 PNG、7 张模拟界面截图和回环计时表。
- [定时发送与自动重试](docs/PACS定时发送与演示.md)介绍启用方式与故障处理。[隔离复测脚本](tools/report_demo.py)使用临时数据库、模拟摄像头及本机模拟 PACS。

当前界面分为患者与检查、影像采集、影像浏览和发送到 PACS。定时发送首次默认关闭，启用后只自动处理新保存的影像。早期计划和接口文档保留开发时的描述，现状以本分支实现和技术报告为准。

## 目录结构

```text
Endoscope-Console/
├── PRD-内窥镜采集Console.md          # 产品需求文档（P0/P1 范围与正反向验收）
├── 需求定义文档.md                    # 需求基线
├── HD-WebCam-使用说明与设备信息.md     # 实测 USB 内窥镜设备说明（392×392@30fps）
├── openspec/                         # OpenSpec 可测试规格
├── 设计文档/                          # UML 源码与导出图
├── docs/
│   ├── 接口与数据契约.md              # 第 0 步冻结契约（EndoscopicExam / SQLite / DICOM）
│   ├── 团队分工与开发计划.md          # 三人小组分工、排期、验收标准与 Git 协作规范
│   └── DICOM一致性声明.md             # SCU 角色、SOP Class、Transfer Syntax 与状态码处理
├── src/
│   └── endoscope_console/
│       ├── config.py                 # 常量、路径、默认参数、ID/UID 生成规则
│       ├── models/                   # 领域实体、枚举与核心内存对象 EndoscopicExam
│       ├── state/                    # ExamSession（内存常驻当前检查上下文）
│       ├── storage/                  # SQLite DDL、连接管理、仓储层、原子写盘 LocalStorage
│       ├── capture/                  # 设备适配接口、MockDeviceAdapter、亮度/对比度处理
│       ├── dicom/                    # DICOM 契约常量、元数据校验、DicomEncoder
│       ├── transfer/                 # DicomScu 接口与 PynetdicomScu（C-ECHO / C-STORE）
│       ├── services/                 # 应用服务层（PatientExamService 等）
│       ├── ui/                       # PyQt5 界面（MainWindow、任务一录入面板等）
│       └── app.py                    # 应用组装与启动入口
├── run.py                            # 桌面端便捷启动脚本
├── start.command / start.bat         # 一键启动脚本（macOS / Windows），自动建环境、装依赖
├── packaging/                        # Windows 绿色版打包配置、冒烟测试、使用说明
├── tools/
│   └── mock_pacs_scp.py              # 本地模拟 PACS（DICOM SCP）
└── tests/
    ├── test_step0_contracts.py       # 第 0 步契约与真 DICOM 联调测试
    ├── test_task1_patient_exam_ui.py # 任务一服务与 PyQt5 界面测试
    ├── test_task2_capture_dicom.py   # 采集、调参与 DICOM 落盘（成员 A）
    ├── test_task2_db_index.py        # 索引查询、一致性体检、CSV 导出与总装（成员 B）
    ├── test_task3_transfer.py        # C-ECHO / C-STORE、重试、降级（成员 C，连模拟 PACS）
    └── test_integration_end_to_end.py # 建档 → 采集 → 索引 → 发送全链路
```

---

## 团队协作方式（给同学与 AI 编程 Agent 的开发指南）

本项目由 **3 人并行开发**。任务一（患者与检查录入 + 内存 `EndoscopicExam`）以及公共数据/接口底座已经完成并合并至 `main`，后续三大模块按 **文件所有权隔离 + 独立分支 + PR 合入** 的方式推进。

### 1. 开工前必读文档顺序（Agent 先读再写代码）

1. `docs/团队分工与开发计划.md`：确认本人的角色（成员 A / B / C）、专属分支、专属文件和验收清单。
2. `docs/接口与数据契约.md`：确认已冻结的 `EndoscopicExam`、最初 6 张业务表与 DICOM 标签映射。定时发送新增的两张表和触发器见 [schema.sql](src/endoscope_console/storage/schema.sql)。
3. `PRD-内窥镜采集Console.md` 与 `openspec/changes/define-endoscope-acquisition-requirements/specs/`：核对正反向验收要求与文案红线。
4. （仅成员 A 必读）`HD-WebCam-使用说明与设备信息.md`：必须按设备名 `HD WebCam` + VID `0x04F2` / PID `0xB63F` 识别，固定 `392×392@30fps`，禁止写死索引 `0`。

### 2. 三人分工与文件所有权边界

| 角色 | 负责模块 | 专属分支 | 允许新建/修改的文件 | 禁止私自修改的文件 |
|---|---|---|---|---|
| **成员 A** | 1. 采集与标准 DICOM 编码 | `feat/capture-dicom` | `capture/uvc_adapter.py`<br>`services/capture_service.py`<br>`ui/capture_tab.py`<br>`tests/test_task2_capture_dicom.py`<br>（可兼容扩展 `dicom/encoder.py`） | `ui/main_window.py`、`app.py`、`storage/schema.sql`、`models/domain.py`、`dicom/contract.py` |
| **成员 B（已认领）** | 2. 数据库索引查询 + 主干总装 | `feat/db-index-query` | `storage/repositories.py`（查询扩展）<br>`services/image_index_service.py`<br>`ui/image_browser_panel.py`<br>`ui/main_window.py`、`app.py`<br>`tests/test_task2_db_index.py` | `capture/uvc_adapter.py`、`transfer/scu.py` |
| **成员 C** | 3. DICOM 图像传输 + B/C 组联调 | `feat/dicom-transfer` | `transfer/scu.py`、`transfer/worker.py`<br>`services/transfer_service.py`<br>`ui/transfer_tab.py`<br>`tools/mock_pacs_scp.py`<br>`docs/DICOM一致性声明.md`<br>`tests/test_task3_transfer.py` | `ui/main_window.py`、`app.py`、`storage/schema.sql`、`models/domain.py`、`dicom/contract.py` |

### 3. 公共契约与装配接口红线（请务必遵守）

- **冻结契约不私改**：`models/domain.py`、`models/enums.py`、`storage/schema.sql`、`state/session.py`、`dicom/contract.py` 是三方交接契约。如果确实需要新增字段，必须先在群里确认，由成员 B 在 `main` 单独合入后再同步拉取。
- **独立 Tab 组件签名（成员 B 负责挂进 `main_window.py`）**：
  - 成员 A：`CaptureTab(capture_service, session, parent=None)`，继承 `QWidget`，保存成功后发射 `image_saved = pyqtSignal(str)`（传递 `sop_instance_uid`）。
  - 成员 C：`TransferTab(transfer_service, session, parent=None)`，继承 `QWidget`，发射 `transfer_completed = pyqtSignal(str)`，并提供 `refresh_images()` 方法。
- **状态与文案红线**：
  - 任务二采集前必须调用 `session.require_confirmed_exam()`，确认前不得落盘或写库；落盘必须走 `LocalStorage.write_atomic()`，入库初始 `sent = 0`。
  - 任务三仅在对端返回 `0x0000` 或项目识别的 `0xB000～0xBFFF` 警告时调用 `ImageRepository.mark_sent()` 置 `sent = 1`，界面文案必须使用 `config.PROTOCOL_SUCCESS_MESSAGE`（「协议层发送成功，不代表医院业务系统已完成归档」）；失败/超时保持 `sent = 0` 且不删本地文件；重试只新增 `transfer_attempts` 记录。
  - 网络发送必须放到 `QThread` 中，避免阻塞 PyQt5 主线程。
- **跨平台与测试规范**：
  - 所有新建 `.py` 文件顶部加上 `from __future__ import annotations`。
  - 编写 PyQt5 无头测试时，先调用 `endoscope_console.app.configure_qt_plugin_path()` 再创建 `QApplication`（防止项目处于中文目录时 macOS Qt5 找不到插件），并使用 `QT_QPA_PLATFORM=offscreen`。
  - 禁止提交 `.venv/`、`data/`、`*.db`、`*.dcm`、`.DS_Store`。

### 4. Git 工作流

```bash
# 1. 拉取最新 main 并切到自己的功能分支
git checkout main
git pull origin main
git checkout -b feat/capture-dicom   # 成员 C 用 feat/dicom-transfer

# 2. 开发期间定期同步 main 更新
git fetch origin
git merge origin/main

# 3. 提交 PR 前必须本地跑通全量测试
QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/pytest -v
git push -u origin feat/capture-dicom
```

### 5. 给另外两位同学的 Agent 开场提示词（可直接复制）

- **成员 A（采集与 DICOM 编码）**：
  > 请先阅读 `README.md`、`docs/团队分工与开发计划.md`、`docs/接口与数据契约.md` 和 `HD-WebCam-使用说明与设备信息.md`。我负责「成员 A：采集与标准 DICOM 编码」，请在分支 `feat/capture-dicom` 上开发，严格遵守文件所有权边界（不要修改 `main_window.py`、`app.py` 和冻结契约文件）。优先实现 `CaptureService`、`UvcDeviceAdapter`（兼容 `MockDeviceAdapter`）、`CaptureTab`（对外提供 `image_saved = pyqtSignal(str)`）以及 `tests/test_task2_capture_dicom.py`，完成后运行 `QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/pytest -v` 验收。
- **成员 C（DICOM 图像传输）**：
  > 请先阅读 `README.md`、`docs/团队分工与开发计划.md` 和 `docs/接口与数据契约.md`。我负责「成员 C：DICOM 图像传输与联调」，请在分支 `feat/dicom-transfer` 上开发，严格遵守文件所有权边界（不要修改 `main_window.py`、`app.py` 和冻结契约文件）。优先实现 `TransferService`、`TransferWorker (QThread)`、`TransferTab`（提供 `transfer_completed = pyqtSignal(str)` 和 `refresh_images()`）、`docs/DICOM一致性声明.md` 以及基于 `tools/mock_pacs_scp.py` 三种模式的 `tests/test_task3_transfer.py`，完成后运行 `QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/pytest -v` 验收。

---

## 快速搭建环境与启动

### Windows 绿色版（不用装 Python）

每次推送代码，GitHub Actions 会在 Windows 虚拟机上用 Python 3.11 打包（`.github/workflows/build-windows.yml`），并在中文路径下自动冒烟测试：主程序能启动；模拟 PACS 能完成 C-ECHO 和 C-STORE。

- 下载：仓库的 Actions → 「Windows 打包」→ 某次运行 → 页面底部 Artifacts 里的 `EndoscopeConsole-windows-x64`；推送 `v` 开头的标签时也会发布到 Releases。
- 使用：解压后双击 `EndoscopeConsole.exe`；`MockPACS.exe` 是本机模拟 PACS。数据在 exe 旁边的 `data/`。详见压缩包里的 `README.txt`（源文件 `packaging/README-windows.txt`）。
- 打包配置：`packaging/endoscope_console.spec`（PyInstaller，两个程序共用一份依赖）；冒烟测试：`packaging/smoke_test.py`。
- 打包后的程序出错时会弹窗，并在 exe 旁边写 `错误日志.txt`。
- 只能在 Windows 上打 Windows 包。macOS 上打出来的包里 OpenCV 和 Python 的 OpenSSL 库重名冲突，不能用；Mac 请继续用下面的 `start.command`。

### 一键启动（推荐）

| 系统 | 只启动程序 | 同时启动本机模拟 PACS（127.0.0.1:11112，Called AE = MOCK_PACS） |
| --- | --- | --- |
| macOS | 双击 `start.command` | 终端运行 `./start.command --pacs`（程序退出时模拟 PACS 一起关闭，日志在 `data/mock_pacs.log`） |
| Windows | 双击 `start.bat` | 命令行运行 `start.bat --pacs`（模拟 PACS 在单独窗口运行，用完关掉该窗口） |

脚本第一次运行会自动创建 `.venv` 并安装依赖；`requirements.txt` 有变化时会自动补装，其余时候直接启动。需要先装好 Python 3.11（支持 3.10～3.12；3.13 及以上装不上锁定版本的 numpy，3.9 及以下装不上 pynetdicom 2.1.1）。

### 手动搭建

建议使用 Python 3.11 独立虚拟环境：

```bash
# macOS 如未安装 Python 3.11，可执行：brew install python@3.11
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 启动桌面程序（三个任务均已接入主窗口；无摄像头时在采集页选「Mock 内窥镜」）

```bash
.venv/bin/python run.py
```

### 接真实内窥镜前先自检

```bash
PYTHONPATH=src .venv/bin/python tools/camera_check.py            # 列出摄像头、核对 VID/PID、测帧率并保存快照
PYTHONPATH=src .venv/bin/python tools/camera_check.py --unplug-test  # 拔线检测耗时
```

完整的真机测试步骤与记录表见 `docs/真机测试清单.md`。

### 运行全量测试

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/pytest -v
```

### 启动本地模拟 PACS（开发联调工具）

在 B 组 PACS 参数就绪前，可启动本地 Mock SCP 自测 C-ECHO / C-STORE：

```bash
# 默认模式：同时支持 VL Endoscopic Image Storage 与 Secondary Capture
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --host 127.0.0.1 --port 11112 --ae MOCK_PACS

# 模拟仅支持 Secondary Capture（测试降级重编码）
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --mode sc_only

# 模拟对端处理失败返回 0x0110（测试失败保留文件与重试）
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --mode reject

# 严格校验 Called AE，填错就拒绝关联（测试关联被拒的提示与日志）
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --strict-ae
```

模拟 PACS 默认把接收端视角的 DICOM 通信日志打印到控制台，并写入 `mock_pacs_logs/`（`--no-log` 关闭）。

### DICOM 通信日志

软件每次 C-ECHO / C-STORE 都会把关联建立或拒绝、上下文协商、请求与响应、状态码和耗时逐行写入 `data/logs/dicom_comm_YYYYMMDD.log`。在「发送到 PACS → DICOM 通信日志」中可按日期或选中图像查看并导出。日志格式与排查方法见 `docs/DICOM一致性声明.md` 第 6 节。
