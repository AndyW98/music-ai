"""The web setup step: what it installs, what it skips and where it saves paths."""

import json

import pytest

from scoreflow import setup


def test_installer_prefers_uv(monkeypatch, tmp_path):
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/bin/uv" if name == "uv" else None)
    assert setup.installer("py") == ["/bin/uv", "pip", "install", "--python", "py"]


def test_installer_falls_back_to_pip(monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    assert setup.installer("py") == ["py", "-m", "pip", "install"]


def test_torch_index_follows_the_gpu(monkeypatch):
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    assert "cu" in setup.torch_index()
    monkeypatch.setattr(setup.shutil, "which", lambda name: None)
    assert setup.torch_index().endswith("/cpu")


def test_download_skips_a_file_that_exists(tmp_path, monkeypatch):
    target = tmp_path / "a.bin"
    target.write_bytes(b"x")

    def fail(*args):
        raise AssertionError("should not download")

    monkeypatch.setattr(setup.urllib.request, "urlopen", fail)
    setup.download("http://example.invalid/a.bin", target)
    assert target.read_bytes() == b"x"


def test_download_writes_the_file(tmp_path, monkeypatch):
    class Response:
        def __init__(self): self.sent = False
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self, n=-1):
            if self.sent:
                return b""
            self.sent = True
            return b"data"

    monkeypatch.setattr(setup.urllib.request, "urlopen", lambda url: Response())
    target = tmp_path / "sub" / "a.bin"
    setup.download("http://example.invalid/a.bin", target)
    assert target.read_bytes() == b"data"
    assert not target.with_name("a.bin.part").exists()


def test_remember_keeps_other_settings(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(setup, "SETTINGS", settings)
    monkeypatch.setattr(setup, "MODELS", tmp_path / "models")
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"musescore": "ms"}), encoding="utf-8")
    setup.remember("worker-py")
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data == {"musescore": "ms", "models_dir": str(tmp_path / "models"),
                    "worker": "worker-py"}


def test_main_skips_what_is_installed(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(setup, "install_core", lambda: calls.append("core"))
    monkeypatch.setattr(setup, "install_engines", lambda: calls.append("engines"))
    monkeypatch.setattr(setup, "dettato_weights", lambda: calls.append("weights"))
    monkeypatch.setattr(setup, "rubato", lambda: calls.append("rubato") or "w")
    monkeypatch.setattr(setup, "remember", lambda worker=None: calls.append(("remember", worker)))
    assert setup.main([]) == 0
    assert calls == ["core", "engines", "weights", "rubato", ("remember", "w")]
    calls.clear()
    assert setup.main(["--without-rubato"]) == 0
    assert ("remember", None) in calls and "rubato" not in calls
