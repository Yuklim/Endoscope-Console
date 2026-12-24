内窥镜采集 Console（Windows 绿色版）
====================================

不需要安装 Python，解压后直接运行。

一、启动
1. 把整个 zip 解压到桌面或 D 盘等普通文件夹。
   不要解压到 C:\Program Files，那里没有写权限，程序存不了数据。
   路径里有中文或空格没关系。
2. 双击 EndoscopeConsole.exe。
3. 第一次运行时 Windows 可能提示“Windows 已保护你的电脑”：
   点“更多信息”→“仍要运行”。（程序没有数字签名，属正常现象）

二、数据存在哪里
   exe 旁边会自动生成 data 文件夹：数据库、DICOM 文件、通信日志（data\logs）都在里面。
   换电脑时把整个文件夹（含 data）一起拷走即可；删掉 data 就是全新状态。

三、本机模拟 PACS（测试“发送到 PACS”用）
   双击 MockPACS.exe，会打开一个黑色窗口并显示通信日志：
     地址 127.0.0.1，端口 11112，Called AE = MOCK_PACS
   在程序“任务三”里按上面的参数配置后即可测试发送。用完关掉黑色窗口。
   收到的文件在 mock_pacs_received 文件夹，接收端日志在 mock_pacs_logs 文件夹。
   其他测试模式（在本文件夹地址栏输入 cmd 回车，再输入命令）：
     MockPACS.exe --mode sc_only     只支持 Secondary Capture（测试降级发送）
     MockPACS.exe --mode reject      拒绝存储，返回 0x0110（测试失败处理）
     MockPACS.exe --strict-ae        Called AE 不对就拒绝关联
     MockPACS.exe --port 11113       换端口
   如果 Windows 防火墙询问网络权限：只在本机测试的话点“取消”也不影响；
   要让别的电脑往这台发，需要允许“专用网络”。

四、出问题时
   程序出错会弹窗，并在 exe 旁边写一个“错误日志.txt”，把这个文件发给负责同学。
   摄像头相关问题请附上：设备管理器里摄像头的名称，以及笔记本是否有自带摄像头。
