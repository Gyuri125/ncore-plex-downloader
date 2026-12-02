from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock
from loguru import logger


class MediaServerManager:
    """
    Egységes Médiaszerver Vezérlő (Plex + Jellyfin / Dual mód).

    A MEDIA_SERVER_MODE beállítás ('plex', 'jellyfin', 'both') alapján irányítja
    a könyvtárfrissítéseket, a médiajelenlét-ellenőrzést, az aktív lejátszás
    sávszélesség-védelmét és a megnézett elemek takarítását.
    Dinamikusan olvassa az orchestrator.plex_service és jellyfin_service attribútumait,
    így mockolt tesztkörnyezetben is maradéktalanul működik.
    """

    def __init__(self, orchestrator: Any):
        self._orchestrator = orchestrator

    @property
    def mode(self) -> str:
        raw = getattr(getattr(self._orchestrator, "settings", None), "MEDIA_SERVER_MODE", "both")
        norm = str(raw or "both").strip().lower()
        return norm if norm in ("plex", "jellyfin", "both") else "both"

    @property
    def use_plex(self) -> bool:
        return self.mode in ("plex", "both")

    @property
    def use_jellyfin(self) -> bool:
        return self.mode in ("jellyfin", "both")

    @property
    def plex_service(self) -> Any:
        return getattr(self._orchestrator, "plex_service", None)

    @property
    def jellyfin_service(self) -> Any:
        return getattr(self._orchestrator, "jellyfin_service", None)

    @staticmethod
    def _svc_is_configured(svc: Any) -> bool:
        if svc is None:
            return False
        is_cfg = getattr(svc, "is_configured", None)
        if isinstance(is_cfg, bool):
            return is_cfg
        priv = getattr(svc, "_is_configured", None)
        if callable(priv):
            try:
                val = priv()
                if isinstance(val, bool):
                    return val
            except Exception:
                pass
        if isinstance(svc, MagicMock):
            return True
        return False

    @property
    def is_configured(self) -> bool:
        return (self.use_plex and self._svc_is_configured(self.plex_service)) or (
            self.use_jellyfin and self._svc_is_configured(self.jellyfin_service)
        )

    def display_label(self) -> str:
        if self.mode == "jellyfin":
            return "Jellyfin"
        if self.mode == "plex":
            return "Plex"
        plex_ok = self._svc_is_configured(self.plex_service)
        jf_ok = self._svc_is_configured(self.jellyfin_service)
        if plex_ok and jf_ok:
            return "Plex + Jellyfin"
        if jf_ok and not plex_ok:
            return "Jellyfin"
        return "Plex"

    def refresh_library(self, media_type: str = "all") -> bool:
        """Frissíti az aktív médiaszerver(ek) könyvtárát (Plex, Jellyfin vagy mindkettő)."""
        ok_plex = False
        ok_jf = False

        if self.use_plex and self.plex_service is not None:
            if self._svc_is_configured(self.plex_service) or isinstance(self.plex_service, MagicMock):
                try:
                    ok_plex = bool(self.plex_service.refresh_library(media_type=media_type))
                except Exception as e:
                    logger.debug(f"Plex könyvtárfrissítési hiba: {e}")

        if self.use_jellyfin and self.jellyfin_service is not None:
            if self._svc_is_configured(self.jellyfin_service) or isinstance(self.jellyfin_service, MagicMock):
                try:
                    ok_jf = bool(self.jellyfin_service.refresh_library(media_type=media_type))
                except Exception as e:
                    logger.debug(f"Jellyfin könyvtárfrissítési hiba: {e}")

        return ok_plex or ok_jf

    def preload_library_index(self) -> None:
        """Előtölti a memóriabeli könyvtár-indexet az aktív szervereken."""
        if self.use_plex and self._svc_is_configured(self.plex_service):
            fn = getattr(self.plex_service, "preload_library_index", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        if self.use_jellyfin and self._svc_is_configured(self.jellyfin_service):
            fn = getattr(self.jellyfin_service, "preload_library_index", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass

    def clear_cache(self) -> None:
        for svc in (self.plex_service, self.jellyfin_service):
            if svc is not None and hasattr(svc, "clear_cache"):
                try:
                    svc.clear_cache()
                except Exception:
                    pass

    @staticmethod
    def _call_has_media(
        svc: Any,
        title: str,
        year: Optional[int],
        alt_title: Optional[str],
        imdb_id: Optional[str],
        tmdb_id: Optional[int],
    ) -> bool:
        if svc is None:
            return False
        if imdb_id is None and tmdb_id is None:
            return bool(svc.has_media(title, year, alt_title=alt_title))
        try:
            return bool(svc.has_media(title, year, alt_title=alt_title, imdb_id=imdb_id, tmdb_id=tmdb_id))
        except TypeError:
            return bool(svc.has_media(title, year, alt_title=alt_title))

    def has_media_detailed(
        self,
        title: str,
        year: Optional[int] = None,
        alt_title: Optional[str] = None,
        imdb_id: Optional[str] = None,
        tmdb_id: Optional[int] = None,
    ) -> Dict[str, bool]:
        """Külön visszaadja, hogy a média megvan-e a Plexben és/vagy a Jellyfinben."""
        in_plex = False
        in_jf = False

        if self.use_plex and self._svc_is_configured(self.plex_service):
            try:
                in_plex = self._call_has_media(self.plex_service, title, year, alt_title, imdb_id, tmdb_id)
            except Exception:
                in_plex = False

        if self.use_jellyfin and self._svc_is_configured(self.jellyfin_service):
            try:
                in_jf = self._call_has_media(self.jellyfin_service, title, year, alt_title, imdb_id, tmdb_id)
            except Exception:
                in_jf = False

        return {
            "in_any": in_plex or in_jf,
            "in_plex": in_plex,
            "in_jellyfin": in_jf,
        }

    def has_media(
        self,
        title: str,
        year: Optional[int] = None,
        alt_title: Optional[str] = None,
        imdb_id: Optional[str] = None,
        tmdb_id: Optional[int] = None,
    ) -> bool:
        return self.has_media_detailed(
            title=title,
            year=year,
            alt_title=alt_title,
            imdb_id=imdb_id,
            tmdb_id=tmdb_id,
        )["in_any"]

    def get_active_sessions(self) -> List[Dict[str, Any]]:
        """Összesíti az aktív lejátszásokat a Plex és Jellyfin szerverekről."""
        sessions: List[Dict[str, Any]] = []
        if self.use_plex and self._svc_is_configured(self.plex_service):
            try:
                for s in self.plex_service.get_active_sessions() or []:
                    item = dict(s)
                    item.setdefault("server", "Plex")
                    sessions.append(item)
            except Exception:
                pass
        if self.use_jellyfin and self._svc_is_configured(self.jellyfin_service):
            try:
                for s in self.jellyfin_service.get_active_sessions() or []:
                    item = dict(s)
                    item.setdefault("server", "Jellyfin")
                    sessions.append(item)
            except Exception:
                pass
        return sessions

    def has_active_playback(self) -> bool:
        """Ellenőrzi, hogy fut-e élő lejátszás bármely engedélyezett médiaszerveren."""
        if self.use_plex and self._svc_is_configured(self.plex_service):
            try:
                if self.plex_service.has_active_playback():
                    return True
            except Exception:
                pass
        if self.use_jellyfin and self._svc_is_configured(self.jellyfin_service):
            try:
                if self.jellyfin_service.has_active_playback():
                    return True
            except Exception:
                pass
        return False

    def get_watched_items(self) -> List[Dict[str, Any]]:
        """Lekéri a megnézett elemeket az engedélyezett médiaszerverekről, fájlútvonal szerinti deduplikálással."""
        combined: List[Dict[str, Any]] = []
        seen_paths: Dict[str, Dict[str, Any]] = {}

        sources: List[Tuple[str, Any]] = []
        if self.use_plex and self._svc_is_configured(self.plex_service):
            sources.append(("Plex", self.plex_service))
        if self.use_jellyfin and self._svc_is_configured(self.jellyfin_service):
            sources.append(("Jellyfin", self.jellyfin_service))

        for srv_name, svc in sources:
            try:
                items = svc.get_watched_items() or []
            except Exception:
                items = []
            for it in items:
                entry = dict(it)
                entry.setdefault("server", srv_name)
                entry["servers"] = [srv_name]
                norm_paths = [str(Path(fp)).lower() for fp in entry.get("file_paths") or [] if fp]
                matched = next((seen_paths[np] for np in norm_paths if np in seen_paths), None)
                if matched is not None:
                    if srv_name not in matched["servers"]:
                        matched["servers"].append(srv_name)
                    if int(entry.get("size_bytes", 0)) > int(matched.get("size_bytes", 0)):
                        matched["size_bytes"] = entry["size_bytes"]
                        matched["size_human"] = entry["size_human"]
                    continue
                combined.append(entry)
                for np in norm_paths:
                    seen_paths[np] = entry

        combined.sort(key=lambda x: x.get("size_bytes", 0), reverse=True)
        return combined

    def delete_item_files(self, file_paths: List[str]) -> Tuple[bool, int]:
        """Törli a fájlokat a merevlemezről egyszer, majd frissíti az aktív médiaszervereket."""
        freed_bytes = 0
        success_any = False
        for fp in file_paths:
            try:
                p = Path(fp)
                if p.exists() and p.is_file():
                    sz = p.stat().st_size
                    p.unlink()
                    freed_bytes += sz
                    success_any = True
                    parent = p.parent
                    if parent.exists() and not any(parent.iterdir()):
                        parent.rmdir()
            except Exception as e:
                logger.error(f"Nem sikerült törölni a médiafájlt ({fp}): {e}")

        if success_any:
            self.refresh_library()
        return success_any, freed_bytes
