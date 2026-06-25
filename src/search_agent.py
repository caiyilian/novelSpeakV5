import json
import re
import time

TOOL_READ_NOVEL = {
    "type": "function",
    "function": {
        "name": "read_novel_lines",
        "description": "Read lines from novel.txt. Start is 1-based. Count is how many lines to read.",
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

TOOL_DEEP_SEARCH = {
    "type": "function",
    "function": {
        "name": "deep_search_identity",
        "description": "Search for identity clues for a temporary character descriptor (like 女孩, 少年, 老人) near a given line. Looks for self-introduction patterns, name reveals, and character references.",
        "parameters": {
            "type": "object",
            "properties": {
                "temp_name": {"type": "string", "description": "The temporary descriptor to search for"},
                "around_line": {"type": "integer", "description": "The line number around which to search"},
                "search_forward": {"type": "integer", "description": "How many lines to search forward from around_line (default: 200)"},
                "search_backward": {"type": "integer", "description": "How many lines to search backward from around_line (default: 100)"}
            },
            "required": ["temp_name", "around_line"]
        }
    }
}

TOOL_FIND_REFS = {
    "type": "function",
    "function": {
        "name": "find_all_references",
        "description": "Find all occurrences of a character name in the novel, returning line numbers and surrounding context.",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "The character name to search for"},
                "max_results": {"type": "integer", "description": "Maximum number of results to return (default: 10)"}
            },
            "required": ["name"]
        }
    }
}

SEARCH_AGENT_TOOLS = [TOOL_READ_NOVEL, TOOL_DEEP_SEARCH, TOOL_FIND_REFS]

SYSTEM_PROMPT = """You are a novel identity investigator. Your job is to find the real identity of temporary character descriptors in a novel.

## Your task
When you receive a temporary/ambiguous character descriptor (like 女孩/少年/老人/姑娘/少女/男子), search the novel to find that character's actual name.

## Investigation Strategy
1. First, read the area around the target line to understand context.
2. Search for self-introduction patterns within ~200 lines forward:
   - "我叫XX", "咱是XX", "我是XX", "名字是XX", "吾乃XX", "咱的名字是"
3. Check if the temporary descriptor refers to a known character by matching context.
4. Look for nearby narrative that reveals the character's name.

## Output Format
Return a JSON object:
{
  "found": true/false,
  "character": "canonical_name",
  "aliases": ["alias1", "alias2"],
  "introduction_line": null or the line number where identity was revealed,
  "status": "verified" or "candidate",
  "evidence": [
    {"text": "the exact text with evidence", "line": line_number, "type": "self_intro" or "narrator"}
  ]
}

If not found, return:
{
  "found": false,
  "character": "",
  "evidence": []
}"""


class SearchAgent:
    def __init__(self, model_client, read_novel_fn, deep_search_fn, find_refs_fn):
        self.model_client = model_client
        self.read_novel_fn = read_novel_fn
        self.deep_search_fn = deep_search_fn
        self.find_refs_fn = find_refs_fn

    def investigate(self, temp_name, around_line, max_tool_rounds=4, quiet=False):
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": self._build_prompt(temp_name, around_line)}
        ]

        total_pec = 0
        total_ec = 0
        tool_call_log = []
        final_text = ""

        for round_i in range(max_tool_rounds):
            text, pec, ec, tool_calls = self.model_client.chat(
                messages, tools=SEARCH_AGENT_TOOLS,
                label=f"SearchAgent-R{round_i+1}"
            )
            total_pec += pec
            total_ec += ec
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
                        print(f"    [SearchAgent] read_novel_lines({s}-{s+c-1}) -> {len(result)} chars")
                    messages.append({"role": "tool", "content": result})
                elif name == "deep_search_identity":
                    tn = func_args.get("temp_name", temp_name)
                    al = func_args.get("around_line", around_line)
                    fwd = func_args.get("search_forward", 200)
                    bwd = func_args.get("search_backward", 100)
                    result = self.deep_search_fn(tn, al, fwd, bwd)
                    if not quiet:
                        print(f"    [SearchAgent] deep_search_identity('{tn}', around={al}, fwd={fwd}, bwd={bwd}) -> {len(result)} chars")
                    messages.append({"role": "tool", "content": result})
                elif name == "find_all_references":
                    n = func_args.get("name", "")
                    mr = func_args.get("max_results", 10)
                    result = self.find_refs_fn(n, mr)
                    if not quiet:
                        print(f"    [SearchAgent] find_all_references('{n}', max={mr}) -> {len(result)} chars")
                    messages.append({"role": "tool", "content": result})
        else:
            if not quiet:
                print(f"    [SearchAgent] Max tool rounds reached ({max_tool_rounds})")

        result = self._parse_result(final_text)
        return result, total_pec, total_ec, tool_call_log

    def _parse_result(self, text):
        try:
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if m:
                parsed = json.loads(m.group())
                return {
                    "found": parsed.get("found", False),
                    "character": parsed.get("character", ""),
                    "aliases": parsed.get("aliases", []),
                    "introduction_line": parsed.get("introduction_line"),
                    "status": parsed.get("status", "candidate"),
                    "evidence": parsed.get("evidence", [])
                }
        except (json.JSONDecodeError, AttributeError):
            pass
        return {"found": False, "character": "", "aliases": [], "evidence": []}

    def _build_prompt(self, temp_name, around_line):
        return f"""Investigate the identity of this temporary character descriptor:

Temporary name: "{temp_name}"
Target dialogue is around line: {around_line}

Search the novel to find the character's actual name.
Start by reading the context around line {around_line}, then search forward for identity reveals.
Focus on self-introduction patterns like "我叫", "咱是", "我是", "名字是".
"""
