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

from ai_limity import LicznikNiedostepny, LicznikProbAI  # noqa: F401 - typy anotacji

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_HTTP_REFERER = "https://kalkulator-prawny.streamlit.app/"

# Tani model z obsługą rozumowania (cena OpenRouter: 0.05 / 0.24 USD za 1M tokenów).
# Można nadpisać sekretem OPENROUTER_MODEL.
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash"

MAX_TOKENS = 2500
REASONING_EFFORT = "none"
REQUEST_TIMEOUT = 60
# Globalny limit prób API (dobowy, Europe/Warsaw) — patrz ai_limity.py.
MAX_DLUGOSC_POZYCJI = 240
MAX_DLUGOSC_PODSUMOWANIA = 300
MAX_POZYCJI_LISTY = 2

# Limit całego wejścia (prompt systemowy + dane sprawy). Szacunek bez
# tokenizatora modelu: 1 token ≈ maks. 3 znaki (konserwatywnie dla polskiego
# tekstu i JSON-a), więc dłuższy tekst jest odrzucany przed wywołaniem API.
MAX_WEJSCIE_TOKENOW = 4000
ZNAKI_NA_TOKEN = 3

# Provider routing OpenRouter: zaakceptuj wyłącznie tańsze endpointy.
MAX_PRICE_PROMPT_USD_1M = 0.20
MAX_PRICE_COMPLETION_USD_1M = 0.80

OCENA_ZGODNY = "zgodny"
OCENA_DO_WERYFIKACJI = "do_weryfikacji"
OCENA_ROZBIEZNOSC = "rozbieznosc"
OCENA_BRAK_DANYCH = "brak_danych"
# OCENA_NIEZNANA celowo nie istnieje jako akceptowalny wynik — odpowiedź
# spoza obsługiwanych ocen jest odrzucana przed pokazaniem i cache.

_OBSLUGIWANE_OCENY = {OCENA_ZGODNY, OCENA_DO_WERYFIKACJI, OCENA_ROZBIEZNOSC, OCENA_BRAK_DANYCH}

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

SYSTEM_PROMPT = """Sprawdzasz rachunek terminu i statusu w polskim kalkulatorze przedawnienia.
Oceń wynik dla podanych danych i założeń. Nie rozstrzygaj całej sprawy prawnej.

1. Gdy wynik zawiera parametry_terminu, odczytaj datę początkową, liczbę lat
   i flagę końca roku. Dodaj wskazany okres, a jeśli flaga jest prawdziwa,
   sprawdź przesunięcie terminu na 31 grudnia otrzymanego roku. Po zdarzeniach
   używaj daty początkowej wyniku, która może się różnić od pierwotnej wymagalności.
   W innych przypadkach oprzyj kontrolę na podstawie i założeniach danego wyniku.
2. Daty są w formacie RRRR-MM-DD. Porównuj daty w tej kolejności: rok, miesiąc,
   dzień. Pole poczatek_po_dacie_oceny opisuje już porównanie początku z datą oceny.
   Przykład: 2026-05-10 jest przed 2026-05-28. Dodanie 3 lat daje 2029-05-10,
   a z regułą końca roku termin to 2029-12-31. Taki wynik ma ocenę "zgodny".
   Gdyby kalkulator podał 2029-05-10 mimo użycia końca roku, wskaż różnicę
   między datą z kalkulatora a oczekiwaną datą 2029-12-31.
3. Podaną datę wymagalności traktuj jako założenie. Nie żądaj potwierdzenia jej
   wyciągiem ani wypowiedzeniem i nie żądaj salda lub rozbicia zadłużenia, gdy te
   dane nie zmieniają sprawdzanego rachunku. Pusta lista zdarzeń lub liczba 0
   oznacza, że nie zgłoszono zdarzeń. Nie zakładaj pominiętych wpłat, uznań długu
   ani postępowań i nie wpisuj ich jako braków tylko dlatego, że mogły wystąpić.
4. Jeśli rachunek i status się zgadzają, wybierz "zgodny", podaj jedno zdanie
   z datą i regułą oraz zostaw obie listy puste. Przy "rozbieznosc" opisz krok,
   odczytany wynik i oczekiwaną wartość. "Do_weryfikacji" lub "brak_danych"
   stosuj tylko przy konkretnej niejasności, która może zmienić sprawdzany
   termin lub status. Wskaż jak, bez przypuszczeń i powtarzania tego samego
   punktu w dwóch listach. Nie wymyślaj przepisów, faktów ani dat.
5. Jeżeli wyniki mają pole nr_wyniku, dodaj pole "sprawdzenia" z osobnym
   wpisem dla każdego numeru, w tym dla wyników cywilnych i karnych.
   Skopiuj numer, dodaj ocenę z tego samego zestawu i jedno zdanie o dacie,
   statusie i zastosowanej regule albo o tym, czego nie da się ustalić.
   Ogólna ocena "zgodny" wymaga zgodności wszystkich wyników. Gdy zwracasz
   "sprawdzenia", podsumuj całość krótko, bez powtarzania uzasadnień.

Pisz po polsku. Podsumowanie ma najwyżej 2 zdania, a każda z list
watpliwosci i braki_danych ma do 2 punktów. Zwróć wyłącznie poprawny JSON:
{
  "ocena": "zgodny" | "do_weryfikacji" | "rozbieznosc" | "brak_danych",
  "podsumowanie": "krótkie podsumowanie",
  "watpliwosci": [{"artykul": "podstawa sprawdzanego kroku", "problem": "konkretna różnica"}],
  "braki_danych": ["konkretny brak i jego wpływ"],
  "sprawdzenia": [{"nr_wyniku": 1, "ocena": "zgodny", "uzasadnienie": "krótkie wyjaśnienie"}]
}
Puste listy zapisuj jako []. Gdy wyniki nie mają numerów, pomiń pole sprawdzenia.
Nie udzielaj porady prawnej.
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
        "parametry_terminu": _oczysc(getattr(wynik, "parametry_terminu", {})),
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
    payload = _oczysc(payload)
    wyniki = [
        wynik
        for obszar in payload.get("wynik_algorytmu", {}).get("obszary", [])
        for wynik in obszar.get("wyniki", [])
    ]
    if len(wyniki) > 1:
        for numer, wynik in enumerate(wyniki, start=1):
            wynik["nr_wyniku"] = numer
    return payload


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


def szacuj_tokeny_wejscia(payload: dict[str, Any]) -> int:
    """Konserwatywny szacunek tokenów wejścia (prompt systemowy + dane).

    Bez tokenizatora modelu przyjmujemy 1 token na maks. 3 znaki i zaokrąglamy
    w górę per wiadomość — przeszacowujemy, więc limit 4000 jest bezpieczny.
    """
    suma = 0
    for wiadomosc in zbuduj_messages(payload):
        znaki = sum(len(_tekst(czesci)) for czesci in [wiadomosc.get("content", "")])
        suma += (znaki + ZNAKI_NA_TOKEN - 1) // ZNAKI_NA_TOKEN
    return suma


def sprawdz_limit_wejscia(payload: dict[str, Any]) -> int:
    """Rzuca BladWeryfikacjiAI, gdy szacowane wejście przekracza limit."""
    szacunek = szacuj_tokeny_wejscia(payload)
    if szacunek > MAX_WEJSCIE_TOKENOW:
        raise BladWeryfikacjiAI(
            f"Dane do weryfikacji są zbyt duże (szacowane {szacunek} tokenów, "
            f"limit {MAX_WEJSCIE_TOKENOW}). Wynik algorytmu pozostaje bez weryfikacji AI."
        )
    return szacunek


def _normalizuj_ocene(wartosc: Any) -> str:
    """Mapuje aliasy modelu na obsługiwane oceny; nieznana ocena -> ""."""
    if not isinstance(wartosc, str):
        return ""
    klucz = wartosc.strip().lower()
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
    return ""


def _bledna_struktura(szczegol: str) -> BladWeryfikacjiAI:
    return BladWeryfikacjiAI(
        f"Model zwrócił odpowiedź o nieprawidłowej strukturze ({szczegol}). "
        "Weryfikacja została odrzucona — spróbuj ponownie."
    )


def zwaliduj_i_znormalizuj_odpowiedz(dane: Any) -> dict[str, Any]:
    """Ścisła walidacja kompletnego JSON-a modelu.

    Wymaga: dict z obsługiwana oceną, niepustym podsumowaniem oraz listami
    `watpliwosci` (dict z niepustymi `artykul`/`problem`) i `braki_danych`
    (niepuste stringi). Każde naruszenie odrzuca odpowiedź wyjątkiem.
    """
    if not isinstance(dane, dict):
        raise _bledna_struktura("oczekiwano obiektu JSON")
    for pole in ("ocena", "podsumowanie", "watpliwosci", "braki_danych"):
        if pole not in dane:
            raise _bledna_struktura(f"brak pola {pole}")

    ocena = _normalizuj_ocene(dane.get("ocena"))
    if ocena not in _OBSLUGIWANE_OCENY:
        raise _bledna_struktura(f"nieobsługiwana ocena: {dane.get('ocena')!r}")

    podsumowanie_raw = dane.get("podsumowanie")
    if not isinstance(podsumowanie_raw, str) or not podsumowanie_raw.strip():
        raise _bledna_struktura("puste podsumowanie")
    podsumowanie = _przytnij(podsumowanie_raw, MAX_DLUGOSC_PODSUMOWANIA)

    watpliwosci_raw = dane.get("watpliwosci")
    if not isinstance(watpliwosci_raw, list):
        raise _bledna_struktura("watpliwosci nie jest listą")
    watpliwosci: list[dict[str, str]] = []
    for pozycja in watpliwosci_raw[:MAX_POZYCJI_LISTY]:
        if not isinstance(pozycja, dict):
            raise _bledna_struktura("element watpliwosci nie jest obiektem")
        artykul = pozycja.get("artykul")
        problem = pozycja.get("problem")
        if not isinstance(artykul, str) or not artykul.strip():
            raise _bledna_struktura("watpliwosc bez artykulu")
        if not isinstance(problem, str) or not problem.strip():
            raise _bledna_struktura("watpliwosc bez problemu")
        watpliwosci.append(
            {
                "artykul": _przytnij(artykul, 80),
                "problem": _przytnij(problem, MAX_DLUGOSC_POZYCJI),
            }
        )

    braki_raw = dane.get("braki_danych")
    if not isinstance(braki_raw, list):
        raise _bledna_struktura("braki_danych nie jest listą")
    braki: list[str] = []
    for pozycja in braki_raw[:MAX_POZYCJI_LISTY]:
        if not isinstance(pozycja, str) or not pozycja.strip():
            raise _bledna_struktura("element braki_danych nie jest niepustym tekstem")
        braki.append(_przytnij(pozycja, MAX_DLUGOSC_POZYCJI))

    if ocena == OCENA_ZGODNY and (watpliwosci or braki):
        raise _bledna_struktura("ocena zgodny zawiera zastrzeżenia")
    if ocena == OCENA_ROZBIEZNOSC and not watpliwosci:
        raise _bledna_struktura("ocena rozbieżności bez wskazania konkretnego punktu")

    return {
        "ocena": ocena,
        "podsumowanie": podsumowanie,
        "watpliwosci": watpliwosci,
        "braki_danych": braki,
    }


def _odblokuj_json(tekst: str) -> str:
    oczyszczony = tekst.strip()
    if oczyszczony.startswith("```"):
        linie = oczyszczony.splitlines()
        if linie and linie[0].strip().startswith("```"):
            linie = linie[1:]
        if linie and linie[-1].strip().startswith("```"):
            linie = linie[:-1]
        oczyszczony = "\n".join(linie).strip()
    return oczyszczony


def _sprawdz_pokrycie_wynikow(dane: dict, ocena_ogolna: str, etykiety: dict[int, str]) -> list[dict[str, str]]:
    """Wymaga jednego uzasadnienia na każdy wynik wysłany do AI."""
    pozycje = dane.get("sprawdzenia")
    if not isinstance(pozycje, list):
        raise _bledna_struktura("brak osobnej oceny wszystkich wyników")
    sprawdzenia = {}
    for pozycja in pozycje:
        if not isinstance(pozycja, dict):
            raise _bledna_struktura("nieprawidłowa ocena pojedynczego wyniku")
        numer = pozycja.get("nr_wyniku")
        if type(numer) is not int or numer not in etykiety or numer in sprawdzenia:
            raise _bledna_struktura("nieprawidłowy lub powtórzony numer wyniku")
        ocena = _normalizuj_ocene(pozycja.get("ocena"))
        uzasadnienie = pozycja.get("uzasadnienie")
        if (
            ocena not in _OBSLUGIWANE_OCENY
            or not isinstance(uzasadnienie, str)
            or not uzasadnienie.strip()
        ):
            raise _bledna_struktura("brak poprawnej oceny lub uzasadnienia pojedynczego wyniku")
        if ocena_ogolna == OCENA_ZGODNY and ocena != OCENA_ZGODNY:
            raise _bledna_struktura("ocena ogólna jest sprzeczna z oceną pojedynczego wyniku")
        sprawdzenia[numer] = {"obszar": etykiety[numer], "uzasadnienie": _przytnij(uzasadnienie)}
    if sprawdzenia.keys() != etykiety.keys():
        raise _bledna_struktura("brak osobnej oceny wszystkich wyników")
    return [sprawdzenia[numer] for numer in etykiety]


def parsuj_odpowiedz(tresc: str, *, etykiety_wynikow: dict[int, str] | None = None) -> dict[str, Any]:
    """Parsuje i ściśle waliduje odpowiedź modelu.

    Akceptuje wyłącznie kompletny JSON (opcjonalnie w bloku markdown).
    Pusta, ucięta lub niepoprawna odpowiedź rzuca BladWeryfikacjiAI.
    """
    surowa = _tekst(tresc)
    if not surowa:
        raise BladWeryfikacjiAI(
            "Model zwrócił pustą odpowiedź. Weryfikacja została odrzucona — spróbuj ponownie."
        )
    oczyszczony = _odblokuj_json(surowa)
    kandydaci = [oczyszczony]
    poczatek = oczyszczony.find("{")
    koniec = oczyszczony.rfind("}")
    if poczatek != -1 and koniec > poczatek and oczyszczony[poczatek : koniec + 1] != oczyszczony:
        kandydaci.append(oczyszczony[poczatek : koniec + 1])
    dane = None
    for kandydat in kandydaci:
        try:
            wynik = json.loads(kandydat)
        except (ValueError, TypeError):
            continue
        if isinstance(wynik, dict):
            dane = wynik
            break
    if dane is None:
        raise BladWeryfikacjiAI(
            "Model zwrócił niepełną odpowiedź (ucięty lub nieprawidłowy JSON). "
            "Weryfikacja została odrzucona — spróbuj ponownie."
        )
    ocena = zwaliduj_i_znormalizuj_odpowiedz(dane)
    if etykiety_wynikow:
        ocena["sprawdzenia"] = _sprawdz_pokrycie_wynikow(dane, ocena["ocena"], etykiety_wynikow)
    return ocena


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

    sprawdz_limit_wejscia(payload)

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
        # Domyślny DeepSeek potrafi zużyć cały limit max_tokens na rozumowanie
        # i zwrócić puste content. "none" wyłącza rozumowanie (model nadal
        # odpowiada bezpośrednio w JSON), więc limit wystarcza na zwięzłą odpowiedź.
        "reasoning": {"effort": REASONING_EFFORT},
        "response_format": {"type": "json_object"},
        "provider": {
            "max_price": {
                "prompt": MAX_PRICE_PROMPT_USD_1M,
                "completion": MAX_PRICE_COMPLETION_USD_1M,
            }
        },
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
    except ValueError as exc:
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.") from exc
    if not isinstance(dane, dict):
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.")

    # OpenRouter może zwrócić błąd API także przy HTTP 200 (pole error).
    blad_glowny = dane.get("error")
    if blad_glowny:
        opis = blad_glowny.get("message") if isinstance(blad_glowny, dict) else blad_glowny
        raise BladWeryfikacjiAI(f"OpenRouter zgłosił błąd: {_tekst(opis) or 'nieznany błąd'}")

    try:
        wybor = dane["choices"][0]
    except (KeyError, IndexError, TypeError) as exc:
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.") from exc
    if not isinstance(wybor, dict):
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.")

    blad_wyboru = wybor.get("error")
    if blad_wyboru:
        opis = blad_wyboru.get("message") if isinstance(blad_wyboru, dict) else blad_wyboru
        raise BladWeryfikacjiAI(f"Model zgłosił błąd: {_tekst(opis) or 'nieznany błąd'}")

    finish_reason = wybor.get("finish_reason")
    if finish_reason == "length":
        raise BladWeryfikacjiAI(
            "Odpowiedź modelu została ucięta (limit tokenów). "
            "Weryfikacja została odrzucona — spróbuj ponownie."
        )
    if finish_reason == "error":
        raise BladWeryfikacjiAI(
            "Model zgłosił błąd podczas generowania odpowiedzi. "
            "Weryfikacja została odrzucona — spróbuj ponownie."
        )
    if finish_reason not in (None, "stop"):
        raise BladWeryfikacjiAI(
            "Model zwrócił niepełną odpowiedź. Weryfikacja została odrzucona — spróbuj ponownie."
        )

    komunikat = wybor.get("message") or {}
    if not isinstance(komunikat, dict):
        raise BladWeryfikacjiAI("Nieprawidłowa struktura odpowiedzi OpenRouter.")
    tresc = komunikat.get("content")
    if isinstance(tresc, list):
        tresc = "\n".join(
            _tekst(p.get("text")) if isinstance(p, dict) else _tekst(p) for p in tresc
        )
    tresc = tresc if isinstance(tresc, str) else _tekst(tresc)

    etykiety_wynikow = {}
    for obszar in payload.get("wynik_algorytmu", {}).get("obszary", []):
        wyniki = obszar.get("wyniki", [])
        for wynik in wyniki:
            if "nr_wyniku" in wynik:
                nazwa_obszaru = obszar.get("obszar", "Wynik")
                if len(wyniki) > 1 and wynik.get("nazwa"):
                    nazwa_obszaru += f" — {wynik['nazwa']}"
                etykiety_wynikow[wynik["nr_wyniku"]] = nazwa_obszaru

    return {
        "wynik": parsuj_odpowiedz(tresc, etykiety_wynikow=etykiety_wynikow),
        "model": _tekst(dane.get("model")) or wybrany_model,
        "usage": dane.get("usage") if isinstance(dane.get("usage"), dict) else {},
    }


def przeprowadz_weryfikacje(
    payload: dict[str, Any],
    api_key: str,
    model: str | None,
    licznik: LicznikProbAI,
) -> dict[str, Any]:
    """Rezerwuje próbę w globalnym liczniku i wykonuje weryfikację AI.

    Kolejność: odrzucenie za dużego wejścia (bez próby) -> atomowa rezerwacja
    -> wywołanie API -> diagnostyka metadanych (bez treści i klucza).
    Próba jest zużywana także przy błędzie sieci lub modelu.
    """
    sprawdz_limit_wejscia(payload)
    zarezerwowano, pozostalo = licznik.zarezerwuj()
    if not zarezerwowano:
        raise BladWeryfikacjiAI(
            "Wykorzystano dzienny limit prób weryfikacji AI (10 prób dziennie, Europe/Warsaw)."
        )
    wybrany_model = _tekst(model) or DEFAULT_MODEL
    try:
        rezultat = weryfikuj_przez_ai(payload, api_key, model=wybrany_model)
    except BladWeryfikacjiAI:
        try:
            licznik.zapisz_diagnostyke(wybrany_model, "blad")
        except LicznikNiedostepny:
            pass
        raise
    try:
        licznik.zapisz_diagnostyke(wybrany_model, "ok", rezultat.get("usage") or {})
    except LicznikNiedostepny:
        pass
    rezultat["pozostalo_prob"] = pozostalo
    return rezultat
