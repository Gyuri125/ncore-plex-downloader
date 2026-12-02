import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config.settings import Settings
from src.core.error_backlog import ErrorBacklogService, classify_category, suggest_hint
from src.core.orchestrator import Orchestrator
from src.core.subtitle_radar import SubtitleRadarManager
from src.models.media import MediaItem, MediaType, TorrentRelease
from src.services.ai_subtitle_service import (
    AISubtitleService,
    SrtBlock,
    apply_llm_translation,
    blocks_to_llm_format,
    clean_whisper_blocks,
    parse_srt_text,
)
from src.services.subtitle_service import SubtitleService


def _make_dummy_settings(tmp_path: Path, ai_dir: Path, **overrides) -> Settings:
    movies_dir = tmp_path / "Movies"
    series_dir = tmp_path / "Series"
    dl_dir = tmp_path / "Downloads"
    movies_dir.mkdir(parents=True, exist_ok=True)
    series_dir.mkdir(parents=True, exist_ok=True)
    dl_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        TMDB_API_KEY="tmdb_dummy",
        NCORE_USERNAME="u",
        NCORE_PASSWORD="p",
        PLEX_MOVIES_DIR=movies_dir,
        PLEX_SERIES_DIR=series_dir,
        DOWNLOAD_TEMP_DIR=dl_dir,
        PLEX_SERVER_URL="http://localhost:32400",
        PLEX_TOKEN="plex_tok_123",
        AI_SUBTITLER_PATH=ai_dir,
        **overrides,
    )


def test_config_resolution_placeholder_filter_and_sync(tmp_path):
    """settings.json beolvasás, placeholder szűrés, .env felülbírálás és portütközés (8080->8765) javítás."""
    ai_dir = tmp_path / "Gemini-AI_plexfordító"
    src_cfg_dir = ai_dir / "plex_subtitler"
    dist_dir = ai_dir / "dist" / "PlexSubtitler"
    src_cfg_dir.mkdir(parents=True)
    dist_dir.mkdir(parents=True)
    (dist_dir / "PlexSubtitler.exe").write_bytes(b"MZ")

    ext_json = {
        "app1": {"watch_dirs": ["C:/Old"], "web_dashboard_port": 8080},
        "app2": {
            "llm_provider": "google",
            "llm_api_key": "YOUR_GEMINI_OR_OPENAI_API_KEY_HERE",
            "llm_model": "",
        },
    }
    (src_cfg_dir / "settings.json").write_text(json.dumps(ext_json), encoding="utf-8")

    # 1. Placeholder API kulcs kiszűrése
    s1 = _make_dummy_settings(tmp_path, ai_dir, AI_SUBTITLER_API_KEY=None)
    svc = AISubtitleService()
    with patch("src.services.ai_subtitle_service.get_settings", return_value=s1):
        cfg1 = svc.get_effective_config()
        assert cfg1["provider"] == "google"
        assert cfg1["model"] == "gemini-2.0-flash"
        assert cfg1["has_api_key"] is False
        assert svc.is_ready_for_translation() is False

    # 2. Valódi kulcs + szinkronizáció + 8080 -> 8765 portvédelem
    s2 = _make_dummy_settings(
        tmp_path,
        ai_dir,
        AI_SUBTITLER_PROVIDER="openai",
        AI_SUBTITLER_MODEL="gpt-4o-mini",
        AI_SUBTITLER_API_KEY="sk-testsecretkey1234567890abcd",
    )
    with patch("src.services.ai_subtitle_service.get_settings", return_value=s2):
        cfg2 = svc.get_effective_config()
        assert cfg2["provider"] == "openai"
        assert cfg2["model"] == "gpt-4o-mini"
        assert cfg2["has_api_key"] is True
        assert svc.is_ready_for_translation() is True

        sync_res = svc.sync_settings_to_external_app()
        assert sync_res["success"] is True
        assert len(sync_res["updated_files"]) == 2

        synced_src = json.loads((src_cfg_dir / "settings.json").read_text(encoding="utf-8"))
        assert synced_src["app1"]["web_dashboard_port"] == 8765
        assert synced_src["app1"]["watch_dirs"] == [str(s2.PLEX_MOVIES_DIR), str(s2.PLEX_SERIES_DIR)]
        assert synced_src["app2"]["llm_provider"] == "openai"
        assert synced_src["app2"]["llm_model"] == "gpt-4o-mini"
        assert synced_src["app2"]["plex_token"] == "plex_tok_123"


def test_srt_parser_quality_gate_whisper_cleanup_and_series_memory(tmp_path):
    """SRT parszolás, Whisper hallucináció-szűrés, Quality Gate helyreállítás és series_context.json."""
    raw_srt = (
        "\ufeff1\r\n00:00:01,000 --> 00:00:03,000\r\nHello world!\r\nSecond line.\r\n\r\n"
        "2\r\n00:00:04,000 --> 00:00:06,000\r\nThank you for watching!\r\n\r\n"
        "3\r\n00:00:07,000 --> 00:00:09,000\r\nHow are you?\r\n"
    )
    blocks = parse_srt_text(raw_srt)
    assert len(blocks) == 3

    cleaned = clean_whisper_blocks(blocks)
    assert len(cleaned) == 2  # "Thank you for watching!" kiszűrve
    assert cleaned[0].index == 1
    assert cleaned[1].index == 2
    assert cleaned[1].text == "How are you?"

    llm_in = blocks_to_llm_format(cleaned)
    assert "[1] Hello world! \\n Second line." in llm_in

    # Szándékosan kihagyjuk a [2]-es blokkot az LLM válaszból -> Quality Gate állítsa vissza!
    repaired = apply_llm_translation(cleaned, "[1] Szia világ! \\n Második sor.")
    assert len(repaired) == 2
    assert repaired[0].text == "Szia világ!\nMásodik sor."
    assert repaired[1].text == "How are you?"

    # Sorozat-memória + TMDB kontextus
    show_dir = tmp_path / "Series" / "Fallout" / "Season 01"
    show_dir.mkdir(parents=True)
    ep_path = show_dir / "Fallout - S01E02.mkv"
    svc = AISubtitleService()
    item = MediaItem(
        tmdb_id=106379,
        media_type=MediaType.TV,
        title_hu="Fallout",
        title_en="Fallout",
        year=2024,
        genres=["Sci-Fi", "Dráma"],
        overview="Posztapokaliptikus történet a menedékekből.",
    )
    ctx_str = svc._build_extra_context(srt_path=ep_path, media_item=item, series_memory_enabled=True)
    assert "[MEDIA METADATA CONTEXT]:" in ctx_str
    assert "Fallout" in ctx_str
    assert "[SERIES CONTEXT MEMORY]:" in ctx_str
    assert "Season 1 Episode 2" in ctx_str
    assert (show_dir.parent / "series_context.json").is_file()


def test_is_probably_hungarian_srt():
    """Magyar vs. angol SRT tartalom megbízható felismerése."""
    en_srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nWhere are you going tonight?\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nI need to find the ship before dawn.\n"
    )
    hu_srt = (
        "1\n00:00:01,000 --> 00:00:03,000\nHová mész ma este? Szerintem ez őrültség!\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nMeg kell találnunk az űrhajót hajnal előtt.\n"
    )
    assert SubtitleService.is_probably_hungarian_srt(en_srt) is False
    assert SubtitleService.is_probably_hungarian_srt(hu_srt) is True


def test_orchestrator_generate_ai_subtitle_for_task_and_manual_upload(tmp_path):
    """Teljes mockolt AI feliratgenerálás feladathoz + kézi angol SRT feltöltés AI fordítással."""
    ai_dir = tmp_path / "Gemini-AI_plexfordító"
    ai_dir.mkdir()
    s = _make_dummy_settings(
        tmp_path,
        ai_dir,
        AI_SUBTITLER_PROVIDER="google",
        AI_SUBTITLER_MODEL="gemini-2.0-flash",
        AI_SUBTITLER_API_KEY="AIzaDummyTestKey1234567890abcdefghij",
    )

    movie_dir = s.PLEX_MOVIES_DIR / "The Odyssey (2026)"
    movie_dir.mkdir(parents=True)
    vid_file = movie_dir / "The Odyssey (2026) [1080p WEB-DL].mkv"
    vid_file.write_bytes(b"0" * 2048)
    en_srt_file = movie_dir / "The Odyssey (2026) [1080p WEB-DL].en.srt"
    en_srt_file.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHold the line!\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nThe sea awaits us.\n",
        encoding="utf-8",
    )

    state_file = tmp_path / "tasks_state.json"
    radar_file = tmp_path / "subtitle_radar.json"

    media_item = MediaItem(
        tmdb_id=999123,
        imdb_id="tt9991234",
        media_type=MediaType.MOVIE,
        title_hu="Odüsszeia",
        title_en="The Odyssey",
        year=2026,
    )
    release = TorrentRelease(
        torrent_id="12345",
        title="The.Odyssey.2026.1080p.WEB-DL-FLUX",
        category="hd",
        size_bytes=5_000_000_000,
        has_hungarian_audio=False,
    )

    with patch("src.core.orchestrator.get_settings", return_value=s), \
         patch("src.services.ai_subtitle_service.get_settings", return_value=s):
        orch = Orchestrator.__new__(Orchestrator)
        orch.settings = s
        orch.STATE_FILE = state_file
        orch.subtitle_service = SubtitleService()
        orch._ai_subtitle_service = AISubtitleService(subtitle_service=orch.subtitle_service)
        orch._subtitle_radar = SubtitleRadarManager(data_file=radar_file)
        orch._process_lock = MagicMock()
        orch._process_lock.__enter__ = MagicMock(return_value=None)
        orch._process_lock.__exit__ = MagicMock(return_value=False)
        orch.torrent_service = MagicMock()
        orch.media_server = MagicMock()
        orch.organizer = MagicMock()
        orch.organizer.VIDEO_EXTENSIONS = {".mkv", ".mp4"}
        orch.organizer._sanitize_filename = lambda n: n
        orch.organizer._extract_quality_tag = lambda t: "1080p WEB-DL"

        orch._tasks = {
            "hash_abc": {
                "task_id": "hash_abc",
                "torrent_hash": "hash_abc",
                "media_item": media_item.model_dump(),
                "release": release.model_dump(),
                "status": "in_plex_and_seeding",
                "plex_organized": True,
                "destination_folder": str(movie_dir),
                "destination_files": [vid_file.name],
            }
        }
        orch._save_state()
        orch.subtitle_radar.add(media_item, release, destination_folder=str(movie_dir), task_id="hash_abc")

        fake_llm_resp = "[1] Tartsátok a vonalat!\n[2] A tenger vár ránk."
        with patch.object(orch.ai_subtitle_service, "_probe_subtitle_streams", return_value=[]), \
             patch.object(orch.ai_subtitle_service, "_call_llm", return_value=fake_llm_resp):
            res = orch.generate_ai_subtitle_for_task("hash_abc", allow_whisper=False, async_background=False)

        assert res["success"] is True
        expected_hu = movie_dir / "The Odyssey (2026) [1080p WEB-DL].hu.srt"
        expected_short = movie_dir / "Odüsszeia (2026).hu.srt"
        assert expected_hu.is_file()
        assert expected_short.is_file()
        assert "Tartsátok a vonalat!" in expected_hu.read_text(encoding="utf-8")
        assert orch.media_server.refresh_library.called
        assert len(orch.subtitle_radar.get_monitoring()) == 0
        assert len(orch.subtitle_radar.get_resolved()) == 1

        # Kézi angol .srt feltöltés AI fordítással
        with patch.object(orch.ai_subtitle_service, "_call_llm", return_value="[1] Feltöltött fordítás!"):
            man_res = orch.attach_manual_subtitle(
                "hash_abc",
                "english_sub.srt",
                b"1\n00:00:01,000 --> 00:00:02,000\nUploaded subtitle!\n",
                translate_with_ai=True,
            )
        assert man_res["success"] is True
        assert "Gemini AI" in man_res["subtitle_info"]["source"]
        assert "Feltöltött fordítás!" in expected_hu.read_text(encoding="utf-8")


def test_error_backlog_ai_api_key_masking_and_category(tmp_path):
    """Google AIza és OpenAI sk- API kulcsok maszkolása és 'AI Fordító' kategória besorolás."""
    bl = ErrorBacklogService(data_file=tmp_path / "error_backlog.json")
    assert classify_category("src.services.ai_subtitle_service", "Gemini hiba") == "AI Fordító"
    assert "kvótalimit" in suggest_hint("AI Fordító", "HTTP 429 quota exceeded").lower()

    inc = bl.record_incident(
        severity="ERROR",
        source_location="src.services.ai_subtitle_service:translate_srt_text:42",
        message="Gemini hiba: key=AIzaSyB9xTestKeyValue1234567890abcdef and sk-proj-TestSecretKey123456789012",
        context={"api_key": "AIzaSyB9xTestKeyValue1234567890abcdef"},
    )
    assert "AIzaSyB9x" not in inc["message"]
    assert "sk-proj-TestSecret" not in inc["message"]
    assert "[MASZKOLVA]" in inc["message"]
    assert inc["context"]["api_key"] == "[MASZKOLVA]"
    assert inc["category"] == "AI Fordító"


def test_organizer_places_foreign_srt_as_en_srt_not_hu_srt(tmp_path):
    """Ellenőrzi, hogy az idegen nyelvű .srt ne .hu.srt, hanem .en.srt névre kerüljön, a magyar viszont .hu.srt maradjon."""
    from src.core.organizer import MediaOrganizer

    s = _make_dummy_settings(tmp_path, tmp_path / "AI")
    with patch("src.core.organizer.get_settings", return_value=s):
        org = MediaOrganizer()

        # 1. Angol felirat a torrent mappájában -> .en.srt kell legyen!
        src_en = tmp_path / "dl_en"
        src_en.mkdir()
        (src_en / "Movie.2025.1080p.WEB-DL.mkv").write_bytes(b"0" * 2048)
        (src_en / "Movie.eng.srt").write_text(
            "1\n00:00:01,000 --> 00:00:03,000\nWhere are you going tonight and what do you want?\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nI think we should leave this place right now because it is dark.\n",
            encoding="utf-8",
        )
        m_en = MediaItem(tmdb_id=501, title_hu="Angol Film", title_en="English Movie", year=2025, media_type=MediaType.MOVIE)
        rel_en = TorrentRelease(torrent_id="1", title="English.Movie.2025.1080p.WEB-DL", category="hd", size_bytes=2048)
        placed_en = org.organize_media(src_en, m_en, rel_en)

        assert org.last_has_foreign_sub is True
        assert any(p.name.endswith(".en.srt") for p in placed_en)
        assert not any(p.name.endswith(".hu.srt") for p in placed_en)

        # 2. Valódi magyar felirat a torrentben -> továbbra is .hu.srt lesz!
        src_hu = tmp_path / "dl_hu"
        src_hu.mkdir()
        (src_hu / "Magyar.2025.1080p.WEB-DL.mkv").write_bytes(b"0" * 2048)
        (src_hu / "Magyar.hun.srt").write_text(
            "1\n00:00:01,000 --> 00:00:03,000\nHová mész ma este, és mit szeretnél csinálni?\n\n"
            "2\n00:00:04,000 --> 00:00:06,000\nSzerintem jobb lesz, ha őrülten gyorsan indulunk!\n",
            encoding="utf-8",
        )
        m_hu = MediaItem(tmdb_id=502, title_hu="Magyar Film", title_en="Hungarian Movie", year=2025, media_type=MediaType.MOVIE)
        rel_hu = TorrentRelease(torrent_id="2", title="Magyar.Film.2025.1080p.WEB-DL", category="hd", size_bytes=2048)
        placed_hu = org.organize_media(src_hu, m_hu, rel_hu)

        assert org.last_has_foreign_sub is False
        assert any(p.name.endswith(".hu.srt") for p in placed_hu)


def test_auto_ai_translation_triggered_and_status_tracked_on_foreign_sub(tmp_path):
    """Ellenőrzi az automata visszajelzéseket (needs_api_key vs queued/completed) és a get_active_or_recent_jobs()-t."""
    import time
    from src.core.organizer import MediaOrganizer

    ai_dir = tmp_path / "Gemini-AI_plexfordító"
    ai_dir.mkdir()
    item = MediaItem(tmdb_id=777, title_hu="Teszt Film", title_en="Test Movie", year=2026, media_type=MediaType.MOVIE)
    rel = TorrentRelease(torrent_id="t7", title="Test.Movie.2026.1080p.WEB-DL", category="hd", size_bytes=2048, has_hungarian_audio=False)

    # A) API kulcs hiányában -> needs_api_key + világos magyar üzenet
    s_no_key = _make_dummy_settings(tmp_path / "no_key", ai_dir, AI_SUBTITLER_API_KEY=None)
    with patch("src.services.ai_subtitle_service.get_settings", return_value=s_no_key), \
         patch("src.core.orchestrator.get_settings", return_value=s_no_key), \
         patch("src.core.organizer.get_settings", return_value=s_no_key):
        orch = Orchestrator.__new__(Orchestrator)
        orch.settings = s_no_key
        orch.STATE_FILE = tmp_path / "no_key" / "tasks_state.json"
        orch.subtitle_service = SubtitleService()
        orch._ai_subtitle_service = AISubtitleService(subtitle_service=orch.subtitle_service)
        orch._subtitle_radar = SubtitleRadarManager(data_file=tmp_path / "no_key" / "sub_radar.json")
        orch._audio_radar = MagicMock()
        orch.organizer = MediaOrganizer()
        orch.organizer.last_has_foreign_sub = True
        task_a = {"media_item": item.model_dump(), "release": rel.model_dump()}
        dest_dir_a = s_no_key.PLEX_MOVIES_DIR / "Teszt Film (2026)"
        dest_dir_a.mkdir(parents=True)
        en_p = dest_dir_a / "Teszt Film (2026) [1080p WEB-DL].en.srt"
        en_p.write_text("1\n00:00:01,000 --> 00:00:02,000\nWhere are we going?\n", encoding="utf-8")

        q_id = orch._post_organize_subtitles_and_radars(
            task_id="t_no_key",
            task=task_a,
            media_item=item,
            release=rel,
            target_dir=dest_dir_a,
            organized_files=[dest_dir_a / "Teszt Film (2026) [1080p WEB-DL].mkv", en_p],
        )
        assert q_id is None
        assert task_a["foreign_subtitle_detected"] is True
        assert task_a["ai_subtitle_status"] == "needs_api_key"
        assert "api kulcs" in task_a["ai_subtitle_note"].lower()

    # B) Érvényes kulccsal -> queued -> háttérben lefut -> completed + get_active_or_recent_jobs visszaadja
    s_ok = _make_dummy_settings(tmp_path / "with_key", ai_dir, AI_SUBTITLER_PROVIDER="google", AI_SUBTITLER_API_KEY="AIzaDummyKey1234567890abcdefghijklm")
    with patch("src.services.ai_subtitle_service.get_settings", return_value=s_ok), \
         patch("src.core.orchestrator.get_settings", return_value=s_ok), \
         patch("src.core.organizer.get_settings", return_value=s_ok):
        orch2 = Orchestrator.__new__(Orchestrator)
        orch2.settings = s_ok
        orch2.STATE_FILE = tmp_path / "with_key" / "tasks_state.json"
        orch2.subtitle_service = SubtitleService()
        orch2._ai_subtitle_service = AISubtitleService(subtitle_service=orch2.subtitle_service)
        orch2._subtitle_radar = SubtitleRadarManager(data_file=tmp_path / "with_key" / "sub_radar.json")
        orch2._audio_radar = MagicMock()
        orch2.media_server = MagicMock()
        orch2.torrent_service = MagicMock()
        orch2._process_lock = __import__("threading").RLock()
        orch2.organizer = MediaOrganizer()
        orch2.organizer.last_has_foreign_sub = True

        dest_dir_b = s_ok.PLEX_MOVIES_DIR / "Teszt Film (2026)"
        dest_dir_b.mkdir(parents=True)
        vid_b = dest_dir_b / "Teszt Film (2026) [1080p WEB-DL].mkv"
        vid_b.write_bytes(b"0" * 2048)
        en_b = dest_dir_b / "Teszt Film (2026) [1080p WEB-DL].en.srt"
        en_b.write_text(
            "1\n00:00:01,000 --> 00:00:02,000\nWhere are we going tonight?\n\n"
            "2\n00:00:03,000 --> 00:00:04,500\nWe should find the ship before sunrise.\n",
            encoding="utf-8",
        )

        task_b = {
            "task_id": "t_ok",
            "torrent_hash": "t_ok",
            "media_item": item.model_dump(),
            "release": rel.model_dump(),
            "destination_folder": str(dest_dir_b),
            "destination_files": [vid_b.name, en_b.name],
        }
        orch2._tasks = {"t_ok": task_b}
        orch2._save_state()

        q_id_b = orch2._post_organize_subtitles_and_radars(
            task_id="t_ok",
            task=task_b,
            media_item=item,
            release=rel,
            target_dir=dest_dir_b,
            organized_files=[vid_b, en_b],
        )
        orch2._save_state()
        assert q_id_b == "t_ok"
        assert task_b["ai_subtitle_status"] == "queued"

        with patch.object(orch2.ai_subtitle_service, "_probe_subtitle_streams", return_value=[]), \
             patch.object(
                 orch2.ai_subtitle_service,
                 "_call_llm",
                 return_value="[1] Hová megyünk ma este?\n[2] Meg kell találnunk a hajót napkelte előtt.",
             ):
            bg_res = orch2.generate_ai_subtitle_for_task("t_ok", async_background=True)
            assert bg_res["queued"] is True
            for _ in range(40):
                j = orch2.ai_subtitle_service.get_job_status("t_ok")
                if j and j.get("status") in {"completed", "failed"}:
                    break
                time.sleep(0.05)

        recent = orch2.ai_subtitle_service.get_active_or_recent_jobs(recent_seconds=20.0)
        assert any(j.get("job_key") == "t_ok" and j.get("status") == "completed" for j in recent)
        assert (dest_dir_b / "Teszt Film (2026) [1080p WEB-DL].hu.srt").is_file()
        assert orch2._tasks["t_ok"]["ai_subtitle_status"] == "completed"
