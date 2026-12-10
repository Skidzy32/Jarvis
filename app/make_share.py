"""
make_share.py, 4.4.0: build a clean copy of Jarvis to share.

    python make_share.py                  -> ..\\jarvis-share
    python make_share.py D:\\somewhere\\jarvis

Copies ONLY the program: the code, the viewer page, the demo notes
(examples/), the starters and the README. It never copies your notes,
config.json (your key), usage data, focus history, logs or review
settings -- they aren't on the list, and after copying, the new folder is
scanned for anything that looks like a key or a personal file. If the scan
finds something, the copy is deleted and it says what it found.

4.4.0 layout, so a visitor sees only what matters:

    README.md, LICENSE                 what it is, how to install
    Install Jarvis (Mac).command       the Mac installer
    Install Jarvis (Windows).bat       a backup for Windows (Setup.exe is the main way)
    installer/jarvis.iss               recipe for Jarvis-Setup.exe
    .github/workflows/                 GitHub builds Jarvis-Setup.exe from that recipe
    app/                               the program itself

and it's tagged v<VERSION>, so `git push --follow-tags` makes GitHub build
Jarvis-Setup.exe and publish it under Releases.

The new folder has no git history, so nothing from your own history comes
with it. Standard library only.
"""

import os
import re
import shutil
import subprocess
import sys

VERSION = "5.8.0"
GITATTRIBUTES = """# Line endings that work on each system, whatever git settings the uploader has.
*.bat      text eol=crlf
*.command  text eol=lf
*.py       text eol=lf
*.md       text eol=lf
*.html     text eol=lf
*.pyw      text eol=lf
*.iss      text eol=crlf
*.yml      text eol=lf
*.png      binary
*.ico      binary
*.icns     binary
*.bmp      binary
"""
MAC_STARTER = "Start Jarvis (Mac).command"

HERE = os.path.dirname(os.path.abspath(__file__))
SHARE_FILES = ["Start Jarvis.bat", "Stop Jarvis.bat", "Start Jarvis (Mac).command", "README.md", "LICENSE",
               "CHANGELOG.md",                                                # 5.8.0: versioned release notes
               ".gitignore", os.path.join("viewer", "index.html"), os.path.join("viewer", "boot.html"),
               os.path.join("viewer", "devices.html"),                       # the PC's pairing page
               os.path.join("viewer", "galaxy.js"), os.path.join("viewer", "galaxy-cinematic.js"), os.path.join("viewer", "graphify.html"),
               os.path.join("viewer", "hud.js"), os.path.join("viewer", "hud.css"),
               os.path.join("viewer", "maps.js"), os.path.join("viewer", "maps.css"),  # the shared galaxy; Graphify view
               "jarvis_launcher.pyw", "Install Jarvis.bat", "Install Jarvis (Mac).command",
               os.path.join("installer", "jarvis.iss"), os.path.join("installer", "build-installer.yml"),
               os.path.join("installer", "wizard-large.bmp"), os.path.join("installer", "wizard-small.bmp")]
SHARE_DIRS = ["examples", "browser_launchers", "assets", os.path.join("viewer", "assets"),
              "apps",  # 5.6.0: the integrations package
              os.path.join("viewer", "m"),  # Jarvis Mobile, the phone app
              os.path.join("docs", "screenshots")]  # 5.8.0: README pictures (example data only)
# 4.4.0: these sit at the top of the shared copy; everything else goes in app/.
APP_DIR = "app"
TOP_LEVEL = {"README.md", "LICENSE", "CHANGELOG.md", ".gitignore", "Install Jarvis (Mac).command",
             os.path.join("installer", "jarvis.iss"),
             os.path.join("installer", "wizard-large.bmp"), os.path.join("installer", "wizard-small.bmp")}
TOP_RENAME = {"Install Jarvis.bat": "Install Jarvis (Windows).bat",     # copied to the top, under these names
              # kept in installer/ here (tools can't write into .github); GitHub needs it in .github/workflows
              os.path.join("installer", "build-installer.yml"): os.path.join(".github", "workflows", "build-installer.yml")}
MAC_COMMANDS = ["Install Jarvis (Mac).command", "app/Start Jarvis (Mac).command"]
NEVER = {"config.json", "focus_ledger.json", "review_settings.json", "graph-data.js", "server.log", "overlay_position.json",
         "app_tokens.json"}  # 5.6.0: connector credentials (apps/tokens.py)
NEVER_DIRS = {"notes", "usage", "logs", "__pycache__", ".git", "jarvis-profiles"}
KEY_RE = re.compile(r"sk-or-v1-[0-9a-f]{20,}|sk-[A-Za-z0-9]{32,}")
# 5.8.0: more secrets and things that identify a person or a machine.
SECRET_RE = re.compile(r"sk-ant-api\d\d-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
                       r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
# Made-up user folders the tests use (C:\Users\x\..., /Users/sam/...); any other name is refused.
PLACEHOLDER_USERS = r"(?:Public|Default|Shared|runner|x|me|you|user|username|name|sam|claude_fan)\b"
IDENTITY_RES = [
    (re.compile(r"\b[A-Za-z]:[\\/]+Users[\\/]+(?!" + PLACEHOLDER_USERS + r"|[<%{$])[^\\/\s\"'<>]+", re.I), "a Windows user-folder path"),
    (re.compile(r"(?<![\w.])/(?:Users|home)/(?!" + PLACEHOLDER_USERS + r"|[<$])[a-z][\w.-]*/", re.I), "a Mac/Linux home-folder path"),
    (re.compile(r"\b[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b", re.I), "a Tailscale machine name"),
    (re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"), "a Tailscale address (100.64/10 range)"),
    (re.compile(r"\b(?:DESKTOP|LAPTOP)-[A-Z0-9]{6,}\b"), "a Windows computer name"),
]
# Addresses at personal mail providers; tests use only these made-up people.
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@(?:gmail|googlemail|outlook|hotmail|live|icloud|me|yahoo|proton|protonmail)\.[a-z.]+\b", re.I)
FICTIONAL_LOCAL = {"alice", "bob", "carol", "dave", "erin", "frank", "grace"}
# The publisher's own names, e-mail addresses, device and folder names live in a private
# list OUTSIDE every repository (one term per line, # for comments), so the shared code
# never contains them. Without it the copy is refused: the check fails closed.
TERMS_FILE = os.environ.get("JARVIS_SHARE_TERMS") or os.path.join(os.path.expanduser("~"), ".jarvis-share-terms.txt")
LICENCE_PENDING = "LICENCE NOT YET CHOSEN"
BINARY = (".png", ".ico", ".icns", ".bmp", ".jpg", ".jpeg", ".gif", ".webp")


def private_terms(path=None):
    """[(term, regex)] from the private terms file, or None when it is missing or empty."""
    path = path or TERMS_FILE
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError:
        return None
    terms = [x.strip() for x in lines if x.strip() and not x.strip().startswith("#")]
    out = []
    for term in terms:
        words = [re.escape(w) for w in re.split(r"[\s_-]+", term) if w]
        out.append((term, re.compile(r"(?<![A-Za-z0-9])" + r"[\s_-]*".join(words) + r"(?![A-Za-z0-9])", re.I)))
    return out or None


def check_text(text, terms):
    """Reasons this text can't be shared (without repeating the private term itself)."""
    found = []
    if KEY_RE.search(text) or SECRET_RE.search(text):
        found.append("something that looks like a key or secret")
    for rx, what in IDENTITY_RES:
        if rx.search(text):
            found.append(what)
    if any(m.group(1).lower() not in FICTIONAL_LOCAL for m in EMAIL_RE.finditer(text)):
        found.append("a personal e-mail address")
    for i, (_term, rx) in enumerate(terms or []):
        if rx.search(text):
            found.append(f"private term #{i + 1} from the terms list")
    return found


def files_to_share():
    out = [f for f in sorted(os.listdir(HERE)) if f.endswith(".py") and os.path.isfile(os.path.join(HERE, f))]
    out += [f for f in SHARE_FILES if os.path.isfile(os.path.join(HERE, f))]
    for d in SHARE_DIRS:
        for root, dirs, files in os.walk(os.path.join(HERE, d)):
            dirs[:] = [x for x in dirs if x not in NEVER_DIRS]
            out += [os.path.relpath(os.path.join(root, f), HERE) for f in files]
    return out


def shared_places(rel):
    """Where a program file goes in the shared copy (4.4.0): top level or app/."""
    if rel in TOP_LEVEL or rel.startswith(os.path.join("docs", "screenshots") + os.sep):
        return [rel]
    if rel in TOP_RENAME:
        return [TOP_RENAME[rel]]
    return [os.path.join(APP_DIR, rel)]


def scan(folder, terms_path=None):
    """Anything that shouldn't be in a shared copy."""
    problems = []
    terms = private_terms(terms_path)
    if terms is None:
        problems.append(f"no private terms list at {terms_path or TERMS_FILE} (your names, e-mails, "
                        "computer and folder names, one per line): the identity check can't run")
    for root, dirs, files in os.walk(folder):
        if root == folder:
            # 4.4.0: the shared copy's own git history is expected (updating an
            # existing jarvis-share); it isn't part of the copy being checked.
            dirs[:] = [d for d in dirs if d != ".git"]
        for d in dirs:
            if d in NEVER_DIRS:
                problems.append(f"folder {os.path.relpath(os.path.join(root, d), folder)}")
        for f in files:
            p = os.path.join(root, f)
            rel = os.path.relpath(p, folder)
            if f in NEVER:
                problems.append(f"personal file {rel}")
                continue
            if f.lower().endswith(BINARY):
                # Pictures: check embedded text (PNG tEXt/iTXt, EXIF) for names and paths.
                try:
                    raw = open(p, "rb").read().decode("latin-1")
                except OSError:
                    continue
                for why in check_text(raw, terms):
                    if why != "something that looks like a key or secret":
                        problems.append(f"{why} in {rel}")
                continue
            try:
                with open(p, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            for why in check_text(text, terms):
                problems.append(f"{why} in {rel}")
            if f == "LICENSE" and LICENCE_PENDING in text:
                problems.append("LICENSE still says the licence hasn't been chosen")
    return problems


def main(dest=None):
    dest = os.path.abspath(dest or os.path.join(HERE, "..", "jarvis-share"))
    if os.path.commonpath([dest, HERE]) == HERE:
        sys.exit("Pick a folder outside the Jarvis folder.")
    if os.path.exists(dest) and os.listdir(dest):
        if os.path.isdir(os.path.join(dest, ".git")):
            # Updating an existing shared copy: replace the program files, keep its git history.
            for name in os.listdir(dest):
                if name != ".git":
                    p = os.path.join(dest, name)
                    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        else:
            sys.exit(f"{dest} already has files in it. Pick an empty or new folder.")
    files = files_to_share()
    for rel in files:
        for target in shared_places(rel):
            target = os.path.join(dest, target)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(HERE, rel), target)
    problems = scan(dest)
    if problems:
        for name in os.listdir(dest):
            if name != ".git":
                p = os.path.join(dest, name)
                shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
        print("STOPPED -- the copy was removed because it contained:")
        for p in problems:
            print("  -", p)
        return 1
    with open(os.path.join(dest, ".gitattributes"), "w", encoding="utf-8", newline="\n") as f:
        f.write(GITATTRIBUTES)
    git_ready = make_repo(dest)
    print(f"Clean copy made: {dest}")
    print("  Layout: README, LICENSE, the two installers, and everything else tidied into app/.")
    print(f"  {len(files)} files. Not included: your notes, config.json (your key), usage data, logs, history.")
    print("  Checked: no personal files and nothing that looks like a key.")
    if git_ready:
        print(f"  Git: saved as '{git_ready}' in a fresh repository (Mac starter marked runnable).")
    else:
        print("  The git step was skipped (git not found, or the reason is above): nothing was committed or tagged.")
    return 0


def make_repo(dest):
    """Fresh git repository (or a new commit in an existing shared one), with
    the Mac starter marked as runnable -- Windows can't record that itself."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=dest, capture_output=True, text=True)
    try:
        if git("--version").returncode != 0:
            return None
    except OSError:
        return None
    if not os.path.isdir(os.path.join(dest, ".git")):
        if git("init", "-b", "main").returncode != 0 and git("init").returncode != 0:
            return None
    git("add", "-A")
    for cmd in MAC_COMMANDS:
        if os.path.exists(os.path.join(dest, cmd)):
            git("update-index", "--chmod=+x", cmd)
    # 5.8.0: the commit and tag go public with whatever name and e-mail git has, so
    # only a GitHub no-reply address is accepted (set it in the shared folder:
    # git config user.name <name>; git config user.email <id>+<name>@users.noreply.github.com).
    email = git("config", "user.email").stdout.strip()
    name = git("config", "user.name").stdout.strip()
    if not email.endswith("@users.noreply.github.com") or not name:
        print(f"  Not committed: git's e-mail here is '{email or 'unset'}'. Use your GitHub no-reply address.")
        return None
    if any(rx.search(name) for _term, rx in private_terms() or []):
        print("  Not committed: git's user.name here is on the private terms list. Set your public name.")
        return None
    msg = f"Jarvis {VERSION}"
    r = git("commit", "-m", msg)
    if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
        print("  (git commit didn't work: " + (r.stderr or r.stdout).strip()[:200] + ")")
        return None
    # 4.4.0: a version tag -- pushing it makes GitHub build Jarvis-Setup.exe.
    tag = f"v{VERSION}"
    if git("rev-parse", "-q", "--verify", f"refs/tags/{tag}").returncode != 0:
        git("tag", "-a", tag, "-m", msg)
    return msg + f" (tagged {tag})"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
