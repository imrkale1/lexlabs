"""A small supply-chain agent system, built to practise testing it."""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES = tomllib.loads((ROOT / "rules.toml").read_text())
