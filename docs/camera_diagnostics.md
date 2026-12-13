# DirectShow recording diagnostics

`CameraInterface_Arducam` records diagnostic reports alongside video frame times.
It rejects successfully returned frames when `read()` took **998 ms or longer**,
logging them instead of writing them to the AVI. This does not change the
`lampyr go` launcher, live preview, the legacy MSMF interface, triggering,
capture settings, retry cooldown, or the XVID writer. It does not compare images
or automatically reopen a camera.

All durations use a monotonic performance clock. Unix timestamps provide
alignment with Arduino reports and other cameras; they are host timestamps,
not sensor exposure times. Existing `cam_frame_times.unix_time` stays the time
**before** `read()`, with the same `unix_time` / `frame_num` columns as before.

## Session HDF5 reports

The normal rig dump includes the reports below. When multiple interfaces use a
report name, the rig prefixes later ones with the interface name, just as for
`Arducam1_cam_frame_times`. Every diagnostic row also includes `camera_index`.

### `cam_slow_operations`

One row for each completed operation lasting **100 ms or longer**:

- `unix_time`, `completed_unix_time`: start and completion on the host.
- `frame_num`: frame being processed, or the next frame index on a failed read.
- `operation_code`: `1` = camera read; `2` = grayscale conversion/resizing;
  `3` = video writer call.
- `duration_ms`: elapsed time for that operation, including any time the thread
  was descheduled. It is not a measurement of CPU execution time alone.
- `read_ok`: raw read return flag (`0` / `1`); `-1` for non-read operations.
- `frame_present`: whether read returned a non-None frame (`0` / `1`); `-1`
  for non-read operations.

A successful-looking read that blocks for a second is logged here, even if no
`cam_read_dropouts` entry is produced. A call that never returns cannot emit a
completed-operation row; inspect worker state / active operation in JSON too.

### `cam_rejected_reads`

One row per otherwise successful read rejected by the **>= 998 ms** cutoff:
`unix_time`, `completed_unix_time`, `frame_num`, `duration_ms`, `cutoff_ms`,
`read_ok`, and `frame_present`. The common `camera_index` column identifies the
camera. The duration is the same monotonic measurement used by
`cam_slow_operations`, excluding diagnostic logging after the read returns.

Rejections do not write video, add `cam_frame_times` rows, or increment the
recorded frame index. Polling continues with the normal cooldown. Raw failed
reads retain their existing dropout handling and are not double-counted as
rejections. This report is created only on the first rejection.

At 20 Hz this is nearly twenty trigger intervals, but it is still a heuristic:
a late genuine frame can be rejected, and an invalid fast return can pass.
This rule does not prove exposure identity, enforce one frame per pulse, recover
a stalled device, or impose a timeout on a blocked native call.

### `cam_timing_summary`

One row approximately every **10 seconds**, plus a final partial window when
the recording worker exits:

- `unix_time`, `window_start_unix_time`, `window_seconds`, `frame_num`.
- `read_attempts`, `read_successes`, `read_failures`, `read_rejections`,
  `frames_written`.
- `read_ms_total`, `read_ms_max`.
- `process_ms_total`, `process_ms_max`.
- `write_ms_total`, `write_ms_max`.
- `read_start_interval_ms_max`: largest interval between successive read
  attempts, including writing, housekeeping, sleep, and scheduling delays.

Counters are per window, not cumulative. A read attempt counts as successful
when the raw flag is true and the frame is non-None, **including** slow reads
that were rejected. `read_rejections` is the subset of those successes excluded
by the cutoff; it is separate from raw `read_failures`. `frames_written` counts
writer calls that returned without raising; OpenCV's writer does not acknowledge
individual frames reaching disk. Counts do not verify unique sensor exposures.
Summaries are emitted by the recording worker, not a watchdog: a blocked worker
cannot produce summaries until it returns or raises.

### `cam_worker_events`

Rows contain `unix_time`, `frame_num`, `event_code`, `operation_code`, and
`operation_elapsed_ms` (zero if no operation is in flight).

| Event code | Meaning |
|---|---|
| 1 | Worker started |
| 2 | Stop requested |
| 3 | Worker still alive after the existing two-second join timeout |
| 4 | Worker exited, including an exceptional exit |
| 5 | Worker raised an exception |

Exception details and traceback are stored in JSON, not string HDF5 arrays.
Existing `cam_read_dropouts` still records only the onset of a failed-read run.
Fast repeated failures are counted in summaries rather than logged individually.

## Session JSON

Each camera's `rigproperties` entry retains its existing fields and adds
`CAMERA_INDEX` and `DIAGNOSTICS`:

- `capture`: OpenCV version/module location, backend name, and best-effort
  read-only capture properties (`FOURCC`, decoded `fourcc_text`, nominal `FPS`,
  dimensions, format/conversion settings, and exposure settings). Missing,
  unsupported, or zero-valued properties must not be treated as authoritative.
  Capture FOURCC is separate from the XVID output codec; nominal FPS is not
  measured delivery FPS.
- `totals`: cumulative counters/maxima using the summary field names.
- `worker_state`, `worker_alive`, `worker_error`: state and any exception,
  including type, message, operation code, and traceback.
- `active_operation`: operation start, frame index, and elapsed time if a call
  remains unresolved at dump time. It is also retained on an exceptional exit;
  check `worker_alive` before interpreting it as a currently executing call.
- Thresholds (including `read_reject_cutoff_ms`), operation/event code maps,
  and `frame_timestamp_reference`.

Reports and JSON diagnostics are saved through the normal session persistence
path. They are not a separately flushed crash log; forcibly killing the process
can lose unsaved diagnostics. Native crashes cannot be caught as Python thread
exceptions. If the worker is still alive after the two-second join timeout,
shutdown raises without releasing its capture/writer or dropping the worker
reference. Failed manager cleanup blocks another connection. This does not
cancel a blocked native call.

## Interpreting a slowdown

- Long reads with short writes: investigate capture delivery, USB, camera,
  trigger wiring, and the OpenCV/driver version.
- Long writes: investigate encoding, CPU contention, and storage.
- Long processing: investigate conversion/resizing and host contention.
- Long read-start intervals without long individual operations: investigate
  scheduling and work between operations.
- Worker exception/exit: inspect its traceback instead of assuming a device
  stopped producing frames.

These diagnostics locate where progress stops; they do not establish the root
cause of a hardware or driver fault by themselves.
