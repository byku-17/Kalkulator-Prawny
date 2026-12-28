"""Testy modułu weryfikacji AI (OpenRouter) — bez wywołań sieciowych."""

from datetime import date
from types import SimpleNamespace

import pytest
import requests

from ai_weryfikacja import (
    DEFAULT_MODEL,
    MAX_WERYFIKACJI_NA_SESJE,
    OPENROUTER_URL,
    BladWeryfikacjiAI,
    hash_payload,
    parsuj_odpowiedz,
    serializuj_analize,
    serializuj_wynik_obliczenia,
    weryfikuj_przez_ai,
    zbuduj_payload_ai,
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


def test_serializacja_wyniku_i_analizy():
    wynik = _przyklad_wyniku()
    dane = serializuj_wynik_obliczenia(wynik)
    assert dane["termin"] == "2026-12-31"
    assert dane["status"] == "OK"
    assert dane["zalozenia"] == ["Brak wpłat"]

    analiza = SimpleNamespace(wyniki=[wynik], ostrzezenia=["Uwaga"], nieobslugiwane=[])
    sekcja = serializuj_analize("Roszczenie", analiza)
    assert sekcja["obszar"] == "Roszczenie"
    assert len(sekcja["wyniki"]) == 1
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
    assert "lista" not in payload["dane_wejsciowe"]


def test_hash_payload_stabilny_niezalezny_od_kolejnosci_kluczy():
    a = {"b": 1, "a": [1, 2], "c": {"y": 2, "x": 1}}
    b = {"c": {"x": 1, "y": 2}, "a": [1, 2], "b": 1}
    assert hash_payload(a) == hash_payload(b)
    assert hash_payload(a) != hash_payload({"b": 2, "a": [1, 2], "c": {"y": 2, "x": 1}})


def test_parsowanie_poprawnego_json_w_bloku_markdown():
    tresc = """```json
    {
      "ocena": "OK",
      "podsumowanie": "Termin wygląda poprawnie.",
      "watpliwosci": [
        {"artykul": "Art. 118 § 1 k.c.", "problem": "Sporna reguła końca roku."}
      ],
      "braki_danych": ["Brak informacji o egzekucji"]
    }
    ```"""
    wynik = parsuj_odpowiedz(tresc)
    assert wynik["ocena"] == "zgodny"
    assert wynik["podsumowanie"] == "Termin wygląda poprawnie."
    assert wynik["watpliwosci"] == [
        {"artykul": "Art. 118 § 1 k.c.", "problem": "Sporna reguła końca roku."}
    ]
    assert wynik["braki_danych"] == ["Brak informacji o egzekucji"]


def test_parsowanie_json_z_dodatkowym_tekstem_i_aliasami_ocen():
    wynik = parsuj_odpowiedz('Oto wynik: {"ocena": "błąd", "podsumowanie": "Zły termin"} koniec')
    assert wynik["ocena"] == "rozbieznosc"
    assert wynik["watpliwosci"] == []

    wynik2 = parsuj_odpowiedz('{"ocena": "brak danych", "podsumowanie": "Brak daty"}')
    assert wynik2["ocena"] == "brak_danych"

    wynik3 = parsuj_odpowiedz(
        '{"ocena": "do_weryfikacji", "podsumowanie": "Sprawdź", '
        '"rozbieznosci": ["Art. 291 § 2 k.p. — mieszanie terminów"], '
        '"braki_i_ryzyka": ["Brak daty umowy"]}'
    )
    assert wynik3["ocena"] == "do_weryfikacji"
    assert wynik3["watpliwosci"][0]["problem"].startswith("Art. 291 § 2 k.p.")
    assert wynik3["braki_danych"] == ["Brak daty umowy"]


def test_parsowanie_uszkodzonego_json_odzyskuje_pola():
    ucieta = (
        '{"ocena": "do_weryfikacji", "podsumowanie": "Termin wymaga sprawdzenia.", '
        '"watpliwosci": [{"artykul": "Art. 291 § 2 k.p.", "problem": "Mieszanie terminów."}, '
        '{"artykul": "Art. 118 § 1 k.c.", "problem": "Reguła końca roku."}, '
        '{"artykul": "Art. 442¹ k.c.", "problem": "Ucięty wpis bez klauzuli'
    )
    wynik = parsuj_odpowiedz(ucieta)
    assert wynik["ocena"] == "do_weryfikacji"
    assert wynik["podsumowanie"] == "Termin wymaga sprawdzenia."
    assert len(wynik["watpliwosci"]) == 2
    assert wynik["watpliwosci"][0]["artykul"] == "Art. 291 § 2 k.p."


def test_parsowanie_tekstu_bez_jsona_nie_wybucha():
    wynik = parsuj_odpowiedz("Model nie zwrócił JSON-a, tylko tekst.")
    assert wynik["ocena"] == "nieznana"
    assert "Model nie zwrócił" in wynik["podsumowanie"]
    assert wynik["watpliwosci"] == []
    assert wynik["braki_danych"] == []

    pusty = parsuj_odpowiedz("")
    assert pusty["ocena"] == "nieznana"
    assert pusty["podsumowanie"] == "Brak odpowiedzi modelu."


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("brak JSON")
        return self._payload


def test_weryfikuj_przez_ai_wysyla_poprawny_request(monkeypatch):
    przechwycone = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        przechwycone.update(url=url, headers=headers, json=json, timeout=timeout)
        return _FakeResponse(
            200,
            {
                "model": "test/model",
                "choices": [
                    {"message": {"content": '{"ocena": "zgodny", "podsumowanie": "OK"}'}}
                ],
                "usage": {"total_tokens": 123},
            },
        )

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    payload = zbuduj_payload_ai({"typ_sprawy": "Klient"}, [{"obszar": "Test", "wyniki": []}], date(2026, 12, 28))
    rezultat = weryfikuj_przez_ai(payload, "sk-test", model="test/model")

    assert przechwycone["url"] == OPENROUTER_URL
    assert przechwycone["headers"]["Authorization"] == "Bearer sk-test"
    assert przechwycone["headers"]["HTTP-Referer"] == "https://kalkulator-prawny.streamlit.app/"
    assert przechwycone["json"]["model"] == "test/model"
    assert przechwycone["json"]["max_tokens"] > 0
    assert przechwycone["json"]["reasoning"] == {"effort": "none"}
    assert przechwycone["json"]["messages"][0]["role"] == "system"
    assert "2026-12-28" in przechwycone["json"]["messages"][1]["content"]
    assert rezultat["wynik"]["ocena"] == "zgodny"
    assert rezultat["model"] == "test/model"
    assert rezultat["usage"]["total_tokens"] == 123


def test_weryfikuj_przez_ai_domyslny_model_i_brak_klucza(monkeypatch):
    with pytest.raises(BladWeryfikacjiAI):
        weryfikuj_przez_ai({}, "")

    def fake_post(url, headers=None, json=None, timeout=None):
        assert json["model"] == DEFAULT_MODEL
        return _FakeResponse(200, {"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr("ai_weryfikacja.requests.post", fake_post)
    rezultat = weryfikuj_przez_ai({}, "sk-test")
    assert rezultat["wynik"]["ocena"] == "nieznana"


def test_weryfikuj_przez_ai_obsluguje_bledy_http_i_sieci(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _FakeResponse(429, text="rate limit"),
    )
    with pytest.raises(BladWeryfikacjiAI, match="429"):
        weryfikuj_przez_ai({}, "sk-test")

    def wyjatek(*a, **k):
        raise requests.Timeout("timeout")

    monkeypatch.setattr("ai_weryfikacja.requests.post", wyjatek)
    with pytest.raises(BladWeryfikacjiAI, match="Błąd połączenia"):
        weryfikuj_przez_ai({}, "sk-test")


def test_weryfikuj_przez_ai_zla_struktura_odpowiedzi(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _FakeResponse(200, {"choices": []}),
    )
    with pytest.raises(BladWeryfikacjiAI, match="Nieprawidłowa struktura"):
        weryfikuj_przez_ai({}, "sk-test")


def test_weryfikuj_przez_ai_pusta_odpowiedz_przy_limicie_tokenow(monkeypatch):
    monkeypatch.setattr(
        "ai_weryfikacja.requests.post",
        lambda *a, **k: _FakeResponse(
            200,
            {
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": "", "reasoning": "długie rozumowanie"},
                    }
                ]
            },
        ),
    )
    with pytest.raises(BladWeryfikacjiAI, match="wyczerpał limit tokenów"):
        weryfikuj_przez_ai({}, "sk-test")


def test_limit_sesji_jest_dodatni():
    assert MAX_WERYFIKACJI_NA_SESJE == 3
