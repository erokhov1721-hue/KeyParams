from app import pair_notes


def test_save_read_and_clear(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()

    pair_notes.save(root, "А", "Б", "roof", "calc", "  Текст\r\nвторая строка ", "erokhov")
    pair_notes.save(root, "А", "Б", "roof", "lbm", "Про материалы", "erokhov")

    assert pair_notes.for_pair(root, "А", "Б") == {
        "roof": {"calc": "Текст\nвторая строка", "lbm": "Про материалы"},
    }
    assert pair_notes.for_pair(root, "Б", "А") == {}
    assert pair_notes.notes_path(root).parent == tmp_path   # рядом с папкой проектов

    pair_notes.save(root, "А", "Б", "roof", "calc", "", "erokhov")
    pair_notes.save(root, "А", "Б", "roof", "lbm", "   ", "erokhov")
    assert pair_notes.for_pair(root, "А", "Б") == {}


def test_only_editors_can_edit():
    assert pair_notes.can_edit("Erokhov")
    assert not pair_notes.can_edit("someone")
    assert not pair_notes.can_edit(None)
