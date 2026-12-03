# HD WebCam 内窥镜摄像头：设备信息与使用说明

> 本文档记录本机已识别并实际完成单帧采集的 USB 摄像头。命令示例以 macOS、FFmpeg（AVFoundation 输入）为基础。

## 1. 设备信息

| 项目 | 已识别信息 |
|---|---|
| 设备名称 | `HD WebCam` |
| USB Vendor ID（VID） | 十进制 `1266`，十六进制 `0x04F2` |
| USB Product ID（PID） | 十进制 `46655`，十六进制 `0xB6FF` |
| USB 厂商字符串 | `REWARD00000000002`（系统枚举返回值） |
| USB 连接速度 | `480 Mbps`（系统枚举返回值） |
| macOS AVFoundation 视频设备索引 | 本次枚举为 `0` |
| 已验证的视频模式 | `392 × 392`，约 `30 fps` |
| 已报告支持的像素格式 | `uyvy422`、`yuyv422`、`nv12`、`0rgb`、`bgr0` |

**注意：** AVFoundation 的设备索引不是永久 ID。摄像头插拔、增加其他摄像头或系统设备枚举顺序变化后，索引可能改变。每次启动程序时应重新枚举，并优先按设备名称 `HD WebCam` 选择；需要更严格地识别 USB 设备时，再结合 VID/PID。

## 2. 检查摄像头是否被 macOS 识别

### 2.1 列出 AVFoundation 视频设备

```bash
ffmpeg -hide_banner -f avfoundation -list_devices true -i ""
```

在输出的 `AVFoundation video devices` 列表中查找 `HD WebCam`，记录其方括号中的索引。例如本次结果为：

```text
[0] HD WebCam
[1] MacBook Air相机
```

这里的 `0` 仅代表本次枚举中的索引，不应写死为所有机器或所有启动周期的固定值。

### 2.2 查看 USB 设备信息

```bash
system_profiler SPUSBDataType -detailLevel full
```

也可以使用 IORegistry 辅助查找：

```bash
ioreg -p IOUSB -l -w0 | grep -i -B8 -A18 -E 'HD WebCam|1266|UVC|Product ID|Vendor ID'
```

核对设备名称以及 VID/PID。若设备没有出现在 USB 列表中，先检查 USB 线缆、转接器、接口和设备供电，再重新插拔并执行枚举。

## 3. 使用 FFmpeg 采集图像

### 3.1 环境要求

- macOS，摄像头可被系统 AVFoundation 识别。
- 已安装 FFmpeg，且构建版本包含 `avfoundation` 输入设备。
- 当前用户已允许运行 FFmpeg 的终端或应用访问摄像头。

检查 FFmpeg：

```bash
ffmpeg -version
```

### 3.2 单帧截图（本机已验证参数）

在确认 `HD WebCam` 当前索引为 `0` 后执行：

```bash
ffmpeg -hide_banner \\
  -f avfoundation \\
  -framerate 30 \\
  -video_size 392x392 \\
  -i "0" \\
  -frames:v 1 \\
  -q:v 2 \\
  -y "HD-WebCam-endoscope.jpg"
```

说明：

- `-f avfoundation`：使用 macOS 原生音视频采集接口。
- `-framerate 30`：请求 30 fps。
- `-video_size 392x392`：使用设备已验证支持的画面尺寸。
- `-i "0"`：选择当前枚举列表中的视频设备 0；若索引变化，替换为最新索引。
- `-frames:v 1`：只采集一帧。
- `-q:v 2`：JPEG 输出质量参数，数值越小通常质量越高。
- `-y`：目标文件已存在时覆盖。

本机验证时，设备不支持请求的 `1280x720`，FFmpeg 返回的支持模式为 `392x392@30fps`。因此不要默认使用 1280×720；应先查询设备模式。

### 3.3 指定像素格式（可选）

设备报告支持 `uyvy422` 等格式。若需要显式指定，可尝试：

```bash
ffmpeg -hide_banner \\
  -f avfoundation \\
  -framerate 30 \\
  -video_size 392x392 \\
  -pixel_format uyvy422 \\
  -i "0" \\
  -frames:v 1 \\
  -q:v 2 \\
  -y "HD-WebCam-endoscope.jpg"
```

如果显式指定的格式在当前系统或驱动状态下不可用，去掉 `-pixel_format`，让 FFmpeg 自动协商；也可以依次测试设备报告的其他格式。

### 3.4 验证截图文件

```bash
ls -lh "HD-WebCam-endoscope.jpg"
sips -g pixelWidth -g pixelHeight "HD-WebCam-endoscope.jpg"
```

确认文件存在且尺寸符合预期。本次成功采集的文件为 JPEG，分辨率 `392 × 392`，大小约 `24 KB`。

## 4. 持续视频采集示例

若需要录制视频，可在确认设备索引后运行：

```bash
ffmpeg -hide_banner \\
  -f avfoundation \\
  -framerate 30 \\
  -video_size 392x392 \\
  -i "0" \\
  -c:v libx264 \\
  -pix_fmt yuv420p \\
  -y "HD-WebCam-recording.mp4"
```

按 `q` 结束录制。若 FFmpeg 构建不包含 `libx264`，可查看 `ffmpeg -encoders` 并替换为可用编码器。录制前应确认磁盘空间和目标文件位置。

## 5. 在程序中选择正确摄像头

建议的设备选择流程：

1. 程序启动时重新枚举 AVFoundation 视频设备。
2. 优先按设备名称精确匹配 `HD WebCam`，不要直接假设索引永远为 `0`。
3. 若有多个同名设备或需要确认 USB 物理设备，再读取 USB 信息并匹配 VID `0x04F2`、PID `0xB6FF`。
4. 读取设备当前支持的视频模式，选择 `392 × 392 @ 30 fps` 作为已验证的起始配置。
5. 打开设备后检查实际输出尺寸、帧率和像素格式；打开失败时记录系统错误并提示用户检查权限、占用情况和连接状态。
6. 采集结束后释放摄像头句柄，避免其他程序无法访问设备。

不要把 `AVFoundation index = 0` 当作设备的永久身份。长期维护的软件应将“设备身份识别”和“本次采集索引”分开处理。

## 6. 常见问题排查

| 现象 | 可能原因 | 建议处理 |
|---|---|---|
| 列表中找不到 `HD WebCam` | USB 连接、供电或驱动/系统识别异常 | 检查线缆和接口，重新插拔，再运行设备枚举命令 |
| `Permission denied` 或无法访问摄像头 | macOS 摄像头隐私权限未授予 | 在“系统设置 → 隐私与安全性 → 摄像头”中允许实际运行采集命令的终端或应用；必要时重启应用 |
| `Selected video size ... is not supported` | 请求的分辨率不受设备支持 | 使用设备报告的模式；本机已验证为 `392x392` |
| `Selected pixel format ... is not supported` | 指定的像素格式不受当前输入模式支持 | 去掉显式像素格式参数，或改用设备报告支持的格式 |
| 摄像头正在被其他程序占用 | 其他相机软件或采集进程持有设备 | 关闭其他相机应用或结束对应采集进程后重试 |
| 设备索引变化 | 摄像头枚举顺序改变 | 重新执行 `-list_devices true`，按 `HD WebCam` 名称定位新索引 |
| 截图文件不存在或为 0 字节 | 采集失败或输出路径错误 | 检查 FFmpeg 错误信息、工作目录和文件权限；确认命令成功后再检查文件 |

## 7. 本次验证记录

本机已完成以下验证：

- 系统 USB 信息中识别到目标设备及其 VID/PID。
- FFmpeg AVFoundation 设备列表中出现 `HD WebCam`，本次索引为 `0`。
- 使用 `1280x720` 请求失败，设备报告实际支持 `392x392@30fps`。
- 使用 `392x392` 成功打开设备并采集一帧。
- 输出文件 `HD-WebCam-endoscope.jpg` 已生成，检查结果为 `392 × 392`，约 `24 KB`。

截图文件位于本项目目录：

```text
HD-WebCam-endoscope.jpg
```

## 8. 参考命令速查

```bash
# 列出摄像头
ffmpeg -hide_banner -f avfoundation -list_devices true -i ""

# 查看 USB 设备
system_profiler SPUSBDataType -detailLevel full

# 单帧截图（先确认 HD WebCam 当前索引）
ffmpeg -f avfoundation -framerate 30 -video_size 392x392 -i "0" -frames:v 1 -q:v 2 -y "HD-WebCam-endoscope.jpg"

# 检查图片尺寸
sips -g pixelWidth -g pixelHeight "HD-WebCam-endoscope.jpg"
```

---

**维护提示：** 如果更换摄像头、USB 转接器、macOS 版本或 FFmpeg 版本，应重新执行设备枚举和采集测试，并更新本文档中的设备模式及验证记录。
