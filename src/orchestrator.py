# -*- coding: utf-8 -*-
"""
Novel Speaker V5 - Evidence-first multi-agent annotation system.

Usage:
    python src/orchestrator.py --count 50
    python src/orchestrator.py --count 10 --validate
    python src/orchestrator.py --reset
    python src/orchestrator.py --count 1349
"""

import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

import os
import re
import json
import argparse
import time
from datetime import datetime
from collections import Counter

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)

CONFIG_PATH = os.path.join(ROOT_DIR, "config", "ip_config")
OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_MODEL = "qwen3:32b"
if os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("OLLAMA_BASE_URL="):
                OLLAMA_BASE_URL = line.split("=", 1)[1]
            elif line.startswith("OLLAMA_MODEL="):
                OLLAMA_MODEL = line.split("=", 1)[1]

NOVEL_PATH = os.path.join(ROOT_DIR, "data", "novel.txt")
LABELED_PATH = os.path.join(ROOT_DIR, "data", "labeled.txt")
ANSWERS_PATH = os.path.join(ROOT_DIR, "data", "answers.txt")
LOG_PATH = os.path.join(ROOT_DIR, "data", "label_log.jsonl")
VAULT_PATH = os.path.join(ROOT_DIR, "data", "evidence_vault.json")

CONTEXT_WINDOW = 40
TOKEN_BUDGET = 15000
MAX_TOOL_ROUNDS = 5
SHORT_MEM_ROUNDS = 20

TEMP_NAMES = {"少女", "女孩", "姑娘", "少年", "老人", "老者", "小的", "男子"}


# ============================================================
# Novel reading utilities
# ============================================================

_novel_cache = None

def _get_novel_lines():
    global _novel_cache
    if _novel_cache is None:
        with open(NOVEL_PATH, "r", encoding="utf-8") as f:
            _novel_cache = f.readlines()
    return _novel_cache

def get_narrative_before(line_num, max_lines=5):
    """Extract narrative (non-dialogue) lines immediately before a given line."""
    lines = _get_novel_lines()
    narrative = []
    for i in range(line_num - 2, max(-1, line_num - 2 - max_lines), -1):
        if i < 0:
            break
        text = lines[i].rstrip()
        if "「" in text:
            break
        if text.strip():
            narrative.insert(0, text.strip())
    return " | ".join(narrative) if narrative else ""

def detect_rapid_exchange(short_mem, min_length=3):
    """Check if ShortMem shows alternating speakers pattern."""
    return short_mem.detect_rapid_exchange(min_length)

def read_novel_lines(start, count):
    lines = _get_novel_lines()
    result = []
    for i in range(start - 1, min(start - 1 + count, len(lines))):
        result.append(f"{i+1}: {lines[i].rstrip()}")
    return "\n".join(result)

def search_novel(keyword, context_lines=1):
    lines = _get_novel_lines()
    results = []
    for i, line in enumerate(lines):
        if keyword in line:
            ctx_start = max(0, i - context_lines)
            ctx_end = min(len(lines), i + context_lines + 1)
            block = []
            for j in range(ctx_start, ctx_end):
                marker = ">>>" if j == i else "   "
                block.append(f"{marker}{j+1}: {lines[j].rstrip()}")
            results.append("\n".join(block))
    return "\n---\n".join(results) if results else f"(No matches for '{keyword}')"

def deep_search_identity(temp_name, around_line, search_forward=200, search_backward=100):
    lines = _get_novel_lines()
    start = max(0, around_line - 1 - search_backward)
    end = min(len(lines), around_line - 1 + search_forward)
    intro_patterns = ["我叫", "咱是", "我是", "名字是", "吾乃", "咱的名字是", "名は"]

    results = []
    results.append(f"=== Deep identity search for '{temp_name}' around L{around_line} ===")
    results.append(f"Search range: L{start+1} to L{end} ({end-start} lines)\n")

    intro_matches = []
    for i in range(start, end):
        line_text = lines[i]
        for pat in intro_patterns:
            if pat in line_text:
                intro_matches.append((i + 1, line_text.strip()))

    if intro_matches:
        results.append(f"--- Self-introduction patterns found ({len(intro_matches)} matches) ---")
        for ln, text in intro_matches:
            rel = ">" if abs(ln - around_line) < 50 else " "
            results.append(f"  {rel}L{ln}: {text[:100]}")

    temp_matches = []
    for i in range(start, end):
        if temp_name in lines[i]:
            temp_matches.append((i + 1, lines[i].strip()))

    if temp_matches:
        results.append(f"\n--- '{temp_name}' occurrences ({len(temp_matches)} matches) ---")
        for ln, text in temp_matches[:15]:
            rel = ">>>" if ln == around_line else "  "
            results.append(f"  {rel}L{ln}: {text[:100]}")
        if len(temp_matches) > 15:
            results.append(f"  ... and {len(temp_matches) - 15} more")

    if not intro_matches and not temp_matches:
        results.append("(No relevant matches found in search range)")

    return "\n".join(results)

def find_all_references(name, max_results=10):
    lines = _get_novel_lines()
    results = []
    count = 0
    for i, line in enumerate(lines):
        if name in line:
            ctx_start = max(0, i - 1)
            ctx_end = min(len(lines), i + 2)
            block = []
            for j in range(ctx_start, ctx_end):
                marker = ">>>" if j == i else "   "
                block.append(f"{marker}{j+1}: {lines[j].rstrip()}")
            results.append("\n".join(block))
            count += 1
            if count >= max_results:
                break
    return "\n---\n".join(results) if results else f"(No references to '{name}')"


# ============================================================
# Dialogue utilities
# ============================================================

def get_dialogue_list():
    with open(NOVEL_PATH, "r", encoding="utf-8") as f:
        content = f.read()
    dialogues = []
    for line_num, line in enumerate(content.split("\n"), start=1):
        matches = re.findall(r"「([^」]+)」", line)
        for dialogue in matches:
            dialogues.append((line_num, dialogue))
    return dialogues

def get_labeled_count():
    if not os.path.exists(LABELED_PATH):
        return 0
    with open(LABELED_PATH, "r", encoding="utf-8") as f:
        return len([l for l in f if l.strip()])

def write_label(name):
    with open(LABELED_PATH, "a", encoding="utf-8") as f:
        f.write(name + "\n")

def build_context_index(line_num, context_window=40):
    """Build an abstract index of the novel around target line (no full text).
    This forces the Labeler to use read_novel_lines to see actual content."""
    lines = _get_novel_lines()
    start = max(1, line_num - context_window)
    end = min(len(lines), line_num + context_window)
    result = []
    result.append(f"[Novel Map near L{line_num} (read full text with read_novel_lines)]")
    result.append(f"  Legend: -> = target  [D] = has dialogue  [N] = narrative")

    last_type = None
    block_start = None
    block_lines = []

    for i in range(start - 1, end):
        ln = i + 1
        text = lines[i].rstrip()
        has_dialogue = "「" in text
        line_type = "D" if has_dialogue else "N"

        if line_type == "D":
            if last_type == "N" and block_start is not None:
                result.append(f"     L{block_start}-L{ln-1} [N] ({len(block_lines)} lines)")
            marker = "->" if ln == line_num else "  "
            dlg = re.search(r"「([^」]+)」", text)
            dlg_text = dlg.group(1)[:40] + "..." if dlg and len(dlg.group(1)) > 40 else (dlg.group(1) if dlg else "")
            result.append(f"  {marker}L{ln} [D] 「{dlg_text}」")
            last_type = "D"
            block_start = None
            block_lines = []
        else:
            if last_type != "N":
                if block_start is not None:
                    result.append(f"     L{block_start}-L{ln-1} [N] ({len(block_lines)} lines of narrative)")
                block_start = ln
                block_lines = []
            block_lines.append(text)
            last_type = "N"

    if block_start is not None and block_lines:
        result.append(f"     L{block_start}-L{min(len(lines), end)} [N] ({len(block_lines)} lines)")

    return "\n".join(result)


# ============================================================
# Validation
# ============================================================

def validate(labels_path=LABELED_PATH, answers_path=ANSWERS_PATH):
    if not os.path.exists(labels_path):
        print("labeled.txt not found")
        return 0, 0, 0

    with open(labels_path, "r", encoding="utf-8") as f:
        labeled = [line.strip() for line in f.readlines() if line.strip()]

    with open(answers_path, "r", encoding="utf-8") as f:
        answer_lines = f.readlines()

    answers = []
    answer_line_nums = []
    for i, line in enumerate(answer_lines):
        match = re.search(r"【([^】]+)】", line)
        if match:
            answers.append(match.group(1))
            answer_line_nums.append(i + 1)

    total = min(len(labeled), len(answers))
    correct = 0
    wrong = []

    for i in range(total):
        label = labeled[i]
        answer = answers[i]
        acceptable = answer.split("|")
        label_parts = label.split("|")
        if any(part in acceptable for part in label_parts):
            correct += 1
        else:
            wrong.append({
                "idx": i + 1,
                "answer_line": answer_line_nums[i] if i < len(answer_line_nums) else "?",
                "expected": answer,
                "got": label,
            })

    accuracy = correct / total * 100 if total > 0 else 0
    print(f"\n{'='*60}")
    print(f"  Validation Report")
    print(f"{'='*60}")
    print(f"  Total dialogues: {total}")
    print(f"  Correct:         {correct}")
    print(f"  Wrong:           {len(wrong)}")
    print(f"  Accuracy:        {accuracy:.1f}%")

    if wrong:
        pats = Counter()
        for w in wrong:
            pats[f"{w['expected']} -> {w['got']}"] += 1
        print(f"\n  Error patterns (top 15):")
        for pat, cnt in pats.most_common(15):
            print(f"    x{cnt:>3}  {pat}")

        print(f"\n  Error details (first 30):")
        for w in wrong[:30]:
            print(f"    #{w['idx']} (novel L{w['answer_line']}): expected={w['expected']} | got={w['got']}")

    return total, correct, len(wrong)


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="Novel Speaker V5 - Evidence-first multi-agent annotation")
    parser.add_argument("--count", type=int, default=1, help="Number of dialogues to annotate")
    parser.add_argument("--start", type=int, default=0, help="Start from dialogue index (0=resume)")
    parser.add_argument("--reset", action="store_true", help="Reset all state before starting")
    parser.add_argument("--validate", action="store_true", help="Run validation after annotation")
    parser.add_argument("--quiet", action="store_true", help="Quiet mode (progress bar only)")
    args = parser.parse_args()

    from model_client import ModelClient, TokenTracker
    from labeler import LabelerAgent
    from search_agent import SearchAgent
    from evidence_vault import EvidenceVault
    from short_mem import ShortMem

    print("=" * 60)
    print("  Novel Speaker V5 - Evidence-First Annotation")
    print(f"  Model: {OLLAMA_MODEL}")
    print(f"  Server: {OLLAMA_BASE_URL}")
    print(f"  Context window: {CONTEXT_WINDOW}")
    print(f"  Token budget: {TOKEN_BUDGET}")
    print(f"  Max tool rounds: {MAX_TOOL_ROUNDS}")
    print("=" * 60)

    if args.reset:
        print("  Resetting all state...")
        for p in [LABELED_PATH, LOG_PATH, VAULT_PATH]:
            if os.path.exists(p):
                os.remove(p)
        print("  State cleared. Starting fresh.")

    dialogues = get_dialogue_list()
    labeled_count = get_labeled_count()
    total_dialogues = len(dialogues)

    print(f"\n  Total dialogues: {total_dialogues}")
    print(f"  Already labeled: {labeled_count}")
    print(f"  Remaining: {total_dialogues - labeled_count}")

    start_idx = args.start if args.start > 0 else labeled_count
    end_idx = min(start_idx + args.count, total_dialogues)
    actual_count = end_idx - start_idx

    if start_idx >= total_dialogues:
        print("\n  All dialogues annotated!")
        return

    print(f"  This run: #{start_idx+1} to #{end_idx} ({actual_count} dialogues)\n")

    model_client = ModelClient(OLLAMA_BASE_URL, OLLAMA_MODEL, timeout=300)
    vault = EvidenceVault(VAULT_PATH)
    short_mem = ShortMem(SHORT_MEM_ROUNDS)
    labeler = LabelerAgent(model_client, read_novel_lines, search_novel)
    search_agent = SearchAgent(model_client, read_novel_lines, deep_search_identity, find_all_references)
    tracker = TokenTracker()

    start_time = time.time()
    total_tokens = 0
    search_agent_triggers = 0
    corrections = 0

    for batch_idx in range(actual_count):
        idx = start_idx + batch_idx
        line_num, dialogue = dialogues[idx]
        round_record = tracker.new_round(batch_idx + 1, line_num, dialogue)

        is_quiet = args.quiet or actual_count > 20

        if not is_quiet:
            print(f"\n{'─'*60}")
            print(f"  Round {batch_idx+1}/{actual_count} | L{line_num}「{dialogue[:50]}{'...' if len(dialogue)>50 else ''}」")
            print(f"{'─'*60}")

        # 1. Build context (abstract index, forces tool use for full text)
        context_text = build_context_index(line_num, CONTEXT_WINDOW)

        # 2. Get evidence and memory
        evidence_text = vault.get_state_text(current_line=line_num)

        # 2a. Detect rapid exchange for extra warning
        is_rapid = detect_rapid_exchange(short_mem)
        if is_rapid and not is_quiet:
            print(f"    [Rapid exchange detected, last {min(short_mem.max_rounds, 6)} dialogues alternate]")

        # 2b. Get narrative context before this dialogue (for ShortMem + rapid exchange awareness)
        narr_before = get_narrative_before(line_num)

        # 2c. Build enhanced ShortMem with rapid-exchange flag
        short_mem_text = short_mem.get_summary()
        if is_rapid:
            short_mem_text += ("\n\n⚠️ RAPID EXCHANGE: The last several dialogues alternate between two speakers. "
                               "Rule #1 (narrative attribution) takes priority over Rule #3 (alternation). "
                               "Read 3-5 lines before the target to check for 'XX说/XX道/XX回答' attribution.")

        # 3. Call Labeler
        speaker, reason, discovery, pec, ec, tool_log = labeler.label(
            line_num, dialogue, evidence_text, short_mem_text, context_text,
            max_tool_rounds=MAX_TOOL_ROUNDS, token_budget=TOKEN_BUDGET, quiet=is_quiet
        )
        total_tokens += pec + ec
        tracker.log_agent(round_record, "Labeler",
                          f"L{line_num}「{dialogue[:30]}」",
                          f"answer={speaker}\nreason={reason[:100]}",
                          pec, ec, tool_calls_detail=tool_log)

        # 4. Check if SearchAgent needed
        corrected = False
        if speaker in TEMP_NAMES:
            if not is_quiet:
                print(f"\n  Temporary name detected: '{speaker}' -> triggering SearchAgent...")
            search_agent_triggers += 1

            search_result, s_pec, s_ec, s_tool_log = search_agent.investigate(
                speaker, line_num, max_tool_rounds=4, quiet=is_quiet
            )
            total_tokens += s_pec + s_ec
            tracker.log_agent(round_record, "SearchAgent",
                              f"Investigate '{speaker}' near L{line_num}",
                              json.dumps(search_result, ensure_ascii=False)[:300],
                              s_pec, s_ec, tool_calls_detail=s_tool_log)

            if search_result["found"] and search_result["character"]:
                character = search_result["character"]
                aliases = search_result.get("aliases", [])
                evidence_list = search_result.get("evidence", [])
                status = search_result.get("status", "candidate")
                intro_line = search_result.get("introduction_line")

                vault.add_evidence(character, aliases, evidence_list, status, intro_line)
                if not is_quiet:
                    print(f"  SearchAgent found: '{character}' ({status})")

                if status == "verified":
                    old_speaker = speaker
                    speaker = character
                    corrected = True
                    corrections += 1
                    if not is_quiet:
                        print(f"  Label corrected: '{old_speaker}' -> '{character}'")
            else:
                if not is_quiet:
                    print(f"  SearchAgent: no identity found for '{speaker}'")

        # 5. Update EvidenceVault last_seen
        if speaker and speaker != "非人物发声":
            vault.update_last_seen(speaker, line_num)

        # 6. Normalize names (e.g. full name → canonical short name)
        NAME_NORMALIZE = {"克拉福", "克拉福·罗伦斯", "克拉福•罗伦斯", "马贺特行长"}
        if speaker in NAME_NORMALIZE:
            speaker = "罗伦斯"

        # 7. Fallback for empty speaker
        if not speaker:
            speaker = "?"

        # 7. Write to labeled.txt
        write_label(speaker)

        # 7. Update ShortMem (with narrative context)
        short_mem.add(line_num, dialogue, speaker, narrative_before=narr_before)

        # 8. Record result
        tracker.set_result(round_record, speaker, reason, discovery, corrected=corrected)

        # 9. Save vault periodically
        if batch_idx % 50 == 0:
            vault.save()

        # Progress
        done = batch_idx + 1
        elapsed = time.time() - start_time
        avg_sec = elapsed / done
        remaining_sec = avg_sec * (actual_count - done)

        if is_quiet:
            progress_bar = f"[{'#' * (done * 20 // actual_count):20s}]"
            line = (f"\r  {done:>4d}/{actual_count:<4d} {progress_bar} "
                    f"L{line_num:<5d} -> {speaker:<10s} "
                    f"tokens={total_tokens:>8d} "
                    f"avg={avg_sec:.0f}s "
                    f"elapsed={_fmt_time(elapsed)} "
                    f"remaining={_fmt_time(remaining_sec)}")
            sys.stdout.write(line)
            sys.stdout.flush()
        else:
            print(f"\n  [{done}/{actual_count}] L{line_num} -> {speaker:<10s} | "
                  f"tokens={total_tokens:>8d} avg={avg_sec:.0f}s "
                  f"elapsed={_fmt_time(elapsed)} remaining={_fmt_time(remaining_sec)}")

    if args.quiet or actual_count > 20:
        print()

    # Finalize
    vault.save()
    tracker.save_log(LOG_PATH)
    tracker.print_summary()

    print(f"  SearchAgent triggers: {search_agent_triggers}")
    print(f"  Corrections:          {corrections}")
    print(f"  Log: {LOG_PATH}")
    print(f"  Evidence vault: {VAULT_PATH}")

    if args.validate:
        validate()

    print()


def _fmt_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}h{m:02d}m"
    return f"{m}m{s:02d}s"


if __name__ == "__main__":
    main()
