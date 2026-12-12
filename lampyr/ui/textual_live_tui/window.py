"""Main-thread OpenCV window for the rig's live-enabled image/text outputs."""

import math

import numpy as np


class LiveWindow:
    TITLE = "LAMPyR live outputs - use TUI QUIT to close"

    def __init__(self, *, monitor_bounds=None, restore_focus=lambda: None):
        self.cv2 = None
        self._canvas = None
        self._open = False
        self._monitor_bounds = monitor_bounds
        self._restore_focus = restore_focus

    def open(self):
        try:
            import cv2
        except ImportError as error:
            raise RuntimeError('GUI-enabled OpenCV is required for lampyr live') from error
        self.cv2 = cv2
        cv2.namedWindow(self.TITLE, cv2.WINDOW_NORMAL)
        self._open = True
        self.show({}, "Starting live mode", paused=True)
        self._place_window()
        self.pump()

    def _place_window(self):
        if self._monitor_bounds is not None:
            cv2 = self.cv2
            x, y, width, height = self._monitor_bounds
            # First realize a normal window entirely on the selected monitor;
            # otherwise Qt/HighGUI may fullscreen it on the primary display.
            cv2.moveWindow(self.TITLE, x + width // 10, y + height // 10)
            cv2.resizeWindow(self.TITLE, width * 8 // 10, height * 8 // 10)
            cv2.waitKey(1)
            cv2.setWindowProperty(self.TITLE, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
            cv2.waitKey(1)
        # Creating/recreating HighGUI windows can take focus away from the TUI.
        self._restore_focus()

    def show(self, values, status, *, paused):
        cv2 = self.cv2
        canvas = np.zeros((600, 900, 3), dtype=np.uint8)
        banner = "PREVIEW PAUSED - NO LIVE IMAGES" if paused else "RIG LIVE OUTPUTS"
        color = (0, 180, 255) if paused else (0, 220, 80)
        cv2.putText(canvas, banner, (15, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)
        cv2.putText(canvas, status[:115], (15, 56), cv2.FONT_HERSHEY_SIMPLEX,
                    0.43, (255, 255, 255), 1)
        if values and not paused:
            columns = math.ceil(math.sqrt(len(values)))
            rows = math.ceil(len(values) / columns)
            tile_w, tile_h = 880 // columns, 510 // rows
            for index, (name, value) in enumerate(values.items()):
                x, y = 10 + (index % columns) * tile_w, 85 + (index // columns) * tile_h
                cv2.putText(canvas, str(name)[:45], (x + 5, y), cv2.FONT_HERSHEY_SIMPLEX,
                            0.5, (255, 255, 255), 1)
                if isinstance(value, np.ndarray) and value.ndim in (2, 3) and value.size:
                    image = value
                    if image.ndim == 2:
                        image = np.repeat(image[:, :, None], 3, axis=2)
                    elif image.shape[2] == 1:
                        image = np.repeat(image, 3, axis=2)
                    elif image.shape[2] == 4:
                        image = image[:, :, :3]
                    if image.ndim != 3 or image.shape[2] != 3:
                        continue
                    if image.dtype != np.uint8:
                        image = np.clip(image, 0, 255).astype(np.uint8)
                    scale = min((tile_w - 10) / image.shape[1], (tile_h - 30) / image.shape[0])
                    width, height = max(1, int(image.shape[1] * scale)), max(1, int(image.shape[0] * scale))
                    image = cv2.resize(image, (width, height))
                    canvas[y + 10:y + 10 + height, x + 5:x + 5 + width] = image
                else:
                    cv2.putText(canvas, str(value)[:65], (x + 5, y + 30),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
        self._canvas = canvas
        cv2.imshow(self.TITLE, canvas)

    def pump(self):
        self.cv2.waitKey(20)
        try:
            visible = self.cv2.getWindowProperty(self.TITLE, self.cv2.WND_PROP_VISIBLE) >= 1
        except self.cv2.error:
            visible = False
        if not visible:
            # Closing this window must not terminate a task in the other UI.
            self.cv2.namedWindow(self.TITLE, self.cv2.WINDOW_NORMAL)
            if self._canvas is not None:
                self.cv2.imshow(self.TITLE, self._canvas)
            self._place_window()

    def close(self):
        if self._open:
            try:
                self.cv2.destroyWindow(self.TITLE)
            except self.cv2.error:
                pass  # its native close control may already have destroyed it
            finally:
                self._open = False
