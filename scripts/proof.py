"""Render the two Phase 0 acceptance views without changing preferences."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.runtime import render, settings


def main():
    """Exercise both cap states with one cached character."""
    for angle, equipped in [(-32, False), (17, True)]:
        folder = render(dict(settings(), angle=angle, equipped=equipped))
        print(folder / "render.png")


if __name__ == "__main__":
    main()

