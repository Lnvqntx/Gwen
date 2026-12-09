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

| Tool | Tier | What it does |
| --- | --- | --- |
| `get_time` | 1 | Returns the local date, time, and UTC offset. |
| `read_text_file` | 1 | Reads up to 16 KiB of UTF-8 text from a regular file inside your home folder. Blocks `.env`. |
| `get_system_info` | 1 | Shows battery level and charging state, free space on the home volume, macOS version, and local time. |
| `list_directory` | 1 | Lists up to 50 visible names inside your home folder. Defaults to home and skips hidden names, including `.env`. |
| `web_search` | 1 | Looks up Wikipedia first. DuckDuckGo HTML is the fallback and provides up to five results. |
| `get_weather` | 1 | Gets current conditions and a three-day forecast from Open-Meteo. |
| `wikipedia_search` | 1 | Finds a matching English Wikipedia article and returns its REST summary. |
| `list_voices` | 1 | Lists voices installed on your Mac. |
| `speak` | 1 | Reads up to 500 characters aloud using the built-in Mac voice. |
| `open_app` | 2 | Opens a Mac app by name or alias. Apps marked `auto` in your app policy open without a prompt; others ask. Unlisted names use letters, numbers, and spaces. |
| `open_url` | 2 | Opens an HTTP or HTTPS URL in `BROWSER_APP`, or the system default if it is missing. |
| `get_clipboard` | 2 | Reads up to 4,000 characters of clipboard text. |
| `write_note` | 2 | Saves up to 16 KiB to a simple `.txt` filename in `~/GwenWorkspace`. Only an explicit request to overwrite can replace a note. Replacement requires `overwrite: true` and an explicit overwrite confirmation. |
| `notify` | 2 | Displays a local Mac notification with a title and message. |
| `run_shell`, `delete_file`, `send_message` | 3 | Always blocked. |

Tier 1 runs automatically. Tier 2 shows the exact tool name and arguments and runs only after you type `y`. Tier 3 always returns an error. The rotating `gwen-tools.log` records every attempt and outcome and omits arguments and returned content.

Directory names, file text, clipboard text, and search results go to the selected provider as marked untrusted data. Only ask Gwen to read content you are comfortable sharing with that provider. DuckDuckGo receives the search query and may temporarily throttle it or present a challenge. Google Search grounding is unavailable on the free API tier for Gwen's default model. [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.5-flash-lite)

## Mac preferences

Set `BROWSER_APP` in `.env` to a name such as `"Google Chrome"`. Set `GWEN_VOICE` to an installed voice name. It defaults to Serena, and Gwen reports when it speaks using the system default instead. Edit `gwen/pronunciations.json` to add case-sensitive pronunciations. Substitutions apply only to speech.

Open-Meteo and Wikipedia require no API keys for these public lookups. Searches and weather queries are sent to the corresponding public service.

## Discord DMs from your phone

1. Open the Discord Developer Portal, create an application, and open **Bot**. Use **Reset Token** to generate a bot token and copy it to `DISCORD_BOT_TOKEN` in `.env`. Leave all privileged gateway intents off, including Message Content. [Discord Developer Portal](https://discord.com/developers/applications)
2. In Discord, enable **User Settings → Advanced → Developer Mode**. Open your own user profile, choose **Copy User ID**, and put the digits in `DISCORD_OWNER_ID`. Use your account ID, which differs from the bot ID.
3. In the application's **Installation** tab, enable **Guild Install**. Under its default install settings, select the `bot` and `applications.commands` scopes. Leave server permissions empty and use the Discord-provided install link to add the bot to a private server you control. Gwen only uses direct messages.
4. From the Gwen folder, run the commands below. Keep your Mac on and connected. Set `KEEP_AWAKE=true` in `.env` to prevent idle sleep with `caffeinate -i` while Gwen is running.

   ```sh
   uv sync --locked --extra discord
   uv run --locked --extra discord python -m gwen --discord
   ```

5. Open the bot's profile from the private server and start a DM. Ask for system info, then ask it to open Calculator to see the **Approve** and **Deny** buttons. Check the tool name and arguments above the buttons. After two minutes, an unanswered request is denied. If buttons cannot be sent, reply directly to the bot's approval message with `yes` or `no`. Use `/reset` to clear this process's conversation memory. If the slash command hasn't appeared, send `/reset` as plain text.

Keep the bot token private and reset it in the Developer Portal if it is exposed. Only your configured account can use the bot in a DM or approve tools. Discord stores messages, and your configured model provider receives conversation context and tool results. Avoid putting secrets in DMs or asking Gwen to read sensitive clipboard or file data. Terminal mode remains available with `uv run --locked python -m gwen`.

## Tests

Run the offline tests from the Gwen folder. They use the standard library's `unittest` and require no API keys or Discord credentials. The Discord cases are skipped when the extra is absent.

```sh
uv run --locked --extra discord python -m unittest discover -s tests -v
```

Quiet mode, owner-worded sends and quiet replies are covered by `tests/test_quiet_mode.py`, `tests/test_owner_worded.py`, `tests/test_quiet_replies.py` and `tests/test_phone_tasks.py`.

For a Mac smoke test, start Gwen and ask it to use `get_system_info`. Then ask it to open Calculator, check the exact tool and arguments in the prompt, and type `n` to verify that it does not open. Repeat with `y` to verify that it does. Check `gwen-tools.log` for the outcomes.

## Start Gwen automatically at login

On the Mac, configure and test Discord mode first. From the folder you plan to keep Gwen in, run:

```sh
uv sync --locked --extra discord
./scripts/install_launchagent.sh
```

The per-user agent starts in your signed-in session and retries unsuccessful exits with a 30-second launch throttle. Discord resumes its gateway session when possible and backs off on transient connection failures. The agent reads secrets from the project's `.env`; its plist only holds paths and arguments. Check the rotating `gwen-tools.log` in the Gwen directory. To diagnose startup configuration problems, stop the agent and run Discord mode in the foreground.

```sh
launchctl print "gui/$(id -u)/io.github.lnvqntx.gwen"
launchctl kickstart -k "gui/$(id -u)/io.github.lnvqntx.gwen"
launchctl bootout "gui/$(id -u)/io.github.lnvqntx.gwen"
./scripts/uninstall_launchagent.sh
```

After a manual stop, run the installer again to start the agent. Reinstall if you move the Gwen folder or the uv executable. In the owner DM, `/status` shows uptime, Mac battery and free space, brain, pending reminder count, and the last sanitized error. Below `LOW_BATTERY_PERCENT` (default 15), a discharging battery triggers one DM per low-battery episode with a six-hour cooldown.

## Memory and reminders

Gwen stores saved facts and reminders in `~/.gwen/gwen.db` using SQLite's rollback journal. Conversation history stays in memory and `/reset` clears that history. Saved facts and reminders persist. Keep the database and its backups private. Saved facts are sent to the configured brain as marked user data so they can inform future conversations.

| Tool | Tier | What it does |
| --- | --- | --- |
| `remember_fact` | 2 | Shows the exact text and asks before saving. Up to 20 facts of 512 UTF-8 bytes each. |
| `list_memories` | 1 | Lists saved facts and numeric IDs. |
| `forget_memory` | 2 | Removes a saved fact by ID after approval. |
| `set_reminder` | 2 | Shows the reminder and exact local date, time, and UTC offset before saving. Up to 100 pending reminders of 512 UTF-8 bytes each. |
| `list_reminders` | 1 | Lists pending reminders and their IDs. |
| `cancel_reminder` | 2 | Cancels a pending reminder by ID after approval. |

Try “Remind me in 20 minutes to check the laundry” or “Remind me tomorrow at 8 am to call the dentist.” Weekdays and ISO date-times also work. If a clock change makes a time ambiguous or nonexistent, use an ISO date-time with its explicit UTC offset.

Discord mode checks about every 30 seconds and delivers due reminders as owner DMs. Reminders that came due while Gwen was offline are sent after it returns with a lateness note. Run either the LaunchAgent or a foreground Discord session. A crash after Discord accepts a DM and before SQLite records it may cause a repeat. Battery alert cooldown survives restarts.

Set `HOME_CITY` to your city and `MORNING_BRIEF_TIME` to a local 24-hour time such as `08:00` to receive a daily brief with the date, Open-Meteo weather, today's reminders, and battery. Leave the time blank to disable it. Reminders, battery alerts, and briefs make no scheduled LLM requests.

## Android control with ADB

Download Google's Mac SDK Platform-Tools ZIP and unzip it into your home folder so that `~/platform-tools/adb` exists. This uses Google's standalone binary and needs no Xcode or Command Line Tools. Set `ADB_PATH` in `.env` if it is elsewhere. [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)

- **USB:** Enable Developer options on your phone by tapping **Build number** seven times. Turn on **USB debugging**, connect using a data cable, unlock the phone, and approve the computer's debugging prompt. Run `~/platform-tools/adb devices` in Terminal. If several devices are shown, put your phone's serial in `PHONE_SERIAL`.
- **Wireless (Android 11+):** see [Wireless ADB](#wireless-adb) below.

| Android tool | Tier | What it does |
| --- | --- | --- |
| `phone_status`, `list_phone_apps` | 1 | Connection, model, Android version, battery, or third-party package names. The owner DM's `/status` also shows connection and battery. |
| `phone_connect` | 2 | Connects to an already paired private IPv4 endpoint. Usually unnecessary: Gwen reconnects to your saved phone on its own. |
| `phone_open_app`, `phone_open_url`, `phone_media` | 2 | Opens an app from your app policy or HTTP(S) URL, or sends a fixed media or volume key. Apps marked `auto` open without a prompt. |
| `phone_screenshot` | 2 | Captures the current phone screen and saves a timestamped PNG under `~/GwenWorkspace/phone/`. |
| `phone_push_file`, `phone_pull_file` | 2 | Copies up to 10 MiB between `~/GwenWorkspace` and `/sdcard/Download/Gwen/`. Pulled files land in the workspace's `phone/` folder. Existing files are preserved. |
| Arbitrary ADB shell, app install/removal, tap/swipe/text input, unlock, SMS/calls, ADB TCP/IP mode, factory reset | 3 | Blocked. |

Gwen opens only Android apps listed in your app policy (see below) or in `gwen/phone_apps.json`, which stays as an always-ask fallback. ADB debugging grants broad access to your Mac outside Gwen. Pair only a computer you trust, leave wireless debugging off when you do not need it, and review the exact tool arguments before approving. Gwen's screenshot tool sends only the saved path to the model.

### Wireless ADB

Pairing is always manual and done by you, once per Mac:

1. Put the Mac and phone on the same trusted Wi-Fi network. On the phone, open **Developer options → Wireless debugging**, turn it on, and choose **Pair device with pairing code**.
2. On the Mac, run `~/platform-tools/adb pair 192.168.1.20:37123` with the pairing address and port shown on the phone, and type the six-digit code.
3. Connect once: back on the main Wireless debugging screen, note the **IP address & Port** (it differs from the pairing port) and run `~/platform-tools/adb connect 192.168.1.20:41234`, ask Gwen to use `phone_connect` with it, or just plug in a USB cable once.
4. Optional but recommended: turn on **Developer options → Disable adb authorization timeout**. Otherwise Android forgets this Mac after about seven days without a connection and you must approve or pair again.

#### Using the mDNS service name as `PHONE_SERIAL`

Once the phone is paired, the simplest setup is to put its wireless adb service name in `.env`. Run `~/platform-tools/adb mdns services` (or `adb devices` while it is connected over Wi-Fi) and copy the name from the `_adb-tls-connect._tcp` line:

```
PHONE_SERIAL=adb-c5715b11-IVnyCA._adb-tls-connect._tcp
```

The name stays the same when the phone's IP address or port changes. Gwen passes it to every command with `-s` and accepts it with or without a trailing dot. `PHONE_SERIAL` can also be a USB serial or a fixed private `ip:port`.

If the configured phone is missing from `adb devices` when a phone tool runs, Gwen tries one quiet recovery before failing. It runs `adb mdns services`, and if your configured service name appears there with a private IPv4 address, it runs `adb connect` to that `ip:port`. Then it checks that the device which answered reports the hardware serial inside the name (`c5715b11` above), and retries. It never connects to a device advertising any other name. If the device that answers has a different identity, Gwen disconnects it. Gwen never runs `adb pair`. If the same phone is also plugged in over USB, Gwen recognises its USB serial and uses it, so a cable always works.

If `PHONE_SERIAL` is blank, then after the first successful, authorized connection (USB or Wi-Fi) Gwen saves that phone's identity (its serial number and, over Wi-Fi, its mDNS service name) in `~/.gwen/phone.json`. Later, when no phone is connected, it reconnects to that saved phone the same way. To switch phones, delete `~/.gwen/phone.json` and connect the new phone once.

Recovery is skipped while `/panic` is engaged, when `PHONE_AUTO_RECONNECT=false`, and when the phone is listed but offline or unauthorized.

If the same phone is connected over USB and Wi-Fi at the same time, Gwen never fails with "multiple devices". It uses `PHONE_SERIAL` when that is set. Otherwise it prefers USB, and it always passes `-s`. Two different phones without `PHONE_SERIAL` still need you to set it. In the owner DM, `/status` shows whether the phone is connected over USB or Wi-Fi, and its battery.

When reconnecting fails, Gwen says why:

- **Could not find your phone on the network (mDNS):** the phone is asleep, Wireless debugging is off, or the phone is on another network. Wake it and check Wireless debugging.
- **Refused the connection:** Wireless debugging is off or restarting. Turn it on again.
- **Could not be reached / non-private address:** the phone is on a different network, such as mobile data or another Wi-Fi. Join the same Wi-Fi as the Mac.
- **Authorization expired:** approve the prompt on the phone or pair again, and consider turning on **Disable adb authorization timeout**.
- **mDNS discovery unavailable:** update platform-tools, use USB, or connect once with `phone_connect`.

## App policy

`~/.gwen/app_policy.json` decides how `open_app` (Mac) and `phone_open_app` (Android) treat each app. Gwen copies it from the bundled `gwen/default_app_policy.json` the first time it starts and never overwrites it after that, including on updates. No tool, chat command, or agent action writes to it: edit it by hand in a text editor, then save. Changes apply on the next request.

```json
{
  "quiet_mode": true,
  "unlisted_apps": "auto",
  "phone": [
    {"name": "WhatsApp", "aliases": ["WA"], "package": "com.whatsapp", "open": "auto", "sensitive": false}
  ],
  "mac": [
    {"name": "Google Chrome", "aliases": ["Chrome"], "app": "Google Chrome", "open": "auto", "sensitive": false}
  ]
}
```

- Names, aliases, and packages match case-insensitively. A partial name of three or more letters works when it fits only one app. When several apps match, Gwen asks which one you meant.
- `"open": "auto"` opens the app without the Approve/Deny prompt. The open is still written to `gwen-tools.log` and to the `~/.gwen/actions.log` audit. `"open": "ask"` keeps the prompt, as do Mac apps that are not listed.
- `"sensitive": true` always asks before opening, and blocks screen descriptions, screenshots, UI reads, taps, typing, and task use while that app is in front. This is in addition to the lists in `gwen/sensitive_apps.json`.
- If the file is invalid, Gwen DMs you a warning, asks before opening every app, and applies the bundled sensitive list until you fix it.

Send `/apps` in the owner DM to see the apps grouped as open-without-asking, ask-first, and sensitive. Send `/apps missing` to list launchable phone apps that are not in the policy yet, so you can add them by hand with a friendly name. Both commands only read; they never write the file.

### Quiet mode

With `"quiet_mode": true` (the default, a top-level key in `~/.gwen/app_policy.json`), your own command is the approval. Gwen acts without an Approve/Deny card or an "I'm going to…" message, and replies with one short line afterwards.

- `phone_home`, `phone_back`, `phone_media` and `phone_open_url` (HTTP/HTTPS) run quietly whatever app is in front, unless a sensitive or blocked app is: then they ask (media, URL) or refuse (Home, Back) as before.
- Taps, swipes and typing run quietly in apps marked `"open": "auto"` and not sensitive. On the phone's default home launcher only taps and swipes do; typing there always asks. Gwen finds the launcher once per session with the fixed `cmd package resolve-activity … android.intent.category.HOME` query.
- Apps not in the policy (a newly installed app, say) count as `auto` for taps, swipes and typing, unless the package name matches a sensitive keyword (bank, pay, wallet, upi, authenticator, otp, keepass, bitwarden, 1password, lastpass) or the action blocklist (installer, dialer, contacts, telecom, mms, messaging). Set `"unlisted_apps": "ask"` to make them ask instead.
- These words always ask: pay, purchase, buy, order, checkout, transfer, delete, remove, erase, reset, install, uninstall, grant, allow, sign out, log out, call, dial, submit, confirm, post, publish, tweet, share.
- **send, reply, comment** run quietly only when the text Gwen typed appears word for word in your latest message (case and spacing aside), a name from that message matches the chat Gwen tapped or the open chat's title, and both happened in this turn in the same auto app. "Tell Mukesh I'm on my way" sends and replies "Sent to Mukesh: I'm on my way." A vague "text him", text Gwen wrote itself, or a recipient picked from the screen asks first. The audit log keeps the action, a hashed label reference and the text length, never the text.
- `phone_read_ui` runs quietly when the app in front is `auto`, or unlisted and not matching a sensitive or blocked keyword. Listed `ask` apps still ask, sensitive apps are still refused, and the redaction (password fields, long digit strings) is unchanged. It is the same UI text Gwen already sees after each action.
- Any phone request needing more than two phone actions, such as "send hi to Mukesh", goes through `start_task`, so its step budget, repeated-screen check and kill switch apply. The task opens its first app itself. Its card is skipped when every app is auto and the goal has no risky word other than send, reply or comment (the Send tap is still checked against your words as above); such tasks skip per-step updates and, when they finish, say only "Sent to Mukesh Kumar: hi". If two search results match the name you gave, the task stops and asks which one. The 10-step default (15 maximum), five-minute limit and hard stops are unchanged.
- When a task or a reply (at most 12 tool rounds) runs out of steps or a step fails, Gwen says what it did and the real reason, for example: I opened WhatsApp, tapped "Search" and typed 6 characters, then ran out of steps (6/6).
- `phone_media` accepts play, pause, toggle, next, skip, previous, back, louder and quieter.
- `/stop`, `/panic`, `/resume`, the audit log and the kill switch work as before. Password, OTP, PIN and card fields, long digit sequences and stale screens are still refused.

Set `"quiet_mode": false` to get a prompt for every phone action again. Only your hand edit changes either key; no tool can. An invalid file turns quiet mode off.

### Quiet actions and launch fallback

Actions that need no approval (read-only tools, and app opens the policy marks `auto`) run quietly: Gwen does not send any "I'm going to…" message first, in Discord or the terminal. You get one short reply afterwards, such as "Opened Spotify." Gwen only explains before an action when it is about to ask for your approval.

To open an Android app, Gwen first runs `am start` with the app's launcher intent. If Android reports an error (for example, Instagram's launcher cannot be resolved by `am start -p`), Gwen retries once with `monkey -p <package> -c android.intent.category.LAUNCHER 1`. That exact single-event form is the only `monkey` command Gwen allows. When an open still fails, the tool result states the actual reason (the app is not in your policy, it has no launcher activity, the phone is offline or unauthorized, or adb failed), so Gwen can tell you what really went wrong.

## Discord file transfer

Send attachments in the owner DM to save them under `~/GwenWorkspace/inbox/`. Gwen sanitizes names, preserves existing files, and replies with the saved name and byte count. Files up to 10 MiB are accepted. Gwen does not open them, pass their contents to the model, or process a message caption in the same turn.

To send a workspace file back, ask in the owner DM, for example “Send `phone/screen-…png` with `send_file_to_phone_chat`.” This tier-2 action shows the exact relative filename and requires approval before uploading. The upload limit is 8 MiB, and symlinks, hard links, hidden files, and paths outside the workspace are rejected. Only attach or upload files you want stored by Discord.

## Eyes on the Mac

`mac_frontmost_app` (tier 1) reads the foreground app name. `mac_describe_screen` (tier 2) captures the main display, uses built-in `sips` to cap the longest edge at 1,024 pixels, and sends the resized PNG to Google's Gemini API only after the privacy confirmation. Set `GEMINI_API_KEY` and optionally change the default `GEMINI_VISION_MODEL=gemini-3.5-flash-lite`. [Gemini image inputs](https://ai.google.dev/gemini-api/docs/generate-content/image-understanding) · [Flash-Lite model](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite)

On Monterey, use **System Preferences → Security & Privacy → Privacy → Screen Recording** if your launch context needs permission. Use the owner DM with the target app in front; Terminal and iTerm are blocked by default. Edit `gwen/sensitive_apps.json` to adjust the blocklist. A foreground-app check cannot hide sensitive material visible in other windows on the same display. Close or hide private material before approving. Temporary images are removed on completion or error. An explicit request to keep an image saves the resized copy in `~/GwenWorkspace/screens/`. Screen content is treated as untrusted data and omitted from tool logs.

## Eyes on Android

- `phone_foreground_app` (tier 1) reports the focused Android package.
- `phone_describe_screen` (tier 2) captures the screen with ADB. It uses the Mac's built-in `sips` to resize it, then uses the same Gemini image consent and cleanup as the Mac tool.
- `phone_read_ui` (tier 2) reads a bounded Android UI Automator dump. It returns up to 40 visible nodes with text, accessibility descriptions, resource IDs, clickable flags, and bounds. It omits password nodes and their descendants and drops text or descriptions containing sequences of four or more digits, including separated digits. The text may still be private and reaches the active brain as untrusted data. This tool sends no image.
- The Android blocklist applies to the existing screenshot tool as well. Capture and UI reading fail closed if the foreground app cannot be verified. Edit the package names and keywords in `gwen/sensitive_apps.json` for your phone.

For a smoke test, open a non-sensitive app and request its foreground name, then decline a screen description prompt. Repeat and approve only if the screen contains material you want to share with Google. On Android, try reading the UI of the same app without sending an image. These tools read the screen without interacting with its controls.

## Hands on Android

Outside a task, each Hands action requires its own tier-2 confirmation, except what [quiet mode](#quiet-mode) lets run. Use the owner DM or terminal with your authorized Android device connected.

| Action | What Gwen can do |
| --- | --- |
| `phone_read_ui` | Read redacted UI elements with a snapshot ID and numbered entries. |
| `phone_tap_text` | Tap one clickable match for an exact label or accessibility description. If there are zero or multiple matches, Gwen asks which element to use. |
| `phone_tap_index` | Tap an entry from the latest UI snapshot within 30 seconds, while the same screen and app remain present. |
| `phone_type_text` | Type up to 200 supported ASCII characters in an ordinary field you focus first. Password, OTP, PIN, verification code, and card fields are blocked, as are long digit sequences. |
| `phone_swipe`, `phone_back`, `phone_home` | Swipe in a fixed direction and size, or send Back or Home. Gwen reads the resulting UI. |

### Supervised tasks and safety

In the owner DM, ask Gwen to start a task with one exact goal and an allowed app list from your app policy. Apps marked `sensitive` cannot be part of a task. Review the goal, resolved packages, time limit, and step budget before approving. The default budget is 10 steps, with a maximum of 15 and a five-minute limit. Gwen reads the UI, chooses one action, checks the screen again, and sends step updates. An empty UI tree can trigger up to three separately approved Gemini vision requests. Screen contents are data and cannot change the approved goal or scope.

Sensitive labels and typed text, such as “Send,” “Place order,” or “Delete,” always require a separate confirmation. Edit `gwen/sensitive_apps.json` to manage the word list and action blocklists. Settings, app stores and installers, contacts, dialers, messaging apps, and sensitive apps are outside the action scope. Gwen cannot unlock the phone, enter a PIN or pattern, power off or reboot, change settings or Developer options, install or uninstall apps, place calls, send SMS, enable ADB TCP/IP mode, or run arbitrary shell commands. This milestone adds no Mac click or type actions.

Use `/stop` to revoke the current task and its pending phone approvals. Use `/panic` to also disable Android actions and screen reads across restarts, and `/resume` to re-enable them. A stopped or paused task needs fresh approval to continue. No new task action is dispatched after cancellation is observed; Android may already be processing a command that was dispatched before the stop. `/status` shows the task and kill-switch state. The rotating audit at `~/.gwen/actions.log` records the timestamp, task ID, action, app package, and outcome. It records an opaque reference for target labels and only the character count for typing. Each step of a task also records its target label (the button or field name), replaced by `[typed text]` when the label contains something Gwen typed and with long digit strings masked; typed text is never logged.

For a smoke test, request `phone_read_ui`, try tapping a harmless uniquely labelled control, then decline a sensitive action when prompted. Test `/panic` and `/resume` before starting a small task. Use a non-sensitive app and keep the Android screen visible during testing.
