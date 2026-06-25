class ShortMem:
    def __init__(self, max_rounds=20):
        self.max_rounds = max_rounds
        self.history = []

    def add(self, line_num, dialogue_text, speaker, narrative_before=""):
        dlg_short = dialogue_text[:60] + "..." if len(dialogue_text) > 60 else dialogue_text
        narr_short = narrative_before[:80] + "..." if len(narrative_before) > 80 else narrative_before
        self.history.append((line_num, dlg_short, speaker, narr_short))
        if len(self.history) > self.max_rounds:
            self.history.pop(0)

    def get_summary(self):
        if not self.history:
            return "(No recent dialogue history)"
        lines = ["[Recent Dialogues]"]
        for line_num, dlg, speaker, narr in self.history:
            narr_note = f" [before: {narr}]" if narr else ""
            lines.append(f"  L{line_num} 「{dlg}」 -> {speaker}{narr_note}")
        return "\n".join(lines)

    def detect_rapid_exchange(self, min_length=3):
        """Detect if recent history shows alternating speakers (rapid exchange).
        Returns True if the last N entries alternate between two speakers."""
        if len(self.history) < min_length:
            return False
        recent = [entry[2] for entry in self.history[-min_length:]]
        unique = list(dict.fromkeys(recent))
        if len(unique) != 2:
            return False
        for i in range(1, len(recent)):
            if recent[i] == recent[i-1]:
                return False
        return True
