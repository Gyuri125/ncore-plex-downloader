<div align="center">

# Ncore Film & Sorozat Letöltő

**Automatizált, egykattintásos média letöltő, rendszerező és AI feliratkezelő rendszer nCore, qBittorrent, Plex, Jellyfin és Gemini AI integrációval.**

[![Version](https://img.shields.io/badge/Version-v2.1.0-10b981?style=flat-square)](CHANGELOG)
[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white)](https://python.org)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D6?style=flat-square&logo=windows&logoColor=white)](https://microsoft.com/windows)
[![qBittorrent](https://img.shields.io/badge/Torrent-qBittorrent-2F6792?style=flat-square&logo=qbittorrent&logoColor=white)](https://www.qbittorrent.org/)
[![Plex & Jellyfin](https://img.shields.io/badge/Media%20Server-Plex%20%2B%20Jellyfin-7C3AED?style=flat-square)](https://jellyfin.org/)
[![AI Subtitler](https://img.shields.io/badge/AI%20Subtitles-Gemini%20%7C%20OpenAI%20%7C%20Ollama-2563EB?style=flat-square)](https://ai.google.dev/)
[![TMDB](https://img.shields.io/badge/Metadata-TMDB-01B4E4?style=flat-square&logo=themoviedatabase&logoColor=white)](https://www.themoviedb.org/)
[![Tests](https://img.shields.io/badge/Tests-136%20passed-success?style=flat-square)](tests/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](LICENSE)

<br>

> **Otthoni felhasználásra tervezve:**
> A rendszer egyetlen kattintással indítható a mellékelt `Inditas_Windows.bat` vagy `TELEPITO_ES_INDITO.bat` állománnyal. A család bármely tagja egyszerűen kezelheti számítógépről, vagy a helyi Wi-Fi hálózaton keresztül mobiltelefonról és tabletről is (QR-kódos csatlakozással), egyszerre támogatva a **Plex** és **Jellyfin** szervereket.

<br>

<p align="center">
  <a href="#1-gyors-ind%C3%ADt%C3%A1s-%C3%A9s-telep%C3%ADt%C3%A9s"><b>Gyors Indítás</b></a> |
  <a href="#2-rendszerarchitekt%C3%BAra-%C3%A9s-munkafolyamat">Munkafolyamat</a> |
  <a href="#3-f%C5%91bb-funkci%C3%B3k-%C3%A9s-k%C3%A9pess%C3%A9gek">Főbb Funkciók</a> |
  <a href="#4-be%C3%A1ll%C3%ADt%C3%A1sok-%C3%A9s-fi%C3%B3kok">Beállítások</a> |
  <a href="#5-mell%C3%A9kelt-szkriptek-%C3%A9s-ind%C3%ADt%C3%B3f%C3%A1jlok">Indítófájlok</a> |
  <a href="#6-tesztek-hibakeres%C3%A9s-%C3%A9s-stabilit%C3%A1s">Tesztek & Backlog</a> |
  <a href="#9-gyakran-ism%C3%A9telt-k%C3%A9rd%C3%A9sek-gyik">GYIK</a>
</p>

</div>

---

## 1. Gyors Indítás és Telepítés

### A. Opció: Automatikus indítás egyetlen kattintással (Ajánlott)

1. **Csomag letöltése vagy kicsomagolása:**
   - Töltsd le a legfrissebb kiadást, vagy klónozd a tárolót.
   - Csomagold ki egy tetszőleges mappába (például `C:\Ncore_Downloader` vagy a Dokumentumok mappába).
2. **Kattints duplán az `Inditas_Windows.bat` vagy `TELEPITO_ES_INDITO.bat` fájlra:**
   - A rendszer automatikusan ellenőrzi a gépen a Python környezetet.
   - Létrehozza a helyi virtuális környezetet (`.venv`) és telepíti a függőségeket (`requirements.txt`).
   - Biztonságosan átörökíti a korábbi beállításokat és adatbázisokat (`%APPDATA%\NcoreMediaDownloader`).
   - Elindítja a qBittorrentet, a háttérfigyelő szolgáltatást, a rendszertálca ikont, és megnyitja a böngészőt (`http://localhost:8501`).
3. **Csendes háttérindítás konzolablak nélkül:**
   - A `Csendes_Inditas.vbs` duplakattintással elindítja a programot úgy, hogy semmilyen fekete terminálablak nem marad nyitva a képernyőn; az alkalmazás diszkréten a háttérben fut az óra melletti tálcaikonnal.

---

### B. Opció: Fejlesztői indítás parancssorból (Git & CLI)

```bash
# 1. Tároló klónozása
git clone https://github.com/Gyuri125/ncore-plex-downloader.git
cd ncore-plex-downloader

# 2. Virtuális környezet létrehozása és aktiválása
python -m venv .venv
.venv\Scripts\activate

# 3. Függőségek telepítése
pip install -r requirements.txt

# 4. Konfiguráció előkészítése
copy .env.example .env

# 5. Indítás (Tálcaikon, háttérfolyamat és WebUI)
python launcher.py
```

---

## 2. Rendszerarchitektúra és Munkafolyamat

Az alábbi folyamatábra szemlélteti, hogyan végzi el a rendszer teljesen önállóan a teljes média-előkészítési folyamatot a kereséstől az AI feliratfordításon át a Plex és Jellyfin könyvtárak azonnali frissítéséig:

```mermaid
flowchart TD
    subgraph UI["1. Felhasználói Interfész (PC és Mobil WebUI)"]
        Search["Film vagy Sorozat Címének Megadása"]
        TMDB["TMDB Adatlap és IMDb ID Azonosítás"]
        Confirm["Megerősítés: Egykattintásos Letöltés"]
        Search --> TMDB --> Confirm
    end

    subgraph Core["2. Kereső és Döntési Motor"]
        nCore["nCore Keresés IMDb Kód Alapján"]
        Priority{"Kiadás Elemzése"}
        SubSearch["3-Lépcsős Magyar Felirat Keresés (Feliratok.eu / Subirat / OpenSubtitles)"]

        Confirm --> nCore --> Priority
        Priority -->|"Magyar Szinkron (hd_hun / sorozat_hun)"| Client["Torrent Beküldése"]
        Priority -->|"Eredeti Hang (hd / sorozat)"| SubSearch --> Client
    end

    subgraph Download["3. Letöltés és HnR Felügyelet"]
        Client --> qBit["qBittorrent Batch Állapotkövetés"]
        qBit --> CheckDone{"Letöltés Befejeződött?"}
        CheckDone -->|"Igen"| Organizer["MediaOrganizer Fájlrendező"]
        CheckDone -->|"Seedelés"| HnR["nCore HnR Figyelő (48 óra vagy 1.0 arány)"]
        HnR --> Clean["Torrent és Temp Eltávolítása (Médiafájl Megtartásával)"]
    end

    subgraph Storage["4. Rendszerezés, Idegen Felirat Észlelés és AI Fordítás"]
        Organizer --> PartitionCheck{"Azonos Meghajtó?"}
        PartitionCheck -->|"Igen"| Hardlink["Azonnali Hardlink (0 MB Plusz Hely)"]
        PartitionCheck -->|"Eltérő Lemez"| Copy["Biztonságos Másolás Valós Idejű ETA-val"]
        Hardlink --> SubLangCheck{"Van Magyar Hang vagy .hu.srt?"}
        Copy --> SubLangCheck
        SubLangCheck -->|"Csak Idegen .en.srt / MKV Sáv"| AISub["Lokális Gemini-AI_plexfordító (FFmpeg / OpenSubtitles EN / Whisper STT -> Magyar .hu.srt)"]
        SubLangCheck -->|"Igen"| MediaSrv["MediaServerManager (Plex és/vagy Jellyfin Frissítés)"]
        AISub --> MediaSrv
        MediaSrv --> Notify["Windows Toast Értesítés"]
    end

    subgraph Daemons["5. Autonóm Radarok és Hiba-Backlog"]
        MovieR["Mozi-Radar (CAM-szűréssel)"]
        SeriesR["Sorozat-Radar (Heti Epizódok)"]
        SubR["Felirat-Radar (Utólagos Keresés + AI)"]
        AudioR["Szinkron-Radar (HD Szinkron Upgrade)"]
        Backlog["ErrorBacklogService (Dedup + Titokmaszkolás)"]
    end

    SubSearch -.->|"Nincs Még Magyar Felirat"| SubR
    Priority -.->|"Eredeti Hangos Kiadás"| AudioR
    MovieR -.-> nCore
    SeriesR -.-> nCore
    AudioR -.-> nCore
```

---

## 3. Főbb Funkciók és Képességek

| Terület | Funkció | Részletes Működés és Előnyök |
| :--- | :--- | :--- |
| **Médiaszerverek** | **Plex + Jellyfin Dual és Egyedi Mód** | Választható üzemmód a Beállításokban: `both` (Plex + Jellyfin egyszerre), `plex` (csak Plex), vagy `jellyfin` (csak Jellyfin). Közös média mappák felett működik, párhuzamos könyvtárfrissítéssel, **O(1) könyvtár-index gyorsítótárral**, közös lejátszásfigyelő sávszélesség-korlátozással és megnézett tartalom takarítóval (`Watched Cleaner`). |
| **AI Feliratfordítás** | **Lokális `Gemini-AI_plexfordító` (`PlexSubtitler`) Híd** | Automatikusan felismeri az idegen nyelvű feliratokat (`.en.srt` néven őrzi meg `.hu.srt` felülírás nélkül). Ha nincs kész magyar felirat, 4 lépcsőben szerez forrást (**FFmpeg beágyazott MKV/MP4 sáv** `forced`/`commentary` szűréssel -> helyi `.en.srt` -> online angol OpenSubtitles/Feliratok.eu -> opcionális `PlexSubtitler.exe` Whisper STT), és magyarra fordítja **Google Gemini**, **OpenAI** vagy lokális **Ollama** modellel. |
| **AI Kontextus & UX** | **Sorozat-memória, Quality Gate & Élő Haladássáv** | A fordítás közben felhasználja a TMDB adatlapot és a `series_context.json` karakter-szótárat a következetes tegezés/magázódás érdekében, az eredeti időbélyegeket érintetlenül hagyja, és minden fül tetején élő %-os haladássávot jelenít meg. Kézi angol `.srt` / `.zip` feltöltéskor automatikusan felajánlja az AI magyarítást csatolás előtt. |
| **Feliratkezelés** | **3-Lépcsős Kaszkád Felirat-Radar** | Automatikus feliratkeresés három adatbázisból: **Feliratok.eu** (hazai scene release-ekhez), **Subirat.net** (friss streaming és mozifilmekhez) és **OpenSubtitles REST API v3**. Szigorú évszám-kapu kizárja a téves évjáratú találatokat; automatikus CP1250/Latin-2 -> UTF-8 kódolásjavítással. |
| **Keresés & Metaadatok** | **Elgépelés-biztos Intelligens Kereső** | Felismeri és javítja a gépelési hibákat (`oppenhejmmer` -> `Oppenheimer`), feloldja a magyar számszavakat (`gladiator ketto` -> `Gladiátor II`), és párhuzamos `/search/multi` korai megállással gyorsítja a TMDB találatokat. |
| **Autonóm Radarok** | **Mozi-, Sorozat-, Felirat- és Szinkron-Radar** | Háttérben futó figyelők: a Mozi-Radar szűri a kamerás (`CAM`/`TS`) kiadásokat; a Sorozat-Radar letölti a heti új részeket; a Felirat-Radar utólag pótolja a hiányzó `.hu.srt`-t; a Szinkron-Radar automatikusan frissít, amint megjelenik a hivatalos magyar HD szinkron. |
| **Tárhely & Fájlkezelés** | **Hardlink Technológia & Biztonságos Másolás** | Azonos meghajtón 0.001 mp alatt hoz létre Hardlinket **0 MB extra helyfoglalással**. Eltérő lemezek között valós idejű sebesség (MB/s), százalék és ETA visszajelzéssel, fájlnév-alapú idegen felirat felismeréssel rendez. |
| **Torrent Integráció** | **qBittorrent Batch & HnR Védelem** | Kötegelt WebUI API állapotlekérdezés és Circuit Breaker védelem. Minimum 48 óra seedelés vagy 1.0 arány elérése után eltávolítja a torrentet és igény szerint a temp adatokat, miközben a célkönyvtárban lévő média érintetlen marad. |
| **Diagnosztika** | **Perzisztens Hiba-Backlog (`ErrorBacklogService`)** | Automatikus Loguru sinkként rögzíti a `WARNING` / `ERROR` / `CRITICAL` eseményeket teljes stack trace-szel, ujjlenyomat-alapú ismétlődés-számlálóval, magyar javaslatokkal, automatikus `[MASZKOLVA]` titokszűréssel (jelszavak, tokenek, Gemini/OpenAI kulcsok) és `.md` / `.json` exporttal. |
| **Optimalizálások** | **Szálbiztos Zárolás & Dirty-Flag Mentés** | `threading.RLock()` védi a párhuzamos fájlmozgatást a WebUI és a háttérworker között; a `tasks_state.json` csak valódi változáskor íródik lemezre; előfordított regexek és memóriabeli TTL gyorsítótárak minimalizálják a lemez- és hálózati terhelést. |

---

## 4. Beállítások és Fiókok

A rendszer konfigurálása elvégezhető közvetlenül a webes felület **Rendszer & Beállítások** fülén, vagy a helyi `.env` fájl szerkesztésével (lásd `.env.example`).

### A. nCore Belépési Adatok
Add meg az nCore felhasználónevedet és jelszavadat (opcionálisan kétlépcsős passkey-t) a beállításokban. A hitelesítő adatok kizárólag a helyi `.env` fájlban tárolódnak.

### B. TMDB API Kulcs
1. Regisztrálj ingyenesen a [themoviedb.org/signup](https://www.themoviedb.org/signup) oldalon.
2. Nyisd meg a **Beállítások -> API** menüt, és igényelj egy fejlesztői **API Kulcsot (v3 auth)**.
3. Illeszd be a WebUI beállításai közé (vagy a `.env` `TMDB_API_KEY` sorába).

### C. qBittorrent WebUI Beállítása
1. A qBittorrentben nyisd meg az **Eszközök -> Beállítások -> Web UI** menüt (`Alt + O`).
2. Engedélyezd a **Webes felhasználói felület (Web UI)** opciót (`127.0.0.1`, port: `8080`).
3. Add meg a WebUI felhasználónevét és jelszavát a letöltő beállításaiban is.

### D. Plex és Jellyfin Médiaszerver Beállítása
- **Médiaszerver Üzemmód (`MEDIA_SERVER_MODE`):** Állítható `both` (Plex + Jellyfin egyszerre), `plex` vagy `jellyfin` módra.
- **Plex:** Helyi Windows telepítés esetén a token egyetlen kattintással kinyerhető a Registry-ből a **Plex Token Segéddel**, vagy jóváhagyható böngészős **Plex PIN** belépéssel.
- **Jellyfin:** A **Jellyfin API Kulcs & Gyors Belépés Segéd** segítségével a szerver címe (alapértelmezetten `http://localhost:8096`), felhasználóneved és jelszavad megadásával 1 kattintással lekérhető és elmenthető az AccessToken + User ID, vagy bemásolható a Jellyfin Vezérlőpultban létrehozott API kulcs.

### E. Lokális Gemini AI Feliratfordító (`Gemini-AI_plexfordító`) Összekötése
1. A **Rendszer & Beállítások** fülön ellenőrizd a `Gemini-AI_plexfordító Projekt Mappa` útvonalát (alapértelmezetten `C:/Users/gyuri/PycharmProjects/Gemini-AI_plexfordító`).
2. Add meg a **Gemini** (`google`) vagy **OpenAI** (`openai`) API kulcsot — vagy ha a külső `settings.json` már tartalmazza, hagyd a kulcsot üresen `auto` módban. Lokális modellhez válaszd az `ollama` opciót (`http://localhost:11434`).
3. A **Gemini AI Feliratfordító Segéd & Összekötés** panelben:
   - A **Beállítások Szinkronizálása** gombbal egy kattintással átadhatod a film/sorozat mappákat és Plex adatokat a `settings.json`-ba (automatikusan átállítva a külső Web Dashboard `8080`-as portját `8765`-re a qBittorrent portütközés elkerülésére).
   - Az **AI Fordítás Tesztelése** gombbal 2 soros próbafordítással ellenőrizheted a modellt és az API kapcsolatot.

---

## 5. Mellékelt Szkriptek és Indítófájlok

A projekt gyökerében és a `scripts/` mappában az alábbi segédeszközök érhetők el:

| Állomány | Feladat és Rendeltetés |
| :--- | :--- |
| `Inditas_Windows.bat` | Elsődleges gyorsindító Windowsra. Ellenőrzi a Pythont, aktiválja a virtuális környezetet, elindítja a háttérszálat, a tálcaikont és a webes felületet. |
| `TELEPITO_ES_INDITO.bat` | Teljes körű, egykattintásos telepítő és indító tiszta gépekre vagy új verziók kicsomagolásakor. |
| `Csendes_Inditas.vbs` | VBScript alapú csendes indító, amely elrejti a konzolablakot, így a program láthatatlanul fut a rendszertálcáról. |
| `Inditas.bat` / `run_app.bat` | Alternatív közvetlen indító kötegfájlok. |
| `launcher.py` | Központi vezérlő: ellenőrzi a qBittorrent futását, elindítja a tálcaikont (`pystray`), a háttérszálat (`BackgroundWorker`) és a Streamlit szervert. |
| `scripts/install.ps1` | PowerShell telepítő és beállítás-migráló (`%APPDATA%\NcoreMediaDownloader`). |
| `scripts/deploy_to_downloads.py` | Létrehozza a verziózott telepítő ZIP csomagot a Letöltések mappában. |
| `scripts/get_plex_token.py` | Interaktív segédprogram a Plex hitelesítési token kinyerésére Windows Registry-ből vagy Plex fiókból. |
| `scripts/package_release.py` | Publikus, érzékeny adatokat nem tartalmazó forráskód-csomagoló szkript. |
| `Frissits_Gemini_Exportot.bat` / `Frissits_Gemini_Argon.bat` | Fejlesztői export-generáló kötegfájlok. |

---

## 6. Tesztek, Hibakeresés és Stabilitás

A rendszer működését **136 darab automatizált pytest egység- és integrációs teszt** ellenőrzi (100% sikeres futással).

A tesztek futtatása a projekt gyökeréből:

```bash
python -m pytest tests/ -v
```

### Főbb tesztelt területek:
- **AI Felirat Híd & Nyelvészlelés (`test_ai_subtitle_bridge.py`):** `Gemini-AI_plexfordító` `settings.json` beolvasás és kétirányú szinkronizálás (`8080 -> 8765` portvédelemmel), SRT blokkosítás, Whisper hallucináció-szűrés, Quality Gate visszaállítás, `series_context.json` sorozat-memória, `.en.srt` vs `.hu.srt` megkülönböztetés a `MediaOrganizer`-ben, `needs_api_key` és `queued -> completed` háttérfolyamatok.
- **Jellyfin, Dual Médiaszerver & Hiba-Backlog (`test_jellyfin_and_backlog.py`):** `JellyfinService` REST kliens (hitelesítés, indexelés, O(1) médiakeresés, aktív munkamenetek, megnézett elemek), `MediaServerManager` (`both`/`plex`/`jellyfin`), `ErrorBacklogService` deduplikáció és titok-maszkolás (`AIza...`, `sk-...`, jelszavak, tokenek), `RLock` és batch optimalizálások.
- **Kereső, nCore Scraper, Felirat-Kaszkád & Radarok (`test_full_suite.py`, `test_optimizations.py`, `test_browse_categories.py`, `test_new_features.py`, `test_components.py`, `test_tray_and_worker.py`):** TMDB fuzzy matcher, nCore IMDb keresés és CAM-szűrés, 3-lépcsős magyar felirat letöltés és kódoláskonverzió, 4 Radar modul, Hardlink és HnR felügyelet, tálcaikon és háttérworker életciklus.

---

## 7. Mappastruktúra

```text
ncore-plex-downloader/
├── Inditas_Windows.bat          # Elsődleges Windows gyorsindító kötegfájl
├── TELEPITO_ES_INDITO.bat       # Egykattintásos telepítő és indító
├── Csendes_Inditas.vbs          # Konzolablak nélküli csendes indító VBScript
├── launcher.py                  # Központi indító: tálcaikon, háttérszál, qBittorrent és WebUI
├── requirements.txt             # Szükséges Python csomagok jegyzéke
├── .env.example                 # Konfigurációs sablon (jelszavak és tokenek nélkül)
├── .gitignore                   # Verziókövetési szabályzat: titkok, adatfájlok és logok kizárása
├── README.md                    # Hivatalos projekt dokumentáció
├── LICENSE                      # MIT licenc
├── scripts/                     # Telepítő, token-kinyerő és csomagoló segédszkriptek
├── tests/                       # 136 db automatizált pytest egység- és integrációs teszt
│   ├── test_ai_subtitle_bridge.py
│   ├── test_jellyfin_and_backlog.py
│   └── ...
└── src/
    ├── config/
    │   └── settings.py          # Pydantic Settings (.env betöltés és validáció)
    ├── models/
    │   └── media.py             # Adatmodellek előfordított regex gyorsítótárral
    ├── services/
    │   ├── tmdb_service.py      # TMDB kereső, fuzzy matcher és metaadatok
    │   ├── ncore_service.py     # nCore bejelentkezés, IMDb keresés és rangsorolás
    │   ├── torrent_service.py   # qBittorrent WebUI API és HnR felügyelet
    │   ├── subtitle_service.py  # 3-lépcsős magyar és angol feliratkereső, nyelvdetektálás
    │   ├── ai_subtitle_service.py # Gemini-AI_plexfordító híd, FFmpeg kinyerés és LLM fordítás
    │   ├── plex_service.py      # Plex API kliens, O(1) index és könyvtárfrissítés
    │   ├── jellyfin_service.py  # Jellyfin REST API kliens, hitelesítés és O(1) index
    │   ├── media_server_manager.py # Egységes Plex / Jellyfin / Dual mód vezérlő
    │   ├── diagnostic_service.py # Rendszer-diagnosztika
    │   └── tray_service.py      # Windows rendszertálca ikon és Toast értesítések
    ├── core/
    │   ├── orchestrator.py      # Szálbiztos központi vezérlő (RLock, batch lekérdezés, dirty-flag mentés)
    │   ├── organizer.py         # Fájlrendező (Hardlink, másolási ETA, .hu.srt / .en.srt szétválasztás)
    │   ├── error_backlog.py     # Perzisztens incidens- és hiba-backlog titokmaszkolással
    │   ├── movie_radar.py       # Mozi-Radar (CAM-szűrő)
    │   ├── series_radar.py      # Sorozat-Radar (új epizódok)
    │   ├── subtitle_radar.py    # Felirat-Radar (online + AI fallback)
    │   ├── audio_radar.py       # Szinkron-Radar (HD magyar szinkron upgrade)
    │   ├── watchlist.py         # Kívánságlista menedzser
    │   ├── watchlist_sync.py    # IMDb / Letterboxd / Trakt / CSV szinkronizáló
    │   ├── atomic_storage.py    # Atomikus JSON mentés és .bak helyreállítás
    │   ├── settings_migrator.py # Beállítás-megőrző frissítéseknél (%APPDATA%)
    │   ├── autostart.py         # Windows automatikus indítás (Startup)
    │   ├── logger.py            # Loguru naplózás + ErrorBacklog integráció
    │   └── background_worker.py # Csendes háttérszál és értesítések
    └── ui/
        ├── app.py               # Streamlit webes és mobilbarát kezelőfelület
        └── styles.py            # Egyedi CSS témázás

---

## 8. Biztonság és Adatvédelem

- A git tároló **szigorúan kizár** minden személyes azonosítót, jelszót, sütit, passkey-t és privát tokent.
- A konfigurációt a helyi `.env` fájl és a `%APPDATA%\NcoreMediaDownloader` mappa tárolja, melyeket a `.gitignore` kizár a verziókövetésből.
- A beépített `ErrorBacklogService` automatikusan maszkol minden érzékeny adatot (`[MASZKOLVA]` — beleértve a jelszavakat, Plex/Jellyfin tokeneket és `AIza...` / `sk-...` API kulcsokat) a hibajelentések és a backlog mentése előtt.
- A program forráskódja 100%-ban nyílt és kizárólag a helyi gépen fut.

---

## 9. Gyakran Ismételt Kérdések (GYIK)

<details>
<summary><b>1. Miért jobb ez, mint kézzel letölteni az nCore-ról?</b></summary>

A hagyományos módszernél kézzel kell megkeresni a megfelelő release-t, figyelni kell az azonos című filmek kizárására, utólag át kell nevezni a fájlokat a médiaszerver szabványai szerint, feliratot kell keresni, konvertálni kell a karakterkódolást, és kezelni kell a seedelést.

Ez a rendszer az IMDb kód alapján 100%-os egyezést ad, automatikusan letölti vagy AI-val lefordítja a magyar feliratot, hardlinkkel azonnal beilleszti a Plex és/vagy Jellyfin könyvtárába, majd a 48 órás Hit & Run szabály teljesítése után takarítja a temp fájlt.
</details>

<details>
<summary><b>2. Mi az a Hardlink és miért takarít meg rengeteg tárhelyet?</b></summary>

Az nCore Hit & Run szabályai miatt a letöltött torrentet legalább 48 órán át (vagy 1.0 arányig) seedelni kell. Hagyományos másolás esetén egy 15 GB-os film kétszer foglalná a helyet (15 GB letöltés + 15 GB a médiakönyvtárban = 30 GB).

Hardlinkkel a videófájl a másodperc törtrésze alatt megjelenik a Plex és Jellyfin mappájában úgy, hogy a torrent kliens változatlanul seedeli az eredeti helyén — **0 MB plusz tárhelyhasználattal**.
</details>

<details>
<summary><b>3. Használhatom a Plexet és a Jellyfint egyszerre, vagy külön-külön?</b></summary>

**Igen.** A **Rendszer & Beállítások** fülön választható a **Médiaszerver Üzemmód**: `both` (Plex + Jellyfin párhuzamosan ugyanazon mappák felett), `plex` (csak Plex), vagy `jellyfin` (csak Jellyfin). Mindkét szerver könyvtára egyszerre frissül, a kártyákon és a lejátszás-figyelőben külön jelvénnyel jelenik meg, melyik szerveren elérhető az adott film.
</details>

<details>
<summary><b>4. Mi történik, ha egy letöltött filmhez csak angol vagy más idegen nyelvű felirat van?</b></summary>

A `MediaOrganizer` automatikusan felismeri az idegen nyelvű `.srt` fájlokat (ezeket `.en.srt` néven menti el `.hu.srt` helyett). Ha sem online magyar felirat, sem beágyazott magyar sáv nem létezik, a lokális **`Gemini-AI_plexfordító`** híd automatikusan kinyeri a beágyazott/angol feliratot (vagy igény esetén Whisper STT-vel generálja), magyarra fordítja Google Gemini / OpenAI / Ollama segítségével, menti `.hu.srt`-ként, majd értesítést küld és frissíti a médiaszervereket. Kézzel feltöltött angol `.srt` vagy `.zip` esetén a felület automatikusan felajánlja az azonnali AI magyarítást csatolás előtt.
</details>

<details>
<summary><b>5. Törlődnek a filmjeim a 48 órás Hit & Run után?</b></summary>

**Nem.** A seedelési kötelezettség teljesítése után kizárólag a qBittorrentből kerül le a feladat (valamint igény esetén az ideiglenes letöltési mappából a felesleges duplikátum). A Plex/Jellyfin könyvtárába rendezett filmek és `.hu.srt` feliratok maradéktalanul megmaradnak a merevlemezen.
</details>

<details>
<summary><b>6. Hogyan tudom visszakövetni, ha éjszaka a háttérben hiba történt?</b></summary>

A **Hibakeresés & Logok** fülön található **Hiba-Backlog (`ErrorBacklogService`)** minden figyelmeztetést és hibát perzisztensen tárol az ismétlődések számával, teljes stack trace-szel és magyar hibaelhárítási javaslattal. Az incidensek szűrhetők komponensenként (`nCore`, `qBittorrent`, `Plex`, `Jellyfin`, `AI Fordító` stb.), valamint 1 kattintással exportálhatók `.md` vagy `.json` jelentésként.
</details>

---

## 10. Licenc

A projekt az [MIT Licenc](LICENSE) feltételei szerint szabadon használható, módosítható és terjeszthető. Kizárólag személyes otthoni archiválási és oktatási célokat szolgál.
