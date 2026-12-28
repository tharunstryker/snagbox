"""The "choose files" screen for Drive and Mega folders."""
from __future__ import annotations

from ..cloud import Listing
from ..core import human_size

PAGE = 8


def screen(token: str, listing: Listing, picked: set, page: int = 0) -> tuple:
    pages = max(1, -(-len(listing.items) // PAGE))
    page = max(0, min(page, pages - 1))
    size = sum(listing.items[i].size for i in picked)
    text = (f"📑 {listing.title[:100]}\nPicked {len(picked)} of {len(listing.items)}"
            f"  •  {human_size(size) if size else '0B'}\nPage {page + 1} of {pages}")
    rows = []
    for i in range(page * PAGE, min(len(listing.items), (page + 1) * PAGE)):
        item = listing.items[i]
        mark = "✅" if i in picked else "⬜"
        rows.append([(f"{mark} {item.name[:40]}", f"p:{token}:t{i}.{page}")])
    nav = []
    if page > 0:
        nav.append(("⬅️", f"p:{token}:g{page - 1}"))
    if page < pages - 1:
        nav.append(("➡️", f"p:{token}:g{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([("Select all", f"p:{token}:all"), ("Clear", f"p:{token}:none")])
    rows.append([("📥 Continue", f"p:{token}:go")])
    return text, rows


def apply(action: str, picked: set, count: int) -> int:
    """Change the selection for a button press; returns the page to show."""
    if action == "all":
        picked.update(range(count))
    elif action == "none":
        picked.clear()
    elif action.startswith("t"):
        index, _, page = action[1:].partition(".")
        picked.symmetric_difference_update({int(index)})
        return int(page or 0)
    elif action.startswith("g"):
        return int(action[1:])
    return 0
