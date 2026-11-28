"""Probe: does pywebview's bridge survive a strict CSP on a file:// page?

Run this on Windows, from a throwaway venv:

    scripts\\probe-webview.ps1

It opens one window that loads a local page carrying the exact CSP from the brief (§3E-5), calls
one bridge method, writes the result next to this script and closes. It prints PASS or FAIL with the
reason, so the answer comes back here without a screenshot.

Why it matters: pywebview injects `window.pywebview` with a script tag. If WebView2 refuses that
injection under `script-src 'self'`, the whole no-HTTP-server design (§3B) needs the nonce fallback,
and that decision changes the UI files. Better to know before writing them.

Exit code: 0 PASS, 1 FAIL, 2 cannot run (no pywebview / no WebView2).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPORT = HERE / "probe-webview-result.json"

# The exact CSP the app will ship. Keep in sync with the UI's meta tag.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; "
       "img-src 'self' data:; connect-src 'none'")

PAGE = f"""<!DOCTYPE html>
<html lang="pt-PT">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{CSP}">
<title>Moodle Hermes - CSP probe</title>
<link rel="stylesheet" href="probe.css">
</head>
<body>
<h1 id="verdict">A correr…</h1>
<p id="detail"></p>
<ul id="checks"></ul>
<script src="probe.js"></script>
</body>
</html>
"""

JS = """
// Runs under script-src 'self': this file is a sibling of the page, so it must load.
const out = [];
const log = (ok, label, extra) => { out.push({ok, label, extra: extra || ""}); };

function finish(payload) {
  window.__probeResult = payload;
  const h = document.getElementById("verdict");
  h.textContent = payload.pass ? "PASS" : "FAIL";
  document.getElementById("detail").textContent = payload.reason || "";
  const ul = document.getElementById("checks");
  for (const c of payload.checks) {
    const li = document.createElement("li");
    li.textContent = (c.ok ? "ok   " : "FAIL ") + c.label + (c.extra ? " - " + c.extra : "");
    ul.appendChild(li);
  }
}

log(true, "external script executed under script-src 'self'");

// 1. inline script must be blocked: build one and check it never ran
try {
  const s = document.createElement("script");
  s.textContent = "window.__inlineRan = true;";
  document.head.appendChild(s);
} catch (e) { /* CSP may throw here: also fine */ }
log(window.__inlineRan !== true, "inline script blocked");

// 2. the bridge must exist. WAIT for it: pywebview injects window.pywebview from
// on_navigation_completed (execute_script after the document finished loading), so it is NEVER
// present while this file is being parsed -- with or without a CSP. Checking it here made the
// probe report FAIL for a reason that has nothing to do with CSP, on a page with no CSP at all.
// 'pywebviewready' is dispatched by pywebview's own finish.js once the object and its methods exist.
function whenBridgeReady(cb) {
  if (window.pywebview && window.pywebview.api) { cb(window.pywebview.api); return; }
  let done = false;
  const fire = () => {
    if (done) return;
    done = true;
    cb(window.pywebview && window.pywebview.api);
  };
  window.addEventListener("pywebviewready", fire);
  // 3 s ceiling: a CSP-blocked injection never fires the event, and that is a real FAIL.
  setTimeout(fire, 3000);
}

whenBridgeReady(function (bridge) {
  log(!!bridge, "window.pywebview.api present", bridge ? Object.keys(bridge).join(",") : "missing");

  if (!bridge) {
    finish({ pass: false, reason: "the bridge was not injected under this CSP", checks: out });
  } else {
    // 3. and a method must actually answer
    bridge.probe_echo("ping")
      .then(r => {
        log(r === "ping:probe", "bridge round trip", JSON.stringify(r));
        finish({ pass: out.every(c => c.ok), reason: "", checks: out });
      })
      .catch(e => {
        log(false, "bridge call failed", String(e));
        finish({ pass: false, reason: "the bridge exists but the call failed", checks: out });
      });
  }
});
"""

CSS = "body { font-family: 'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif; }"


def main() -> int:
    try:
        import webview
    except ImportError:
        print("FAIL  pywebview is not installed in this interpreter")
        print("      run scripts\\probe-webview.ps1, which makes its own venv")
        return 2

    class Api:
        """One method, so the probe proves a real round trip rather than just the object's shape."""

        def probe_echo(self, value):
            return f"{value}:probe"

    workdir = HERE / "_probe_files"
    workdir.mkdir(exist_ok=True)
    (workdir / "probe.html").write_text(PAGE, encoding="utf-8")
    (workdir / "probe.js").write_text(JS, encoding="utf-8")
    (workdir / "probe.css").write_text(CSS, encoding="utf-8")

    window = webview.create_window(
        "Moodle Hermes - CSP probe",
        url=(workdir / "probe.html").as_uri(),
        js_api=Api(),
        width=760,
        height=560,
    )

    result: dict = {"pass": False, "reason": "the window closed before the probe finished",
                    "checks": []}

    def watch():
        """Poll the page for its verdict, write the report, then close the window."""
        import time

        for _ in range(200):                      # 20 s ceiling
            try:
                value = window.evaluate_js("window.__probeResult || null")
            except Exception:
                value = None
            if value:
                result.update(value)
                break
            time.sleep(0.1)
        REPORT.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            window.destroy()
        except Exception:
            pass

    import threading

    threading.Thread(target=watch, daemon=True).start()
    try:
        webview.start()
    except Exception as exc:
        print(f"FAIL  webview.start() raised: {exc}")
        print("      on Windows this usually means the WebView2 runtime is missing")
        return 2

    if not REPORT.exists():
        print("FAIL  no result was written; the window closed too early")
        return 1

    data = json.loads(REPORT.read_text(encoding="utf-8"))
    for check in data.get("checks", []):
        print(("ok    " if check["ok"] else "FAIL  ") + check["label"]
              + (f"  [{check['extra']}]" if check.get("extra") else ""))
    print()
    print("PASS  the bridge works under the strict CSP: keep the file:// design"
          if data.get("pass") else
          f"FAIL  {data.get('reason') or 'see the checks above'}")
    print(f"      written to {REPORT}")
    return 0 if data.get("pass") else 1


if __name__ == "__main__":
    sys.exit(main())
