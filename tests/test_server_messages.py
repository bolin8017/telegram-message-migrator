"""The interface translates what the server says by its exact English text."""

import ast
import json
from pathlib import Path

import pytest

from app import error_strategies, message_copy

ROOT = Path(__file__).parent.parent
TABLES = sorted((ROOT / "frontend/src/i18n").glob("serverMessages.*.json"))

# Exceptions whose text reaches the user, as `detail` or as the reason a message was not transferred.
SHOWN = {"HTTPException", "RuntimeError", "UnsupportedMediaError", "FileTooLargeError", "RegistryFullError"}


def _text(node: ast.expr) -> str | None:
    """A string literal as it is; an f-string with its values as {{0}}, {{1}}."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts, values = [], 0
        for part in node.values:
            if isinstance(part, ast.Constant):
                parts.append(part.value)
            else:
                parts.append(f"{{{{{values}}}}}")
                values += 1
        return "".join(parts)
    return None


def _raised_texts() -> set[str]:
    texts = set()
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call) or getattr(node.func, "id", None) not in SHOWN:
                continue
            for arg in [*node.args, *(k.value for k in node.keywords if k.arg == "detail")]:
                if text := _text(arg):
                    texts.add(text)
    return texts


def _all_texts() -> set[str]:
    reasons = {reason for _exc, _strategy, reason in error_strategies._ERROR_MAP}
    labels = {*message_copy._LABELS.values(), "This kind of message"}
    return _raised_texts() | reasons | labels


def test_the_texts_are_found():
    texts = _all_texts()

    assert "Chat not found." in texts
    assert "Account ({{0}}) not logged in" in texts
    assert "{{0}} cannot be copied" in texts


@pytest.mark.parametrize("table", TABLES, ids=lambda path: path.name)
def test_every_server_text_has_a_translation(table):
    translated = json.loads(table.read_text())

    assert sorted(_all_texts() - translated.keys()) == []
