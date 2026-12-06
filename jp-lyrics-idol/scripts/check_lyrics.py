#!/usr/bin/env python3
"""
Deterministic quality checker & symbol aligner for jp-lyrics-idol translations
(zero third-party dependencies).

Checks:
1. Strict 1:1 line alignment in bilingual mode (and optional comparison against --source).
2. Exact .lrc timestamp sequence match (including multi-timestamp lines).
3. Unexpected hiragana/katakana residue in Chinese lines (with whitelist for common Call/MIX & onomatopoeia).
4. Missing translation of Japanese parenthetical meta-remarks (e.g., （嘘）, （笑）) and disallowed explanatory parentheses added inside Chinese lines.
5. Symbol alignment between Japanese and Chinese lines:
   - Decorative/mood symbols (♡ ♥ ☆ ★ ♪ ♫) must be preserved.
   - Quote styles (「」 / 『』) and structural parentheses style (（） vs ()) should match JP.
   - Trailing punctuation / combo marks (!, ！, ?, ？, !?, ！？, !!, ！！, 〜) should match JP.
     Ellipsis variants (…, ……, ..., 、、、, ,,,) are treated as equivalent, and 〜 / ~ / ～ are treated as equivalent.
     An ellipsis that exists only on the Chinese side is a WARN and is never auto-deleted.
     Use --no-punct-check to skip this check (e.g. after cross-line reordering).
6. Prose-bloat warning when Chinese line length exceeds 1.35x Japanese line length.

Optional auto-fix:
  --fix-symbols [--in-place | --out <path>]
  Aligns quote styles, trailing punctuation/combo marks, and missing trailing decorative symbols
  in Chinese lines to match their paired Japanese lines, then automatically re-runs the full check.

Exit codes:
  0: No ERRORs (may contain WARNs unless --strict is set).
  1: One or more ERRORs found (or WARNs under --strict).
"""

import argparse
import re
import sys
from collections import Counter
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
PAREN_CONTENT_RE = re.compile(r"[（(]([^（）()]+)[）)]")
INLINE_RUBY_RE = re.compile(r"([\u4E00-\u9FFF])[（(][\u3040-\u30FFa-zA-Z]+[）)]")

# Decorative symbols that must stay consistent between JP and ZH
DECOR_SYMBOLS = ("♡", "♥", "☆", "★", "♪", "♫")
TRAILING_PUNCT_RE = re.compile(r"([!！?？…\.。〜~♡♥☆★♪♫]+)$")
ELLIPSIS_ALT = r"(?:…+|‥+|\.{2,}|。{2,}|、{2,}|，{2,}|,{2,}|・{2,})"
TRAILING_STRONG_PUNCT_RE = re.compile(r"((?:[!！?？〜~～]|" + ELLIPSIS_ALT + r")+)$")
ELLIPSIS_RE = re.compile(ELLIPSIS_ALT)
WAVE_RE = re.compile(r"[〜~～]")

# Japanese parenthetical sarcasm / twist remarks that MUST be translated
JP_TWIST_REMARKS = {
    "嘘", "うそ", "ウソ", "笑", "わら", "草", "仮", "泣", "真顔", "照", "怒", "棒", "棒読み",
    "小声", "心の声", "本音", "建前", "たぶん", "多分", "たぶんね", "冗談", "なんちゃって",
}

# Whitelist of common Call/MIX, stage chants, and intentional kana kept in Chinese lines
DEFAULT_KANA_WHITELIST = {
    "うりゃおい", "うりゃ", "おい", "オイ", "ハイ", "はい", "フー", "ふー", "フッフー", "ふわふわ",
    "タイガー", "ファイヤー", "サイバー", "ファイバー", "ダイバー", "バイバー", "ジャージャー",
    "チャペ", "アペ", "カラ", "キナ", "ララ", "トゥスケ", "ミョーホントゥスケ", "ウィスペ", "ケスィ", "スィスゥパ",
    "オレモー", "おれもー", "オーイング", "ガチ恋", "せーの", "せーのっ", "ハイハイ", "はいはい",
    "イェッタイガー", "イエッタイガー", "ワオ部",
    "ららら", "ラララ", "るるる", "ルルル", "ぱっぱ", "パッパ", "らんらん", "ランラン",
    "の", "っ", "ー", "〜", "・",
}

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
    cleaned = re.sub(r"[\s\u3000.,!?。，！？、・「」『』（）()\[\]…—\-~～♪♫♡♥☆★]", "", text)
    return len(cleaned)


def check_kana_residue(zh_text: str, whitelist: set) -> List[str]:
    found = []
    for m in KANA_RUN_RE.finditer(zh_text):
        token = m.group(0)
        if token in whitelist:
            continue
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


def check_parentheses(jp_text: str, zh_text: str, line_ref: str, errors: List[str]) -> None:
    twists = has_twist_remark(jp_text)
    zh_parens = PAREN_CONTENT_RE.findall(zh_text)
    jp_parens = PAREN_CONTENT_RE.findall(jp_text)

    for tw in twists:
        if not zh_parens:
            errors.append(
                f"{line_ref}: 原文含括号吐槽「（{tw}）」，但中文行未保留括号或疑似漏译 -> {zh_text}"
            )
        else:
            for zp in zh_parens:
                if zp.strip() in {"嘘", "うそ", "ウソ", "わら"}:
                    errors.append(f"{line_ref}: 括号吐槽「（{zp}）」未译为中文 -> {zh_text}")

    non_ruby_jp_parens = []
    if jp_parens:
        without_ruby = INLINE_RUBY_RE.sub(r"\1", jp_text)
        non_ruby_jp_parens = [
            p for p in PAREN_CONTENT_RE.findall(without_ruby)
            if p.strip().lower() not in STAGE_CUE_KEYWORDS
        ]

    if zh_parens and not non_ruby_jp_parens:
        errors.append(
            f"{line_ref}: 原文无对应结构括号，中文行违规夹带括号解释「{zh_parens}」 -> {zh_text}"
        )


def extract_trailing_strong_punct(text: str) -> str:
    """Extract trailing !/?/.../~ marks ignoring trailing decorative symbols or closing quotes."""
    core = text.rstrip("」』”\"）)♡♥☆★♪♫ ")
    m = TRAILING_STRONG_PUNCT_RE.search(core)
    return m.group(1) if m else ""


def normalize_end(run: str) -> str:
    """Normalize equivalent trailing marks: all ellipsis variants -> '…', all wave dashes -> '〜'."""
    run = ELLIPSIS_RE.sub("…", run)
    run = WAVE_RE.sub("〜", run)
    return re.sub(r"…+", "…", run)


def render_end_for_zh(run: str) -> str:
    """Render a Japanese trailing run in Chinese convention (ellipsis -> ……, other marks unchanged)."""
    return ELLIPSIS_RE.sub("……", run)


def check_symbols(jp_text: str, zh_text: str, line_ref: str, errors: List[str], warns: List[str], punct_check: bool = True) -> None:
    # 1. Decorative symbols (♡ ♥ ☆ ★ ♪ ♫)
    jp_decor = Counter(ch for ch in jp_text if ch in DECOR_SYMBOLS)
    zh_decor = Counter(ch for ch in zh_text if ch in DECOR_SYMBOLS)
    if jp_decor != zh_decor:
        errors.append(
            f"{line_ref}: 装饰符号不一致（原文 {dict(jp_decor)} vs 中文 {dict(zh_decor)}）-> {zh_text}"
        )

    # 2. Quote styles (「」 / 『』)
    for open_q, close_q in [("「", "」"), ("『", "』")]:
        jp_cnt = jp_text.count(open_q)
        zh_cnt = zh_text.count(open_q)
        if jp_cnt > 0 and zh_cnt != jp_cnt:
            errors.append(
                f"{line_ref}: 引号形态未与原文对齐（原文含 {jp_cnt} 处 {open_q}{close_q}，中文含 {zh_cnt} 处）-> {zh_text}"
            )

    # 3. Trailing strong punctuation / combo marks (!, ！, ?, ？, !?, ！？, ..., …, ~, 〜)
    jp_end = extract_trailing_strong_punct(jp_text)
    zh_end = extract_trailing_strong_punct(zh_text)
    jp_n, zh_n = normalize_end(jp_end), normalize_end(zh_end)
    if punct_check and jp_n != zh_n:
        if not jp_n and zh_n == "…":
            warns.append(
                f"{line_ref}: 中文行句末多出省略号「{zh_end}」，原文无（可能是有意保留悬念，不自动删除）-> {zh_text}"
            )
        else:
            errors.append(
                f"{line_ref}: 句末符号未与原文对齐（原文「{jp_end or '无'}」vs 中文「{zh_end or '无'}」）-> {zh_text}"
            )

    # 4. Parentheses full-width vs half-width check (excluding inline ruby)
    jp_no_ruby = INLINE_RUBY_RE.sub(r"\1", jp_text)
    jp_full_p = jp_no_ruby.count("（")
    jp_half_p = jp_no_ruby.count("(")
    zh_full_p = zh_text.count("（")
    zh_half_p = zh_text.count("(")
    if (jp_full_p > 0 or jp_half_p > 0) and (zh_full_p + zh_half_p == jp_full_p + jp_half_p):
        if jp_full_p != zh_full_p or jp_half_p != zh_half_p:
            warns.append(
                f"{line_ref}: 括号全半角形态与原文不同（原文 全角{jp_full_p}/半角{jp_half_p} vs 中文 全角{zh_full_p}/半角{zh_half_p}）-> {zh_text}"
            )


def fix_zh_symbols(jp_text: str, zh_text: str, punct_check: bool = True) -> Tuple[str, List[str]]:
    """Deterministically align Chinese line symbols to match its paired Japanese line."""
    changes = []
    fixed = zh_text

    # 1. Align quotes 「」 / 『』 if JP uses them and ZH used “” or ""
    for open_q, close_q in [("「", "」"), ("『", "』")]:
        if open_q in jp_text and close_q in jp_text and open_q not in fixed:
            if "“" in fixed and "”" in fixed:
                fixed = fixed.replace("“", open_q).replace("”", close_q)
                changes.append(f"引号 “” -> {open_q}{close_q}")
            elif fixed.count('"') >= 2 and fixed.count('"') % 2 == 0:
                parts = fixed.split('"')
                rebuilt = []
                for idx, part in enumerate(parts):
                    rebuilt.append(part)
                    if idx < len(parts) - 1:
                        rebuilt.append(open_q if idx % 2 == 0 else close_q)
                fixed = "".join(rebuilt)
                changes.append(f'引号 "" -> {open_q}{close_q}')

    # 2. Align parentheses width when counts match (excluding inline ruby)
    jp_no_ruby = INLINE_RUBY_RE.sub(r"\1", jp_text)
    jp_full_p, jp_half_p = jp_no_ruby.count("（"), jp_no_ruby.count("(")
    zh_full_p, zh_half_p = fixed.count("（"), fixed.count("(")
    if (jp_full_p + jp_half_p) > 0 and (jp_full_p + jp_half_p) == (zh_full_p + zh_half_p):
        if jp_full_p > 0 and jp_half_p == 0 and zh_half_p > 0:
            fixed = fixed.replace("(", "（").replace(")", "）")
            changes.append("括号 () -> （）")
        elif jp_half_p > 0 and jp_full_p == 0 and zh_full_p > 0:
            fixed = fixed.replace("（", "(").replace("）", ")")
            changes.append("括号 （） -> ()")

    # 3. Align trailing strong punctuation (!, ！, ?, ？, !?, ！？, …, ..., 〜, ~)
    jp_end = extract_trailing_strong_punct(jp_text)
    zh_end = extract_trailing_strong_punct(fixed)
    jp_n, zh_n = normalize_end(jp_end), normalize_end(zh_end)
    # An ellipsis that exists only on the Chinese side is never auto-deleted (see check_symbols WARN).
    if punct_check and jp_n != zh_n and not (not jp_n and zh_n == "…"):
        # Preserve trailing closing quote / decorative symbols while replacing trailing strong punct
        m_tail = re.search(r"([」』”\"）)♡♥☆★♪♫ ]*)$", fixed)
        tail = m_tail.group(1) if m_tail else ""
        head = fixed[: len(fixed) - len(tail)] if tail else fixed
        head_stripped = TRAILING_STRONG_PUNCT_RE.sub("", head)
        new_end = render_end_for_zh(jp_end)
        fixed = head_stripped + new_end + tail
        changes.append(f"句末符号 「{zh_end or '无'}」 -> 「{new_end or '无'}」")

    # 4. Append missing trailing decorative symbols (♡ ♥ ☆ ★ ♪ ♫)
    for sym in DECOR_SYMBOLS:
        diff_cnt = jp_text.count(sym) - fixed.count(sym)
        if diff_cnt > 0:
            # If JP ends with sym (or sym before closing quote), place at matching end
            if fixed.endswith(("」", "』", "）", ")")):
                fixed = fixed[:-1] + (sym * diff_cnt) + fixed[-1]
            else:
                fixed = fixed + (sym * diff_cnt)
            changes.append(f"补齐装饰符 {sym * diff_cnt}")

    return fixed, changes


def parse_bilingual_blocks(lines: List[str]) -> Tuple[List[Tuple[int, str, int, str]], List[str]]:
    pairs = []
    errors = []
    n = len(lines)
    i = 0
    while i < n:
        s = lines[i].strip()
        if not s or is_section_or_meta(s):
            i += 1
            continue

        block = []
        while i < n:
            cs = lines[i].strip()
            if not cs or is_section_or_meta(cs):
                break
            block.append((i + 1, cs))
            i += 1

        if len(block) == 2:
            pairs.append((block[0][0], block[0][1], block[1][0], block[1][1]))
        elif len(block) % 2 == 0:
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


def run_check(
    target_lines: List[str],
    mode: str,
    whitelist: set,
    ratio: float,
    src_lines: Optional[List[str]] = None,
    punct_check: bool = True,
) -> Tuple[List[Tuple[int, str, int, str]], List[str], List[str]]:
    errors: List[str] = []
    warns: List[str] = []

    if mode == "lrc":
        pairs, out_ts_seq, parse_errs = parse_lrc_bilingual(target_lines)
        errors.extend(parse_errs)
    else:
        pairs, parse_errs = parse_bilingual_blocks(target_lines)
        out_ts_seq = []
        errors.extend(parse_errs)

    if src_lines is not None:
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

    for jp_ln, jp_text, zh_ln, zh_text in pairs:
        ref = f"第 {zh_ln} 行"

        kana_hits = check_kana_residue(zh_text, whitelist)
        if kana_hits:
            errors.append(f"{ref}: 中文行疑似残留假名 {kana_hits} -> {zh_text}")

        if jp_text:
            check_parentheses(jp_text, zh_text, ref, errors)
            check_symbols(jp_text, zh_text, ref, errors, warns, punct_check)
            if re.search(r"、\s*(?:可是|但是|不过|所以|然而)", zh_text):
                warns.append(
                    f"{ref}: 中文句中疑似照搬日文顿号「、」（转折/因果前请用逗号）-> {zh_text}"
                )

            jp_len = effective_char_len(jp_text)
            zh_len = effective_char_len(zh_text)
            if jp_len >= 4 and zh_len > jp_len * ratio and (zh_len - jp_len) > 3:
                ratio_val = zh_len / jp_len
                warns.append(
                    f"{ref}: 散文化预警（中文 {zh_len} 字 / 日文 {jp_len} 字 = {ratio_val:.2f}x > {ratio:.2f}x）\n"
                    f"  JP: {jp_text}\n  ZH: {zh_text}"
                )

    return pairs, errors, warns


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic quality checker & symbol aligner for jp-lyrics-idol output."
    )
    parser.add_argument("target", help="Path to translated lyrics file (.txt or .lrc)")
    parser.add_argument("--source", help="Optional original Japanese lyrics file for 1:1 & timestamp verification")
    parser.add_argument("--mode", choices=["auto", "bilingual", "lrc"], default="auto", help="Check mode")
    parser.add_argument("--ratio", type=float, default=1.35, help="Max ZH/JP char ratio before prose-bloat warning")
    parser.add_argument("--allow", nargs="*", default=[], help="Extra allowed kana tokens in Chinese lines")
    parser.add_argument("--fix-symbols", action="store_true", help="Auto-align Chinese symbols to match Japanese lines, then re-check")
    parser.add_argument("--in-place", action="store_true", help="Write --fix-symbols result back to target file")
    parser.add_argument("--out", help="Write --fix-symbols result to a new file path")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as errors (exit code 1)")
    parser.add_argument("--no-punct-check", action="store_true", help="Skip trailing-punctuation alignment (e.g. after cross-line reordering)")
    args = parser.parse_args()

    target_path = Path(args.target)
    if not target_path.exists():
        print(f"[ERROR] Target file not found: {target_path}", file=sys.stderr)
        return 1

    target_lines = target_path.read_text(encoding="utf-8").splitlines()
    mode = detect_mode(target_lines, args.mode)
    whitelist = set(DEFAULT_KANA_WHITELIST) | set(args.allow)

    src_lines = None
    if args.source:
        src_path = Path(args.source)
        if not src_path.exists():
            print(f"[ERROR] Source file not found: {src_path}", file=sys.stderr)
            return 1
        src_lines = src_path.read_text(encoding="utf-8").splitlines()

    # Optional auto-fix pass before final full check
    if args.fix_symbols:
        if mode == "lrc":
            pairs, _, _ = parse_lrc_bilingual(target_lines)
        else:
            pairs, _ = parse_bilingual_blocks(target_lines)

        fix_logs = []
        updated_lines = list(target_lines)
        for jp_ln, jp_text, zh_ln, zh_text in pairs:
            if not jp_text:
                continue
            fixed_body, changes = fix_zh_symbols(jp_text, zh_text, not args.no_punct_check)
            if changes:
                orig_raw = updated_lines[zh_ln - 1]
                if mode == "lrc":
                    ts, _ = strip_lrc_timestamps(orig_raw)
                    ts_prefix = "".join(f"[{t}]" for t in ts)
                    updated_lines[zh_ln - 1] = f"{ts_prefix}{fixed_body}"
                else:
                    updated_lines[zh_ln - 1] = fixed_body
                fix_logs.append(f"  - 第 {zh_ln} 行: {'; '.join(changes)} -> {fixed_body}")

        print(f"=== SYMBOL AUTO-FIX ({len(fix_logs)} lines updated) ===")
        for log in fix_logs:
            print(log)

        if args.in_place:
            target_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
            print(f"Written fixed output in-place to: {target_path}")
        elif args.out:
            out_path = Path(args.out)
            out_path.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
            print(f"Written fixed output to: {out_path}")

        target_lines = updated_lines
        print()

    # Final full quality check pass
    pairs, errors, warns = run_check(target_lines, mode, whitelist, args.ratio, src_lines, not args.no_punct_check)

    print(f"=== jp-lyrics-idol FINAL CHECK ({mode} mode, {len(pairs)} pairs) ===")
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
