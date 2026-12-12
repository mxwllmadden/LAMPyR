"""Optional rig live outputs. These never record video or create sessions."""

import sys
import time


class CameraLiveOutput:
    """Non-recording camera source, read by the viewer on its main thread.

    Opens capture directly on the viewer's main thread. Arduino trigger
    ownership remains with the rig.
    """

    def __init__(self, camera_index=0, backend=None, *, enabled=True):
        self.camera_index = camera_index
        self.backend = backend or ("msmf" if sys.platform == "win32" else "auto")
        self.enabled = enabled
        self.capture = None
        self.last_frame = None
        self.output = lambda message: None

    def start(self):
        import cv2

        self.output(f"Opening live camera {self.camera_index} using {self.backend}")
        self.capture = cv2.VideoCapture()
        api = getattr(cv2, {"auto": "CAP_ANY", "msmf": "CAP_MSMF", "dshow": "CAP_DSHOW"}[self.backend])
        if not self.capture.open(self.camera_index, api):
            raise RuntimeError(f"Could not open camera {self.camera_index} using {self.backend}")
        self.output("Setting live camera width to 640")
        self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        self.output("Setting live camera height to 480")
        self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        self.output("Reading hardware-triggered preview frames")
        self.last_frame = time.monotonic()

    def read(self):
        if self.capture is None:
            return None
        ok, frame = self.capture.read()
        if ok and frame is not None:
            self.last_frame = time.monotonic()
            return frame
        if time.monotonic() - self.last_frame >= 5:
            raise RuntimeError("No preview frames for 5s; check Arduino triggering, camera, and backend")
        return None

    def stop(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None
