<p align="center">
  <img src="docs/banner.png" alt="Myna, free voice typing for Windows" width="100%">
</p>

# Myna

**Free, open-source voice typing for Windows.** Hold a shortcut, talk, let go, and clean, punctuated text appears wherever your cursor is: Slack, Gmail, Word, VS Code, ChatGPT, anything.

If you've tried [Wispr Flow](https://wisprflow.ai) and loved it but didn't love $15 a month, Myna does the same everyday job for $0. It runs on [Groq's free tier](https://console.groq.com/docs/rate-limits), so all you need is a free Groq key (no card).

Mynas are the birds that copy human speech. Seemed fitting.

<p align="center">
  <img src="docs/pills.png" alt="The Myna bar: listening, writing, done" width="560">
</p>

## What it does

- **Talk anywhere.** Hold `Ctrl + Win` and speak. Let go and the text is typed into the app you're in. Tap the shortcut once instead to go hands-free, tap again to finish, `Esc` to cancel.
- **Cleans up as it types.** Ums, false starts and "no wait, Wednesday" corrections disappear. Punctuation, lists and paragraphs show up where you spoke them. Say "new line" or "bullet point" and it does that too.
- **Sounds like you in each app.** Pick a style per context: casual for personal chats, as-spoken for work chat, polished for email, formal if you need it. Myna knows which app you're in.
- **Command mode.** Select some text, hold `Ctrl + Alt + Win` and say "make this friendlier" or "translate to Spanish" or "reply saying yes, Thursday works".
- **Learns your words.** Add names, brands and jargon to the Dictionary once and they're spelled right every time.
- **A tiny bar you can click.** The Myna bar sits at the bottom of your screen. Hover it, click, talk. Right-click to hide it for an hour. It hides itself when a game or video goes full screen.
- **History, stats and streaks.** Everything you've said, grouped by day, with a copy button and the original transcript one click away. Words this week, words per minute, your day streak and the time you've saved compared to typing.
- **Works offline-ish.** No connection? Myna keeps the recording and finishes the job when you're back.
- **Speaks more than English.** Whisper handles dozens of languages, and mixed English + Chinese works out of the box.
- **Light on your PC.** It's a small Python app that sits at around 20 MB in Task Manager while idle.

<p align="center">
  <img src="docs/home.png" alt="Myna's Home page with stats and history" width="100%">
</p>

## Install

You need Windows 10 or 11.

1. Download this repo: green **Code** button, then **Download ZIP**, and unzip it somewhere you'll keep it (like `Documents\Myna`). Or `git clone https://github.com/swole/myna`.
2. Double-click **`Install Myna.cmd`**. It sets up a private Python environment in `%LOCALAPPDATA%\Myna` (and installs Python 3.13 with winget if you don't have it), adds Myna to the Start menu and to startup, and launches it.
3. Myna opens and walks you through getting your free Groq key:
   - Sign in at [console.groq.com/keys](https://console.groq.com/keys) and click **Create API Key**.
   - Back in Myna, click **Paste my key**.
4. Hold `Ctrl + Win` and say hi. 🐦

Prefer the terminal? `powershell -ExecutionPolicy Bypass -File setup.ps1 -Run` does the same thing. To remove everything later, run it with `-Uninstall`.

> Running Wispr Flow too? Quit it first. Both apps listen for `Ctrl + Win`. You can change Myna's shortcuts in Settings.

## Shortcuts

| Do this | To |
|---|---|
| Hold `Ctrl + Win`, talk, let go | Dictate (push to talk) |
| Tap `Ctrl + Win`, talk, tap again | Dictate hands-free |
| Click the Myna bar | Dictate hands-free, click again to finish |
| `Esc` while recording | Cancel |
| Select text, hold `Ctrl + Alt + Win`, talk | Command mode: edit, rewrite, translate, reply |
| `Alt + Shift + Z` | Paste your last dictation again |

All of these can be changed in **Settings > Shortcuts**.

## How free is free?

Myna itself is MIT licensed and costs nothing. The speech-to-text and cleanup run on Groq's free tier, which (as of December 2026) allows:

- **8 hours of transcription a day** (Whisper large-v3 turbo)
- **Roughly 150 cleaned-up dictations a day** across two free models (gpt-oss-120b, falling back to gpt-oss-20b when the first one hits its limit)

That's more than most people dictate. If you do go past the cleanup limit, Myna still types what you said with punctuation applied, just without the tidy-up, until the limit resets. Groq can change these limits, so check [their rate limits page](https://console.groq.com/docs/rate-limits) if things look different.

**Optional upgrade:** add an Anthropic key and Myna uses Claude for cleanup and Command mode. It's a little better with names and tone, and costs about $1-2 a month with heavy use. Settings > API keys.

## Privacy

- Myna has no servers, no account and no analytics.
- Your audio goes to Groq to be transcribed. The text goes to Groq (or Anthropic, if you added that key) to be cleaned up. Nothing else leaves your PC.
- API keys are stored in Windows Credential Manager.
- History is encrypted for your Windows account and stays on your PC. Turn on **Private mode** to save nothing, or set how long History is kept.
- The Myna bar is hidden from screen shares and recordings by default.

## Settings worth knowing

- **Style:** pick a tone for personal messages, work chat, email, AI prompts and everything else. Changes apply to your next dictation.
- **Who tidies up your words:** Automatic, Free (Groq), Claude, or Off.
- **Catch the last word:** keeps listening a moment after you let go, so a word said on the release isn't cut off.
- **Keep the mic warm:** starts the next dictation instantly. Keep it short with AirPods, which sound muffled while the mic is open.
- **Pause music while I talk:** Spotify, YouTube and friends pause, then pick up again.
- Everything lives in `%LOCALAPPDATA%\Myna\settings.yaml` if you'd like to poke at it directly. Myna reloads it when it changes.

## Troubleshooting

- **Nothing happens when I press the shortcut.** Check the tray: a red dot means Myna needs a key or the keyboard hook was blocked. Another dictation app holding the same keys is the usual cause.
- **"Mic not found".** Settings > Microphone, pick your mic, and say something to watch the meter move.
- **The text appeared in the wrong place.** Myna types into whatever has focus when it finishes. If focus moved, it copies the text instead and tells you to press `Ctrl + V`.
- **Logs:** Settings > Advanced > Open logs.

## Under the hood

Python 3.12+ and PySide6. A low-level keyboard hook watches for the shortcuts, `sounddevice` records 16 kHz mono with a little pre-roll so your first word isn't clipped, Groq's Whisper turbo transcribes, an LLM tidies the text against a strict prompt (it only cleans up what you said and treats it as text to fix, even when you dictate a question), and the result is pasted through the clipboard with your clipboard restored afterwards. The pill and the window are drawn with QPainter, including the bird.

```
myna/
  app.py        the orchestra: shortcuts in, audio, transcription, cleanup, typing, History
  hotkeys.py    the keyboard hook and shortcut state machine
  audio.py      recording, voice activity, trimming
  stt.py        speech to text (Groq, with an optional OpenAI fallback)
  cleanup.py    the tidy-up step (Groq free tier or Claude)
  command.py    Command mode
  ui/           the bar, the window, the tray, the bird
prompts/        the cleanup and command prompts
config/         default settings and per-app profiles
```

Run the tests with `pytest`. Contributions are welcome, especially macOS and Linux ports, local Whisper support and more languages.

## Credits

- Speech to text: [Whisper](https://github.com/openai/whisper) via [Groq](https://groq.com).
- Display font: [Fredoka](https://fonts.google.com/specimen/Fredoka) (SIL Open Font License, bundled).
- Inspired by Wispr Flow, which is a lovely product. Myna is an independent project with no connection to Wispr.

MIT License.
