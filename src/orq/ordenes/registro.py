"""El registro con el que cada familia de órdenes declara las suyas en el analizador (``cli.build_parser``)."""

from __future__ import annotations

import argparse
from typing import Callable


class Registro:
    """Cada orden dice su puesto en la ayuda, porque una familia no las tiene seguidas. Van de diez en diez: una orden
    nueva toma uno libre entre las dos que quiera de vecinas, y con el mismo puesto va antes la que se registró antes."""

    def __init__(self) -> None:
        self._ordenes: list[tuple[int, str, str, Callable]] = []

    def orden(self, puesto: int, declara: Callable, *, en: str = "", grupo: str = "") -> None:
        """``declara(sub, common)`` añade la orden y sus argumentos. Con ``grupo``, devuelve además el ``sub`` de sus
        subórdenes, que otras familias registran con ese nombre en ``en``."""
        self._ordenes.append((puesto, en, grupo, declara))

    def declarar(self, sub, common: argparse.ArgumentParser, en: str = "") -> None:
        for _, donde, grupo, declara in sorted(self._ordenes, key=lambda orden: orden[0]):
            if donde == en:
                dentro = declara(sub, common)
                if grupo:
                    self.declarar(dentro, common, grupo)
