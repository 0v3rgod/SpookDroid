"""Saída de terminal usando apenas a biblioteca padrão (sem dependências externas)."""

from __future__ import annotations

import os
import sys

_STYLES = {
    "bold": "1",
    "dim": "2",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "cyan": "36",
}


class Console:
    """Impressão simples com cores ANSI opcionais (desativadas fora de um TTY)."""

    def __init__(self, stream=None, *, stderr: bool = False):
        self.stream = stream if stream is not None else (sys.stderr if stderr else sys.stdout)
        self._color = self._detect_color()

    def _detect_color(self) -> bool:
        if os.environ.get("NO_COLOR") is not None:
            return False
        if os.environ.get("TERM") == "dumb":
            return False
        try:
            return bool(self.stream.isatty())
        except Exception:
            return False

    @property
    def is_terminal(self) -> bool:
        try:
            return bool(self.stream.isatty())
        except Exception:
            return False

    def print(self, message: str = "", *, color: str | None = None, end: str = "\n") -> None:
        text = str(message)
        code = _STYLES.get(color or "")
        if code and self._color:
            text = f"\033[{code}m{text}\033[0m"
        self.stream.write(text + end)
        self.stream.flush()

    def write_raw(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()

    def update(self, message: str) -> None:
        """Linha de status transitória (só em terminal interativo)."""
        if not self.is_terminal:
            return
        clean = str(message).replace("\n", " ")
        self.write_raw("\r\033[K" + clean)

    def clear_line(self) -> None:
        if self.is_terminal:
            self.write_raw("\r\033[K")


def _fit(text: str, width: int | None) -> str:
    text = str(text)
    if not width or len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def table(
    headers: list[str],
    rows: list[list[str] | tuple[str, ...]],
    *,
    title: str | None = None,
    max_widths: list[int | None] | None = None,
    out: Console | None = None,
) -> None:
    """Tabela de texto alinhada em colunas."""
    out = out or Console()
    headers = [str(h) for h in headers]
    ncols = len(headers)
    widths_cap = list(max_widths or []) + [None] * max(0, ncols - len(max_widths or []))
    norm: list[list[str]] = []
    for row in rows:
        cells = [str(c) for c in row][:ncols]
        cells += [""] * (ncols - len(cells))
        norm.append(cells)
    headers = [_fit(h, widths_cap[i]) for i, h in enumerate(headers)]
    norm = [[_fit(c, widths_cap[i]) for i, c in enumerate(row)] for row in norm]
    widths = []
    for i, h in enumerate(headers):
        widths.append(max([len(h)] + [len(r[i]) for r in norm]))
    if title:
        out.print(title, color="bold")
    out.print("  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip(), color="bold")
    out.print("  ".join("-" * w for w in widths))
    for row in norm:
        out.print("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())


def panel(title: str, rows: list[tuple[str, str] | str], *, out: Console | None = None) -> None:
    """Bloco com título e linhas ``rótulo  valor``."""
    out = out or Console()
    pairs: list[tuple[str, str]] = []
    for row in rows:
        if isinstance(row, (tuple, list)) and len(row) == 2:
            pairs.append((str(row[0]), str(row[1])))
        else:
            pairs.append(("", str(row)))
    label_width = max([len(label) for label, _ in pairs] + [0])
    lines = []
    for label, value in pairs:
        if label:
            lines.append(f"  {label.ljust(label_width)}  {value}".rstrip())
        else:
            lines.append(f"  {value}".rstrip())
    width = max([len(title)] + [len(line) for line in lines] + [24]) + 2
    out.print("─" * width, color="cyan")
    out.print(f" {title}", color="bold")
    out.print("─" * width, color="cyan")
    for line in lines:
        out.print(line)
    out.print("─" * width, color="cyan")
