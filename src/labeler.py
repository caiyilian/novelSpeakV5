import json
import re

TOOL_READ_NOVEL = {
    "type": "function",
    "function": {
        "name": "read_novel_lines",
        "description": "Read lines from novel.txt. Start is 1-based line number. Count is how many lines to read. Returns lines in 'line_number: content' format.",
        "parameters": {
            "type": "object",
            "properties": {
                "start": {"type": "integer", "description": "Starting line number (1-based)"},
                "count": {"type": "integer", "description": "Number of lines to read"}
            },
            "required": ["start", "count"]
        }
    }
}

TOOL_SEARCH_NOVEL = {
    "type": "function",
    "function": {
        "name": "search_novel",
        "description": "Search the novel for a keyword or phrase. Returns matching lines with surrounding context. Use this to find character names, identity clues, or specific references.",
        "parameters": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "The keyword or phrase to search for"},
                "context_lines": {"type": "integer", "description": "Number of context lines before and after each match (default: 1)"}
            },
            "required": ["keyword"]
        }
    }
}

LABELER_TOOLS = [TOOL_READ_NOVEL, TOOL_SEARCH_NOVEL]

SYSTEM_PROMPT = """You are a novel dialogue speaker labeler.

## CRITICAL: You MUST read the novel
The [Novel Map] below only shows LINE NUMBERS and dialogue previews. You MUST call read_novel_lines to see the actual text.

## Workflow
1. Call read_novel_lines to read lines around the target dialogue (±10-20 lines).
2. Find narrative markers: "XX说", "XX道", "XX回答", "XX开口", "XX问".
3. Check if the dialogue addresses someone by name: "XX先生" → speaker is NOT XX.
4. If uncertain, use a DESCRIPTIVE label (女孩/少年/男人/老者) instead of guessing.
5. After labeling, write <discovery> if you find new character evidence.

## Rules (in priority order, #1 is most important)

### Rule #1 — Narrative attribution is absolute
If the narrative lines immediately before the dialogue (within 3 lines) contain explicit attribution (e.g. "XX说道", "XX回答", "XX问", "XX开口说", "XX大喊"), the speaker IS XX. This overrides ALL other rules including alternation patterns. Read at least 10 lines before the target to check for attribution.

### Rule #2 — Name in dialogue
If the dialogue addresses someone by name (e.g. "XX先生", "XXさん"), the speaker is addressing XX, not BEING XX. The addressee is NOT the speaker.

### Rule #3 — Rapid exchange alternation (use ONLY when Rules #1-2 don't apply)
When two characters exchange short (< 40 chars) lines in quick succession AND there is no narrative attribution between them, speakers alternate each turn. IMPORTANT: This rule is a FALLBACK when narrative evidence is absent. Never let it override explicit narrative attribution.

### Rule #4 — When uncertain, describe don't guess
If you don't know who's speaking, use what the novel text calls them (女孩/少年/村民/骑士/男子) rather than assigning an existing character's name incorrectly. Descriptive labels trigger an automated identity search.

### Rule #5
Non-person sounds → 非人物发声. Crowds, groups → group name.

## Tools
- read_novel_lines(start, count): Read the novel. YOU MUST CALL THIS.
- search_novel(keyword, context_lines=1): Search for keywords.

## Output Format
<answer>speaker_name</answer>
<reason>Short reasoning in Chinese with line evidence</reason>
<discovery>(Optional) Identity evidence like "角色L42自我介绍为XX"</discovery>

Reference info below is for context only. Always verify against the novel text."""


class LabelerAgent:
    def __init__(self, model_client, read_novel_fn, search_novel_fn):
        self.model_client = model_client
        self.read_novel_fn = read_novel_fn
        self.search_novel_fn = search_novel_fn

    def label(self, line_num, dialogue, evidence_text, short_mem_text, context_text,
              max_tool_rounds=5, token_budget=15000, quiet=False):
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": self._build_prompt(line_num, dialogue, evidence_text, short_mem_text, context_text)}
        ]

        total_pec = 0
        total_ec = 0
        cumulative_tokens = 0
        tool_call_log = []
        final_text = ""

        for round_i in range(max_tool_rounds):
            text, pec, ec, tool_calls = self.model_client.chat(
                messages, tools=LABELER_TOOLS,
                label=f"Labeler-R{round_i+1}"
            )
            total_pec += pec
            total_ec += ec
            cumulative_tokens += pec + ec
            final_text = text

            if not tool_calls:
                break

            for tc in tool_calls:
                func = tc.get("function", {})
                raw_args = func.get("arguments", "{}")
                func_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                name = func.get("name", "")

                tool_call_log.append({
                    "round": round_i + 1,
                    "function": name,
                    "args": func_args,
                    "pec": pec,
                    "ec": ec
                })

            messages.append({"role": "assistant", "content": text, "tool_calls": tool_calls})

            for tc in tool_calls:
                func = tc.get("function", {})
                raw_args = func.get("arguments", "{}")
                func_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                name = func.get("name", "")

                if name == "read_novel_lines":
                    s = func_args.get("start", 1)
                    c = func_args.get("count", 10)
                    result = self.read_novel_fn(s, c)
                    if not quiet:
                        print(f"    [Labeler] read_novel_lines({s}-{s+c-1}) -> {len(result)} chars")
                    messages.append({"role": "tool", "content": result})
                elif name == "search_novel":
                    keyword = func_args.get("keyword", "")
                    ctx = func_args.get("context_lines", 1)
                    result = self.search_novel_fn(keyword, ctx)
                    if not quiet:
                        print(f"    [Labeler] search_novel('{keyword}', ctx={ctx}) -> {len(result)} chars")
                    messages.append({"role": "tool", "content": result})

            if cumulative_tokens >= token_budget:
                if not quiet:
                    print(f"    [Labeler] Token budget reached ({cumulative_tokens}), forcing final answer")
                messages.append({
                    "role": "user",
                    "content": "Token budget reached. Output your best answer with <answer> and <reason> tags."
                })
        else:
            if not quiet:
                print(f"    [Labeler] Max tool rounds reached ({max_tool_rounds})")

        speaker, reason, discovery = self._parse_response(final_text)
        return speaker, reason, discovery, total_pec, total_ec, tool_call_log

    def _parse_response(self, text):
        speaker = ""
        reason = ""
        discovery = None

        m = re.search(r"<answer>(.*?)</answer>", text, re.DOTALL)
        if m:
            raw = m.group(1).strip()
            speaker = self._clean_name(raw)

        m = re.search(r"<reason>(.*?)</reason>", text, re.DOTALL)
        if m:
            reason = m.group(1).strip()

        m = re.search(r"<discovery>(.*?)</discovery>", text, re.DOTALL)
        if m:
            discovery = m.group(1).strip()

        return speaker, reason, discovery

    def _clean_name(self, raw):
        cleaned = raw.strip()
        bad_patterns = ["--", "\u2014", "\u2013", "根据", "原文", "禁止", "错误示例"]
        for bp in bad_patterns:
            if bp in cleaned:
                parts = re.split(r'\s*[—\-–(（]', cleaned)
                if parts:
                    cleaned = parts[0].strip()
                break
        if len(cleaned) > 15:
            parts = re.split(r'\s*[—\-–(（]', cleaned)
            if parts:
                cleaned = parts[0].strip()
        if re.search(r"\s", cleaned):
            cleaned = cleaned.split()[0]
        return cleaned

    def _build_prompt(self, line_num, dialogue, evidence_text, short_mem_text, context_text):
        return f"""Annotate the speaker of this dialogue:

Line {line_num}: 「{dialogue}」

{evidence_text}

{short_mem_text}

{context_text}

Instructions:
1. Call read_novel_lines({max(1, line_num-10)}, 30) to see the target area.
2. If the dialogue names someone (e.g. "XX先生"), that person is being ADDRESSED, not speaking.
3. **Narrative attribution rule**: If the 1-3 lines before the dialogue say "XX说道/回答/问/开口", then the speaker IS XX. This is the strongest signal.
4. **Alternation is a fallback**: Only assume speakers alternate when there is NO narrative evidence between consecutive lines.
5. If unsure, describe rather than guess — use what the novel text calls the speaker."""
