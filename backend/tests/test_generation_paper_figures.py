from hashlib import sha256

import pytest

from noodlekb import generation_paper_figures as figures
from noodlekb.generation_portable import export_portable


def test_paper_figure_export_preserves_panel_page_without_extra_model(monkeypatch, tmp_path):
    pdf = b"pinned-bytes"
    monkeypatch.setattr(figures, "inventory_pdf", lambda _: ([
        {"id": "figure:5", "page": 5}, {"id": "table:1", "page": 5},
        {"id": "figure:6", "page": 6}], 6, []))
    seen = []

    def render(source, page):
        assert source == pdf
        seen.append(page)
        return ("original-page-" + str(page)).encode()

    monkeypatch.setattr(figures, "render_page_png", render)
    folder = tmp_path / "paper"
    path = export_portable("# Note\n", folder, paper_pdf=pdf, paper_sha256=sha256(pdf).hexdigest())
    assert seen == [5, 6]
    assert path.read_text("utf8").count("](assets/") == 2
    assert "data:image/" not in path.read_text("utf8")
    assert (folder / "Paper-Figure-Coverage.json").read_text("utf8").count('"original_page"') == 3
    with pytest.raises(ValueError, match="source revision"):
        export_portable("# Note", tmp_path / "wrong", paper_pdf=pdf, paper_sha256="different")
    assert not (tmp_path / "wrong").exists()
