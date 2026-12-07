"""Pause what is playing while he talks (Windows media sessions), or duck other apps' volume as a fallback."""
from __future__ import annotations

import asyncio
import logging
import os
import threading

log = logging.getLogger("myna.media")


class Media:
    def __init__(self):
        self._lock = threading.Lock()
        self._paused: list[str] = []
        self._ducked: list = []
        self.mode = None

    def _detect(self) -> str:
        if self.mode is None:
            try:
                import winrt.windows.media.control  # noqa: F401
                self.mode = "gsmtc"
            except Exception:
                try:
                    import pycaw.pycaw  # noqa: F401
                    self.mode = "duck"
                except Exception:
                    self.mode = "none"
            log.info("media control: %s", self.mode)
        return self.mode

    # --- GSMTC --------------------------------------------------------------------------
    @staticmethod
    async def _pause_async() -> list[str]:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as S
        mgr = await M.request_async()
        paused = []
        for s in mgr.get_sessions():
            try:
                if s.get_playback_info().playback_status == S.PLAYING and await s.try_pause_async():
                    paused.append(s.source_app_user_model_id)
            except Exception:
                continue
        return paused

    @staticmethod
    async def _resume_async(ids: list[str]) -> None:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as S
        mgr = await M.request_async()
        for s in mgr.get_sessions():
            try:
                if s.source_app_user_model_id in ids and s.get_playback_info().playback_status == S.PAUSED:
                    await s.try_play_async()
            except Exception:
                continue

    # --- Core Audio ducking -------------------------------------------------------------
    def _duck(self) -> None:
        import comtypes
        from pycaw.pycaw import AudioUtilities
        comtypes.CoInitialize()
        me = os.getpid()
        for s in AudioUtilities.GetAllSessions():
            try:
                if s.Process is None or s.ProcessId == me or s.State != 1:
                    continue
                vol = s.SimpleAudioVolume
                level = vol.GetMasterVolume()
                vol.SetMasterVolume(level * 0.2, None)
                self._ducked.append((s, level))
            except Exception:
                continue

    def _unduck(self) -> None:
        import comtypes
        comtypes.CoInitialize()
        for s, level in self._ducked:
            try:
                s.SimpleAudioVolume.SetMasterVolume(level, None)
            except Exception:
                pass
        self._ducked = []

    # --- public (call from a worker thread) ------------------------------------------------
    def pause(self) -> None:
        with self._lock:
            mode = self._detect()
            try:
                if mode == "gsmtc":
                    self._paused = asyncio.run(self._pause_async())
                elif mode == "duck":
                    self._duck()
            except Exception as e:
                log.info("media pause failed: %s", e)

    def resume(self) -> None:
        with self._lock:
            try:
                if self.mode == "gsmtc" and self._paused:
                    ids, self._paused = self._paused, []
                    asyncio.run(self._resume_async(ids))
                elif self.mode == "duck" and self._ducked:
                    self._unduck()
            except Exception as e:
                log.info("media resume failed: %s", e)
