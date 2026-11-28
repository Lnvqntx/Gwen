# Gwen

Gwen is a lightweight personal assistant that streams Claude responses in your terminal and remembers the conversation until you quit.

## Setup on a 2015 Intel MacBook Air

These steps target macOS Monterey 12.7.6 and work without Xcode, Command Line Tools, Homebrew, or a system Python. Gwen uses the Claude API over the internet. It downloads no local model.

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

3. Get an API key from the [Anthropic Console](https://console.anthropic.com/). Create a private `.env` in the Gwen folder, then paste the key after `ANTHROPIC_API_KEY=`. Leave the sample Haiku model ID in place or set `ANTHROPIC_MODEL` to another tool-capable model available to your API account.

   ```sh
   (umask 077 && cp -n .env.example .env)
   nano .env
   ```

4. Start the chat. Type `/exit` or press Ctrl-D to quit.

   ```sh
   uv run --locked python -m gwen
   ```

## Tools

- `get_time` returns your local time and UTC offset. Ask Gwen to use it to check the current time.
- `read_text_file` reads regular UTF-8 files up to 16 KiB. Relative paths start at your home directory. Paths that resolve outside your home and `.env` files are rejected. The file contents are sent to Claude as tool results, so use a file you are comfortable sharing with the API.

Both demo tools run automatically (tier 1). The decorator registry also supports tier 2, which prompts for `y/n` and runs only on `y`, and tier 3, which returns an error to Claude without invoking the tool. The local `gwen-tools.log` records attempted calls and outcomes. It rotates at 256 KiB with one backup and omits tool arguments and file contents.

## Tests

Run the offline tests from the Gwen folder. They use the standard library's `unittest` and require no API key.

```sh
uv run --locked python -m unittest discover -s tests -v
```

For a live smoke test, start Gwen and ask it to use `get_time`. Then ask a follow-up about the UTC offset and check `gwen-tools.log` for the call and outcome.
