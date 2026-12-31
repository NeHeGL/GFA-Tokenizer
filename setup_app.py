"""One setup menu for Windows, Linux and macOS: start the program, build it, add shortcuts, install or repair.

setup.bat and setup.sh find Python and run this. With no argument it shows a small window (or a console menu when there
is no screen). With one it goes straight there, for example:  setup.bat build   or   sh setup.sh shortcuts
What this project can do is described in setup.json; this file is the same in every project.
"""
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG = json.loads((ROOT / "setup.json").read_text(encoding="utf-8"))
NAME = CFG["name"]
WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
OS = "win" if WINDOWS else "mac" if MAC else "linux"
PYTHON_APP = "python" in CFG
VENV = ROOT / (".venv" if WINDOWS else ".venv-unix")
PY = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
PYW = VENV / "Scripts/pythonw.exe" if WINDOWS else PY
MARKER = VENV / "installed.txt"
MODES = {m["key"]: m for m in CFG["modes"]}

if WINDOWS and not shutil.which("python"):   # Python was only just installed: the build scripts must find it too
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]


def per_os(table):
    """The entry of a {"win", "linux", "mac"} table for this system; "unix" stands for both of the last two."""
    return (table or {}).get(OS) or (None if WINDOWS else (table or {}).get("unix"))


PROGRAM = ROOT / per_os(CFG.get("program")) if per_os(CFG.get("program")) else None
BUILD = per_os(CFG.get("build"))
INSTALL = per_os(CFG.get("install"))   # a project's own install script, instead of the steps below


def wanted() -> str:
    needs = ROOT / "requirements.txt"
    return hashlib.sha256(needs.read_bytes() if needs.exists() else b"").hexdigest()


def installed() -> bool:
    return PY.exists() and MARKER.exists() and MARKER.read_text() == wanted()


def built() -> bool:
    return bool(PROGRAM and PROGRAM.exists())


def status() -> str:
    parts = []
    if PYTHON_APP:
        parts.append(f"Packages {'installed' if installed() else 'not installed yet'}")
    if PROGRAM:
        parts.append(f"program {'built' if built() else 'not built yet'}")
    text = "  \u00b7  ".join(parts)
    return text[:1].upper() + text[1:]


def run(cmd, say) -> None:
    """Run a command, passing its output on line by line."""
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}
    p = subprocess.Popen([str(c) for c in cmd], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **flags)
    for line in p.stdout:
        say(line.rstrip())
    if p.wait():
        raise RuntimeError(f"a step failed (code {p.returncode}); the lines above say why")


def script(name, *args) -> list:
    """The command that runs one of the project's .bat or .sh files."""
    if WINDOWS:
        return ["cmd", "/c", "call", str(ROOT / name), *args]
    first = (ROOT / name).read_text(encoding="utf-8", errors="replace").split("\n", 1)[0]
    return ["bash" if "bash" in first else "sh", str(ROOT / name), *args]


def call_script(name, *args) -> None:
    """In this console, so questions it asks (install something? sudo password) can be answered."""
    if subprocess.call(script(name, *args), cwd=ROOT):
        raise RuntimeError(f"{name} failed; the lines above say why")


def system_packages() -> None:
    """Linux: install what is missing with apt (Ubuntu, Debian, Mint). sudo asks for your password."""
    if WINDOWS or MAC or not shutil.which("apt-get"):
        return
    need = [p for p in CFG.get("apt", []) if subprocess.run(["dpkg", "-s", p], capture_output=True).returncode]
    if need:
        print("Installing: " + " ".join(need))
        if subprocess.call(["sudo", "apt-get", "install", "-y", *need]):
            print("Could not install. Run: sudo apt update && sudo apt install " + " ".join(need))


def install(say, repair=False) -> None:
    if not PYTHON_APP or (installed() and not repair):
        return
    if repair and VENV.exists():
        say("Removing the old environment...")
        shutil.rmtree(VENV)
    if not PY.exists() or subprocess.run([str(PY), "-m", "pip", "--version"], capture_output=True).returncode:
        say("Creating the environment...")
        shutil.rmtree(VENV, ignore_errors=True)
        base = Path(sys.executable).with_name("python.exe") if WINDOWS else Path(sys.executable)
        run([base, "-m", "venv", VENV], say)
    say("Installing packages...")
    run([PY, "-m", "pip", "install", "--upgrade", "pip", "--quiet"], say)
    if (ROOT / "requirements.txt").exists():
        run([PY, "-m", "pip", "install", "-r", "requirements.txt"], say)
    for name, url in CFG.get("downloads", {}).items():
        if not (ROOT / name).exists():
            say(f"Downloading {name}...")
            urllib.request.urlretrieve(url, ROOT / (name + ".part"))
            os.replace(ROOT / (name + ".part"), ROOT / name)
    MARKER.write_text(wanted())


def build() -> None:
    if not BUILD:
        raise RuntimeError("this program cannot be built on this system")
    system_packages()
    call_script(BUILD)
    if PROGRAM and not PROGRAM.exists():
        raise RuntimeError(f"the build finished but {PROGRAM.name} is not there")


def command(mode: dict) -> list:
    """What starting this way runs, from the .venv or the built program."""
    if "run" in mode:
        parts = per_os(mode["run"]).split("|")   # "start.sh|--web": a script and its options
        return script(parts[0], *parts[1:])
    if mode.get("program"):
        return [str(PROGRAM)]
    return [str(PYW if mode["key"] == "app" else PY), str(ROOT / CFG["python"]["entry"]), *mode.get("args", [])]


def launch(mode: dict) -> None:
    """Start the program and leave; the menu does not stay behind it."""
    if mode.get("terminal"):   # a command-line tool: show how to use it, and leave a prompt to type at
        target = [str(PROGRAM)] if built() else [str(PY), str(ROOT / CFG["python"]["entry"])]
        if WINDOWS:
            subprocess.Popen('cmd /k ""' + '" "'.join(target) + '""', cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE)
        else:
            subprocess.call(target, cwd=ROOT)
        return
    cmd = command(mode)
    if not WINDOWS:
        os.chdir(ROOT)
        os.execvp(cmd[0], cmd)   # stays in this terminal, so Ctrl+C stops it
    quiet = mode["key"] == "app" and "run" not in mode
    flags = {} if quiet else {"creationflags": subprocess.CREATE_NEW_CONSOLE}
    subprocess.Popen(cmd, cwd=ROOT, **flags)


def start(key: str) -> None:
    mode = MODES[key]
    if "run" not in mode:   # a project's own start script installs what it needs itself
        if mode.get("program") or (mode.get("terminal") and not PYTHON_APP):
            if not built():
                build()
        elif not (mode.get("terminal") and built()):
            system_packages()
            install(print)
    launch(mode)


def shortcuts(say, menu=True, desktop=True) -> None:
    """A shortcut to the built program if there is one, otherwise to the program run from this folder."""
    first = CFG["modes"][0]
    terminal = bool(first.get("terminal"))
    if built():
        target, args = PROGRAM, []
    elif PYTHON_APP:
        install(say)
        target, args = PYW, [str(ROOT / CFG["python"]["entry"]), *first.get("args", [])]
    elif "run" in first:
        cmd = command(first)
        target, args = (Path(cmd[3]), cmd[4:]) if WINDOWS else (Path(cmd[0]), cmd[1:])
    else:
        build()
        target, args = PROGRAM, []
    if terminal and WINDOWS:
        line = '""' + '" "'.join([str(target), *args]) + '""'
        target, arguments = Path(os.environ["ComSpec"]), "/k " + line
    else:
        arguments = " ".join(f'"{a}"' for a in args)
    test = os.environ.get("SETUP_SHORTCUT_DIR")   # tests write here, not into the real Start menu
    icon = ROOT / "icon.ico"
    if WINDOWS:
        for place in (["Programs"] if menu else []) + (["Desktop"] if desktop else []):
            folder = f"'{test}'" if test else f"[Environment]::GetFolderPath('{place}')"
            q = lambda s: str(s).replace("'", "''")
            ps = (f"$l=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path {folder} '{q(NAME)}.lnk'));"
                  f"$l.TargetPath='{q(target)}';$l.Arguments='{q(arguments)}';$l.WorkingDirectory='{q(ROOT)}';"
                  + (f"$l.IconLocation='{q(icon)}';" if icon.exists() else "") + "$l.Save()")
            run(["powershell", "-NoProfile", "-Command", ps], say)
            say(f"Shortcut added: {'Start menu' if place == 'Programs' else 'Desktop'}")
        return
    exe = " ".join(f'"{c}"' for c in [str(target), *args])
    entry = (f"[Desktop Entry]\nType=Application\nName={NAME}\nExec={exe}\nPath={ROOT}\n"
             + (f"Icon={ROOT / 'icon.png'}\n" if (ROOT / "icon.png").exists() else "")
             + f"Terminal={'true' if terminal else 'false'}\nCategories=Utility;\n")
    home = Path(test) if test else Path.home()
    folders = ([home / ".local/share/applications"] if menu else []) + ([home / "Desktop"] if desktop else [])
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / f"{NAME}.desktop"
        f.write_text(entry, encoding="utf-8")
        f.chmod(0o755)
        say(f"Shortcut added: {f}")


def can_install() -> bool:
    return PYTHON_APP or bool(INSTALL)


def actions() -> list:
    """(key, label) of everything this project offers on this system."""
    items = [(k, m["label"]) for k, m in MODES.items()]
    if BUILD:
        items.append(("build", "Build single program"))
    items.append(("shortcuts", "Add shortcuts"))
    if can_install():
        items.append(("install", "Install / repair"))
    return items


def console(action: str, **options) -> int:
    try:
        if action in MODES:
            start(action)
        elif action == "build":
            build()
        elif action == "shortcuts":
            shortcuts(print, **options)
        elif action in ("install", "repair"):
            system_packages()
            if INSTALL:
                call_script(INSTALL)
            else:
                install(print, repair=action == "repair" or installed())
            print("Done.")
    except (RuntimeError, OSError) as e:
        print(f"[ERROR] {e}")
        return 1
    return 0


def console_menu() -> int:
    items = actions()
    print(f"\n{NAME}\n{status()}\n")
    for n, (_, label) in enumerate(items, 1):
        print(f"  {n}  {label}")
    choice = input("\nNumber (Enter to quit): ").strip()
    return console(items[int(choice) - 1][0]) if choice.isdigit() and 0 < int(choice) <= len(items) else 0


def in_console(action: str, options: dict) -> None:
    """Windows: steps with a lot of output or questions get their own console window."""
    py = Path(sys.executable).with_name("python.exe")
    extra = [f"--no-{k}" for k, v in options.items() if not v]
    subprocess.Popen([str(py), str(ROOT / "setup_app.py"), action, *extra, "--pause"], cwd=ROOT,
                     creationflags=subprocess.CREATE_NEW_CONSOLE)


def window() -> int:
    import tkinter as tk
    from tkinter import ttk

    if WINDOWS:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except OSError:
            pass
    root = tk.Tk()
    root.title("Setup")
    root.resizable(False, False)
    if (ROOT / "icon.png").exists():
        root.iconphoto(True, tk.PhotoImage(file=str(ROOT / "icon.png")))
    style = ttk.Style()
    if not WINDOWS:
        style.theme_use("clam")
    style.configure("TButton", padding=8)
    picked = {}

    def pick(action, **options):
        picked.update(action=action, options=options)
        root.destroy()

    def ask_shortcuts():
        """Swap the buttons for the two places a shortcut can go; both ticked to start with."""
        for w in box.grid_slaves():
            if int(w.grid_info()["row"]) >= 2:
                w.destroy()
        menu = tk.BooleanVar(value=True)
        desktop = tk.BooleanVar(value=True)
        add = ttk.Button(box, text="Add", command=lambda: pick("shortcuts", menu=menu.get(), desktop=desktop.get()))

        def ticked():
            add.state(["!disabled"] if menu.get() or desktop.get() else ["disabled"])

        label = "Start menu" if WINDOWS else "Applications menu"
        ttk.Checkbutton(box, text=label, variable=menu, command=ticked).grid(row=2, columnspan=2, sticky="w", padx=3, pady=3)
        ttk.Checkbutton(box, text="Desktop", variable=desktop, command=ticked).grid(row=3, columnspan=2, sticky="w", padx=3, pady=3)
        add.grid(row=4, column=1, sticky="ew", padx=3, pady=(10, 3))

    box = ttk.Frame(root, padding=20)
    box.grid()
    ttk.Label(box, text=NAME, font=("Segoe UI" if WINDOWS else "sans", 14, "bold")).grid(columnspan=2, sticky="w")
    ttk.Label(box, text=status()).grid(columnspan=2, sticky="w", pady=(2, 14))
    row = 2
    for i, (key, mode) in enumerate(MODES.items()):
        wide = 2 if i == len(MODES) - 1 and i % 2 == 0 else 1   # an odd one out takes the whole row
        ttk.Button(box, text=mode["label"], command=lambda k=key: pick(k)).grid(row=row + i // 2, column=i % 2, columnspan=wide, sticky="ew", padx=3, pady=3)
    row += (len(MODES) + 1) // 2
    if BUILD:
        ttk.Button(box, text="Build single program", command=lambda: pick("build")).grid(row=row, columnspan=2, sticky="ew", padx=3, pady=3)
        row += 1
    ttk.Button(box, text="Add shortcuts", command=ask_shortcuts).grid(row=row, column=0, sticky="ew", padx=3, pady=3, columnspan=1 if can_install() else 2)
    if can_install():
        ttk.Button(box, text="Repair" if installed() else "Install", command=lambda: pick("install")).grid(row=row, column=1, sticky="ew", padx=3, pady=3)
    box.columnconfigure((0, 1), weight=1, uniform="b", minsize=210)
    root.eval("tk::PlaceWindow . center")
    root.mainloop()

    action = picked.get("action")
    if not action:
        return 0
    options = picked["options"]
    if not WINDOWS:
        return console(action, **options)   # the terminal that started this is still there
    mode = MODES.get(action)
    if mode and ("run" in mode or (mode.get("terminal") and (built() or (PYTHON_APP and installed())))
                 or (mode.get("program") and built()) or (PYTHON_APP and installed() and not mode.get("terminal"))):
        launch(mode)
    elif mode and PYTHON_APP:
        if progress("installing", install):
            launch(mode)
    elif action == "install" and PYTHON_APP:
        progress("installing", lambda say: install(say, repair=installed()))
    else:
        in_console(action, options)
    return 0


def progress(title: str, task) -> bool:
    """A window showing what is happening, so a long step never looks frozen."""
    import tkinter as tk
    from tkinter import scrolledtext, ttk

    root = tk.Tk()
    root.title(f"Setup - {title}")
    text = scrolledtext.ScrolledText(root, width=90, height=18, state="disabled", wrap="word")
    text.pack(padx=12, pady=(12, 6))
    bar = ttk.Progressbar(root, mode="indeterminate")
    bar.pack(fill="x", padx=12)
    bar.start()
    result = ttk.Label(root, text="Working...")
    result.pack(side="left", padx=12, pady=10)
    close = ttk.Button(root, text="Close", command=root.destroy, state="disabled")
    close.pack(side="right", padx=12, pady=10)
    lines: queue.Queue = queue.Queue()
    done = {}

    def work():
        try:
            task(lines.put)
            done["ok"] = True
        except Exception as e:   # whatever went wrong belongs in the window, not in a console nobody sees
            lines.put(f"[ERROR] {e}")
            done["ok"] = False

    def pump():
        while not lines.empty():
            text.configure(state="normal")
            text.insert("end", lines.get() + "\n")
            text.configure(state="disabled")
            text.see("end")
        if "ok" not in done or not lines.empty():
            return root.after(150, pump)
        bar.stop()
        if done["ok"]:
            return root.destroy()
        result.configure(text="Done." if done["ok"] else "Something went wrong.")
        close.configure(state="normal")

    threading.Thread(target=work, daemon=True).start()
    pump()
    root.eval("tk::PlaceWindow . center")
    root.mainloop()
    return bool(done.get("ok"))


def main() -> int:
    args = sys.argv[1:]
    pause = "--pause" in args
    options = {k: False for k in ("menu", "desktop") if f"--no-{k}" in args}
    args = [a for a in args if a not in ("--pause", "--no-menu", "--no-desktop")]
    least = tuple(int(n) for n in CFG.get("python", {}).get("min", "3.9").split("."))
    if sys.version_info < least:
        print(f"{NAME} needs Python {'.'.join(map(str, least))} or newer; this is {sys.version.split()[0]}.")
        return 1
    if args:
        action = args[0].lstrip("-").lower()
        known = [k for k, _ in actions()] + (["repair"] if can_install() else [])
        if action not in known:
            print("Use: " + ", ".join(known))
            return 2
        code = console(action, **(options if action == "shortcuts" else {}))
        if pause:
            input("\nPress Enter to close this window.")
        return code
    try:
        import tkinter
        tkinter.Tk().destroy()
    except Exception:   # no tkinter, or no screen
        return console_menu()
    return window()


if __name__ == "__main__":
    raise SystemExit(main())
