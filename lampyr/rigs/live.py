"""Optional rig live outputs. These never record video or create sessions."""

from collections import deque
from contextlib import contextmanager
import sys
import time


@contextmanager
def _quiet_camera_warnings():
    """Keep native OpenCV warnings from writing over Textual during capture.

    OpenCV's C++ logger bypasses Python/Textual logging. These Python logging
    bindings are optional and differ between builds. Suppression is best-effort
    and must never block acquisition, cleanup, or propagate a logging API error.
    Camera-operation exceptions still propagate normally.
    """
    import cv2

    api = cv2
    if not (callable(getattr(api, 'getLogLevel', None))
            and callable(getattr(api, 'setLogLevel', None))):
        api = getattr(getattr(cv2, 'utils', None), 'logging', None)
    getter = getattr(api, 'getLogLevel', None)
    setter = getattr(api, 'setLogLevel', None)
    previous = None
    if callable(getter) and callable(setter):
        try:
            previous = getter()
            setter(min(previous, 2))  # LOG_LEVEL_ERROR; preserve quieter settings
        except Exception:
            pass
    try:
        yield
    finally:
        if previous is not None:
            try:
                setter(previous)
            except Exception:
                pass


class CameraLiveOutput:
    """Non-recording camera source, read by the viewer on its main thread.

    Opens capture directly on the viewer's main thread. Arduino trigger
    ownership remains with the rig.
    """

    def __init__(self, camera_index=0, backend=None, *, enabled=True):
        self.camera_index = camera_index
        self.backend = backend or ("dshow" if sys.platform == "win32" else "auto")
        self.enabled = enabled
        self.capture = None
        self.last_frame = None
        self._frame_times = deque()
        self.output = lambda message: None

    def start(self):
        import cv2

        self.output(f"Opening live camera {self.camera_index} using {self.backend}")
        self._frame_times.clear()
        self.capture = cv2.VideoCapture()
        api = getattr(cv2, {"auto": "CAP_ANY", "msmf": "CAP_MSMF", "dshow": "CAP_DSHOW"}[self.backend])
        with _quiet_camera_warnings():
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
        with _quiet_camera_warnings():
            ok, frame = self.capture.read()
        if ok and frame is not None:
            import cv2
            now = time.monotonic()
            self.last_frame = now
            self._frame_times.append(now)
            while self._frame_times and self._frame_times[0] < now - 2:
                self._frame_times.popleft()
            span = now - self._frame_times[0]
            fps = (len(self._frame_times) - 1) / span if span > 0 else None
            label = f'Read FPS: {fps:.1f}' if fps is not None else 'Read FPS: --'
            # Temporary preview-only overlay: successful reads, not GUI refresh
            # rate or proof of distinct hardware-triggered exposures.
            frame = frame.copy()
            cv2.rectangle(frame, (4, 4), (220, 38), (0, 0, 0), -1)
            cv2.putText(frame, label, (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                        0.7, (255, 255, 255), 2)
            return frame
        # An empty read is not a terminal failure: hardware-triggered cameras
        # may resume later. Keep capture/trigger ownership and poll next tick.
        return None

    def stop(self):
        if self.capture is not None:
            # Releasing hardware must not depend on optional logging bindings.
            self.capture.release()
            self.capture = None
        self._frame_times.clear()
