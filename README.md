# RK-chat

RK-chat is a single-user local terminal TUI client for pure LLM chat. It connects to OpenAI-compatible chat completion APIs, streams assistant replies in real time, and stores conversations in a local SQLite database.

It is not an Agent, does not edit code, does not read project files, does not execute shell commands, does not perform RAG, and does not call tools or functions.

## Install

RK-chat requires Python 3.12 or newer.

Linux/macOS:

```bash
cd RK-chat
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
cp config.example.yaml config.yaml
export OPENROUTER_API_KEY="your key"
chat
```

Windows PowerShell:

```powershell
cd RK-chat
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
Copy-Item config.example.yaml config.yaml
$env:OPENROUTER_API_KEY="your key"
chat
```

If `config.yaml` is missing, RK-chat prints a clear error asking you to copy `config.example.yaml`.

You can still start the app without installing the console command:

```bash
python -m tui_llm_chat.main
```

## Configuration

API keys are never stored in `config.yaml`. Each provider uses an environment variable:

```yaml
providers:
  openrouter:
    type: openai_compatible
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
    default_model: anthropic/claude-sonnet-4.5
```

The current version supports only `openai_compatible` providers.

Local files that may contain secrets or private chat history are not meant to be committed:

- `config.yaml`
- `.env`
- `data/chat.db`
- `data/app.log`

Keep `config.example.yaml` in the repository as the shared template.

## Usage

The TUI has a conversation list on the left and a conversation area on the right. The right side is one bordered box whose title shows the current `provider / model`, and it wraps both the message log and, below it, a separate bordered input box. The input box starts one line tall, grows up to three lines as you type, and scrolls inside itself beyond that; its right edge lines up with the message bubbles (the message log reserves a fixed gutter for its scrollbar).

Each message is shown as its own bubble: your messages get an orange border, the assistant's get a blue border, and the speaker label sits on the bubble's top edge. After you send a message, a small blue assistant bubble appears showing the live state — `⏳ 接口请求中…` while waiting for the response, then the streamed reply with a `生成中…` marker, and a final marker such as `已断线` if the request fails. These states only reflect what actually happened; there is no fake "thinking" indicator.

The left sidebar shows the active conversation list on top. A single row of buttons at the bottom holds the three actions — `服务商` (add provider), `选模型` (select model), and `归档`/`恢复` (archive or restore the current conversation) — with their full names available via the shortcuts in the footer. Below that is the archive toggle (`▸ 归档 (N)`); clicking it expands a collapsed archive section listing archived conversations. On very narrow terminals the sidebar hides automatically; you can also toggle it manually with `Ctrl+B`.

Shortcuts:

The interface text is in Chinese.

- `Enter`: send the current input
- `Alt+Enter`: insert a newline in the input (for multi-line messages)
- `Ctrl+N`: create a new conversation
- `Ctrl+P` or `F2`: add an OpenAI-compatible provider, fetch models, and save it
- `Ctrl+T`: pick the model for the current conversation from any added provider (type to fuzzy-filter the list; `↑`/`↓` to move, `Enter` to confirm)
- `Ctrl+R`: regenerate the last assistant reply
- `F3`: archive the current conversation (or restore it when viewing an archived one)
- `Ctrl+B`: collapse or expand the left sidebar
- `Esc`: stop current generation
- `Ctrl+C`: stop current generation, or quit when idle
- `Ctrl+Q`: quit

Conversation history is stored in `./data/chat.db`. Error logs are written to `./data/app.log`. Normal chat content is not written to the log.

## Adding Providers In The TUI

Click `Add Provider` in the left sidebar, or press `Ctrl+P` / `F2`, to add an OpenAI-compatible provider from inside the app.

Required fields:

- Provider name
- Base URL, for example `https://api.openai.com/v1`
- API key

Click `Fetch Models` to call `GET {base_url}/models`. RK-chat lists the fetched model IDs in a scrollable checkbox list with every model selected by default; deselect the ones you don't want (`Space` or click), then save. All checked models are added, and the first checked one becomes the provider's default model.

Provider names must be unique. If the name already exists in `config.yaml` or in the local database, the save action is rejected instead of silently overwriting the existing provider. If you change the Base URL or API key after fetching models, RK-chat clears the fetched model list and asks you to fetch again so saved models always match the current provider endpoint.

After saving, RK-chat immediately creates a new conversation using that provider and its default model. Providers added in the TUI are saved in the local SQLite `settings` table so they are available after restart.

Security note: API keys entered in the TUI are stored locally in `./data/chat.db`. They are not written to `config.yaml` or `data/app.log`, but the SQLite database should still be treated as sensitive local data.

## Project Layout

```text
tui_llm_chat/       Application source code
config.example.yaml Shared configuration template
data/.gitkeep       Keeps the runtime data directory in Git
pyproject.toml      Python package metadata
requirements.txt    Runtime dependencies
setup.py            Legacy editable-install metadata
```

The runtime database and log files are created under `./data/` when the app starts.

## Context Policy

By default, RK-chat does not inject any Agent prompt or programming prompt. `chat.system_prompt` defaults to an empty string; when it is empty, no system message is sent.

Each request sends only:

1. `chat.system_prompt`, only when it is non-empty
2. The current conversation's most recent `chat.max_history_messages` messages

The default `max_history_messages` value is `20`.

RK-chat never automatically adds the current directory, git status, git diff, README content, source code, environment variables, system information, summaries, search results, or file contents to the model context.

## Current Limits

- Markdown and code blocks are displayed as plain text.
- Text size is controlled by your terminal emulator, not the app. A terminal program cannot change the glyph size of individual widgets, so there is no in-app font zoom. Use your terminal's own zoom (`Cmd +/-` on macOS, `Ctrl +/-` elsewhere) to enlarge or shrink everything.
- The `Ctrl+T` model picker lists models from providers added in the TUI (which have a fetched model list) plus the default model of each provider declared in `config.yaml`. A `config.yaml`-only provider shows just its default model until it is added and fetched through the TUI.
- Deleting conversations with `Ctrl+D` is not implemented.
- Token usage fields exist in the database but are not filled yet.

## Future Extensions

- Better Markdown rendering
- Conversation deletion
- Optional token usage display when providers return usage data

These extensions should not change the core rule: RK-chat is a pure local chat client, not an Agent or tool runner.
