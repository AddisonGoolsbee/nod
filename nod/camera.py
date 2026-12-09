import threading

import AVFoundation as av
import CoreMedia
import libdispatch
import numpy as np
import objc
import Quartz
from Foundation import NSObject

HARDWARE_FPS = 15


class _Sink(NSObject, protocols=[objc.protocolNamed("AVCaptureVideoDataOutputSampleBufferDelegate")]):
    def init(self):
        self = objc.super(_Sink, self).init()
        self.cond = threading.Condition()
        self.frame = None
        self.seq = 0
        return self

    def captureOutput_didOutputSampleBuffer_fromConnection_(self, output, sample, connection):
        buf = CoreMedia.CMSampleBufferGetImageBuffer(sample)
        Quartz.CVPixelBufferLockBaseAddress(buf, Quartz.kCVPixelBufferLock_ReadOnly)
        try:
            h = Quartz.CVPixelBufferGetHeight(buf)
            w = Quartz.CVPixelBufferGetWidth(buf)
            stride = Quartz.CVPixelBufferGetBytesPerRow(buf)
            raw = Quartz.CVPixelBufferGetBaseAddress(buf).as_buffer(stride * h)
            frame = np.frombuffer(raw, np.uint8).reshape(h, stride // 4, 4)[:, :w, :3].copy()
        finally:
            Quartz.CVPixelBufferUnlockBaseAddress(buf, Quartz.kCVPixelBufferLock_ReadOnly)
        with self.cond:
            self.frame = frame
            self.seq += 1
            self.cond.notify_all()


class Camera:
    """Native AVFoundation capture at the camera's lowest frame rate. Frames are BGR uint8."""

    def __init__(self, index: int, width: int, height: int) -> None:
        devices = av.AVCaptureDevice.devicesWithMediaType_(av.AVMediaTypeVideo)
        if index >= len(devices):
            names = [d.localizedName() for d in devices]
            raise SystemExit(f"camera {index} not found; cameras: {names}")
        self.device = devices[index]
        device_input, err = av.AVCaptureDeviceInput.deviceInputWithDevice_error_(self.device, None)
        if device_input is None:
            raise SystemExit(f"cannot open camera {self.device.localizedName()}: {err}")

        output = av.AVCaptureVideoDataOutput.alloc().init()
        output.setVideoSettings_(
            {
                Quartz.kCVPixelBufferPixelFormatTypeKey: Quartz.kCVPixelFormatType_32BGRA,
                Quartz.kCVPixelBufferWidthKey: width,
                Quartz.kCVPixelBufferHeightKey: height,
            }
        )
        output.setAlwaysDiscardsLateVideoFrames_(True)
        self._sink = _Sink.alloc().init()
        self._queue = libdispatch.dispatch_queue_create(b"nod.camera", None)
        output.setSampleBufferDelegate_queue_(self._sink, self._queue)

        self.session = av.AVCaptureSession.alloc().init()
        self.session.setSessionPreset_(av.AVCaptureSessionPreset640x480)
        self.session.addInput_(device_input)
        self.session.addOutput_(output)
        self._seen = 0
        self.start()

    @property
    def running(self) -> bool:
        return bool(self.session.isRunning())

    def start(self) -> None:
        self.session.startRunning()
        ok, err = self.device.lockForConfiguration_(None)
        if not ok:
            print(f"warning: could not lower the camera to {HARDWARE_FPS} fps ({err}); capture runs at the camera default", flush=True)
        else:
            duration = CoreMedia.CMTimeMake(1, HARDWARE_FPS)
            self.device.setActiveVideoMinFrameDuration_(duration)
            self.device.setActiveVideoMaxFrameDuration_(duration)
            self.device.unlockForConfiguration()

    def read(self, timeout: float = 3.0) -> np.ndarray:
        with self._sink.cond:
            if not self._sink.cond.wait_for(lambda: self._sink.seq > self._seen, timeout):
                raise SystemExit("camera stopped delivering frames")
            self._seen = self._sink.seq
            return self._sink.frame

    def stop(self) -> None:
        self.session.stopRunning()

    def close(self) -> None:
        self.stop()
