import json
from unittest.mock import Mock

from harness.dashboard.app import render_app
from scripts.retain_images import retain_images


def test_retain_only_referenced_image(tmp_path, monkeypatch):
    image = "sha256:" + "1" * 64
    directory = tmp_path / "recorded"
    directory.mkdir()
    (directory / "manifest.json").write_text(json.dumps({"metadata": {"images": {"react": image}}}))
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return Mock(returncode=0, stdout=image if argv[-1] == "eval-harness-react:base" else "")

    monkeypatch.setattr("scripts.retain_images.subprocess.run", run)
    retain_images(tmp_path)
    assert [c for c in calls if c[2] == "tag"] == [
        ["docker", "image", "tag", image, "eval-harness-react:saved-" + "1" * 64]
    ]


def test_offline_dashboard_embeds_safe_data(tmp_path):
    bundle = tmp_path / "bundle.json"
    bundle.write_text(json.dumps({"synthetic": True, "examples": ["</script><script>unsafe()"]}))
    html = render_app(bundle, tmp_path / "out.html").read_text()
    assert "__BUNDLE__" not in html
    assert "</script><script>unsafe()" not in html
    assert "coding/atomic_export" in html and "unsafe()" in html
    assert "Call limit · correct files" not in html
    assert "No output · unchanged files" not in html
    assert "All eight ReAct trials stopped at the call limit" not in html
    assert "formatVerdict(r)" in html
    assert '"correct": true' in html and '"empty": true' in html
