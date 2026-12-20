"""--stop-chrome: the droplet's nightly closes the bot Chrome after every attempt."""

from unittest.mock import patch

from soundcloud_dl import chrome_bringup, main


def test_stop_chrome_flag_stops_the_bot_chrome(monkeypatch):
    monkeypatch.setattr("sys.argv", ["soundcloud-dl", "--stop-chrome"])
    with (
        patch.object(chrome_bringup, "stop_bot_chrome") as mock_stop,
        patch.object(main, "main_async") as mock_run,
    ):
        main.main()
    mock_stop.assert_called_once_with(main.CHROME_PROFILE_DIR, 9222)
    mock_run.assert_not_called()
