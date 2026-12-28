"""Testy modułu weryfikacji AI (OpenRouter) — bez wywołań sieciowych."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
import requests

from ai_limity import LicznikProbAI
from ai_weryfikacja import (
    DEFAULT_MODEL,
    MAX_TOKENS,
    MAX_WEJSCIE_TOKENOW,
    OPENROUTER_URL,
    BladWeryfikacjiAI,
    hash_payload,
    parsuj_odpowiedz,
    przeprowadz_weryfikacje,
    serializuj_analize,
    serializuj_wynik_obliczenia,
    szacuj_tokeny_wejscia,
    weryfikuj_przez_ai,
    zbuduj_payload_ai,
)

from obliczenia import LATA_UMOWNE, analiza_cywilna

POPRAWNA_ODPOWIEDZ = json.dumps(
    {
        "ocena": "do_weryfikacji",
        "podsumowanie": "Termin wymaga sprawdzenia reguły końca roku.",
        "watpliwosci": [
            {"artykul": "Art. 118 § 1 k.c.", "problem": "Sporna reguła końca roku."}
        ],
        "braki_danych": ["Brak informacji o egzekucji"],
    },
    ensure_ascii=False,
)


def _przyklad_wyniku():
    return SimpleNamespace(
        nazwa="Roszczenie z umowy",
        termin=date(2026, 12, 31),
        status="OK",
        podstawa_prawna="Art. 118 k.c.",
        zalozenia=["Brak wpłat"],
        ostrzezenia=["Reguła końca roku"],
        orientacyjny=False,
    )


def _payload():
    return zbuduj_payload_ai(
        {"typ_sprawy": "Klient"}, [{"obszar": "Test", "wyniki": []}], date(2026, 12, 28)
    )


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("brak JSON")
        return self._payload


def _odpowiedz_api(tresc=POPRAWNA_ODPOWIEDZ, finish_reason="stop", usage=None):
    return _FakeResponse(
        200,
        {
            "model": "test/model",
            "choices": [{"finish_reason": finish_reason, "message": {"content": tresc}}],
            "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.001},
        },
    )


def test_serializacja_wyniku_i_analizy():
    wynik = _przyklad_wyniku()
    dane = serializuj_wynik_obliczenia(wynik)
    assert dane["termin"] == "2026-12-31"
    assert dane["status"] == "OK"

    analiza = SimpleNamespace(wyniki=[wynik], ostrzezenia=["Uwaga"], nieobslugiwane=[])
    sekcja = serializuj_analize("Roszczenie", analiza)
    assert sekcja["obszar"] == "Roszczenie"
    assert sekcja["ostrzezenia"] == ["Uwaga"]
    assert "nieobslugiwane" not in sekcja


def test_payload_usuwa_puste_pola_i_serializuje_daty():
    payload = zbuduj_payload_ai(
        {"typ_sprawy": "Klient", "data": date(2023, 1, 1), "puste": None, "lista": []},
        [{"obszar": "Test", "wyniki": []}],
        date(2026, 12, 28),
    )
    assert payload["data_oceny"] == "2026-12-28"
    assert payload["dane_wejsciowe"]["data"] == "2023-01-01"
    assert "puste" not in payload["dane_wejsciowe"]


def test_hash_payload_stabilny_niezalezny_od_kolejnosci_kluczy():
    assert hash_payload({"b": 1, "a": [1, 2]}) == hash_payload({"a": [1, 2], "b": 1})
    assert hash_payload({"a": 1}) != hash_payload({"a": 2})


def test_parsowanie_poprawnej_odpowiedzi():
    wynik = parsuj_odpowiedz(POPRAWNA_ODPOWIEDZ)
    assert wynik["ocena"] == "do_weryfikacji"
    assert wynik["watpliwosci"] == [
        {"artykul": "Art. 118 § 1 k.c.", "problem": "Sporna reguła końca roku."}
    ]
    assert wynik["braki_danych"] == ["Brak informacji o egzekucji"]

    wynik_alias = parsuj_odpowiedz(
        '{"ocena": "OK", "podsumowanie": "Poprawnie.", "watpliwosci": [], "braki_danych": []}'
    )
    assert wynik_alias["ocena"] == "zgodny"

    w_bloku = parsuj_odpowiedz("```json\n" + POPRAWNA_ODPOWIEDZ + "\n```")
    assert w_bloku["ocena"] == "do_weryfikacji"


@pytest.mark.parametrize(
    "tresc",
    [
        "",
        "   ",
        '{"ocena": "zgodny", "podsumowanie": "OK", "watpliwosci": [',  # ucięty JSON
        "sama proza bez JSON-a",
        "{}",  # brak wymaganych pól
        '{"ocena": "nieznana", "podsumowanie": "x", "watpliwosci": [], "braki_danych": []}',
        '{"ocena": "zgodny", "podsumowanie": "  ", "watpliwosci": [], "braki_danych": []}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": "brak", "braki_danych": []}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": ["tekst"], "braki_danych": []}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": [{"problem": "p"}], "braki_danych": []}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": [], "braki_danych": "brak"}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": [], "braki_danych": [42]}',
        '{"ocena": "zgodny", "podsumowanie": "x", "watpliwosci": [], "braki_danych": ""}',
    ],
)
def test_parsowanie_odrzuca_niepoprawne_odpowiedzi(tresc):
    with pytest.raises(BladWeryfikacjiAI):
        parsuj_odpowiedz(tresc)


def test_weryfikuj_przez_ai_wysyla_poprawny_request(monkeypatch):
    przechwycone = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        przechwycone.update(url=url, headers=headers, json=json, timeout=timeout)
        return _odpowiedz_api()

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    rezultat = weryfikuj_przez_ai(_payload(), "sk-test", model="test/model")

    assert przechwycone["url"] == OPENROUTER_URL
    assert przechwycone["headers"]["Authorization"] == "Bearer sk-test"
    assert przechwycone["json"]["model"] == "test/model"
    assert przechwycone["json"]["max_tokens"] == MAX_TOKENS == 2500
    assert przechwycone["json"]["reasoning"] == {"effort": "none"}
    assert przechwycone["json"]["provider"]["max_price"] == {"prompt": 0.20, "completion": 0.80}
    assert rezultat["wynik"]["ocena"] == "do_weryfikacji"
    assert rezultat["usage"]["cost"] == 0.001


def test_weryfikuj_przez_ai_domyslny_model_i_brak_klucza(monkeypatch):
    with pytest.raises(BladWeryfikacjiAI):
        weryfikuj_przez_ai(_payload(), "")

    def fake_post(url, headers=None, json=None, timeout=None):
        assert json["model"] == DEFAULT_MODEL
        return _odpowiedz_api()

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    assert weryfikuj_przez_ai(_payload(), "sk-test")["wynik"]["ocena"] == "do_weryfikacji"


def test_weryfikuj_przez_ai_bledy_http_i_sieci(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _FakeResponse(401, text="Unauthorized"),
    )
    with pytest.raises(BladWeryfikacjiAI, match="401"):
        weryfikuj_przez_ai(_payload(), "sk-test")

    def wyjatek(*a, **k):
        raise requests.Timeout("timeout")

    monkeypatch.setattr("ai_weryfikacja.requests.post", wyjatek)
    with pytest.raises(BladWeryfikacjiAI, match="Błąd połączenia"):
        weryfikuj_przez_ai(_payload(), "sk-test")


def test_weryfikuj_przez_ai_error_w_http_200(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _FakeResponse(
            200, {"error": {"message": "provider failed"}, "choices": [{"message": {"content": POPRAWNA_ODPOWIEDZ}}]}
        ),
    )
    with pytest.raises(BladWeryfikacjiAI, match="provider failed"):
        weryfikuj_przez_ai(_payload(), "sk-test")


@pytest.mark.parametrize("finish_reason", ["length", "error"])
def test_weryfikuj_przez_ai_finish_reason_odrzuca(monkeypatch, finish_reason):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _odpowiedz_api(finish_reason=finish_reason),
    )
    with pytest.raises(BladWeryfikacjiAI):
        weryfikuj_przez_ai(_payload(), "sk-test")


def test_weryfikuj_przez_ai_pusta_tresc_odrzuca(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _odpowiedz_api(tresc=""),
    )
    with pytest.raises(BladWeryfikacjiAI, match="pustą"):
        weryfikuj_przez_ai(_payload(), "sk-test")


def test_za_duze_wejscie_odrzucane_przed_wywolaniem(monkeypatch):
    wywolania = {"n": 0}

    def fake_post(*a, **k):
        wywolania["n"] += 1
        return _odpowiedz_api()

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    duzy = _payload()
    duzy["dane_wejsciowe"]["tekst"] = "x" * 20000
    assert szacuj_tokeny_wejscia(duzy) > MAX_WEJSCIE_TOKENOW == 4000
    with pytest.raises(BladWeryfikacjiAI, match="zbyt duże"):
        weryfikuj_przez_ai(duzy, "sk-test")
    assert wywolania["n"] == 0


def test_przeprowadz_weryfikacje_rezerwuje_i_zapisuje_diagnostyke(tmp_path, monkeypatch):
    monkeypatch.setattr("ai_weryfikacja.requests.post", lambda *a, **k: _odpowiedz_api())
    licznik = LicznikProbAI(tmp_path / "limit.db")
    rezultat = przeprowadz_weryfikacje(_payload(), "sk-test", "test/model", licznik)
    assert rezultat["wynik"]["ocena"] == "do_weryfikacji"
    assert rezultat["pozostalo_prob"] == 9
    assert licznik.wykorzystane() == 1

    import sqlite3

    polaczenie = sqlite3.connect(str(tmp_path / "limit.db"))
    try:
        wiersz = polaczenie.execute("SELECT status, koszt FROM diagnostyka_ai").fetchone()
    finally:
        polaczenie.close()
    assert wiersz == ("ok", 0.001)


def test_przeprowadz_weryfikacje_liczy_nieudane_proby_i_umożliwia_ponowienie(tmp_path, monkeypatch):
    licznik = LicznikProbAI(tmp_path / "limit.db")
    monkeypatch.setattr("ai_weryfikacja.requests.post", lambda *a, **k: _odpowiedz_api(tresc=""))
    with pytest.raises(BladWeryfikacjiAI):
        przeprowadz_weryfikacje(_payload(), "sk-test", "test/model", licznik)
    assert licznik.wykorzystane() == 1

    monkeypatch.setattr("ai_weryfikacja.requests.post", lambda *a, **k: _odpowiedz_api())
    rezultat = przeprowadz_weryfikacje(_payload(), "sk-test", "test/model", licznik)
    assert rezultat["wynik"]["ocena"] == "do_weryfikacji"
    assert licznik.wykorzystane() == 2
    assert rezultat["pozostalo_prob"] == 8


def test_przeprowadz_weryfikacje_za_duze_wejscie_nie_zuzywa_proby(tmp_path, monkeypatch):
    wywolania = {"n": 0}

    def fake_post(*a, **k):
        wywolania["n"] += 1
        return _odpowiedz_api()

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    licznik = LicznikProbAI(tmp_path / "limit.db")
    duzy = _payload()
    duzy["dane_wejsciowe"]["tekst"] = "x" * 20000
    with pytest.raises(BladWeryfikacjiAI, match="zbyt duże"):
        przeprowadz_weryfikacje(duzy, "sk-test", "test/model", licznik)
    assert licznik.wykorzystane() == 0
    assert wywolania["n"] == 0


def test_przeprowadz_weryfikacje_wyczerpany_limit_nie_wywoluje_api(tmp_path, monkeypatch):
    wywolania = {"n": 0}

    def fake_post(*a, **k):
        wywolania["n"] += 1
        return _odpowiedz_api()

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    licznik = LicznikProbAI(tmp_path / "limit.db", limit=1)
    assert licznik.zarezerwuj()[0] is True
    with pytest.raises(BladWeryfikacjiAI, match="limit"):
        przeprowadz_weryfikacje(_payload(), "sk-test", "test/model", licznik)
    assert wywolania["n"] == 0



@pytest.mark.parametrize(
    ("wyrok", "poczatek", "lata", "koniec_roku", "termin"),
    [
        (None, "2026-12-10", 3, True, "2029-12-31"),
        (date(2026, 12, 15), "2026-12-15", 6, False, "2032-12-15"),
    ],
)
def test_ai_otrzymuje_parametry_faktycznie_uzyte_do_wyliczenia_terminu(
    wyrok, poczatek, lata, koniec_roku, termin
):
    ocena = date(2026, 12, 28)
    analiza = analiza_cywilna(
        date(2026, 1, 1), date(2026, 12, 10), [], wyrok, None, None,
        LATA_UMOWNE, "Art. 118 k.c.", ocena,
    )
    sekcja = serializuj_analize("Roszczenie / tytuł wykonawczy", analiza)
    payload = zbuduj_payload_ai({"typ_sprawy": "Klient – karta kredytowa"}, [sekcja], ocena)
    wynik = payload["wynik_algorytmu"]["obszary"][0]["wyniki"][0]

    assert payload["data_oceny"] == "2026-12-28"
    assert wynik["termin"] == termin
    assert wynik["parametry_terminu"] == {
        "data_poczatkowa": poczatek,
        "okres_lat": lata,
        "regula_konca_roku": koniec_roku,
        "poczatek_po_dacie_oceny": False,
    }


def test_ocena_ai_zalezy_od_spojnosci_werdyktu_i_uwag():
    tresc = {
        "ocena": "zgodny",
        "podsumowanie": "Sprawdzenie rachunku terminu.",
        "watpliwosci": [
            {
                "artykul": "Art. 118 k.c.",
                "problem": "Po zastosowaniu końca roku powinno być 31.12.2029 zamiast 10.12.2029.",
            }
        ],
        "braki_danych": [],
    }
    with pytest.raises(BladWeryfikacjiAI, match="ocena zgodny zawiera zastrzeżenia"):
        parsuj_odpowiedz(json.dumps(tresc))

    tresc["ocena"] = "rozbieznosc"
    wynik = parsuj_odpowiedz(json.dumps(tresc))
    assert wynik["ocena"] == "rozbieznosc"
    assert wynik["watpliwosci"] == tresc["watpliwosci"]

    tresc["watpliwosci"] = []
    with pytest.raises(BladWeryfikacjiAI, match="bez wskazania konkretnego punktu"):
        parsuj_odpowiedz(json.dumps(tresc))
