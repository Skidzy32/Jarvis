"""
2026-10-18 mic repair: the page's voice-input logic, run for real in Node
(pulled out of viewer/index.html, so the test checks the shipped code), plus
a syntax check of the page's whole inline script. Skips the Node parts, and
says so, when Node isn't installed. Nothing here touches notes or config.
Run: python test_viewer_voice.py
"""
import json
import os
import re
import shutil
import subprocess
import tempfile

PASS = FAIL = 0
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = open(os.path.join(HERE, "viewer", "index.html"), encoding="utf-8").read()


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def grab(name):
    """The source of `function name(...) {...}` from the page (brace-matched)."""
    m = re.search(r"\nfunction " + re.escape(name) + r"\(", PAGE)
    i = PAGE.index(") {", m.end()) + 2         # the body, not a destructured parameter
    depth = 0
    for j in range(i, len(PAGE)):
        depth += {"{": 1, "}": -1}.get(PAGE[j], 0)
        if depth == 0:
            return PAGE[m.start():j + 1]
    raise ValueError(name)


def const(name):
    m = re.search(r"\nconst " + re.escape(name) + r" = [^\n]*;", PAGE)
    return m.group(0)


print("Test 1: the page's own code, in plain sight")
check("listening ignores Jarvis's own voice while he speaks", "isOwnVoice(bare, speechSynthesis.speaking" in PAGE)
check("speech ending is timed, for the echo guard", PAGE.count("lastSpeechEnd = Date.now()") == 2)
check("the two-minute ceiling restarts whenever something is heard", "armSafetyTimer();                       // something was heard" in PAGE)
check("a quiet browser-ended run carries on while the mic is still switched on", "restarts < MAX_QUIET_RESTARTS" in PAGE)
check("no always-on listening: the mic only starts from the button (or the one-shot focus question)",
      PAGE.count("recognition.start()") == 1 and "micBtn.addEventListener('click'" in PAGE)
check("Settings says which browsers can take voice input", "Talking to Jarvis needs Chrome or Edge" in PAGE)

node = shutil.which("node")
if not node:
    print("  (Node isn't installed: skipping the run-for-real checks)")
else:
    print("Test 2: the page's whole inline script parses")
    scripts = re.findall(r"<script>(.*?)</script>", PAGE, re.S)
    d = tempfile.mkdtemp(prefix="jarvis-voice-")
    try:
        main = max(scripts, key=len)
        p = os.path.join(d, "page.js")
        open(p, "w", encoding="utf-8").write(main)
        r = subprocess.run([node, "--check", p], capture_output=True, text=True)
        check("node --check passes on the main script" + (f": {r.stderr[:300]}" if r.returncode else ""), r.returncode == 0)

        print("Test 3: the mic's decisions, run in Node")
        harness = "\n".join([
            "const INTERRUPT_WORDS = new Set(['stop', 'wait']);",
            const("NO_SPEECH_SERVICE"), const("USE_ANOTHER_BROWSER"), const("QUICK_FAIL_MS"), const("ECHO_TAIL_MS"),
            grab("speechBrowser"), grab("micErrorMessage"), grab("micEndVerdict"), grab("isOwnVoice"),
            "const out = {};",
            "const UA = {opera: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 OPR/114.0.0.0',",
            " operagx: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36 OPR/114.0.0.0 (Edition GX)',",
            " chrome: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36',",
            " edge: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0',",
            " firefox: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0'};",
            "out.browsers = Object.fromEntries(Object.entries(UA).map(([k, v]) => [k, speechBrowser(v, {})]));",
            "out.brave = speechBrowser(UA.chrome, {brave: {}});",
            "out.err = {};",
            "for (const b of ['opera', 'brave', 'chrome', 'edge']) for (const c of ['not-allowed', 'network', 'audio-capture', 'no-speech', 'aborted', 'service-not-allowed', 'weird'])",
            "  out.err[b + ':' + c] = micErrorMessage(c, b);",
            "out.oldCall = micErrorMessage('network');",
            "out.end = {",
            " quickOpera: micEndVerdict({ms: 300, heard: false, errored: false, userStopped: false, browser: 'opera'}),",
            " quickChrome: micEndVerdict({ms: 300, heard: false, errored: false, userStopped: false, browser: 'chrome'}),",
            " longQuiet: micEndVerdict({ms: 8000, heard: false, errored: false, userStopped: false, browser: 'chrome'}),",
            " heard: micEndVerdict({ms: 300, heard: true, errored: false, userStopped: false, browser: 'chrome'}),",
            " stopped: micEndVerdict({ms: 300, heard: false, errored: false, userStopped: true, browser: 'opera'}),",
            " errored: micEndVerdict({ms: 300, heard: false, errored: true, userStopped: false, browser: 'opera'})};",
            "out.echo = {speakingHello: isOwnVoice('hello there', true, 1000, 0), speakingStop: isOwnVoice('stop', true, 1000, 0),",
            " justAfter: isOwnVoice('fine thanks', false, 1300, 1000), later: isOwnVoice('what is next', false, 5000, 1000),",
            " idle: isOwnVoice('what is next', false, 5000, 0)};",
            "console.log(JSON.stringify(out));",
        ])
        hp = os.path.join(d, "harness.js")
        open(hp, "w", encoding="utf-8").write(harness)
        r = subprocess.run([node, hp], capture_output=True, text=True)
        check("the harness runs" + (f": {r.stderr[:300]}" if r.returncode else ""), r.returncode == 0)
        out = json.loads(r.stdout) if r.returncode == 0 else {}
        b = out.get("browsers", {})
        check("Opera and Opera GX are recognised", b.get("opera") == "opera" and b.get("operagx") == "opera")
        check("Chrome, Edge, Firefox and Brave are told apart",
              b.get("chrome") == "chrome" and b.get("edge") == "edge" and b.get("firefox") == "firefox" and out.get("brave") == "brave")
        e = out.get("err", {})
        check("Opera's 'network' failure names the real cause and the fix",
              "Opera GX" in (e.get("opera:network") or "") and "Chrome or Edge" in e.get("opera:network", "")
              and "network connection" not in e.get("opera:network", ""))
        check("Brave's failure says the same", "Brave" in (e.get("brave:not-allowed") or "") and "Chrome or Edge" in e.get("brave:not-allowed", ""))
        check("in Chrome a denied mic says how to allow it", "site settings" in (e.get("chrome:not-allowed") or ""))
        check("in Chrome a network failure says the speech service is online",
              "speech service" in (e.get("chrome:network") or "") and "online" in e.get("chrome:network", ""))
        check("a missing microphone says to check Windows' input device", "input device" in (e.get("edge:audio-capture") or ""))
        check("no-speech and aborted stay quiet", all(e.get(f"{x}:{c}") is None for x in ("opera", "chrome") for c in ("no-speech", "aborted")))
        check("an unknown code still explains itself", bool(e.get("chrome:weird")))
        check("the older one-argument call still works", "speech service" in (out.get("oldCall") or ""))
        en = out.get("end", {})
        check("Opera stopping straight away is explained", "Opera GX" in (en.get("quickOpera") or ""))
        check("Chrome stopping straight away is explained", "straight away" in (en.get("quickChrome") or ""))
        check("a long quiet run ending, something heard, the user's stop, or an already-reported error: no extra message",
              all(en.get(k) is None for k in ("longQuiet", "heard", "stopped", "errored")))
        ec = out.get("echo", {})
        check("while Jarvis speaks, what the mic hears is ignored...", ec.get("speakingHello") is True)
        check("...except 'stop', which still interrupts him", ec.get("speakingStop") is False)
        check("just after he stops, the tail of his voice is ignored", ec.get("justAfter") is True)
        check("your next sentence afterwards is heard", ec.get("later") is False and ec.get("idle") is False)
    finally:
        shutil.rmtree(d, ignore_errors=True)

print(f"\n{PASS} passed, {FAIL} failed")
