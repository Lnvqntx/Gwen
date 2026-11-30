# Gwen

Gwen is a lightweight personal assistant that streams responses in your terminal and remembers the conversation until you quit.

## Setup on a 2015 Intel MacBook Air

These steps target macOS Monterey 12.7.6 and work without Xcode, Command Line Tools, Homebrew, or a system Python. The default Gemini provider uses the Gemini API over the internet. Gwen downloads no local model.

1. On GitHub, use **Code → Download ZIP** and extract it. Open Terminal, type `cd ` (with a space), drag the extracted Gwen folder into the window, and press Return. Use the PR's branch on GitHub if you are testing before merge.
2. Install the pinned version of uv and have it download prebuilt Intel Python 3.12. Run these commands from the extracted folder.

   ```sh
   curl -fsSLo /tmp/gwen-uv-install.sh https://astral.sh/uv/0.13.9/install.sh
   UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh /tmp/gwen-uv-install.sh
   export PATH="$HOME/.local/bin:$PATH"
   uv python install 3.12
   uv sync --locked
   ```

   Run the `export PATH` line again in each new Terminal window, or put it in your shell's startup file. The project pins its full dependency set in `uv.lock` and disables source builds in `pyproject.toml`. The download, managed Python, virtual environment, and uv cache fit comfortably within 4.8 GB of free space.

3. Sign in to Google AI Studio, open **API Keys**, and create or copy a key from a project on the **Free tier**. Leave paid billing disabled to stay at zero cost. If AI Studio shows **Verification needed**, verify the project from its **Projects** page. [API keys](https://aistudio.google.com/apikey) · [Project verification](https://ai.google.dev/gemini-api/docs/verification)

   Create a private `.env` in the Gwen folder, then paste the key after `GEMINI_API_KEY=`. If you already have a `.env` from Milestone 0, add the Gemini settings to that file.

   ```sh
   (umask 077 && cp -n .env.example .env)
   nano .env
   ```

   ```dotenv
   BRAIN_PROVIDER=gemini
   GEMINI_API_KEY=your-key-here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```

   Google lists free-tier input and output for the default model. If you change `GEMINI_MODEL`, choose a model with free-tier pricing and function calling. [Model details](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite) · [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite)

4. Start the chat. Type `/exit` or press Ctrl-D to quit.

   ```sh
   uv run --locked python -m gwen
   ```

When Gemini throttles requests, Gwen retries up to three times with backoff. If your quota stays exhausted, the prompt stays open so you can try again after it resets. [Gemini rate limits](https://ai.google.dev/gemini-api/docs/rate-limits)

## Optional providers

- Set `BRAIN_PROVIDER=anthropic` and add `ANTHROPIC_API_KEY` to use Claude, which may incur charges. Set `ANTHROPIC_MODEL` to override the default in `.env.example`. Gwen never switches to Claude automatically.
- `BRAIN_PROVIDER=ollama` selects a placeholder that checks for a running server at `localhost:11434`. Chat through Ollama is for a later milestone.

## Tools

- `get_time` returns your local time and UTC offset. Ask Gwen to use it to check the current time.
- `read_text_file` reads regular UTF-8 files up to 16 KiB. Relative paths start at your home directory. Paths that resolve outside your home and `.env` files are rejected. The file contents are sent to the selected provider as tool results, so use a file you are comfortable sharing with the API.

Both demo tools run automatically (tier 1). The decorator registry also supports tier 2, which prompts for `y/n` and runs only on `y`, and tier 3, which returns an error to the provider without invoking the tool. The local `gwen-tools.log` records attempted calls and outcomes. It rotates at 256 KiB with one backup and omits tool arguments and file contents.

## Tests

Run the offline tests from the Gwen folder. They use the standard library's `unittest` and require no API key.

```sh
uv run --locked python -m unittest discover -s tests -v
```

For a live smoke test, start Gwen and ask it to use `get_time`. Then ask a follow-up about the UTC offset and check `gwen-tools.log` for the call and outcome.
