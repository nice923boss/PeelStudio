"""Start PeelStudio without a console (pythonw). Output is redirected BEFORE any import, so a crash while the
modules load lands in launcher.log instead of vanishing.

    pythonw_peelstudio.exe launcher.py               start the server and open the interface in the browser
    pythonw_peelstudio.exe launcher.py --no-window   start the server only (tools/peel_client.py does this)
"""
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
_log = open(os.path.join(ROOT, "launcher.log"), "a", buffering=1, encoding="utf-8")
if sys.stdout is None:
    sys.stdout = _log
if sys.stderr is None:
    sys.stderr = _log
os.chdir(ROOT)
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True  # the static folder is served: keep stray __pycache__ folders out of the project


def _open_when_up(port: int) -> None:
    """Open the interface once the server answers (about 10 to 20 s: the picture libraries load first)."""
    import time
    import urllib.request
    import webbrowser
    url = f"http://127.0.0.1:{port}/"
    for _ in range(180):
        try:
            with urllib.request.urlopen(url + "api/ping", timeout=2):
                webbrowser.open(url)
                return
        except OSError:
            time.sleep(1)
    _log.write("[launcher] the server did not answer within 3 minutes; the browser was not opened\n")


try:
    if "--no-window" not in sys.argv[1:]:
        import json
        import threading
        cfg = os.path.join(ROOT, "config.json")
        if not os.path.isfile(cfg):
            cfg = os.path.join(ROOT, "config.example.json")
        with open(cfg, encoding="utf-8") as f:
            port = int(json.load(f).get("port") or 7411)
        threading.Thread(target=_open_when_up, args=(port,), daemon=True).start()
    import app
    app.main()
except SystemExit as e:
    _log.write(f"[launcher] SystemExit: {e}\n")
except Exception:
    traceback.print_exc(file=_log)
finally:
    _log.flush()
