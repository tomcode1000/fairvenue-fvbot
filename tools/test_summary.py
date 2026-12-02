"""Run pytest and write docs/assets/test-summary.json (read by the README badge)."""
import json, re, subprocess, sys

out = subprocess.run([sys.executable, "-m", "pytest", "-q"], capture_output=True, text=True).stdout
passed = int((re.search(r"(\d+) passed", out) or [0, 0])[1])
failed = int((re.search(r"(\d+) failed", out) or [0, 0])[1])
summary = {"schemaVersion": 1, "label": "tests", "message": f"{passed} passing" + (f", {failed} failing" if failed else ""),
           "color": "brightgreen" if not failed else "red", "passed": passed, "failed": failed}
with open("docs/assets/test-summary.json", "w") as f:
    json.dump(summary, f, indent=2)
print(summary["message"])
sys.exit(1 if failed else 0)
