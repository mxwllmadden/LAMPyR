# -*- coding: utf-8 -*-
"""
Created on Tue Jun 23 12:52:15 2026

@author: mm4114
"""

from lampyr.rigs.abstract import AbstractInterface, InterfaceData
import numpy as np
import threading
import time

class PsychToolboxAudioInterface(AbstractInterface):
    """Play registered NumPy waveforms with Psychtoolbox PsychPortAudio."""

    def setup(self, samplerate=48000, deviceid=None, latencyclass=1):
        if type(samplerate) is not int or samplerate <= 0:
            raise ValueError("samplerate must be a positive integer")
        self.samplerate = samplerate
        self.deviceid = deviceid
        self.latencyclass = latencyclass
        self.sounds = {}
        self.sound_files = {}
        self._psychtoolbox = None
        self._audio_handle = None
        self._playing = False
        self.data = InterfaceData(report_values=[])

    def start(self):
        if self._audio_handle is not None:
            return
        import psychtoolbox.audio as pta

        self._psychtoolbox = pta
        deviceid = [] if self.deviceid is None else self.deviceid
        self._audio_handle = pta.PsychPortAudio(
            'Open', deviceid, 1, self.latencyclass, self.samplerate, 2)
        # Unity gain for this stream; does not change the OS/device volume.
        pta.PsychPortAudio('Volume', self._audio_handle, 1.0)

    def stop(self):
        if self._audio_handle is not None and self._playing:
            self._psychtoolbox.PsychPortAudio('Stop', self._audio_handle)
        self._playing = False

    def createsound(self, id, sound, *, save_wav=True):
        """Register a waveform, optionally saving a PCM WAV as session data.

        Waveforms must be NumPy arrays with shape ``(frames,)`` or
        ``(frames, channels)`` (one or two channels), finite samples in
        ``[-1, 1]``, and use this interface's configured sample rate.
        With ``save_wav=False``, register playback only: no file is created
        or registered. Return the WAV path if saved, otherwise None.
        """
        if id in self.sounds:
            raise ValueError(f"Sound id {id!r} is already registered")
        channels = 1 if sound.ndim == 1 else sound.shape[1]
        waveform = np.ascontiguousarray(sound, dtype=np.float32)
        filepath = None
        if save_wav:
            # The data manager moves this WAV into session storage.
            import os
            import tempfile
            import wave
            from lampyr.primatives import uniqueid

            sound_file_id = uniqueid("CustomSound", id)
            filename = f"{sound_file_id}.wav"
            filepath = os.path.join(tempfile.gettempdir(), filename)
            pcm = np.where(waveform < 0, waveform * 32768, waveform * 32767)
            pcm = np.asarray(np.rint(pcm), dtype="<i2")
            with wave.open(filepath, "wb") as wav_file:
                wav_file.setnchannels(channels)
                wav_file.setsampwidth(2)
                wav_file.setframerate(self.samplerate)
                wav_file.writeframes(pcm.tobytes())

        # Store the playback buffer in PsychPortAudio's frames x channels
        # format. Mono sounds are duplicated across the interface's stereo
        # output; the saved WAV retains its original channel count.
        playback_waveform = (
            np.repeat(waveform[:, np.newaxis], 2, axis=1)
            if waveform.ndim == 1 else waveform
        )
        self.sounds[id] = np.ascontiguousarray(playback_waveform, dtype=np.float32)
        if save_wav:
            self.sound_files[id] = filepath
            self.register_extendeddatafile(filepath, "custom_sound")
        return filepath

    def playsound(self, id):
        """Start nonblocking playback of a registered sound."""
        try:
            buffer = self.sounds[id]
        except KeyError:
            raise KeyError(f"No sound registered with id {id!r}") from None
        if self._audio_handle is None:
            self.start()

        self.stop()
        self._psychtoolbox.PsychPortAudio(
            'FillBuffer', self._audio_handle, buffer)
        self._psychtoolbox.PsychPortAudio('Start', self._audio_handle, 1, 0, 0)
        self._playing = True

    def disconnect(self):
        if self._audio_handle is not None:
            self.stop()
            self._psychtoolbox.PsychPortAudio('Close', self._audio_handle)
        self._audio_handle = None
        self._psychtoolbox = None
        self._playing = False

    def dump(self):
        return {
            "SAMPLERATE": self.samplerate,
            "SOUNDS": list(self.sounds),
        }


# Retain the old name as a compatibility alias; playback now uses Psychtoolbox.
SoundDeviceInterface = PsychToolboxAudioInterface


class SerialInterface_ArduinoTRV(AbstractInterface):
    def setup(self, baud=115200, timeout=1):
        self.baud = baud
        self.timeout = timeout
        self._find_device()
        self.data = InterfaceData(
            ['arduino_time', 'unix_time', 'report_value'])
        self.abort_flag = False
        self.stop_flag = False
        self.thread = None

    def _find_device(self):
        from serial.tools import list_ports
        import serial
        """
        Scan COM ports for an Arduino and open the first one found.

        Raises
        ------
        RuntimeError
            If no Arduino is found in the list of available serial ports.
        """
        ports = list_ports.comports()
        ports = [p for p in ports if 'Arduino' in p.description]
        if not ports:
            raise RuntimeError(
                'No Arduino device found. Check USB connection.')
        port = ports[0]
        self.ser = serial.Serial(port.device, self.baud, timeout=self.timeout)
        time.sleep(2)
        self.ser.reset_input_buffer()
        self.ser.flush()

    def start(self):
        if self.thread is not None:
            self.stop_flag = False
            return
        self.thread = threading.Thread(target=self.listen, daemon=True)
        self.thread.start()
        time.sleep(2)
            

    def listen(self):
        """
        Background thread target: continuously read from the serial port.

        Resets the input buffer, then loops calling :meth:`_readserial` until
        the abort flag is set.  Resets the abort flag on exit.
        """
        time.sleep(1)
        self.ser.reset_input_buffer()
        self.ser.flush()
        while not self.abort_flag:
            while not self.stop_flag:
                try:
                    self._readserial()
                except Exception as error:
                    print(f'WARNING! Unknown serial read error occurred. {error}')
                time.sleep(0.001)
            time.sleep(0.001)

        self.abort_flag = False

    def _readserial(self):
        """
        Drain the serial buffer and store all valid incoming lines.

        Parses each line as ``arduino_timestamp<TAB>event_type<TAB>value``.
        Malformed lines and unicode errors are printed as warnings.  All
        successfully parsed entries are logged into the interface data object.

        Returns
        -------
        list of tuple
            Newly parsed ``(unix_time, [arduino_time, event_type, value])``
            entries from this read cycle.
        """
        responses = []
        while self.ser.in_waiting > 0:
            try:
                response = self.ser.readline().decode().strip()
            except UnicodeDecodeError as error:
                print(error)
                print(
                    'WARNING: UnicodeDecodeError detected. If this reoccurs, restart your script!!!!')
                break
            response = response.split('\t')
            # print(response)
            if len(response) == 3:
                try:
                    timestamp = int(response[0])
                    event_type = str(response[1])
                    value = int(response[2])
                    responses.append(
                        (time.time(), [timestamp, event_type, value]))
                except ValueError as e:
                    print(f"ValueError processing data: {response} - {e}")
            else:
                print(f"Received unexpected data format: {response}")
        for unix_time, (arduino_time, report_type, report_value) in responses:
            self.data.log_report(report_type, arduino_time=arduino_time,
                                 unix_time=unix_time,
                                 report_value=report_value
                                 )
        return responses

    def send_command(self, cmd):
        cmdent = f'{cmd}\n'
        self.ser.write(cmdent.encode())
    
    def stop(self):
        self.stop_flag = True

    def disconnect(self):
        self.abort_flag = True
        self.stop_flag = True
        if self.thread is not None:
            self.thread.join(timeout=2)
        self.ser.close()

    def dump(self):
        return {'COM PORT': self.ser.port,
                'BAUD': self.ser.baudrate,
                'BYTESIZE': self.ser.bytesize}

class CameraInterface_ArducamMSMF(AbstractInterface):
    """Legacy MSMF recorder using RMS duplicate filtering.

    Kept for rigs that still rely on it. The DirectShow replacement is
    :class:`CameraInterface_Arducam`.
    """

    def setup(self, 
              camera_index = 0,
              tempfiletarget = None,
              playback_framerate = 20,
              check_cooldown_ms = 4,
              height = 480,
              width = 640,
              data_type = 'face_cam',
              threshold_RMS = 0.001
              ):
        #settings
        self.camera_index = camera_index
        if tempfiletarget is None:
            from lampyr.primatives import uniqueid
            import tempfile
            import os
            temp_dir = tempfile.gettempdir()
            uniqueid = uniqueid('ArducamVideo', data_type)
            self.tempfiletarget = os.path.join(temp_dir, f"{uniqueid}.avi")
        else:
            self.tempfiletarget = tempfiletarget
        self.fps = playback_framerate
        self.height = height
        self.width = width
        self.data_type = data_type
        self.threshold_RMS = threshold_RMS
        
        self.data = InterfaceData(report_values = ['unix_time','frame_num'],
                                  report_types = ['cam_frame_times'])
        
        # Threading/Runtime
        self.abort_flag = False
        self.thread = None
        self.idx = 0
        self.check_cooldown_ms = check_cooldown_ms
        self.ready = threading.Event()
        
        # set during startup
        self.cap = None
        self.out = None
    
    def start(self):
        import os
        os.environ["OPENCV_LOG_LEVEL"] = "ERROR"
        import cv2
        self.cap = cv2.VideoCapture(self.camera_index, cv2.CAP_MSMF)
        if not self.cap.isOpened():
            self.cap.release()
            raise RuntimeError("Could not open Camera.")
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        
        fourcc = cv2.VideoWriter_fourcc(*"XVID")
        self.out = cv2.VideoWriter(self.tempfiletarget,
                                   fourcc, self.fps,
                                   (self.width, self.height),
                                   isColor=False)
        if not self.out.isOpened():
            self.cap.release()
            raise RuntimeError("Could not open VideoWriter.")
        
        self.register_extendeddatafile(self.tempfiletarget,
                                       self.data_type)
        
        self.thread = threading.Thread(target=self._listen,
                                       daemon=True)
        self.thread.start()
    
    def _listen(self):
        import cv2
        self.ready.set()
        last_accepted_frame = None
        while not self.abort_flag:
            readtime = time.time()
            ret, frame = self.cap.read()
            if not ret or frame is None:
                time.sleep(self.check_cooldown_ms/1000)
                continue
            
            #Force Greyscale
            if len(frame.shape) == 3:
                frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            # Force correct size for VideoWriter if driver returns a different shape.
            if frame.shape[1] != self.width or frame.shape[0] != self.height:
                frame = cv2.resize(frame, (self.width, self.height))
            
            # Filter frame out if not reached RMS threshold
            if last_accepted_frame is not None:
                diff = frame.astype(np.float32) - last_accepted_frame.astype(np.float32)
                rms = np.sqrt(np.mean(diff * diff))
    
                if rms < self.threshold_RMS:
                    continue
            # ABOVE IS IMPORTANT WITH MSMF BACKEND!!!!
            # MSMF will continue to supply duplicate frames even when a new
            # frame has not been grabbed.
            
            last_accepted_frame = frame.copy()
            self.out.write(frame)
            self.data.log_report('cam_frame_times', 
                                 unix_time = readtime,
                                 frame_num = self.idx)
            self.idx+=1
            time.sleep(self.check_cooldown_ms/1000)
    
    def stop(self):
        self.abort_flag = True
        if self.thread is not None:
            self.thread.join(timeout=2)
        if self.out is not None:
            self.out.release()
        if self.cap is not None:
            self.cap.release()
        self.thread = None
        self.out = None
        self.cap = None
        self.ready.clear()
    
    def disconnect(self):
        pass
    
    def dump(self):
        return {'DIMENSIONS' : (self.width, self.height),
                'FRAMES_CAPTURED' : self.idx,
                'tempfiletarget' : self.tempfiletarget,
                'playback_framerate' : self.fps}


class CameraInterface_Arducam(AbstractInterface):
    """DirectShow camera recorder without image-duplicate filtering.

    This is a standalone interface that reproduces the MSMF recorder's
    configuration, reports, metadata, and lifecycle contracts without
    inheriting from :class:`CameraInterface_ArducamMSMF`. It differs in three
    ways:

    * Capture opens through OpenCV DirectShow (``cv2.CAP_DSHOW``).
    * Successfully returned frames are written only when the read took less
      than 998 ms. Slower reads are rejected and logged, without comparing
      current/previous images or applying RMS duplicate filtering.
      ``threshold_RMS`` is accepted for constructor compatibility but unused.
    * Sustained outages are answered by a bounded, capture-only reconnect on
      the recording worker: release, settle, reopen the same DirectShow index.
      The AVI writer, frame index, and reports survive it; no frame is invented
      for the outage. Reopening is not recovery - the budget is only returned by
      an accepted frame - and an exhausted budget raises on the worker so
      shutdown still finalizes the existing recording. Reopening an index after
      re-enumeration does not guarantee the same physical device.

    Each run of consecutive failed reads is reported once as
    ``cam_read_dropouts`` (``unix_time``, ``frame_num``), where ``frame_num``
    is the index of the next frame that would have been written. The report is
    only created when a dropout happens, and logging only at the start of a run
    keeps a stalled device from flooding the session file at the retry rate.

    Numeric diagnostic reports time read/process/write operations, summarize
    every 10 seconds, and record worker lifecycle events. ``dump()`` includes
    capture properties, exception details, and any operation still in flight.
    Existing ``cam_frame_times.unix_time`` remains the pre-read timestamp.
    """

    _SLOW_OPERATION_MS = 100.0
    _READ_REJECT_CUTOFF_MS = 998.0
    _SUMMARY_INTERVAL_S = 10.0
    _RECONNECT_STALL_S = 3.0
    _RECONNECT_MAX_ATTEMPTS = 3
    _RECONNECT_BACKOFF_S = 5.0
    _RECONNECT_SETTLE_S = 1.0
    _OPERATION_CODES = {1: 'read', 2: 'process', 3: 'write'}
    _EVENT_CODES = {1: 'worker_started', 2: 'stop_requested',
                    3: 'stop_join_timeout', 4: 'worker_exited',
                    5: 'worker_exception'}
    _RECONNECT_EVENT_CODES = {1: 'outage_detected', 2: 'capture_reopened',
                              3: 'reopen_failed', 4: 'recovered',
                              5: 'attempts_exhausted'}

    def setup(self,
              camera_index = 0,
              tempfiletarget = None,
              playback_framerate = 20,
              check_cooldown_ms = 4,
              height = 480,
              width = 640,
              data_type = 'face_cam',
              threshold_RMS = 0.001
              ):
        #settings
        self.camera_index = camera_index
        if tempfiletarget is None:
            from lampyr.primatives import uniqueid
            import tempfile
            import os
            temp_dir = tempfile.gettempdir()
            uniqueid = uniqueid('ArducamVideo', data_type)
            self.tempfiletarget = os.path.join(temp_dir, f"{uniqueid}.avi")
        else:
            self.tempfiletarget = tempfiletarget
        self.fps = playback_framerate
        self.height = height
        self.width = width
        self.data_type = data_type
        self.threshold_RMS = threshold_RMS  # accepted, unused: no filtering

        self.data = InterfaceData(report_values = ['unix_time','frame_num'],
                                  report_types = ['cam_frame_times'])

        # Threading/Runtime
        self.abort_flag = False
        self.thread = None
        self.idx = 0
        self.check_cooldown_ms = check_cooldown_ms
        self.ready = threading.Event()

        # set during startup
        self.cap = None
        self.out = None
        self._capture_metadata = {}
        self._diagnostic_worker = None
        self._active_operation = None
        self._worker_state = 'not_started'
        self._worker_error = None
        self._timing_totals = self._new_timing_counters()
        self._timing_window = self._new_timing_counters()

        # Reconnect state; reset per run by the recording worker.
        self._last_accepted_at = None
        self._outage_since = None
        self._reconnect_attempts = 0
        self._reconnect_errors = []
        self._capture_metadata_after_reconnect = None

    @staticmethod
    def _new_timing_counters():
        return dict(read_attempts=0, read_successes=0, read_failures=0,
                    read_rejections=0, frames_written=0,
                    read_ms_total=0.0, read_ms_max=0.0,
                    process_ms_total=0.0, process_ms_max=0.0,
                    write_ms_total=0.0, write_ms_max=0.0,
                    read_start_interval_ms_max=0.0)

    def _log_diagnostic(self, report_type, **values):
        # InterfaceData.log_report uses one fixed schema for frame/dropout rows.
        # Diagnostics have their own numeric columns; use the same report lock
        # without changing that schema or the shared InterfaceData class.
        values = dict(camera_index=self.camera_index, **values)
        with self.data.lock:
            report = self.data.reports.setdefault(
                report_type, {key: [] for key in values})
            for key, value in values.items():
                report[key].append(value)

    def _log_reconnect_event(self, *, error='', **values):
        # Keep HDF5 report columns numeric; error text belongs in JSON.
        if error:
            with self.data.lock:
                self._reconnect_errors.append(dict(
                    camera_index=self.camera_index, **values, error=error))
        self._log_diagnostic('cam_reconnect_events', **values,
                             error_present=int(bool(error)))

    def _diagnostic_event(self, event_code):
        with self.data.lock:
            operation = self._active_operation
        self._log_diagnostic(
            'cam_worker_events', unix_time=time.time(), frame_num=self.idx,
            event_code=event_code, operation_code=operation[0] if operation else 0,
            operation_elapsed_ms=(time.perf_counter() - operation[2]) * 1000
            if operation else 0.0)

    def _begin_operation(self, code):
        with self.data.lock:
            if code == 1:
                for counters in (self._timing_window, self._timing_totals):
                    counters['read_attempts'] += 1
            operation = (code, time.time(), time.perf_counter(), self.idx)
            self._active_operation = operation
        return operation

    def _finish_operation(self, operation, *, read_ok=-1, frame_present=-1):
        elapsed_ms = (time.perf_counter() - operation[2]) * 1000
        completed = time.time()
        stage = self._OPERATION_CODES[operation[0]]
        with self.data.lock:
            self._active_operation = None
            for counters in (self._timing_window, self._timing_totals):
                counters[f'{stage}_ms_total'] += elapsed_ms
                counters[f'{stage}_ms_max'] = max(
                    counters[f'{stage}_ms_max'], elapsed_ms)
                if operation[0] == 1:
                    key = 'read_successes' if read_ok and frame_present else 'read_failures'
                    counters[key] += 1
                elif operation[0] == 3:
                    counters['frames_written'] += 1
        if elapsed_ms >= self._SLOW_OPERATION_MS:
            self._log_diagnostic(
                'cam_slow_operations', unix_time=operation[1],
                completed_unix_time=completed, frame_num=operation[3],
                operation_code=operation[0], duration_ms=elapsed_ms,
                read_ok=read_ok, frame_present=frame_present)
        return elapsed_ms, completed

    def _timing_summary(self, *, force=False):
        now = time.perf_counter()
        if not force and now - self._summary_started < self._SUMMARY_INTERVAL_S:
            return
        with self.data.lock:
            counters = self._timing_window.copy()
            self._timing_window = self._new_timing_counters()
        self._log_diagnostic(
            'cam_timing_summary', unix_time=time.time(), frame_num=self.idx,
            window_start_unix_time=self._summary_unix,
            window_seconds=now - self._summary_started, **counters)
        self._summary_started = now
        self._summary_unix = time.time()

    def _capture_diagnostics(self, cv2):
        # Read-only, best effort: unsupported driver properties must not prevent
        # acquisition. These are backend-reported settings, not exposure proofs.
        metadata = {'opencv_version': getattr(cv2, '__version__', None),
                    'opencv_file': getattr(cv2, '__file__', None)}
        try:
            metadata['backend'] = self.cap.getBackendName()
        except Exception:
            pass
        for name in ('FOURCC', 'FPS', 'FRAME_WIDTH', 'FRAME_HEIGHT',
                     'FORMAT', 'CONVERT_RGB', 'EXPOSURE', 'AUTO_EXPOSURE'):
            try:
                value = float(self.cap.get(getattr(cv2, 'CAP_PROP_' + name)))
                metadata[name] = value if np.isfinite(value) else None
            except Exception:
                metadata[name] = None
        fourcc = metadata.get('FOURCC')
        if fourcc is not None and fourcc > 0:
            code = int(fourcc)
            text = ''.join(chr((code >> (8 * i)) & 0xff) for i in range(4))
            metadata['fourcc_text'] = text if text.isprintable() else None
        return metadata

    def _interruptible_sleep(self, seconds, slice_s=0.05):
        """Sleep in small slices so stop() never waits out a settle/backoff."""
        deadline = time.perf_counter() + seconds
        while not self.abort_flag:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return True
            time.sleep(min(slice_s, remaining))
        return False

    def _reopen_capture(self):
        """Release and reopen this DirectShow index. Recording worker only.

        Returns None on success, otherwise a description of the failure.
        Opening is not recovery: the caller still requires an accepted frame
        before the attempt budget is returned.
        """
        import cv2
        with self.data.lock:
            if self._worker_state != 'exception':
                self._worker_state = 'reconnecting'
        opened = None
        try:
            if self.cap is not None:
                self.cap.release()
                self.cap = None
            # Let the driver drop the device before reopening. A reopen of the
            # same index is not guaranteed to reach the same physical camera.
            if not self._interruptible_sleep(self._RECONNECT_SETTLE_S):
                return 'aborted by shutdown'
            opened = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
            if not opened.isOpened():
                raise RuntimeError(
                    f'could not reopen camera {self.camera_index} using '
                    'DirectShow')
            opened.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            opened.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            self.cap = opened
            self._capture_metadata_after_reconnect = self._capture_diagnostics(cv2)
            with self.data.lock:
                self._worker_state = 'running'
            return None
        except Exception as error:
            if opened is not None:
                opened.release()
            self.cap = None
            return f'{type(error).__name__}: {error}'

    def _attempt_reconnect(self):
        """Make at most one bounded reconnect attempt, then re-arm the window.

        Called only from the recording worker, the sole reader of ``cap``. The
        writer, frame index, and frame reports are left untouched, so the
        outage produces no fabricated frames.
        """
        if self._outage_since is None:
            self._outage_since = self._last_accepted_at
        self._reconnect_attempts += 1
        outage_ms = (time.perf_counter() - self._outage_since) * 1000
        self._log_reconnect_event(
            unix_time=time.time(), frame_num=self.idx, event_code=1,
            attempt=self._reconnect_attempts,
            duration_ms=0.0, outage_ms=outage_ms)
        if self._reconnect_attempts > self._RECONNECT_MAX_ATTEMPTS:
            self._log_reconnect_event(
                unix_time=time.time(), frame_num=self.idx, event_code=5,
                attempt=self._reconnect_attempts,
                duration_ms=0.0, outage_ms=outage_ms,
                error='reconnect attempts exhausted')
            raise RuntimeError(
                f'Camera {self.camera_index} accepted no frame for '
                f'{outage_ms / 1000:.1f} s and {self._RECONNECT_MAX_ATTEMPTS} '
                'DirectShow reconnects did not restore capture')
        if self._reconnect_attempts > 1 and not self._interruptible_sleep(
                self._RECONNECT_BACKOFF_S):
            return
        started = time.perf_counter()
        error = self._reopen_capture()
        self._log_reconnect_event(
            unix_time=time.time(), frame_num=self.idx,
            event_code=3 if error else 2, attempt=self._reconnect_attempts,
            duration_ms=(time.perf_counter() - started) * 1000,
            outage_ms=outage_ms, error=error or '')
        # Re-arm the probe window; the attempt budget is only returned by an
        # accepted frame, in the main loop.
        self._last_accepted_at = time.perf_counter()

    def start(self):
        import os
        os.environ["OPENCV_LOG_LEVEL"] = "ERROR"
        import cv2
        if self.abort_flag or self.thread is not None or self.cap is not None or self.out is not None:
            raise RuntimeError(f'Camera {self.camera_index} is already used or awaiting cleanup')
        self.cap = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
        if not self.cap.isOpened():
            self.cap.release()
            self.cap = None
            raise RuntimeError(f'Could not open camera {self.camera_index} using DirectShow')
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        self._capture_metadata = self._capture_diagnostics(cv2)

        fourcc = cv2.VideoWriter_fourcc(*"XVID")
        self.out = cv2.VideoWriter(self.tempfiletarget,
                                   fourcc, self.fps,
                                   (self.width, self.height),
                                   isColor=False)
        if not self.out.isOpened():
            self.cap.release()
            self.cap = None
            self.out.release()
            self.out = None
            raise RuntimeError("Could not open VideoWriter.")

        self.register_extendeddatafile(self.tempfiletarget,
                                       self.data_type)
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self._diagnostic_worker = self.thread
        self.thread.start()

    def _listen(self):
        import cv2
        self.ready.set()
        self._summary_started = time.perf_counter()
        self._summary_unix = time.time()
        with self.data.lock:
            self._worker_state = 'running'
        self._diagnostic_event(1)
        in_read_failure = False
        last_read_start = None
        self._last_accepted_at = time.perf_counter()
        self._outage_since = None
        self._reconnect_attempts = 0
        try:
            while not self.abort_flag:
                if (self.idx > 0 and time.perf_counter() - self._last_accepted_at
                        >= self._RECONNECT_STALL_S):
                    # Only reached between reads, so no read is in flight when
                    # the capture is released and reopened.
                    self._attempt_reconnect()
                    if self.abort_flag:
                        break
                if self.cap is None:
                    # Outage with no capture (a failed reopen): wait for the next
                    # probe window instead of reading from a capture that does
                    # not exist.
                    time.sleep(self.check_cooldown_ms / 1000)
                    continue
                operation = self._begin_operation(1)
                readtime = operation[1]  # preserve the existing frame-time contract
                ret, frame = self.cap.read()
                read_ms, read_completed = self._finish_operation(
                    operation, read_ok=int(bool(ret)),
                    frame_present=int(frame is not None))
                if last_read_start is not None:
                    interval_ms = (operation[2] - last_read_start) * 1000
                    with self.data.lock:
                        for counters in (self._timing_window, self._timing_totals):
                            counters['read_start_interval_ms_max'] = max(
                                counters['read_start_interval_ms_max'], interval_ms)
                last_read_start = operation[2]
                if not ret or frame is None:
                    if not in_read_failure:
                        self.data.log_report('cam_read_dropouts',
                                             unix_time=readtime,
                                             frame_num=self.idx)
                        in_read_failure = True
                elif read_ms >= self._READ_REJECT_CUTOFF_MS:
                    # A successful return flag is not a freshness guarantee.
                    # Reject timeout-like reads before conversion/writing, but
                    # retain raw success/failure counts and log the rejection.
                    in_read_failure = False
                    with self.data.lock:
                        for counters in (self._timing_window, self._timing_totals):
                            counters['read_rejections'] += 1
                    self._log_diagnostic(
                        'cam_rejected_reads', unix_time=readtime,
                        completed_unix_time=read_completed, frame_num=self.idx,
                        duration_ms=read_ms,
                        cutoff_ms=self._READ_REJECT_CUTOFF_MS,
                        read_ok=int(bool(ret)), frame_present=int(frame is not None))
                else:
                    in_read_failure = False
                    self._last_accepted_at = time.perf_counter()
                    if self._outage_since is not None:
                        self._log_reconnect_event(
                            unix_time=readtime,
                            frame_num=self.idx, event_code=4,
                            attempt=self._reconnect_attempts, duration_ms=0.0,
                            outage_ms=(self._last_accepted_at
                                       - self._outage_since) * 1000,
                            error='')
                        self._outage_since = None
                        self._reconnect_attempts = 0
                    operation = self._begin_operation(2)
                    if len(frame.shape) == 3:
                        frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    if frame.shape[1] != self.width or frame.shape[0] != self.height:
                        frame = cv2.resize(frame, (self.width, self.height))
                    self._finish_operation(operation)

                    operation = self._begin_operation(3)
                    self.out.write(frame)
                    self._finish_operation(operation)
                    self.data.log_report('cam_frame_times',
                                         unix_time=readtime,
                                         frame_num=self.idx)
                    self.idx += 1
                self._timing_summary()
                time.sleep(self.check_cooldown_ms / 1000)
        except BaseException as error:
            import traceback
            with self.data.lock:
                self._worker_state = 'exception'
                self._worker_error = dict(
                    unix_time=time.time(), frame_num=self.idx,
                    operation_code=self._active_operation[0]
                    if self._active_operation else 0,
                    type=type(error).__name__, message=str(error),
                    traceback=traceback.format_exc())
            self._diagnostic_event(5)
            raise  # retain the original thread-exception behavior
        finally:
            with self.data.lock:
                if self._worker_state != 'exception':
                    self._worker_state = 'stopped'
            self._timing_summary(force=True)
            self._diagnostic_event(4)

    def stop(self):
        self.abort_flag = True
        if self.thread is not None:
            self._diagnostic_event(2)
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                self._diagnostic_event(3)
                raise RuntimeError(
                    f'Camera {self.camera_index} worker has not stopped; '
                    'capture/writer retained, another recording must not start')
        # Release only after confirmed worker exit. Keep any failed resource
        # reference for diagnosis/retry, and attempt capture release even if
        # writer finalization raises.
        try:
            if self.out is not None:
                self.out.release()
                self.out = None
        finally:
            if self.cap is not None:
                self.cap.release()
                self.cap = None
        self.thread = None
        self.ready.clear()

    def disconnect(self):
        self.stop()

    def dump(self):
        from copy import deepcopy
        with self.data.lock:
            operation = self._active_operation
            diagnostics = dict(
                capture=deepcopy(self._capture_metadata),
                worker_state=self._worker_state,
                worker_alive=self._diagnostic_worker.is_alive()
                if self._diagnostic_worker is not None else False,
                worker_error=deepcopy(self._worker_error),
                totals=self._timing_totals.copy(),
                slow_operation_ms=self._SLOW_OPERATION_MS,
                read_reject_cutoff_ms=self._READ_REJECT_CUTOFF_MS,
                summary_interval_s=self._SUMMARY_INTERVAL_S,
                operation_codes=self._OPERATION_CODES.copy(),
                event_codes=self._EVENT_CODES.copy(),
                reconnect_attempts=self._reconnect_attempts,
                reconnect_errors=deepcopy(self._reconnect_errors),
                reconnect_outage_ms=(time.perf_counter() - self._outage_since)
                * 1000 if self._outage_since is not None else 0.0,
                reconnect_stall_s=self._RECONNECT_STALL_S,
                reconnect_max_attempts=self._RECONNECT_MAX_ATTEMPTS,
                reconnect_backoff_s=self._RECONNECT_BACKOFF_S,
                reconnect_settle_s=self._RECONNECT_SETTLE_S,
                reconnect_event_codes=self._RECONNECT_EVENT_CODES.copy(),
                capture_after_reconnect=deepcopy(
                    self._capture_metadata_after_reconnect),
                frame_timestamp_reference='read_start_unix',
                active_operation=dict(
                    operation_code=operation[0], unix_time=operation[1],
                    frame_num=operation[3],
                    elapsed_ms=(time.perf_counter() - operation[2]) * 1000)
                if operation else None)
        return {'DIMENSIONS' : (self.width, self.height),
                'FRAMES_CAPTURED' : self.idx,
                'tempfiletarget' : self.tempfiletarget,
                'playback_framerate' : self.fps,
                'CAMERA_INDEX': self.camera_index,
                'DIAGNOSTICS': diagnostics}


if __name__ == '__main__':
    interface = CameraInterface_Arducam()
    interface.start()
    time.sleep(2)
    print('gogogo')
    time.sleep(10)
    interface.stop()
    interface.disconnect()
    print(interface.data.reports)
