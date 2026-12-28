import streamlit as st
from datetime import date
from obliczenia import (
    LATA_UMOWNE,
    PODSTAWA_UMOWNA,
    TypOdpowiedzialnosci,
    WynikAnalizyCywilnej,
    WynikAnalizyKarne,
    WynikAnalizyZatarcia,
    analiza_cywilna,
    analiza_deliktowa,
    analiza_karna,
    analiza_wykonania_kary,
    analiza_zatarcia,
)
from walidacja import waliduj_dane
from ai_limity import LIMIT_PROB_NA_DOBE, LicznikNiedostepny, LicznikProbAI
from ai_weryfikacja import (
    DEFAULT_MODEL,
    BladWeryfikacjiAI,
    hash_payload,
    przeprowadz_weryfikacje,
    sprawdz_limit_wejscia,
    serializuj_analize,
    zbuduj_payload_ai,
)

# Ustawienia strony
st.set_page_config(page_title="Analiza prawna i windykacyjna", layout="wide")


# ─────────────────────────────────────────────
# BEZPIECZEŃSTWO: CORS, XSRF, HEADERS
# ─────────────────────────────────────────────
def configure_security_headers():
    """Dokleja meta tagi bezpieczeństwa (best-effort).

    Streamlit nie pozwala na ustawianie nagłówków HTTP z poziomu aplikacji —
    meta tagi nie zastępują X-Frame-Options/CSP z reverse proxy.
    W szczególności X-Frame-Options w <meta> jest ignorowane przez przeglądarki.
    """
    st.markdown("""
    <meta http-equiv="Content-Security-Policy" content="default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';">
    <meta http-equiv="X-Content-Type-Options" content="nosniff">
    <meta http-equiv="X-Frame-Options" content="DENY">
    <meta http-equiv="Referrer-Policy" content="strict-origin-when-cross-origin">
    """, unsafe_allow_html=True)


configure_security_headers()


# ─────────────────────────────────────────────
# 0. SYSTEM LOGOWANIA (OCHRONA HASŁEM)
# ─────────────────────────────────────────────
def check_password() -> bool:
    """Zwraca True, jeśli hasło jest poprawne. Obsługuje brak sekretu."""
    def password_entered():
        expected = st.secrets.get("HASLO_DO_APLIKACJI")
        if expected is None:
            st.session_state["password_correct"] = False
            st.session_state["_password_error"] = "❌ Brak skonfigurowanego hasła w secrets (HASLO_DO_APLIKACJI). Skontaktuj się z administratorem."
            return
        if st.session_state["password"] == expected:
            st.session_state["password_correct"] = True
            del st.session_state["password"]
        else:
            st.session_state["password_correct"] = False

    if "password_correct" not in st.session_state:
        st.text_input("🔒 Wprowadź hasło dostępu do kalkulatora:", type="password", on_change=password_entered, key="password")
        return False
    elif not st.session_state["password_correct"]:
        st.text_input("🔒 Wprowadź hasło dostępu do kalkulatora:", type="password", on_change=password_entered, key="password")
        error_msg = st.session_state.get("_password_error", "❌ Błędne hasło. Spróbuj ponownie.")
        st.error(error_msg)
        return False
    else:
        return True


if not check_password():
    st.stop()


# ─────────────────────────────────────────────
# WŁAŚCIWA APLIKACJA
# ─────────────────────────────────────────────
st.title("⚖️ Czy sprawa jest przedawniona?")

st.warning(
    "⚠️ **Zastrzeżenie:** narzędzie pomocnicze i informacyjne — wynik nie stanowi wiążącej "
    "porady prawnej. Podstawy: art. 118, 123, 124, 125, 442¹ k.c.; art. 291 k.p.; "
    "art. 101, 102, 107 k.k."
)

MIN_DATE = date(2000, 1, 1)
MAX_DATE = date.today()

OPCJE_KK = {
    "Oszustwo (art. 286 § 1 k.k.) – zagrożenie do 8 lat": 15,
    "Wyłudzenie kredytu (art. 297 § 1 k.k.) – 3 mies.–5 lat": 10,
    "Fałszerstwo dokumentu (art. 270 § 1 k.k.) – 3 mies.–5 lat": 10,
    "Poświadczenie nieprawdy (art. 271 § 1 k.k.) – 3 mies.–5 lat": 10,
    "Poświadczenie nieprawdy dla korzyści (art. 271 § 3 k.k.) – do 8 lat": 15,
    "Przywłaszczenie (art. 284 § 1 k.k.) – do 3 lat": 5,
    "Przywłaszczenie powierzonego mienia (art. 284 § 2 k.k.) – 3 mies.–5 lat": 10,
    "Kradzież (art. 278 § 1 k.k.) – 3 mies.–5 lat": 10,
    "Kradzież z włamaniem (art. 279 § 1 k.k.) – 1–10 lat": 15,
    "Oszustwo komputerowe / BLIK (art. 287 § 1 k.k.) – 3 mies.–5 lat": 10,
    "Zbrodnia (art. 101 § 1 pkt 2 k.k.)": 20,
}

OPCJE_ZATARCIA = {
    "Grzywna": {"auto": 1, "auto_podstawa": "Art. 107 § 4a k.k.", "wyjatek": None, "wyjatek_podstawa": None},
    "Kara ograniczenia wolności": {"auto": 3, "auto_podstawa": "Art. 107 § 4 k.k.", "wyjatek": None, "wyjatek_podstawa": None},
    "Pozbawienie wolności do 3 lat": {"auto": 10, "auto_podstawa": "Art. 107 § 1 k.k.", "wyjatek": 5, "wyjatek_podstawa": "Art. 107 § 2 k.k."},
    "Pozbawienie wolności powyżej 3 lat": {"auto": 10, "auto_podstawa": "Art. 107 § 1 k.k.", "wyjatek": None, "wyjatek_podstawa": None},
    "Dożywotnie pozbawienie wolności": {"auto": 10, "auto_podstawa": "Art. 107 § 3 k.k.", "wyjatek": None, "wyjatek_podstawa": None},
}


OPCJE_WYKONANIA = {
    "Pozbawienie wolności powyżej 5 lat albo kara surowsza (25 lat, dożywocie)": 30,
    "Pozbawienie wolności do 5 lat": 15,
    "Inna kara (grzywna, ograniczenie wolności)": 10,
}


# ─────────────────────────────────────────────
# KROK 1 — TYP SPRAWY
# ─────────────────────────────────────────────
st.subheader("1. Co to za sprawa?")
typ_sprawy = st.radio(
        "Typ sprawy",
        [
            "Klient – umowa pożyczki",
            "Klient – karta kredytowa",
            "Deficyt – pracownik",
            "Deficyt – osoba trzecia",
        ],
        label_visibility="collapsed",
        key="typ_sprawy",
    )

jest_klient = typ_sprawy.startswith("Klient")
jest_pracownik = "pracownik" in typ_sprawy
podstawa_umowna = (
    PODSTAWA_UMOWNA if "pożyczki" in typ_sprawy
    else "Art. 118 k.c. w zw. z umową karty kredytowej"
)

# ─────────────────────────────────────────────
# KROK 2 — CO SIĘ JUŻ STAŁO
# ─────────────────────────────────────────────
st.subheader("2. Co już się stało? (można zaznaczyć kilka)")
ck1, ck2 = st.columns(2)
with ck1:
    etap_brak = st.checkbox("Roszczenie / zdarzenie bez postępowania", value=True, key="etap_brak")
    etap_cywilny = st.checkbox("Jest wyrok / nakaz cywilny (tytuł wykonawczy)", key="etap_cywilny")
    etap_egzekucja = st.checkbox("Egzekucja komornicza", key="etap_egzekucja")
with ck2:
    etap_zatarcie = st.checkbox("Zatarcie skazania (KRK)", key="etap_zatarcie")

etap_karny = st.checkbox(
    "Sprawdź karalność podejrzewanego czynu",
    key="etap_karny",
    help="Możesz sprawdzić orientacyjny termin także przed złożeniem zawiadomienia.",
)

st.divider()

# ─────────────────────────────────────────────
# POLA ZALEŻNE OD WYBORÓW
# ─────────────────────────────────────────────
data_zawarcia_umowy = None
data_wymagalnosci = None
data_zdarzenia = None
data_dowiedzenia = None
czy_przestepstwo = False
czy_umyslne = False
wpłaty: list[date] = []
data_wyroku_cywilnego = None
data_klauzuli = None
data_wszcz_egzekucji = None
data_umor_egzekucji = None
data_czynu = None
kwalifikacje: list[str] = []
wszczecie_k = None
umorzenie_k = None
wyrok_k = None
data_wykonania_kary = None
wybor_zatarcia = None
wybor_wykonania = None

if jest_klient:
    st.subheader("Roszczenie z umowy")
    data_zawarcia_umowy = st.date_input("Data zawarcia umowy", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_zawarcia_umowy")
    data_wymagalnosci = st.date_input("Data wymagalności (pierwsza zaległa rata)", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_wymagalnosci")
else:
    st.subheader("Szkoda (deficyt)")
    data_zdarzenia = st.date_input("Data zdarzenia (wyrządzenia szkody)", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_zdarzenia")
    data_dowiedzenia = st.date_input("Data dowiedzenia się o szkodzie i osobie", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_dowiedzenia")
    czy_przestepstwo = st.checkbox("Czy szkoda wynika z przestępstwa (zbrodni lub występku)?", key="czy_przestepstwo")
    if jest_pracownik:
        czy_umyslne = st.checkbox("Czy szkoda wyrządzona umyślnie?", key="czy_umyslne")

wpłaty_input = st.text_area(
    "Wpłaty / uznania długu (daty RRRR-MM-DD, po jednej w linii)",
    value="", height=80,
    help="Każda wpłata może stanowić uznanie długu (art. 123 § 1 pkt 2 k.c.).",
)
bledne_wplaty = []
for linia in wpłaty_input.strip().split("\n"):
    linia = linia.strip()
    if linia:
        try:
            d = date.fromisoformat(linia)
        except ValueError:
            bledne_wplaty.append(f"{linia} (zły format)")
            continue
        if d > MAX_DATE:
            bledne_wplaty.append(f"{linia} (data z przyszłości)")
            continue
        wpłaty.append(d)
if bledne_wplaty:
    st.warning("Pominięto wpłaty (oczekiwano RRRR-MM-DD, bez dat z przyszłości): " + ", ".join(bledne_wplaty))

if etap_cywilny:
    data_wyroku_cywilnego = st.date_input(
        "Data prawomocnego wyroku / nakazu cywilnego", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_wyroku_cywilnego",
        help="Roszczenie stwierdzone orzeczeniem przedawnia się z upływem 6 lat (10 lat, gdy orzeczenie przed 09.07.2018) – art. 125 § 1 k.c.",
    )
    data_klauzuli = st.date_input(
        "Data klauzuli wykonalności (start terminu, art. 125 § 1 k.c.)", value=None, min_value=MIN_DATE, max_value=MAX_DATE,
        help="Jeśli brak – termin liczony od daty orzeczenia.",
        key="data_klauzuli"
    )

if etap_egzekucja:
    data_wszcz_egzekucji = st.date_input("Data wszczęcia egzekucji", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_wszcz_egzekucji")
    data_umor_egzekucji = st.date_input("Data umorzenia egzekucji (jeśli było)", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_umor_egzekucji")

if etap_karny:
    st.subheader("Dane do oceny karalności")
    if jest_klient:
        st.caption("Sam brak spłaty nie przesądza o oszustwie. Wybierz kwalifikację, którą chcesz sprawdzić.")
    data_czynu = st.date_input(
        "Data podejrzewanego czynu", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_czynu",
        help="Podaj datę zdarzenia, które chcesz ocenić. Data wymagalności nie jest używana w tym obliczeniu.",
    )
    kwalifikacje = st.multiselect(
        "Przyjmij kwalifikację do obliczenia (można wybrać kilka)",
        list(OPCJE_KK.keys()),
        key="kwalifikacje"
    )
    wszczecie_k = st.date_input(
        "Data wszczęcia postępowania karnego (jeśli je wszczęto)",
        value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="wszczecie_k",
        help="Wpisz datę formalnego wszczęcia postępowania, jeśli ją znasz.",
    )
    umorzenie_k = st.date_input("Data umorzenia postępowania karnego", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="umorzenie_k")

if etap_zatarcie or etap_karny:
    wyrok_k = st.date_input("Data wyroku karnego skazującego", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="wyrok_k")

if wyrok_k is not None:
    wybor_wykonania = st.selectbox(
        "Rodzaj kary (dla przedawnienia wykonania kary, art. 103 k.k.)",
        list(OPCJE_WYKONANIA.keys()),
        key="wybor_wykonania",
    )

if etap_zatarcie:
    data_wykonania_kary = st.date_input("Data wykonania / darowania kary", value=None, min_value=MIN_DATE, max_value=MAX_DATE, key="data_wykonania_kary")
    wybor_zatarcia = st.selectbox(
        "Orzeczona kara (dla zatarcia, art. 107 k.k.)",
        list(OPCJE_ZATARCIA.keys()),
        disabled=(wyrok_k is None),
        key="wybor_zatarcia",
    )

st.divider()


# ─────────────────────────────────────────────
# WYNIK — KARTA DECYZYJNA
# ─────────────────────────────────────────────
def _karta_cywilna(wynik: WynikAnalizyCywilnej) -> None:
    for w in wynik.wyniki:
        if w.status == "W_TOKU":
            st.info(f"⏸️ **{w.nazwa}**: egzekucja w toku — przedawnienie nie biegnie do jej zakończenia.")
        elif w.status == "OK":
            st.success(f"✅ **{w.nazwa}**: termin przedawnienia według podanych danych: **{w.termin.strftime('%d.%m.%Y')}** (termin jeszcze nie upłynął).")
        elif w.status == "PRZEDAWNIONE":
            st.error(f"❌ **{w.nazwa}**: termin przedawnienia według podanych danych upłynął **{w.termin.strftime('%d.%m.%Y')}**.")
        st.caption(f"📜 {w.podstawa_prawna}")
        if w.zalozenia:
            with st.expander("🔍 Założenia i przebieg obliczeń"):
                for z in w.zalozenia:
                    st.write(f"• {z}")
        for o in w.ostrzezenia:
            st.caption(f"ℹ️ {o}")


def _karta_karna(wynik: WynikAnalizyKarne) -> None:
    for w in wynik.wyniki:
        if w.status == "BRAK_DANYCH":
            st.warning(f"❓ **{w.nazwa}**: dane niewystarczające.")
        elif w.status == "TRWA":
            st.success(f"✅ **{w.nazwa}**: dla wybranej kwalifikacji termin jeszcze nie upłynął (**{w.termin.strftime('%d.%m.%Y')}**).")
        else:
            st.error(f"❌ **{w.nazwa}**: karalność wygasła **{w.termin.strftime('%d.%m.%Y')}**.")
        st.caption(f"📜 {w.podstawa_prawna}")
        if w.zalozenia:
            with st.expander("🔍 Założenia i przebieg obliczeń"):
                for z in w.zalozenia:
                    st.write(f"• {z}")
        for o in w.ostrzezenia:
            st.caption(f"ℹ️ {o}")


def _karta_wykonania(wynik: WynikAnalizyKarne) -> None:
    for w in wynik.wyniki:
        if w.status == "TRWA":
            st.success(f"✅ **{w.nazwa}**: karę można jeszcze wykonać do **{w.termin.strftime('%d.%m.%Y')}**.")
        elif w.status == "WYGASŁE":
            st.error(f"❌ **{w.nazwa}**: kara przedawniona {w.termin.strftime('%d.%m.%Y')} — nie można już wykonać.")
        st.caption(f"📜 {w.podstawa_prawna}")
        for o in w.ostrzezenia:
            st.caption(f"ℹ️ {o}")


def _karta_zatarcia(wynik: WynikAnalizyZatarcia) -> None:
    for w in wynik.wyniki:
        if w.status == "BRAK_DANYCH":
            st.warning(f"❓ **{w.nazwa}**: dane niewystarczające.")
        elif w.status in ("W_KRK", "MOZLIWE_WCZEŚNIEJ"):
            st.info(f"🗂️ **{w.nazwa}**: {w.termin.strftime('%d.%m.%Y')}.")
        elif w.status == "ZATARTE":
            st.success(f"✅ **{w.nazwa}**: zatarte.")
        st.caption(f"📜 {w.podstawa_prawna}")
        for o in w.ostrzezenia:
            st.caption(f"ℹ️ {o}")


def _iso(d: date | None) -> str | None:
    return d.isoformat() if isinstance(d, date) else None


def _pokaz_ai_wynik(rezultat: dict) -> None:
    wynik = rezultat.get("wynik", {})
    ocena = wynik.get("ocena")
    podsumowanie = wynik.get("podsumowanie", "")
    if ocena == "zgodny":
        st.success(f"✅ **AI — nie wykryto rozbieżności w obliczeniu:** {podsumowanie}")
    elif ocena == "rozbieznosc":
        st.error(f"❌ **AI — rozbieżność:** {podsumowanie}")
    elif ocena == "brak_danych":
        st.info(f"❓ **AI — brak danych:** {podsumowanie}")
    elif ocena == "do_weryfikacji":
        st.warning(f"⚠️ **AI — do weryfikacji:** {podsumowanie}")
    else:
        st.warning(f"⚠️ **AI — niezweryfikowana ocena:** {podsumowanie}")

    if wynik.get("sprawdzenia"):
        st.markdown("**Sprawdzenie poszczególnych wyników:**")
        for sprawdzenie in wynik["sprawdzenia"]:
            st.markdown(f"- **{sprawdzenie['obszar']}** — {sprawdzenie['uzasadnienie']}")

    if wynik.get("watpliwosci"):
        st.markdown("**Wątpliwości (z podstawą prawną):**")
        for pozycja in wynik["watpliwosci"]:
            artykul = pozycja.get("artykul", "")
            problem = pozycja.get("problem", "")
            if artykul and problem:
                st.markdown(f"- **{artykul}** — {problem}")
            elif artykul:
                st.markdown(f"- **{artykul}**")
            else:
                st.markdown(f"- {problem}")
    if wynik.get("braki_danych"):
        st.markdown("**Braki danych / ryzyka:**")
        for pozycja in wynik["braki_danych"]:
            st.markdown(f"- {pozycja}")

    usage = rezultat.get("usage") or {}
    szczegoly = f"Model: `{rezultat.get('model', '-')}`"
    if usage.get("total_tokens"):
        szczegoly += f" • tokeny: {usage['total_tokens']}"
    if usage.get("cost") is not None:
        try:
            szczegoly += f" • koszt: {float(usage['cost']):.6f} USD"
        except (TypeError, ValueError):
            pass
    if rezultat.get("pozostalo_prob") is not None:
        szczegoly += f" • pozostałe próby dziś: {rezultat['pozostalo_prob']}"
    st.caption(
        f"{szczegoly} • AI może się mylić — wynik ma charakter pomocniczy i nie stanowi porady prawnej."
    )


def _sekcja_ai(dane_wyniku: dict, sekcje: list[dict], snapshot_biezacy: dict) -> None:
    st.divider()
    with st.container(border=True):
        st.markdown("#### 🤖 Weryfikacja AI")
        st.caption(
            "Opcjonalna kontrola jakości wyniku algorytmu przez model AI (OpenRouter). "
            "Uruchamiana na żądanie; nie zmienia wyniku kalkulatora."
        )

        # Ocena AI jest powiązana ze snapshotem formularza z momentu „Sprawdź sprawę”.
        zapisany_snapshot = dane_wyniku.get("snapshot_formularza")
        if zapisany_snapshot is not None and hash_payload(zapisany_snapshot) != hash_payload(snapshot_biezacy):
            st.warning("Dane się zmieniły. Kliknij ponownie «Sprawdź sprawę»")
            return

        api_key = st.secrets.get("OPENROUTER_API_KEY")
        if not api_key:
            st.info(
                "Weryfikacja AI jest niedostępna — brak skonfigurowanego klucza "
                "`OPENROUTER_API_KEY` w sekretach."
            )
            return

        model = st.secrets.get("OPENROUTER_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL
        payload = zbuduj_payload_ai(
            dane_wyniku["dane_wejsciowe"], sekcje, dane_wyniku["data_oceny"]
        )
        klucz = f"{model}:{hash_payload(payload)}"
        cache_ai = st.session_state.setdefault("ai_cache", {})

        sciezka_licznika = st.secrets.get("AI_LIMIT_DB_PATH", "ai_limit.db") or "ai_limit.db"
        licznik = LicznikProbAI(sciezka_licznika)
        try:
            pozostalo = licznik.pozostale_prob()
        except LicznikNiedostepny:
            pozostalo = None

        if klucz in cache_ai:
            _pokaz_ai_wynik(cache_ai[klucz])
            if pozostalo is None:
                st.caption("Licznik prób AI jest niedostępny — nowe weryfikacje są wstrzymane.")
            else:
                st.caption(
                    f"Wynik z pamięci sesji (bez kosztu) • pozostałe próby dziś: {pozostalo}/{LIMIT_PROB_NA_DOBE}"
                )
            return

        if pozostalo is None:
            st.error(
                "Licznik prób AI jest niedostępny — weryfikacje AI są wstrzymane. "
                "Sprawdź ścieżkę trwałego zapisu (`AI_LIMIT_DB_PATH`)."
            )
            return

        st.caption(
            f"Model: `{model}` • pozostałe próby dziś: {pozostalo}/{LIMIT_PROB_NA_DOBE} "
            "(limit globalny, Europe/Warsaw)."
        )

        try:
            sprawdz_limit_wejscia(payload)
        except BladWeryfikacjiAI as exc:
            st.warning(str(exc))
            return

        if pozostalo <= 0:
            st.warning("Wykorzystano dzienny limit prób weryfikacji AI.")
            return

        if st.button("Zweryfikuj wynik przez AI", key="btn_ai_weryfikuj"):
            with st.spinner("AI weryfikuje wynik…"):
                try:
                    rezultat = przeprowadz_weryfikacje(payload, api_key, model, licznik)
                except LicznikNiedostepny:
                    st.error(
                        "Licznik prób AI jest niedostępny — weryfikacje AI są wstrzymane. "
                        "Sprawdź ścieżkę trwałego zapisu (`AI_LIMIT_DB_PATH`)."
                    )
                except BladWeryfikacjiAI as exc:
                    st.error(f"Nie udało się zweryfikować przez AI: {exc}")
                else:
                    cache_ai[klucz] = rezultat
                    _pokaz_ai_wynik(rezultat)


def _wyswietl_wynik(dane_wyniku: dict, snapshot_biezacy: dict) -> None:
    wynik_cywilny = dane_wyniku["wynik_cywilny"]
    wyniki_karne = dane_wyniku["wyniki_karne"]
    wynik_wykonania = dane_wyniku["wynik_wykonania"]
    wynik_zatarcia = dane_wyniku["wynik_zatarcia"]

    st.subheader("Wynik analizy")
    sekcje_ai: list[dict] = []

    # --- Cywilnie: roszczenie / tytuł wykonawczy ---
    if wynik_cywilny and wynik_cywilny.wyniki:
        st.markdown("#### Roszczenie / tytuł wykonawczy")
        _karta_cywilna(wynik_cywilny)
        sekcje_ai.append(serializuj_analize("Roszczenie / tytuł wykonawczy", wynik_cywilny))
    elif wynik_cywilny:
        for o in wynik_cywilny.ostrzezenia:
            st.info(o)
        if not (dane_wyniku["etap_cywilny"] or dane_wyniku["etap_egzekucja"]):
            st.info("ℹ️ Brak danych do analizy cywilnej — uzupełnij datę wymagalności (klient) lub datę zdarzenia i dowiedzenia (deficyt).")
    else:
        if not (
            dane_wyniku["etap_cywilny"]
            or dane_wyniku["etap_egzekucja"]
            or dane_wyniku["etap_karny"]
            or dane_wyniku["etap_zatarcie"]
        ):
            st.info("ℹ️ Nie wybrano żadnego etapu do analizy. Zaznacz co już się stało, aby uzyskać wynik.")

    # --- Karne: karalność (per czyn) ---
    dane_wejsciowe = dane_wyniku["dane_wejsciowe"]
    if wyniki_karne:
        st.markdown("#### Karalność podejrzewanego czynu")
        st.caption("Terminy orientacyjne dla wybranych kwalifikacji. Kalkulator nie stwierdza popełnienia przestępstwa.")
        terminy = []
        for kwal, wk in wyniki_karne:
            st.markdown(f"**{kwal}**")
            _karta_karna(wk)
            sekcje_ai.append(serializuj_analize(f"Karalność: {kwal}", wk))
            if wk.wyniki:
                terminy.append(wk.wyniki[0].termin)
        if len(terminy) > 1:
            st.info(f"➡️ Najdłuższy termin karalności: **{max(terminy).strftime('%d.%m.%Y')}**.")

    elif dane_wyniku["etap_karny"]:
        st.markdown("#### Karalność podejrzewanego czynu")
        braki = []
        if not dane_wejsciowe.get("data_czynu"):
            braki.append("podaj datę podejrzewanego czynu")
        if not dane_wejsciowe.get("kwalifikacje"):
            braki.append("wybierz kwalifikację do obliczenia")
        if braki:
            st.info("Nie obliczono terminu karalności: " + " i ".join(braki) + ".")
    elif wynik_cywilny and wynik_cywilny.wyniki:
        st.markdown("#### Karalność podejrzewanego czynu")
        st.info(
            "Nie oceniano karalności. Jeśli podejrzewasz przestępstwo, zaznacz "
            "„Sprawdź karalność podejrzewanego czynu” i podaj dane do tej analizy."
        )

    # --- Wykonanie kary (tytuł wykonawczy karny) ---
    if wynik_wykonania is not None:
        st.markdown("#### Wykonanie kary (tytuł wykonawczy karny)")
        _karta_wykonania(wynik_wykonania)
        if wynik_wykonania.wyniki:
            sekcje_ai.append(
                serializuj_analize("Wykonanie kary (tytuł wykonawczy karny)", wynik_wykonania)
            )

    # --- Zatarcie ---
    if wynik_zatarcia is not None:
        st.markdown("#### Zatarcie skazania")
        _karta_zatarcia(wynik_zatarcia)
        if wynik_zatarcia.wyniki:
            sekcje_ai.append(serializuj_analize("Zatarcie skazania", wynik_zatarcia))

    # Podsumowanie ogólne
    if not sekcje_ai:
        st.warning("⚠️ Brak wyników do wyświetlenia — uzupełnij wymagane dane w sekcji powyżej.")
    else:
        _sekcja_ai(dane_wyniku, sekcje_ai, snapshot_biezacy)


# Snapshot bieżącego formularza — porównywany ze snapshotem zapisanym przy
# przeliczeniu, aby ukryć nieaktualną ocenę AI po zmianie pól.
snapshot_biezacy = {
    "typ_sprawy": typ_sprawy,
    "etapy": {
        "brak_postepowania": etap_brak,
        "wyrok_lub_nakaz_cywilny": etap_cywilny,
        "egzekucja_komornicza": etap_egzekucja,
        "sprawdzenie_karalnosci": etap_karny,
        "zatarcie_skazania": etap_zatarcie,
    },
    "data_zawarcia_umowy": _iso(data_zawarcia_umowy),
    "data_wymagalnosci": _iso(data_wymagalnosci),
    "data_zdarzenia": _iso(data_zdarzenia),
    "data_dowiedzenia": _iso(data_dowiedzenia),
    "czy_przestepstwo": czy_przestepstwo if not jest_klient else None,
    "czy_umyslne": czy_umyslne if jest_pracownik else None,
    "wplaty_uznania_dlugu": [d.isoformat() for d in wpłaty],
    "wplaty_surowy_tekst": wpłaty_input,
    "data_wyroku_cywilnego": _iso(data_wyroku_cywilnego),
    "data_klauzuli_wykonalnosci": _iso(data_klauzuli),
    "data_wszczecia_egzekucji": _iso(data_wszcz_egzekucji),
    "data_umorzenia_egzekucji": _iso(data_umor_egzekucji),
    "data_czynu": _iso(data_czynu),
    "kwalifikacje": list(kwalifikacje),
    "data_wszczecia_postepowania_karnego": _iso(wszczecie_k),
    "data_umorzenia_postepowania_karnego": _iso(umorzenie_k),
    "data_wyroku_karnego": _iso(wyrok_k),
    "rodzaj_kary_wykonanie": wybor_wykonania,
    "data_wykonania_kary": _iso(data_wykonania_kary),
    "kara_dla_zatarcia": wybor_zatarcia,
}


if st.button("Sprawdź sprawę", type="primary", key="btn_sprawdz"):
    czy_delikt = not jest_klient
    bledy, ostrzezenia = waliduj_dane(
        data_zawarcia_umowy, data_wymagalnosci, data_zdarzenia, data_dowiedzenia, wpłaty,
        data_wyroku_cywilnego, data_wszcz_egzekucji, data_umor_egzekucji,
        data_czynu, wszczecie_k, umorzenie_k, wyrok_k, data_wykonania_kary,
        czy_delikt,
    )
    if bledy:
        st.session_state.pop("wynik_analizy", None)
        st.error("❌ **Nie można sprawdzić:** " + "; ".join(bledy))
        st.stop()
    for ost in ostrzezenia:
        st.warning(ost)

    data_oceny = date.today()

    # --- Cywilnie: roszczenie / tytuł wykonawczy ---
    wynik_cywilny: WynikAnalizyCywilnej | None = None
    if jest_klient:
        if data_wymagalnosci is not None:
            wynik_cywilny = analiza_cywilna(
                data_zawarcia_umowy, data_wymagalnosci, wpłaty,
                data_wyroku_cywilnego, data_wszcz_egzekucji, data_umor_egzekucji,
                LATA_UMOWNE, podstawa_umowna, data_oceny, data_klauzuli,
            )
    else:
        if data_zdarzenia is not None:
            wynik_cywilny = analiza_deliktowa(
                data_zdarzenia, data_dowiedzenia, czy_przestepstwo, czy_umyslne,
                TypOdpowiedzialnosci.PRACOWNICZA if jest_pracownik else TypOdpowiedzialnosci.DELIKTOWA,
                wpłaty, data_wyroku_cywilnego, data_wszcz_egzekucji, data_umor_egzekucji,
                data_oceny, data_klauzuli=data_klauzuli,
            )

    # --- Karne: karalność (per czyn) ---
    wyniki_karne: list[tuple[str, WynikAnalizyKarne]] = []
    if etap_karny and data_czynu is not None and kwalifikacje:
        for kwal in kwalifikacje:
            wyniki_karne.append(
                (kwal, analiza_karna(data_czynu, OPCJE_KK[kwal], wszczecie_k, umorzenie_k, data_oceny))
            )

    # --- Wykonanie kary (tytuł wykonawczy karny) ---
    wynik_wykonania = None
    if wyrok_k is not None and wybor_wykonania is not None:
        wynik_wykonania = analiza_wykonania_kary(
            wyrok_k, OPCJE_WYKONANIA[wybor_wykonania], data_oceny, wybor_wykonania,
        )

    # --- Zatarcie ---
    wynik_zatarcia = None
    if etap_zatarcie and wyrok_k is not None and wybor_zatarcia is not None:
        opcja_zat = OPCJE_ZATARCIA[wybor_zatarcia]
        wynik_zatarcia = analiza_zatarcia(
            wyrok_k, data_wykonania_kary,
            opcja_zat["auto"], data_oceny,
            opcja_zat["wyjatek"], wybor_zatarcia,
            opcja_zat["auto_podstawa"], opcja_zat["wyjatek_podstawa"],
        )

    dane_wejsciowe = {
        klucz: wartosc for klucz, wartosc in snapshot_biezacy.items() if klucz != "wplaty_surowy_tekst"
    }
    dane_wejsciowe["liczba_wplat_uznan_dlugu"] = len(wpłaty)
    dane_wejsciowe["ostrzezenia_walidacji"] = ostrzezenia

    st.session_state["wynik_analizy"] = {
        "data_oceny": data_oceny,
        "etap_cywilny": etap_cywilny,
        "etap_egzekucja": etap_egzekucja,
        "etap_karny": etap_karny,
        "etap_zatarcie": etap_zatarcie,
        "wynik_cywilny": wynik_cywilny,
        "wyniki_karne": wyniki_karne,
        "wynik_wykonania": wynik_wykonania,
        "wynik_zatarcia": wynik_zatarcia,
        "dane_wejsciowe": dane_wejsciowe,
        "snapshot_formularza": snapshot_biezacy,
    }

dane_wyniku = st.session_state.get("wynik_analizy")
if dane_wyniku:
    _wyswietl_wynik(dane_wyniku, snapshot_biezacy)
