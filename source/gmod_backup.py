"""Keep Garry's Mod Workshop addons that get deleted or hidden on Steam.

The window is in app.py. Nothing here changes or deletes Steam's own files.
"""
import ctypes
import filecmp
import json
import logging
import lzma
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
import winreg
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP = "GMod Addon Backup"
VERSION = "1.0.0"

# Settings and logs live here, because the program itself may be in a read-only folder.
DATA = Path(os.environ["LOCALAPPDATA"]) / "GModAddonBackup"
CONFIG = DATA / "config.json"  # optional keys: backup_folder, steam_libraries (a list)
STATE = DATA / "state.json"
LOCK = DATA / ".lock"
SERVICE_LOCK = DATA / ".service.lock"
VAULT = "GModAddonVault"    # made in each Steam library; holds the protected copies
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = APP
POLL_SECONDS = 15           # how often to check whether Steam is running
SCAN_EVERY = 60 * 60        # while Steam stays open
PROTECT_EVERY = 5 * 60      # picks up newly downloaded addons
RETRY_AFTER = 10 * 60       # after a failed run, such as Steam being down or a full drive
TAKEOVER_LIMIT = 30 * 60    # how long a new version waits for the old one to stop
API = "https://api.steampowered.com/ISteamRemoteStorage/GetPublishedFileDetails/v1/"
VISIBILITY = {1: "friends-only", 2: "private"}  # 3 is unlisted: still on Steam
NO_WINDOW = subprocess.CREATE_NO_WINDOW

log = logging.getLogger("gmod_backup")


class Problem(Exception):
    """An error to show the user without a traceback."""


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise Problem(f"{path.name} is not valid JSON: {e}")


def save_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(10):
        try:
            return os.replace(tmp, path)
        except PermissionError:  # the window and the service can touch it at the same moment
            if attempt == 9:
                raise
            time.sleep(0.1)


# ---------------------------------------------------------------- finding addons

def steam_libraries():
    """Every Steam library folder on this PC."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
    except OSError:
        raise Problem('Steam was not found. Set "steam_libraries" in config.json.')
    libraries = [steam]
    vdf = steam / "steamapps" / "libraryfolders.vdf"
    if vdf.exists():
        text = vdf.read_text(encoding="utf-8", errors="replace")
        libraries += [Path(p.replace("\\\\", "\\"))
                      for p in re.findall(r'"path"\s+"([^"]+)"', text)]
    return list({os.path.normcase(os.path.normpath(p)): p for p in libraries}.values())


def get_libraries(config):
    return [Path(p) for p in config.get("steam_libraries") or steam_libraries()]


def id_folders(parent):
    """Map Workshop ID -> {path inside its folder: file} for every ID folder."""
    if not parent.is_dir():
        return {}
    return {d.name: {f.relative_to(d).as_posix(): f for f in sorted(d.rglob("*")) if f.is_file()}
            for d in parent.iterdir() if d.name.isdecimal() and d.is_dir()}


def steam_files(library):
    return id_folders(library / "steamapps" / "workshop" / "content" / "4000")


def addons_folder(library):
    return library / "steamapps" / "common" / "GarrysMod" / "garrysmod" / "addons"


def find_addons(libraries):
    """Map Workshop ID -> {"files": [...], "in_steam": bool}. No files means all are gone."""
    addons = {}
    for lib in libraries:
        live, vault = steam_files(lib), id_folders(lib / VAULT)
        for id_ in live.keys() | vault.keys():
            # Read the protected copies where possible: Steam can't remove them mid-backup.
            files = {**live.get(id_, {}), **vault.get(id_, {})}
            entry = addons.setdefault(id_, {"files": [], "in_steam": False})
            entry["files"] += [files[rel] for rel in sorted(files)]
            entry["in_steam"] |= bool(live.get(id_))
    for lib in libraries:
        # Old-style downloads: garrysmod/addons/some_name_123456789.gma
        for gma in addons_folder(lib).glob("*.gma"):
            match = re.search(r"(?:^|_)(\d{6,})$", gma.stem)
            if match and not addons.get(match[1], {}).get("files"):
                addons[match[1]] = {"files": [gma], "in_steam": True}
    return addons


# ---------------------------------------------------------------- protecting addons

def protect(libraries):
    """Give every addon file a second name (a hard link) outside Steam's folders.

    Both names share the same data, so this takes no extra space. If Steam deletes
    its name, the data stays available under ours.
    """
    added, failed = set(), {}
    for lib in libraries:
        vault = lib / VAULT
        for id_, files in steam_files(lib).items():
            for rel, src in files.items():
                dst = vault / id_ / rel
                try:
                    if dst.exists() and os.path.samefile(src, dst):
                        continue
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dst.with_name(dst.name + ".linking")
                    tmp.unlink(missing_ok=True)
                    os.link(src, tmp)
                    os.replace(tmp, dst)
                    added.add(id_)
                except FileNotFoundError:
                    pass  # Steam moved it while we were looking
                except OSError as e:
                    failed[id_] = e
    if added:
        log.info("Protected %d addons from being deleted by Steam.", len(added))
    if failed:
        id_, error = next(iter(failed.items()))
        log.warning("Could not protect %d addons. First one: %s: %s", len(failed), id_, error)


def release(libraries, status):
    """Drop protected files that are out of date or no longer wanted.

    Only for addons that Steam has just confirmed are still public. Those can always be
    downloaded again, so copies of removed addons are never touched.
    """
    for lib in libraries:
        live = steam_files(lib)
        for id_, files in id_folders(lib / VAULT).items():
            if status.get(id_) != "ok":
                continue
            for rel, path in files.items():
                if rel not in live.get(id_, {}):
                    try:
                        path.unlink()
                    except OSError as e:
                        log.warning("Could not remove old protected file %s: %s", path, e)
            if not live.get(id_):
                shutil.rmtree(lib / VAULT / id_, ignore_errors=True)


def clean_name(title):
    """A title as a file name that Garry's Mod accepts."""
    return re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:60].strip("_") or "addon"


def export(files, folder, name, addons_only=False):
    """Copy addon files to a folder as ready-to-use files, unpacking old compressed ones.

    Never overwrites a different file that is already there. Returns the paths.
    """
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"{name}.part"
    paths = []
    try:
        for src in files:
            with (lzma.open if src.suffix.lower() == ".bin" else open)(src, "rb") as f:
                kind = {b"GMAD": ".gma", b"GMS3": ".gms", b"DUPE": ".dupe"}.get(f.read(4))
                if addons_only and kind != ".gma":
                    continue
                f.seek(0)
                with open(part, "wb") as out:
                    shutil.copyfileobj(f, out, 1 << 20)
            number = 1
            while True:
                prefix = f"{number}_" if number > 1 else ""
                dst = folder / f"{prefix}{name}{kind or src.suffix}"
                if not dst.exists():
                    os.replace(part, dst)
                    break
                if filecmp.cmp(part, dst, shallow=False):
                    break
                number += 1
            paths.append(dst)
    except (lzma.LZMAError, EOFError) as e:
        raise Problem(f"{src.name} is damaged: {e}")
    finally:
        part.unlink(missing_ok=True)
    return paths


def put_back(config, id_):
    """Make a removed addon playable again by placing it in garrysmod/addons."""
    libraries = get_libraries(config)
    addon = find_addons(libraries).get(id_)
    if not addon or not addon["files"]:
        raise Problem("No copy of this addon is left on this PC.")
    if addon["in_steam"]:
        raise Problem("This addon is still installed, so there is nothing to put back.")
    target = next((addons_folder(l) for l in libraries if addons_folder(l).is_dir()), None)
    if not target:
        raise Problem("The Garry's Mod addons folder was not found.")
    if not export(addon["files"], target, f"{clean_name(gma_title(addon['files']))}_{id_}", True):
        raise Problem("This is a save or dupe rather than an addon, so it can't be put back.")
    log.info("Put addon %s back in the game. Restart Garry's Mod to load it.", id_)


# ---------------------------------------------------------------- saving to the backup folder

def desktop():
    """The desktop's real location, which may be inside OneDrive."""
    folder_id = uuid.UUID("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}").bytes_le
    path = ctypes.c_wchar_p()
    failed = ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(path))
    result = None if failed else path.value
    ctypes.windll.ole32.CoTaskMemFree(path)
    return Path(result) if result else Path.home() / "Desktop"


def backup_folder(config):
    return Path(config.get("backup_folder") or desktop() / APP)


def save_removed(config, state, addons):
    """Copy removed addons to the backup folder. Returns how many failed."""
    folder = backup_folder(config)
    done = state.setdefault("saved", {}).setdefault(str(folder), {})
    saved = failed = 0
    for a in addons:
        if a["status"] in ("ok", "unknown") or not a["files"]:
            continue
        try:
            stamp = [[p.name, p.stat().st_size, p.stat().st_mtime_ns] for p in a["files"]]
            old = done.get(a["id"])
            if old and old["stamp"] == stamp and all((folder / n).is_file() for n in old["names"]):
                continue
            log.info("Saving %s...", a["title"])
            paths = export(a["files"], folder, f"{clean_name(a['title'])}_{a['id']}")
            done[a["id"]] = {"stamp": stamp, "names": [p.name for p in paths]}
            saved += 1
        except (OSError, Problem) as e:
            failed += 1
            done.pop(a["id"], None)
            log.error("Could not save %s: %s", a["title"], e)
    if saved:
        log.info("Saved %d removed addon%s to %s", saved, "" if saved == 1 else "s", folder)
    return failed


def gma_title(files):
    """Read the addon name out of a .gma header."""
    for path in files:
        try:
            with (lzma.open if path.suffix.lower() == ".bin" else open)(path, "rb") as f:
                data = f.read(4096)
        except (OSError, lzma.LZMAError, EOFError):
            continue
        if data[:4] != b"GMAD" or len(data) < 23:
            continue
        pos = 21  # magic, version byte, 8-byte SteamID, 8-byte timestamp
        if data[4] > 1:  # list of required content, ended by an empty string
            while data[pos:pos + 1] not in (b"\0", b""):
                end = data.find(b"\0", pos)
                if end < 0:
                    break
                pos = end + 1
            pos += 1
        return data[pos:].split(b"\0", 1)[0].decode("utf-8", "replace").strip()
    return ""


# ---------------------------------------------------------------- asking Steam

def fetch_details(ids):
    """Ask Steam's public API about each ID. No account or key needed."""
    details = {}
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        form = {"itemcount": len(batch)}
        form.update({f"publishedfileids[{i}]": x for i, x in enumerate(batch)})
        body = urllib.parse.urlencode(form).encode()
        for attempt in range(4):
            try:
                with urllib.request.urlopen(API, body, timeout=30) as r:
                    items = json.load(r)["response"]["publishedfiledetails"]
                break
            except (OSError, ValueError, KeyError) as e:
                if attempt == 3:
                    raise Problem(f"Could not reach the Steam Workshop: {e}")
                time.sleep(2 ** attempt)
        details.update({x["publishedfileid"]: x for x in items})
    return details


def classify(item):
    """Return 'ok', 'unknown', or why the addon is no longer public."""
    if not item:
        return "unknown"
    if item.get("result") == 9:
        # Steam gives anonymous callers the same answer for both cases.
        return "deleted or hidden"
    if item.get("result") != 1:
        return "unknown"
    if item.get("banned"):
        return "banned"
    return VISIBILITY.get(item.get("visibility", 0), "ok")


def scan(config, state):
    libraries = get_libraries(config)
    protect(libraries)  # first, so it happens even if Steam's website is down
    files = find_addons(libraries)
    if not files:
        raise Problem("No Workshop addons found in: " + ", ".join(map(str, libraries)))
    log.info("Checking %d addons with Steam...", len(files))
    details = fetch_details(sorted(files, key=int))
    known = state.setdefault("known", {})
    addons = []
    for id_, found in files.items():
        paths = found["files"]
        item = details.get(id_)
        status = classify(item)
        if item and item.get("result") == 1:
            # Remember this now: Steam stops sharing it once the addon is gone.
            known[id_] = {k: item.get(k) for k in
                          ("title", "creator", "description", "time_created", "time_updated")}
        title = (known.get(id_) or {}).get("title") or gma_title(paths) or "(unknown name)"
        addons.append({"id": id_, "title": title, "status": status, "files": paths,
                       "in_steam": found["in_steam"], "size": sum(p.stat().st_size for p in paths)})
    release(libraries, {a["id"]: a["status"] for a in addons})
    addons.sort(key=lambda a: a["title"].lower())
    state["removed"] = [
        {**{k: a[k] for k in ("id", "title", "status", "size")},
         "copy": "Installed" if a["in_steam"] else "Protected copy" if a["files"] else "Gone"}
        for a in addons if a["status"] not in ("ok", "unknown")]
    return addons


def print_summary(addons):
    removed = [a for a in addons if a["status"] not in ("ok", "unknown")]
    lost = sum(not a["files"] for a in removed)
    unknown = sum(a["status"] == "unknown" for a in addons)
    log.info("%d of %d addons have been removed from Steam. %d are safe on this PC.",
             len(removed), len(addons), len(removed) - lost)
    if lost:
        log.info("%d were already gone before they could be protected.", lost)
    if unknown:
        log.warning("Steam gave no clear answer for %d addons. They'll be checked next run.",
                    unknown)


# ---------------------------------------------------------------- Steam service

class ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


def is_running(exe):
    """Whether a program with this file name is running."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for f in (k32.Process32FirstW, k32.Process32NextW):
        f.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = k32.CreateToolhelp32Snapshot(2, 0)  # 2 = list processes
    if snapshot == wintypes.HANDLE(-1).value:
        return False
    try:
        entry = ProcessEntry(dwSize=ctypes.sizeof(ProcessEntry))
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.szExeFile.lower() == exe:
                return True
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
        return False
    finally:
        k32.CloseHandle(snapshot)


def service_command():
    if getattr(sys, "frozen", False):  # running as the EXE
        return [sys.executable, "service"]
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return [str(pythonw if pythonw.exists() else sys.executable),
            str(Path(__file__).resolve().with_name("app.py")), "service"]


def installed_command():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return winreg.QueryValueEx(key, RUN_NAME)[0]
    except FileNotFoundError:
        return None


def install():
    command = service_command()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command))
    # Without this, the EXE's service would share, and lose, this window's temporary files.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen(command, cwd=DATA, env=env, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,
                     creationflags=NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
    log.info("Protection is on. It starts with Windows and scans while Steam is open.")


def uninstall():
    if installed_command() is None:
        raise Problem("Protection is already off.")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.DeleteValue(key, RUN_NAME)
    log.info("Protection is off. It stops within %d seconds, or once a running scan finishes.",
             POLL_SECONDS)


def service():
    """Protect addons right away, then scan for removed ones while Steam is open."""
    me = subprocess.list2cmdline(service_command())
    log.info("Service started, waiting for Steam.")
    steam_open = False
    next_run = next_protect = 0.0
    while installed_command() == me:  # uninstalling removes this, which stops the loop
        was_open, steam_open = steam_open, is_running("steam.exe")
        if steam_open != was_open:
            log.info("Steam opened." if steam_open else "Steam closed.")
            next_run = 0.0
        if steam_open and time.monotonic() >= next_run:
            code = guarded(lambda: run("scan"))
            next_run = time.monotonic() + (RETRY_AFTER if code else SCAN_EVERY)
            next_protect = time.monotonic() + PROTECT_EVERY
        elif time.monotonic() >= next_protect:
            guarded(lambda: run("protect"))
            next_protect = time.monotonic() + PROTECT_EVERY
        time.sleep(POLL_SECONDS)
    log.info("Service stopped.")


# ---------------------------------------------------------------- running

def locked(path, message, action):
    with open(path, "w") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Problem(message)
        return action()


def start_service():
    """Run the service, first letting one from an older version finish and stop."""
    me = subprocess.list2cmdline(service_command())
    give_up = time.monotonic() + TAKEOVER_LIMIT
    while True:
        try:
            return locked(SERVICE_LOCK, "The service is already running.", service)
        except Problem:
            if time.monotonic() > give_up or installed_command() != me:
                raise
            time.sleep(POLL_SECONDS)


def run(command):
    """Do one "scan" or "protect", with settings and state read fresh from disk."""
    def action():
        config = load_json(CONFIG, {})
        if command == "protect":
            return protect(get_libraries(config))
        state = load_json(STATE, {})
        addons = scan(config, state)
        save_json(STATE, state)
        print_summary(addons)
        failed = save_removed(config, state, addons)
        save_json(STATE, state)
        return 1 if failed else 0
    return locked(LOCK, "Another scan is already running.", action)


def guarded(action):
    """Run something, log any error, and return an exit code."""
    try:
        return action() or 0
    except Problem as e:
        log.error("%s", e)
        return 2
    except Exception:
        log.exception("Unexpected error")
        return 3


def start_log(name):
    DATA.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    to_file = RotatingFileHandler(DATA / name, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    to_file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(to_file)
