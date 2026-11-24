import pytest

from remote_mng.terminal_text import normalize_terminal_text


@pytest.mark.parametrize("decoration", ["\x1b[32m", "\x1b[38:2::10:20:30m", "\x9b1;32m"])
def test_searchable_terminal_text_removes_color_without_changing_printed_characters(decoration):
    source = f"结果 RESULT {decoration}PASS\x1b[0m\r\n"
    assert normalize_terminal_text(source) == "结果 RESULT PASS\r\n"


@pytest.mark.parametrize("control", ["\x1b[2J", "\x1b[1D", "\x1b[?1049h", "\x1b[32", "\r", "\b", "\n"])
def test_searchable_terminal_text_preserves_other_controls_and_incomplete_color(control):
    assert normalize_terminal_text(f"AB{control}CD") == f"AB{control}CD"
