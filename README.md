# Hakemusagentti

Oppimisprojekti: Python-pohjainen multiagenttijärjestelmä, joka etsii Helsingin yrityksiä YTJ:n
avoimesta datasta, selvittää ensin yrityksen virallisen hakukanavan ja valmistelee räätälöidyn
avoimen hakemuksen Google Docsiin. Sinä hyväksyt ja lähetät. **Järjestelmä ei koskaan lähetä
sähköpostia itse**, se luo vain luonnoksia.

## Eteneminen

| Vaihe | Sisältö | Tila |
|---|---|---|
| 0 | Pohja: uv, CLI, asetukset, tietokanta, testit | valmis |
| 1 | Etsijä (YTJ) | valmis |
| 2 | Hakukanavan selvittäjä | valmis |
| 3 | Tutkija | |
| 4 | Haastattelija ja kirjoittaja (Google Docs) | |
| 5 | Hyväksyntä (Sheets ja `review`) | |
| 6 | Lähettäjä: Outlook-luonnos tai lomakepaketti | |
| 7 | Vahti: vastausten seuranta | |
| 8 | Analytiikka ja oppiminen | |
| 9 | Ajastus ja viimeistely | |

## Asennus

1. Asenna [uv](https://docs.astral.sh/uv/getting-started/installation/).
2. Kloonaa repo ja asenna riippuvuudet. uv hakee tarvittaessa myös Python 3.12:n.
   ```bash
   uv sync
   ```
3. Kopioi salaisuuksien pohja `.env`-tiedostoksi ja täytä se. Anthropicin API-avainta tarvitaan
   vaiheesta 2 (`find-channel`) alkaen.
   ```bash
   cp .env.example .env
   ```
   Windowsin PowerShellissä: `Copy-Item .env.example .env`
4. Luo tietokanta:
   ```bash
   uv run hakemusagentti init-db
   ```

## Komennot

Komennot ajetaan muodossa `uv run hakemusagentti <komento>`, ja `--help` näyttää ohjeen.
Jokainen komento, joka kirjoittaa johonkin, hyväksyy option `--dry-run`: se näyttää, mitä
tehtäisiin, mutta ei kirjoita mihinkään.

| Komento | Mitä tekee |
|---|---|
| `init-db` | Luo tietokantataulut. Turvallinen ajaa uudelleen, olemassa oleva data säilyy. `--dry-run` näyttää SQL:n, jonka se ajaisi. |
| `find --limit 50` | Hakee YTJ:stä uusia aktiivisia yrityksiä asetusten suodattimilla ja tallentaa ne ilman duplikaatteja. Toimialat vuorottelevat, ja julkiset osakeyhtiöt (OYJ) tulevat ensin. Rajapinta on hidas (noin 3,5 s per pyyntö), joten 50 yritystä vie muutaman minuutin. `--dry-run` näyttää löydöt tallentamatta. |
| `find-channel --limit 20` | Selvittää uusien yritysten virallisen hakukanavan (katso alla). Tulostaa jokaisen yrityksen kanavan ja todisteen sekä lopuksi token-kulutuksen. `--dry-run` näyttää tulokset tallentamatta (Claude-kutsut maksavat silti). |
| `no-channel-list` | Listaa yritykset, joille kanavaa ei löytynyt, ja syyn. Sinä päätät, mitä niille tehdään. `--skipped` listaa ne, jotka kieltäytyvät avoimista hakemuksista. |
| `purge-contacts` | GDPR: poistaa yhteyshenkilöt ja heidän osoitteensa haun päätyttyä. Kysyy vahvistuksen (`--yes` ohittaa), `--dry-run` näyttää määrät. |
| `show-config` | Näyttää ladatut asetukset ja sen, mitkä salaisuudet on asetettu (ei koskaan niiden arvoja). |

## Hakukanavan selvitys (`find-channel`)

Ajetaan jokaiselle uudelle yritykselle ennen tutkimista ja kirjoittamista:

1. **Verkkosivu** otetaan YTJ:stä. Jos sitä ei ole, Claude etsii sen web search -työkalulla, ja
   sivu hyväksytään vain, jos siinä näkyy yrityksen Y-tunnus tai koko nimi.
2. **Sivut**: etusivu, sitten ura-, rekry-, yhteystieto- ja avoimen hakemuksen sivut, myös
   rekrytointijärjestelmissä (Teamtailor, Laura, Workday, ReachMee ...). Enintään
   `channel.max_pages_per_company` sivua. robots.txt ja tauot huomioidaan.
3. **Päätös**: Claude (`models.channel`, structured output) valitsee kanavan etusijajärjestyksessä:
   `ats_form`, `email`, `contact_person`, `none`. Kehote on tiedostossa `config/prompts/channel_v1.md`.
4. **Tarkistus koodissa**: sähköpostiosoitteen tai lomakkeen osoitteen pitää löytyä haetulta
   sivulta, ja todistelainauksen pitää löytyä sivulta sanasta sanaan. Muuten yritys saa statuksen
   `no_channel`, ja syy näkyy `no-channel-list`-listassa. Mitään ei arvata.

Tulos: `channel_found` (kanava, osoite, todiste-URL ja lainaus tallennetaan), `skipped` (yritys
kertoo, ettei ota avoimia hakemuksia) tai `no_channel`.

**Kustannus:** noin 4 senttiä per yritys, tai noin 11 senttiä, jos verkkosivu pitää etsiä
(Sonnet 5.5: 2 $ / 10 $ per miljoona tokenia, web search 1 sentti per haku). Jokaisen kutsun
tokenit tallentuvat `llm_calls`-tauluun ja web-haut `events`-tauluun. Sonnet-kutsuissa on
palvelinpuolen varamalli (`fallbacks`), jos malli kieltäytyy pyynnöstä.

## Asetukset

- `config/settings.yaml`: mitä järjestelmä tekee: hakusuodattimet (`finder`), kanavan selvitys
  (`channel`), käytös muiden palvelimia kohtaan (`http`), rajat, mallit ja polut. Versionhallinnassa, ei salaisuuksia.
  Kirjoitusvirhe avaimen nimessä antaa selvän virheen eikä ohitu hiljaa.
- `.env`: salaisuudet (`ANTHROPIC_API_KEY`, valinnainen `DATABASE_URL`). Ei koskaan
  versionhallintaan. Oikea ympäristömuuttuja voittaa `.env`:n arvon.
- `config/profile.yaml`: taustasi ja tyylisäännöt. Kirjoittaja saa väittää vain sitä, mitä tässä
  tiedostossa tai vastauksissasi on. Repo on yksityinen, joten profiili on versionhallinnassa.

Tietokanta on oletuksena paikallinen SQLite-tiedosto `data/hakemusagentti.db`. PostgreSQL:ään
(esim. Supabase) vaihdetaan asettamalla `.env`:iin `DATABASE_URL` ja asentamalla ajuri
(`uv add "psycopg[binary]"`). Huom: `init-db` luo vain puuttuvat taulut eikä muuta olemassa
olevia, joten uusi sarake vaatii myöhemmin migraation.

## Ehdottomat säännöt ja niiden toteutus

| Sääntö | Toteutus |
|---|---|
| Ei koskaan lähetä sähköpostia | Send-toimintoa ei ole. Outlookista pyydetään vain `Mail.ReadWrite`-oikeus, ja lähettäminen vaatisi `Mail.Send`-oikeuden (vaihe 6). |
| `--dry-run` | Jokaisessa kirjoittavassa komennossa yhteinen `DryRun`-optio. |
| Päiväraja | `limits.max_new_applications_per_day`, oletus 10 (vaihe 4). |
| Salaisuudet vain `.env`:ssä | `.env` on `.gitignore`:ssa, ja testi varmistaa sen. Typerin virhetulosteet eivät näytä muuttujien arvoja. |
| GDPR | Yhteyshenkilöistä vain nimi, rooli, työsähköposti ja lähde-URL. `purge-contacts` poistaa ne ja tyhjentää yritysten yhteyshenkilöosoitteet. |
| Kohtelias haku | Tunnistettava User-Agent, vähintään 0,5 s tauko saman palvelimen pyyntöjen välillä, robots.txt ja sen Crawl-delay. LinkedIn, Google ja some ovat `channel.blocked_domains`-listalla, eikä niitä haeta edes uudelleenohjauksen kautta. |
| Ei keksittyä kokemusta | Väitteet vain `profile.yaml`:sta tai vastauksistasi, ja koodi tarkistaa ne (vaihe 4). |
| Virallinen hakukanava ensin | `find-channel` ajetaan ensin, ja vain `channel_found`-yritykset etenevät. Osoitteen pitää löytyä yrityksen sivulta, joten arvattu osoite hylätään. |

## Projektin rakenne

```
config/
  settings.yaml      asetukset
  profile.yaml       taustasi ja tyylisäännöt
src/hakemusagentti/
  cli.py             komennot (Typer)
  config.py          asetusten ja salaisuuksien lataus (Pydantic)
  models.py          tietokantataulut (SQLAlchemy)
  db.py              tietokantayhteys ja taulujen luonti
  prompts.py         versioitujen kehotteiden lataus
  agents/
    finder.py        etsijä: uudet yritykset YTJ:stä
    channel.py       virallisen hakukanavan selvitys
  integrations/
    ytj.py           PRH:n YTJ-rajapinnan asiakas
    web.py           kohtelias verkkosivujen haku (robots.txt, tauot)
    llm.py           Claude API: structured output, web search, token-kirjanpito
config/prompts/      kehotteet: channel_v1.md, website_search_v1.md
tests/               pytest-testit, ulkoiset palvelut korvataan valepalveluilla (fakes.py)
docs/
  LEARNINGS.md       opit vaiheittain
  ytj-api.md         mitä YTJ-rajapinnasta saa ja mitä siitä opittiin
```

Myöhemmin tulevat muut agentit (tutkija, haastattelija, kirjoittaja, lähettäjä, vahti) ja
integraatiot (Google, Graph).

Yritystiedot: PRH, YTJ:n avoin data (CC BY 4.0).

## Tietomalli

| Taulu | Sisältö |
|---|---|
| `companies` | YTJ-tiedot, status, virallinen hakukanava ja sen todiste, tutkimuksen tulos |
| `contacts` | Rekrytointi- tai HR-yhteyshenkilöt (vain välttämätön, poistetaan `purge-contacts`-komennolla) |
| `applications` | Hakemus: kieli, prompt-versio, malli, piirteet, AI:n teksti ja lopullinen teksti, muokkausaste, Docs-linkki, status |
| `personalization_answers` | Vastauksesi tarkentaviin kysymyksiin (tyhjä vastaus = ohitit kysymyksen) |
| `responses` | Saapuneet vastaukset, niiden luokka ja viive |
| `events` | Yleinen tapahtumaloki |
| `llm_calls` | Jokaisen LLM-kutsun token-kulutus |

## Testit ja koodin tarkistus

```bash
uv run pytest
```
```bash
uv run ruff check .
```
```bash
uv run ruff format .
```

Testit käyttävät aina väliaikaista tietokantaa ja valeavainta, joten ne eivät koske oikeaan
dataan eivätkä oikeisiin palveluihin.
