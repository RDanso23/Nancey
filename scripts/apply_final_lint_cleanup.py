from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


PAPER = "backend/app/services/paper_session.py"
RUNTIME = "backend/app/services/trading_engine.py"

replace_once(PAPER, "    Position,\n", "")
replace_once(
    RUNTIME,
    "        except Exception as exc:\n",
    "        except (RuntimeError, TypeError, ValueError) as exc:\n",
)

print("Applied final Ruff cleanup without changing safety behavior.")
