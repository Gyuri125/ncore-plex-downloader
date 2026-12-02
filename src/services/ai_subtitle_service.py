import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from loguru import logger

from src.config.settings import get_settings
from src.core.atomic_storage import atomic_save_json
from src.models.media import MediaItem, MediaType, TorrentRelease
from src.services.subtitle_service import SubtitleService

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PLACEHOLDER_KEY = "YOUR_GEMINI_OR_OPENAI_API_KEY_HERE"
_VIDEO_EXTENSIONS = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv"}
_TEXT_SUBTITLE_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}

_SERIES_RE = re.compile(r"^(.*?)[._ -]+[Ss](\d{1,2})[Ee](\d{1,2})", re.IGNORECASE)
_ALT_SERIES_RE = re.compile(r"^(.*?)[._ -]+(\d{1,2})x(\d{1,2})", re.IGNORECASE)
_SEASON_DIR_RE = re.compile(r"(season|évad)\s*\d+", re.IGNORECASE)
_LLM_LINE_RE = re.compile(r"^\s*\[(\d+)\]\s*(.*)$")
_STREAM_LINE_RE = re.compile(
    r"Stream #0:(\d+)(?:\(([\w\-]+)\))?.*?: Subtitle:\s*(\w+)(.*)$",
    re.IGNORECASE,
)

_HALLUCINATION_REGEXES = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"^[\s\.,!\?\-_]*$",
        r"\bthank you for watching\b",
        r"\bplease subscribe\b",
        r"\bsubscribe to\b",
        r"\blike and subscribe\b",
        r"\bsubtitles by\b",
        r"\btranscribed by\b",
        r"\bclosed captions by\b",
        r"\bcaptioned by\b",
        r"\bamara\.org\b",
        r"\bmoztw\.org\b",
        r"\btranslated by\b",
        r"^[\u266a\u266b\s]+$",
    ]
]

_SYSTEM_PROMPT_TEMPLATE = """You are a professional Hungarian movie and TV series subtitle translator.
Your task is to translate the provided subtitle blocks into {target_language}.

Rules you MUST follow strictly:
1. The input format is a list of lines starting with an ID like: [ID] Subtitle text
2. You must output the EXACT SAME IDs in the EXACT SAME format. Do not skip any ID.
3. The translation must sound natural in {target_language}, matching the tone and context of movies. Use appropriate colloquialisms or slang if the original text uses them.
4. Keep the text concise to fit on a screen (avoid overly long explanations).
5. If you see ' \\n ' in the text, it means a line break in the subtitle. Keep it or adjust it so the subtitle remains readable on screen (max 2 lines per block).
6. DO NOT add any extra conversational text (like "Here is the translation"). ONLY return the translated blocks.
7. If previous context is provided under '[PREVIOUS SCENE CONTEXT]', use it strictly to maintain narrative tone, consistency, pronouns, and polite/informal address (tegezés/magázódás in Hungarian). DO NOT re-translate or output the context lines! ONLY translate the lines under '[BLOCKS TO TRANSLATE]'.

Additional instructions: {style_hint}
{extra_context}
"""


@dataclass
class SrtBlock:
    """Egyetlen SRT feliratblokk indexszel és időbélyeggel."""

    index: int
    timestamp: str
    text: str

    def to_string(self) -> str:
        return f"{self.index}\n{self.timestamp}\n{self.text}\n"


def parse_srt_text(content: str) -> List[SrtBlock]:
    """SRT szöveget bont SrtBlock objektumok listájára."""
    if not content:
        return []
    normalized = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    blocks: List[SrtBlock] = []
    for raw_block in re.split(r"\n\s*\n", normalized):
        lines = [ln.rstrip() for ln in raw_block.strip().split("\n")]
        if len(lines) < 3:
            continue
        try:
            idx = int(lines[0].strip())
        except ValueError:
            continue
        timestamp = lines[1].strip()
        if "-->" not in timestamp:
            continue
        text = "\n".join(lines[2:]).strip()
        blocks.append(SrtBlock(index=idx, timestamp=timestamp, text=text))
    return blocks


def blocks_to_srt_text(blocks: List[SrtBlock]) -> str:
    """SrtBlock listából szabványos UTF-8 SRT tartalmat állít elő."""
    return "\n".join(block.to_string() for block in blocks) + ("\n" if blocks else "")


def blocks_to_llm_format(blocks: List[SrtBlock]) -> str:
    """Kompakt '[ID] Szöveg' formátum az LLM prompt számára (sortörések ' \\n '-ként)."""
    lines: List[str] = []
    for block in blocks:
        flat_text = block.text.replace("\n", " \\n ")
        lines.append(f"[{block.index}] {flat_text}")
    return "\n".join(lines)


def clean_whisper_blocks(blocks: List[SrtBlock]) -> List[SrtBlock]:
    """Kiszűri az ismert Whisper hallucinációkat és ismétlődési hurkokat."""
    if not blocks:
        return []

    cleaned: List[SrtBlock] = []
    last_text = ""
    repetition_count = 0

    for b in blocks:
        txt = b.text.strip()
        if any(rx.search(txt) for rx in _HALLUCINATION_REGEXES):
            continue
        if txt.lower() == last_text.lower() and len(txt) < 30:
            repetition_count += 1
            if repetition_count >= 3:
                continue
        else:
            last_text = txt
            repetition_count = 1
        cleaned.append(b)

    return [
        SrtBlock(index=i, timestamp=b.timestamp, text=b.text.strip())
        for i, b in enumerate(cleaned, start=1)
    ]


def apply_llm_translation(original_blocks: List[SrtBlock], translated_text: str) -> List[SrtBlock]:
    """
    Visszaolvassa az LLM '[ID] Fordítás' válaszát az eredeti blokkokra,
    és Quality Gate módban helyreállítja a kihagyott sorokat az eredeti szöveggel.
    """
    translations: Dict[int, str] = {}
    for line in (translated_text or "").splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        m = _LLM_LINE_RE.match(line_s)
        if m:
            idx = int(m.group(1))
            txt = m.group(2).replace(" \\n ", "\n").strip()
            translations[idx] = txt

    restored = 0
    out_blocks: List[SrtBlock] = []
    for orig in original_blocks:
        trans = translations.get(orig.index, "")
        if trans:
            out_blocks.append(SrtBlock(index=orig.index, timestamp=orig.timestamp, text=trans))
        else:
            restored += 1
            out_blocks.append(SrtBlock(index=orig.index, timestamp=orig.timestamp, text=orig.text))

    if restored > 0:
        logger.warning(f"AI Fordító Quality Gate: {restored} hiányzó blokk visszaállítva az eredeti szöveggel.")
    return out_blocks


def _is_valid_secret(val: Optional[str]) -> bool:
    if not val or not isinstance(val, str):
        return False
    stripped = val.strip()
    return bool(stripped) and stripped != _PLACEHOLDER_KEY and stripped.lower() not in {"none", "null"}


class AISubtitleService:
    """
    Közvetlen híd és AI feliratkezelő motor a 'Gemini-AI_plexfordító' (PlexSubtitler) alkalmazáshoz.

    Képességek:
    - Kétirányú konfiguráció-olvasás és biztonságos szinkronizáció (portütközés-védelemmel).
    - Beágyazott MKV/MP4 feliratsávok kinyerése FFmpeg segítségével (forced/commentary kiszűréssel).
    - Online angol forrásfelirat letöltés és opcionális Whisper STT indítás (PlexSubtitler.exe --once).
    - Kontextus-érzékeny, sorozat-memóriás (series_context.json) és TMDB-adatokkal dúsított AI fordítás
      (Google Gemini, OpenAI, Ollama) Quality Gate ellenőrzéssel.
    - Nem-blokkoló háttérfeladat-kezelő az élő UI és a BackgroundWorker számára.
    """

    def __init__(self, subtitle_service: Optional[SubtitleService] = None):
        self.subtitle_service = subtitle_service or SubtitleService()
        self._jobs_lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._daemon_cache: Tuple[float, bool] = (0.0, False)

    @property
    def settings(self):
        return get_settings()

    @staticmethod
    def _sanitize_filename(name: str) -> str:
        return re.sub(r'[\\/*?:"<>|]', "", name or "").strip()

    @staticmethod
    def _default_model_for_provider(provider: str) -> str:
        prov = (provider or "google").lower().strip()
        if prov in {"openai"}:
            return "gpt-4o-mini"
        if prov in {"ollama", "local"}:
            return "llama3"
        return "gemini-2.0-flash"

    def resolve_paths(self) -> Dict[str, Any]:
        """Felderíti a Gemini-AI_plexfordító projekt mappáját, konfigurációs fájljait és futtatható fájlját."""
        base_dir = Path(self.settings.AI_SUBTITLER_PATH)
        src_settings = base_dir / "plex_subtitler" / "settings.json"
        dist_dir = base_dir / "dist" / "PlexSubtitler"
        dist_settings = dist_dir / "settings.json"
        exe_path = dist_dir / "PlexSubtitler.exe"

        return {
            "project_dir": base_dir,
            "project_exists": base_dir.is_dir(),
            "src_settings_path": src_settings,
            "src_settings_exists": src_settings.is_file(),
            "dist_dir": dist_dir,
            "dist_settings_path": dist_settings,
            "dist_settings_exists": dist_settings.is_file(),
            "exe_path": exe_path,
            "exe_exists": exe_path.is_file(),
        }

    def _read_external_settings_json(self) -> Tuple[Dict[str, Any], Optional[Path]]:
        """Beolvassa a Gemini-AI_plexfordító settings.json tartalmát (src vagy dist mappából)."""
        paths = self.resolve_paths()
        candidates = [paths["src_settings_path"], paths["dist_settings_path"]]
        merged: Dict[str, Any] = {}
        primary_path: Optional[Path] = None

        for p in candidates:
            if not p.is_file():
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue
                if primary_path is None:
                    primary_path = p
                if not merged:
                    merged = data
                else:
                    # Kiegészítjük az esetleg csak a másik fájlban meglévő API kulccsal/modellel
                    m_app2 = merged.setdefault("app2", {})
                    d_app2 = data.get("app2", {})
                    if not _is_valid_secret(m_app2.get("llm_api_key")) and _is_valid_secret(d_app2.get("llm_api_key")):
                        m_app2["llm_api_key"] = d_app2["llm_api_key"]
                    if not m_app2.get("llm_model") and d_app2.get("llm_model"):
                        m_app2["llm_model"] = d_app2["llm_model"]
            except Exception as exc:
                logger.debug(f"Hiba a PlexSubtitler settings.json olvasásakor ({p}): {exc}")

        return merged, primary_path

    def get_effective_config(self) -> Dict[str, Any]:
        """Összefésüli a .env (AI_SUBTITLER_*) és a külső settings.json konfigurációt."""
        s = self.settings
        ext_data, ext_path = self._read_external_settings_json()
        app1 = ext_data.get("app1", {}) if isinstance(ext_data, dict) else {}
        app2 = ext_data.get("app2", {}) if isinstance(ext_data, dict) else {}

        env_provider = (getattr(s, "AI_SUBTITLER_PROVIDER", "auto") or "auto").lower().strip()
        ext_provider = (app2.get("llm_provider") or "google").lower().strip()
        provider = ext_provider if env_provider in {"", "auto"} else env_provider

        env_model = (getattr(s, "AI_SUBTITLER_MODEL", None) or "").strip()
        ext_model = (app2.get("llm_model") or "").strip()
        model = env_model or ext_model or self._default_model_for_provider(provider)

        env_key = getattr(s, "AI_SUBTITLER_API_KEY", None)
        ext_key = app2.get("llm_api_key")
        if _is_valid_secret(env_key):
            api_key = env_key.strip()
            api_key_source = ".env (Ncore Letöltő)"
        elif _is_valid_secret(ext_key):
            api_key = ext_key.strip()
            api_key_source = "settings.json (PlexSubtitler)"
        else:
            api_key = ""
            api_key_source = "Nincs megadva"

        env_base = (getattr(s, "AI_SUBTITLER_BASE_URL", None) or "").strip()
        ext_base = (app2.get("llm_base_url") or "").strip()
        base_url = env_base or ext_base or None
        if provider in {"ollama", "local"} and not base_url:
            base_url = "http://localhost:11434"

        return {
            "enabled": bool(getattr(s, "AI_SUBTITLER_ENABLED", True)),
            "auto_fallback": bool(getattr(s, "AI_SUBTITLER_AUTO_FALLBACK", True)),
            "allow_whisper": bool(getattr(s, "AI_SUBTITLER_ALLOW_WHISPER_STT", False)),
            "provider": provider,
            "model": model,
            "api_key": api_key,
            "has_api_key": bool(api_key),
            "api_key_source": api_key_source,
            "base_url": base_url,
            "batch_size": max(5, int(app2.get("translation_batch_size") or 30)),
            "target_language": app2.get("target_language") or "Hungarian",
            "style_hint": app2.get("translation_style_hint")
            or "Use natural, colloquial language as used in Hungarian movie dubbing.",
            "api_request_delay": float(app2.get("api_request_delay") if app2.get("api_request_delay") is not None else 0.4),
            "use_sliding_context": bool(app2.get("use_sliding_context", True)),
            "sliding_context_size": int(app2.get("sliding_context_size") or 4),
            "series_memory_enabled": bool(app2.get("series_memory_enabled", True)),
            "parallel_workers": max(1, min(4, int(app2.get("parallel_translation_workers") or 2))),
            "watch_dirs": list(app1.get("watch_dirs") or []),
            "settings_json_path": str(ext_path) if ext_path else None,
        }

    def is_ready_for_translation(self) -> bool:
        """True, ha az AI fordítás engedélyezve van és rendelkezésre áll a provider hitelesítése."""
        cfg = self.get_effective_config()
        if not cfg["enabled"]:
            return False
        if cfg["provider"] in {"ollama", "local"}:
            return True
        return cfg["has_api_key"]

    def is_daemon_running(self, cache_ttl: float = 10.0) -> bool:
        """Ellenőrzi (10 mp-es cache-sel), hogy fut-e a háttérben a PlexSubtitler.exe folyamat."""
        now = time.time()
        ts, cached = self._daemon_cache
        if (now - ts) < cache_ttl:
            return cached
        running = False
        if os.name == "nt":
            try:
                proc = subprocess.run(
                    ["tasklist", "/FI", "IMAGENAME eq PlexSubtitler.exe", "/NH"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=3,
                    creationflags=_CREATE_NO_WINDOW,
                    check=False,
                )
                running = "plexsubtitler.exe" in (proc.stdout or "").lower()
            except Exception:
                running = False
        self._daemon_cache = (now, running)
        return running

    def get_status_summary(self) -> Dict[str, Any]:
        """Biztonságos (titkokat maszkoló) diagnosztikai összefoglaló a felülethez."""
        paths = self.resolve_paths()
        cfg = self.get_effective_config()
        active_jobs = [
            j for j in self.list_jobs()
            if j.get("status") in {"queued", "running"}
        ]
        return {
            "enabled": cfg["enabled"],
            "auto_fallback": cfg["auto_fallback"],
            "allow_whisper": cfg["allow_whisper"],
            "ready": self.is_ready_for_translation(),
            "project_dir": str(paths["project_dir"]),
            "project_exists": paths["project_exists"],
            "exe_path": str(paths["exe_path"]),
            "exe_exists": paths["exe_exists"],
            "daemon_running": self.is_daemon_running(),
            "provider": cfg["provider"],
            "model": cfg["model"],
            "has_api_key": cfg["has_api_key"],
            "api_key_source": cfg["api_key_source"],
            "base_url": cfg["base_url"],
            "active_jobs": len(active_jobs),
        }

    def sync_settings_to_external_app(self) -> Dict[str, Any]:
        """
        Kétirányú beállítás-szinkronizáció a Gemini-AI_plexfordító settings.json fájljaiba:
        - Átadja a közös film/sorozat mappákat (PLEX_MOVIES_DIR, PLEX_SERIES_DIR),
        - Átadja a Plex URL/tokent és OpenSubtitles kulcsot,
        - Elhárítja a 8080-as portütközést a qBittorrent WebUI-val (8080 -> 8765),
        - Csak nem-üres API kulcs esetén frissíti a kulcsot.
        """
        paths = self.resolve_paths()
        if not paths["project_exists"]:
            return {
                "success": False,
                "message": f"A Gemini-AI_plexfordító mappa nem található: {paths['project_dir']}",
                "updated_files": [],
            }

        targets: List[Path] = []
        if paths["src_settings_path"].parent.is_dir():
            targets.append(paths["src_settings_path"])
        if paths["dist_dir"].is_dir():
            targets.append(paths["dist_settings_path"])

        if not targets:
            return {"success": False, "message": "Nem található cél settings.json útvonal.", "updated_files": []}

        s = self.settings
        cfg = self.get_effective_config()
        watch_dirs = [str(s.PLEX_MOVIES_DIR), str(s.PLEX_SERIES_DIR)]
        updated_files: List[str] = []

        for target in targets:
            existing: Dict[str, Any] = {}
            if target.is_file():
                try:
                    existing = json.loads(target.read_text(encoding="utf-8"))
                except Exception:
                    existing = {}
            if not isinstance(existing, dict):
                existing = {}

            app1 = existing.setdefault("app1", {})
            app2 = existing.setdefault("app2", {})

            app1["watch_dirs"] = watch_dirs
            app1["extract_embedded_subs"] = True
            app1["download_online_subtitles"] = True
            if _is_valid_secret(getattr(s, "OPENSUBTITLES_API_KEY", None)):
                app1["opensubtitles_api_key"] = str(s.OPENSUBTITLES_API_KEY).strip()
            if app1.get("web_dashboard_port") == 8080:
                app1["web_dashboard_port"] = 8765

            app2["llm_provider"] = cfg["provider"]
            app2["llm_model"] = cfg["model"]
            if _is_valid_secret(getattr(s, "AI_SUBTITLER_API_KEY", None)):
                app2["llm_api_key"] = str(s.AI_SUBTITLER_API_KEY).strip()
            if cfg["base_url"]:
                app2["llm_base_url"] = cfg["base_url"]
            app2["plex_url"] = s.PLEX_SERVER_URL
            app2["plex_auto_refresh"] = bool(s.AUTO_REFRESH_PLEX)
            if _is_valid_secret(getattr(s, "PLEX_TOKEN", None)):
                app2["plex_token"] = str(s.PLEX_TOKEN).strip()
            app2["target_language"] = app2.get("target_language") or "Hungarian"

            if atomic_save_json(target, existing, create_backup=True):
                updated_files.append(str(target))

        return {
            "success": bool(updated_files),
            "message": f"{len(updated_files)} db settings.json sikeresen szinkronizálva!" if updated_files else "Nem sikerült menteni a settings.json fájlokat.",
            "updated_files": updated_files,
            "watch_dirs": watch_dirs,
        }

    def launch_external_gui(self) -> Dict[str, Any]:
        """Elindítja a külső PlexSubtitler.exe grafikus alkalmazást saját mappájából."""
        paths = self.resolve_paths()
        exe_path: Path = paths["exe_path"]
        if not exe_path.is_file():
            return {
                "success": False,
                "message": f"A PlexSubtitler.exe nem található itt: {exe_path}",
            }
        try:
            subprocess.Popen(
                [str(exe_path)],
                cwd=str(exe_path.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._daemon_cache = (0.0, True)
            return {
                "success": True,
                "message": f"PlexSubtitler.exe sikeresen elindítva: {exe_path}",
            }
        except Exception as exc:
            logger.error(f"Nem sikerült elindítani a PlexSubtitler.exe-t: {exc}")
            return {"success": False, "message": f"Indítási hiba: {exc}"}

    def list_available_models(
        self,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> List[str]:
        """Lekérdezi az elérhető modelleket a kiválasztott AI providertől (SDK vagy tiszta HTTP REST)."""
        cfg = self.get_effective_config()
        prov = (provider or cfg["provider"]).lower().strip()
        if prov == "auto":
            prov = cfg["provider"]
        key = api_key.strip() if _is_valid_secret(api_key) else cfg["api_key"]
        url = (base_url or cfg["base_url"] or "http://localhost:11434").rstrip("/")

        if prov == "google":
            if not key:
                return ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"]
            try:
                res = httpx.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": key},
                    timeout=10.0,
                )
                res.raise_for_status()
                models: List[str] = []
                for m in res.json().get("models", []):
                    methods = m.get("supportedGenerationMethods", [])
                    name = (m.get("name") or "").replace("models/", "")
                    if name and ("generateContent" in methods or "gemini" in name.lower()):
                        if name not in models:
                            models.append(name)
                return models or ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"]
            except Exception as exc:
                logger.warning(f"Google modellek lekérdezése sikertelen: {exc}")
                return ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro"]

        if prov == "openai":
            if not key:
                return ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"]
            try:
                api_base = url if base_url else "https://api.openai.com/v1"
                res = httpx.get(
                    f"{api_base.rstrip('/')}/models",
                    headers={"Authorization": f"Bearer {key}"},
                    timeout=10.0,
                )
                res.raise_for_status()
                models = sorted(
                    [m["id"] for m in res.json().get("data", []) if "gpt" in m.get("id", "") or "o1" in m.get("id", "") or "o3" in m.get("id", "")],
                    reverse=True,
                )
                return models or ["gpt-4o-mini", "gpt-4o"]
            except Exception as exc:
                logger.warning(f"OpenAI modellek lekérdezése sikertelen: {exc}")
                return ["gpt-4o-mini", "gpt-4o"]

        if prov in {"ollama", "local"}:
            try:
                res = httpx.get(f"{url}/api/tags", timeout=5.0)
                res.raise_for_status()
                models = [m.get("name") for m in res.json().get("models", []) if m.get("name")]
                return models or ["llama3", "mistral", "qwen2.5"]
            except Exception as exc:
                logger.warning(f"Ollama modellek lekérdezése sikertelen ({url}): {exc}")
                return []

        return []

    def test_connection(self) -> Dict[str, Any]:
        """2-soros gyors próbafordítással ellenőrzi az AI kapcsolat és a modell működését."""
        cfg = self.get_effective_config()
        if not cfg["enabled"]:
            return {"success": False, "message": "Az AI Feliratfordító ki van kapcsolva a beállításokban."}
        if cfg["provider"] not in {"ollama", "local"} and not cfg["has_api_key"]:
            return {
                "success": False,
                "message": "Hiányzik a Gemini vagy OpenAI API kulcs! Add meg a Beállításokban vagy a PlexSubtitler settings.json fájljában.",
            }

        t0 = time.time()
        sample_srt = (
            "1\n00:00:01,000 --> 00:00:03,000\nWhere are you going, my friend?\n\n"
            "2\n00:00:03,500 --> 00:00:05,500\nWe have a mission to finish tonight.\n"
        )
        try:
            translated = self.translate_srt_text(sample_srt)
            elapsed = round(time.time() - t0, 2)
            parsed = parse_srt_text(translated)
            if len(parsed) == 2:
                preview = " / ".join(b.text for b in parsed)
                return {
                    "success": True,
                    "elapsed_sec": elapsed,
                    "provider": cfg["provider"],
                    "model": cfg["model"],
                    "preview": preview,
                    "message": f"AI fordítás sikeres ({cfg['provider']} / {cfg['model']}, {elapsed} mp): {preview}",
                }
            return {"success": False, "message": "Az AI válasz formátuma nem tartalmazta a várt 2 blokkot."}
        except Exception as exc:
            return {"success": False, "message": f"AI teszt sikertelen ({cfg['provider']} / {cfg['model']}): {exc}"}

    # ------------------------------------------------------------------
    # Sorozat-memória (series_context.json) + TMDB Metaadat Injektálás
    # ------------------------------------------------------------------
    @staticmethod
    def _detect_series_info(file_path: Path) -> Optional[Dict[str, Any]]:
        stem = file_path.stem
        if stem.endswith(".hu"):
            stem = stem[:-3]
        m = _SERIES_RE.search(stem) or _ALT_SERIES_RE.search(stem)
        if not m:
            return None
        title = m.group(1).replace(".", " ").replace("_", " ").strip()
        return {
            "title": title or file_path.parent.name,
            "season": int(m.group(2)),
            "episode": int(m.group(3)),
        }

    @staticmethod
    def _get_series_context_path(file_path: Path) -> Path:
        parent = file_path.parent
        target_dir = parent.parent if _SEASON_DIR_RE.search(parent.name) else parent
        return target_dir / "series_context.json"

    def _build_extra_context(
        self,
        srt_path: Optional[Path] = None,
        media_item: Optional[MediaItem] = None,
        series_memory_enabled: bool = True,
    ) -> str:
        parts: List[str] = []

        if media_item is not None:
            genres = ", ".join(media_item.genres or [])
            overview = (media_item.overview or "").strip()[:350]
            parts.append("[MEDIA METADATA CONTEXT]:")
            parts.append(
                f"Hungarian Title: {media_item.title_hu} | Original Title: {media_item.title_en}"
                + (f" ({media_item.year})" if media_item.year else "")
            )
            if genres:
                parts.append(f"Genres: {genres}")
            if overview:
                parts.append(f"Plot summary (Hungarian): {overview}")

        if series_memory_enabled and srt_path is not None:
            s_info = self._detect_series_info(srt_path)
            if s_info:
                ctx_path = self._get_series_context_path(srt_path)
                ctx_data: Dict[str, Any] = {
                    "series_title": (media_item.title_hu if media_item else None) or s_info["title"],
                    "characters": {},
                    "terms": {},
                    "notes": "Hasznalj kovetkezetes megszolitasokat (tegezes/magazodas) az epizodok kozott.",
                }
                if ctx_path.is_file():
                    try:
                        loaded = json.loads(ctx_path.read_text(encoding="utf-8"))
                        if isinstance(loaded, dict):
                            ctx_data.update(loaded)
                    except Exception:
                        pass
                else:
                    try:
                        ctx_path.parent.mkdir(parents=True, exist_ok=True)
                        ctx_path.write_text(json.dumps(ctx_data, ensure_ascii=False, indent=2), encoding="utf-8")
                    except Exception:
                        pass

                parts.append("[SERIES CONTEXT MEMORY]:")
                parts.append(
                    f"Title: {ctx_data.get('series_title', s_info['title'])} "
                    f"(Season {s_info['season']} Episode {s_info['episode']})"
                )
                chars = ctx_data.get("characters") or {}
                if chars:
                    parts.append(
                        "Known Characters & Address Tone: "
                        + "; ".join(f"{k}: {v}" for k, v in chars.items())
                    )
                terms = ctx_data.get("terms") or {}
                if terms:
                    parts.append("Consistent Glossary: " + "; ".join(f"{k} -> {v}" for k, v in terms.items()))
                if ctx_data.get("notes"):
                    parts.append(f"Style notes: {ctx_data['notes']}")

        return "\n".join(parts)

    # ------------------------------------------------------------------
    # LLM API Hívás (Google Gemini / OpenAI / Ollama)
    # ------------------------------------------------------------------
    def _call_llm(self, system_prompt: str, user_content: str, cfg: Dict[str, Any]) -> str:
        provider = cfg["provider"]
        model = cfg["model"]
        api_key = cfg["api_key"]
        base_url = cfg.get("base_url")

        if provider == "google":
            if not api_key:
                raise ValueError("Hiányzik a Google Gemini API kulcs!")
            # Elsődlegesen tiszta httpx REST POST (x-goog-api-key headerrel, hogy kulcs se kerüljön URL-be)
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            payload = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_content}]}],
                "generationConfig": {"temperature": 0.3},
            }
            res = httpx.post(
                endpoint,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=90.0,
            )
            res.raise_for_status()
            data = res.json()
            candidates = data.get("candidates") or []
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts).strip()
            return ""

        # OpenAI / Ollama / Local (OpenAI kompatibilis végpont)
        if provider in {"ollama", "local"}:
            api_base = (base_url or "http://localhost:11434").rstrip("/")
            if not api_base.endswith("/v1"):
                api_base = f"{api_base}/v1"
            req_key = api_key or "ollama"
        else:
            if not api_key:
                raise ValueError("Hiányzik az OpenAI API kulcs!")
            api_base = (base_url or "https://api.openai.com/v1").rstrip("/")
            req_key = api_key

        res = httpx.post(
            f"{api_base}/chat/completions",
            headers={"Authorization": f"Bearer {req_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0.3,
            },
            timeout=120.0,
        )
        res.raise_for_status()
        choices = res.json().get("choices") or []
        if choices:
            return (choices[0].get("message", {}).get("content") or "").strip()
        return ""

    def _translate_chunk_with_retry(
        self,
        system_prompt: str,
        chunk_text: str,
        context_text: str,
        cfg: Dict[str, Any],
        retries: int = 4,
    ) -> str:
        user_content = chunk_text
        if context_text.strip():
            user_content = (
                f"[PREVIOUS SCENE CONTEXT (DO NOT TRANSLATE)]:\n{context_text.strip()}\n\n"
                f"[BLOCKS TO TRANSLATE]:\n{chunk_text}"
            )

        for attempt in range(1, retries + 1):
            try:
                delay = float(cfg.get("api_request_delay", 0.3))
                if delay > 0:
                    time.sleep(delay)
                return self._call_llm(system_prompt, user_content, cfg)
            except Exception as exc:
                err_l = str(exc).lower()
                is_rate = any(k in err_l for k in ("429", "too many requests", "resource_exhausted", "503"))
                if attempt >= retries:
                    logger.error(f"AI fordítási blokk hiba ({attempt}/{retries}): {exc}")
                    raise
                wait_sec = min(30, (10 * attempt) if is_rate else (2 * attempt))
                logger.warning(
                    f"AI fordítási újrapróbálkozás ({attempt}/{retries}, {wait_sec} mp várakozás): {exc}"
                )
                time.sleep(wait_sec)
        return ""

    def translate_srt_text(
        self,
        srt_text: str,
        media_item: Optional[MediaItem] = None,
        srt_path_hint: Optional[Path] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> str:
        """
        Teljes SRT szöveget fordít magyarra csúszó kontextusablakkal, párhuzamos batch-ekkel
        és Quality Gate blokk-helyreállítással.
        """
        cfg = self.get_effective_config()
        blocks = clean_whisper_blocks(parse_srt_text(srt_text))
        if not blocks:
            return srt_text

        batch_size = cfg["batch_size"]
        chunks = [blocks[i : i + batch_size] for i in range(0, len(blocks), batch_size)]
        total_chunks = len(chunks)

        extra_context = self._build_extra_context(
            srt_path=srt_path_hint,
            media_item=media_item,
            series_memory_enabled=cfg["series_memory_enabled"],
        )
        system_prompt = _SYSTEM_PROMPT_TEMPLATE.format(
            target_language=cfg["target_language"],
            style_hint=cfg["style_hint"],
            extra_context=extra_context,
        )

        # Előkészítjük minden batch-hez az előző N sornyi csúszó kontextust
        sliding_n = cfg["sliding_context_size"] if cfg["use_sliding_context"] else 0
        chunk_contexts: List[str] = []
        for idx, _ in enumerate(chunks):
            if idx == 0 or sliding_n <= 0:
                chunk_contexts.append("")
            else:
                prev_tail = chunks[idx - 1][-sliding_n:]
                chunk_contexts.append(blocks_to_llm_format(prev_tail))

        translated_chunks: List[Optional[List[SrtBlock]]] = [None] * total_chunks
        completed_chunks = 0
        workers = 1 if cfg["provider"] in {"ollama", "local"} else min(cfg["parallel_workers"], total_chunks)

        def _run_one(c_idx: int) -> Tuple[int, List[SrtBlock]]:
            orig_chunk = chunks[c_idx]
            payload_txt = blocks_to_llm_format(orig_chunk)
            raw_resp = self._translate_chunk_with_retry(
                system_prompt=system_prompt,
                chunk_text=payload_txt,
                context_text=chunk_contexts[c_idx],
                cfg=cfg,
            )
            return c_idx, apply_llm_translation(orig_chunk, raw_resp)

        if workers <= 1:
            for c_idx in range(total_chunks):
                _, res_blocks = _run_one(c_idx)
                translated_chunks[c_idx] = res_blocks
                completed_chunks += 1
                if progress_callback:
                    progress_callback({
                        "status": "translating",
                        "completed_batches": completed_chunks,
                        "total_batches": total_chunks,
                        "percent": round((completed_chunks / total_chunks) * 100, 1),
                        "message": f"AI fordítás: {completed_chunks}/{total_chunks} jelenet-blokk kész...",
                    })
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futs = [executor.submit(_run_one, c_idx) for c_idx in range(total_chunks)]
                for fut in as_completed(futs):
                    c_idx, res_blocks = fut.result()
                    translated_chunks[c_idx] = res_blocks
                    completed_chunks += 1
                    if progress_callback:
                        progress_callback({
                            "status": "translating",
                            "completed_batches": completed_chunks,
                            "total_batches": total_chunks,
                            "percent": round((completed_chunks / total_chunks) * 100, 1),
                            "message": f"AI fordítás ({cfg['model']}): {completed_chunks}/{total_chunks} blokk kész...",
                        })

        all_translated: List[SrtBlock] = []
        for idx, chunk_res in enumerate(translated_chunks):
            all_translated.extend(chunk_res if chunk_res is not None else chunks[idx])

        return blocks_to_srt_text(all_translated)

    # ------------------------------------------------------------------
    # FFmpeg Forrásfelirat Kinyerés & Beszerzési Kaszkád
    # ------------------------------------------------------------------
    @staticmethod
    def _get_ffmpeg_exe() -> Optional[str]:
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).exists():
                return exe
        except Exception:
            pass
        return shutil.which("ffmpeg")

    def _probe_subtitle_streams(self, video_path: Path) -> List[Dict[str, Any]]:
        ffmpeg_exe = self._get_ffmpeg_exe()
        if not ffmpeg_exe or not video_path.exists():
            return []
        try:
            proc = subprocess.run(
                [ffmpeg_exe, "-hide_banner", "-i", str(video_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
        except Exception as exc:
            logger.debug(f"FFmpeg probe hiba ({video_path.name}): {exc}")
            return []

        streams: List[Dict[str, Any]] = []
        for line in (proc.stderr or "").splitlines():
            m = _STREAM_LINE_RE.search(line)
            if not m:
                continue
            idx = int(m.group(1))
            lang = (m.group(2) or "und").lower()
            codec = m.group(3).lower()
            meta = (m.group(4) or "").lower()
            streams.append({
                "stream_index": idx,
                "lang": lang,
                "codec": codec,
                "is_text": codec in _TEXT_SUBTITLE_CODECS,
                "is_forced": "forced" in meta,
                "is_commentary": any(k in meta for k in ("commentary", "sdh", "hearing")),
            })
        return streams

    def _extract_subtitle_stream(self, video_path: Path, stream_index: int, output_srt: Path) -> bool:
        ffmpeg_exe = self._get_ffmpeg_exe()
        if not ffmpeg_exe:
            return False
        output_srt.parent.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(
                [
                    ffmpeg_exe,
                    "-y",
                    "-i", str(video_path),
                    "-map", f"0:{stream_index}",
                    "-c:s", "srt",
                    str(output_srt),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=60,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
            if proc.returncode == 0 and output_srt.is_file() and output_srt.stat().st_size > 80:
                return True
        except Exception as exc:
            logger.debug(f"FFmpeg felirat-kinyerési hiba (0:{stream_index}): {exc}")
        output_srt.unlink(missing_ok=True)
        return False

    def _run_whisper_exe_once(self, video_path: Path) -> Optional[Path]:
        """Végső fallbackként lefuttatja a PlexSubtitler.exe --once <video> parancsot (Whisper STT)."""
        paths = self.resolve_paths()
        exe_path: Path = paths["exe_path"]
        if not exe_path.is_file():
            logger.warning(f"Whisper STT nem érhető el, mert a PlexSubtitler.exe hiányzik: {exe_path}")
            return None

        logger.info(f"Whisper STT indítása a PlexSubtitler.exe segítségével: {video_path.name}")
        try:
            subprocess.run(
                [str(exe_path), "--once", str(video_path)],
                cwd=str(exe_path.parent),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=1800,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
        except Exception as exc:
            logger.warning(f"PlexSubtitler.exe --once futtatási hiba: {exc}")
            return None

        expected_hu = video_path.with_name(f"{video_path.stem}.hu.srt")
        if expected_hu.is_file() and expected_hu.stat().st_size > 80:
            return expected_hu
        expected_en = video_path.with_name(f"{video_path.stem}.srt")
        if expected_en.is_file() and expected_en.stat().st_size > 80:
            return expected_en
        return None

    def acquire_source_subtitle_for_video(
        self,
        video_path: Path,
        media_item: Optional[MediaItem] = None,
        release: Optional[TorrentRelease] = None,
        allow_whisper: bool = False,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        4-lépcsős forrásfelirat-beszerző kaszkád egyetlen videófájlhoz:
        1. Beágyazott feliratsáv kinyerése (FFmpeg; magyar esetén azonnal kész).
        2. Mappában lévő külső forrás .srt ellenőrzése.
        3. Online angol forrásfelirat letöltése (OpenSubtitles / Feliratok.eu).
        4. Opcionális Whisper hangfelismerés (PlexSubtitler.exe --once).
        """
        parent = video_path.parent
        stem = video_path.stem

        if progress_callback:
            progress_callback({"status": "probing", "percent": 5, "message": f"Beágyazott feliratok ellenőrzése: {video_path.name}"})

        # 1. Beágyazott feliratok vizsgálata FFmpeg-gel
        streams = [s for s in self._probe_subtitle_streams(video_path) if s.get("is_text")]
        if streams:
            hu_streams = [s for s in streams if any(s["lang"].startswith(h) for h in ("hun", "hu", "hungarian"))]
            for hs in hu_streams:
                hu_out = parent / f"{stem}.hu.srt"
                if self._extract_subtitle_stream(video_path, hs["stream_index"], hu_out):
                    return {
                        "path": hu_out,
                        "already_hungarian": True,
                        "temporary": False,
                        "source": "Beágyazott magyar felirat (MKV/MP4)",
                    }

            # Angol sávok rangsorolása: teljes dialógus előre (nem forced, nem commentary)
            en_streams = sorted(
                [s for s in streams if any(s["lang"].startswith(e) for e in ("eng", "en"))],
                key=lambda s: (s["is_forced"], s["is_commentary"], s["stream_index"]),
            )
            if en_streams:
                best_en_path: Optional[Path] = None
                best_en_count = -1
                for idx, es in enumerate(en_streams[:2]):
                    tmp_path = parent / f"{stem}.en.tmp_{idx}.srt"
                    if self._extract_subtitle_stream(video_path, es["stream_index"], tmp_path):
                        txt = tmp_path.read_text(encoding="utf-8", errors="replace")
                        cnt = len(parse_srt_text(txt))
                        if cnt > best_en_count:
                            if best_en_path and best_en_path != tmp_path:
                                best_en_path.unlink(missing_ok=True)
                            best_en_path = tmp_path
                            best_en_count = cnt
                        else:
                            tmp_path.unlink(missing_ok=True)
                        # Ha teljes feliratsáv (< 25 blokk fölött), nem kell tovább keresni
                        if cnt >= 25:
                            break
                if best_en_path and best_en_path.is_file():
                    final_tmp = parent / f"{stem}.en.tmp.srt"
                    shutil.move(str(best_en_path), str(final_tmp))
                    return {
                        "path": final_tmp,
                        "already_hungarian": False,
                        "temporary": True,
                        "source": "Beágyazott angol feliratsáv (FFmpeg)",
                    }

            # Egyéb idegen vagy jelöletlen szöveges sáv
            other_streams = sorted(
                [s for s in streams if not s["is_commentary"]],
                key=lambda s: (s["is_forced"], s["stream_index"]),
            )
            for os_item in other_streams[:1]:
                tmp_other = parent / f"{stem}.src.tmp.srt"
                if self._extract_subtitle_stream(video_path, os_item["stream_index"], tmp_other):
                    raw_txt = tmp_other.read_text(encoding="utf-8", errors="replace")
                    if SubtitleService.is_probably_hungarian_srt(raw_txt):
                        hu_out = parent / f"{stem}.hu.srt"
                        shutil.move(str(tmp_other), str(hu_out))
                        return {
                            "path": hu_out,
                            "already_hungarian": True,
                            "temporary": False,
                            "source": "Beágyazott (jelöletlen) magyar felirat",
                        }
                    return {
                        "path": tmp_other,
                        "already_hungarian": False,
                        "temporary": True,
                        "source": f"Beágyazott felirat ({os_item['lang']})",
                    }

        # 2. Mappában lévő külső .srt ellenőrzése
        for cand_name in (f"{stem}.en.srt", f"{stem}.srt"):
            cand_p = parent / cand_name
            if cand_p.is_file() and cand_p.stat().st_size > 20:
                txt = SubtitleService._decode_hungarian_text(cand_p.read_bytes())
                if SubtitleService.is_probably_hungarian_srt(txt):
                    hu_out = parent / f"{stem}.hu.srt"
                    hu_out.write_text(txt, encoding="utf-8")
                    return {
                        "path": hu_out,
                        "already_hungarian": True,
                        "temporary": False,
                        "source": "Helyi magyar .srt fájl",
                    }
                return {
                    "path": cand_p,
                    "already_hungarian": False,
                    "temporary": False,
                    "source": f"Helyi forrásfelirat ({cand_p.name})",
                }

        # 3. Online angol forrásfelirat letöltése
        if media_item is not None:
            if progress_callback:
                progress_callback({"status": "searching_en", "percent": 15, "message": "Angol forrásfelirat keresése online (OpenSubtitles / Feliratok.eu)..."})
            eff_rel = release or TorrentRelease(
                torrent_id="ai_en",
                title=stem,
                category="film",
                size_bytes=1,
                has_hungarian_audio=False,
            )
            en_dl = self.subtitle_service.search_english_subtitle(
                media_item=media_item,
                release=eff_rel,
                destination_dir=parent,
                video_path=video_path,
            )
            if en_dl and en_dl.is_file():
                return {
                    "path": en_dl,
                    "already_hungarian": False,
                    "temporary": True,
                    "source": "Online angol forrásfelirat",
                }

        # 4. Opcionális Whisper hangfelismerés (PlexSubtitler.exe --once)
        if allow_whisper:
            if progress_callback:
                progress_callback({"status": "whisper", "percent": 20, "message": "Whisper STT hangfelismerés futtatása (PlexSubtitler.exe)..."})
            whisper_out = self._run_whisper_exe_once(video_path)
            if whisper_out and whisper_out.is_file():
                if whisper_out.name.endswith(".hu.srt"):
                    return {
                        "path": whisper_out,
                        "already_hungarian": True,
                        "temporary": False,
                        "source": "Whisper AI hangfelismerés (magyar)",
                    }
                return {
                    "path": whisper_out,
                    "already_hungarian": False,
                    "temporary": True,
                    "source": "Whisper AI hangfelismerés (STT)",
                }

        return {"path": None, "already_hungarian": False, "temporary": False, "source": None}

    def generate_for_video_or_folder(
        self,
        target_path: Path,
        media_item: Optional[MediaItem] = None,
        release: Optional[TorrentRelease] = None,
        allow_whisper: bool = False,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        Előállítja és elmenti a '.hu.srt' magyar feliratot egy filmhez vagy sorozat-évadmappához.
        Ha már létezik beágyazott magyar felirat, kinyeri; egyébként forrásfeliratból AI-val lefordítja.
        """
        target_path = Path(target_path)
        if not target_path.exists():
            return {"success": False, "message": f"A média útvonal nem létezik: {target_path}", "subtitle_paths": []}

        if target_path.is_file():
            video_files = [target_path] if target_path.suffix.lower() in _VIDEO_EXTENSIONS else []
        else:
            video_files = sorted(
                p for p in target_path.rglob("*")
                if p.is_file() and p.suffix.lower() in _VIDEO_EXTENSIONS and "sample" not in p.name.lower()
            )

        if not video_files:
            return {"success": False, "message": f"Nem található videófájl ebben a mappában: {target_path}", "subtitle_paths": []}

        generated_paths: List[Path] = []
        sources_used: List[str] = []
        is_multi = len(video_files) > 1

        for v_idx, vid in enumerate(video_files):
            hu_target = vid.with_name(f"{vid.stem}.hu.srt")
            if is_multi and hu_target.is_file() and hu_target.stat().st_size > 80:
                generated_paths.append(hu_target)
                continue

            if progress_callback:
                progress_callback({
                    "status": "running",
                    "percent": round((v_idx / len(video_files)) * 100, 1),
                    "message": f"Forrásfelirat előkészítése ({v_idx + 1}/{len(video_files)}): {vid.name}",
                })

            src_info = self.acquire_source_subtitle_for_video(
                video_path=vid,
                media_item=media_item,
                release=release,
                allow_whisper=allow_whisper,
                progress_callback=progress_callback,
            )
            src_path: Optional[Path] = src_info.get("path")
            if not src_path or not src_path.is_file():
                continue

            try:
                if src_info.get("already_hungarian"):
                    if src_path != hu_target:
                        shutil.copy2(src_path, hu_target)
                    generated_paths.append(hu_target)
                    sources_used.append(src_info.get("source") or "Beágyazott magyar felirat")
                else:
                    if not self.is_ready_for_translation():
                        return {
                            "success": False,
                            "message": (
                                "Találtunk angol forrásfeliratot, de az AI Fordító nincs konfigurálva "
                                "(hiányzik a Gemini / OpenAI API kulcs a Beállítások fülön)."
                            ),
                            "subtitle_paths": [str(p) for p in generated_paths],
                        }

                    raw_bytes = src_path.read_bytes()
                    src_text = SubtitleService._decode_hungarian_text(raw_bytes)

                    def _sub_cb(info: Dict[str, Any], idx=v_idx, total=len(video_files)):
                        if progress_callback:
                            base_p = (idx / total) * 100.0
                            step_p = (info.get("percent", 0.0) / total)
                            progress_callback({
                                "status": "translating",
                                "percent": round(min(99.0, base_p + step_p), 1),
                                "completed_batches": info.get("completed_batches", 0),
                                "total_batches": info.get("total_batches", 1),
                                "message": f"[{idx + 1}/{total}] {info.get('message', '')}",
                            })

                    translated_srt = self.translate_srt_text(
                        src_text,
                        media_item=media_item,
                        srt_path_hint=vid,
                        progress_callback=_sub_cb,
                    )
                    hu_target.write_text(translated_srt, encoding="utf-8")
                    generated_paths.append(hu_target)

                    # Egyfájlos film esetén a rövidített '{Cím} ({Év}).hu.srt' néven is elhelyezzük
                    if not is_multi and media_item and media_item.media_type == MediaType.MOVIE:
                        clean_title = self._sanitize_filename(media_item.title_hu or media_item.title_en or "Movie")
                        year_str = f" ({media_item.year})" if media_item.year else ""
                        short_target = vid.parent / f"{clean_title}{year_str}.hu.srt"
                        if short_target != hu_target:
                            short_target.write_text(translated_srt, encoding="utf-8")

                    cfg = self.get_effective_config()
                    sources_used.append(f"Gemini AI Fordító ({cfg['model']})")
            finally:
                if src_info.get("temporary") and src_path.exists() and src_path != hu_target:
                    src_path.unlink(missing_ok=True)

        if not generated_paths:
            msg = (
                "Nem található beágyazott vagy online angol forrásfelirat ehhez a videóhoz."
                + (" Kapcsold be a Whisper hangfelismerést (STT) a hangból történő generáláshoz!" if not allow_whisper else "")
            )
            return {"success": False, "message": msg, "subtitle_paths": []}

        if progress_callback:
            progress_callback({"status": "completed", "percent": 100.0, "message": "Magyar felirat sikeresen elkészült!"})

        primary_src = sources_used[0] if sources_used else "Gemini AI Fordító"
        return {
            "success": True,
            "subtitle_path": str(generated_paths[0]),
            "subtitle_paths": [str(p) for p in generated_paths],
            "count": len(generated_paths),
            "source": primary_src,
            "message": f"Sikeres AI feliratkezelés ({len(generated_paths)} fájl, forrás: {primary_src})!",
        }

    # ------------------------------------------------------------------
    # Szálbiztos Háttér Job Menedzser (UI nem fagy meg, lock nem akad)
    # ------------------------------------------------------------------
    def get_job_status(self, job_key: str) -> Optional[Dict[str, Any]]:
        with self._jobs_lock:
            job = self._jobs.get(job_key)
            return dict(job) if job else None

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._jobs_lock:
            return [dict(v) for v in self._jobs.values()]

    def get_active_or_recent_jobs(self, recent_seconds: float = 20.0) -> List[Dict[str, Any]]:
        """
        Visszaadja az aktívan futó (queued/running) AI fordítási feladatokat, valamint az elmúlt
        'recent_seconds' másodpercben befejezett feladatokat az élő sáv visszajelzéséhez.
        """
        now = time.time()
        out: List[Dict[str, Any]] = []
        with self._jobs_lock:
            for j in self._jobs.values():
                st_val = j.get("status")
                upd = float(j.get("updated_ts") or 0.0)
                if st_val in {"queued", "running"} or (now - upd) <= recent_seconds:
                    out.append(dict(j))
        out.sort(key=lambda x: float(x.get("updated_ts") or 0.0), reverse=True)
        return out

    def start_background_job(
        self,
        job_key: str,
        target_path: Path,
        media_item: Optional[MediaItem] = None,
        release: Optional[TorrentRelease] = None,
        allow_whisper: bool = False,
        on_complete: Optional[Callable[[Dict[str, Any]], None]] = None,
        title: Optional[str] = None,
    ) -> bool:
        """
        Elindít egy nem-blokkoló háttérszálas AI feliratfordítási munkát, deduplikálva job_key alapján.
        """
        cfg = self.get_effective_config()
        resolved_title = title or (
            (media_item.title_hu or media_item.title_en) if media_item else str(job_key)
        )
        with self._jobs_lock:
            existing = self._jobs.get(job_key)
            if existing and existing.get("status") in {"queued", "running"}:
                return False
            self._jobs[job_key] = {
                "job_key": job_key,
                "title": resolved_title,
                "provider": cfg.get("provider", "google"),
                "model": cfg.get("model", ""),
                "status": "queued",
                "percent": 0.0,
                "message": "AI feliratfordítás várólistán...",
                "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "updated_ts": time.time(),
                "result": None,
            }

        def _worker():
            def _progress(info: Dict[str, Any]):
                with self._jobs_lock:
                    j = self._jobs.get(job_key)
                    if j is not None:
                        j["status"] = "running"
                        j["percent"] = info.get("percent", j.get("percent", 0.0))
                        j["message"] = info.get("message", j.get("message", ""))
                        j["updated_ts"] = time.time()

            res: Dict[str, Any] = {"success": False, "message": "Ismeretlen hiba."}
            try:
                with self._jobs_lock:
                    if job_key in self._jobs:
                        self._jobs[job_key]["status"] = "running"
                        self._jobs[job_key]["updated_ts"] = time.time()
                res = self.generate_for_video_or_folder(
                    target_path=target_path,
                    media_item=media_item,
                    release=release,
                    allow_whisper=allow_whisper,
                    progress_callback=_progress,
                )
            except Exception as exc:
                logger.error(f"Háttérbeli AI feliratfordítási hiba ({job_key}): {exc}")
                res = {"success": False, "message": f"AI fordítási hiba: {exc}"}

            with self._jobs_lock:
                j = self._jobs.get(job_key)
                if j is not None:
                    j["status"] = "completed" if res.get("success") else "failed"
                    j["percent"] = 100.0 if res.get("success") else j.get("percent", 0.0)
                    j["message"] = res.get("message", "")
                    j["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    j["updated_ts"] = time.time()
                    j["result"] = res

            if on_complete:
                try:
                    on_complete(res)
                except Exception as cb_exc:
                    logger.error(f"Hiba az AI feliratfordítás on_complete visszahívásában ({job_key}): {cb_exc}")

        threading.Thread(
            target=_worker,
            name=f"AISubJob-{str(job_key)[:16]}",
            daemon=True,
        ).start()
        return True
