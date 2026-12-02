import threading
import time
from typing import Optional, Set
from loguru import logger

from src.core.orchestrator import Orchestrator
from src.services.tray_service import TrayService


class BackgroundWorker:
    """
    Önálló Háttérfolyamat (Background Worker Daemon).
    
    Feladatai:
    1. Folyamatosan (15-20 másodpercenként) ellenőrzi a letöltések állapotát,
       még akkor is, ha a böngésző be van zárva!
    2. Befejezett letöltéseknél azonnal elvégzi a Plexbe rendezést (Hardlinkkel)
       és frissíti a Plex könyvtárat.
    3. Windows Toast értesítést küld jobb alul a tálcán, ha egy új film/rész elkészült.
    4. Frissíti a tálcaikon élő állapotát (hover tooltip - sebesség, folyamat).
    """

    def __init__(
        self,
        orchestrator: Optional[Orchestrator] = None,
        tray_service: Optional[TrayService] = None,
        interval_seconds: int = 15,
    ):
        self.orchestrator = orchestrator or Orchestrator()
        self.tray_service = tray_service
        self.interval = interval_seconds
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._known_organized_tasks: Set[str] = set()
        self._known_ai_subtitled_tasks: Set[str] = set()

        # Kezdetben már rendezett / AI-feliratozott feladatok feljegyzése
        for t_id, task in self.orchestrator._tasks.items():
            if task.get("plex_organized", False):
                self._known_organized_tasks.add(t_id)
            if task.get("ai_subtitle_status") == "completed":
                self._known_ai_subtitled_tasks.add(t_id)

    def _run_loop(self):
        logger.info(f"Háttérfolyamat (Background Worker) elindult. Ciklusidő: {self.interval}s")
        # Első gyors állapotfrissítés 2 másodperc után
        time.sleep(2)

        while not self._stop_event.is_set():
            try:
                # 1. Letöltési feladatok és HnR felügyelete, Plexbe rendezés
                self.orchestrator.check_and_process_tasks()

                # 2. Újonnan médiakönyvtárba került feladatok detektálása és értesítés küldése
                from src.services.media_server_manager import MediaServerManager
                ms_mgr = getattr(self.orchestrator, "media_server", None)
                srv_label = ms_mgr.display_label() if isinstance(ms_mgr, MediaServerManager) else "Plex"

                for t_id, task in self.orchestrator._tasks.items():
                    if task.get("plex_organized", False) and t_id not in self._known_organized_tasks:
                        self._known_organized_tasks.add(t_id)
                        m_item = task.get("media_item", {})
                        title = m_item.get("title_hu") or m_item.get("title_en") or "Média"
                        year = f" ({m_item.get('year')})" if m_item.get("year") else ""
                        msg = f"'{title}{year}' sikeresen letöltődött és elérhető a TV-n ({srv_label})!"
                        logger.info(f"Értesítés küldése kész médiafájlról: {msg}")

                        if self.tray_service:
                            self.tray_service.notify(
                                title=f"Film letöltve és kész ({srv_label})!",
                                message=msg,
                            )

                    if task.get("ai_subtitle_status") == "completed" and t_id not in self._known_ai_subtitled_tasks:
                        self._known_ai_subtitled_tasks.add(t_id)
                        m_item = task.get("media_item", {})
                        title = m_item.get("title_hu") or m_item.get("title_en") or "Média"
                        ai_msg = f"'{title}' idegen nyelvű felirata magyarra fordítva (Gemini-AI_plexfordító) és frissítve ({srv_label})!"
                        logger.info(f"AI felirat elkészült (Windows Toast értesítés): {ai_msg}")
                        if self.tray_service:
                            self.tray_service.notify(
                                title="AI Magyar Felirat Elkészült!",
                                message=ai_msg,
                            )

                # 3. Tálcaikon tooltip frissítése valós idejű adatokkal
                if self.tray_service:
                    summary = self.orchestrator.torrent_service.get_active_summary()
                    tooltip = summary.get("tooltip", "Ncore Letöltő")
                    self.tray_service.update_tooltip(tooltip)

                # 4. Mozi-Radar és Sorozat-Radar automata ellenőrzés (~10 percenként, 40 ciklusonként)
                self._radar_counter = getattr(self, "_radar_counter", 0) + 1
                if self._radar_counter >= 40:
                    self._radar_counter = 0
                    if hasattr(self.orchestrator, "radar"):
                        radar_hits = self.orchestrator.radar.check_and_trigger_downloads(self.orchestrator)
                        for hit in radar_hits:
                            title = hit["title"]
                            rel = hit["release"]
                            msg = f"'{title}' megjelent digitálisan! Letöltés elindult: {rel.title}"
                            logger.info(f"Mozi-Radar automatikus letöltés indult: {msg}")
                            if self.tray_service:
                                self.tray_service.notify(
                                    title="🔔 Mozi-Radar: Új megjelenés!",
                                    message=msg,
                                )

                    if hasattr(self.orchestrator, "series_radar"):
                        series_hits = self.orchestrator.series_radar.check_and_trigger_downloads(self.orchestrator)
                        for s_hit in series_hits:
                            title = s_hit["title"]
                            ep = s_hit["episode_code"]
                            rel = s_hit["release"]
                            msg = f"'{title}' {ep} megjelent! Letöltés elindult: {rel.title}"
                            logger.info(f"Sorozat-Radar automatikus letöltés indult: {msg}")
                            if self.tray_service:
                                self.tray_service.notify(
                                    title=f"📺 Sorozat-Radar: Új epizód ({ep})!",
                                    message=msg,
                                )

                    if hasattr(self.orchestrator, "subtitle_radar"):
                        sub_hits = self.orchestrator.subtitle_radar.check_and_download_subtitles(self.orchestrator)
                        for sub_hit in sub_hits:
                            title = sub_hit["title"]
                            src = sub_hit.get("source", "Online")
                            msg = f"'{title}' magyar felirata megjelent ({src})! Letöltve és hozzáadva a Plexhez!"
                            logger.info(f"Felirat-Radar automatikus találat: {msg}")
                            if self.tray_service:
                                self.tray_service.notify(
                                    title="🎬 Felirat-Radar: Megérkezett a felirat!",
                                    message=msg,
                                )

                    if hasattr(self.orchestrator, "audio_radar"):
                        audio_hits = self.orchestrator.audio_radar.check_and_trigger_upgrades(self.orchestrator)
                        for a_hit in audio_hits:
                            title = a_hit["title"]
                            rel = a_hit["release"]
                            msg = f"'{title}' megjelent HD magyar szinkronnal! Letöltés elindult: {rel.title}"
                            logger.info(f"Szinkron-Radar automatikus letöltés indult: {msg}")
                            if self.tray_service:
                                self.tray_service.notify(
                                    title="🔊 Szinkron-Radar: Megérkezett a magyar szinkron!",
                                    message=msg,
                                )

                # 5. Okos Sávszélesség-Ütemező az Aktív Lejátszások Alapján (Plex & Jellyfin Aware Throttling)
                if hasattr(self.orchestrator, "media_server") or hasattr(self.orchestrator, "plex_service"):
                    try:
                        from src.services.media_server_manager import MediaServerManager
                        ms = getattr(self.orchestrator, "media_server", None)
                        is_playing = (
                            ms.has_active_playback()
                            if isinstance(ms, MediaServerManager)
                            else self.orchestrator.plex_service.has_active_playback()
                        )
                        if is_playing and not getattr(self, "_plex_throttled", False):
                            logger.info("Médiaszerver aktív lejátszás észlelve! qBittorrent sebességkorlátozás bekapcsolva (akadozásmentes 4K streaminghez)...")
                            self.orchestrator.torrent_service.set_speed_limits(download_limit_kbs=5000, upload_limit_kbs=1000)
                            self._plex_throttled = True
                        elif not is_playing and getattr(self, "_plex_throttled", False):
                            logger.info("Aktív lejátszás befejeződött. qBittorrent sebességkorlát feloldva (teljes sebesség visszaállítva)!")
                            self.orchestrator.torrent_service.set_speed_limits(download_limit_kbs=0, upload_limit_kbs=0)
                            self._plex_throttled = False
                    except Exception as throt_err:
                        logger.debug(f"Médiaszerver sávszélesség-szabályozási figyelmeztetés: {throt_err}")

                # 6. Ideiglenes fájlok automatikus karbantartása (~2 óránként)
                self._cleanup_counter = getattr(self, "_cleanup_counter", 0) + 1
                if self._cleanup_counter >= 480:
                    self._cleanup_counter = 0
                    if hasattr(self.orchestrator, "organizer"):
                        self.orchestrator.organizer.cleanup_old_temp_files(days=7)

            except Exception as e:
                logger.error(f"Hiba a háttérfolyamat ciklusában: {e}")

            # Várakozás a következő ciklusig vagy a leállításig
            self._stop_event.wait(timeout=self.interval)

        logger.info("Háttérfolyamat (Background Worker) leállt.")

    def start(self):
        """Elindítja a háttérszálat daemon módban."""
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="BackgroundWorker", daemon=True)
        self._thread.start()

    def stop(self):
        """Kéri a háttérszál leállítását."""
        self._stop_event.set()
        if getattr(self, "_plex_throttled", False):
            try:
                self.orchestrator.torrent_service.set_speed_limits(0, 0)
            except Exception:
                pass
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None
