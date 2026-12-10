# Changelog

Versions are numbered `X.Y.Z`: `Y` increases for a new capability, `Z` for fixes and smaller improvements.

5.8.0 is the first public release. Earlier versions were distributed privately; versions 5.1.0 to 5.7.0 were not released separately, and their changes are listed below for reference.

---

## 5.8.0: Unified galaxy, document sources and public release (2026-12-10)

**Added**
- **One galaxy, several sources.** Your notes are shown by default in the cinematic galaxy. Other read-only datasets (a code map, a folder of documents) can be switched on beside them in the ✦ SOURCES panel; the choice is remembered per browser. `/?map=<name>` opens one source on its own. The classic look remains available at `?look=classic`.
- **A folder of Markdown documents as a galaxy source** (`python docs_galaxy.py import <folder> --name <name>`). Top-level folders become systems and documents become stars; document text is readable, read-only, in the details panel. A folder README can mark folders or files as sensitive so they are left out; `preview` shows what would be indexed and why.
- **Answers from your documents, with sources.** Questions can be answered from imported documents, searched locally. Every passage is labelled current or historical, and answers end with a Sources line. Document text is only sent to an AI model if you allow it per dataset (`document_sources.<name>.send_to`: `none`, `local` (default) or `cloud`); otherwise Jarvis quotes the passages itself.

**Also included for the first time in a public release**
- **Local AI (optional):** connect to Ollama on your own computer, pick the local model for a conversation by hand, and keep saved local conversations and memories (`remember that…`, recall, forget). Nothing is sent to the internet in local mode.
- **Phone companion (optional):** a small installable web app for your phone, offline capture with confirmed sync, chat, settings and improvement requests. It is off by default and is reached only through your own Tailscale network after pairing a device on the PC.
- **Factual tone by default:** Jarvis no longer calls you "sir" unless you choose it. You can pick sir, madam, your name or nothing.
- **Conversation quality:** better handling of who said what, corrections and follow-up questions.
- **Improvements list:** feature requests and bug reports from the PC or phone, kept as records only.

**Changed**
- **Licence:** from 5.8.0, the Jarvis Personal Use Licence 1.0 (source-available; personal use and evaluation; copyright Skidzy32). Earlier MIT releases keep their MIT rights.
- First-run setup can be completed without an AI provider; onboarding text describes AI as optional.
- `make_share.py`, which builds a shareable copy, now also refuses copies containing personal folder paths, device or network names, personal e-mail addresses, further key formats or a missing licence.

**Testing:** automated test suites and a fresh installation with the fictional example data. Answers from documents have not yet been tested with a real AI model.

**Known limitations:** see the README's *Known limitations* section.

## 5.7.0: Knowledge maps (2026-12-10)
- Knowledge maps inside the Jarvis page (`/?map=<dataset>`): read-only map nodes that never mix with your notes.
- The cinematic galaxy look: 16-colour palette, shared on-screen controls, glow off by default, an "Unlabelled" filter.
- Importing and refreshing maps produced by the optional Graphify tool (`graphify_galaxy.py`); datasets live in `graphify-data/` or a folder you set as `graphify_data_dir`.

## 5.6.2: Gmail read-only connector (2026-10-11)
- Optional Gmail connector with read-only permission only: search and read, no write, send or delete. Sign-in uses your own Google client with PKCE; tokens are stored encrypted for your Windows account.
- Tested against a simulated Google service only; not yet tried with a real account.

## 5.6.1: Account routing, multi-source search and privacy gate (2026-10-11)
- Questions are routed to the right connected account without a model; several accounts can be searched at once with a deadline.
- A privacy gate decides, per account, whether any excerpt may be given to an AI model (off unless you allow it).

## 5.6.0: Integrations foundation (2026-10-11)
- A connector contract and registry for read-only integrations, a multi-account model and an encrypted token store. No provider is active by default.

## 5.5.0: Capture hardening (2026-10-11)
- Notes being sorted show as processing or failed, with a retry; notes are never lost or edited when a model call fails.
- A duplicate guard for text captured twice within ten minutes.

## 5.4.9: Insight and decision intelligence (2026-09-28)
- Repeated decisions and repeated postponements are noticed, with the evidence shown.

## 5.4.8: Paper and image reading (2026-09-28)
- Read a photo of a handwritten or printed page into a note, marking unclear words. Off unless you allow external image processing.

## 5.4.7: AI reliability (2026-09-28)
- Structured model calls with one repair attempt, an optional second-opinion check, a fallback answer when models fail, and typed "undo".

## 5.4.6: Voice and capture polish (2026-09-28)
- Clear explanations when the microphone or speech recognition fails, instead of silence; a calmer, more consistent voice.

## 5.4.3: Capture and focus-card fixes
- Fixes to capture and to the focus countdown card.

## 5.4.2: AI-assisted insight interpretation
- Optional AI interpretation of the patterns Jarvis notices, clearly marked as interpretation.

## 5.4.1: Insight foundation
- Stalled projects and slipping commitments noticed from your own notes.

## 5.3.1: Routine engine hardening
## 5.3.0: Routine engine
- Morning, evening and weekly routines run on a schedule.

## 5.2.0: Skill registry
- Jarvis's abilities are registered in one place, each with its own checks.

## 5.1.0: Quick capture
- A hotkey to capture a thought from anywhere on Windows.

## 5.0.0: Capture layer
- Typed, pasted, spoken and clipboard capture into an inbox, sorted into categories.

## 4.9.0: Optional stronger AI
## 4.8.0: Model learning and benchmarking
## 4.7.0: Model-independent core
## 4.6.0: Retrieval and routing (local, no embeddings)
## 4.5.0: Data model (records, provenance, history)
## 4.4.1: Opera GX launch fix
## 4.4.0: Setup.exe installer and tidy repository layout
## 4.3.0: First-run wizard and newcomer fixes
## 4.0.0: Sharing with friends and family (Windows and Mac installers)
