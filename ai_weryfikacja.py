"""Weryfikacja wyniku kalkulatora przez AI (OpenRouter).

Moduł odpowiada za:
- serializację wyniku algorytmu do ustrukturyzowanego, bezpiecznego JSON,
- budowę promptu kontroli jakości,
- wywołanie API OpenRouter z limitem rozmiaru odpowiedzi,
- odporną normalizację odpowiedzi modelu.

Klucz API jest przekazywany z warstwy UI (sekrety) — moduł nie czyta plików
ani zmiennych środowiskowych. AI jest wyłącznie kontrolą jakości: nie zmienia
wyniku algorytmu i nie zastępuje porady prawnej.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from typing import Any

import requests

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_HTTP_REFERER = "https://kalkulator-prawny.streamlit.app/"

# Tani model z obsługą rozumowania (cena OpenRouter: 0.05 / 0.24 USD za 1M tokenów).
# Można nadpisać sekretem OPENROUTER_MODEL.
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"

MAX_TOKENS = 900
REQUEST_TIMEOUT = 60
MAX_WERYFIKACJI_NA_SESJE = 3
MAX_DLUGOSC_POZYCJI = 600
MAX_POZYCJI_LISTY = 10

OCENA_ZGODNY = "zgodny"
OCENA_DO_WERYFIKACJI = "do_weryfikacji"
OCENA_ROZBIEZNOSC = "rozbieznosc"
OCENA_BRAK_DANYCH = "brak_danych"
OCENA_NIEZNANA = "nieznana"

_ALIASY_OCEN = {
    "zgodny": OCENA_ZGODNY,
    "zgodna": OCENA_ZGODNY,
    "zgodne": OCENA_ZGODNY,
    "ok": OCENA_ZGODNY,
    "poprawny": OCENA_ZGODNY,
    "poprawna": OCENA_ZGODNY,
    "prawidlowy": OCENA_ZGODNY,
    "prawidłowy": OCENA_ZGODNY,
    "do_weryfikacji": OCENA_DO_WERYFIKACJI,
    "weryfikacja": OCENA_DO_WERYFIKACJI,
    "watpliwosci": OCENA_DO_WERYFIKACJI,
    "wątpliwości": OCENA_DO_WERYFIKACJI,
    "niepewny": OCENA_DO_WERYFIKACJI,
    "rozbieznosc": OCENA_ROZBIEZNOSC,
    "rozbieżność": OCENA_ROZBIEZNOSC,
    "blad": OCENA_ROZBIEZNOSC,
    "błąd": OCENA_ROZBIEZNOSC,
    "niezgodny": OCENA_ROZBIEZNOSC,
    "niepoprawny": OCENA_ROZBIEZNOSC,
    "error": OCENA_ROZBIEZNOSC,
    "brak_danych": OCENA_BRAK_DANYCH,
    "brak danych": OCENA_BRAK_DANYCH,
    "niewystarczajace_dane": OCENA_BRAK_DANYCH,
    "niewystarczające dane": OCENA_BRAK_DANYCH,
}

SYSTEM_PROMPT = """Jesteś asystentem kontroli jakości w polskim kalkulatorze \
przedawnienia roszczeń i karalności. Otrzymasz dane wejściowe oraz wynik \
deterministycznego algorytmu w formacie JSON.

Twoim zadaniem jest niezależna weryfikacja poprawności wyniku algorytmu:
1. Sprawdź, czy termin i status wynikają z podanej podstawy prawnej oraz dat \
(uwzględnij wpłaty/uznania długu, egzekucję, tytuł wykonawczy, przepisy przejściowe).
2. Sprawdź, czy status odpowiada dacie oceny (data_oceny) i czy nie pominięto \
okoliczności wpływających na bieg terminu.
3. Nie wymyślaj przepisów, faktów ani dat. Jeśli brakuje danych lub nie masz \
pewności, użyj oceny "do_weryfikacji" albo "brak_danych" i opisz czego brakuje.
4. Nie udzielaj porady prawnej ani rekomendacji dla konkretnej sprawy.
5. Zwróć WYŁĄCZNIE poprawny JSON (bez markdown i komentarzy) o strukturze:
{
  "ocena": "zgodny" | "do_weryfikacji" | "rozbieznosc" | "brak_danych",
  "podsumowanie": "1-3 zwięzłe zdania",
  "rozbieznosci": ["konkretna rozbieżność lub pusty obiekt, jeśli brak"],
  "braki_i_ryzyka": ["brakujące dane lub ryzyko interpretacyjne"],
  "wnioski": ["krótkie wnioski kontrolne"]
}
Pole "rozbieznosci" wypełniaj tylko przy realnych błędach; puste listy zapisuj jako [].
"""


class BladWeryfikacjiAI(Exception):
    """Błąd komunikacji z OpenRouter lub nieprawidłowa odpowiedź API."""


def _tekst(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _przytnij(value: Any, max_dlugosc: int = MAX_DLUGOSC_POZYCJI) -> str:
    return _tekst(value)[:max_dlugosc]


def _iso(value: Any) -> str | None:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return None


def _oczysc(dane: Any) -> Any:
    """Rekurencyjnie usuwa puste wartości i zamienia daty na ISO."""
    if isinstance(dane, dict):
        wynik: dict[str, Any] = {}
        for klucz, wartosc in dane.items():
            oczyszczona = _oczysc(wartosc)
            if oczyszczona is None or oczyszczona == "" or oczyszczona == [] or oczyszczona == {}:
                continue
            wynik[str(klucz)] = oczyszczona
        return wynik
    if isinstance(dane, (list, tuple)):
        return [_oczysc(v) for v in dane if v is not None]
    if isinstance(dane, (datetime, date)):
        return dane.isoformat()
    return dane


def serializuj_wynik_obliczenia(wynik: Any) -> dict[str, Any]:
    """Zamienia pojedynczy wynik (WynikObliczenia) w słownik dla AI."""
    return {
        "nazwa": _tekst(getattr(wynik, "nazwa", "")),
        "status": _tekst(getattr(wynik, "status", "")),
        "termin": _iso(getattr(wynik, "termin", None)),
        "podstawa_prawna": _tekst(getattr(wynik, "podstawa_prawna", "")),
        "zalozenia": [_tekst(z) for z in (getattr(wynik, "zalozenia", None) or []) if _tekst(z)],
        "ostrzezenia": [_tekst(o) for o in (getattr(wynik, "ostrzezenia", None) or []) if _tekst(o)],
        "orientacyjny": bool(getattr(wynik, "orientacyjny", False)),
    }


def serializuj_analize(obszar: str, analiza: Any) -> dict[str, Any]:
    """Zamienia wynik analizy (cywilnej/karnej/zatarcia) w słownik dla AI."""
    dane: dict[str, Any] = {
        "obszar": _tekst(obszar),
        "wyniki": [
            serializuj_wynik_obliczenia(w)
            for w in (getattr(analiza, "wyniki", None) or [])
        ],
    }
    for pole in ("ostrzezenia", "nieobslugiwane"):
        wartosci = [_tekst(v) for v in (getattr(analiza, pole, None) or []) if _tekst(v)]
        if wartosci:
            dane[pole] = wartosci
    return dane


def zbuduj_payload_ai(
    dane_wejsciowe: dict[str, Any],
    sekcje: list[dict[str, Any]],
    data_oceny: date | None = None,
) -> dict[str, Any]:
    """Buduje kompletny, pozbawiony pustych pól ładunek dla AI."""
    payload = {
        "data_oceny": data_oceny.isoformat() if isinstance(data_oceny, date) else data_oceny,
        "dane_wejsciowe": dane_wejsciowe,
        "wynik_algorytmu": {"obszary": sekcje},
    }
    return _oczysc(payload)


def hash_payload(payload: dict[str, Any]) -> str:
    """Stabilny skrót ładunku — klucz cache weryfikacji w sesji."""
    kanoniczny = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(kanoniczny.encode("utf-8")).hexdigest()


def zbuduj_messages(payload: dict[str, Any]) -> list[dict[str, str]]:
    """Buduje listę komunikatów dla API OpenRouter."""
    tresc_uzytkownika = (
        "Dane wejściowe i wynik algorytmu do weryfikacji (JSON):\n"
        + json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": tresc_uzytkownika},
    ]


def _lista_tekstow(wartosc: Any) -> list[str]:
    if isinstance(wartosc, str):
        wartosc = [wartosc]
    if not isinstance(wartosc, list):
        return []
    wynik: list[str] = []
    for pozycja in wartosc[:MAX_POZYCJI_LISTY]:
        if isinstance(pozycja, dict):
            tekst = "; ".join(
                f"{k}: {_tekst(v)}" for k, v in pozycja.items() if _tekst(v)
            )
        else:
            tekst = _tekst(pozycja)
        if tekst:
            wynik.append(tekst[:MAX_DLUGOSC_POZYCJI])
    return wynik


def _normalizuj_ocene(wartosc: Any) -> str:
    klucz = _tekst(wartosc).lower()
    if klucz in _ALIASY_OCEN:
        return _ALIASY_OCEN[klucz]
    if klucz.startswith("zgodn") or klucz.startswith("poprawn"):
        return OCENA_ZGODNY
    if "rozbie" in klucz or klucz.startswith("niezgodn") or klucz.startswith("blad") or klucz.startswith("błąd"):
        return OCENA_ROZBIEZNOSC
    if klucz.startswith("brak"):
        return OCENA_BRAK_DANYCH
    if "weryfik" in klucz or "wątpliw" in klucz or "watpliw" in klucz:
        return OCENA_DO_WERYFIKACJI
    return OCENA_NIEZNANA


def normalizuj_odpowiedz(dane: dict[str, Any]) -> dict[str, Any]:
    """Sprowadza odpowiedź modelu do bezpiecznego, przewidywalnego kształtu."""
    podsumowanie = _przytnij(dane.get("podsumowanie"), 1500)
    return {
        "ocena": _normalizuj_ocene(dane.get("ocena")),
        "podsumowanie": podsumowanie,
        "rozbieznosci": _lista_tekstow(dane.get("rozbieznosci")),
        "braki_i_ryzyka": _lista_tekstow(dane.get("braki_i_ryzyka")),
        "wnioski": _lista_tekstow(dane.get("wnioski")),
    }


def _wyciagnij_json(tekst: str) -> dict[str, Any] | None:
    oczyszczony = tekst.strip()
    if oczyszczony.startswith("```"):
        linie = oczyszczony.splitlines()
        if linie and linie[0].strip().startswith("```"):
            linie = linie[1:]
        if linie and linie[-1].strip().startswith("```"):
            linie = linie[:-1]
        oczyszczony = "\n".join(linie).strip()
    for kandydat in (oczyszczony,):
        try:
            dane = json.loads(kandydat)
        except (ValueError, TypeError):
            continue
        if isinstance(dane, dict):
            return dane
    poczatek = oczyszczony.find("{")
    koniec = oczyszczony.rfind("}")
    if poczatek != -1 and koniec > poczatek:
        try:
            dane = json.loads(oczyszczony[poczatek : koniec + 1])
        except (ValueError, TypeError):
            return None
        if isinstance(dane, dict):
            return dane
    return None


def parsuj_odpowiedz(tresc: str) -> dict[str, Any]:
    """Parsuje odpowiedź modelu; przy błędzie zwraca surowy tekst jako podsumowanie."""
    surowa = _tekst(tresc)
    dane = _wyciagnij_json(surowa) if surowa else None
    if dane is None:
        return {
            "ocena": OCENA_NIEZNANA,
            "podsumowanie": _przytnij(surowa, 1500) or "Brak odpowiedzi modelu.",
            "rozbieznosci": [],
            "braki_i_ryzyka": [],
            "wnioski": [],
        }
    return normalizuj_odpowiedz(dane)


def weryfikuj_przez_ai(
    payload: dict[str, Any],
    api_key: str,
    model: str | None = DEFAULT_MODEL,
    timeout: int = REQUEST_TIMEOUT,
    max_tokens: int = MAX_TOKENS,
) -> dict[str, Any]:
    """Wysyła wynik do OpenRouter i zwraca znormalizowaną weryfikację.

    Zwraca słownik: {"wynik": {...}, "model": str, "usage": dict}.
    Rzuca BladWeryfikacjiAI przy braku klucza, błędzie sieci/API lub złej strukturze.
    """
    klucz = _tekst(api_key)
    if not klucz:
        raise BladWeryfikacjiAI("Brak klucza API OpenRouter.")

    wybrany_model = _tekst(model) or DEFAULT_MODEL
    naglowki = {
        "Authorization": f"Bearer {klucz}",
        "Content-Type": "application/json",
        "HTTP-Referer": OPENROUTER_HTTP_REFERER,
        "X-Title": "Kalkulator Prawny",
    }
    cialo = {
        "model": wybrany_model,
        "messages": zbuduj_messages(payload),
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
    }
    try:
        odpowiedz = requests.post(OPENROUTER_URL, headers=naglowki, json=cialo, timeout=timeout)
    except requests.RequestException as exc:
        raise BladWeryfikacjiAI(f"Błąd połączenia z OpenRouter: {exc}") from exc

    if odpowiedz.status_code != 200:
        fragment = _tekst(getattr(odpowiedz, "text", ""))[:300]
        raise BladWeryfikacjiAI(
            f"OpenRouter zwrócił HTTP {odpowiedz.status_code}"
            + (f": {fragment}" if fragment else ".")
        )

    try:
        dane = odpowiedz.json()
        tresc = dane["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.") from exc

    if isinstance(tresc, list):
        tresc = "\n".join(
            _tekst(p.get("text")) if isinstance(p, dict) else _tekst(p) for p in tresc
        )

    return {
        "wynik": parsuj_odpowiedz(tresc if isinstance(tresc, str) else _tekst(tresc)),
        "model": _tekst(dane.get("model")) or wybrany_model,
        "usage": dane.get("usage") if isinstance(dane.get("usage"), dict) else {},
    }
