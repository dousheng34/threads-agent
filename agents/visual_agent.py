"""Visual & Carousel Specialist Agent ($0 Claude tokens).

Sole responsibility: produce handmade PC/Desktop portfolio carousels and
showcase photos from `assets/portfolio/` with zero-repeat rotation.
Never writes final marketing posts and never calls Threads publish().
"""
from __future__ import annotations

from pathlib import Path
import portfolio_studio


def prepare_carousel(
    account: str,
    out_dir: str | Path,
    *,
    recent_works: list[str] | None = None,
    recent_reviews: list[str] | None = None,
    seed: int | None = None,
) -> dict:
    """Render a 6-slide handmade PC portfolio + reviews carousel package."""
    got = portfolio_studio.build_portfolio_carousel(
        account,
        out_dir,
        recent_works=recent_works or [],
        recent_reviews=recent_reviews or [],
        seed=seed,
    )
    return {
        "agent": "visual_agent",
        "mode": "carousel",
        "account": portfolio_studio.resolve_account_key(account),
        "ids": got["ids"],
        "paths": got["paths"],
        "spec": got["spec"],
        "used_works": got.get("used_works") or [],
        "used_reviews": got.get("used_reviews") or [],
    }


def prepare_photo(
    account: str,
    out_dir: str | Path,
    *,
    recent_works: list[str] | None = None,
    recent_reviews: list[str] | None = None,
    mode: str = "auto",
    seed: int | None = None,
) -> dict | None:
    """Render a single rich 1080x1350 handmade PC showcase photo package."""
    img_id, used_w, used_r = portfolio_studio.render_portfolio_photo(
        account,
        out_dir,
        recent_works=recent_works or [],
        recent_reviews=recent_reviews or [],
        mode=mode,
        seed=seed,
    )
    if not img_id:
        return None
    path = str(Path(out_dir) / f"{img_id}.png")
    return {
        "agent": "visual_agent",
        "mode": "photo",
        "account": portfolio_studio.resolve_account_key(account),
        "ids": [img_id],
        "paths": [path],
        "used_works": used_w,
        "used_reviews": used_r,
    }
