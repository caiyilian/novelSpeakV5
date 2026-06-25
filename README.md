# NovelSpeaker V5

Evidence-first multi-agent dialogue speaker annotation system for light novels.

## Architecture

Uses a Labeler + SearchAgent pipeline to annotate who speaks each line of dialogue from a novel:

- **Labeler** (read-only, 2 tools): Reads novel context, ShortMem, and EvidenceVault; assigns speaker or a descriptive temp-name
- **SearchAgent** (conditional trigger): When the Labeler outputs a temp-name (e.g. 男子, 少女), SearchAgent searches the novel for identity evidence and writes verified facts to the EvidenceVault
- **EvidenceVault**: Citation-based persistent store with `verified` (direct quote) / `candidate` (inference) tiers
- **ShortMem**: Last 20 dialogue pairs with narrative context, plus rapid-exchange detection

## Setup

1. Install [Ollama](https://ollama.com) and pull a model:

```bash
ollama pull qwen3:32b
```

2. Configure your server in `config/ip_config`:

```
OLLAMA_BASE_URL=http://your-server:11434
OLLAMA_MODEL=qwen3:32b
```

3. Prepare novel data:

   - `data/novel.txt` — Source novel text (UTF-8)
   - `data/answers.txt` — Ground truth with `【speaker】` markers for validation

## Usage

```bash
# Run one dialogue
python src/orchestrator.py

# Run 50 dialogues
python src/orchestrator.py --count 50

# Run all dialogues from scratch
python src/orchestrator.py --count 1349 --reset

# Quiet mode (progress bar only, recommended for large runs)
python src/orchestrator.py --count 1349 --quiet

# Validate results against ground truth
python src/validate.py
```

## File Layout

```
novelSpeakV5/
├── config/
│   ├── ip_config          # Server URL + model (gitignored)
│   └── ip_config.example  # Template
├── data/
│   ├── novel.txt          # Source novel
│   ├── answers.txt        # Ground truth
│   ├── labeled.txt        # Annotation results
│   ├── label_log.jsonl    # Per-round token log (gitignored)
│   └── evidence_vault.json# Persistent evidence (gitignored)
├── src/
│   ├── orchestrator.py    # Main entry point
│   ├── labeler.py         # Labeler agent
│   ├── search_agent.py    # Search agent for identity resolution
│   ├── evidence_vault.py  # Evidence storage
│   ├── short_mem.py       # Short-term memory
│   ├── model_client.py    # Ollama API client
│   ├── validate.py        # Accuracy evaluation
│   └── get_dialogue.py    # Dialogue extraction utility
└── docs/
    └── v5_architecture.md # Full architecture documentation
```

## Results

Tested on a ~3000-line light novel with 1349 dialogue utterances — **87.5% accuracy**.

Top error patterns are rapid-exchange character confusion (speaker alternation without narrative attribution) and side-character label granularity mismatches.

## License

MIT
