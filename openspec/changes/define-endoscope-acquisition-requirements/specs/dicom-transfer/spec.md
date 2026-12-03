# Spec Delta

## Purpose

将本地已保存的 DICOM 影像发送至课程影像中心接收端，并向操作技师呈现可核对的传输结果。当前尚未确定具体接收端，因此本规格先定义标准 DICOM C-STORE 互联行为；网络地址和对端能力在联调前补充。

## ADDED Requirements

### Requirement: 标准 DICOM Storage 传输
系统 SHALL 使用 DICOM Storage Service（C-STORE）将已在本地成功保存的 DICOM 实例发送至配置的接收端。具体 SOP Class 和 Transfer Syntax SHALL 在接收端能力确认后确定，不得仅凭本地实现假设对端支持。

#### Scenario: 向接收端发送影像
- **WHEN** 技师选择一张本地已保存且通过完整性检查的 DICOM 影像并发起发送，且接收端连接可用
- **THEN** 系统建立 DICOM Association，按协商结果发送 C-STORE 请求，并记录对端返回的状态

#### Scenario: 接收端成功接受
- **WHEN** 对端针对 C-STORE 请求返回成功状态
- **THEN** 系统将本次发送标记为“协议层发送成功”，记录返回状态和时间；界面不得将其描述为医院业务系统已完成归档

#### Scenario: 接收端拒绝或不支持对象
- **WHEN** 对端返回失败/拒绝状态，或无法协商该实例所需的 SOP Class / Transfer Syntax
- **THEN** 系统记录失败原因和可获得的状态信息，不得标记为发送成功，并保留本地 DICOM 文件

#### Scenario: 网络不可用或连接超时
- **WHEN** 接收端不可达、Association 建立失败或发送过程中发生网络中断
- **THEN** 系统记录本次发送失败及错误原因，保留本地文件并允许技师稍后重试

### Requirement: 接收端连接参数配置
系统 SHALL 支持配置建立 DICOM Association 所需的接收端参数；参数项至少包括接收端主机地址、端口、本地 Calling AE Title 和对端 Called AE Title。实际值由课程联调双方提供，不得在需求阶段虚构或写死。

#### Scenario: 配置完整的接收端
- **WHEN** 操作人员录入格式有效的接收端地址、端口和 AE Title 并保存
- **THEN** 系统保存配置，并在发送前展示当前目标信息

#### Scenario: 配置缺失或格式错误
- **WHEN** 必需连接参数缺失或格式无效
- **THEN** 系统拒绝启用该配置并指出需要修正的参数

#### Scenario: 当前尚无接收端参数
- **WHEN** 尚未录入课程接收端的实际连接参数
- **THEN** 系统允许保留未配置状态，但不得假报连接成功或执行真实发送

### Requirement: 传输结果可追溯
系统 SHALL 为每次发送尝试记录图像实例标识、目标配置标识、开始/结束时间、结果状态及可获得的 DICOM 返回状态或错误信息。

#### Scenario: 查看传输历史
- **WHEN** 技师查看某张图像的传输详情
- **THEN** 系统显示该图像各次发送尝试的时间、目标和结果

### Requirement: 失败重试
系统 SHALL 允许技师对发送失败的本地 DICOM 实例再次发起 C-STORE，且重试不得删除或覆盖原始本地实例；每次重试均新增发送尝试记录。

#### Scenario: 重试失败实例
- **WHEN** 技师选择一张发送失败的图像并确认重试，且接收端参数已配置
- **THEN** 系统重新执行发送并新增一条发送尝试记录

#### Scenario: 重试时本地文件缺失
- **WHEN** 技师重试的 DICOM 文件已不存在或无法读取
- **THEN** 系统停止发送并提示本地文件不可用
