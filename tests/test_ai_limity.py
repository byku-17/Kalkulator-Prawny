"""Testy globalnego licznika prób AI (SQLite, bez sieci)."""

from datetime import datetime, timezone
from threading import Barrier

import pytest

from ai_limity import LicznikNiedostepny, LicznikProbAI, dzien_warszawa

WARSZAWA_15_2330 = datetime(2026, 1, 15, 22, 30, tzinfo=timezone.utc)  # 15.01 23:30 CET
WARSZAWA_16_0030 = datetime(2026, 1, 15, 23, 30, tzinfo=timezone.utc)  # 16.01 00:30 CET


def test_rezerwacja_i_pozostale_próby(tmp_path):
    licznik = LicznikProbAI(tmp_path / "limit.db", limit=10, teraz_fn=lambda: WARSZAWA_15_2330)
    assert licznik.pozostale_prob() == 10
    zarezerwowano, pozostalo = licznik.zarezerwuj()
    assert zarezerwowano is True
    assert pozostalo == 9
    assert licznik.wykorzystane() == 1


def test_limit_wspolny_dla_nowosci(tmp_path):
    sciezka = tmp_path / "limit.db"
    pierwszy = LicznikProbAI(sciezka, limit=2, teraz_fn=lambda: WARSZAWA_15_2330)
    assert pierwszy.zarezerwuj()[0] is True
    assert pierwszy.zarezerwuj()[0] is True
    assert pierwszy.zarezerwuj() == (False, 0)

    # Nowa instancja (nowa sesja) widzi ten sam licznik — limit się nie resetuje.
    drugi = LicznikProbAI(sciezka, limit=2, teraz_fn=lambda: WARSZAWA_15_2330)
    assert drugi.pozostale_prob() == 0
    assert drugi.zarezerwuj() == (False, 0)


def test_zmiana_doby_warszawy_resetuje_limit(tmp_path):
    assert dzien_warszawa(WARSZAWA_15_2330).isoformat() == "2026-01-15"
    assert dzien_warszawa(WARSZAWA_16_0030).isoformat() == "2026-01-16"

    teraz = {"wartosc": WARSZAWA_15_2330}
    licznik = LicznikProbAI(tmp_path / "limit.db", limit=1, teraz_fn=lambda: teraz["wartosc"])
    assert licznik.zarezerwuj()[0] is True
    assert licznik.zarezerwuj()[0] is False

    teraz["wartosc"] = WARSZAWA_16_0030
    assert licznik.pozostale_prob() == 1
    assert licznik.zarezerwuj()[0] is True


def test_rownolegla_rezerwacja_ostatniej_proby(tmp_path):
    sciezka = tmp_path / "limit.db"
    bariera = Barrier(2)
    wyniki = []

    def proba():
        licznik = LicznikProbAI(sciezka, limit=1, teraz_fn=lambda: WARSZAWA_15_2330)
        bariera.wait(timeout=10)
        wyniki.append(licznik.zarezerwuj()[0])

    watki = [__import__("threading").Thread(target=proba) for _ in range(2)]
    for watek in watki:
        watek.start()
    for watek in watki:
        watek.join(timeout=20)

    assert sorted(wyniki) == [False, True]
    assert LicznikProbAI(sciezka, limit=1, teraz_fn=lambda: WARSZAWA_15_2330).wykorzystane() == 1


def test_niedostepny_licznik_rzuca_wyjatek(tmp_path):
    plik = tmp_path / "nie_katalog"
    plik.write_text("x", encoding="utf-8")
    licznik = LicznikProbAI(plik / "limit.db")
    with pytest.raises(LicznikNiedostepny):
        licznik.pozostale_prob()


def test_diagnostyka_zapisuje_metadane_bez_tresci(tmp_path):
    import sqlite3

    sciezka = tmp_path / "limit.db"
    licznik = LicznikProbAI(sciezka, teraz_fn=lambda: WARSZAWA_15_2330)
    licznik.zapisz_diagnostyke(
        "test/model", "ok", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.001}
    )
    polaczenie = sqlite3.connect(str(sciezka))
    try:
        wiersz = polaczenie.execute(
            "SELECT model, status, total_tokens, koszt FROM diagnostyka_ai"
        ).fetchone()
    finally:
        polaczenie.close()
    assert wiersz == ("test/model", "ok", 15, 0.001)
