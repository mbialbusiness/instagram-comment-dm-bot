"""Keyword matching and campaign routing for Instagram comments."""

from __future__ import annotations

import re
import string
from typing import Sequence

from app.config import Campaign as CampaignConfig

_EMOJI_PATTERN = re.compile(
    r"[\U00010000-\U0010ffff"  # Supplemental symbols, emoticons, pictographs
    r"\u200d"                  # Zero width joiner
    r"\u2600-\u27bf"           # Misc symbols, dingbats
    r"\ufe00-\ufe0f"           # Variation selectors
    r"\u2300-\u23ff"           # Misc technical
    r"\u2b50\u2b55"            # Stars
    r"]+",
    flags=re.UNICODE,
)
_PUNCT_AND_SPACE = set(string.punctuation + " \t\r\n\v\f\u200b\uFEFF“”‘’–—•…¿¡«»")


def clean_for_exact_match(text: str) -> str:
    """Drop spaces, punctuation and emojis, so "#Guide!" and "🔥 guide 🔥" count as exactly "guide"."""
    if not text:
        return ""
    no_emoji = _EMOJI_PATTERN.sub("", text)
    return "".join(ch for ch in no_emoji if ch not in _PUNCT_AND_SPACE)


def match_keyword(
    text: str,
    keywords: Sequence[str],
    *,
    match_mode: str = "word",
    case_sensitive: bool = False,
) -> str | None:
    """
    Return the first matching trigger keyword for `text`, or None if no keyword matches.

    Modes:
      - "word": whole-word / phrase match using non-alphanumeric boundaries
      - "contains": substring match
      - "exact": trimmed full-text equality (whitespace, punctuation, and emojis stripped)
    """
    if not text or not keywords:
        return None

    cleaned_text = text.strip()
    haystack = cleaned_text if case_sensitive else cleaned_text.lower()

    for raw_kw in keywords:
        kw = str(raw_kw).strip()
        if not kw:
            continue
        needle = kw if case_sensitive else kw.lower()

        if match_mode == "exact":
            exact_clean = clean_for_exact_match(cleaned_text)
            norm_haystack = exact_clean if case_sensitive else exact_clean.lower()
            clean_needle = clean_for_exact_match(needle) if case_sensitive else clean_for_exact_match(needle).lower()
            if norm_haystack == clean_needle:
                return kw
        elif match_mode == "contains":
            if needle in haystack:
                return kw
        else:
            # Whole-word / phrase boundary so "guide!" or "guide?" matches "guide",
            # while "guided" does not accidentally trigger "guide".
            pattern = r"(?<!\w)" + re.escape(needle) + r"(?!\w)"
            flags = 0 if case_sensitive else re.IGNORECASE
            if re.search(pattern, cleaned_text, flags=flags):
                return kw

    return None


def route_campaign_for_comment(
    campaigns: Sequence[CampaignConfig],
    media_id: str | None,
    comment_text: str,
) -> tuple[CampaignConfig | None, str | None]:
    """
    Return the winning enabled campaign and keyword. A campaign limited to this post beats one for all
    posts, then higher priority, then exact > word > contains, then the longer keyword, then file order.
    """
    if not campaigns or not comment_text:
        return None, None

    candidates: list[tuple[int, int, int, int, int, CampaignConfig, str]] = []
    # Score tuple: (media_specific, priority, mode_score, kw_len, -index)
    mode_scores = {"exact": 3, "word": 2, "contains": 1}

    for idx, camp in enumerate(campaigns):
        if not camp.enabled:
            continue
        has_media_filter = bool(camp.media_ids)
        if has_media_filter:
            if not media_id or str(media_id) not in camp.media_ids:
                continue

        matched_kw = match_keyword(
            comment_text,
            camp.keywords,
            match_mode=camp.match_mode,
            case_sensitive=camp.case_sensitive,
        )
        if not matched_kw:
            continue

        media_spec_score = 1 if has_media_filter else 0
        priority_score = int(camp.priority)
        mode_score = mode_scores.get(camp.match_mode.lower(), 2)
        kw_len = len(matched_kw)

        candidates.append((media_spec_score, priority_score, mode_score, kw_len, -idx, camp, matched_kw))

    if not candidates:
        return None, None

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]), reverse=True)
    winner = candidates[0]
    return winner[5], winner[6]
