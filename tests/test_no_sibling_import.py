from pathlib import Path


def test_no_sibling_import():
    src = Path(__file__).parents[1] / "src"
    for f in src.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert "acki_knowledge" not in text and "knowledge_graph" not in text, f
