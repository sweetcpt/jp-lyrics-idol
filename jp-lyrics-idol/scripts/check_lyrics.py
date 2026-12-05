#!/usr/bin/env python3
"""
Deterministic quality checker for jp-lyrics-idol translations (zero third-party dependencies).

Checks:
1. Strict 1:1 line alignment in bilingual mode (and optional comparison against --source).
2. Exact .lrc timestamp sequence match (including multi-timestamp lines).
3. Unexpected hiragana/katakana residue in Chinese lines (with whitelist for common Call/MIX & onomatopoeia).
4. Missing translation of Japanese parenthetical meta-remarks (e.g., （嘘）, （笑）) and disallowed explanatory parentheses added inside Chinese lines.
5. Prose-bloat warning when Chinese line length exceeds 1.35x Japanese line length.

Exit codes:
  0: No ERRORs (may contain WARNs unless --strict is set).
  1: One or more ERRORs found (or WARNs under --strict).
"""

import argparse
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

# Regex patterns
LRC_TS_RE = re.compile(r"\[(\d{1,2}:\d{2}(?:\.\d{1,3})?)\]")
LRC_META_RE = re.compile(r"^\[(?:ti|ar|al|by|offset|re|ve|length):.*\]$", re.IGNORECASE)
SECTION_TAG_RE = re.compile(
    r"^(?:\[[^\]]+\]|【[^】]+】|\((?:Verse|Chorus|Bridge|Intro|Outro|Pre-Chorus|Interlude|Hook|Rap|Solo|All|全員|間奏|セリフ)[^)]*\))$",
    re.IGNORECASE,
)
KANA_RUN_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FFー]+")
JP_CHAR_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
PAREN_CONTENT_RE = re.compile(r"[（(]([^（）()]+)[）)]")

# Japanese parenthetical sarcasm / twist remarks that MUST be translated
JP_TWIST_REMARKS = {
    "嘘", "うそ", "ウソ", "笑", "わら", "草", "仮", "泣", "真顔", "照", "怒", "棒", "棒読み",
    "小声", "心の声", "本音", "建前", "たぶん", "多分", "たぶんね", "冗談", "なんちゃって",
}

# Whitelist of common Call/MIX, stage chants, and intentional kana kept in Chinese lines
DEFAULT_KANA_WHITELIST = {
    # Standard MIX / Calls
    "うりゃおい", "うりゃ", "おい", "オイ", "ハイ", "はい", "フー", "ふー", "フッフー", "ふわふわ",
    "タイガー", "ファイヤー", "サイバー", "ファイバー", "ダイバー", "バイバー", "ジャージャー",
    "虎", "火", "人造", "繊維", "海女", "振動", "化繊", "飛", "除去",
    "チャペ", "アペ", "カラ", "キナ", "ララ", "トゥスケ", "ミョーホントゥスケ", "ウィスペ", "ケスィ", "スィスゥパ",
    "オレモー", "おれもー", "オーイング", "ガチ恋", "せーの", "せーのっ", "ハイハイ", "はいはい",
    "イェッタイガー", "イエッタイガー", "ワオ部",
    # Common musical / vocal syllables or retained hooks
    "ららら", "ラララ", "るるる", "ルルル", "ぱっぱ", "パッパ", "らんらん", "ランラン",
    "の", "っ", "ー", "〜", "・",
}

# Known stage/track cue words inside parentheses (not twist remarks)
STAGE_CUE_KEYWORDS = {
    "全員", "all", "chorus", "solo", "rap", "セリフ", "間奏", "合いの手", "コーラス", "ユニゾン",
    "2x", "x2", "repeat",
}


def strip_lrc_timestamps(line: str) -> Tuple[List[str], str]:
    ts = LRC_TS_RE.findall(line)
    body = LRC_TS_RE.sub("", line).strip()
    return ts, body


def is_section_or_meta(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if LRC_META_RE.match(s):
        return True
    _, body = strip_lrc_timestamps(s)
    if not body:
        return True
    if SECTION_TAG_RE.match(body):
        return True
    return False


def effective_char_len(text: str) -> int:
    # Remove whitespace and common punctuation for fairer length comparison
    cleaned = re.sub(r"[\s\u3000.,!?。，！？、・「」『』（）()\[\]…—\-~～♪♡☆]", "", text)
    return len(cleaned)


def check_kana_residue(zh_text: str, whitelist: set) -> List[str]:
    found = []
    for m in KANA_RUN_RE.finditer(zh_text):
        token = m.group(0)
        if token in whitelist:
            continue
        # Allow pure prolonged sound mark or single punctuation-like kana if whitelisted
        if set(token) <= {"ー", "・"}:
            continue
        found.append(token)
    return found


def has_twist_remark(jp_text: str) -> List[str]:
    hits = []
    for content in PAREN_CONTENT_RE.findall(jp_text):
        c = content.strip()
        if c in JP_TWIST_REMARKS:
            hits.append(c)
    return hits


def is_ruby_paren(jp_text: str) -> bool:
    """Detect inline furigana/ateji like 情熱(ジブン) or 物語(ストーリー)."""
    return bool(re.search(r"[\u4E00-\u9FFF][（(][\u3040-\u30FFa-zA-Z]+[）)]", jp_text))


def check_parentheses(jp_text: str, zh_text: str, line_ref: str, errors: List[str], warns: List[str]) -> None:
    twists = has_twist_remark(jp_text)
    zh_parens = PAREN_CONTENT_RE.findall(zh_text)
    jp_parens = PAREN_CONTENT_RE.findall(jp_text)

    # 1. Check missing translation of twist remarks like （嘘）, （笑）
    for tw in twists:
        if not zh_parens:
            errors.append(
                f"{line_ref}: 原文含括号吐槽「（{tw}）」，但中文行未保留括号或疑似漏译 -> {zh_text}"
            )
        else:
            # Check if untranslated Japanese twist leaked directly
            for zp in zh_parens:
                if zp.strip() in {"嘘", "うそ", "ウソ", "わら"}:
                    errors.append(
                        f"{line_ref}: 括号吐槽「（{zp}）」未译为中文 -> {zh_text}"
                    )

    # 2. Check disallowed explanatory parentheses added inside Chinese line
    # If JP has no parentheses (or only inline ruby like 情熱(ジブン)), ZH should not introduce parentheses
    non_ruby_jp_parens = []
    if jp_parens:
        # Remove inline ruby occurrences before counting structural parentheses
        without_ruby = re.sub(r"([\u4E00-\u9FFF])[（(][\u3040-\u30FFa-zA-Z]+[）)]", r"\1", jp_text)
        non_ruby_jp_parens = [
            p for p in PAREN_CONTENT_RE.findall(without_ruby)
            if p.strip().lower() not in STAGE_CUE_KEYWORDS
        ]

    if zh_parens and not non_ruby_jp_parens:
        errors.append(
            f"{line_ref}: 原文无对应结构括号，中文行违规夹带括号解释「{zh_parens}」 -> {zh_text}"
        )


def parse_bilingual_blocks(lines: List[str]) -> Tuple[List[Tuple[int, str, int, str]], List[str]]:
    """
    Parse bilingual text format:
      JP line
      ZH line
      <blank line>
    Section tags on their own line are skipped.
    Returns (pairs, alignment_errors).
    """
    pairs = []
    errors = []
    n = len(lines)
    i = 0
    while i < n:
        raw = lines[i].rstrip("\r\n")
        s = raw.strip()
        if not s or is_section_or_meta(s):
            i += 1
            continue

        # Collect consecutive non-empty, non-section lines as a block
        block = []
        while i < n:
            cur = lines[i].rstrip("\r\n")
            cs = cur.strip()
            if not cs or is_section_or_meta(cs):
                break
            block.append((i + 1, cs))
            i += 1

        if len(block) == 2:
            pairs.append((block[0][0], block[0][1], block[1][0], block[1][1]))
        elif len(block) % 2 == 0:
            # Multiple pairs jammed without blank line separation
            errors.append(
                f"第 {block[0][0]}–{block[-1][0]} 行: 多组双语行未用空行分隔（共 {len(block)} 行连在一起）"
            )
            for k in range(0, len(block), 2):
                pairs.append((block[k][0], block[k][1], block[k + 1][0], block[k + 1][1]))
        else:
            errors.append(
                f"第 {block[0][0]}–{block[-1][0]} 行: 块内行数为奇数（{len(block)} 行），无法 1:1 日中配对 -> {block[0][1]}"
            )
    return pairs, errors


def parse_lrc_bilingual(lines: List[str]) -> Tuple[List[Tuple[int, str, int, str]], List[str], List[str]]:
    """
    Parse bilingual LRC where each lyric line has [mm:ss.xx] JP followed by [mm:ss.xx] ZH
    (with optional blank lines between pairs).
    Also supports Chinese-only LRC if no adjacent identical timestamps exist.
    Returns (pairs, timestamps_seq, errors).
    """
    errors = []
    lyric_entries = []
    for idx, raw in enumerate(lines, 1):
        s = raw.strip()
        if not s or LRC_META_RE.match(s):
            continue
        ts, body = strip_lrc_timestamps(s)
        if not ts:
            if is_section_or_meta(s):
                continue
            errors.append(f"第 {idx} 行: LRC 模式下缺少时间戳 -> {s}")
            continue
        if not body:
            continue
        lyric_entries.append((idx, ts, body))

    # Group consecutive entries with identical timestamp lists as bilingual pairs
    pairs = []
    ts_seq = []
    i = 0
    while i < len(lyric_entries):
        idx1, ts1, body1 = lyric_entries[i]
        if i + 1 < len(lyric_entries) and lyric_entries[i + 1][1] == ts1:
            idx2, ts2, body2 = lyric_entries[i + 1]
            pairs.append((idx1, body1, idx2, body2))
            ts_seq.append(",".join(ts1))
            i += 2
        else:
            # Could be Chinese-only LRC or misaligned bilingual LRC
            ts_seq.append(",".join(ts1))
            pairs.append((idx1, "", idx1, body1))
            i += 1
    return pairs, ts_seq, errors


def extract_source_lines(source_lines: List[str], mode: str) -> Tuple[List[str], List[str]]:
    bodies = []
    ts_seq = []
    for raw in source_lines:
        s = raw.strip()
        if not s or LRC_META_RE.match(s):
            continue
        if mode == "lrc":
            ts, body = strip_lrc_timestamps(s)
            if ts and body:
                ts_seq.append(",".join(ts))
                bodies.append(body)
        else:
            if is_section_or_meta(s):
                continue
            bodies.append(s)
    return bodies, ts_seq


def detect_mode(lines: List[str], requested: str) -> str:
    if requested != "auto":
        return requested
    ts_hits = sum(1 for ln in lines if LRC_TS_RE.search(ln))
    return "lrc" if ts_hits >= 2 else "bilingual"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic mechanical quality checker for jp-lyrics-idol output."
    )
    parser.add_argument("target", help="Path to translated lyrics file (.txt or .lrc)")
    parser.add_argument("--source", help="Optional original Japanese lyrics file for 1:1 & timestamp verification")
    parser.add_argument("--mode", choices=["auto", "bilingual", "lrc"], default="auto", help="Check mode")
    parser.add_argument("--ratio", type=float, default=1.35, help="Max ZH/JP char ratio before prose-bloat warning")
    parser.add_argument("--allow", nargs="*", default=[], help="Extra allowed kana tokens in Chinese lines")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as errors (exit code 1)")
    args = parser.parse_args()

    target_path = Path(args.target)
    if not target_path.exists():
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        return 1

    target_lines = target_path.read_text(encoding="utf-8").splitlines()
    mode = detect_mode(target_lines, args.mode)
    whitelist = set(DEFAULT_KANA_WHITELIST) | set(args.allow)

    errors: List[str] = []
    warns: List[str] = []

    if mode == "lrc":
        pairs, out_ts_seq, parse_errs = parse_lrc_bilingual(target_lines)
        errors.extend(parse_errs)
    else:
        pairs, parse_errs = parse_bilingual_blocks(target_lines)
        out_ts_seq = []
        errors.extend(parse_errs)

    # Compare against --source if provided
    if args.source:
        src_path = Path(args.source)
        if not src_path.exists():
            print(f"[ERROR] Source file not found: {src_path}", file=sys.stderr)
            return 1
        src_lines = src_path.read_text(encoding="utf-8").splitlines()
        src_bodies, src_ts_seq = extract_source_lines(src_lines, mode)

        if mode == "lrc":
            if out_ts_seq != src_ts_seq:
                errors.append(
                    f"LRC 时间戳序列与原输入不一致：原文 {len(src_ts_seq)} 条，译稿 {len(out_ts_seq)} 条"
                )
                for idx, (st, ot) in enumerate(zip(src_ts_seq, out_ts_seq), 1):
                    if st != ot:
                        errors.append(f"  首个时间戳偏差在第 {idx} 句：原文 [{st}] vs 译稿 [{ot}]")
                        break
        else:
            if len(pairs) != len(src_bodies):
                errors.append(
                    f"双语行数与原文不匹配：原文 {len(src_bodies)} 行，译稿 {len(pairs)} 组"
                )
            else:
                for idx, (src_jp, pair) in enumerate(zip(src_bodies, pairs), 1):
                    if src_jp != pair[1]:
                        errors.append(
                            f"第 {pair[0]} 行（第 {idx} 组）日文原行被改动：\n  原文: {src_jp}\n  译稿: {pair[1]}"
                        )

    # Per-pair content checks
    for jp_ln, jp_text, zh_ln, zh_text in pairs:
        ref = f"第 {zh_ln} 行"

        # If JP is empty (e.g. Chinese-only LRC), only run kana check
        kana_hits = check_kana_residue(zh_text, whitelist)
        if kana_hits:
            errors.append(f"{ref}: 中文行疑似残留假名 {kana_hits} -> {zh_text}")

        if jp_text:
            # Check parentheses rules
            check_parentheses(jp_text, zh_text, ref, errors, warns)

            # Check length ratio (prose-bloat warning)
            jp_len = effective_char_len(jp_text)
            zh_len = effective_char_len(zh_text)
            # Only trigger when JP has meaningful length (>= 4) and ZH exceeds threshold & adds > 3 chars
            if jp_len >= 4 and zh_len > jp_len * args.ratio and (zh_len - jp_len) > 3:
                ratio_val = zh_len / jp_len
                warns.append(
                    f"{ref}: 散文化预警（中文 {zh_len} 字 / 日文 {jp_len} 字 = {ratio_val:.2f}x > {args.ratio:.2f}x）\n"
                    f"  JP: {jp_text}\n  ZH: {zh_text}"
                )

    # Print summary
    print(f"=== jp-lyrics-idol check_lyrics ({mode} mode, {len(pairs)} pairs) ===")
    if errors:
        print(f"\n[ERRORS: {len(errors)}]")
        for e in errors:
            print(f"  - {e}")
    if warns:
        print(f"\n[WARNINGS: {len(warns)}]")
        for w in warns:
            print(f"  - {w}")
    if not errors and not warns:
        print("PASS: All checks passed with 0 errors and 0 warnings.")
    elif not errors:
        print("\nPASS (with warnings): 0 errors.")

    if errors or (args.strict and warns):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
