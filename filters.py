import asyncio
import os
import re
from typing import Iterable

from aiogram.types import MessageEntity

# Standard URLs, bare domains, Telegram invite links, and common shorteners
URL_REGEX = re.compile(
    r"(?i)(?:"
    r"https?://[^\s<>\"']+"
    r"|www\.[^\s<>\"']+"
    r"|(?:t\.me|telegram\.me|telegram\.dog)/(?:joinchat/|\+)?[A-Za-z0-9_/-]+"
    r"|(?:bit\.ly|tinyurl\.com|t\.ly|cutt\.ly|gplinks\.\w+|droplink\.\w+|"
    r"terabox\w*\.\w+|mdisk\.\w+|shorturl\.at|is\.gd)/[^\s<>\"']*"
    r"|\b[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:com|in|net|org|xyz|me|co|io|tv|cc|ly|site|online|vip|top|club|pro|link|info|biz|live|fun|shop|app|dev)(?:/[^\s<>\"']*)?\b"
    r")"
)

# Obfuscated / spaced links like "t . me / abc" or "site [dot] com"
OBFUSCATED_LINK_REGEX = re.compile(
    r"(?i)(?:"
    r"t\s*\.\s*m\s*e\s*/\s*[a-z0-9_+]+"
    r"|\b[a-z0-9-]+\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\s+dot\s+)\s*(?:com|in|net|org|xyz|me|tv|cc|site|online|vip)\b"
    r")"
)

MENTION_REGEX = re.compile(r"(?i)(?<!\w)@[a-z0-9_]{4,32}\b")

# Base 18+ / NSFW keyword set (extend via DB or expand as needed)
NSFW_KEYWORDS = {
    "porn", "pornhub", "xvideos", "xnxx", "xhamster", "redtube", "brazzers",
    "onlyfans", "nudes", "nude", "hentai", "sexvideo", "sexvideos", "xxx",
    "18+", "18plus", "adultvideo", "desisex", "mmsleak", "leakvideo",
    "camgirl", "escort", "callgirl", "blowjob", "handjob", "milf",
    "threesome", "fuck", "boobs", "pussy", "dick", "chut", "lund",
    "kamasutra", "hotvideo", "bluefilm", "bfvideo", "oombu", "punda", "sunni"
}

LEET_MAP = str.maketrans({
    "0": "o", "1": "i", "3": "e", "4": "a", "5": "s",
    "7": "t", "@": "a", "$": "s", "!": "i"
})

_nudenet_detector = None


def _get_nudenet_detector():
    global _nudenet_detector
    if _nudenet_detector is None:
        from nudenet import NudeDetector
        _nudenet_detector = NudeDetector()
    return _nudenet_detector


def is_whitelisted(token: str, whitelist: list[str]) -> bool:
    token_low = token.lower().strip()
    for allowed in whitelist:
        allowed_low = allowed.lower().strip()
        if allowed_low and allowed_low in token_low:
            return True
    return False


def contains_nsfw_text(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if "18+" in lowered:
        return True

    # Normalize obfuscation such as "p.0.r.n" or "s*e*x"
    normalized = lowered.translate(LEET_MAP)
    tokens = re.findall(r"[a-z]+", normalized)
    if any(tok in NSFW_KEYWORDS for tok in tokens):
        return True

    # Catch spaced letters inside words like "p o r n" or "x.x.x"
    compact_lines = [re.sub(r"[^a-z0-9+]", "", line) for line in normalized.splitlines()]
    for line in compact_lines:
        for kw in NSFW_KEYWORDS:
            if len(kw) >= 4 and kw in line:
                return True
    return False


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges.sort(key=lambda x: x[0])
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def strip_entities_utf16(
    text: str,
    entities: Iterable[MessageEntity] | None,
    whitelist: list[str],
    remove_links: bool,
    remove_mentions: bool,
) -> str:
    if not text or not entities:
        return text

    utf16_bytes = text.encode("utf-16-le")
    ranges: list[tuple[int, int]] = []

    for ent in entities:
        start = ent.offset * 2
        end = (ent.offset + ent.length) * 2
        segment = utf16_bytes[start:end].decode("utf-16-le", errors="ignore")

        if ent.type == "url" and remove_links:
            if not is_whitelisted(segment, whitelist):
                ranges.append((start, end))
        elif ent.type == "text_link" and remove_links:
            url = ent.url or ""
            if not is_whitelisted(url, whitelist) and not is_whitelisted(segment, whitelist):
                ranges.append((start, end))
        elif ent.type in ("mention", "text_mention") and remove_mentions:
            if not is_whitelisted(segment, whitelist):
                ranges.append((start, end))

    if not ranges:
        return text

    merged = _merge_ranges(ranges)
    buf = bytearray(utf16_bytes)
    for start, end in reversed(merged):
        del buf[start:end]
    return buf.decode("utf-16-le", errors="ignore")


def clean_text_content(
    text: str,
    entities: list[MessageEntity] | None,
    blacklist_words: list[str],
    whitelist_links: list[str],
    remove_links: bool = True,
    remove_mentions: bool = True,
    custom_footer: str = "",
) -> str:
    if not text:
        return ""

    # 1. Strip entity-level hidden links (text_link), URLs, and mentions
    cleaned = strip_entities_utf16(
        text, entities, whitelist_links, remove_links, remove_mentions
    )

    # 2. Line remover: drop entire lines containing any blacklisted keyword
    blacklist_low = [w.lower() for w in blacklist_words if w.strip()]
    kept_lines: list[str] = []

    for line in cleaned.splitlines():
        line_low = line.lower()
        if any(bad in line_low for bad in blacklist_low):
            continue

        # 3. Regex link & obfuscated link cleaning (respecting whitelist)
        if remove_links:
            line = URL_REGEX.sub(
                lambda m: m.group(0) if is_whitelisted(m.group(0), whitelist_links) else "",
                line,
            )
            line = OBFUSCATED_LINK_REGEX.sub(
                lambda m: m.group(0) if is_whitelisted(m.group(0), whitelist_links) else "",
                line,
            )

        # 4. Regex @mention cleaning (respecting whitelist)
        if remove_mentions:
            line = MENTION_REGEX.sub(
                lambda m: m.group(0) if is_whitelisted(m.group(0), whitelist_links) else "",
                line,
            )

        # Clean stray whitespace left by removed tokens
        line = re.sub(r"[ \t]{2,}", " ", line).strip()
        kept_lines.append(line)

    # Collapse excessive blank lines
    final_text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept_lines)).strip()

    if custom_footer and custom_footer not in final_text:
        final_text = f"{final_text}\n\n{custom_footer}".strip()

    return final_text


def _scan_image_sync(image_path: str, threshold: float = 0.65) -> bool:
    explicit_labels = {
        "FEMALE_GENITALIA_EXPOSED",
        "MALE_GENITALIA_EXPOSED",
        "FEMALE_BREAST_EXPOSED",
        "ANUS_EXPOSED",
        "BUTTOCKS_EXPOSED",
    }
    detector = _get_nudenet_detector()
    detections = detector.detect(image_path)
    for item in detections:
        if item.get("class") in explicit_labels and item.get("score", 0.0) >= threshold:
            return True
    return False


async def is_nsfw_image(image_path: str) -> bool:
    if os.getenv("ENABLE_MEDIA_NSFW_SCAN", "false").lower() != "true":
        return False
    try:
        return await asyncio.to_thread(_scan_image_sync, image_path)
    except Exception:
        return False
