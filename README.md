# Jarvis

**A local-first knowledge management and productivity application.** Your notes become a 3D galaxy of stars that you can search, link, file and talk to. Jarvis captures thoughts quickly, sorts them, keeps track of what you've said you'll do, runs short reviews, and answers questions from your own notes and documents. AI is optional and configurable: run with no AI at all, a model on your own computer, or a cloud model you choose.

![The notes galaxy with the fictional example notes](docs/screenshots/galaxy.png)

- Your notes are plain text files in a folder on your computer.
- No account, no tracking, no analytics. The server listens only on your own computer (`127.0.0.1`).
- Windows and macOS. Python standard library only: no packages to install.

Current version: **5.8.0** ([changelog](CHANGELOG.md)).

---

## Contents
- [What it does](#what-it-does)
- [AI: none, local or cloud](#ai-none-local-or-cloud)
- [Installation](#installation)
- [Example data](#example-data)
- [Using your own notes and documents](#using-your-own-notes-and-documents)
- [Privacy](#privacy)
- [Known limitations](#known-limitations)
- [Planned, not yet built](#planned-not-yet-built)
- [Troubleshooting](#troubleshooting)
- [For developers](#for-developers)
- [Third-party software](#third-party-software)
- [Licence](#licence)

---

## What it does

Status key: **Working** = built, covered by the automated tests and used in practice. **Working (tested in simulation)** = built and covered by automated tests against simulated services, not yet proven with the real external service. **Planned** = not built.

| Area | What you get | Status |
|---|---|---|
| Notes galaxy | Notes as stars in a 3D galaxy; categories as systems; links between related notes; rename, link, file, delete (to a bin) from the star's menu; Find; Reset View; every edit kept as a version with Undo | Working |
| Capture | Type, paste, speak or say "remember that…"; quick-capture hotkey (Windows); duplicate guard; inbox with processing/failed states and retry | Working |
| Sorting | Inbox notes filed into categories and linked (needs an AI model) | Working |
| Tracking | Open loops ("things I said I'd do"), projects and decisions | Working |
| Reviews and routines | Morning, evening and weekly reviews; scheduled routines; Windows reminder pop-ups | Working |
| Insight | Stalled projects, slipping commitments, repeated decisions and postponements, forgotten things, with the evidence | Working |
| Focus sessions | A countdown card that notices when you switch to a distracting app or site | Working (Windows only) |
| Galaxy sources | Switch read-only datasets on beside your notes in ✦ SOURCES: a folder of Markdown documents, or a code map from the optional Graphify tool | Working (tested in simulation) |
| Answers from documents | Questions answered from imported documents, with a Sources line and current/historical labels; per-dataset control over what may reach an AI model | Working (tested in simulation; not yet tried with a real model) |
| Paper and photos | Read a photo of a page into a note | Working (off until you allow external image processing) |
| Voice | Speak to Jarvis and hear replies (browser speech services) | Working in Chrome and Edge; see limitations |
| Webcam posture nudges | Worked out entirely in the browser | Working |
| Phone companion | Installable phone web app: offline capture, sync, chat, settings; reached over your own Tailscale network after pairing | Working (optional, off by default) |
| Gmail connector | Read-only search and read of your own Gmail | Working (tested in simulation; not yet tried with a real account) |

## AI: none, local or cloud

Jarvis is useful without any AI: the galaxy, capture, notes, links, categories, versions, undo and listings all work. Asking questions, sorting the inbox and interpretation need a model. Choose in ⚙ Settings:

| Option | Where it runs | Cost | Set up |
|---|---|---|---|
| None | Not applicable | Free | Choose **Continue without AI** in the first-run wizard |
| Free cloud models via [OpenRouter](https://openrouter.ai) | OpenRouter's providers | Free tier (about 50 requests a day) | Paste a free key in the wizard or Settings |
| Local model via [Ollama](https://ollama.com) | Your own computer | Free | Install Ollama and a model, then pick **Local AI (this PC)** as the chat's AI |
| Optional stronger model | Claude Code on your computer (your own Claude plan), the Anthropic API, or a paid OpenRouter model | Your own plan or account | ⚙ Settings → stronger AI; off by default, with a daily cap |

Models never get tools: they can only reply with text, and Jarvis checks what they return.

## Installation

### Windows
1. Download **[Jarvis-Setup.exe](https://github.com/Skidzy32/Jarvis/releases/latest/download/Jarvis-Setup.exe)** from the latest release.
2. Run it. Jarvis isn't code-signed, so Windows may say *"Windows protected your PC"*: choose **More info → Run anyway**.
3. Choose the Start menu and Desktop shortcuts and the browser Jarvis opens in. If Python isn't installed, Setup installs a private copy for Jarvis only. No administrator rights are needed.

Without Setup.exe: download the ZIP from **Code → Download ZIP**, unzip it and run **`Install Jarvis (Windows).bat`**.

### macOS
1. **Code → Download ZIP**, then unzip it.
2. Right-click **`Install Jarvis (Mac).command`** → **Open** → **Open**. It asks before adding Jarvis to Applications and offers to install Python if needed.

### First run
Jarvis opens in its own browser window. A short wizard asks how to address you (nothing, your name, sir or madam), offers to connect an AI (or skip), offers the fictional example notes, and gives a one-minute tour. **? Help** lists everything Jarvis can do; **⚙ Settings** changes these choices later.

### Updating and uninstalling
- **Update:** run the newer Setup.exe (Mac: the newer ZIP's installer). Your notes and settings are kept.
- **Stop:** ⚙ Settings → **Quit Jarvis**.
- **Uninstall:** ⚙ Settings → **Uninstall…**, or Windows Settings → Apps → Jarvis. It asks whether to keep your notes (the default). On a Mac, drag Jarvis from Applications to the Bin; your notes stay in `~/Library/Application Support/Jarvis` until you delete that folder.

## Example data

Jarvis ships with fictional example notes about **Brightleaf Design Co.**, a made-up branding studio, with made-up clients, projects and team members. They exist only so the galaxy has something to show on day one and to exercise the tests. Any resemblance to real people or businesses is coincidental.

- They are **opt-in**: the first-run wizard asks (*Yes, add sample notes* / *No, start empty*).
- **Remove them** any time: ⚙ Settings → Sample notes → **Remove**. They are moved to Jarvis's bin (`notes/.jarvis/bin/`); your own notes are never touched.
- They live in `app/examples/` and are copied into `notes/samples/` only when you add them.
- To see the document-source feature with the same fictional data: `python docs_galaxy.py import examples --name examples --title "Example documents"` (run in the `app` folder), then switch **Example documents** on in ✦ SOURCES.

The screenshots in this README use the fictional example data only.

## Using your own notes and documents

![Notes and the fictional example documents shown together as galaxy sources](docs/screenshots/sources.png)

- **Notes:** just start capturing; they are saved as `.md` files in the `notes` folder (⚙ Settings → **Open my notes folder**). Windows: `%LOCALAPPDATA%\Programs\Jarvis\notes`; Mac: `~/Library/Application Support/Jarvis/notes`. You can also drop your own Markdown files there.
- **A folder of documents as a read-only source:** `python docs_galaxy.py preview <folder>` shows what would be indexed; `python docs_galaxy.py import <folder> --name my-docs --title "My documents"` adds it. Only `.md` files are read, and the source files are never changed. Switch it on in ✦ SOURCES.
- **Whether document text may reach an AI model** is set per dataset in `config.json`: `"document_sources": {"my-docs": {"send_to": "local"}}` with `none` (never; Jarvis quotes passages itself), `local` (the default; your local model only) or `cloud`.
- **Moving to another computer:** install Jarvis there, then copy your `notes` folder (and, if you want your settings, `config.json`).

## Privacy

**Stays on your computer:** your notes and Jarvis's records of them (`notes/.jarvis/`, including versions and the bin); `config.json` with your keys (never share this file); imported document datasets; webcam processing.

**Leaves your computer only if you configure it:**
- With a cloud model, your question and the few notes it needs are sent to that provider (OpenRouter, Anthropic, or Claude Code's service). Free models may use what they receive for training: check [OpenRouter's privacy settings](https://openrouter.ai/settings/privacy) before sending anything sensitive.
- Imported document text goes to a cloud model only if you set that dataset's `send_to` to `cloud`.
- Photos of paper are sent to a model only if you switch on external image processing.
- The phone companion is off by default and is reachable only on your own Tailscale network, from devices you pair.
- Voice recognition uses your browser's speech service, which may process audio online (Chrome and Edge do).

**Never sent anywhere:** there is no telemetry, analytics or account with this project.

## Known limitations

- **Voice input** needs Chrome or Edge. Opera GX and Brave have no speech recognition service behind the microphone, so Jarvis explains that instead of listening.
- **Answers from documents** and the **Gmail connector** have only been tested against simulated services, not a real model or Google account.
- **Focus sessions and review pop-ups** are Windows only; on a Mac reminders appear inside Jarvis.
- **Free cloud models** change over time and have a daily allowance.
- **Setup.exe is not code-signed**, so Windows shows a warning the first time.
- Some automated test suites have known environment-dependent failures (reviews, sorting, supervisor, views, wonder, and quick capture while Jarvis is running); they are listed in the release notes.

## Planned, not yet built

These are intentions, not commitments, and nothing below is in this release: a separate command-centre view; learning from your manual categorisations; calendar and further read-only connectors; a browser capture extension; reminders when Jarvis is closed or on the phone; local speech-to-text; a local neural voice; editing and maintaining imported documents from inside Jarvis.

## Troubleshooting

- **The .bat installer can't find Python** although it's installed: Windows Settings → Apps → Advanced app settings → App execution aliases → turn off `python.exe` and `python3.exe`. (Setup.exe doesn't have this problem.)
- **Jarvis doesn't start:** the boot screen says why; details are in `logs/server.log` in the Jarvis folder.
- **The AI key isn't working:** ⚙ Settings → change the key, press **Test**.
- **The galaxy is empty:** normal until you save a note or add the example notes.
- **Microphone doesn't work:** use Chrome or Edge and allow microphone access.

## For developers

Everything is in `app/`: plain Python 3 (standard library only) and a single web page.

- `server.py` serves `viewer/` and the JSON routes on `127.0.0.1:4700`; each feature has its own module (`capture.py`, `sorting.py`, `reviews.py`, `documents.py`, …).
- Run from source: `python server.py` in `app/`, then open `http://localhost:4700`.
- Tests are plain scripts: `python test_<name>.py` (set `PYTHONUTF8=1` on Windows). They use throwaway folders and never touch your notes. `python preflight.py` checks a running instance end to end; point it at a test instance, not the one holding your notes.
- `make_share.py` builds a clean public copy and refuses it if it finds keys, personal files or identifying details.

## Third-party software

Loaded by the web page at runtime from public CDNs (not included in this repository):
- [three.js](https://threejs.org) r128 and its examples 0.128.0: MIT licence
- [3d-force-graph](https://github.com/vasturiano/3d-force-graph) 1.71.3: MIT licence
- [MediaPipe Tasks Vision](https://github.com/google-ai-edge/mediapipe) 0.10.14 (webcam posture): Apache License 2.0

Installed alongside Jarvis by Setup.exe when needed: [Python](https://www.python.org): Python Software Foundation Licence.

Optional, not included: [Graphify](https://pypi.org/project/graphifyy/) (Apache License 2.0) can produce code maps that Jarvis reads; [Ollama](https://ollama.com) for local models; [Tailscale](https://tailscale.com) for the phone companion.

## Licence

Jarvis 5.8.0 and later: **Jarvis Personal Use Licence 1.0** ([LICENSE](LICENSE)), copyright Skidzy32. Free for personal, non-commercial use and for evaluation; commercial use or redistribution needs written permission. This is a source-available licence, not an open-source one. Versions up to 5.0.0 were released under the MIT License, and anyone who received them keeps those rights. Third-party components keep their own licences.

