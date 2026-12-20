import subprocess

import pytest

from export_manifest import prepare
from sync_ipod import load_manifest, read_audio_sample_rate


def test_local_export(tmp_path):
    source = tmp_path / "audio"
    source.mkdir()
    output = tmp_path / "result"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                    "sine=duration=1:sample_rate=48000", "-metadata", "track=3/4",
                    str(source / "tone.flac")], check=True)
    prepare(source, output)
    track, = load_manifest(output / "manifest.json")["tracks"]
    assert track["track_nr"] == 3
    assert read_audio_sample_rate(str(output / "cache" / track["cache_rel"])) == 44100
    with pytest.raises(FileExistsError):
        prepare(source, output)
