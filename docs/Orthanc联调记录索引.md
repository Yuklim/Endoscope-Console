# 课程报告参考资料 · Orthanc 联调记录

两次测试均使用本机 Orthanc（127.0.0.1，AE 为 ORTHANC，端口 4242）。以下内容根据历史日志整理，原始资料保存在仓库外。

## 2026-12-10　采集工作站与第三方服务器联调

[双端日志对照说明](../../Orthanc/联调对照_20261210/说明.md) · [工作站日志](../../Orthanc/联调对照_20261210/1_本软件_SCU_通信日志.log) · [Orthanc 日志](../../Orthanc/联调对照_20261210/2_Orthanc_SCP_通信日志_trace-dicom.log)

工作站 ENDO_SCU 使用临时数据库、虚构患者和模拟摄像头，向 Orthanc 26.11.1 发送一张 392 × 392 的 RGB 内窥镜影像。双方接受 VL Endoscopic Image Storage 和 Explicit VR Little Endian。C-ECHO、C-STORE 均返回 0x0000，服务端记录 New instance stored。将 Called AE 改为 WRONG_AE 后，服务器按预期拒绝关联。

报告可用同一 SOP Instance UID 对照发送请求和接收日志，另用错误 AE 案例说明异常处理。

## 2026-12-17　CT 和内窥镜影像查询、取回及像素校验

本机资料目录为 `~/Documents/Codex/2026-12-17/cyl-endoscope-console-github-https-github/outputs/`。目录下有验证脚本 `verify.py` 和服务端日志 `orthanc.log`。完整结果见 `run-20261217-151533-683280/results.txt`，同目录有 `console.log`、原始 CT 和 ES 文件及两份回传文件。

工作站完成 C-ECHO 和内窥镜影像 C-STORE。验证脚本另行发送 CT 样本，并对 CT（128 × 128）和 ES（392 × 392）执行 C-FIND、C-MOVE。两次取回均返回 0x0000，各完成 1 个实例，失败和警告均为 0。两组 PixelData 的 SHA-256 校验均通过。

报告中应将 C-FIND、C-MOVE 归于外部验证脚本。像素校验只证明这两个样本的像素数据一致，不能据此推断整个文件逐字节一致。上述历史测试与当前数据库中 7 条未发送记录分开统计。
