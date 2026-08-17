from pathlib import Path

root = Path(__file__).resolve().parents[1]
risk = root / "backend/app/domain/risk.py"
text = risk.read_text()
text = text.replace("from collections import Counter\n\n", "", 1)
text = text.replace(
    "        exposure = sum(position_exposures)\n"
    "        largest_position_exposure = max(position_exposures, default=0.0)\n",
    "        largest_position_exposure = max(position_exposures, default=0.0)\n",
    1,
)
risk.write_text(text)
Path(__file__).unlink()
