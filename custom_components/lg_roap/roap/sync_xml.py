"""Reading the view XML (SYNC_STATUS_INFO) and joining responses that arrive in parts."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from .protocol import DemandResponse

MAX_TOTAL = 65536
MAX_VALUE_LEN = 255  # values and names of the device are cut off to protect the state machine

_TYPE = re.compile(r"<type>([^<]*)</type>")
_TAG = re.compile(r"<([A-Za-z][A-Za-z0-9]*)>([^<]*)</\1>")
_NAME = re.compile(r"<name>([^<]*)</name>")


def _strip_comments(text: str) -> str:
    """Remove comments in linear time; an unclosed comment drops the rest of the text."""
    parts: list[str] = []
    pos = 0
    while True:
        start = text.find("<!--", pos)
        if start < 0:
            parts.append(text[pos:])
            break
        parts.append(text[pos:start])
        end = text.find("-->", start + 4)
        if end < 0:
            break
        pos = end + 3
    return "".join(parts)


def _block(text: str, tag: str) -> str | None:
    """Content of the first <tag>...</tag> block; without a closing tag there is no block."""
    open_tag = f"<{tag}>"
    start = text.find(open_tag)
    if start < 0:
        return None
    start += len(open_tag)
    end = text.find(f"</{tag}>", start)
    if end < 0:
        return None
    return text[start:end]


def _blocks(text: str, tag: str) -> list[str]:
    """All <tag>...</tag> blocks in order; stops at a missing closing tag."""
    open_tag, close_tag = f"<{tag}>", f"</{tag}>"
    result: list[str] = []
    pos = 0
    while True:
        start = text.find(open_tag, pos)
        if start < 0:
            break
        start += len(open_tag)
        end = text.find(close_tag, start)
        if end < 0:
            break
        result.append(text[start:end])
        pos = end + len(close_tag)
    return result


@dataclass(frozen=True)
class SyncInfo:
    """View of the device: type (home, radio, ...), values that are not empty, names of the items."""

    view: str
    values: dict[str, str] = field(default_factory=dict)
    items: tuple[str, ...] = ()


def parse_sync_status(xml: str) -> SyncInfo:
    """Read only the known tags (str.find and simple patterns: no XML parser, no DTD entities)."""
    text = _strip_comments(xml)
    type_match = _TYPE.search(text)
    view = html.unescape(type_match.group(1)).strip() if type_match else ""
    values: dict[str, str] = {}
    basic = _block(text, "basicInformation")
    if basic is not None:
        for tag, raw in _TAG.findall(basic):
            value = html.unescape(raw).strip()
            if value:
                values[tag] = value[:MAX_VALUE_LEN]
    items: list[str] = []
    item_list = _block(text, "itemList")
    if item_list is not None:
        for item in _blocks(item_list, "item"):
            name = _NAME.search(item)
            if name:
                items.append(html.unescape(name.group(1)).strip()[:MAX_VALUE_LEN])
    return SyncInfo(view=view, values=values, items=tuple(items))


@dataclass
class _Pending:
    started: float
    total: int
    chunks: list[bytes] = field(default_factory=list)
    next_part: int = 1


class ChunkAssembler:
    """Joins response data by part number and total length; drops incomplete data after a timeout."""

    def __init__(
        self,
        timeout: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        max_total: int = MAX_TOTAL,
    ) -> None:
        self._timeout = timeout
        self._clock = clock
        self._max_total = max_total
        self._pending: dict[int, _Pending] = {}

    def add(self, resp: DemandResponse) -> bytes | None:
        """Add a part; returns the data once it is complete, None until then."""
        key = resp.demand_type
        if resp.total_length <= 0 or resp.total_length > self._max_total:
            self._pending.pop(key, None)
            return None
        now = self._clock()
        if resp.part == 1:
            entry = _Pending(started=now, total=resp.total_length)
            self._pending[key] = entry
        else:
            entry = self._pending.get(key)
            if (
                entry is None
                or now - entry.started > self._timeout
                or entry.total != resp.total_length
                or resp.part != entry.next_part
            ):
                self._pending.pop(key, None)
                return None
        entry.chunks.append(resp.data)
        entry.next_part += 1
        if sum(len(chunk) for chunk in entry.chunks) >= entry.total:
            del self._pending[key]
            return b"".join(entry.chunks)[: entry.total]
        return None
