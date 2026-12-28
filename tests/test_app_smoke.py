"""
Test dymny (smoke test) interfejsu Streamlit.

Uruchamia aplikację przez AppTest, loguje się hasłem testowym i sprawdza,
że nowy przepływ (2 kroki + karta decyzyjna) działa bez wyjątków.
"""
import contextlib
from datetime import date
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / ".streamlit" / "secrets.toml"
HASLO_TESTOWE = "test123"


@pytest.fixture(scope="module")
def app_klient():
    """Udostępnia zalogowany AppTest, zarządzając plikiem sekretów."""
    SECRETS.parent.mkdir(exist_ok=True)
    backup = SECRETS.read_text(encoding="utf-8") if SECRETS.exists() else None
    SECRETS.write_text(f'HASLO_DO_APLIKACJI = "{HASLO_TESTOWE}"\n', encoding="utf-8")

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.run()
    at.text_input(key="password").set_value(HASLO_TESTOWE)
    at.run()

    yield at

    if backup is not None:
        SECRETS.write_text(backup, encoding="utf-8")
    else:
        with contextlib.suppress(FileNotFoundError):
            SECRETS.unlink()


def test_aplikacja_renderuje_po_zalogowaniu(app_klient):
    at = app_klient
    assert not at.exception
    # Po zalogowaniu widoczny radio typ_sprawy i checkboxy etapów
    assert len(at.radio) > 0
    assert len(at.checkbox) == 5


def test_analiza_umowna_poprawne_dane(app_klient):
    at = app_klient
    # Domyślny typ: Klient – umowa pożyczki (radio index 0)
    at.date_input(key="data_zawarcia_umowy").set_value(date(2023, 1, 1)).run()
    at.date_input(key="data_wymagalnosci").set_value(date(2023, 1, 1)).run()
    at.button(key="btn_sprawdz").click().run()
    assert not at.exception
    # Sprawdź, że jakiś wynik się pojawił (nie sprawdzamy dokładnego tekstu)
    assert len(at.success) > 0 or len(at.info) > 0 or len(at.warning) > 0


def test_analiza_karna_poprawne_dane(app_klient):
    at = app_klient
    # Zmień typ na "Deficyt – osoba trzecia" (radio index 3)
    at.radio(key="typ_sprawy").set_value("Deficyt – osoba trzecia").run()
    # Włącz ocenę karalności
    at.checkbox(key="etap_karny").set_value(True).run()
    at.date_input(key="data_czynu").set_value(date(2022, 5, 1)).run()
    at.multiselect(key="kwalifikacje").set_value(["Oszustwo (art. 286 § 1 k.k.) – zagrożenie do 8 lat"]).run()
    at.button(key="btn_sprawdz").click().run()
    assert not at.exception
    # Sprawdź, że jakiś wynik się pojawił (niekoniecznie konkretny tekst)
    assert len(at.success) > 0 or len(at.info) > 0 or len(at.warning) > 0


def _ustaw_klienta(at, data_wymagalnosci):
    at.radio(key="typ_sprawy").set_value("Klient – umowa pożyczki").run()
    for klucz in ("etap_cywilny", "etap_egzekucja", "etap_karny", "etap_zatarcie"):
        at.checkbox(key=klucz).set_value(False).run()
    at.date_input(key="data_wymagalnosci").set_value(data_wymagalnosci).run()


def test_karalnosc_przy_pozyczce_bez_wszczetego_postepowania(app_klient):
    at = app_klient
    _ustaw_klienta(at, date(2022, 12, 29))
    at.text_area[0].set_value("").run()
    at.button(key="btn_sprawdz").click().run()

    assert any("Nie oceniano karalności" in m.value for m in at.info)
    assert at.session_state["wynik_analizy"]["wyniki_karne"] == []
    assert not any("nic nie zrobisz" in m.value for m in at.error)

    at.checkbox(key="etap_karny").set_value(True).run()
    at.button(key="btn_sprawdz").click().run()
    assert any(
        "podaj datę podejrzewanego czynu i wybierz kwalifikację do obliczenia" in m.value
        for m in at.info
    )
    assert at.session_state["wynik_analizy"]["wyniki_karne"] == []

    at.date_input(key="data_czynu").set_value(date(2022, 12, 1)).run()
    at.multiselect(key="kwalifikacje").set_value(
        ["Oszustwo (art. 286 § 1 k.k.) – zagrożenie do 8 lat"]
    ).run()
    assert at.date_input(key="wszczecie_k").value is None
    at.button(key="btn_sprawdz").click().run()

    assert not at.exception
    wynik = at.session_state["wynik_analizy"]
    assert wynik["wynik_cywilny"].wyniki[0].termin == date(2025, 12, 31)
    assert wynik["wyniki_karne"][0][1].wyniki[0].termin == date(2037, 12, 1)
    assert any("31.12.2025" in m.value for m in [*at.success, *at.error])
    assert any("01.12.2037" in m.value for m in [*at.success, *at.error])

    # Ocena karalności działa też bez cywilnej daty wymagalności.
    at.date_input(key="data_wymagalnosci").set_value(None).run()
    at.button(key="btn_sprawdz").click().run()
    assert not at.exception
    wynik = at.session_state["wynik_analizy"]
    assert wynik["wynik_cywilny"] is None
    assert wynik["wyniki_karne"][0][1].wyniki[0].termin == date(2037, 12, 1)


def test_zmiana_formularza_ukrywa_poprzednia_ocena_ai(app_klient):
    at = app_klient
    _ustaw_klienta(at, date(2024, 3, 3))
    at.button(key="btn_sprawdz").click().run()
    assert not at.exception

    # Zmiana pola po przeliczeniu unieważnia ocenę AI.
    at.date_input(key="data_wymagalnosci").set_value(date(2024, 4, 4)).run()
    assert not at.exception
    assert any(
        "Dane się zmieniły. Kliknij ponownie «Sprawdź sprawę»" in m.value for m in at.warning
    )
    assert not any(b.key == "btn_ai_weryfikuj" for b in at.button)


def test_weryfikacja_ai_cache_i_globalny_limit(app_klient, tmp_path, monkeypatch):
    import json as _json

    import ai_weryfikacja

    at = app_klient
    db_path = (tmp_path / "limit.db").as_posix()
    backup = SECRETS.read_text(encoding="utf-8") if SECRETS.exists() else ""
    SECRETS.write_text(
        f'HASLO_DO_APLIKACJI = "{HASLO_TESTOWE}"\n'
        'OPENROUTER_API_KEY = "sk-test"\n'
        f'AI_LIMIT_DB_PATH = "{db_path}"\n',
        encoding="utf-8",
    )

    odpowiedz_ai = {
        "ocena": "zgodny",
        "podsumowanie": "Termin 31.12.2028 wynika z daty wymagalności i reguły końca roku.",
        "watpliwosci": [],
        "braki_danych": [],
    }
    wywolania = []

    class _FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {
                "model": "test/model",
                "choices": [{"finish_reason": "stop", "message": {"content": _json.dumps(odpowiedz_ai)}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10, "cost": 0.0001},
            }

    def fake_post(*args, **kwargs):
        wywolania.append(kwargs["json"]["messages"][1]["content"])
        return _FakeResponse()

    monkeypatch.setattr(ai_weryfikacja.requests, "post", fake_post)
    try:
        _ustaw_klienta(at, date(2025, 12, 12))
        at.radio(key="typ_sprawy").set_value("Klient – karta kredytowa").run()
        at.text_area[0].set_value("testowy niepoprawny wpis").run()
        at.button(key="btn_sprawdz").click().run()
        at.button(key="btn_ai_weryfikuj").click().run()
        assert not at.exception
        assert len(wywolania) == 1
        tresc_zapytania = wywolania[0]
        dane = _json.loads(tresc_zapytania.split("\n", 1)[1])
        assert dane["dane_wejsciowe"]["liczba_wplat_uznan_dlugu"] == 0
        assert "testowy niepoprawny wpis" not in tresc_zapytania
        wynik = dane["wynik_algorytmu"]["obszary"][0]["wyniki"][0]
        assert wynik["termin"] == "2028-12-31"
        assert wynik["parametry_terminu"] == {
            "data_poczatkowa": "2025-12-12",
            "okres_lat": 3,
            "regula_konca_roku": True,
            "poczatek_po_dacie_oceny": False,
        }
        assert any("AI — nie wykryto rozbieżności w obliczeniu" in m.value for m in at.success)

        # Ponowne przeliczenie tych samych danych korzysta z cache — bez kolejnego wywołania.
        at.button(key="btn_sprawdz").click().run()
        assert not at.exception
        assert len(wywolania) == 1
        assert any("pamięci sesji" in m.value for m in at.caption)

        at.checkbox(key="etap_karny").set_value(True).run()
        at.date_input(key="data_czynu").set_value(date(2021, 12, 9)).run()
        at.multiselect(key="kwalifikacje").set_value(
            [
                "Oszustwo (art. 286 § 1 k.k.) – zagrożenie do 8 lat",
                "Wyłudzenie kredytu (art. 297 § 1 k.k.) – 3 mies.–5 lat",
            ]
        ).run()
        at.button(key="btn_sprawdz").click().run()

        # Sama ocena części karnej nie wystarcza do pokazania wspólnego werdyktu.
        odpowiedz_ai["sprawdzenia"] = [
            {"nr_wyniku": 2, "ocena": "zgodny", "uzasadnienie": "Termin karny: 09.12.2036."},
            {"nr_wyniku": 3, "ocena": "zgodny", "uzasadnienie": "Termin karny: 09.12.2031."},
        ]
        at.button(key="btn_ai_weryfikuj").click().run()
        assert not at.exception
        assert any("brak osobnej oceny wszystkich wyników" in m.value for m in at.error)
        assert not any("AI — nie wykryto rozbieżności w obliczeniu" in m.value for m in at.success)

        # Kolejna próba pokrywa oba wyniki, które są pokazane w kolejności z kalkulatora.
        odpowiedz_ai["sprawdzenia"].append(
            {"nr_wyniku": 1, "ocena": "zgodny", "uzasadnienie": "Termin cywilny: 31.12.2028."}
        )
        at.button(key="btn_ai_weryfikuj").click().run()
        assert not at.exception
        assert len(wywolania) == 3
        dane = _json.loads(wywolania[-1].split("\n", 1)[1])
        assert [
            wynik["nr_wyniku"]
            for obszar in dane["wynik_algorytmu"]["obszary"]
            for wynik in obszar["wyniki"]
        ] == [1, 2, 3]
        komentarze = [
            m.value for m in at.markdown if "Termin cywilny:" in m.value or "Termin karny:" in m.value
        ]
        assert len(komentarze) == 3
        assert "Roszczenie / tytuł wykonawczy" in komentarze[0]
        assert "Karalność: Oszustwo" in komentarze[1]
        assert "Karalność: Wyłudzenie kredytu" in komentarze[2]
    finally:
        SECRETS.write_text(backup or f'HASLO_DO_APLIKACJI = "{HASLO_TESTOWE}"\n', encoding="utf-8")


def test_sekcja_ai_niedostepna_bez_klucza(app_klient):
    at = app_klient
    at.radio(key="typ_sprawy").set_value("Klient – umowa pożyczki").run()
    for klucz in ("etap_cywilny", "etap_egzekucja", "etap_karny", "etap_zatarcie"):
        at.checkbox(key=klucz).set_value(False).run()
    at.date_input(key="data_wymagalnosci").set_value(date(2023, 1, 1)).run()
    at.button(key="btn_sprawdz").click().run()
    assert not at.exception
    assert any("Weryfikacja AI jest niedostępna" in m.value for m in at.info)