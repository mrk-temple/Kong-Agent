from examples import local_preview_freeze


def test_fingerprint_matches_git_text_normalization(tmp_path, monkeypatch):
    monkeypatch.setattr(local_preview_freeze, "ROOT", tmp_path)
    source = tmp_path / "src/kong/example.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"first = 1\nsecond = 2\n")
    with_lf = local_preview_freeze.source_manifest()

    source.write_bytes(b"first = 1\r\nsecond = 2\r\n")
    assert local_preview_freeze.source_manifest() == with_lf

    source.write_bytes(b"first = 1\r\nsecond = 3\r\n")
    assert local_preview_freeze.source_manifest()["fingerprint_sha256"] != with_lf["fingerprint_sha256"]
