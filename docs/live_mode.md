# `lampyr live`: idle rig preview alongside the TUI

`lampyr go` retains its normal workflows. This opt-in launcher adds an
automatically opened live-output window alongside that TUI:

```bat
lampyr live
lampyr live --camera-index 0 --backend dshow
```

Windows defaults to camera 0 / DirectShow (`dshow`). Use `--camera-index` for
another device and try `--backend msmf` or `--backend auto` if needed.
GUI-enabled OpenCV is required.
This launcher currently
supports **Windows only**: OpenCV capture/window operations run on the main thread,
and Textual's Windows driver runs on a UI thread. The Linux Textual driver installs
main-thread signal handlers and is not supported by this arrangement.

There are **no subprocesses, capture workers, video IPC, fake mouse sessions, or
task-video forwarding**. It uses a single rig manager, enables Arduino triggering
before camera startup, and opens capture directly on the main thread.
With two monitors, the touch-to-mouse overlay covers **only the TUI monitor**,
and the OpenCV preview opens **fullscreen on the other monitor**. Launch from a
focused Windows Terminal already on the intended TUI monitor: the launcher uses
that foreground window, not Windows Terminal's hidden console handle. Placement
is fixed at launch; restart after moving the terminal or changing the displays.
The launcher does not toggle the terminal's fullscreen state; use F11 if desired.
With more than two monitors, preview prefers the primary display if it is not the
TUI display, otherwise the first other display in desktop-coordinate order.
With only one monitor, preview stays windowed and no touch overlay is installed;
use mouse/keyboard in that fallback mode. The live overlay is removed on exit.

## Behavior

- The existing main menu is unchanged; there is no preview button.
- While idle, the configured rig connects and enters live mode. BanditRig enables
  the Arduino trigger **before** opening its non-recording camera output.
- The window displays each enabled output in a labeled tile. Currently BanditRig
  provides a camera image; other rig outputs can supply images or text/numbers.
- Before a manual task, automation, or calibration can use hardware, its worker
  requests a handoff. The main thread stops live outputs, disables triggering,
  stops/disconnects the preview rig, clears the window, and paints **PREVIEW
  PAUSED - NO LIVE IMAGES**. Only then is the worker allowed to connect its rig.
- The window stays paused/cleared for the whole run/calibration screen. **It does
  not display task-camera frames.** Tasks retain their normal recording code.
- Returning to the menu resumes preview with a fresh rig instance.
- Exiting the TUI stops preview and closes its window. Closing only the native
  preview window recreates it on the same monitor, fullscreen in dual-monitor
  mode; it must not terminate a running task. Use the TUI's
  **QUIT** control. During a task, use **ABORT** and return to the menu first.

Calibration confirmation does not use hardware, so preview can run while that
confirmation waits. Calibration freshness is still required for normal tasks,
not for camera preview. Normal TUI heartbeat and automation schedules remain
active; the preview's idle connection can be safely handed off to automation.

## Dream Team / RunningArousalRig

The configured Dream Team plugin exposes three labeled camera previews:
`camera_0`, `camera_1`, and `camera_2`. Run `lampyr live` with that rig selected;
the default device indices are **0, 1, 2**. `--camera-index` is the first of three
consecutive indices for this rig (for example, `--camera-index 1` uses 1, 2, 3).
`--backend` applies to all three preview devices.

The rig is constructed normally in both modes. Live connections call
`start_live()` instead of `start()`: only the serial monitor, shared Arduino
trigger, and three non-recording camera outputs are started. The task's recording
camera interfaces and audio interface remain dormant. The shared trigger is
enabled before opening preview cameras and disabled before releasing them.
Normal task connections still start the original recording/audio interfaces.
Preview device overrides do not change task recording device indices.

## Rig API

Every rig has a separate `live_outputs` registry, inactive during ordinary rig
startup and excluded from session dumps:

```python
self.register_live_output("camera", CameraLiveOutput())
```

An output supplies:

- `enabled`: optional boolean, defaults to true; sampled on live-mode entry.
- `start()`: acquire any preview-only resources.
- `read()`: return an image array, text/number, or `None` for no fresh value.
- `stop()`: release resources; should be idempotent and support partial startup.

Startup paths are mutually exclusive:

```python
manager.connect()                    # construct rig, then rig.start()
manager.connect(live=True, **options) # construct rig, then rig.start_live(**options)
```

There is no separate construction-mode flag, and normal `start()` is never called
first for live connections. A rig's `start_live()` starts only its required live
hardware, then calls the base implementation to recruit enabled outputs. Both
BanditRig and RunningArousalRig start their serial monitor and enable the Arduino
camera trigger before opening preview capture. Do not call normal `start()` before
`start_live()` on a recording rig.

`rig.read_live()` reads recruited outputs; `rig.stop_live()` closes them. No camera
writer or behavioral Session is created. Normal tasks do not recruit live outputs
automatically.

The generic registry is intentionally separate from recording interfaces and
components. Registering an output must not open a device; for example BanditRig's
camera output remains dormant in `lampyr go` and ordinary tasks.
Rig subclasses overriding normal stop/disconnect lifecycle methods should also
release their live resources; the live runtime explicitly attempts all three
cleanup stages even after an earlier stage fails.

## Failures and limitations

An isolated empty camera read does **not** disable preview or release the rig.
`CameraLiveOutput` also rejects otherwise successful reads lasting **998 ms or
longer**, so timeout-like returns do not refresh the display, FPS, or outage
timer. This is a heuristic, not proof of a fresh sensor exposure.

After at least one accepted frame, **3 seconds without an accepted frame** starts
capture-only recovery on the same viewer thread:

- Release capture, allow **1 second** to settle, then reopen the same index and
  configured backend, restoring the preview's 640 x 480 settings.
- Retry **without an attempt limit** until recovery or preview stops. After each
  reopen (successful or not), allow a fresh 3-second frame window; wait an
  additional **5 seconds** before each subsequent release/reopen. Only an
  accepted frame resets the attempt counter; an open handle alone is not recovery.
- Report attempts, reopen errors, and recovery through the preview status
  callback. There is no retry-exhaustion error. Cleanup failures and other source
  exceptions still use the preview-error handling below. Preview creates no
  session diagnostic reports.

Settle/backoff waits span preview ticks rather than sleeping on the UI thread,
so other outputs can still update. `stop()` cancels pending retries, including
when no capture exists during settling. No trigger commands, recording
interfaces, or rig lifecycle are changed. A camera that never supplies its first
accepted frame continues polling without reconnecting. Reopening an index after
USB re-enumeration does not guarantee the same physical camera.

Once all displayed values are stale (two seconds), the window clears and shows
**PREVIEW PAUSED - waiting for frames; still polling**. Accepted frames resume the
display automatically. If only one output stalls, other fresh outputs remain
visible and its labeled tile shows **Waiting for frames (still polling)** instead
of disappearing/rearranging the layout. These existing labels also cover
reconnect waits. Task/calibration handoff still stops preview and releases
hardware as usual, even when frames are absent.

During preview capture operations, native OpenCV warnings are suppressed so they
do not overwrite the TUI. Native errors and Python exceptions remain enabled;
the original OpenCV log level is restored after each operation, including when
it raises. Ordinary task recording logging is unchanged.

An actual preview source exception (rather than an empty read) stops preview and
reports the failure in the TUI/window. If cleanup succeeded, tasks can still run
without preview. Restart `lampyr live` to retry after such an error. A display
failure alone disables the optional window rather than intentionally terminating
a behavioral task.

A hardware cleanup failure blocks handoff. The run screen must not call
`Lampyr.close()` or save a session when it never acquired hardware access.
A task waiting more than 30 seconds for preview to release the rig fails safely
instead of opening another capture/serial connection.

Native OpenCV camera opening and frame reads are synchronous
and may block inside a faulty driver. In particular, MSMF can wait about ten
seconds for a missing frame; one stalled camera delays the other preview feeds
because all are read on the main thread. DirectShow is now the Windows default
and avoids the stale/repeated delivery seen with MSMF on the Arducam OV9281 rigs,
but it can block too; suppressing warnings alone does not cure the delay. Try
`lampyr live --backend msmf` after safely quitting the current instance if
directshow misbehaves. Neither the window nor Python can promise a hard camera-driver timeout. Task startup remains blocked until preview actually
releases the hardware. Do not use these Python-thread tests as a substitute for
checking the combined TUI/window on the physical rig.
