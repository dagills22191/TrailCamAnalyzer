"""The Check tab: see what a sort did as pictures, and put a wrong name right."""
from __future__ import annotations

import gc
import io
import os
import queue
import sys
from collections import Counter, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from tc_fixes import Fixer, Record, check_name
from tc_labels import BLANK, REJECT, REVIEW, SET_ASIDE, tidy

RARE = 5       # a folder this small in one sort is worth a look
UNSURE = 0.60  # so is a name less certain than this
PAGE = 60      # tiles on screen at once
NEAR = 60      # seconds within which the photo before or after may help
ASIDE = set(SET_ASIDE.values())
MOST_ZOOM = 12
SIZES = {"Small": (236, 158), "Medium": (340, 228), "Large": (480, 320), "Extra large": (700, 468)}
KEPT = 250_000_000  # bytes of tile pictures to keep ready
NEEDS = "Needs a look"
_VIDEO = {".mp4", ".avi", ".mov"}


# ---------------------------------------------------------------- what to show

@dataclass
class Tile:
    records: list[Record]
    reason: str

    @property
    def first(self) -> Record:
        return self.records[0]


def needs_a_look(records: list[Record]) -> list[tuple[Record, str]]:
    """Doubtful files and why, the likeliest mistakes first. Files the user has answered are left out."""
    sizes = Counter(r.folder for r in records)
    found = []
    for r in records:
        if r.fixed or r.folder in (BLANK, REJECT):
            continue
        size = sizes[r.folder]
        if r.folder == REVIEW:
            rank, why = 3, "not sure"
        elif r.renamed:
            rank, why = 0, "named to match the photos around it"
        elif size <= RARE:
            rank, why = 1, "only 1 file" if size == 1 else f"only {size} files"
        elif r.score < UNSURE and r.names == r.suggested:
            rank, why = 2, "not very sure"
        else:
            continue
        found.append(((rank, size if rank == 1 else 0, r.folder if rank == 1 else "", r.when, r.source.name), r, why))
    return [(r, why) for _, r, why in sorted(found, key=lambda f: f[0])]


def fold(found: Iterable[tuple[Record, str]]) -> list[Tile]:
    """One tile for the photos of a burst that share their names. Photos renamed by a burst stay single."""
    tiles: list[Tile] = []
    seen: dict[tuple, Tile] = {}
    for r, why in found:
        spot = (r.burst, tuple(r.names), r.fixed) if r.burst is not None and not r.renamed else None
        if spot in seen:
            seen[spot].records.append(r)
            continue
        tile = Tile([r], why)
        tiles.append(tile)
        if spot is not None:
            seen[spot] = tile
    return tiles


def tiles_for(records: list[Record], show: str) -> list[Tile]:
    if show == NEEDS:
        return fold(needs_a_look(records))
    chosen = sorted((r for r in records if r.folder == show), key=lambda r: (r.when, r.source.name))
    return fold((r, "checked by you" if r.fixed else "") for r in chosen)


def nothing_left(records: list[Record]) -> str:
    """Why the list is empty: the user has been through it, or there was nothing doubtful."""
    n = sum(r.fixed for r in records)
    why = f"All done. You have already checked {n:,} of these files, and your answers are saved." if n > 1 else \
        "All done. You have already checked 1 of these files, and your answer is saved." if n else \
        "Nothing needs a look."
    return why + "\nTo see the photos anyway, pick a folder from the Show menu above."


def suggestions(text: str, used: list[str], known: list[str], limit: int = 40) -> list[str]:
    """Names to offer: ones already used first, then better matches first."""
    words = " ".join(text.lower().split())
    first: dict[str, str] = {}
    for n in [*used, *known]:
        first.setdefault(n.lower(), n)
    names = [n for n in first.values() if n not in ASIDE]
    mine = {n.lower() for n in used}
    if not words:
        return [n for n in names if n.lower() in mine][:limit]

    def rank(n: str):
        low = n.lower()
        spaced = f" {low.replace('-', ' ')} "
        near = 0 if f" {words} " in spaced else 1 if low.startswith(words) else 2 if f" {words}" in spaced else 3
        return near == 3, near > 0, low not in mine, near
    hits = [n for n in names if words in n.lower() or words in n.lower().replace("-", " ")]
    return sorted(hits, key=rank)[:limit]


def caption(tile: Tile) -> tuple[str, str]:
    """The two lines under a picture."""
    r = tile.first
    name = " + ".join(r.names[:3])
    if r.score and r.folder not in ASIDE and not r.fixed and not r.by_burst:
        name += f"  {r.score:.0%}"
    notes = []
    if len(tile.records) > 1:
        notes.append(f"{len(tile.records)} photos")
    if r.names != r.suggested and not r.fixed:
        notes.append("now looks like " + " + ".join(r.suggested[:3]))
    elif tile.reason:
        notes.append(tile.reason)
    return name, " · ".join(notes)


def neighbours(records: list[Record], tile: Tile, at: int = 0) -> tuple[Optional[Record], Optional[Record]]:
    """The photos the same camera took just before and just after one on a tile, leaving out the tile's own."""
    me = tile.records[at]
    if me.taken is None:
        return None, None
    mine = {r.key for r in tile.records}

    def place(r: Record):
        return r.taken, r.source.name
    near = [r for r in records if r.taken is not None and r.camera == me.camera and r.key not in mine
            and abs((r.taken - me.taken).total_seconds()) <= NEAR]
    return max((r for r in near if place(r) < place(me)), key=place, default=None), \
        min((r for r in near if place(r) > place(me)), key=place, default=None)


def how_far(other: Record, me: Record) -> str:
    seconds = round((other.taken - me.taken).total_seconds())
    n = abs(seconds)
    return "The same second" if not n else \
        f"{n} second{'s' if n > 1 else ''} {'later' if seconds > 0 else 'before'}"


# ---------------------------------------------------------------- pictures

def crop_area(width: int, height: int, box: Optional[list[float]], shape: float) -> tuple[int, int, int, int]:
    """The part of a picture to show: the animal with room around it, or everything."""
    if box is None:
        return 0, 0, width, height
    x, y, w, h = box[0] * width, box[1] * height, box[2] * width, box[3] * height
    wide = min(max(w * 1.6, h * 1.6 * shape, width * 0.2), width)
    tall = min(wide / shape, height)
    left = min(max(x + w / 2 - wide / 2, 0), width - wide)
    top = min(max(y + h / 2 - tall / 2, 0), height - tall)
    return int(left), int(top), max(int(left + wide), int(left) + 1), max(int(top + tall), int(top) + 1)


class View:
    """Which part of a photo a window shows. Places in the photo run from 0 to 1."""

    def __init__(self, centre: tuple[float, float] = (0.5, 0.5)):
        self.zoom, self.centre = 1.0, centre

    def layout(self, photo: tuple[int, int], room: tuple[int, int]):
        """The part shown (left, top, right, bottom), and where it is drawn (x, y, width, height)."""
        fit = min(room[0] / photo[0], room[1] / photo[1]) * self.zoom
        part, drawn = [], []
        for size, space, middle in zip(photo, room, self.centre):
            full = size * fit
            shown = min(full, space)
            share = shown / full
            start = min(max(middle - share / 2, 0.0), 1.0 - share)
            part.append((start, start + share))
            drawn.append((round((space - shown) / 2), max(1, round(shown))))
        (left, right), (top, bottom) = part
        return (left, top, right, bottom), (drawn[0][0], drawn[1][0], drawn[0][1], drawn[1][1])

    def zoom_by(self, times: float, photo: tuple[int, int], room: tuple[int, int],
                at: Optional[tuple[int, int]] = None) -> None:
        """Zoom, keeping what is under the pointer where it is. Without a pointer, around the centre."""
        zoom = min(max(self.zoom * times, 1.0), MOST_ZOOM)
        if at is not None:
            part, drawn = self.layout(photo, room)
            fit = min(room[0] / photo[0], room[1] / photo[1])
            spot = [min(max(part[i] + (at[i] - drawn[i]) / (photo[i] * fit * self.zoom), 0.0), 1.0) for i in (0, 1)]
            self.centre = tuple(spot[i] + (room[i] / 2 - at[i]) / (photo[i] * fit * zoom) for i in (0, 1))
        self.zoom = zoom
        if at is not None:
            self._settle(photo, room)

    def move(self, by: tuple[int, int], photo: tuple[int, int], room: tuple[int, int]) -> None:
        """Drag the photo by this many pixels."""
        if self.zoom <= 1.0:
            return
        self._settle(photo, room)
        fit = min(room[0] / photo[0], room[1] / photo[1]) * self.zoom
        self.centre = tuple(self.centre[i] - by[i] / (photo[i] * fit) for i in (0, 1))
        self._settle(photo, room)

    def _settle(self, photo, room) -> None:
        left, top, right, bottom = self.layout(photo, room)[0]
        self.centre = (left + right) / 2, (top + bottom) / 2


def load_picture(record: Record, size: Optional[tuple[int, int]], whole: bool = False):
    """A photo, or the video frame where the animal was found, at most size pixels (None for all of them)."""
    from PIL import Image, ImageOps
    path = record.picture
    if path.suffix.lower() in _VIDEO:
        from tc_identify import video_frames
        frames = video_frames(path, [record.at if record.at is not None else 0.1])
        if not frames:
            raise OSError("no picture in this video")
        image = frames[0][1]
    else:
        # From memory, because Windows cannot move a file that is still open.
        with Image.open(io.BytesIO(path.read_bytes())) as opened:
            if size and (whole or record.box is None):
                opened.draft("RGB", size)  # reads a large photo at a fraction of its size
            image = ImageOps.exif_transpose(opened).convert("RGB")
    if size is None:
        return image
    if not whole:
        image = image.crop(crop_area(image.width, image.height, record.box, size[0] / size[1]))
    fit = min(size[0] / image.width, size[1] / image.height)
    if whole:
        fit = min(fit, 1.0)
    return image.resize((max(1, round(image.width * fit)), max(1, round(image.height * fit))))


# ---------------------------------------------------------------- the tab

def trim(cache: OrderedDict, limit: int = KEPT) -> None:
    """Drop the pictures used longest ago until the rest fit."""
    total = sum(i.width * i.height * 3 for i in cache.values())
    while total > limit and len(cache) > 1:
        old = cache.popitem(last=False)[1]
        total -= old.width * old.height * 3


class CheckTab:
    def __init__(self, parent, ctk, theme: dict, fixer: Fixer, on_count: Callable[[int], None],
                 size: str = "Small", on_size: Callable[[str], None] = lambda size: None):
        self.picture_size = SIZES.get(size, SIZES["Small"])
        self._on_size = on_size
        self._ctk, self._theme, self._fixer, self._on_count = ctk, theme, fixer, on_count
        self._parent = parent
        self._records: list[Record] = []
        self._known: list[str] = []
        self._tiles: list[Tile] = []
        self._page = 0
        self._cards: list[_Card] = []
        self._columns = 3
        self._busy = False
        self._building = None
        self._pool = ThreadPoolExecutor(4, thread_name_prefix="pictures")
        self._ready: queue.Queue = queue.Queue()
        self._cache: OrderedDict = OrderedDict()
        self._asked: set = set()
        self._window = None
        self._fixing: Optional[_FixWindow] = None

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=8, pady=(6, 4))
        text = dict(text_color=theme["text"], font=ctk.CTkFont(size=12))
        ctk.CTkLabel(bar, text="Show", **text).pack(side="left", padx=(4, 6))
        self._show = ctk.StringVar(value=NEEDS)
        self._menu = ctk.CTkOptionMenu(
            bar, values=[NEEDS], width=190, height=28, command=self._on_show,
            fg_color=theme["input"], button_color=theme["border"], button_hover_color=theme["close_hi"],
            text_color=theme["text"])
        self._menu.pack(side="left")
        self._count = ctk.CTkLabel(bar, text="", **text)
        self._count.pack(side="left", padx=12)
        self._undo = self.button(bar, "Undo last fix", self._on_undo, width=110)
        self._undo.pack(side="right", padx=(6, 4))
        self._next = self.button(bar, "Next", lambda: self._turn(1), width=54)
        self._next.pack(side="right", padx=2)
        self._back = self.button(bar, "Back", lambda: self._turn(-1), width=54)
        self._back.pack(side="right", padx=2)
        self._sizes = ctk.CTkOptionMenu(
            bar, values=list(SIZES), width=104, height=28, command=self._set_size,
            fg_color=theme["input"], button_color=theme["border"], button_hover_color=theme["close_hi"],
            text_color=theme["text"])
        self._sizes.set(size if size in SIZES else "Small")
        self._sizes.pack(side="right", padx=(0, 8))
        ctk.CTkLabel(bar, text="Size", **text).pack(side="right", padx=(4, 6))

        self._message = ctk.CTkLabel(parent, text="", text_color=theme["warn"], anchor="w", justify="left",
                                     wraplength=720, font=ctk.CTkFont(size=12))
        self._empty = ctk.CTkLabel(parent, text="", text_color=theme["dim"], justify="center",
                                   font=ctk.CTkFont(size=13))
        self._area = ctk.CTkScrollableFrame(parent, fg_color=theme["bg"])  # "transparent" does not re-theme
        self._area.bind("<Configure>", self._on_resize, add="+")
        self.clear()

    def button(self, parent, text, command, main=False, **kw):
        t = self._theme
        colors = dict(fg_color=t["accent"], hover_color=t["accent_hi"], text_color=t["on_accent"],
                      text_color_disabled=t["on_accent"]) if main else \
            dict(fg_color=t["input"], hover_color=t["close_hi"], text_color=t["text"], border_width=1,
                 border_color=t["border"])
        return self._ctk.CTkButton(parent, text=text, command=command, height=28,
                                   font=self._ctk.CTkFont(size=12), **{**colors, **kw})

    # ---- from the app

    def clear(self, text: str = "Sort some photos first, then check the results here.") -> None:
        self.show([], [], text)

    def show(self, records: list[Record], known: list[str], text: str = "") -> None:
        """List a finished sort."""
        self._close_window()
        self._records, self._known = records, known
        self._fixer.set_records(records)
        self._cache.clear()
        self._idle = text
        self._show.set(NEEDS)
        self._say([])
        self.refresh()

    def set_busy(self, busy: bool) -> None:
        """While a sort runs the tab can be looked at, not used."""
        self._busy = busy
        if busy:
            self._close_window()
            gc.collect()  # here, because the sort's thread would stall cleaning up closed windows
        self._say(["A sort is running. You can fix names when it is done."] if busy and self._records else [])
        self._set_buttons()

    # ---- drawing

    def refresh(self, keep_page: bool = False) -> None:
        self._tiles = tiles_for(self._records, self._show.get())
        self._page = min(self._page, max(0, (len(self._tiles) - 1) // PAGE)) if keep_page else 0
        self._draw()

    def _draw(self) -> None:
        self._summarise()
        wanted = self._tiles[self._page * PAGE:(self._page + 1) * PAGE]
        if self._building:
            self._parent.after_cancel(self._building)
            self._building = None
        self._asked.clear()
        for card in self._cards[len(wanted):]:
            card.put(None)
        if not wanted:
            self._area.pack_forget()
            self._empty.configure(text=self._idle or (
                nothing_left(self._records) if self._show.get() == NEEDS else "Nothing here."))
            self._empty.pack(expand=True)
            return
        self._empty.pack_forget()
        self._area.pack(fill="both", expand=True, padx=4, pady=(0, 6))
        self._area._parent_canvas.yview_moveto(0)
        self._fill(wanted, 0)

    def _fill(self, wanted: list[Tile], start: int) -> None:
        """A few tiles at a time, so the window never freezes."""
        self._building = None
        for i in range(start, min(start + 9, len(wanted))):
            if i == len(self._cards):
                self._cards.append(_Card(self))
            self._cards[i].put(wanted[i])
        self._arrange()
        if start + 9 < len(wanted):
            self._building = self._parent.after(1, lambda: self._fill(wanted, start + 9))

    def _arrange(self) -> None:
        shown = [c for c in self._cards if c.tile is not None]
        for i, card in enumerate(shown):
            card.place(i // self._columns, i % self._columns)

    def _on_resize(self, event) -> None:
        columns = self._fitting(event.width)
        if columns != self._columns:
            self._columns = columns
            self._arrange()

    def _fitting(self, width: int) -> int:
        """How many tiles fit side by side in this many pixels."""
        scale = self._ctk.ScalingTracker.get_widget_scaling(self._area) or 1.0
        return max(1, int(width / scale) // (self.picture_size[0] + 18))

    def _set_size(self, name: str) -> None:
        """Show the tiles in another size, with the same photo at the top of the page."""
        if SIZES[name] == self.picture_size:
            return
        shown = [c for c in self._cards if c.tile is not None]
        top = self._area._parent_canvas.yview()[0]
        row = int(top * -(-len(shown) // self._columns) + 0.5)
        first = min(row * self._columns, max(0, len(shown) - 1))
        self.picture_size = SIZES[name]
        self._columns = self._fitting(self._area.winfo_width())
        for card in self._cards:
            card.fit()
        self._draw()
        self._on_size(name)
        if first:
            self._scroll_to(first, len(shown))

    def _scroll_to(self, n: int, total: int) -> None:
        if self._building:  # the tiles are still being made
            self._parent.after(20, lambda: self._scroll_to(n, total))
            return
        self._area.update_idletasks()
        self._area._parent_canvas.yview_moveto((n // self._columns) / -(-total // self._columns))

    def _summarise(self) -> None:
        needs = self._tiles if self._show.get() == NEEDS else tiles_for(self._records, NEEDS)
        folders = Counter(r.folder for r in self._records)
        self._menu.configure(values=[f"{NEEDS} ({len(needs)})"] + [f"{n} ({c})" for n, c in sorted(folders.items())])
        self._menu.set(self._show.get())
        pages = (len(self._tiles) - 1) // PAGE + 1
        left = f"{len(self._tiles):,} " + ("left" if self._show.get() == NEEDS else "shown")
        self._count.configure(text="" if not self._records else
                              left + (f" · page {self._page + 1} of {pages}" if pages > 1 else ""))
        self._on_count(len(needs))
        self._set_buttons()

    def _set_buttons(self) -> None:
        def state(on):
            return "normal" if on else "disabled"
        self._undo.configure(state=state(self._fixer.can_undo and not self._busy))
        self._back.configure(state=state(self._page > 0))
        self._next.configure(state=state((self._page + 1) * PAGE < len(self._tiles)))
        for card in self._cards:
            card.enable(not self._busy)

    def _say(self, messages: list[str]) -> None:
        if not messages:
            self._message.pack_forget()
            return
        more = f"\n… and {len(messages) - 3} more." if len(messages) > 3 else ""
        self._message.configure(text="\n".join(messages[:3]) + more)
        self._message.pack(side="bottom", fill="x", padx=14, pady=(0, 6))

    # ---- what the user does

    def _on_show(self, value: str) -> None:
        self._show.set(value.rsplit(" (", 1)[0])
        self.refresh()

    def _turn(self, by: int) -> None:
        self._page += by
        self._draw()

    def _on_undo(self) -> None:
        self._close_window()
        self._say(self._fixer.undo())
        self.refresh(keep_page=True)

    def right(self, tile: Tile, records: Optional[list[Record]] = None) -> None:
        if not self._busy:
            self._after(tile, self._fixer.right(records or tile.records))

    def nothing(self, tile: Tile, records: Optional[list[Record]] = None) -> None:
        self.fix(tile, [BLANK], records)

    def unsure(self, tile: Tile, records: Optional[list[Record]] = None) -> None:
        """The user cannot tell either: it goes to Review and is not asked about again."""
        self.fix(tile, [REVIEW], records)

    def reject(self, tile: Tile, records: Optional[list[Record]] = None) -> None:
        """Too blurry to use."""
        self.fix(tile, [REJECT], records)

    def fix(self, tile: Tile, names: list[str], records: Optional[list[Record]] = None) -> None:
        if not self._busy:
            self._after(tile, self._fixer.fix(records or tile.records, names))

    def _after(self, tile: Tile, messages: list[str]) -> None:
        """Take an answered tile off the page and bring the next one in, without redrawing the rest."""
        self._close_window()  # it may show a name that has just changed
        self._say(messages)
        gone = [t for t in self._tiles if any(r.fixed for r in t.records)] if self._show.get() == NEEDS else []
        if gone != [tile] or any(not r.fixed for r in tile.records):
            place = self._area._parent_canvas.yview()[0]
            self.refresh(keep_page=True)
            self._parent.after(60, lambda: self._area._parent_canvas.yview_moveto(place))
            return
        self._tiles.remove(tile)
        if not self._tiles[self._page * PAGE:(self._page + 1) * PAGE]:
            self._page = max(0, self._page - 1)
            self._draw()
            return
        card = next(c for c in self._cards if c.tile is tile)
        self._cards.remove(card)
        self._cards.append(card)
        last = (self._page + 1) * PAGE - 1
        card.put(self._tiles[last] if last < len(self._tiles) else None)
        self._arrange()
        self._summarise()

    def open_fix(self, tile: Tile, records: Optional[list[Record]] = None, over=None) -> None:
        if not self._busy and self._fixing is None:  # a double click must not open two
            self._fixing = _FixWindow(self, tile, records or tile.records, over or self._parent.winfo_toplevel())

    def open_whole(self, tile: Tile) -> None:
        self._close_window()
        self._window = _Whole(self, tile)

    def _close_window(self) -> None:
        if self._fixing is not None:
            self._fixing.close()
        if self._window is not None:
            self._window.close()
            self._window = None

    def used_names(self) -> list[str]:
        folders = Counter(n for r in self._records for n in r.names)
        return [n for n, _ in folders.most_common() if n not in ASIDE]

    # ---- pictures in the background

    def picture(self, record: Record, size: Optional[tuple[int, int]], whole: bool, done: Callable) -> None:
        """Call done(image or None) on this thread, now or once it is loaded."""
        spot = (str(record.source), size, whole)
        if spot in self._cache:
            self._cache.move_to_end(spot)
            done(self._cache[spot])
            return
        if not self._asked:
            self._parent.after(30, self._collect)
        ticket = object()
        self._asked.add(ticket)
        asked = self._asked

        def work():
            if ticket not in asked:
                return  # the page was turned
            try:
                image = load_picture(record, size, whole)
            except Exception:
                image = None
            self._ready.put((ticket, spot, image, done))
        self._pool.submit(work)

    def _collect(self) -> None:
        try:
            while True:
                ticket, spot, image, done = self._ready.get_nowait()
                if image is not None and spot[1]:  # a full-size photo is too big to keep
                    self._cache[spot] = image
                    trim(self._cache)
                if ticket in self._asked:
                    self._asked.discard(ticket)
                    done(image)
        except queue.Empty:
            pass
        if self._asked:
            self._parent.after(30, self._collect)


class _Card:
    """One tile on the page. Reused from page to page."""

    def __init__(self, tab: CheckTab):
        from PIL import Image
        self.tab, self.tile = tab, None
        ctk, theme = tab._ctk, tab._theme
        self.frame = ctk.CTkFrame(tab._area, fg_color=theme["surface"], bg_color=theme["bg"],
                                  corner_radius=8)
        self.blank = ctk.CTkImage(Image.new("RGBA", (1, 1)), size=tab.picture_size)
        self.image = ctk.CTkLabel(self.frame, text="", image=self.blank, text_color=theme["dim"], cursor="hand2")
        self.image.pack(padx=4, pady=(4, 2))
        self.image.bind("<Button-1>", lambda e: tab.open_whole(self.tile))
        self.name = ctk.CTkLabel(self.frame, text="", height=20, text_color=theme["text"],
                                 font=ctk.CTkFont(size=13, weight="bold"))
        self.name.pack()
        self.note = ctk.CTkLabel(self.frame, text="", height=16, text_color=theme["dim"],
                                 font=ctk.CTkFont(size=11))
        self.note.pack()
        row = ctk.CTkFrame(self.frame, fg_color="transparent")
        row.pack(pady=(3, 2))
        below = ctk.CTkFrame(self.frame, fg_color="transparent")
        below.pack(pady=(2, 7))
        self.right = tab.button(row, "Right", lambda: tab.right(self.tile), main=True, width=99)
        self.fix = tab.button(row, "Fix", lambda: tab.open_fix(self.tile), width=99)
        self.nothing = tab.button(below, "Nothing there", lambda: tab.nothing(self.tile), width=90)
        self.unsure = tab.button(below, "Unsure", lambda: tab.unsure(self.tile), width=54)
        self.reject = tab.button(below, "Reject", lambda: tab.reject(self.tile), width=50)
        self.buttons = self.right, self.fix, self.nothing, self.unsure, self.reject
        for b in self.buttons:
            b.pack(side="left", padx=2)
        self.fit()

    def fit(self) -> None:
        """Take the chosen size. Tiles are never thrown away: Tk pictures must not be cleaned up by a sort's thread."""
        width, height = self.tab.picture_size
        self.blank.configure(size=(width, height))
        self.image.configure(width=width, height=height)
        self.name.configure(wraplength=width - 4)
        self.note.configure(wraplength=width - 4)

    def place(self, row: int, column: int) -> None:
        self.frame.grid(row=row, column=column, padx=5, pady=5, sticky="n")

    def enable(self, on: bool) -> None:
        for b in self.buttons:
            b.configure(state="normal" if on else "disabled")

    def put(self, tile: Optional[Tile]) -> None:
        self.tile = tile
        if tile is None:
            self.frame.grid_forget()
            return
        name, note = caption(tile)
        self.name.configure(text=name)
        self.note.configure(text=note)
        self.image.configure(image=self.blank, text="")
        self.enable(not self.tab._busy)
        size = tuple(int(v * 1.5) for v in self.tab.picture_size)  # stays sharp on scaled displays

        def done(image, asked_for=tile):
            if self.tile is not asked_for:
                return
            if image is None:
                self.image.configure(text="No picture")
                return
            fit = min(self.tab.picture_size[0] / image.width, self.tab.picture_size[1] / image.height)
            self.image.configure(image=self.tab._ctk.CTkImage(
                image, size=(max(1, int(image.width * fit)), max(1, int(image.height * fit)))))
        self.tab.picture(tile.first, size, False, done)


def _window(tab: CheckTab, title: str, size: tuple[int, int], over):
    """A window centred over another one."""
    win = tab._ctk.CTkToplevel(over)
    win.title(title)
    win.configure(fg_color=tab._theme["bg"])
    over.update_idletasks()
    scale = tab._ctk.ScalingTracker.get_window_scaling(win) or 1.0
    width, height = min(size[0], int(win.winfo_screenwidth() / scale) - 40), \
        min(size[1], int(win.winfo_screenheight() / scale) - 100)
    x = over.winfo_rootx() + (over.winfo_width() - int(width * scale)) // 2
    y = max(0, over.winfo_rooty() + (over.winfo_height() - int(height * scale)) // 2 - 20)
    win.geometry(f"{width}x{height}+{max(0, x)}+{y}")
    win.transient(over)
    return win


class _FixWindow:
    """Search for a name, pick one or more, save."""

    def __init__(self, tab: CheckTab, tile: Tile, records: list[Record], over):
        import tkinter as tk
        self.tab, self.tile, self.records = tab, tile, records
        self.names: list[str] = []
        self.offered: list[str] = []
        ctk, theme = tab._ctk, tab._theme
        self.win = _window(tab, "What is it?", (420, 470), over)
        body = ctk.CTkFrame(self.win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=14)
        many = f"these {len(records)} photos" if len(records) > 1 else "this file"
        ctk.CTkLabel(body, text=f"What is in {many}?", text_color=theme["text"], anchor="w",
                     font=ctk.CTkFont(size=14, weight="bold")).pack(fill="x")
        self.text = ctk.StringVar()
        self.entry = ctk.CTkEntry(body, textvariable=self.text, height=32, fg_color=theme["input"],
                                  border_color=theme["border"], text_color=theme["text"])
        self.entry.pack(fill="x", pady=(8, 6))
        dark = 1 if ctk.get_appearance_mode() == "Dark" else 0
        holder = ctk.CTkFrame(body, fg_color=theme["input"], corner_radius=6)
        # Packed from the bottom first, so the buttons are never pushed out of a small window.
        buttons = ctk.CTkFrame(body, fg_color="transparent")
        buttons.pack(side="bottom", fill="x", pady=(8, 0))
        self.save_btn = tab.button(buttons, "Save", self.save, main=True, width=80)
        self.save_btn.pack(side="right")
        tab.button(buttons, "Nothing there", lambda: self.finish([BLANK]), width=100).pack(side="left")
        tab.button(buttons, "Unsure", lambda: self.finish([REVIEW]), width=70).pack(side="left", padx=6)
        tab.button(buttons, "Reject", lambda: self.finish([REJECT]), width=66).pack(side="left")
        self.chosen = ctk.CTkFrame(body, fg_color="transparent", height=30)
        self.chosen.pack(side="bottom", fill="x")
        self.hint = ctk.CTkLabel(body, text="", text_color=theme["dim"], anchor="w", justify="left", wraplength=380,
                                 font=ctk.CTkFont(size=11))
        self.hint.pack(side="bottom", fill="x", pady=(6, 2))
        holder.pack(fill="both", expand=True)
        self.list = tk.Listbox(holder, activestyle="none", relief="flat", bd=0, highlightthickness=0,
                               font=("Segoe UI", 11), exportselection=False,
                               bg=theme["input"][dark], fg=theme["text"][dark],
                               selectbackground=theme["tab_selected"][dark], selectforeground=theme["text"][dark])
        bar = ctk.CTkScrollbar(holder, command=self.list.yview)
        self.list.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y", padx=2, pady=4)
        self.list.pack(fill="both", expand=True, padx=8, pady=6)
        self.text.trace_add("write", lambda *_: self.offer())
        self.list.bind("<ButtonRelease-1>", lambda e: self.pick())
        self.entry.bind("<Return>", lambda e: self.enter())
        self.entry.bind("<Down>", lambda e: self.step(1))
        self.entry.bind("<Up>", lambda e: self.step(-1))
        self.win.bind("<Escape>", lambda e: self.close())
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.offer()
        self.draw_chosen()
        self.win.after(120, self.take_focus)  # CustomTkinter raises its own window first

    def take_focus(self) -> None:
        if self.win.winfo_exists():
            self.win.lift()
            self.win.grab_set()
            self.entry.focus_set()

    def close(self) -> None:
        self.tab._fixing = None
        if self.win.winfo_exists():
            self.win.grab_release()
            self.win.destroy()

    def offer(self) -> None:
        typed = self.text.get().strip()
        self.offered = suggestions(typed, self.tab.used_names(), self.tab._known)
        self.list.delete(0, "end")
        for name in self.offered:
            self.list.insert("end", name)
        if typed and typed.lower() not in (n.lower() for n in self.offered):
            self.offered.append(typed)
            self.list.insert("end", f'Use "{typed}"')
        if self.offered and typed:
            self.list.selection_set(0)

    def step(self, by: int) -> str:
        now = self.list.curselection()
        n = max(0, min(self.list.size() - 1, now[0] + by if now else 0))
        self.list.selection_clear(0, "end")
        self.list.selection_set(n)
        self.list.see(n)
        return "break"

    def enter(self) -> None:
        if self.text.get().strip():
            self.pick()
        elif self.names:
            self.save()

    def pick(self) -> bool:
        now = self.list.curselection()
        if not now:
            return False
        try:
            name = check_name(self.offered[now[0]])
            name = tidy(name) if name.islower() else name
        except ValueError as e:
            self.hint.configure(text=str(e), text_color=self.tab._theme["error"])
            return False
        if name.title() in ASIDE:
            self.finish([name.title()])
            return True
        if name.lower() not in (n.lower() for n in self.names):
            self.names.append(name)
        self.text.set("")
        self.draw_chosen()
        self.entry.focus_set()
        return True

    def draw_chosen(self) -> None:
        theme = self.tab._theme
        for child in self.chosen.winfo_children():
            child.destroy()
        for name in self.names:
            self.tab.button(self.chosen, f"{name}  ✕", lambda n=name: self.drop(n), width=20).pack(side="left", padx=2)
        self.hint.configure(text_color=theme["dim"], text=(
            "Pick another if there is more than one animal, or save." if len(self.names) == 1 else
            f"The file goes in {self.names[0]}. All the names go in its filename." if self.names else
            "Type to search, then pick a name."))
        if self.names:
            self.save_btn.configure(state="normal", fg_color=theme["accent"], text_color_disabled=theme["on_accent"])
        else:
            self.save_btn.configure(state="disabled", fg_color=theme["border"], text_color_disabled=theme["dim"])

    def drop(self, name: str) -> None:
        self.names.remove(name)
        self.draw_chosen()

    def save(self) -> None:
        if self.text.get().strip() and not self.pick():
            return  # a typed name that is not allowed must not be ignored quietly
        if self.names and self.win.winfo_exists():
            self.finish(self.names)

    def finish(self, names: list[str]) -> None:
        self.close()
        self.tab._close_window()
        self.tab.fix(self.tile, list(names), self.records)


class _Side:
    """The photo before or after, in the strip under the big one."""
    SIZE = (126, 84)

    def __init__(self, window: "_Whole", when: str):
        from PIL import Image
        self.window, self.when, self.record = window, when, None
        tab = window.tab
        ctk, theme = tab._ctk, tab._theme
        self.frame = ctk.CTkFrame(window.strip, fg_color=theme["surface"], corner_radius=8)
        self.blank = ctk.CTkImage(Image.new("RGBA", (1, 1)), size=self.SIZE)
        self.image = ctk.CTkLabel(self.frame, text="", image=self.blank, width=self.SIZE[0], height=self.SIZE[1],
                                  text_color=theme["dim"], cursor="hand2")
        self.image.pack(side="left", padx=5, pady=5)
        self.image.bind("<Button-1>", lambda e: window.visit(self.record))
        words = ctk.CTkFrame(self.frame, fg_color="transparent")
        words.pack(side="left", padx=(4, 10))
        self.gap = ctk.CTkLabel(words, text="", height=18, text_color=theme["dim"], font=ctk.CTkFont(size=11))
        self.gap.pack(anchor="w")
        self.name = ctk.CTkLabel(words, text="", height=20, text_color=theme["text"], wraplength=200, justify="left",
                                 font=ctk.CTkFont(size=13, weight="bold"))
        self.name.pack(anchor="w", pady=(0, 3))
        buttons = ctk.CTkFrame(words, fg_color="transparent")
        buttons.pack(anchor="w")
        self.look = tab.button(buttons, "Look", lambda: window.visit(self.record), width=54)
        self.look.pack(side="left")
        self.same = tab.button(buttons, "Same as this", lambda: window.same_as(self.record), width=92)

    def put(self, record: Optional[Record], me: Record) -> None:
        changed, self.record = record is not self.record, record
        if record is None:
            self.frame.pack_forget()
            return
        self.frame.pack(side="left" if self.when == "before" else "right", padx=5)
        self.gap.configure(text=how_far(record, me))
        self.name.configure(text=" + ".join(record.names[:3]))
        self.look.configure(text="Go back" if self.window.guest is record else "Look")
        if record.folder in ASIDE:
            self.same.pack_forget()
        else:
            self.same.pack(side="left", padx=(6, 0))
        if not changed:
            return
        self.image.configure(image=self.blank, text="")

        def done(image, asked_for=record):
            if self.record is not asked_for or not self.window.win.winfo_exists():
                return
            if image is None:
                self.image.configure(text="No picture")
                return
            fit = min(self.SIZE[0] / image.width, self.SIZE[1] / image.height)
            self.image.configure(image=self.window.tab._ctk.CTkImage(
                image, size=(max(1, int(image.width * fit)), max(1, int(image.height * fit)))))
        self.window.tab.picture(record, tuple(v * 2 for v in self.SIZE), False, done)


class _Whole:
    """The whole photo, to zoom into, and for a burst each photo with a tick to leave it out."""

    def __init__(self, tab: CheckTab, tile: Tile):
        import tkinter as tk
        self.tab, self.tile, self.at = tab, tile, 0
        ctk, theme = tab._ctk, tab._theme
        self.ticks = [ctk.BooleanVar(value=True) for _ in tile.records]
        self.win = _window(tab, " + ".join(tile.first.names[:3]), (980, 720), tab._parent.winfo_toplevel())
        self.win.protocol("WM_DELETE_WINDOW", tab._close_window)
        self.win.bind("<Escape>", lambda e: tab._close_window())
        row = ctk.CTkFrame(self.win, fg_color="transparent")
        row.pack(side="bottom", fill="x", padx=14, pady=(4, 12))
        self.info = ctk.CTkLabel(self.win, text="", text_color=theme["dim"], font=ctk.CTkFont(size=12))
        self.info.pack(side="bottom", pady=(2, 2))
        self.guest: Optional[Record] = None  # a neighbour being looked at; answers are off meanwhile
        self.strip = ctk.CTkFrame(self.win, fg_color="transparent")
        self.sides = [_Side(self, text) for text in ("before", "after")]
        dark = 1 if ctk.get_appearance_mode() == "Dark" else 0
        self.dim = theme["dim"][dark]
        self.canvas = tk.Canvas(self.win, bg=theme["bg"][dark], highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        self.photo = self.drag = self.drawing = None
        self.note, self.sharp, self.view = "", False, View()
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<MouseWheel>", lambda e: self.zoom(1.25 if e.delta > 0 else 0.8, (e.x, e.y)))
        self.canvas.bind("<Button-4>", lambda e: self.zoom(1.25, (e.x, e.y)))
        self.canvas.bind("<Button-5>", lambda e: self.zoom(0.8, (e.x, e.y)))
        self.canvas.bind("<ButtonPress-1>", lambda e: setattr(self, "drag", (e.x, e.y)))
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<Double-Button-1>", lambda e: self.zoom(3, (e.x, e.y)) if self.view.zoom == 1 else self.fit())
        for key in ("<plus>", "<equal>", "<KP_Add>"):
            self.win.bind(key, lambda e: self.zoom(1.5))
        for key in ("<minus>", "<KP_Subtract>"):
            self.win.bind(key, lambda e: self.zoom(1 / 1.5))
        self.win.bind("0", lambda e: self.fit())
        if len(tile.records) > 1:
            tab.button(row, "◀", lambda: self.step(-1), width=36).pack(side="left")
            tab.button(row, "▶", lambda: self.step(1), width=36).pack(side="left", padx=4)
            self.tick = ctk.CTkCheckBox(row, text="Include this photo", variable=self.ticks[0],
                                        text_color=theme["text"], fg_color=theme["accent"], command=self.count)
            self.tick.pack(side="left", padx=10)
            self.win.bind("<Left>", lambda e: self.step(-1))
            self.win.bind("<Right>", lambda e: self.step(1))
        self.out = tab.button(row, "−", lambda: self.zoom(1 / 1.5), width=36)
        self.out.pack(side="left")
        self.whole = tab.button(row, "Whole photo", self.fit, width=96)
        self.whole.pack(side="left", padx=4)
        self.into = tab.button(row, "+", lambda: self.zoom(1.5), width=36)
        self.into.pack(side="left", padx=(0, 8))
        self.play = tab.button(row, "Play video", self.open_video, width=100)
        self.reject = tab.button(row, "Reject", self.on_reject, width=70)
        self.reject.pack(side="right", padx=(6, 0))
        self.unsure = tab.button(row, "Unsure", self.on_unsure, width=80)
        self.unsure.pack(side="right", padx=(6, 0))
        self.nothing = tab.button(row, "Nothing there", self.on_nothing, width=110)
        self.nothing.pack(side="right", padx=(6, 0))
        self.fix = tab.button(row, "Fix", lambda: tab.open_fix(tile, self.chosen(), self.win), width=100)
        self.fix.pack(side="right", padx=(6, 0))
        self.right = tab.button(row, "Right", self.on_right, main=True, width=100)
        self.right.pack(side="right")
        self.count()
        self.draw()
        self.win.after(150, lambda: self.win.winfo_exists() and (self.win.lift(), self.win.focus_set()))

    def chosen(self) -> list[Record]:
        return [r for r, t in zip(self.tile.records, self.ticks) if t.get()]

    def count(self) -> None:
        able = bool(self.chosen()) and not self.tab._busy
        for b in (self.fix, self.right, self.nothing, self.unsure, self.reject):
            b.configure(state="normal" if able and self.guest is None else "disabled")
        theme, on = self.tab._theme, able and self.guest is None
        self.right.configure(fg_color=theme["accent"] if on else theme["border"],
                             text_color_disabled=theme["dim"])  # bright green would look ready to press
        if len(self.tile.records) > 1:
            self.tick.configure(state="normal" if self.guest is None else "disabled")
        for side in self.sides:
            side.same.configure(state="normal" if able else "disabled")

    def on_right(self) -> None:
        chosen = self.chosen()
        self.tab._close_window()
        self.tab.right(self.tile, chosen)

    def on_nothing(self) -> None:
        chosen = self.chosen()
        self.tab._close_window()
        self.tab.nothing(self.tile, chosen)

    def on_unsure(self) -> None:
        chosen = self.chosen()
        self.tab._close_window()
        self.tab.unsure(self.tile, chosen)

    def on_reject(self) -> None:
        chosen = self.chosen()
        self.tab._close_window()
        self.tab.reject(self.tile, chosen)

    def same_as(self, other: Record) -> None:
        chosen = self.chosen()
        self.tab._close_window()
        self.tab.fix(self.tile, list(other.names), chosen)

    def visit(self, other: Optional[Record]) -> None:
        """Look at a neighbour, or with None or the same one again, go back to the photo being judged."""
        self.guest = None if other is self.guest else other
        self.count()
        self.draw()

    @property
    def showing(self) -> Record:
        return self.guest or self.tile.records[self.at]

    def step(self, by: int) -> None:
        self.at = (self.at + by) % len(self.tile.records)
        self.guest = None
        self.count()
        self.draw()

    def draw(self) -> None:
        me, r = self.tile.records[self.at], self.showing
        found = neighbours(self.tab._records, self.tile, self.at)
        for side, other in zip(self.sides, found):
            side.put(other, me)
        if any(found):
            self.strip.pack(side="bottom", pady=(4, 0), before=self.canvas)
        else:
            self.strip.pack_forget()
        if len(self.tile.records) > 1:
            self.tick.configure(variable=self.ticks[self.at])
        w = r.when
        place = f"{self.at + 1} of {len(self.tile.records)} · " if len(self.tile.records) > 1 else ""
        if self.guest is not None:
            place = "Not the photo you are checking · "
        self.info.configure(text=f"{place}{w[:4]}-{w[4:6]}-{w[6:8]} {w[9:11]}:{w[11:13]}:{w[13:15]} · {r.picture.name}"
                                 " · scroll to zoom, drag to move")
        if r.picture.suffix.lower() in _VIDEO:
            self.play.pack(side="left", padx=4)
        else:
            self.play.pack_forget()
        x, y, width, height = r.box or (0, 0, 1, 1)
        self.view = View((x + width / 2, y + height / 2))
        self.photo, self.sharp, self.note = None, False, "Loading…"
        self.redraw()

        def done(image, asked_for=r):
            if asked_for is not self.showing or not self.win.winfo_exists() or self.sharp:
                return
            self.photo, self.note = image, "This file cannot be shown."
            self.redraw()
        self.tab.picture(r, (1410, 900), True, done)

    # ---- zoom

    def room(self) -> tuple[int, int]:
        return max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())

    def zoom(self, times: float, at: Optional[tuple[int, int]] = None) -> None:
        if self.photo is not None:
            self.view.zoom_by(times, self.photo.size, self.room(), at)
            self.redraw()

    def fit(self) -> None:
        self.view.zoom = 1.0
        self.redraw()

    def on_drag(self, event) -> None:
        if self.photo is not None and self.drag:
            self.view.move((event.x - self.drag[0], event.y - self.drag[1]), self.photo.size, self.room())
            self.redraw()
        self.drag = event.x, event.y

    def redraw(self) -> None:
        """Once, however many wheel and mouse events are waiting."""
        if self.drawing is None:
            self.drawing = self.canvas.after_idle(self._paint)

    def _paint(self) -> None:
        from PIL import Image, ImageTk
        self.drawing = None
        self.canvas.delete("all")
        room = self.room()
        zoomed = self.view.zoom > 1.0
        self.canvas.configure(cursor="fleur" if zoomed else "")
        self.out.configure(state="normal" if zoomed else "disabled")
        self.whole.configure(state="normal" if zoomed else "disabled")
        self.into.configure(state="normal" if self.photo and self.view.zoom < MOST_ZOOM else "disabled")
        if self.photo is None:
            self.canvas.create_text(room[0] // 2, room[1] // 2, text=self.note, fill=self.dim, font=("Segoe UI", 11))
            return
        part, (x, y, width, height) = self.view.layout(self.photo.size, room)
        box = tuple(p * self.photo.size[i % 2] for i, p in enumerate(part))
        self.shown = ImageTk.PhotoImage(
            self.photo.resize((width, height), Image.Resampling.BICUBIC, box=box), master=self.canvas)
        self.canvas.create_image(x, y, image=self.shown, anchor="nw")
        if not self.sharp and width > box[2] - box[0] + 1:
            self._sharpen()

    def _sharpen(self) -> None:
        """Swap the quick small copy for every pixel of the photo."""
        self.sharp = True  # asked for once

        def done(image, view=self.view):
            if image is not None and self.view is view and self.win.winfo_exists():
                self.photo = image
                self.redraw()
        self.tab.picture(self.showing, None, True, done)

    def open_video(self) -> None:
        path = self.showing.picture
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                import subprocess
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except OSError as e:
            self.info.configure(text=f"The video could not be opened: {e.strerror or e}")

    def close(self) -> None:
        if self.win.winfo_exists():
            self.win.destroy()
