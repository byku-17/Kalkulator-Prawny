"""Globalny licznik prób weryfikacji AI (dobowy limit, SQLite).

Jedna instancja aplikacji = jeden plik SQLite (ścieżka konfigurowalna).
Licznik żyje poza sesjami Streamlit, więc nowa karta/sesja go nie resetuje.
Rezerwacja jest atomowa (BEGIN IMMEDIATE), także przy równoległych żądaniach.

Doba liczona jest według strefy Europe/Warsaw. Plik musi leżeć na trwałym
nośniku hostingu — patrz sekcja „Weryfikacja AI” w README.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python 3.9 nie występuje w projekcie
    ZoneInfo = None  # type: ignore[assignment]

LIMIT_PROB_NA_DOBE = 10
STREFA = "Europe/Warsaw"


class LicznikNiedostepny(Exception):
    """Licznik prób AI jest niedostępny (brak zapisu, zła ścieżka itd.)."""


def _ostatnia_niedziela(rok: int, miesiac: int) -> date:
    if miesiac == 12:
        dzien = date(rok, 12, 31)
    else:
        dzien = date(rok, miesiac + 1, 1) - timedelta(days=1)
    while dzien.weekday() != 6:  # 6 = niedziela
        dzien -= timedelta(days=1)
    return dzien


def _offset_warszawy(dt_utc: datetime) -> timedelta:
    """Fallback bez tzdata: CEST (+2) od ostatniej niedzieli marca 01:00 UTC
    do ostatniej niedzieli października 01:00 UTC, inaczej CET (+1)."""
    rok = dt_utc.year
    poczatek_cest = datetime.combine(_ostatnia_niedziela(rok, 3), time(1, 0), tzinfo=timezone.utc)
    koniec_cest = datetime.combine(_ostatnia_niedziela(rok, 10), time(1, 0), tzinfo=timezone.utc)
    if poczatek_cest <= dt_utc < koniec_cest:
        return timedelta(hours=2)
    return timedelta(hours=1)


def dzien_warszawa(teraz: datetime | None = None) -> date:
    """Zwraca bieżącą datę kalendarzową w strefie Europe/Warsaw."""
    moment = teraz or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    if ZoneInfo is not None:
        try:
            return moment.astimezone(ZoneInfo(STREFA)).date()
        except Exception:
            pass
    return (moment.astimezone(timezone.utc) + _offset_warszawy(moment.astimezone(timezone.utc))).date()


class LicznikProbAI:
    """Atomowy, dobowy licznik prób API zapisywany w SQLite."""

    def __init__(
        self,
        sciezka: str | Path,
        limit: int = LIMIT_PROB_NA_DOBE,
        teraz_fn: Callable[[], datetime] | None = None,
    ) -> None:
        if limit <= 0:
            raise LicznikNiedostepny("Limit prób AI musi być dodatni.")
        self.sciezka = Path(sciezka)
        self.limit = limit
        self._teraz_fn = teraz_fn or (lambda: datetime.now(timezone.utc))

    # -- infrastruktura --------------------------------------------------
    def _polacz(self) -> sqlite3.Connection:
        try:
            if str(self.sciezka.parent) not in ("", "."):
                self.sciezka.parent.mkdir(parents=True, exist_ok=True)
            polaczenie = sqlite3.connect(str(self.sciezka), timeout=10, isolation_level=None)
            polaczenie.execute("PRAGMA busy_timeout = 5000")
            polaczenie.execute(
                "CREATE TABLE IF NOT EXISTS proby_ai "
                "(dzien TEXT PRIMARY KEY, wykorzystane INTEGER NOT NULL)"
            )
            polaczenie.execute(
                "CREATE TABLE IF NOT EXISTS diagnostyka_ai "
                "(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, dzien TEXT, "
                "model TEXT, status TEXT, prompt_tokens INTEGER, "
                "completion_tokens INTEGER, total_tokens INTEGER, koszt REAL)"
            )
            return polaczenie
        except (sqlite3.Error, OSError) as exc:
            raise LicznikNiedostepny(f"Licznik prób AI jest niedostępny: {exc}") from exc

    def _dzien(self) -> str:
        return dzien_warszawa(self._teraz_fn()).isoformat()

    # -- odczyt ----------------------------------------------------------
    def wykorzystane(self, dzien: str | None = None) -> int:
        klucz = dzien or self._dzien()
        polaczenie = self._polacz()
        try:
            wiersz = polaczenie.execute(
                "SELECT wykorzystane FROM proby_ai WHERE dzien = ?", (klucz,)
            ).fetchone()
            return int(wiersz[0]) if wiersz else 0
        except sqlite3.Error as exc:
            raise LicznikNiedostepny(f"Licznik prób AI jest niedostępny: {exc}") from exc
        finally:
            polaczenie.close()

    def pozostale_prob(self) -> int:
        return max(0, self.limit - self.wykorzystane())

    # -- rezerwacja ------------------------------------------------------
    def zarezerwuj(self) -> tuple[bool, int]:
        """Atomowo rezerwuje jedną próbę. Zwraca (zarezerwowano, pozostało)."""
        dzien = self._dzien()
        polaczenie = self._polacz()
        try:
            polaczenie.execute("BEGIN IMMEDIATE")
            wiersz = polaczenie.execute(
                "SELECT wykorzystane FROM proby_ai WHERE dzien = ?", (dzien,)
            ).fetchone()
            uzyte = int(wiersz[0]) if wiersz else 0
            if uzyte >= self.limit:
                polaczenie.execute("ROLLBACK")
                return False, 0
            polaczenie.execute(
                "INSERT INTO proby_ai (dzien, wykorzystane) VALUES (?, 1) "
                "ON CONFLICT(dzien) DO UPDATE SET wykorzystane = wykorzystane + 1",
                (dzien,),
            )
            polaczenie.execute("COMMIT")
            return True, self.limit - (uzyte + 1)
        except sqlite3.Error as exc:
            try:
                polaczenie.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise LicznikNiedostepny(f"Licznik prób AI jest niedostępny: {exc}") from exc
        finally:
            polaczenie.close()

    # -- diagnostyka (bez treści spraw i klucza API) ---------------------
    def zapisz_diagnostyke(
        self, model: str, status: str, usage: dict[str, Any] | None = None
    ) -> None:
        dane = usage or {}
        polaczenie = self._polacz()
        try:
            polaczenie.execute(
                "INSERT INTO diagnostyka_ai "
                "(ts, dzien, model, status, prompt_tokens, completion_tokens, total_tokens, koszt) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._teraz_fn().isoformat(),
                    self._dzien(),
                    model,
                    status,
                    dane.get("prompt_tokens"),
                    dane.get("completion_tokens"),
                    dane.get("total_tokens"),
                    dane.get("cost"),
                ),
            )
        except sqlite3.Error as exc:
            raise LicznikNiedostepny(f"Licznik prób AI jest niedostępny: {exc}") from exc
        finally:
            polaczenie.close()
