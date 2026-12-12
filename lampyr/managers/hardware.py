# -*- coding: utf-8 -*-
"""
Created on Mon Aug 25 18:40:27 2025

@author: mm4114
"""

from lampyr.managers.abstract import AbstractManager
from lampyr.rigs.abstract import all_rig_definitions, AbstractHardwareRig
from lampyr.rigs.banditrig import BanditRig
from lampyr.rigs.automationrig import AutomationRig  # noqa: F401 — register for rig discovery



class RigManager(AbstractManager):
    """
    Manages connection to and calibration of the configured rig.

    Attributes
    ----------
    rig : AbstractHardwareRig or None
        The connected rig object; ``None`` until :meth:`connect` is called.
    connected : bool
        Whether a rig is currently connected.
    """

    def start(self):
        """Initialise rig and connection state to disconnected."""
        all_rigs = all_rig_definitions()
        rig_type = self.config.get('rig.rig_type')
        self.rig_cls = all_rigs.get(rig_type, BanditRig)
        self.rig = None
        self.connected = False
        self._cleanup_pending = False
        self.cleanup_error = None

    def connect(self, *, live=False, **live_options):
        """
        Connect to the configured rig.

        Constructs the same rig in either case. Normal connections call
        ``rig.start()``; live connections call ``rig.start_live(**live_options)``
        instead, never starting task recording interfaces first.
        """
        if live_options and not live:
            raise TypeError('Live options require connect(live=True)')
        if self.cleanup_error:
            raise RuntimeError('Previous hardware cleanup failed; another connection is blocked: '
                               + self.cleanup_error)
        if self.connected or (self.rig is not None and self._cleanup_pending):
            raise RuntimeError('Rig is already connected or awaiting cleanup')
        self._output_func('Loading rig config')
        self._output_func('Connecting to rig...')
        self.rig = None
        self.rig = self.rig_cls(config=self.config)
        self._cleanup_pending = True  # even if start() only succeeds partway
        try:
            if live:
                self._output_func('Starting rig in live mode...')
                self.rig.start_live(**live_options)
            else:
                self._output_func('Starting rig...')
                self.rig.start()
            self.connected = True
        except BaseException as error:
            try:
                self.disconnect()
            except Exception as cleanup_error:
                raise RuntimeError(f'Rig startup failed: {error}; '
                                   f'cleanup incomplete: {cleanup_error}') from error
            raise

    def disconnect(self):
        """Clean up fully or partially started rigs; retain unsafe state."""
        if self.rig is None or not (self.connected or self._cleanup_pending):
            return
        self._output_func('Closing rig monitoring threads...')
        errors = []
        for label, operation in (('rig stop', self.rig.stop),
                                 ('rig disconnect', self.rig.disconnect)):
            try:
                operation()
            except Exception as error:
                errors.append(f'{label}: {error}')
        if errors:
            # A rig method may stop at its first failing camera. Still attempt
            # each remaining registered resource, without changing rig classes.
            for resource in (*self.rig.services.values(), *self.rig.interfaces.values()):
                for operation in (resource.stop, resource.disconnect):
                    try:
                        operation()
                    except Exception as error:
                        errors.append(f'{type(resource).__name__}: {error}')
            self.cleanup_error = '; '.join(errors)
            self._cleanup_pending = True
            raise RuntimeError(self.cleanup_error)
        self.connected = False
        self._cleanup_pending = False
        self.cleanup_error = None

    def calibrate(self):
        """
        Connect (if needed) and delegate calibration to the rig.

        The rig's ``calibrate`` method performs the interactive procedure using
        the input/output functions passed directly.
        """
        was_connected = self.connected
        if not self.connected:
            self.connect()
        try:
            self.rig.calibrate(self._input_func, self._output_func)
        finally:
            if not was_connected:
                self.disconnect()

