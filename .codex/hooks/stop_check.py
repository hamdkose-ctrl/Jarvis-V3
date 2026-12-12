"""Read-only Codex turn-end advisory; never authorizes or resumes work."""
import json
import subprocess
import sys


def main():
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict) or event.get("hook_event_name") != "Stop":
            return
        if event.get("stop_hook_active"):
            return
        result = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain=v1", "-z",
             "--untracked-files=no"],
            cwd=event["cwd"], capture_output=True, timeout=3, check=True,
        )
        # In porcelain v1 -z, rename/copy records have an extra path field.
        entries = iter(result.stdout.split(b"\0"))
        changed = []
        conflict = False
        for entry in entries:
            if len(entry) < 4:
                continue
            state, path = entry[:2], entry[3:]
            conflict |= state in {b"DD", b"AU", b"UD", b"UA", b"DU", b"AA", b"UU"}
            changed.append(path)
            if b"R" in state or b"C" in state:
                changed.append(next(entries, b""))
        notes = []
        if conflict:
            notes.append("Git has unresolved conflicts; verify ownership before resolving.")
        if any(p.startswith((b"src/", b"tests/")) for p in changed) and b"PROGRESS.md" not in changed:
            notes.append("Tracked source/test edits remain; verify the PROGRESS.md checkpoint if these are your edits.")
        if notes:
            print(json.dumps({"systemMessage": " ".join(notes)}))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print(json.dumps({"systemMessage": "Local Git advisory unavailable; no acceptance check performed."}))


if __name__ == "__main__":
    main()
