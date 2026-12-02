import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import httpx
from loguru import logger

from src.config.settings import get_settings


class JellyfinService:
    """
    Jellyfin Médiaszerver REST API integráció (külső Python függőség nélkül, httpx-szel).
    Támogatja a könyvtárfrissítést, az IMDb/TMDB és cím alapú médiajelenlét ellenőrzést,
    az aktív lejátszási munkamenetek figyelését és a megnézett tartalmak listázását.
    """

    CLIENT_HEADER = (
        'MediaBrowser Client="NcoreMediaDownloader", '
        'Device="WindowsPC", DeviceId="ncore-media-downloader-v2", Version="2.1.0"'
    )

    def __init__(
        self,
        server_url: Optional[str] = None,
        api_key: Optional[str] = None,
        user_id: Optional[str] = None,
    ):
        settings = get_settings()
        raw_url = settings.JELLYFIN_SERVER_URL if server_url is None else server_url
        self.server_url = (raw_url or "").rstrip("/")
        self.api_key = settings.JELLYFIN_API_KEY if api_key is None else api_key
        self.user_id = settings.JELLYFIN_USER_ID if user_id is None else user_id
        self.auto_refresh = getattr(settings, "AUTO_REFRESH_JELLYFIN", True)

        self.server_name: Optional[str] = None
        self.server_version: Optional[str] = None
        self._connected: bool = False

        transport = httpx.HTTPTransport(retries=2)
        self.client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(6.0, connect=3.0),
            follow_redirects=True,
        )

        # Gyorsítótárak (120s has_media TTL + 300s könyvtár-index)
        self._has_media_cache: Dict[Tuple[Any, ...], Tuple[bool, float]] = {}
        self._cache_ttl: float = 120.0
        self._library_index: Dict[str, Any] = {"imdb": set(), "tmdb": set(), "items": []}
        self._library_index_loaded: bool = False
        self._library_index_ts: float = 0.0
        self._index_ttl: float = 300.0

    @property
    def is_configured(self) -> bool:
        return self._is_configured()

    def _is_configured(self) -> bool:
        return bool(
            self.server_url
            and self.api_key
            and self.api_key not in ("ide_ird_a_jellyfin_api_kulcsot", "your_jellyfin_api_key")
        )

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Authorization": self.CLIENT_HEADER,
        }
        if self.api_key:
            headers["X-Emby-Token"] = self.api_key
            headers["Authorization"] = f'{self.CLIENT_HEADER}, Token="{self.api_key}"'
        return headers

    @staticmethod
    def authenticate_by_name(server_url: str, username: str, password: str) -> Dict[str, Any]:
        """
        Belépés a Jellyfin szerverre felhasználónévvel és jelszóval,
        automatikusan megszerezve az AccessToken-t és a UserId-t.
        """
        clean_url = (server_url or "").strip().rstrip("/")
        if not clean_url:
            return {"success": False, "message": "A Jellyfin szerver URL nincs megadva."}
        if not username:
            return {"success": False, "message": "A Jellyfin felhasználónév nincs megadva."}

        try:
            headers = {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": JellyfinService.CLIENT_HEADER,
            }
            with httpx.Client(timeout=httpx.Timeout(8.0, connect=4.0), follow_redirects=True) as cli:
                resp = cli.post(
                    f"{clean_url}/Users/AuthenticateByName",
                    json={"Username": username, "Pw": password or ""},
                    headers=headers,
                )
            if resp.status_code != 200:
                return {
                    "success": False,
                    "message": f"Sikertelen Jellyfin belépés (HTTP {resp.status_code}). Ellenőrizd az adatokat!",
                }
            data = resp.json()
            token = data.get("AccessToken")
            user_obj = data.get("User") or {}
            uid = user_obj.get("Id")
            uname = user_obj.get("Name") or username
            if not token:
                return {"success": False, "message": "A Jellyfin nem adott vissza AccessToken-t."}
            return {
                "success": True,
                "token": token,
                "user_id": uid,
                "username": uname,
                "server_url": clean_url,
            }
        except Exception as e:
            logger.error(f"Jellyfin hitelesítési hiba ({clean_url}): {e}")
            return {"success": False, "message": f"Nem sikerült kapcsolódni a Jellyfinhez: {e}"}

    def save_and_apply_credentials(
        self,
        api_key: str,
        server_url: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> bool:
        """Elmenti a Jellyfin API kulcsot / tokent (és opcionálisan URL-t, UserId-t) a .env-be és csatlakozik."""
        from src.config.settings import save_settings

        updates: Dict[str, Any] = {"JELLYFIN_API_KEY": api_key}
        if server_url:
            updates["JELLYFIN_SERVER_URL"] = server_url.rstrip("/")
        if user_id:
            updates["JELLYFIN_USER_ID"] = user_id

        ok = save_settings(updates)
        if ok:
            self.api_key = api_key
            if server_url:
                self.server_url = server_url.rstrip("/")
            if user_id:
                self.user_id = user_id
            self.clear_cache()
            return self.connect()
        return False

    def _resolve_default_user_id(self) -> Optional[str]:
        if self.user_id:
            return self.user_id
        if not self._is_configured():
            return None
        try:
            resp = self.client.get(f"{self.server_url}/Users", headers=self._headers())
            if resp.status_code == 200:
                users = resp.json() or []
                if isinstance(users, list) and users:
                    admin_user = next(
                        (u for u in users if (u.get("Policy") or {}).get("IsAdministrator")),
                        users[0],
                    )
                    self.user_id = admin_user.get("Id")
                    return self.user_id
        except Exception as e:
            logger.debug(f"Jellyfin felhasználó feloldási figyelmeztetés: {e}")
        return None

    def connect(self) -> bool:
        """Csatlakozik a Jellyfin szerverhez és ellenőrzi a hitelesítést."""
        if not self._is_configured():
            logger.debug("Jellyfin szerver URL vagy API kulcs nincs konfigurálva.")
            self._connected = False
            return False

        try:
            logger.info(f"Csatlakozás a Jellyfin szerverhez: {self.server_url}...")
            resp = self.client.get(f"{self.server_url}/System/Info", headers=self._headers())
            if resp.status_code == 401:
                logger.error("Jellyfin hitelesítési hiba (HTTP 401)! Érvénytelen API kulcs vagy token.")
                self._connected = False
                return False
            resp.raise_for_status()
            info = resp.json() or {}
            self.server_name = info.get("ServerName") or "Jellyfin"
            self.server_version = info.get("Version") or "?"
            self._connected = True
            if not self.user_id:
                self._resolve_default_user_id()
            logger.info(
                f"Sikeres kapcsolat a Jellyfinhez! Szerver név: '{self.server_name}', Verzió: {self.server_version}"
            )
            return True
        except Exception as e:
            logger.error(f"Nem sikerült csatlakozni a Jellyfin szerverhez ({self.server_url}): {e}")
            self._connected = False
            return False

    def is_connected(self) -> bool:
        return self._connected

    def clear_cache(self) -> None:
        """Kiüríti a meglévő Jellyfin gyorsítótárakat."""
        self._has_media_cache.clear()
        self._library_index = {"imdb": set(), "tmdb": set(), "items": []}
        self._library_index_loaded = False
        self._library_index_ts = 0.0

    def get_library_folders(self) -> List[Dict[str, Any]]:
        """Lekéri a Jellyfin könyvtárakat (Filmek, Sorozatok stb.)."""
        if not self.is_connected() and not self.connect():
            return []
        try:
            resp = self.client.get(f"{self.server_url}/Library/VirtualFolders", headers=self._headers())
            if resp.status_code == 200:
                data = resp.json()
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.debug(f"Jellyfin könyvtárak lekérdezési figyelmeztetés: {e}")
        return []

    def refresh_library(self, media_type: str = "all") -> bool:
        """
        Jellyfin könyvtárfrissítés triggerelése ('movie', 'show' vagy 'all').
        Célzott mappaszkennelést futtat, ha elérhető a VirtualFolders, egyébként teljes /Library/Refresh-t.
        """
        if not self.auto_refresh:
            logger.info("Automatikus Jellyfin frissítés ki van kapcsolva a beállításokban.")
            return True

        if not self.is_connected() and not self.connect():
            logger.warning("Jellyfin könyvtárfrissítés kihagyva (nincs aktív szerver kapcsolat).")
            return False

        try:
            scanned_specific = False
            if media_type in ("movie", "show"):
                target_collection = "movies" if media_type == "movie" else "tvshows"
                folders = self.get_library_folders()
                for folder in folders:
                    coll_type = (folder.get("CollectionType") or "").lower()
                    item_id = folder.get("ItemId")
                    if coll_type == target_collection and item_id:
                        r = self.client.post(
                            f"{self.server_url}/Items/{item_id}/Refresh",
                            params={"Recursive": "true"},
                            headers=self._headers(),
                        )
                        if r.status_code in (200, 202, 204):
                            logger.info(f"Jellyfin szekció frissítve: '{folder.get('Name', target_collection)}'")
                            scanned_specific = True

            if not scanned_specific:
                resp = self.client.post(f"{self.server_url}/Library/Refresh", headers=self._headers())
                if resp.status_code not in (200, 202, 204):
                    logger.warning(f"Jellyfin könyvtárfrissítés sikertelen (HTTP {resp.status_code})")
                    return False
                logger.info("Jellyfin teljes könyvtárfrissítés sikeresen elindítva!")

            self.clear_cache()
            return True
        except Exception as e:
            logger.error(f"Hiba a Jellyfin könyvtárfrissítés során: {e}")
            return False

    def refresh_movies(self) -> bool:
        return self.refresh_library(media_type="movie")

    def refresh_series(self) -> bool:
        return self.refresh_library(media_type="show")

    def _fetch_items(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Lekéri az elemeket globális /Items vagy /Users/{id}/Items végpontról."""
        try:
            resp = self.client.get(f"{self.server_url}/Items", params=params, headers=self._headers())
            if resp.status_code == 200:
                return (resp.json() or {}).get("Items", [])
        except Exception:
            pass

        uid = self._resolve_default_user_id()
        if uid:
            try:
                resp = self.client.get(f"{self.server_url}/Users/{uid}/Items", params=params, headers=self._headers())
                if resp.status_code == 200:
                    return (resp.json() or {}).get("Items", [])
            except Exception as e:
                logger.debug(f"Jellyfin /Users/Items lekérési hiba: {e}")
        return []

    def preload_library_index(self) -> bool:
        """
        Betölti a Jellyfin könyvtár teljes gyorsindexét memóriába (300 mp TTL),
        beleértve az IMDb/TMDB ProviderIds kulcsokat és címeket.
        """
        now = time.time()
        if self._library_index_loaded and (now - self._library_index_ts) < self._index_ttl:
            return True

        if not self._is_configured():
            return False
        if not self.is_connected() and not self.connect():
            return False

        try:
            raw_items = self._fetch_items({
                "Recursive": "true",
                "IncludeItemTypes": "Movie,Series",
                "Fields": "OriginalTitle,ProductionYear,ProviderIds",
            })
            imdb_ids = set()
            tmdb_ids = set()
            items_index = []

            for it in raw_items:
                p_title = (it.get("Name") or "").strip().lower()
                p_orig = (it.get("OriginalTitle") or "").strip().lower()
                p_year = it.get("ProductionYear")
                items_index.append((p_title, p_orig, p_year))

                prov = it.get("ProviderIds") or {}
                j_imdb = prov.get("Imdb") or prov.get("imdb")
                if j_imdb:
                    imdb_ids.add(str(j_imdb).strip().lower())
                j_tmdb = prov.get("Tmdb") or prov.get("tmdb")
                if j_tmdb and str(j_tmdb).isdigit():
                    tmdb_ids.add(int(j_tmdb))

            self._library_index = {"imdb": imdb_ids, "tmdb": tmdb_ids, "items": items_index}
            self._library_index_loaded = True
            self._library_index_ts = now
            return True
        except Exception as e:
            logger.debug(f"Jellyfin könyvtár-index betöltési figyelmeztetés: {e}")
            return False

    def has_media(
        self,
        title: str,
        year: Optional[int] = None,
        alt_title: Optional[str] = None,
        imdb_id: Optional[str] = None,
        tmdb_id: Optional[int] = None,
    ) -> bool:
        """Ellenőrzi, hogy a film vagy sorozat már szerepel-e a Jellyfin könyvtárban."""
        if not title and not alt_title and not imdb_id and not tmdb_id:
            return False

        clean_title = (title or "").strip().lower()
        clean_alt = (alt_title or "").strip().lower()
        clean_imdb = (imdb_id or "").strip().lower()
        cache_key = (clean_title, clean_alt, year, clean_imdb, tmdb_id)
        now = time.time()

        if cache_key in self._has_media_cache:
            res_val, ts = self._has_media_cache[cache_key]
            if now - ts < self._cache_ttl:
                return res_val

        if not self._is_configured():
            return False

        # Először gyorsindex használata, ha már be van töltve
        if self._library_index_loaded and (now - self._library_index_ts) < self._index_ttl:
            found_idx = False
            if clean_imdb and clean_imdb in self._library_index.get("imdb", set()):
                found_idx = True
            elif tmdb_id and tmdb_id in self._library_index.get("tmdb", set()):
                found_idx = True
            else:
                for p_title, p_orig, p_year in self._library_index.get("items", []):
                    matches = (
                        (clean_title and (p_title == clean_title or p_orig == clean_title))
                        or (clean_alt and (p_title == clean_alt or p_orig == clean_alt))
                    )
                    if matches:
                        if year and p_year:
                            if abs(int(p_year) - int(year)) <= 1:
                                found_idx = True
                                break
                        else:
                            found_idx = True
                            break
            self._has_media_cache[cache_key] = (found_idx, now)
            return found_idx

        if not self.is_connected() and not self.connect():
            return False

        try:
            search_queries = []
            for q in [title, alt_title]:
                if q and q.strip() and q.strip() not in search_queries:
                    search_queries.append(q.strip())

            found = False
            for sq in search_queries:
                results = self._fetch_items({
                    "SearchTerm": sq,
                    "Recursive": "true",
                    "IncludeItemTypes": "Movie,Series",
                    "Fields": "OriginalTitle,ProductionYear,ProviderIds",
                })
                for res in results:
                    prov = res.get("ProviderIds") or {}
                    r_imdb = str(prov.get("Imdb") or prov.get("imdb") or "").strip().lower()
                    r_tmdb = prov.get("Tmdb") or prov.get("tmdb")
                    if clean_imdb and r_imdb and clean_imdb == r_imdb:
                        found = True
                        break
                    if tmdb_id and r_tmdb and str(tmdb_id) == str(r_tmdb):
                        found = True
                        break

                    j_title = (res.get("Name") or "").strip().lower()
                    j_orig = (res.get("OriginalTitle") or "").strip().lower()
                    matches = (
                        (clean_title and (j_title == clean_title or j_orig == clean_title))
                        or (clean_alt and (j_title == clean_alt or j_orig == clean_alt))
                    )
                    if matches:
                        j_year = res.get("ProductionYear")
                        if year and j_year:
                            if abs(int(j_year) - int(year)) <= 1:
                                found = True
                                break
                        else:
                            found = True
                            break
                if found:
                    break

            self._has_media_cache[cache_key] = (found, now)
            return found
        except Exception:
            self._has_media_cache[cache_key] = (False, now)
            return False

    def get_active_sessions(self) -> List[Dict[str, Any]]:
        """Lekéri a Jellyfin szerveren jelenleg aktív lejátszási munkameneteket."""
        if not self.is_connected() and not self.connect():
            return []

        active: List[Dict[str, Any]] = []
        try:
            resp = self.client.get(f"{self.server_url}/Sessions", headers=self._headers())
            if resp.status_code != 200:
                return []
            sessions = resp.json() or []
            for s in sessions:
                now_playing = s.get("NowPlayingItem")
                if not now_playing:
                    continue
                play_state = s.get("PlayState") or {}
                is_paused = bool(play_state.get("IsPaused", False))
                active.append({
                    "user": s.get("UserName") or "Felhasználó",
                    "player": s.get("DeviceName") or s.get("Client") or "Kliens",
                    "title": now_playing.get("SeriesName") or now_playing.get("Name") or "Média",
                    "state": "paused" if is_paused else "playing",
                    "bandwidth": None,
                    "server": "Jellyfin",
                })
            return active
        except Exception as e:
            logger.debug(f"Jellyfin munkamenet lekérdezési figyelmeztetés: {e}")
            return []

    def has_active_playback(self) -> bool:
        """Igazat ad vissza, ha valaki éppen lejátszást folytat a Jellyfinen (nem szüneteltetett)."""
        sessions = self.get_active_sessions()
        return any(s.get("state") in ("playing", "buffering") for s in sessions)

    def get_watched_items(self) -> List[Dict[str, Any]]:
        """Lekéri a Jellyfinben már megnézett (IsPlayed=true) filmeket és epizódokat."""
        if not self.is_connected() and not self.connect():
            return []

        uid = self._resolve_default_user_id()
        if not uid:
            logger.debug("Jellyfin megnézett elemekhez nem található UserId.")
            return []

        watched_items: List[Dict[str, Any]] = []
        try:
            resp = self.client.get(
                f"{self.server_url}/Users/{uid}/Items",
                params={
                    "Recursive": "true",
                    "IsPlayed": "true",
                    "IncludeItemTypes": "Movie,Episode",
                    "Fields": "Path,MediaSources,ProductionYear,UserData",
                },
                headers=self._headers(),
            )
            if resp.status_code != 200:
                return []
            items = (resp.json() or {}).get("Items", [])
            for m in items:
                file_paths: List[str] = []
                total_bytes = 0
                raw_path = m.get("Path")
                if raw_path:
                    file_paths.append(raw_path)

                for ms in m.get("MediaSources") or []:
                    ms_path = ms.get("Path")
                    if ms_path and ms_path not in file_paths:
                        file_paths.append(ms_path)
                    ms_size = ms.get("Size")
                    if isinstance(ms_size, int) and ms_size > 0:
                        total_bytes += ms_size

                if total_bytes == 0 and file_paths:
                    for fp in file_paths:
                        try:
                            p = Path(fp)
                            if p.exists() and p.is_file():
                                total_bytes += p.stat().st_size
                        except Exception:
                            pass

                user_data = m.get("UserData") or {}
                last_v = user_data.get("LastPlayedDate")
                last_v_str = str(last_v)[:16].replace("T", " ") if last_v else "Ismeretlen"
                size_gb = total_bytes / (1024 ** 3)
                item_type = "movie" if (m.get("Type") or "").lower() == "movie" else "show"

                title_display = m.get("Name") or "N/A"
                if m.get("SeriesName") and item_type == "show":
                    title_display = f"{m['SeriesName']} - {title_display}"

                watched_items.append({
                    "rating_key": str(m.get("Id", "")),
                    "title": title_display,
                    "year": m.get("ProductionYear"),
                    "type": item_type,
                    "size_bytes": total_bytes,
                    "size_human": f"{size_gb:.2f} GB" if size_gb >= 1.0 else f"{total_bytes / (1024 ** 2):.1f} MB",
                    "file_paths": file_paths,
                    "last_viewed_at": last_v_str,
                    "view_count": int(user_data.get("PlayCount") or 1),
                    "server": "Jellyfin",
                })

            watched_items.sort(key=lambda x: x["size_bytes"], reverse=True)
            return watched_items
        except Exception as e:
            logger.error(f"Hiba a megnézett Jellyfin elemek lekérdezésekor: {e}")
            return []

    def delete_item_files(self, file_paths: List[str]) -> Tuple[bool, int]:
        """Törli a megnézett médiafájlokat a lemezről, és frissíti a Jellyfin könyvtárat."""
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
