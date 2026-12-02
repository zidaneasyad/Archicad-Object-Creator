"""Theme loader: one QSS template (theme.qss) + token sets for dark / light."""
from __future__ import annotations
from pathlib import Path

DARK = dict(BG="#16181c", PANEL="#1e2127", PANEL2="#252930", PANEL3="#2d323b", LINE="#2b2f36", LINE2="#3a404a",
            TEXT="#e6e8ec", MUTED="#8b919c", FAINT="#566070", ACCENT="#e8a33d", ACCENT_HI="#f2b55a", OK="#5cc08a",
            GRAD_TOP="#16181c", GRAD_BOT="#2a2f38", GRID="#3b414b")
LIGHT = dict(BG="#f2f3f5", PANEL="#ffffff", PANEL2="#f6f7f9", PANEL3="#eceef1", LINE="#e0e3e8", LINE2="#cdd1d8",
             TEXT="#1c1f24", MUTED="#6a717c", FAINT="#a4aab4", ACCENT="#d98b14", ACCENT_HI="#e9a02c", OK="#2f9e63",
             GRAD_TOP="#dfe3e9", GRAD_BOT="#f6f7f9", GRID="#c5cad2")

BADGE = {  # source_of_colour -> (fg, bg)
    "texture": ("#5fd0c4", "rgba(95,208,196,36)"),
    "material": ("#7fa8f0", "rgba(127,168,240,36)"),
    "display": ("#b79cf0", "rgba(183,156,240,36)"),
    "layer": ("#8fd17a", "rgba(143,209,122,36)"),
    "vertex": ("#f08fb4", "rgba(240,143,180,36)"),
    "hint": ("#9aa0aa", "rgba(154,160,170,36)"),
}


def tokens(dark: bool = True) -> dict:
    return DARK if dark else LIGHT


def stylesheet(dark: bool = True) -> str:
    qss = (Path(__file__).parent / "theme.qss").read_text(encoding="utf-8")
    t = tokens(dark)
    for k in sorted(t, key=len, reverse=True):
        qss = qss.replace("@" + k + "@", t[k])
    if not dark:
        qss = qss.replace("rgba(22,24,28,190)", "rgba(255,255,255,215)").replace("#d6d9de", "#2a2e35")
        qss = qss.replace("color: #1a1305", "color: #ffffff")
    return qss
