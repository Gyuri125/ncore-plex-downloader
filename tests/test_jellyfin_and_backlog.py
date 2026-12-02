import json
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config.settings import Settings
from src.core.error_backlog import ErrorBacklogService, classify_category, suggest_hint
from src.core.orchestrator import Orchestrator
from src.models.media import MediaItem, MediaType, TorrentRelease
from src.services.jellyfin_service import JellyfinService
from src.services.media_server_manager import MediaServerManager
from src.services.plex_service import PlexService


def test_plex_service_is_configured_property():
    """Ellenőrzi a javított publikus is_configured property-t a PlexService-en (AttributeError ellen)."""
    p_unconf = PlexService(server_url="", token="")
    assert p_unconf.is_configured is False

    p_conf = PlexService(server_url="http://localhost:32400", token="real_token_123")
    assert p_conf.is_configured is True


def test_jellyfin_service_connect_refresh_has_media_and_watched(tmp_path):
    """Teljes körű teszt a JellyfinService REST kliens műveleteire (connect, refresh, index, has_media, sessions, watched)."""
    jf = JellyfinService(server_url="http://localhost:8096", api_key="jf_secret_key_99", user_id="u1")
    assert jf.is_configured is True

    def mock_get(url, params=None, headers=None):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        u = str(url)
        if u.endswith("/System/Info"):
            resp.status_code = 200
            resp.json.return_value = {"ServerName": "OtthoniJellyfin", "Version": "10.9.11"}
        elif u.endswith("/Library/VirtualFolders"):
            resp.status_code = 200
            resp.json.return_value = [
                {"Name": "Filmek", "CollectionType": "movies", "ItemId": "lib_mov"},
                {"Name": "Sorozatok", "CollectionType": "tvshows", "ItemId": "lib_tv"},
            ]
        elif "/Users/u1/Items" in u:
            resp.status_code = 200
            resp.json.return_value = {
                "Items": [
                    {
                        "Id": "jf_item_1",
                        "Name": "Dűne",
                        "Type": "Movie",
                        "ProductionYear": 2021,
                        "Path": str(tmp_path / "dune.mkv"),
                        "MediaSources": [{"Path": str(tmp_path / "dune.mkv"), "Size": 10 * (1024 ** 3)}],
                        "UserData": {"LastPlayedDate": "2026-11-25T20:00:00Z", "PlayCount": 1},
                    }
                ]
            }
        elif u.endswith("/Items"):
            resp.status_code = 200
            resp.json.return_value = {
                "Items": [
                    {
                        "Name": "Dűne: Második rész",
                        "OriginalTitle": "Dune: Part Two",
                        "ProductionYear": 2024,
                        "ProviderIds": {"Imdb": "tt15239678", "Tmdb": "693134"},
                    }
                ]
            }
        elif u.endswith("/Sessions"):
            resp.status_code = 200
            resp.json.return_value = [
                {
                    "UserName": "Apa",
                    "DeviceName": "Samsung TV",
                    "NowPlayingItem": {"Name": "Gladiátor II"},
                    "PlayState": {"IsPaused": False},
                },
                {
                    "UserName": "IdleUser",
                    "DeviceName": "Web",
                    "NowPlayingItem": None,
                },
            ]
        else:
            resp.status_code = 404
        return resp

    def mock_post(url, params=None, headers=None, json=None):
        resp = MagicMock()
        resp.status_code = 204
        return resp

    with patch.object(jf.client, "get", side_effect=mock_get), \
         patch.object(jf.client, "post", side_effect=mock_post) as mock_p:
        assert jf.connect() is True
        assert jf.server_name == "OtthoniJellyfin"

        # Célzott film könyvtár frissítése
        assert jf.refresh_movies() is True
        assert any("lib_mov/Refresh" in str(c.args[0]) for c in mock_p.call_args_list)

        # Könyvtár előindex és O(1) találat IMDb / TMDB / cím alapján
        assert jf.preload_library_index() is True
        assert jf.has_media("Ismeretlen Cím", imdb_id="tt15239678") is True
        assert jf.has_media("Dűne: Második rész", year=2024) is True
        assert jf.has_media("Nem Létező Film", year=1999) is False

        # Aktív lejátszás
        assert jf.has_active_playback() is True
        sessions = jf.get_active_sessions()
        assert len(sessions) == 1
        assert sessions[0]["server"] == "Jellyfin"
        assert sessions[0]["player"] == "Samsung TV"

        # Megnézett elemek
        watched = jf.get_watched_items()
        assert len(watched) == 1
        assert watched[0]["title"] == "Dűne"
        assert watched[0]["server"] == "Jellyfin"
        assert "10.00 GB" in watched[0]["size_human"]


def test_jellyfin_authenticate_by_name():
    """Teszteli a Jellyfin felhasználónév + jelszó alapú egykattintásos token lekérést."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "AccessToken": "jf_tok_abc123",
        "User": {"Id": "user_guid_99", "Name": "Gyuri"},
    }

    with patch("src.services.jellyfin_service.httpx.Client") as mock_cli_cls:
        mock_cli = mock_cli_cls.return_value.__enter__.return_value
        mock_cli.post.return_value = mock_resp

        res = JellyfinService.authenticate_by_name("http://localhost:8096/", "Gyuri", "secret123")
        assert res["success"] is True
        assert res["token"] == "jf_tok_abc123"
        assert res["user_id"] == "user_guid_99"
        assert res["server_url"] == "http://localhost:8096"


def test_media_server_manager_modes_plex_jellyfin_and_both():
    """Teszteli a MediaServerManager működését mindhárom módban (plex, jellyfin, both) és deduplikálását."""
    orch = Orchestrator()
    orch.plex_service = MagicMock()
    orch.plex_service.is_configured = True
    orch.plex_service.has_media.return_value = True
    orch.plex_service.has_active_playback.return_value = False
    orch.plex_service.get_watched_items.return_value = [
        {
            "rating_key": "p1",
            "title": "Oppenheimer",
            "year": 2023,
            "type": "movie",
            "size_bytes": 20 * 1024 ** 3,
            "size_human": "20.00 GB",
            "file_paths": ["D:/Media/Movies/Oppenheimer (2023)/Oppenheimer.mkv"],
            "last_viewed_at": "2026-11-25 18:00",
        }
    ]

    orch.jellyfin_service = MagicMock()
    orch.jellyfin_service.is_configured = True
    orch.jellyfin_service.has_media.return_value = True
    orch.jellyfin_service.has_active_playback.return_value = True
    orch.jellyfin_service.get_watched_items.return_value = [
        {
            "rating_key": "j1",
            "title": "Oppenheimer",
            "year": 2023,
            "type": "movie",
            "size_bytes": 20 * 1024 ** 3,
            "size_human": "20.00 GB",
            "file_paths": ["D:/Media/Movies/Oppenheimer (2023)/Oppenheimer.mkv"],
            "last_viewed_at": "2026-11-25 18:00",
        },
        {
            "rating_key": "j2",
            "title": "Shogun",
            "year": 2024,
            "type": "show",
            "size_bytes": 4 * 1024 ** 3,
            "size_human": "4.00 GB",
            "file_paths": ["D:/Media/TV Shows/Shogun/S01E01.mkv"],
            "last_viewed_at": "2026-11-25 19:00",
        },
    ]

    # 1. Dual mód ('both')
    orch.settings.MEDIA_SERVER_MODE = "both"
    assert orch.media_server.display_label() == "Plex + Jellyfin"
    assert orch.media_server.refresh_library("movie") is True
    orch.plex_service.refresh_library.assert_called_once_with(media_type="movie")
    orch.jellyfin_service.refresh_library.assert_called_once_with(media_type="movie")
    assert orch.media_server.has_active_playback() is True

    det = orch.media_server.has_media_detailed("Oppenheimer", 2023)
    assert det == {"in_any": True, "in_plex": True, "in_jellyfin": True}

    # Megnézettek összevonása: ugyanaz a fájlútvonal nem jelenik meg duplán
    watched_both = orch.media_server.get_watched_items()
    assert len(watched_both) == 2
    oppen = next(x for x in watched_both if x["title"] == "Oppenheimer")
    assert oppen["servers"] == ["Plex", "Jellyfin"]

    # 2. Csak Jellyfin mód ('jellyfin')
    orch.plex_service.refresh_library.reset_mock()
    orch.jellyfin_service.refresh_library.reset_mock()
    orch.settings.MEDIA_SERVER_MODE = "jellyfin"
    assert orch.media_server.display_label() == "Jellyfin"
    orch.media_server.refresh_library("show")
    orch.plex_service.refresh_library.assert_not_called()
    orch.jellyfin_service.refresh_library.assert_called_once_with(media_type="show")
    det_jf = orch.media_server.has_media_detailed("Oppenheimer", 2023)
    assert det_jf == {"in_any": True, "in_plex": False, "in_jellyfin": True}

    # 3. Csak Plex mód ('plex')
    orch.plex_service.refresh_library.reset_mock()
    orch.jellyfin_service.refresh_library.reset_mock()
    orch.settings.MEDIA_SERVER_MODE = "plex"
    assert orch.media_server.display_label() == "Plex"
    orch.media_server.refresh_library("all")
    orch.plex_service.refresh_library.assert_called_once_with(media_type="all")
    orch.jellyfin_service.refresh_library.assert_not_called()


def test_error_backlog_deduplication_secret_masking_and_exports(tmp_path):
    """Teszteli a Hiba-Backlog deduplikációt, automatikus titokmaszkolást, feloldást és exportálást."""
    backlog_file = tmp_path / "error_backlog.json"
    mock_settings = Settings(
        NCORE_PASSWORD="SzuperTitkosNcorePass99!",
        PLEX_TOKEN="secret_plex_tok_xyz789",
        JELLYFIN_API_KEY="secret_jf_api_abc456",
    )

    with patch("src.core.error_backlog.get_settings", return_value=mock_settings):
        bl = ErrorBacklogService(data_file=backlog_file)

        # 1. Ismétlődő hiba -> ugyanazzal az ujjlenyomattal occurrences=2 lesz, és a jelszó maszkolódik
        inc1 = bl.record_incident(
            severity="ERROR",
            message="Nem sikerült belépni ide: password=SzuperTitkosNcorePass99! token=secret_plex_tok_xyz789",
            source_location="ncore_service.py:login:95",
            exception_type="ConnectionError",
            traceback_text="Traceback ...\nSecret: secret_jf_api_abc456",
            media_title="Dűne 2",
        )
        assert inc1 is not None
        assert "SzuperTitkosNcorePass99!" not in inc1["message"]
        assert "secret_plex_tok_xyz789" not in inc1["message"]
        assert "secret_jf_api_abc456" not in inc1["traceback"]
        assert "[MASZKOLVA]" in inc1["message"]
        assert inc1["category"] == "nCore"
        assert inc1["occurrences"] == 1

        inc2 = bl.record_incident(
            severity="ERROR",
            message="Nem sikerült belépni ide: password=SzuperTitkosNcorePass99! token=secret_plex_tok_xyz789",
            source_location="ncore_service.py:login:95",
        )
        assert inc2["incident_id"] == inc1["incident_id"]
        assert inc2["occurrences"] == 2

        # 2. Másik súlyosság (WARNING) külön bejegyzés
        inc_w = bl.record_incident(
            severity="WARNING",
            message="Nincs elegendő szabad hely a célmeghajtón (szabad: 2.1 GB)",
            source_location="organizer.py:_place_file:450",
        )
        assert inc_w["category"] == "Fájlmozgatás & Lemez"
        assert "tárhely" in inc_w["hint"].lower()

        summary = bl.get_summary_counts()
        assert summary["total"] == 2
        assert summary["unresolved"] == 2
        assert summary["errors_unresolved"] == 1
        assert summary["warnings_unresolved"] == 1

        # 3. Megoldottként jelölés -> utána egy új azonos hiba új incidenst nyit
        assert bl.mark_resolved(inc1["incident_id"], True) is True
        summary_after = bl.get_summary_counts()
        assert summary_after["unresolved"] == 1
        assert summary_after["resolved"] == 1

        md = bl.export_as_markdown()
        assert "# Hiba-Backlog Jelentés" in md
        assert "SzuperTitkosNcorePass99!" not in md

        raw_json = json.loads(bl.export_as_json())
        assert len(raw_json) == 2

        # 4. Lemezről történő másodlagos példány betöltése (perzisztencia teszt)
        bl_reloaded = ErrorBacklogService(data_file=backlog_file)
        assert len(bl_reloaded.get_incidents()) == 2


def test_orchestrator_optimizations_batch_dirty_save_and_task_lookup(tmp_path):
    """Teszteli az Orchestrator batch lekérdezést, a dirty-flag mentéskihagyást és a hash/cím alapú keresést."""
    orch = Orchestrator()
    orch.torrent_service = MagicMock()
    orch.organizer = MagicMock()
    orch.plex_service = MagicMock()
    orch.jellyfin_service = MagicMock()

    task_ready = {
        "task_id": "h123",
        "torrent_hash": "h123",
        "media_item": {"tmdb_id": 10, "title_hu": "Teszt Film", "year": 2025, "media_type": "movie"},
        "release": {"torrent_id": "1", "title": "Teszt.Film.2025.1080p", "category": "hd_hun", "has_hungarian_audio": True},
        "status": "in_plex_and_seeding",
        "plex_organized": True,
        "destination_folder": str(tmp_path),
        "destination_files": ["Teszt Film.mkv"],
    }
    mock_tasks = {"h123": task_ready}

    orch.torrent_service.list_active_downloads.return_value = [
        {
            "hash": "h123",
            "name": "Teszt.Film.2025.1080p",
            "is_completed": True,
            "seeding_time_hours": 10.0,
            "ratio": 0.2,
            "progress": 100.0,
        }
    ]
    orch.torrent_service.check_hnr_compliance.return_value = {"compliant": False, "reason": "Seeding"}

    with patch.object(orch, "_load_state", return_value=mock_tasks), \
         patch.object(orch, "_save_state") as mock_save:
        orch.check_and_process_tasks()
        # Egyetlen batch list_active_downloads hívás történt N+1 get_status helyett
        orch.torrent_service.list_active_downloads.assert_called_once_with(include_all=True)
        orch.torrent_service.get_status.assert_not_called()
        # Mivel semmilyen perzisztens mező nem változott, a _save_state NEM futott le feleslegesen!
        mock_save.assert_not_called()

    # Feladat visszakeresése (render_active_downloads_section bugfix)
    found_by_hash = orch.get_task_by_hash_or_title("h123", None)
    assert found_by_hash is task_ready
    found_by_title = orch.get_task_by_hash_or_title("unknown", "Teszt.Film.2025.1080p")
    assert found_by_title is task_ready

    # Élő snapshot cache (2 mp TTL)
    orch.torrent_service.list_active_downloads.reset_mock()
    snap1 = orch.get_live_downloads_snapshot(include_all=True, cache_ttl=5.0)
    snap2 = orch.get_live_downloads_snapshot(include_all=True, cache_ttl=5.0)
    assert len(snap1) == 1
    assert snap1 == snap2
    assert orch.torrent_service.list_active_downloads.call_count == 1


def test_tmdb_search_early_exit_optimization():
    """Teszteli, hogy pontos elsődleges /search/multi találatnál a TMDB kereső korán kilép (nincs felesleges extra kérés)."""
    from src.services.tmdb_service import TMDBService

    tmdb = TMDBService(api_key="mock_key")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "results": [
            {
                "id": 98,
                "media_type": "movie",
                "title": "Gladiator",
                "original_title": "Gladiator",
                "release_date": "2000-05-01",
            }
        ]
    }
    candidates = {}
    with patch.object(tmdb.client, "get", return_value=mock_resp) as mock_get:
        tmdb._execute_search_queries(["Gladiator", "Gladiator2", "Gladiator3"], candidates)
        assert 98 in candidates
        # Csak 1 db /search/multi kérés futott le a pontos egyezés miatt!
        assert mock_get.call_count == 1


def test_torrent_release_cached_properties():
    """Teszteli, hogy a TorrentRelease specs/season_num/season_tag cache helyes és nem változtatja a model_dump()-ot."""
    rel = TorrentRelease(
        torrent_id="777",
        title="Dune.Part.Two.2024.2160p.UHD.BluRay.x265.HUN-FLUX",
        category="hd_hun",
        size_bytes=123456,
        has_hungarian_audio=True,
    )
    sp1 = rel.specs
    sp2 = rel.specs
    assert sp1 is sp2
    assert sp1["resolution"] == "2160p (4K UHD)"
    dumped = rel.model_dump()
    assert "_specs_cache" not in dumped
    assert set(dumped.keys()) >= {"torrent_id", "title", "category", "has_hungarian_audio"}
