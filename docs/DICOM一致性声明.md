# 内窥镜采集 Console —— DICOM 一致性声明（Conformance Statement）

| 项目 | 内容 |
|---|---|
| 产品 | 内窥镜采集 Console（课程教学原型，非医疗器械） |
| 版本 | v0.2（方案评审版） |
| Implementation Class UID | `2.25.276841920001001` |
| Implementation Version Name | `ENDO_CONSOLE_01` |
| 网络实现 | pynetdicom 2.1（Python） |
| 本文依据的代码 | `transfer/scu.py`、`services/transfer_service.py`、`dicom/contract.py`、`dicom/encoder.py` |

本文说明本系统在 DICOM 网络上**能做什么、按什么规则做**，供接收端（B 组 PACS）配置白名单和支持的对象类型。

---

## 1. 概述

本系统只作为 **SCU（服务使用者）**，主动向一个可配置的接收端发起连接：

| 服务 | SOP Class | UID | 角色 |
|---|---|---|---|
| 连通测试 | Verification | `1.2.840.10008.1.1` | SCU |
| 图像存储（主用） | VL Endoscopic Image Storage | `1.2.840.10008.5.1.4.1.1.77.1.1` | SCU |
| 图像存储（兜底） | Secondary Capture Image Storage | `1.2.840.10008.5.1.4.1.1.7` | SCU |

本系统**不提供任何 SCP 服务**（不接收 C-STORE、不响应查询），不支持 Query/Retrieve、Worklist、MPPS、Storage Commitment。

---

## 2. 网络与连接

| 项目 | 取值 |
|---|---|
| 传输层 | TCP/IP，DICOM 上层协议（PS3.8） |
| 对端地址、端口 | 在界面「接收端配置」中设置，保存在本地 SQLite；**代码中不写死** |
| 本地 Calling AE Title | 可配置，默认 `ENDO_SCU`（需加入接收端白名单） |
| 对端 Called AE Title | 可配置，由接收端提供 |
| AE Title 校验 | 1~16 位可见 ASCII，不含反斜杠；不合法时拒绝保存 |
| 超时 | 连接、ACSE、DIMSE 各 30 秒（`config.TRANSFER_TIMEOUT_SECONDS`） |
| 最大 PDU | 使用 pynetdicom 默认值 |
| 安全 | 不支持 TLS，不使用用户身份协商；仅用于课程联调局域网 |

**Association 策略**：

- 每次 C-ECHO、每发送一张图像，各建立一个 Association，完成后立即释放；
- 批量发送时逐张依次进行（不并发），单张失败不影响后续图像；
- 所有网络操作在后台线程执行，界面不阻塞；技师可在当前这张发完后停止批量发送。

---

## 3. Presentation Context

### 3.1 C-ECHO

| Abstract Syntax | Transfer Syntax（按优先级） |
|---|---|
| Verification | Explicit VR Little Endian `1.2.840.10008.1.2.1`；Implicit VR Little Endian `1.2.840.10008.1.2` |

### 3.2 C-STORE

每个 Association 只提议**本张图像的 SOP Class**，Transfer Syntax 按以下顺序提议（去重）：

1. 文件自身的 Transfer Syntax（本系统保存的文件为 Explicit VR Little Endian）；
2. Explicit VR Little Endian `1.2.840.10008.1.2.1`；
3. Implicit VR Little Endian `1.2.840.10008.1.2`。

不提议 JPEG Baseline、JPEG 2000、JPEG-LS 等压缩格式；不做视频和多帧对象。

### 3.3 对端不接受 VL Endoscopic 时的降级

当对端拒绝该 Presentation Context（不支持 VL Endoscopic 或全部 Transfer Syntax）时：

1. 本次记为失败，失败阶段 `presentation_context`，界面询问技师是否降级；
2. 技师确认后，用采集时保留的处理后原图（没有原图时用原 DICOM 中同一份未压缩像素）重新编码为 **Secondary Capture**（`ConversionType = WSD`），**分配新的 SOP Instance UID**，沿用同一 Study / Series Instance UID；
3. 原 VL Endoscopic 文件和数据库记录不修改；降级动作、新 UID 写入发送历史；
4. 降级对象发送成功后，原图像记录置为已发送（`sent = 1`）。

---

## 4. 状态码处理

| 对端返回 | 本系统判定 | `sent` | 图像状态 | 界面文案要点 |
|---|---|---|---|---|
| `0x0000` | 成功 | 1 | 已发送 | 「协议层发送成功（对端已接受存储请求），不代表医院业务系统已完成归档」 |
| `0xB000`~`0xBFFF` | 成功（带警告） | 1 | 已发送 | 显示警告码，提示核查 |
| `0x0110` | 失败 | 0 | 发送失败 | 对端处理失败，文件保留可重试 |
| `0xA700` | 失败 | 0 | 发送失败 | 对端资源不足 |
| `0xA900` | 失败 | 0 | 发送失败 | 数据集与 SOP Class 不匹配 |
| `0xC000` | 失败 | 0 | 发送失败 | 对端无法解析 |
| 其他非成功状态 | 失败 | 0 | 发送失败 | 显示状态码 |
| 连接失败 / Association 被拒 | 失败 | 0 | 发送失败 | 提示检查主机、端口、AE Title |
| 发送中断、无响应 | **待确认** | 0 | 状态待确认 | 不显示成功，提示向接收端核查 |
| 程序在发送途中退出 | **待确认**（下次启动时标记） | 0 | 状态待确认 | 同上 |

规则：

- 只有 `0x0000` 和 `0xBxxx` 才置 `sent = 1`；
- 每次真正发起网络请求都新增一条发送记录（主机、端口、AE、SOP Class、Transfer Syntax、开始/结束时间、结果、状态码、失败阶段），重试不覆盖历史；
- 发送前若本地文件缺失或不可读，直接拦截，**不发起网络请求**，图像标记为「文件缺失」；
- 未配置接收端时禁止发送，C-ECHO 也不会显示成功；
- C-ECHO 成功只说明 Association 与 Verification 可用，**不代表**对端接受图像的 SOP Class。

---

## 5. 发送的对象内容

| 类别 | 属性 |
|---|---|
| 字符集 | Specific Character Set = `ISO_IR 192`（UTF-8，支持中文姓名） |
| 患者 | Patient's Name、Patient ID、Patient's Birth Date、Patient's Sex |
| 检查 | Study Instance UID、Study Date、Study Time、Study ID（= 检查 ID）、Study Description（= 检查类型） |
| 序列 | Series Instance UID、Series Number = 1、Modality = `ES`、Body Part Examined、Operators' Name |
| 实例 | SOP Class UID、SOP Instance UID（`2.25.` + UUID）、Instance Number、Content Date/Time（采集时间） |
| 图像 | Image Type = `ORIGINAL\PRIMARY`、Rows、Columns、Samples per Pixel = 3、Photometric Interpretation = `RGB`、Planar Configuration = 0、Bits Allocated/Stored = 8、High Bit = 7、Pixel Representation = 0、Pixel Data（未压缩） |

分辨率由采集设备决定（实测设备 `HD WebCam` 为 392×392）。

---

## 6. 通信日志（联调与故障排查）

每次 C-ECHO / C-STORE 都逐行记录在 `data/logs/dicom_comm_YYYYMMDD.log`，可在「任务三 → DICOM 通信日志」查看，按日期、按图像筛选并导出。对端联调时请同时提供对端日志对照。

| 记录内容 | 示例 |
|---|---|
| 操作开始：双方 AE、对端 IP/端口、SOP Instance UID、SOP Class | `C-STORE start: ENDO_SCU -> MOCK_PACS (127.0.0.1:11112), SOP Instance UID=2.25.…, SOP Class=VL Endoscopic Image Storage` |
| 提议的上下文 | `Proposed context: VL Endoscopic Image Storage \| Explicit VR Little Endian, Implicit VR Little Endian` |
| TCP 连接 | `TCP connection established: …` / `TCP connection failed: … unreachable` |
| 关联结果 | `Association accepted: …` / `Association rejected (by peer): … reason=Called AE title not recognised` |
| 每个上下文的协商结果 | `Context #1 accepted: … / Explicit VR Little Endian` / `Context #1 rejected: … (Abstract Syntax Not Supported)` |
| 请求与响应（含耗时） | `Sent C-STORE-RQ: MsgID=1, …` → `Received C-STORE-RSP: status=0x0000 (Success), 7 ms` |
| 结束 | `Association released` / `Association aborted`，以及一行汇总 `C-STORE finished: result=…, status=…, stage=…, elapsed=… ms` |

每行格式：`日期 时间(毫秒) 级别 [dicom] [操作编号] 内容`，同一次通信的操作编号相同。日志只记 UID、AE Title、IP/端口和状态，**不记患者姓名等资料**。

**按日志判断失败原因：**

| 日志里看到 | 说明 | 处理 |
|---|---|---|
| `TCP connection failed` | 网络层就没连上 | 核对 IP/端口，确认对端已启动、防火墙已放行 |
| `Association rejected … reason=Called AE title not recognised` | 对端不认 Called AE | 核对 Called AE；确认本机 AE / IP 已在对端白名单登记 |
| `Association rejected … reason=Calling AE title not recognised` | 对端不认本机 AE | 请对端登记 `ENDO_SCU` 和本机 IP |
| `Context #n rejected: … (Abstract Syntax Not Supported)` | 对端不支持该 SOP Class | 按 3.3 节降级为 Secondary Capture |
| `Context #n rejected: … (Transfer Syntax(es) Not Supported)` | 对端不接受提议的传输语法 | 与对端确认支持的传输语法 |
| `Received C-STORE-RSP: status=0xA7xx / 0x0110 / 0xCxxx …` | 关联正常，但对端存储失败 | 按第 4 节状态码处理，查对端日志 |
| 有 `Sent C-STORE-RQ`，没有 `C-STORE-RSP`，随后 `aborted` | 等待响应时中断 | 结果记为「待确认」，到对端核实是否已收到 |

本软件只作为 SCU 发起 C-ECHO 和 C-STORE，不发起 C-FIND 等查询，因此日志中不会出现查询记录。

模拟接收端 `tools/mock_pacs_scp.py` 按同一格式输出接收端（SCP）视角的日志（控制台 + `mock_pacs_logs/`），可两边对照。

---

## 7. 已知限制（评审时需说明）

1. 未提供 TLS 加密和用户身份验证，只适合课程局域网。
2. 不支持 Storage Commitment：「协议层发送成功」不等于对端已归档。
3. 初步核对 PS3.3 后，以下属性可能需要补齐（属于冻结契约 `dicom/contract.py`，由成员 A 评估）：
   - General Study 模块的 Type 2 属性 Referring Physician's Name、Accession Number（可为空值，但应存在）；
   - General Equipment 模块的 Manufacturer（Type 2）；
   - VL Endoscopic Image IOD 要求的 Acquisition Context 模块（Acquisition Context Sequence，Type 2，可为空序列）；
   - Secondary Capture 降级对象的 Image Type 仍为 `ORIGINAL`，按语义宜改为 `DERIVED`。

   要求严格的接收端可能因此返回警告（`0xBxxx`）或拒绝，需在与 B 组联调时确认。
4. 接收端 IP、端口、Called AE、白名单和支持的 SOP Class 仍待 B 组提供（见 PRD 6.3）。

---

## 8. 自测方式

```bash
# 三种模式的本地模拟接收端（默认同时输出接收端通信日志）
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --mode vl_and_sc   # 全部支持
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --mode sc_only     # 只支持 Secondary Capture，测降级
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --mode reject      # 返回 0x0110，测失败与重试
PYTHONPATH=src .venv/bin/python tools/mock_pacs_scp.py --strict-ae        # Called AE 不对就拒绝关联

# 自动化测试（含以上三种模式和接收端未启动的情况）
QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/pytest tests/test_task3_transfer.py tests/test_dicom_comm_log.py -v
```
