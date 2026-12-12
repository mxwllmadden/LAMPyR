"""Windows live-mode launcher: OpenCV/capture main thread, Textual UI thread.

There are no subprocesses, capture workers, pipes or task-video forwarding.
The normal `go` launcher remains independent.
"""

import sys
import threading

from textual import on
from textual.events import Mount
from textual.message import Message

from lampyr.ui.textual_tui.app import LampyrApp, RunScreen, CalibrationScreen
from lampyr.ui.textual_live_tui.runtime import LiveRuntime
from lampyr.ui.textual_live_tui.window import LiveWindow
from lampyr.ui.textual_live_tui.displays import find_live_displays


class LiveLampyrApp(LampyrApp):
    def __init__(self):
        self.live_runtime = None
        super().__init__()

    class LiveNotice(Message):
        def __init__(self, text):
            super().__init__()
            self.text = text

    def on_mount(self, event: Mount):
        event.prevent_default()  # invoke the standard menu/heartbeat setup once
        super().on_mount()
        self._sync_live()
        self.set_interval(0.1, self._sync_live)

    def _sync_live(self):
        runtime = self.live_runtime
        busy = any(isinstance(screen, (RunScreen, CalibrationScreen)) for screen in self.screen_stack)
        runtime.request_preview(not busy and (
            not self.lampyr.rigmanager.connected or runtime.owns_rig))

    def before_rig_use(self):
        self.live_runtime.pause_for_hardware()

    def can_replace_idle_rig(self):
        return self.live_runtime.owns_rig and self.live_runtime.cleanup_error is None

    def hardware_work_active(self):
        return any(
            isinstance(screen, CalibrationScreen)
            or (isinstance(screen, RunScreen) and screen._thread is not None and screen._thread.is_alive())
            for screen in self.screen_stack)

    async def action_quit(self):
        if self.hardware_work_active():
            self.notify('Use ABORT / finish calibration and return to the menu before quitting.',
                        severity='warning', timeout=10)
            return
        await super().action_quit()

    @on(LiveNotice)
    def on_live_notice(self, event):
        self.notify(event.text, severity="error", timeout=20)


def run_live(*, camera_index=0, backend="dshow"):
    # WindowsDriver supports a UI-thread event loop. LinuxDriver installs signal
    # handlers and cannot run in a worker thread; do not silently pretend it can.
    if sys.platform != "win32":
        raise RuntimeError("lampyr live currently requires Windows; lampyr go remains available")
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Launch lampyr live from the main thread")

    # Capture Windows Terminal's monitor before OpenCV steals foreground focus.
    displays = find_live_displays()
    app = LiveLampyrApp()
    window = LiveWindow(monitor_bounds=displays.preview_bounds,
                        restore_focus=displays.focus_tui)
    runtime = LiveRuntime(
        app.lampyr.rigmanager, window, camera_index=camera_index, backend=backend,
        report=lambda text: app.post_message(app.LiveNotice(text)),
    )
    app.live_runtime = runtime
    finished = threading.Event()
    errors = []

    def run_tui():
        try:
            app.run()
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    ui = threading.Thread(target=run_tui, name="lampyr-live-tui", daemon=True)
    original_error = None
    cleanup_errors = []
    stop_touch_bridge = None
    try:
        window.open()  # GUI validation before any hardware is connected
        if displays.preview_bounds is not None:
            # Reuse go's touch conversion, but never cover the preview monitor.
            from lampyr.ui.click_cli.app import _start_touch_mouse_bridge
            stop_touch_bridge = _start_touch_mouse_bridge(bounds=displays.tui_bounds)
        ui.start()
        display_available = True
        while not finished.is_set():
            try:
                if display_available:
                    try:
                        runtime.tick()
                        window.pump()
                    except Exception as error:
                        runtime.disable(error)
                        try:
                            window.close()
                        except Exception:
                            pass
                        display_available = False
                else:
                    finished.wait(0.05)  # TUI/tasks remain usable without the optional window
            except KeyboardInterrupt:
                if app.hardware_work_active():
                    app.post_message(app.LiveNotice('Use ABORT / finish calibration before quitting.'))
                else:
                    raise
    except BaseException as error:
        original_error = error
    finally:
        try:
            runtime.close()
        except Exception as error:
            cleanup_errors.append(str(error))
        if ui.ident is not None:
            app.exit()
            ui.join(timeout=5)
            if ui.is_alive():
                cleanup_errors.append("TUI did not shut down within 5 seconds")
        try:
            window.close()
        except Exception as error:
            cleanup_errors.append(str(error))
        if stop_touch_bridge is not None:
            try:
                stop_touch_bridge()
            except Exception as error:
                cleanup_errors.append(str(error))
    if original_error is not None:
        if cleanup_errors:
            raise RuntimeError(f"{original_error}; cleanup errors: {'; '.join(cleanup_errors)}") from original_error
        raise original_error
    if cleanup_errors:
        raise RuntimeError("Live cleanup errors: " + "; ".join(cleanup_errors))
    if errors:
        raise errors[0]
