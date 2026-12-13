"""Unit tests for ClipMaster Studio v3 (run: python -m pytest tests/ -v
or standalone: python tests/test_unit.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fastapi import HTTPException  # noqa: E402
from app.main import (bengali_youtube_error, build_vf, canvas_size,  # noqa: E402
                      needs_reencode, sanitize_title, split_count,
                      validate_settings, youtube_video_id)


def test_split_boundaries():
    assert split_count(3600, 600) == 6      # 60-min input, 10-min parts = 6
    assert split_count(5100, 600) == 9      # 85-min input = 9 parts
    assert split_count(600, 600) == 1
    assert split_count(601, 600) == 2
    assert split_count(0, 600) == 0
    assert split_count(35, 15) == 3


def test_filename_safety():
    assert sanitize_title("../../etc/passwd.mp4") == "passwd"
    assert sanitize_title("my video: part?.mp4") == "my video part"
    assert "/" not in sanitize_title("a/b/c.mp4")
    assert "\\" not in sanitize_title("a\\b.mp4")
    assert sanitize_title("") == "video"
    assert sanitize_title("   .mp4") == "video"
    # Bengali title kept verbatim (only illegal chars removed)
    assert sanitize_title("আমার ভিডিও | পর্ব ১") == "আমার ভিডিও পর্ব ১"


def test_invalid_settings_rejected():
    for kwargs in (
        dict(minutes=0), dict(minutes=11), dict(minutes=999),
        dict(brightness=5), dict(brightness=-5),
        dict(contrast=0.1), dict(saturation=9),
        dict(filter_name="bogus"), dict(formats="diagonal"),
    ):
        base = dict(minutes=10, brightness=0, contrast=1, saturation=1,
                    filter_name="none", formats="both")
        base.update(kwargs)
        try:
            validate_settings(**base)
            raise AssertionError(f"should have rejected {kwargs}")
        except HTTPException as e:
            assert e.status_code == 400


def test_valid_settings_accepted():
    s = validate_settings(10, 0, 1, 1, "warm", "both")
    assert s["minutes"] == 10.0 and s["formats"] == ["horizontal", "vertical"]
    s = validate_settings(0.25, -1, 2, 0, "mono", "vertical")
    assert s["minutes"] == 0.25 and s["formats"] == ["vertical"]


def test_no_upscale_canvas():
    assert canvas_size("horizontal", 1280, 720) == (1280, 720)   # 720p stays 720p
    assert canvas_size("horizontal", 1920, 1080) == (1920, 1080)
    assert canvas_size("horizontal", 3840, 2160) == (1920, 1080)  # capped
    assert canvas_size("vertical", 1280, 720) == (404, 720)
    assert canvas_size("vertical", 1080, 1920) == (1080, 1920)


def test_filter_chains():
    h = build_vf("horizontal", 1280, 720, True, False, 0.1, 1.1, 1.2, "warm")
    assert "hflip" in h and "scale=1280:720" in h and "pad=1280:720" in h
    assert "colorbalance" in h
    v = build_vf("vertical", 1280, 720, False, True, 0, 1, 1, "mono")
    assert "vflip" in v and "crop=404:720" in v and "hue=s=0" in v
    for name in ("none", "warm", "cool", "vivid", "mono", "vintage"):
        build_vf("horizontal", 1280, 720, False, False, 0, 1, 1, name)


def test_stream_copy_decision():
    plain = dict(hflip=False, vflip=False, brightness=0, contrast=1,
                 saturation=1, filter="none")
    info = dict(width=1280, height=720, codec="h264",
                has_audio=True, audio_codec="aac")
    assert needs_reencode(plain, "horizontal", info) is False   # copy path
    assert needs_reencode(plain, "vertical", info) is True      # crop needed
    assert needs_reencode({**plain, "hflip": True}, "horizontal", info) is True
    assert needs_reencode({**plain, "filter": "warm"}, "horizontal", info) is True
    assert needs_reencode(plain, "horizontal",
                          {**info, "codec": "vp9"}) is True


def test_youtube_url_and_errors():
    assert youtube_video_id("https://www.youtube.com/watch?v=hmNq8i0aoUA&t=12s") == "hmNq8i0aoUA"
    assert youtube_video_id("https://youtu.be/hmNq8i0aoUA") == "hmNq8i0aoUA"
    assert youtube_video_id("https://www.youtube.com/shorts/abc123XYZ_-") == "abc123XYZ_-"
    assert youtube_video_id("https://example.com/watch?v=hmNq8i0aoUA") is None
    assert "Private" in bengali_youtube_error("ERROR: Private video")
    assert "বয়স" in bengali_youtube_error("Sign in to confirm your age")
    assert "বট" in bengali_youtube_error("Sign in to confirm you're not a bot")


if __name__ == "__main__":
    test_split_boundaries(); test_filename_safety()
    test_invalid_settings_rejected(); test_valid_settings_accepted()
    test_no_upscale_canvas(); test_filter_chains()
    test_stream_copy_decision(); test_youtube_url_and_errors()
    print("ALL UNIT TESTS PASSED")
