"""Every eval script imports the engine of its own checkout (1 Dec 2026).

The venv holds an editable install of the main checkout, and Python puts a script's own folder first on its path, not
the folder it is run from. A script that imports the engine without putting its checkout's root first therefore ran the
main checkout's engine when a builder ran it in a worktree: eval/run_eval.py did, so its numbers measured main, not the
branch, and it wrote main's eval/metrics.json. Each script now puts its own root first, as eval/everyday.py did.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ENGINE_IMPORT = re.compile(r"^[ \t]*(from engine[ .]|import engine\b)", re.MULTILINE)
# A script's checkout root put first. eval/site_memory's own scripts put the tree they measure first, by design, and are
# run from it: this test is for the eval tools run from a checkout (eval/*.py).
ROOT_FIRST = re.compile(r"^[ \t]*sys\.path\.insert\(0, ", re.MULTILINE)


def scripts_importing_the_engine() -> list[Path]:
    return sorted(path for path in (REPO / "eval").glob("*.py") if ENGINE_IMPORT.search(path.read_text()))


def test_there_are_eval_scripts_to_check():
    names = {path.name for path in scripts_importing_the_engine()}
    assert {"run_eval.py", "everyday.py", "latency.py", "end_state.py"} <= names


def test_every_eval_script_puts_its_own_checkout_first_before_importing_the_engine():
    late = []
    for path in scripts_importing_the_engine():
        text = path.read_text()
        first_import = ENGINE_IMPORT.search(text)
        root_first = ROOT_FIRST.search(text)
        at_the_top = first_import.group(0)[0] not in " \t"  # imported when the script starts, not inside a function
        if root_first is None or (at_the_top and root_first.start() > first_import.start()):
            late.append(str(path.relative_to(REPO)))
    assert late == []
