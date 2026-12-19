import wave
from pathlib import Path

import numpy as np
import pytest

from rekordbox_smart_playlists.tagging.embed import make_essentia_embedder

essentia = pytest.importorskip("essentia")
MODEL_DIR = Path(__file__).resolve().parents[2] / "logs" / "rekordbox" / "tagging" / "models"


@pytest.mark.skipif(not MODEL_DIR.is_dir(), reason="tagging models not downloaded")
def test_embedding_a_track_logs_no_per_frame_warnings_and_leaves_warnings_on(tmp_path, capfd):
    rate = 16000
    tone = 0.3 * np.sin(2 * np.pi * 440 * np.arange(rate * 10) / rate)
    path = tmp_path / "tone.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes((tone * 32767).astype("<i2").tobytes())
    embed, _ = make_essentia_embedder(MODEL_DIR)
    capfd.readouterr()

    effnet, genre, _ = embed(str(path))

    captured = capfd.readouterr()
    assert "No network created" not in captured.out + captured.err
    assert essentia.log.warningActive
    assert effnet.shape == (1280,)
    assert genre.shape == (400,)
