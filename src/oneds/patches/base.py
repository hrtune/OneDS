"""Base interface and registry for game-specific single-screen patches."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class GamePatch(ABC):
    """Base class for a game-specific top-screen-only conversion patch."""

    name: str
    supported_game_codes: tuple[str, ...]
    status: str = "planned"

    @abstractmethod
    def apply(self, input_rom: Path, output_rom: Path) -> None:
        """Apply the top-screen-only patch to input_rom and write to output_rom."""
