"""Terminal wordmark for EvalTrace's interactive entry points."""

import os
import sys

TAGLINE = "Deterministic replay & regression firewall for tool-calling AI agents"

# Fixed-width glyphs keep the diagonal strokes aligned on a terminal grid.
_GLYPHS = {
    "E": ("██████", "██    ", "█████ ", "██    ", "██████"),
    "V": ("██  ██", "██  ██", "██  ██", "▀█▄▄█▀", " ▀██▀ "),
    "A": ("▄████▄", "██  ██", "██████", "██  ██", "██  ██"),
    "L": ("██    ", "██    ", "██    ", "██    ", "██████"),
    "T": ("██████", "  ██  ", "  ██  ", "  ██  ", "  ██  "),
    "R": ("█████▄", "██  ██", "█████▀", "██ ██ ", "██  ██"),
    "C": ("▄█████", "██    ", "██    ", "██    ", "▀█████"),
}


def print_banner() -> None:
    """Write the banner to stdout, honoring redirection and NO_COLOR."""
    color = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    cyan, orange, amber, reset = (
        ("\033[1;96m", "\033[1;38;5;208m", "\033[1;38;5;215m", "\033[0m")
        if color
        else ("", "", "", "")
    )
    rows = zip(*(_GLYPHS[letter] for letter in "EVALTRACE"), strict=True)
    for row in rows:
        print(f"{cyan}{' '.join(row[:4])} {orange}{' '.join(row[4:])}{reset}")
    print(f"{amber}{TAGLINE}{reset}\n")
