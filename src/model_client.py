import json
import os
import requests
from datetime import datetime


class TokenTracker:
    def __init__(self):
        self.rounds = []

    def new_round(self, round_idx, line_num, dialogue):
        record = {
            "round": round_idx,
            "dialogue_line": line_num,
            "dialogue_text": dialogue,
            "timestamp": datetime.now().isoformat(),
            "agents": {},
            "result": None
        }
        self.rounds.append(record)
        return record

    def log_agent(self, round_record, agent_name, input_summary, response_text,
                  pec, ec, tool_calls_detail=None):
        entry = {
            "agent": agent_name,
            "input_summary": (input_summary[:200] if isinstance(input_summary, str) else str(input_summary)[:200]),
            "response": (response_text[:500] if isinstance(response_text, str) else str(response_text)[:500]),
            "prompt_eval_count": pec,
            "eval_count": ec,
            "total_tokens": pec + ec,
        }
        if tool_calls_detail:
            entry["tool_calls_detail"] = tool_calls_detail
        round_record["agents"][agent_name] = entry

    def set_result(self, round_record, speaker, reason, discovery=None, corrected=False):
        round_record["result"] = {
            "speaker": speaker,
            "reason": reason,
            "discovery": discovery,
            "corrected_by_search_agent": corrected
        }

    def get_total_tokens(self):
        total = 0
        for r in self.rounds:
            for agent_data in r.get("agents", {}).values():
                total += agent_data.get("total_tokens", 0)
        return total

    def get_per_agent_total(self):
        totals = {}
        for r in self.rounds:
            for agent_name, agent_data in r.get("agents", {}).items():
                if agent_name not in totals:
                    totals[agent_name] = 0
                totals[agent_name] += agent_data.get("total_tokens", 0)
        return totals

    def get_agent_call_count(self):
        counts = {}
        for r in self.rounds:
            for agent_name in r.get("agents", {}):
                if agent_name not in counts:
                    counts[agent_name] = 0
                counts[agent_name] += 1
        return counts

    def print_summary(self):
        total = self.get_total_tokens()
        per_agent = self.get_per_agent_total()
        call_counts = self.get_agent_call_count()
        N = len(self.rounds)
        print(f"\n{'='*50}")
        print(f"  Token Summary")
        print(f"{'='*50}")
        print(f"  Total rounds:    {N}")
        print(f"  Total tokens:    {total:,}")
        if N > 0:
            print(f"  Avg/round:       {total // N:,}")
        print()
        for agent in sorted(per_agent.keys()):
            tokens = per_agent[agent]
            calls = call_counts.get(agent, 0)
            pct = tokens / total * 100 if total > 0 else 0
            print(f"  {agent:20s}  {tokens:>10,} tokens ({pct:5.1f}%)  {calls:>4d} calls")
        print(f"{'='*50}\n")

    def save_log(self, path):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for r in self.rounds:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")


class ModelClient:
    def __init__(self, base_url, model, timeout=300):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def chat(self, messages, tools=None, label=""):
        url = f"{self.base_url}/api/chat"
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False
        }
        if tools:
            payload["tools"] = tools
        resp = requests.post(url, json=payload, timeout=self.timeout)
        data = resp.json()
        pec = data.get("prompt_eval_count", 0)
        ec = data.get("eval_count", 0)
        text = data.get("message", {}).get("content", "")
        tool_calls = data.get("message", {}).get("tool_calls", [])
        return text, pec, ec, tool_calls
