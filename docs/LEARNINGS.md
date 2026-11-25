# Opit

Jokaisen vaiheen keskeiset opit lyhyesti.

## Vaihe 0: Pohja

- **uv**: `pyproject.toml` kertoo, mitä riippuvuuksia halutaan, `uv.lock` lukitsee tarkat versiot
  ja `uv run` ajaa komennon projektin omassa virtuaaliympäristössä. Erillistä `pip install` -vaihetta ei tarvita.
- **Typer** tekee funktion tyyppivihjeistä komentorivioptiot: parametrista `dry_run: bool` tulee
  `--dry-run` ja docstringistä ohjeteksti.
- **Asetukset ja salaisuudet erikseen**: `settings.yaml` kertoo, mitä järjestelmä tekee, ja menee
  versionhallintaan. `.env` sisältää avaimet eikä mene sinne koskaan. Pydantic tarkistaa asetukset
  heti latauksessa, joten kirjoitusvirhe kaatuu selvään virheeseen eikä ohitu hiljaa.
- **SQLAlchemy 2**: `Mapped[str | None]` on sarake, joka saa olla tyhjä. Statukset tallennetaan
  tekstinä eikä tietokannan omana ENUM-tyyppinä, joten uusi status ei vaadi skeemamuutosta ja sama
  malli toimii myös PostgreSQL:ssä.
- **SQLite-sudenkuopat**: vierasavaimet ovat oletuksena pois päältä, ja aikavyöhyke katoaa
  tallennuksessa. Molemmat korjataan koodissa (PRAGMA ja oma `UTCDateTime`-tyyppi), ja testit
  varmistavat sen.
- **YAML-ansa**: listan rivi `- SQL: jotain` on YAML:lle avain ja arvo eikä tekstiä. Kaksoispisteen
  sisältävä teksti laitetaan lainausmerkkeihin.
- **pytest**: `tmp_path` antaa jokaiselle testille oman väliaikaisen kansion ja `monkeypatch`
  omat ympäristömuuttujat, joten testit eivät koske oikeaan tietokantaan eivätkä avaimiin.

## Vaihe 1: Etsijä (YTJ)

- **Tutki rajapinta ennen koodia ja tarkista sen suodatus itse.** Dokumentaatio ei kertonut, että
  toimialahaku on osamerkkijonohaku ("62" löytää myös 46462) eikä sitä, että liian suuri sivunumero
  palauttaa ensimmäisen sivun. Kumpikin olisi aiheuttanut hiljaisen virheen: väärät toimialat ja
  loputon silmukka.
- **httpx ja MockTransport**: testeissä verkko korvataan funktiolla, joka palauttaa valmiin
  vastauksen. Testit ovat nopeita ja toistettavia, ja `no_network`-fixture kaataa jokaisen
  testin, joka yrittää oikeaan verkkoon.
- **Generaattorit (`yield`)**: seuraava sivu haetaan vasta, kun sitä tarvitaan. Siksi toimialojen
  vuorottelu (round-robin) on muutama rivi koodia eikä tee turhia pyyntöjä.
- **Riippuvuuksien injektointi**: CLI luo YTJ-asiakkaan erillisellä funktiolla, jonka testi korvaa
  vale-API:lla. Koodi ei tiedä, puhuuko se oikealle vai valepalvelimelle.
- **Osittainen onnistuminen**: jos rajapinta kaatuu kesken, jo löydetyt yritykset tallennetaan ja
  virhe raportoidaan (exit code 1). Hidas ajo ei mene hukkaan.
- **YAML-ansa 2**: lainaamaton `62` on YAML:lle numero. Pydantic hylkää sen, koska koodien pitää
  olla tekstiä (muuten "01" menettäisi nollansa).
