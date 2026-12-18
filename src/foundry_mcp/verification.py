"""Compare authored fields while accepting equivalent HTML entity serialization."""

from html.parser import HTMLParser
from typing import Any

from foundry_mcp.canvas import verify_canvas_fields


class _HTML(HTMLParser):
    def __init__(self, value: str):
        super().__init__(convert_charrefs=True)
        self.events: list[Any] = []
        self.feed(value)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.events.append(("start", tag, sorted(attrs)))

    def handle_endtag(self, tag):
        self.events.append(("end", tag))

    def handle_data(self, data):
        self.events.append(("text", data))

    def handle_comment(self, data):
        self.events.append(("comment", data))


def _canonical(value: Any, path: str = "") -> Any:
    if isinstance(value, dict):
        return {k: _canonical(v, f"{path}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical(v, path) for v in value]
    if isinstance(value, str) and path.endswith(
        (".description.value", ".biography.value", ".description")
    ):
        return _HTML(value).events
    return value


def verify_authored_fields(expected: Any, actual: Any) -> list[str]:
    return verify_canvas_fields(_canonical(expected), _canonical(actual))
