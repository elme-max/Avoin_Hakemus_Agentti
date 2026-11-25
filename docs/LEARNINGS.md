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
