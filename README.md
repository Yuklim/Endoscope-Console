# 内窥镜采集 Console（课程项目 A）

随内窥镜设备交付的桌面采集控制软件教学原型，完成「患者建档与检查录入 → 内窥镜实时预览与静态采集 → DICOM 编码与本地保存 → C-STORE 发送至 PACS」闭环。

> 边界声明：本项目为医学影像信息学课程教学原型，不宣称已取得医疗器械注册证，不作为临床诊断依据；演示数据必须为虚构资料。

## 目录结构

```text
Endoscope-Console/
├── PRD-内窥镜采集Console.md          # 产品需求文档
├── 需求定义文档.md                    # 需求基线
├── HD-WebCam-使用说明与设备信息.md     # 实测 USB 内窥镜设备说明
├── openspec/                         # OpenSpec 可测试规格
├── 设计文档/                          # UML 源码与导出图
├── docs/
│   ├── 接口与数据契约.md              # 第 0 步冻结契约（EndoscopicExam / SQLite / DICOM）
│   └── 团队分工与开发计划.md          # 三人小组分工、排期、验收标准与 Git 协作规范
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
├── tools/
│   └── mock_pacs_scp.py              # 本地模拟 PACS（DICOM SCP）
└── tests/
    ├── test_step0_contracts.py       # 第 0 步契约与真 DICOM 联调测试
    └── test_task1_patient_exam_ui.py # 任务一服务与 PyQt5 界面测试
```

## 启动桌面程序（任务一已可用）

```bash
.venv/bin/python run.py
```

## 快速搭建环境

建议使用 Python 3.11 独立虚拟环境：

```bash
# macOS 如未安装 Python 3.11，可用 Homebrew 安装：brew install python@3.11
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

## 运行第 0 步契约测试

未安装第三方依赖时也可使用系统自带 Python 运行基础契约与 SQLite 测试：

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

安装 `requirements.txt` 后，可使用 `pytest` 运行包含 `pydicom` / `pynetdicom` 的全量测试：

```bash
PYTHONPATH=src pytest -v
```

## 启动本地模拟 PACS（开发联调工具）

在 B 组 PACS 参数就绪前，可启动本地 Mock SCP 自测 C-ECHO / C-STORE：

```bash
# 默认模式：同时支持 VL Endoscopic Image Storage 与 Secondary Capture
PYTHONPATH=src python3 tools/mock_pacs_scp.py --host 127.0.0.1 --port 11112 --ae MOCK_PACS

# 模拟仅支持 Secondary Capture（测试降级重编码）
PYTHONPATH=src python3 tools/mock_pacs_scp.py --mode sc_only

# 模拟对端处理失败返回 0x0110（测试失败保留文件与重试）
PYTHONPATH=src python3 tools/mock_pacs_scp.py --mode reject
```

## 三阶段任务接力说明

1. **任务一（患者与检查录入）**：录入表单 → 调用 `PatientRepository` / `ExamRepository` → 构造 `EndoscopicExam` 写入 `ExamSession` 常驻内存。
2. **任务二（采集与存图）**：从 `ExamSession.require_confirmed_exam()` 获取 `EndoscopicExam` → 采集帧并应用 `adjust_brightness_contrast` → 技师确认后由 `DicomEncoder` 编码、`LocalStorage` 原子落盘、`ImageRepository` 写入 SQLite（初始 `sent=0`）。
3. **任务三（发送到 PACS）**：从 `ImageRepository` 读取检查图像列表 → 经 `PynetdicomScu` 逐张 C-STORE → 仅对端返回协议层成功（`0x0000` / `0xB000`）时将 `sent` 置为 `1`，同时在 `transfer_attempts` 追加尝试记录。
