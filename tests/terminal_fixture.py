"""Small real console program for terminal tests; never sends AI requests."""
import os
from pathlib import Path
import shutil
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stdin.reconfigure(encoding="utf-8")
print("READY 日本語", os.path.basename(os.getcwd()))
print("TTY", sys.stdin.isatty(), sys.stdout.isatty())
while True:
    try:
        line = input()
    except KeyboardInterrupt:
        print("INTERRUPTED")
        continue
    except EOFError:
        break
    if line == "exit":
        print("FINISHED")
        break
    if line == "size":
        size = shutil.get_terminal_size()
        print("SIZE", size.columns, size.lines)
    elif line == "edit":
        Path(sys.argv[1] if len(sys.argv) > 1 else "notes/01.md").write_text("# 端末から編集\n\nConPTYで変更した文章です。\n", encoding="utf-8")
        print("EDITED")
    elif line.startswith("burst "):
        count = int(line.split()[1])
        for position in range(0, count, 70):
            print(f"{position:08d} " + "X" * 70)
            time.sleep(0.002)
        print("BURST_END")
    else:
        print("ECHO:", line)
