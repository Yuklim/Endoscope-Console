# Spec Delta

## Purpose

将技师确认的内窥镜静态图像转换为可识别的 DICOM 影像对象，保证影像像素数据与患者、检查和实例标识正确关联，并可在本地检索和交付传输。

## ADDED Requirements

### Requirement: 生成 DICOM 影像对象
系统 SHALL 将技师确认的静态图像编码为符合所选 DICOM SOP Class 和 IOD 的 DICOM 文件；具体 SOP Class 必须在与接收端及课程要求核对后确定。

#### Scenario: 成功生成 DICOM
- **WHEN** 系统收到有效图像及完整的必需患者和检查上下文
- **THEN** 系统生成可解析的 DICOM 文件，并为该实例分配唯一 SOP Instance UID

#### Scenario: 缺少必需元数据
- **WHEN** 生成 DICOM 所需的必需患者或检查字段缺失
- **THEN** 系统拒绝生成正式 DICOM 文件并指出缺失字段

### Requirement: DICOM 元数据与患者检查关联
系统 SHALL 将患者、检查及图像实例的标识写入与所选 IOD 对应的 DICOM 属性，并确保文件内标识与本地检查记录一致。

#### Scenario: 元数据关联一致
- **WHEN** 系统为有效检查生成 DICOM 文件
- **THEN** 文件中的患者和检查标识与当前检查记录一致

#### Scenario: 患者或检查上下文不匹配
- **WHEN** 图像上下文与待写入的患者或检查标识不一致
- **THEN** 系统拒绝保存并提示关联冲突

### Requirement: 本地 DICOM 保存
系统 SHALL 将生成的 DICOM 文件保存到配置的本地存储位置，并保存可用于查询的文件索引和处理状态。

#### Scenario: 保存成功
- **WHEN** DICOM 文件通过基本完整性检查且目标存储可写
- **THEN** 系统保存文件并记录文件位置、患者、检查、实例标识和保存时间

#### Scenario: 磁盘不可写或空间不足
- **WHEN** 保存过程中发生权限错误、磁盘空间不足或写入失败
- **THEN** 系统报告保存失败，不将未完整写入的文件标记为成功

### Requirement: 保存后可追溯
系统 SHALL 允许技师在检查记录中查看已保存图像列表，并能定位每张图像对应的本地 DICOM 文件。

#### Scenario: 查看检查图像
- **WHEN** 技师打开一条检查记录
- **THEN** 系统显示该检查下已保存的图像实例及其保存状态
