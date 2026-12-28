"""A tiny, tolerant HTML tree built on the standard library.

CUPWeb serves hand-written, sometimes sloppy HTML (unclosed ``td``, comments inside tables).
The parsers need to find tables, rows, inputs and attributes, nothing more, so a 100-line tree
is enough and keeps the dependency list at two packages.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from html.parser import HTMLParser

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
# A start tag closes these still-open tags (a new <tr> ends the previous <td> and <tr>).
IMPLIED_END = {
    "tr": {"tr", "td", "th"},
    "td": {"td", "th"},
    "th": {"td", "th"},
    "li": {"li"},
    "option": {"option"},
    "p": {"p"},
}
SKIP_TEXT = {"script", "style"}
_SPACE_RE = re.compile(r"\s+")


def squash(text: str) -> str:
    """Collapse whitespace (including non-breaking spaces) into single spaces."""
    return _SPACE_RE.sub(" ", text.replace("\xa0", " ")).strip()


class Node:
    """An element, or the synthetic root of a document."""

    def __init__(self, tag: str, attrs: dict[str, str], parent: Node | None = None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children: list[Node | str] = []

    def get(self, attr: str, default: str = "") -> str:
        return self.attrs.get(attr, default)

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())

    def text(self) -> str:
        """All the text below this node, whitespace squashed."""
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag == "br":
                parts.append(" ")
            else:
                parts.append(child.text())
        return squash(" ".join(parts) if self.tag in {"tr"} else "".join(parts))

    def iter(self) -> Iterator[Node]:
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.iter()

    def find_all(
        self,
        tag: str | None = None,
        *,
        class_: str | None = None,
        id_: str | None = None,
        **attrs: str,
    ) -> list[Node]:
        found = []
        for node in self.iter():
            if tag and node.tag != tag:
                continue
            if class_ and class_ not in node.classes:
                continue
            if id_ and node.get("id") != id_:
                continue
            if any(node.get(k.rstrip("_").replace("__", "-")) != v for k, v in attrs.items()):
                continue
            found.append(node)
        return found

    def find(self, tag: str | None = None, **kwargs: str) -> Node | None:
        found = self.find_all(tag, **kwargs)
        return found[0] if found else None

    def ancestor(self, tag: str) -> Node | None:
        node = self.parent
        while node is not None:
            if node.tag == tag:
                return node
            node = node.parent
        return None


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        closes = IMPLIED_END.get(tag)
        if closes:
            # Close open siblings, but never climb out of a table, list or select.
            while len(self.stack) > 1 and self.stack[-1].tag in closes:
                self.stack.pop()
        node = Node(tag, {k: v or "" for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {k: v or "" for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if self.stack[-1].tag not in SKIP_TEXT:
            self.stack[-1].children.append(data)


def parse(html: str) -> Node:
    builder = _Builder()
    builder.feed(html)
    builder.close()
    return builder.root


def visible_text(html: str) -> str:
    """Plain text of a whole page (scripts and styles removed)."""
    return parse(html).text()
