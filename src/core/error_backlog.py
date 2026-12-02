import hashlib
import json
import os
import re
import shutil
import sys
import threading
import traceback as tb_module
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from src.config.settings import get_settings


_SENSITIVE_KEY_VALUE_RE = re.compile(
    r"(?i)(password|pass|pwd|token|api_key|apikey|passkey|x-plex-token|x-emby-token|x-mediabrowser-token)"
    r"(\s*[=:]\s*['\"]?)([^'\"\s&,}\]]+)"
)
_MEDIABROWSER_AUTH_RE = re.compile(r'(?i)(Authorization\s*:\s*MediaBrowser[^\n]*Token=")([^"]+)(")')
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z\-_]{25,50}\b")
_OPENAI_API_KEY_RE = re.compile(r"\bsk-[0-9A-Za-z\-_]{20,}\b")
_NUMBERS_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_HEX_ID_RE = re.compile(r"\b[0-9a-f]{16,}\b", re.IGNORECASE)

_PLACEHOLDER_SECRETS = {
    "jelszavad",
    "your_ncore_password",
    "your_ncore_passkey",
    "ide_ird_a_plex_tokent",
    "your_plex_token",
    "ide_ird_a_jellyfin_api_kulcsot",
    "your_jellyfin_api_key",
    "ide_ird_a_tmdb_api_kulcsodat",
    "your_tmdb_api_key",
    "your_opensubtitles_api_key",
    "your_opensubtitles_password",
    "your_gemini_or_openai_api_key_here",
    "adminadmin",
}

DEFAULT_TMDB_PUBLIC_KEY = "2c46288716a18fb7aadcc2a801f3fc6b"


def classify_category(module_name: str = "", message: str = "") -> str:
    """Automatikusan besorolja a hiba forrását a modulnév és az üzenet alapján."""
    mod_l = (module_name or "").lower()
    msg_l = (message or "").lower()
    combined = f"{mod_l} {msg_l}"

    if "ncore" in combined:
        return "nCore"
    if "torrent" in combined or "qbittorrent" in combined or "hnr" in combined:
        return "qBittorrent"
    if any(k in combined for k in ("ai_subtitle", "plexsubtitler", "plex_subtitler", "gemini", "whisper", "ollama")):
        return "AI Fordító"
    if "jellyfin" in combined or "emby" in combined:
        return "Jellyfin"
    if "plex" in combined:
        return "Plex"
    if "media_server" in combined:
        return "Médiaszerver"
    if any(k in combined for k in ("organizer", "hardlink", "meghajtó", "disk_usage", "lemezterület", "transfer")):
        return "Fájlmozgatás & Lemez"
    if any(k in combined for k in ("subtitle_radar", "movie_radar", "series_radar", "audio_radar", "radar")):
        return "Radar"
    if "subtitle" in combined or "felirat" in combined or "subirat" in combined or "opensubtitles" in combined:
        return "Felirat"
    if "tmdb" in combined:
        return "TMDB"
    return "Rendszer / Vezérlő"


def suggest_hint(category: str, message: str = "", exc_type: Optional[str] = None) -> str:
    """Érthető magyar hibaelhárítási javaslatot ad az észlelt hibához."""
    msg_l = (message or "").lower()
    exc_l = (exc_type or "").lower()

    if "nincs elegendő szabad hely" in msg_l or "disk" in msg_l or "no space" in msg_l:
        return "Felszabadítandó tárhely szükséges a célmeghajtón, vagy takarítsd ki a 48h+ seedelt torrenteket a Letöltések fülön."
    if "permissionerror" in exc_l or "winerror 32" in msg_l or "locked" in msg_l or "zárol" in msg_l:
        return "A fájlt épp egy másik folyamat (pl. qBittorrent vagy vírusirtó) használja. A háttérfolyamat a következő ciklusban újrapróbálja."
    if category == "AI Fordító":
        if "429" in msg_l or "quota" in msg_l or "rate" in msg_l or "resource_exhausted" in msg_l:
            return "Elérted az AI API kvótalimitjét. Várj 1 percet, vagy válts modellre (pl. gemini-2.0-flash) a Rendszer & Beállítások fülön."
        if "ollama" in msg_l or "11434" in msg_l:
            return "A lokális Ollama szerver nem elérhető. Indítsd el az Ollama alkalmazást, vagy állíts be Gemini/OpenAI kulcsot."
        if "api" in msg_l or "kulcs" in msg_l or "key" in msg_l or "401" in msg_l or "403" in msg_l:
            return "Ellenőrizd a Gemini vagy OpenAI API kulcsot a Rendszer & Beállítások fülön az AI Feliratfordító részben."
        return "Ellenőrizd az AI Feliratfordító beállításait (API kulcs, modell és PlexSubtitler útvonal) a Rendszer & Beállítások fülön."
    if category == "nCore":
        if "bejelentkez" in msg_l or "login" in msg_l or "munkamenet" in msg_l or "passkey" in msg_l:
            return "Ellenőrizd az nCore felhasználónevet, jelszót és az esetleges kétlépcsős/passkey beállítást a Rendszer & Beállítások fülön."
        return "Átmeneti nCore hálózati vagy oldalelérési hiba. Ellenőrizd az internetkapcsolatot és az nCore elérhetőségét."
    if category == "qBittorrent":
        if "bejelentkez" in msg_l or "loginfailed" in exc_l:
            return "Hibás qBittorrent WebUI felhasználónév vagy jelszó. Ellenőrizd a qBittorrent WebUI beállításait (8080-as port)."
        return "Győződj meg róla, hogy a qBittorrent fut és a Beállítások -> WebUI (http://localhost:8080) engedélyezve van."
    if category == "Plex":
        return "Ellenőrizd, hogy fut-e a Plex Media Server, illetve érvényes-e a PLEX_SERVER_URL és az X-Plex-Token."
    if category == "Jellyfin":
        return "Ellenőrizd, hogy fut-e a Jellyfin szerver (alapértelmezett: http://localhost:8096), és érvényes-e az API kulcs a Beállítások fülön."
    if category == "Fájlmozgatás & Lemez":
        return "Ellenőrizd a forrás- és célmappák elérhetőségét (külső meghajtó csatlakoztatva van-e) és a szabad tárhelyet."
    if category == "Felirat":
        return "A külső feliratoldalak (Feliratok.eu / Subirat.net / OpenSubtitles) időszakosan lassúak lehetnek. A Felirat-Radar később automatikusan újrapróbálja."
    if category == "TMDB":
        return "TMDB lekérdezési hiba vagy időtúllépés. Ellenőrizd a hálózati kapcsolatot és a TMDB API kulcsot."
    if "timeout" in msg_l or "connect" in msg_l or "connection" in msg_l:
        return "Hálózati időtúllépés vagy külső szolgáltatás átmeneti elérhetetlensége. Ha ismétlődik, ellenőrizd az internetkapcsolatot."
    return "Nézd át az alábbi részletes kontextust és stack trace-t, vagy futtass diagnosztikát a hibakereséshez."


class ErrorBacklogService:
    """
    Perzisztens incidens- és hiba-backlog motor.

    - Loguru sinkként elkapja a WARNING / ERROR / CRITICAL eseményeket (tracebackkel együtt).
    - Deduplikálja az ismétlődő hibákat ujjlenyomat alapján (first_seen, last_seen, occurrences).
    - Maszkolja a jelszavakat, API kulcsokat és tokeneket mentés előtt.
    - Atomikusan ment a data/error_backlog.json fájlba (.bak védelemmel és AppData szinkronnal),
      és mtime_ns alapú újratöltéssel támogatja a több-folyamatos működést.
    """

    MAX_INCIDENTS = 300

    def __init__(self, data_file: Optional[Path] = None):
        if data_file is not None:
            self.data_file = Path(data_file)
        else:
            self.data_file = Path(__file__).resolve().parent.parent.parent / "data" / "error_backlog.json"

        self._lock = threading.RLock()
        self._tls = threading.local()
        self._last_mtime_ns: int = -1
        self._incidents: List[Dict[str, Any]] = []
        self._load_from_disk(force=True)

    def _get_known_secrets(self) -> List[str]:
        secrets: List[str] = []
        try:
            s = get_settings()
            candidates = [
                getattr(s, "NCORE_PASSWORD", None),
                getattr(s, "NCORE_PASSKEY", None),
                getattr(s, "PLEX_TOKEN", None),
                getattr(s, "JELLYFIN_API_KEY", None),
                getattr(s, "QBITTORRENT_PASSWORD", None),
                getattr(s, "OPENSUBTITLES_API_KEY", None),
                getattr(s, "OPENSUBTITLES_PASSWORD", None),
                getattr(s, "AI_SUBTITLER_API_KEY", None),
            ]
            for val in candidates:
                if isinstance(val, str):
                    stripped = val.strip()
                    if (
                        len(stripped) >= 4
                        and stripped.lower() not in _PLACEHOLDER_SECRETS
                        and stripped != DEFAULT_TMDB_PUBLIC_KEY
                    ):
                        secrets.append(stripped)
        except Exception:
            pass
        # Hosszabb titkok előre, hogy a részstringek ne csonkítsák őket
        secrets.sort(key=len, reverse=True)
        return secrets

    def sanitize_secrets(self, value: Any) -> Any:
        """Eltávolítja vagy maszkolja az érzékeny hitelesítő adatokat tetszőleges adatstruktúrából."""
        if isinstance(value, str):
            text = value
            for secret in self._get_known_secrets():
                if secret in text:
                    text = text.replace(secret, "[MASZKOLVA]")
            text = _SENSITIVE_KEY_VALUE_RE.sub(r"\1\2[MASZKOLVA]", text)
            text = _MEDIABROWSER_AUTH_RE.sub(r"\1[MASZKOLVA]\3", text)
            text = _GOOGLE_API_KEY_RE.sub("[MASZKOLVA]", text)
            text = _OPENAI_API_KEY_RE.sub("[MASZKOLVA]", text)
            return text
        if isinstance(value, dict):
            cleaned: Dict[str, Any] = {}
            for k, v in value.items():
                k_str = str(k)
                if any(s in k_str.lower() for s in ("password", "passkey", "token", "api_key", "secret")):
                    cleaned[k_str] = "[MASZKOLVA]" if v else ""
                else:
                    cleaned[k_str] = self.sanitize_secrets(v)
            return cleaned
        if isinstance(value, list):
            return [self.sanitize_secrets(item) for item in value]
        if isinstance(value, Path):
            return str(value)
        return value

    def _compute_fingerprint(self, severity: str, category: str, source_loc: str, message: str) -> str:
        norm = _HEX_ID_RE.sub("<ID>", (message or "").lower())
        norm = _NUMBERS_RE.sub("#", norm)
        norm = re.sub(r"\s+", " ", norm).strip()[:120]
        raw = f"{severity}|{category}|{source_loc}|{norm}"
        return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:12]

    def _load_from_disk(self, force: bool = False) -> None:
        with self._lock:
            bak_path = self.data_file.with_suffix(self.data_file.suffix + ".bak")
            try:
                if self.data_file.exists():
                    mtime_ns = self.data_file.stat().st_mtime_ns
                    if not force and mtime_ns == self._last_mtime_ns:
                        return
                    content = self.data_file.read_text(encoding="utf-8").strip()
                    if content:
                        loaded = json.loads(content)
                        if isinstance(loaded, list):
                            self._incidents = loaded
                            self._last_mtime_ns = mtime_ns
                            return
            except Exception:
                pass

            if bak_path.exists():
                try:
                    bak_content = bak_path.read_text(encoding="utf-8").strip()
                    if bak_content:
                        loaded_bak = json.loads(bak_content)
                        if isinstance(loaded_bak, list):
                            self._incidents = loaded_bak
                            self._save_raw()
                            return
                except Exception:
                    pass

            if force and not self._incidents:
                self._incidents = []

    def _save_raw(self) -> bool:
        """
        Biztonságos atomikus mentés anélkül, hogy loguru.logger-t hívna
        (elkerülve a rekurzív sink hurok kockázatát).
        """
        tmp_path = None
        try:
            self.data_file.parent.mkdir(parents=True, exist_ok=True)
            unique_suffix = f".{os.getpid()}_{threading.get_ident()}.tmp"
            tmp_path = self.data_file.with_suffix(self.data_file.suffix + unique_suffix)
            bak_path = self.data_file.with_suffix(self.data_file.suffix + ".bak")

            trimmed = self._incidents[: self.MAX_INCIDENTS]
            self._incidents = trimmed
            payload = json.dumps(trimmed, indent=2, ensure_ascii=False)
            tmp_path.write_text(payload, encoding="utf-8")

            if self.data_file.exists() and self.data_file.stat().st_size > 0:
                try:
                    shutil.copy2(self.data_file, bak_path)
                except Exception:
                    pass

            os.replace(tmp_path, self.data_file)
            try:
                self._last_mtime_ns = self.data_file.stat().st_mtime_ns
            except Exception:
                pass

            try:
                if "data" in self.data_file.parts:
                    appdata = os.environ.get("APPDATA")
                    if appdata:
                        appdata_data = Path(appdata) / "NcoreMediaDownloader" / "data"
                        appdata_data.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(self.data_file, appdata_data / self.data_file.name)
            except Exception:
                pass

            return True
        except Exception as err:
            try:
                if tmp_path and tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            if sys.stderr:
                try:
                    sys.stderr.write(f"[ErrorBacklog] Mentési hiba: {err}\n")
                except Exception:
                    pass
            return False

    def _collect_runtime_context(self, base_context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        ctx: Dict[str, Any] = {
            "pid": os.getpid(),
            "thread": threading.current_thread().name,
        }
        try:
            s = get_settings()
            for label, dir_path in (("temp_free_gb", s.DOWNLOAD_TEMP_DIR), ("media_free_gb", s.PLEX_MOVIES_DIR)):
                if dir_path and Path(dir_path).exists():
                    usage = shutil.disk_usage(dir_path)
                    ctx[label] = round(usage.free / (1024 ** 3), 2)
        except Exception:
            pass

        if base_context:
            for k, v in base_context.items():
                ctx[str(k)] = v
        return self.sanitize_secrets(ctx)

    def record_incident(
        self,
        severity: str,
        message: str,
        category: Optional[str] = None,
        source_location: str = "",
        exception_type: Optional[str] = None,
        traceback_text: str = "",
        media_title: Optional[str] = None,
        task_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Rögzít vagy deduplikál egy strukturált hibát / figyelmeztetést a perzisztens backlogban."""
        if getattr(self._tls, "in_backlog", False):
            return None

        self._tls.in_backlog = True
        try:
            with self._lock:
                self._load_from_disk(force=False)

                sev = (severity or "ERROR").upper()
                if sev not in ("CRITICAL", "ERROR", "WARNING"):
                    sev = "ERROR"

                clean_msg = self.sanitize_secrets(str(message or "")).strip()
                if not clean_msg:
                    clean_msg = "Ismeretlen hibaüzenet"

                resolved_cat = category or classify_category(source_location, clean_msg)
                clean_tb = self.sanitize_secrets(traceback_text or "").strip()
                clean_ctx = self._collect_runtime_context(context)
                hint = suggest_hint(resolved_cat, clean_msg, exception_type)

                fp = self._compute_fingerprint(sev, resolved_cat, source_location, clean_msg)
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                for idx, existing in enumerate(self._incidents):
                    if existing.get("fingerprint") == fp and not existing.get("resolved", False):
                        existing["occurrences"] = int(existing.get("occurrences", 1)) + 1
                        existing["last_seen"] = now_str
                        existing["message"] = clean_msg
                        if media_title and not existing.get("media_title"):
                            existing["media_title"] = str(media_title)
                        if task_id and not existing.get("task_id"):
                            existing["task_id"] = str(task_id)
                        if clean_tb:
                            existing["traceback"] = clean_tb
                        if exception_type:
                            existing["exception_type"] = exception_type
                        existing["context"] = clean_ctx
                        # Mozgatás az élére, hogy a legfrissebb legyen elöl
                        if idx > 0:
                            self._incidents.pop(idx)
                            self._incidents.insert(0, existing)
                        self._save_raw()
                        return existing

                incident = {
                    "incident_id": f"INC-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}",
                    "fingerprint": fp,
                    "severity": sev,
                    "category": resolved_cat,
                    "first_seen": now_str,
                    "last_seen": now_str,
                    "occurrences": 1,
                    "resolved": False,
                    "media_title": str(media_title) if media_title else None,
                    "task_id": str(task_id) if task_id else None,
                    "message": clean_msg,
                    "hint": hint,
                    "source_location": source_location,
                    "exception_type": exception_type,
                    "traceback": clean_tb,
                    "context": clean_ctx,
                }
                self._incidents.insert(0, incident)
                self._save_raw()
                return incident
        finally:
            self._tls.in_backlog = False

    def loguru_sink(self, message) -> None:
        """Loguru sink WARNING / ERROR / CRITICAL események automatikus rögzítéséhez."""
        if getattr(self._tls, "in_backlog", False):
            return
        try:
            record = message.record
            level_name = record["level"].name
            if level_name not in ("WARNING", "ERROR", "CRITICAL"):
                return

            mod_name = str(record.get("name") or "")
            func_name = str(record.get("function") or "")
            line_no = record.get("line") or 0
            source_loc = f"{mod_name}:{func_name}:{line_no}" if mod_name else ""

            exc = record.get("exception")
            exc_type = None
            tb_text = ""
            if exc is not None:
                try:
                    exc_type = exc.type.__name__ if exc.type else None
                    tb_text = "".join(tb_module.format_exception(exc.type, exc.value, exc.traceback))
                except Exception:
                    tb_text = ""

            extra = dict(record.get("extra") or {})
            media_title = extra.pop("media_title", None)
            task_id = extra.pop("task_id", None)
            explicit_cat = extra.pop("category", None)
            extra_ctx = extra.pop("context", None)
            ctx = dict(extra_ctx) if isinstance(extra_ctx, dict) else {}
            if extra:
                ctx.update(extra)

            self.record_incident(
                severity=level_name,
                message=str(record.get("message") or ""),
                category=explicit_cat,
                source_location=source_loc,
                exception_type=exc_type,
                traceback_text=tb_text,
                media_title=media_title,
                task_id=task_id,
                context=ctx or None,
            )
        except Exception:
            pass

    def get_incidents(
        self,
        severity: Optional[str] = None,
        category: Optional[str] = None,
        unresolved_only: bool = False,
        search_query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Lekéri a mentett incidenseket opcionális szűréssel."""
        with self._lock:
            self._load_from_disk(force=False)
            items = list(self._incidents)

        if severity and severity.upper() != "ALL":
            target_sev = severity.upper()
            items = [x for x in items if x.get("severity") == target_sev]
        if category and category != "ALL":
            items = [x for x in items if x.get("category") == category]
        if unresolved_only:
            items = [x for x in items if not x.get("resolved", False)]
        if search_query and search_query.strip():
            q = search_query.strip().lower()
            items = [
                x for x in items
                if q in (x.get("message") or "").lower()
                or q in (x.get("category") or "").lower()
                or q in (x.get("media_title") or "").lower()
                or q in (x.get("source_location") or "").lower()
                or q in (x.get("hint") or "").lower()
            ]
        return items

    def get_summary_counts(self) -> Dict[str, int]:
        """Összesített statisztika a UI számlálókhoz és jelvényekhez."""
        with self._lock:
            self._load_from_disk(force=False)
            total = len(self._incidents)
            unresolved_list = [x for x in self._incidents if not x.get("resolved", False)]
            errors_unresolved = sum(1 for x in unresolved_list if x.get("severity") in ("ERROR", "CRITICAL"))
            warnings_unresolved = sum(1 for x in unresolved_list if x.get("severity") == "WARNING")
            return {
                "total": total,
                "unresolved": len(unresolved_list),
                "errors_unresolved": errors_unresolved,
                "warnings_unresolved": warnings_unresolved,
                "resolved": total - len(unresolved_list),
            }

    def mark_resolved(self, incident_id: str, resolved: bool = True) -> bool:
        with self._lock:
            self._load_from_disk(force=False)
            for item in self._incidents:
                if item.get("incident_id") == incident_id:
                    item["resolved"] = resolved
                    self._save_raw()
                    return True
            return False

    def mark_all_resolved(self) -> int:
        with self._lock:
            self._load_from_disk(force=False)
            changed = 0
            for item in self._incidents:
                if not item.get("resolved", False):
                    item["resolved"] = True
                    changed += 1
            if changed:
                self._save_raw()
            return changed

    def remove_incident(self, incident_id: str) -> bool:
        with self._lock:
            self._load_from_disk(force=False)
            before = len(self._incidents)
            self._incidents = [x for x in self._incidents if x.get("incident_id") != incident_id]
            if len(self._incidents) != before:
                self._save_raw()
                return True
            return False

    def clear_resolved(self) -> int:
        with self._lock:
            self._load_from_disk(force=False)
            before = len(self._incidents)
            self._incidents = [x for x in self._incidents if not x.get("resolved", False)]
            removed = before - len(self._incidents)
            if removed:
                self._save_raw()
            return removed

    def clear_all(self) -> bool:
        with self._lock:
            self._incidents = []
            return self._save_raw()

    def export_as_json(self) -> str:
        with self._lock:
            self._load_from_disk(force=False)
            return json.dumps(self._incidents, indent=2, ensure_ascii=False)

    def export_as_markdown(self) -> str:
        incidents = self.get_incidents()
        summary = self.get_summary_counts()
        lines = [
            "# Hiba-Backlog Jelentés",
            "",
            f"- **Generálva:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"- **Összes incidens:** {summary['total']}",
            f"- **Nyitott (megoldatlan):** {summary['unresolved']} (Hiba/Kritikus: {summary['errors_unresolved']}, Figyelmeztetés: {summary['warnings_unresolved']})",
            f"- **Megoldott:** {summary['resolved']}",
            "",
            "---",
            "",
        ]
        if not incidents:
            lines.append("Jelenleg nincs rögzített incidens a backlogban.")
            return "\n".join(lines)

        for inc in incidents:
            status_txt = "MEGOLDVA" if inc.get("resolved") else "NYITOTT"
            lines.append(
                f"## [{inc.get('severity')}] {inc.get('category')} ({status_txt}) - {inc.get('incident_id')}"
            )
            lines.append(
                f"- **Időszak:** {inc.get('first_seen')} -> {inc.get('last_seen')} (**{inc.get('occurrences', 1)}x**)"
            )
            if inc.get("media_title"):
                lines.append(f"- **Média:** {inc.get('media_title')}")
            if inc.get("source_location"):
                lines.append(f"- **Forráshely:** `{inc.get('source_location')}`")
            lines.append(f"- **Üzenet:** {inc.get('message')}")
            if inc.get("hint"):
                lines.append(f"- **Javaslat:** {inc.get('hint')}")
            if inc.get("traceback"):
                lines.extend(["", "```python", inc["traceback"], "```"])
            lines.extend(["", "---", ""])
        return "\n".join(lines)


_GLOBAL_BACKLOG_LOCK = threading.Lock()
_GLOBAL_BACKLOG: Optional[ErrorBacklogService] = None


def get_error_backlog(data_file: Optional[Path] = None) -> ErrorBacklogService:
    """Visszaadja a globális (vagy teszt esetén egyedi elérési utas) ErrorBacklogService példányt."""
    global _GLOBAL_BACKLOG
    if data_file is not None:
        return ErrorBacklogService(data_file=data_file)
    with _GLOBAL_BACKLOG_LOCK:
        if _GLOBAL_BACKLOG is None:
            _GLOBAL_BACKLOG = ErrorBacklogService()
        return _GLOBAL_BACKLOG
