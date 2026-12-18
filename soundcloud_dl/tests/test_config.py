"""Tests for config.py values and helpers."""

import importlib
import os

import pytest

# Env vars config.py reads — cleared before every test so the user's repo-root
# .env (loaded at import time via dotenv) doesn't leak in.
_CONFIG_ENV_VARS = (
    "TUNEWRANGLER_SC_LAYLO_EMAIL",
    "TUNEWRANGLER_SC_PLAYLIST_URL",
    "SOUNDCLOUD_CLIENT_ID",
    "SOUNDCLOUD_CLIENT_SECRET",
    "TUNEWRANGLER_SC_EMAIL",
    "TUNEWRANGLER_SC_NAME",
    "TUNEWRANGLER_SC_COMMENT",
    "TUNEWRANGLER_SC_PHONE",
    "TUNEWRANGLER_SC_GMAIL_CLIENT_ID",
    "TUNEWRANGLER_SC_GMAIL_CLIENT_SECRET",
    "TUNEWRANGLER_SC_HEADED",
    "TUNEWRANGLER_SC_CHROME_PATH",
    "TUNEWRANGLER_SC_CHROME_DEBUG_PORT",
    "TUNEWRANGLER_SC_CHROME_PROFILE_DIR",
    "TUNEWRANGLER_SC_PROXY",
    "TUNEWRANGLER_SC_PROXY_USER",
    "TUNEWRANGLER_SC_PROXY_PASSWORD",
    "TUNEWRANGLER_SC_DOWNLOAD_DIR",
    "TUNEWRANGLER_SC_DELAY_SECONDS",
    "TUNEWRANGLER_SC_ACTION_DELAY_MIN_MS",
    "TUNEWRANGLER_SC_ACTION_DELAY_MAX_MS",
    "TUNEWRANGLER_SC_TYPE_DELAY_MS",
    "TUNEWRANGLER_SC_SCROLL_BEFORE_CLICK",
    "TUNEWRANGLER_SC_PAGE_LOAD_WAIT",
    "TUNEWRANGLER_SC_RESUME",
    "TUNEWRANGLER_SC_PLAYLIST_CACHE",
)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Strip TUNEWRANGLER_SC_* / SOUNDCLOUD_* and stub load_dotenv before each test.

    config.py calls `load_dotenv(...)` at module-load time, and `importlib.reload`
    re-runs that, repopulating os.environ from the user's repo-root .env. Stub it
    out so reloads see only what tests explicitly put in the environment.
    """
    for var in _CONFIG_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    # Patch the source — `from dotenv import load_dotenv` during importlib.reload
    # re-binds the name, undoing a patch on soundcloud_dl.config.load_dotenv.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **kw: None)


def _reload_config(**env_overrides):
    """Reload config module with patched env vars."""
    for k, v in env_overrides.items():
        os.environ[k] = v
    import soundcloud_dl.config as cfg

    importlib.reload(cfg)
    return cfg


def test_action_delay_defaults():
    cfg = _reload_config()
    assert cfg.ACTION_DELAY_MIN_MS == 300
    assert cfg.ACTION_DELAY_MAX_MS == 900


def test_action_delay_from_env():
    cfg = _reload_config(
        TUNEWRANGLER_SC_ACTION_DELAY_MIN_MS="100",
        TUNEWRANGLER_SC_ACTION_DELAY_MAX_MS="500",
    )
    assert cfg.ACTION_DELAY_MIN_MS == 100
    assert cfg.ACTION_DELAY_MAX_MS == 500


def test_type_delay_default():
    cfg = _reload_config()
    assert cfg.TYPE_DELAY_MS == 80


def test_download_name_default():
    cfg = _reload_config()
    assert cfg.DOWNLOAD_NAME == "Tom"


def test_validate_phase2_passes_without_an_llm():
    """No LLM dependency in phase 2 — the browser and profile are enough."""
    cfg = _reload_config(TUNEWRANGLER_SC_EMAIL="you@example.com")
    cfg.validate_phase2_config()


def test_the_email_has_no_default():
    """A hardcoded address put a real person's email in the repo, and into every gate."""
    assert _reload_config().DOWNLOAD_EMAIL == ""


@pytest.mark.parametrize("missing", ["", "   "])
@pytest.mark.parametrize("validate", ["validate_phase2_config", "validate_jev_config"])
def test_every_gate_path_refuses_to_start_without_an_email(validate, missing):
    """Checked up front. A missing address is otherwise found with a third party's form
    already half-filled."""
    cfg = _reload_config(TUNEWRANGLER_SC_EMAIL=missing, TYPESAFE_API_KEY="k")
    with pytest.raises(RuntimeError, match="TUNEWRANGLER_SC_EMAIL"):
        getattr(cfg, validate)()


def test_chrome_path_default_macos():
    cfg = _reload_config()
    assert "/Applications/Google Chrome.app" in cfg.CHROME_PATH


def test_chrome_path_from_env():
    cfg = _reload_config(TUNEWRANGLER_SC_CHROME_PATH="/custom/chrome")
    assert cfg.CHROME_PATH == "/custom/chrome"


def test_chrome_debug_port_default():
    cfg = _reload_config()
    assert cfg.CHROME_DEBUG_PORT == 9222


def test_chrome_debug_port_from_env():
    cfg = _reload_config(TUNEWRANGLER_SC_CHROME_DEBUG_PORT="9333")
    assert cfg.CHROME_DEBUG_PORT == 9333


def test_chrome_profile_dir_default():
    cfg = _reload_config()
    assert str(cfg.CHROME_PROFILE_DIR).endswith("soundcloud_dl_chrome_profile")


def test_chrome_profile_dir_from_env(tmp_path):
    cfg = _reload_config(TUNEWRANGLER_SC_CHROME_PROFILE_DIR=str(tmp_path / "custom"))
    assert (tmp_path / "custom").resolve() == cfg.CHROME_PROFILE_DIR


def test_an_unreachable_download_dir_warns_instead_of_raising(monkeypatch, caplog, tmp_path):
    # An unplugged drive must not abort a run: the fallback save still keeps the file.
    import logging

    cfg = _reload_config()
    monkeypatch.setattr(cfg, "DOWNLOAD_DIR", tmp_path / "gone" / "soundcloud")
    with caplog.at_level(logging.WARNING):
        cfg.warn_if_download_dir_unreachable()
    assert "unreachable" in caplog.text


def test_a_reachable_download_dir_says_nothing(monkeypatch, caplog, tmp_path):
    import logging

    cfg = _reload_config()
    monkeypatch.setattr(cfg, "DOWNLOAD_DIR", tmp_path / "soundcloud")
    with caplog.at_level(logging.WARNING):
        cfg.warn_if_download_dir_unreachable()
    assert caplog.text == ""


def test_phase2_does_not_refuse_to_run_on_an_unplugged_drive(monkeypatch, tmp_path, caplog):
    """An unreachable download dir is an unplugged external far more often than a typo.
    Both save paths already fall back to the log directory, so raising here loses a whole
    run — including gates whose follow, repost and OAuth grant a re-run cannot get back.
    """
    import logging

    from soundcloud_dl import config

    monkeypatch.setattr(config, "DOWNLOAD_DIR", tmp_path / "gone" / "Downloaded")
    monkeypatch.setattr(config, "DOWNLOAD_EMAIL", "a@b.c")
    with caplog.at_level(logging.WARNING):
        config.validate_phase2_config()
    assert any("unreachable" in r.getMessage() for r in caplog.records)


def test_a_reachable_download_dir_warns_about_nothing(monkeypatch, tmp_path, caplog):
    import logging

    from soundcloud_dl import config

    monkeypatch.setattr(config, "DOWNLOAD_DIR", tmp_path / "Downloaded")
    monkeypatch.setattr(config, "DOWNLOAD_EMAIL", "a@b.c")
    with caplog.at_level(logging.WARNING):
        config.validate_phase2_config()
    assert not any("unreachable" in r.getMessage() for r in caplog.records)


_LAYLO_ENV = {
    "TUNEWRANGLER_SC_GMAIL_CLIENT_ID": "id",
    "TUNEWRANGLER_SC_GMAIL_CLIENT_SECRET": "secret",
}
_LAYLO_CONTACTS = {
    "TUNEWRANGLER_SC_PHONE": "5551234567",
    "TUNEWRANGLER_SC_LAYLO_EMAIL": "me@gmail.example",
}


def test_the_phone_has_no_default():
    assert _reload_config().DOWNLOAD_PHONE == ""


@pytest.mark.parametrize("contact", sorted(_LAYLO_CONTACTS))
def test_laylo_is_configured_with_either_contact(contact):
    env = {**_LAYLO_ENV, contact: _LAYLO_CONTACTS[contact]}
    assert _reload_config(**env).laylo_config_problem() is None


@pytest.mark.parametrize("var", sorted(_LAYLO_ENV))
@pytest.mark.parametrize("blank", ["", "   "])
def test_laylo_names_the_blank_var(var, blank):
    cfg = _reload_config(**{**_LAYLO_ENV, **_LAYLO_CONTACTS, var: blank})
    assert var in (cfg.laylo_config_problem() or "")


def test_laylo_needs_a_phone_or_an_email():
    blanks = dict.fromkeys(_LAYLO_CONTACTS, "")
    problem = _reload_config(**{**_LAYLO_ENV, **blanks}).laylo_config_problem() or ""
    assert "TUNEWRANGLER_SC_LAYLO_EMAIL or TUNEWRANGLER_SC_PHONE" in problem


def test_laylo_state_files_live_under_the_log_dir():
    cfg = _reload_config()
    log_dir = cfg.get_log_dir()
    assert cfg.get_gmail_token_file() == log_dir / "gmail_token.json"
    assert cfg.get_laylo_drops_file() == log_dir / "laylo_drops.json"
    assert cfg.get_laylo_tmp_dir() == log_dir / "laylo_tmp"


def test_proxy_unset_is_none():
    assert _reload_config().CHROME_PROXY is None


def test_proxy_host_port_is_kept():
    cfg = _reload_config(TUNEWRANGLER_SC_PROXY="http://p.example:80")
    assert cfg.CHROME_PROXY == "http://p.example:80"


def test_proxy_with_credentials_is_refused():
    # Chrome drops them silently and the run would go out direct.
    with pytest.raises(ValueError, match="no user:pass@"):
        _reload_config(TUNEWRANGLER_SC_PROXY="http://user:pw@p.example:80")


def test_proxy_auth_unset_is_none():
    assert _reload_config(TUNEWRANGLER_SC_PROXY="p.example:80").CHROME_PROXY_AUTH is None


def test_proxy_auth_is_read_as_a_pair():
    cfg = _reload_config(
        TUNEWRANGLER_SC_PROXY="p.example:80",
        TUNEWRANGLER_SC_PROXY_USER="u-{session}",
        TUNEWRANGLER_SC_PROXY_PASSWORD="pw",
    )
    assert cfg.CHROME_PROXY_AUTH == ("u-{session}", "pw")


def test_proxy_user_without_password_is_refused():
    with pytest.raises(ValueError, match="go together"):
        _reload_config(TUNEWRANGLER_SC_PROXY="p.example:80", TUNEWRANGLER_SC_PROXY_USER="u")


def test_proxy_auth_without_a_proxy_is_refused():
    with pytest.raises(ValueError, match="need TUNEWRANGLER_SC_PROXY"):
        _reload_config(TUNEWRANGLER_SC_PROXY_USER="u", TUNEWRANGLER_SC_PROXY_PASSWORD="pw")
