"""macOS 专用取帧后端：直接用 AVFoundation，接口与 ``cv2.VideoCapture`` 相同。

为什么不用 OpenCV 自带的 AVFoundation 后端：OpenCV（4.10 及当前 4.x）在打开摄像头时
把采集会话固定设为 ``AVCaptureSessionPresetMedium``。HD WebCam 内窥镜只有 392x392 一种
画面格式，系统判定它不支持该预设，``addInput`` 直接抛异常，OpenCV 只报
"raised unknown C++ exception"，永远打不开。这里不设预设（用系统默认），按设备原生格式取帧。

设备下标与 ``uvc_adapter.enumerate_macos_cameras`` 一致（同一排序规则），所以"按名称找到的
下标"在这里打开的就是同一台设备。

取帧方式：系统在后台队列里把每一帧回调过来，这里只保留最新一帧；``read()`` 等待下一帧，
最多等 ``READ_TIMEOUT_SECONDS``，超时或设备已断开就返回 ``(False, None)``，与 OpenCV 行为一致。
"""

from __future__ import annotations

import threading

# 与 OpenCV grabFrame 的等待时间一致：拿不到新帧 1 秒就报失败
READ_TIMEOUT_SECONDS = 1.0

_PIXEL_FORMAT_BGRA = 0x42475241  # kCVPixelFormatType_32BGRA ('BGRA')
_LOCK_READ_ONLY = 1  # kCVPixelBufferLock_ReadOnly

_CAP_PROP_FRAME_WIDTH = 3
_CAP_PROP_FRAME_HEIGHT = 4
_CAP_PROP_FPS = 5

_delegate_class = None


def _frame_delegate_class():
    """惰性定义 Objective-C 回调类（同名类在进程里只能注册一次）。"""
    global _delegate_class
    if _delegate_class is not None:
        return _delegate_class

    import objc
    import CoreMedia
    import Quartz
    from Foundation import NSObject

    protocol = objc.protocolNamed("AVCaptureVideoDataOutputSampleBufferDelegate")

    class EndoscopeFrameDelegate(NSObject, protocols=[protocol]):
        def initWithSink_(self, sink):
            self = objc.super(EndoscopeFrameDelegate, self).init()
            if self is None:
                return None
            self.sink = sink
            return self

        def captureOutput_didOutputSampleBuffer_fromConnection_(self, output, sample_buffer, connection):
            pixel_buffer = CoreMedia.CMSampleBufferGetImageBuffer(sample_buffer)
            if pixel_buffer is None:
                return
            Quartz.CVPixelBufferLockBaseAddress(pixel_buffer, _LOCK_READ_ONLY)
            try:
                width = Quartz.CVPixelBufferGetWidth(pixel_buffer)
                height = Quartz.CVPixelBufferGetHeight(pixel_buffer)
                stride = Quartz.CVPixelBufferGetBytesPerRow(pixel_buffer)
                base = Quartz.CVPixelBufferGetBaseAddress(pixel_buffer)
                data = bytes(base.as_buffer(stride * height))
            finally:
                Quartz.CVPixelBufferUnlockBaseAddress(pixel_buffer, _LOCK_READ_ONLY)
            self.sink(width, height, stride, data)

    _delegate_class = EndoscopeFrameDelegate
    return _delegate_class


class AVFoundationCapture:
    """用 AVFoundation 打开第 ``device_index`` 个摄像头（下标规则同 OpenCV）。"""

    def __init__(self, device_index: int, av=None) -> None:
        self._lock = threading.Condition()
        self._latest = None  # (width, height, stride, bytes)
        self._seq = 0
        self._read_seq = 0
        self._session = None
        self._device = None
        self._delegate = None
        self._queue = None
        self.open_error: str | None = None
        self._open(device_index, av)

    # ---- 打开 / 关闭 ----
    def _open(self, device_index: int, av) -> None:
        import objc

        if av is None:
            import AVFoundation as av
        from endoscope_console.capture.uvc_adapter import _macos_devices_in_opencv_order

        with objc.autorelease_pool():
            devices = _macos_devices_in_opencv_order(av)
            if not 0 <= device_index < len(devices):
                self.open_error = f"没有下标为 {device_index} 的摄像头（共 {len(devices)} 个）"
                return
            device = devices[device_index]
            device_input, error = av.AVCaptureDeviceInput.alloc().initWithDevice_error_(device, None)
            if device_input is None:
                self.open_error = f"无法打开 {device.localizedName()}：{error}"
                return

            output = av.AVCaptureVideoDataOutput.alloc().init()
            output.setAlwaysDiscardsLateVideoFrames_(True)
            output.setVideoSettings_({"PixelFormatType": _PIXEL_FORMAT_BGRA})

            import dispatch

            self._queue = dispatch.dispatch_queue_create(b"endoscope.capture", None)
            self._delegate = _frame_delegate_class().alloc().initWithSink_(self._on_frame)
            output.setSampleBufferDelegate_queue_(self._delegate, self._queue)

            session = av.AVCaptureSession.alloc().init()
            if not session.canAddInput_(device_input):
                self.open_error = f"{device.localizedName()} 无法加入采集会话（可能被其他程序占用）"
                return
            session.addInput_(device_input)
            if not session.canAddOutput_(output):
                self.open_error = "无法创建视频输出"
                return
            session.addOutput_(output)
            session.startRunning()
            if not session.isRunning():
                session.stopRunning()
                self.open_error = f"{device.localizedName()} 启动采集失败（可能被其他程序占用）"
                return
            self._session = session
            self._device = device
            self._output = output

    def _on_frame(self, width: int, height: int, stride: int, data: bytes) -> None:
        with self._lock:
            self._latest = (width, height, stride, data)
            self._seq += 1
            self._lock.notify_all()

    def isOpened(self) -> bool:
        return self._session is not None

    def release(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            try:
                self._output.setSampleBufferDelegate_queue_(None, None)
            except Exception:
                pass
            session.stopRunning()
        self._device = None
        with self._lock:
            self._lock.notify_all()

    # ---- 读帧 ----
    def read(self):
        """等下一帧，返回 ``(True, BGR ndarray)``；超时、断开或已释放返回 ``(False, None)``。"""
        import numpy as np

        if self._session is None:
            return False, None
        if self._device is not None and not self._device.isConnected():
            return False, None
        with self._lock:
            got_new = self._lock.wait_for(
                lambda: self._seq != self._read_seq or self._session is None,
                timeout=READ_TIMEOUT_SECONDS,
            )
            if not got_new or self._session is None or self._latest is None:
                return False, None
            self._read_seq = self._seq
            width, height, stride, data = self._latest
        bgra = np.frombuffer(data, dtype=np.uint8).reshape(height, stride // 4, 4)[:, :width]
        return True, np.ascontiguousarray(bgra[:, :, :3])

    # ---- 属性：画面尺寸由设备决定，这里只读 ----
    def set(self, prop: int, value) -> bool:
        return False

    def get(self, prop: int) -> float:
        with self._lock:
            latest = self._latest
        if prop == _CAP_PROP_FRAME_WIDTH and latest:
            return float(latest[0])
        if prop == _CAP_PROP_FRAME_HEIGHT and latest:
            return float(latest[1])
        if prop == _CAP_PROP_FPS and self._device is not None:
            duration = self._device.activeVideoMinFrameDuration()
            if duration.value:
                return float(duration.timescale) / float(duration.value)
        return 0.0
