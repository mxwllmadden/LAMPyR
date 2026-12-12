"""Main-thread live-rig owner with an acknowledged hardware handoff to tasks."""

import threading
import time


class LiveRuntime:
    def __init__(self, manager, window, *, camera_index=0, backend="auto", report=lambda msg: None):
        self.manager = manager
        self.window = window
        self.options = dict(camera_index=camera_index, backend=backend, output=self.progress)
        self.report = report
        self._condition = threading.Condition()
        self._owner_thread = threading.get_ident()
        self._desired = False
        self._owns_rig = False
        self._closing = False
        self.failed = False
        self.cleanup_error = None
        self.status = "Starting live mode"
        self._latest = {}

    @property
    def owns_rig(self):
        with self._condition:
            return self._owns_rig

    def request_preview(self, enabled):
        with self._condition:
            self._desired = enabled and not self._closing and not self.failed

    def pause_for_hardware(self, timeout=30):
        """Task/calibration worker waits here; it never closes preview hardware."""
        deadline = time.monotonic() + timeout
        with self._condition:
            self._desired = False
            while self._owns_rig:
                if self.cleanup_error:
                    raise RuntimeError(self.cleanup_error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Preview has not released the rig; task startup blocked")
                self._condition.wait(remaining)
            if self._closing:
                raise RuntimeError("Live application is closing; task startup blocked")
            if self.cleanup_error:
                raise RuntimeError(self.cleanup_error)

    def progress(self, text):
        self.status = text
        self.window.show({}, text, paused=False)
        self.window.pump()

    def _assert_owner(self):
        if threading.get_ident() != self._owner_thread:
            raise RuntimeError("Live acquisition/window operations must stay on their owning main thread")

    def _release(self):
        """Stop all live resources, disconnect, clear the window, then acknowledge."""
        errors = []
        self._latest.clear()
        try:
            self.window.show({}, 'PREVIEW PAUSED - releasing the rig', paused=True)
            self.window.pump()
        except Exception:
            pass  # hardware cleanup still takes precedence over a failed display
        rig = self.manager.rig
        if rig is not None:
            for label, operation in (("stop live outputs", rig.stop_live),
                                     ("stop rig", rig.stop), ("disconnect rig", rig.disconnect)):
                try:
                    operation()
                except Exception as error:
                    errors.append(f"{label}: {error}")
        self._latest.clear()
        self.status = "PREVIEW PAUSED - rig released; task/calibration may be running"
        with self._condition:
            if errors:
                self.cleanup_error = "; ".join(errors)
                self.failed = True
                self.status = "PREVIEW ERROR - hardware handoff blocked: " + self.cleanup_error
            else:
                self.cleanup_error = None
                self.manager.connected = False
                self.manager.rig = None
        try:
            self.window.show({}, self.status, paused=True)
            self.window.pump()  # paint the cleared state before allowing task connection
        except Exception as error:
            self.report(f"Preview display failed after hardware cleanup: {error}")
        finally:
            with self._condition:
                if not errors:
                    self._owns_rig = False
                self._condition.notify_all()

    def tick(self):
        self._assert_owner()
        with self._condition:
            enabled = self._desired and not self._closing and not self.failed
        if not enabled:
            if self.owns_rig and not self.cleanup_error:
                self._release()
            return
        try:
            if not self.owns_rig:
                if self.manager.connected:
                    return  # never take another run's connection
                if not self.manager.rig_cls.is_configured(self.manager.config):
                    raise RuntimeError("Configure the rig before entering live mode")
                with self._condition:
                    self._owns_rig = True  # also covers partial startup
                self.manager.rig = None
                self.progress("Connecting rig in live mode")
                self.manager.connect(live=True, **self.options)
                with self._condition:
                    still_wanted = self._desired and not self._closing
                if not still_wanted:
                    self._release()
                    return
            values = self.manager.rig.read_live()
            now = time.monotonic()
            for name, value in values.items():
                if value is not None:
                    self._latest[name] = (now, value)
            visible = {name: value for name, (when, value) in self._latest.items()
                       if now - when < 2}
            waiting = [name for name in values if name not in visible]
            paused = bool(values) and not visible
            if paused:
                self.status = "PREVIEW PAUSED - waiting for frames; still polling"
            elif values:
                self.status = "LIVE MODE - PREVIEW ONLY (not recording)"
                if waiting:
                    self.status += "; waiting: " + ", ".join(map(str, waiting))
                # Keep tiles in registration order when a camera stops sending
                # frames, rather than hiding it and rearranging the other feeds.
                visible = {name: visible.get(name, "Waiting for frames (still polling)")
                           for name in values}
            else:
                self.status = "LIVE MODE - no enabled outputs registered for this rig"
            self.window.show(visible, self.status, paused=paused)
        except Exception as error:
            self.disable(error)

    def disable(self, error):
        """A failed optional viewer must not terminate a behavioral task."""
        self._assert_owner()
        self.failed = True
        self.request_preview(False)
        if self.owns_rig:
            self._release()
        self.status = f"LIVE PREVIEW UNAVAILABLE: {error}"
        self.report(self.status + (f"; cleanup failed: {self.cleanup_error}" if self.cleanup_error else ""))
        try:
            self.window.show({}, self.status, paused=True)
        except Exception:
            pass

    def close(self):
        self._assert_owner()
        with self._condition:
            self._closing = True
            self._desired = False
        if self.owns_rig:
            self._release()
        if self.cleanup_error:
            raise RuntimeError(self.cleanup_error)
