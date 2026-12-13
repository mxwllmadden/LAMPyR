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
    ownership remains with the rig. After the first accepted frame, sustained
    outages trigger capture-only reconnects with no attempt limit. Waits span read() ticks;
    native capture operations remain synchronous on the owning thread.
    """

    _READ_REJECT_CUTOFF_MS = 998.0
    _RECONNECT_STALL_S = 3.0
    _RECONNECT_BACKOFF_S = 5.0
    _RECONNECT_SETTLE_S = 1.0

    def __init__(self, camera_index=0, backend=None, *, enabled=True):
        self.camera_index = camera_index
        self.backend = backend or ("dshow" if sys.platform == "win32" else "auto")
        self.enabled = enabled
        self.capture = None
        self.last_frame = None
        self._frame_times = deque()
        self.output = lambda message: None
        self._has_frame = False
        self._probe_started = None
        self._reconnect_attempts = 0
        self._reconnect_phase = None
        self._reconnect_due = None

    def start(self):
        self._frame_times.clear()
        self._has_frame = False
        self._reconnect_attempts = 0
        self._reconnect_phase = None
        self._reconnect_due = None
        self._open_capture()
        self.last_frame = time.monotonic()
        self._probe_started = self.last_frame

    def _open_capture(self):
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

    def _advance_reconnect(self, now):
        # Never sleep on the viewer thread: other outputs and UI ticks must keep
        # running during backoff/settle. Only native release/open can block here.
        if now < self._reconnect_due:
            return
        if self._reconnect_phase == 'release':
            if self.capture is not None:
                self.capture.release()
                self.capture = None
            self._reconnect_phase = 'open'
            self._reconnect_due = time.monotonic() + self._RECONNECT_SETTLE_S
            return
        try:
            self._open_capture()
        except Exception as error:
            # A failed cleanup must propagate, not permit another open while an
            # old handle may still own the device.
            if self.capture is not None:
                self.capture.release()
                self.capture = None
            self.output(
                f'Live camera {self.camera_index} reopen failed '
                f'(attempt {self._reconnect_attempts}): '
                f'{type(error).__name__}: {error}')
        else:
            self.output(
                f'Live camera {self.camera_index} reopened; waiting for an accepted frame')
        self._reconnect_phase = None
        self._reconnect_due = None
        self._probe_started = time.monotonic()

    def read(self):
        now = time.monotonic()
        if self._reconnect_phase is not None:
            self._advance_reconnect(now)
            return None
        if (self._has_frame and now - self._probe_started >= self._RECONNECT_STALL_S):
            self._reconnect_attempts += 1
            self._frame_times.clear()
            self._reconnect_phase = 'release'
            self._reconnect_due = now + (
                self._RECONNECT_BACKOFF_S if self._reconnect_attempts > 1 else 0.0)
            self.output(
                f'Live camera {self.camera_index} stalled; reconnect attempt '
                f'{self._reconnect_attempts}')
            self._advance_reconnect(now)
            return None
        if self.capture is None:
            return None
        with _quiet_camera_warnings():
            read_started = time.monotonic()
            ok, frame = self.capture.read()
            now = time.monotonic()
        if (ok and frame is not None
                and (now - read_started) * 1000 < self._READ_REJECT_CUTOFF_MS):
            import cv2
            self.last_frame = now
            self._probe_started = now
            self._has_frame = True
            if self._reconnect_attempts:
                self.output(f'Live camera {self.camera_index} recovered')
                self._reconnect_attempts = 0
            self._frame_times.append(now)
            while self._frame_times and self._frame_times[0] < now - 2:
                self._frame_times.popleft()
            span = now - self._frame_times[0]
            fps = (len(self._frame_times) - 1) / span if span > 0 else None
            label = f'Read FPS: {fps:.1f}' if fps is not None else 'Read FPS: --'
            # Accepted reads, not GUI refresh rate or proof of distinct
            # hardware-triggered exposures. Slow, timeout-like reads are omitted.
            frame = frame.copy()
            cv2.rectangle(frame, (4, 4), (220, 38), (0, 0, 0), -1)
            cv2.putText(frame, label, (12, 28), cv2.FONT_HERSHEY_SIMPLEX,
                        0.7, (255, 255, 255), 2)
            return frame
        # Failed and timeout-like reads do not refresh last_frame or the outage
        # timer. Poll again; reconnect only after a sustained, post-start outage.
        return None

    def stop(self):
        # Cancel pending retries even when capture is None during the settle wait.
        self._reconnect_phase = None
        self._reconnect_due = None
        self._has_frame = False
        self._probe_started = None
        self._reconnect_attempts = 0
        if self.capture is not None:
            # Releasing hardware must not depend on optional logging bindings.
            self.capture.release()
            self.capture = None
        self._frame_times.clear()
