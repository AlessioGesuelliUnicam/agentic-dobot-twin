# kit_dobot: an LLM that builds and uses a Digital Twin of the Dobot Magician in ThingsBoard

Code of the second part of the MSc thesis *Study of LLMs and Agentic AI Adoption in Industrial Digital Twins:
Integration into a Digital Twin Platform and Use Case Evaluation* (Alessio Gesuelli, University of Camerino, 2026;
supervisor Fabrizio Fornari, co-supervisor Niccolò Francioni).

A local LLM **builds** the Digital Twin of a Dobot Magician robotic arm in ThingsBoard Community Edition from the
manufacturer's documents, then **reads** it to answer an operator's questions and to propose commands to the
physical arm. Everything the model writes or executes passes through deterministic checks:

- a unit or a limit enters the twin only if its exact words are found on the cited page of a document, or if the
  operator gave it;
- the reading tools compute in code what a question needs (maxima, means, margins, alarms), with the source;
- an action on the arm is only a proposal: it runs after the operator's click, inside the limits and alarm
  thresholds of the twin, with recent telemetry, and the bridge checks it again against the firmware limits;
  the Stop button goes straight to the arm, without the model.

## Components

| Folder | What it does |
|---|---|
| `mcp_servers/` | three MCP servers: `dt_builder_mcp.py` writes the twin and checks every source, `dt_reader_mcp.py` reads it and computes in code, `documents_mcp.py` searches the documents (BM25 + bge-m3) |
| `building/` | the building agent (`build_agent.py`), the export of a twin to JSON and its comparison with a reference |
| `reading/` | the reading agent (`read_agent.py`), used by the chat, with the questions and the simulated work shift of its command-line mode |
| `chat/` | the operator's chat in a ThingsBoard dashboard (server and widgets): building and updating the twin, answers with sources, proposals with Confirm/Cancel; Points, Steps and Alarms tabs |
| `bridge/` | the arm on USB (Dobot Communication Protocol V1.1.5) to MQTT and back: telemetry, confirmed commands through two-way RPC, a pick-and-place station, sequences, grips since the last maintenance |
| `common/` | ThingsBoard access, pages of the documents and search |
| `tests/` | tests of the deterministic code (no LLM, no ThingsBoard, no arm) |

In the comments of the code, *phase 1* is the building of the twin (category 1 of the thesis, the LLM builds the DT)
and *phase 2* its reading (category 2, the LLM reads the DT to answer or act). The scripts of the evaluation of the
thesis (repeated runs, judgement) are not part of this repository.

## Requirements

- macOS or Linux, Docker, Python 3.15 (the versions used are in `requirements.txt`)
- [Ollama](https://ollama.com) with a model that can use tools (the thesis used `qwen3.8:27b`, `gemma4:26b`,
  `qwen3:30b`) and the embedding model `bge-m3`
- optional: [DwarfStar](https://github.com/antirez/ds4) for Qwen3.8 Flash Next; a Gemini API key as a reference
- optional: a Dobot Magician on USB, for the bridge

The five manufacturer documents are **not** in the repository: download the Dobot Magician User Guide V1.5.1,
User Manual V1.2.4, ALARM Description V1.0.1, API Description V1.2.2 and Communication Protocol V1.1.5 from the
Dobot website and put the PDFs in `manuals/` (step 2 below).

## Running it

    python3.15 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
    python common/prepare_manuals.py            # text of every PDF in manuals/, page by page
    ollama pull qwen3.8:27b && ollama pull bge-m3
    cp .env.example .env
    bash start.sh                               # Ollama, ThingsBoard CE 4.3.1.8 and the chat (Docker), bridge service
    python chat/install_widgets.py --home       # dashboard and widgets in ThingsBoard (http://localhost:8080)

The first `bash start.sh` also creates the database of ThingsBoard with its demo accounts (a few minutes), and every
start raises the limit of calculated fields per entity to 10 if it is lower: a new ThingsBoard allows 5, the twin of
the Dobot needs 8 (`common/raise_cf_limit.py`).
Then open http://localhost:8080 and log in as the demo tenant (`tenant@thingsboard.org`, the default password of a new
ThingsBoard CE is in `.env.example`; change it for any use beyond a test). Until a twin exists, the state widget
says that there is none.

From the chat in the dashboard, ask the model to build the twin of the arm (for example *I want to create the Digital
Twin of the Dobot Magician robotic arm*) and attach the five PDFs: the model proposes a name and the quantities, the
building agent starts after your confirmation, and its questions (units, conflicting limits) appear in the chat. To
connect the arm:

    python bridge/dobot_bridge.py --device "<name of the twin>" --commands

`LAB.md` collects the notes on the physical arm (switching on, alarms, points of the station).

## Tests

    python -m pytest tests -q

Without the documents in `manuals/`, the tests that read their real pages are skipped.

## License

MIT, see `LICENSE`. The documents of the Dobot Magician belong to their manufacturer and are not distributed here.
