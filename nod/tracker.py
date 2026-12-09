import math
import time
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

from .camera import Camera

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "face_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task"


# Your left and right, as MediaPipe numbers them: corner, top, top, corner, bottom, bottom.
LEFT_EYE = (362, 385, 387, 263, 373, 380)
RIGHT_EYE = (33, 160, 158, 133, 153, 144)


def eye_aspect_ratio(pts: np.ndarray, idx: tuple[int, ...]) -> float:
    p1, p2, p3, p4, p5, p6 = (pts[i] for i in idx)
    return float((np.linalg.norm(p2 - p6) + np.linalg.norm(p3 - p5)) / (2 * np.linalg.norm(p1 - p4)))


def pose_from_matrix(m: np.ndarray) -> dict[str, float]:
    """Degrees, decomposed yaw then pitch then roll (R = Ry Rx Rz) so a head turn does not show up as roll."""
    r = m[:3, :3]
    return {
        "pitch": math.degrees(math.asin(np.clip(-r[1, 2], -1, 1))),
        "yaw": -math.degrees(math.atan2(r[0, 2], r[2, 2])),
        "roll": math.degrees(math.atan2(-r[1, 0], r[1, 1])),
    }


def ensure_camera_access() -> None:
    import threading

    import AVFoundation as av

    status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo)
    if status == av.AVAuthorizationStatusNotDetermined:
        answered = threading.Event()
        granted = []

        def done(ok):
            granted.append(ok)
            answered.set()

        av.AVCaptureDevice.requestAccessForMediaType_completionHandler_(av.AVMediaTypeVideo, done)
        answered.wait()
        status = av.AVAuthorizationStatusAuthorized if granted[0] else av.AVAuthorizationStatusDenied
    if status != av.AVAuthorizationStatusAuthorized:
        raise SystemExit("Camera access denied: enable Nod in System Settings > Privacy & Security > Camera, then nod start")


class Tracker:
    def __init__(self, camera: int, width: int, height: int) -> None:
        if not MODEL_PATH.exists():
            raise SystemExit(f"missing {MODEL_PATH}\ndownload it with: curl -sSLo {MODEL_PATH} {MODEL_URL}")
        ensure_camera_access()
        self.camera = Camera(camera, width, height)
        options = vision.FaceLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(MODEL_PATH)),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            output_face_blendshapes=True,
            output_facial_transformation_matrixes=True,
        )
        self.landmarker = vision.FaceLandmarker.create_from_options(options)
        self._last_ms = -1

    def read(self) -> tuple[float, np.ndarray, dict[str, float] | None]:
        frame = self.camera.read()
        t = time.monotonic()
        ms = max(self._last_ms + 1, int(t * 1000))
        self._last_ms = ms
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        result = self.landmarker.detect_for_video(image, ms)
        if not result.face_landmarks:
            return t, frame, None
        signals = {c.category_name: c.score for c in result.face_blendshapes[0] if not c.category_name.startswith("_")}
        h, w = frame.shape[:2]
        pts = np.array([(p.x * w, p.y * h, p.z * w) for p in result.face_landmarks[0]])
        signals["earLeft"] = eye_aspect_ratio(pts, LEFT_EYE)
        signals["earRight"] = eye_aspect_ratio(pts, RIGHT_EYE)
        signals.update(pose_from_matrix(np.asarray(result.facial_transformation_matrixes[0])))
        return t, frame, signals

    def close(self) -> None:
        self.landmarker.close()
        self.camera.close()
