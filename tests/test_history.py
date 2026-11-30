import json

from core.history import RenameHistory


def test_history_v2_persists_cursor(tmp_path):
    path = tmp_path / "history.json"
    h = RenameHistory(str(path))
    h.add_operation("/a.mkv", "/A.mkv", {"type": "movie"}, operation="move")
    h.add_operation("/b.mkv", "/B.mkv", {"type": "movie"}, operation="copy")
    assert h.current_index == 1

    op = h.undo()
    assert op["original_path"] == "/b.mkv"
    assert op["operation"] == "copy"

    h2 = RenameHistory(str(path))
    assert h2.current_index == 0
    assert h2.can_redo()

    h2.set_current_index(1)
    assert h2.can_undo() and not h2.can_redo()


def test_history_migrates_legacy_list(tmp_path):
    path = tmp_path / "history.json"
    path.write_text(json.dumps([
        {"timestamp": "t1", "original_path": "/a", "new_path": "/A", "match_info": {}}
    ]))
    h = RenameHistory(str(path))
    assert h.current_index == 0
    assert h.history[0]["operation"] == "move"


def test_history_file_is_owner_only(tmp_path):
    path = tmp_path / "history.json"
    path.write_text("[]")
    path.chmod(0o644)
    RenameHistory(str(path)).add_operation("/a", "/A")
    assert path.stat().st_mode & 0o777 == 0o600
