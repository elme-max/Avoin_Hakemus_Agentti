# YTJ API v3: mitä rajapinnasta saa

Lähde: PRH, YTJ:n avoin data, https://avoindata.prh.fi (lisenssi CC BY 4.0).
Skeema: https://avoindata.prh.fi/opendata-ytj-api/v3/schema?lang=fi. Tutkittu 25.11.2026.

## Rajapinnat

| Polku | Mitä tekee | Käytämme |
|---|---|---|
| `GET /companies` | Hakee yrityksiä, enintään 100 per sivu | kyllä |
| `GET /description?code=...` | Koodilistat, esim. `TOIMI4` (toimialat) ja `YRMU` (yhtiömuodot) | kyllä (TOIMI4) |
| `GET /all_companies` | Koko aineisto yhtenä suurena tiedostona | ei |
| `GET /post_codes` | Postinumerot | ei |

Hakuparametrit (`/companies`): `name`, `location`, `businessId`, `companyForm`,
`mainBusinessLine`, `registrationDateStart` ja `registrationDateEnd`, `postCode`,
`businessIdRegistrationStart` ja `businessIdRegistrationEnd`, `page`.

## Yrityksen kentät

| Kenttä | Sisältö | Meillä |
|---|---|---|
| `businessId.value` | Y-tunnus | `business_id` |
| `euId` | EU-tunniste (EUID) | ei käytetä |
| `names[]` | Nimet: tyyppi 1 = virallinen nimi, 2 = rinnakkaistoiminimi, 3 = aputoiminimi, 4 = aputoiminimen käännös. `endDate` = vanha nimi. | `name` (voimassa oleva virallinen nimi) |
| `mainBusinessLine` | Päätoimiala: koodi ja kuvaukset suomeksi, ruotsiksi ja englanniksi | `industry_code` |
| `website.url` | Verkkosivu, vain osalla yrityksistä (esim. `www.nokia.com`) | `website` (muodossa `https://...`) |
| `companyForms[]` | Yhtiömuoto, nykyinen ja aiempi (16 = OY, 17 = OYJ) | `company_form` |
| `companySituations[]` | Saneeraus (SANE), selvitystila (SELTILA), konkurssi (KONK) | aktiivisuuden päättely |
| `registeredEntries[]` | Rekisterimerkinnät: kaupparekisteri, ALV, ennakkoperintä jne. | ei käytetä |
| `addresses[]` | Käyntiosoite (1) ja postiosoite (2), kaupunki ja kuntakoodi | `municipality` |
| `tradeRegisterStatus` | Kaupparekisterin tila: 1 = rekisterissä, 4 = lopettanut jne. | aktiivisuuden päättely |
| `status` | Y-tunnuksen tila: 2 = voimassa | aktiivisuuden päättely |
| `registrationDate` | Rekisteröintipäivä | `registration_date` |
| `endDate` | Lakkaamispäivä | aktiivisuuden päättely |
| `lastModified` | Viimeisin muutos | ei käytetä |

**Rajapinnasta puuttuu:** kotipaikka (on vain osoitteen kaupunki), henkilöstömäärä, liikevaihto,
yhteyshenkilöt, sähköpostit ja puhelinnumerot.

Aktiivinen yritys = kaupparekisterissä (`tradeRegisterStatus` 1), Y-tunnus voimassa
(`status` 2), ei lakkaamispäivää eikä käynnissä olevaa saneerausta, selvitystilaa tai konkurssia.

## Havainnot, joita dokumentaatio ei kertonut

- **Toimialahaku on osamerkkijonohaku.** `mainBusinessLine=62` löytää myös koodit 46462
  (lääkinnällisten tuotteiden tukkukauppa) ja 86220. Siksi haemme tarkoilla 5-numeroisilla
  koodeilla, jotka luetaan koodilistasta, ja tarkistamme koodin vielä itse.
- **Toimialakoodit ovat TOL 2025 -luokituksen mukaisia** (koodilista TOIMI4) 1.1.2026 alkaen,
  esim. ohjelmistot 62100 (TOL 2008:ssa 62010). Skeeman kuvaukset puhuvat vielä TOL 2008:sta.
  Kaksinumeroiset pääluokat 62, 63, 64, 65, 66, 69, 70 ja 72 ovat ennallaan.
- **`location` vertaa osoitteen kaupunkiin**, ei kotipaikkaan: Nokia Oyj, jonka käyntiosoite on
  Espoossa, löytyy haulla Espoo eikä haulla Helsinki.
- **Sivu, jota ei ole, palauttaa ensimmäisen sivun.** Sivutus pitää lopettaa `totalResults`-arvon
  perusteella, muuten silmukka ei pääty koskaan.
- **Rajapinta on hidas**, noin 3,5 sekuntia per pyyntö. Pidämme lisäksi sekunnin tauon pyyntöjen välillä.
- **Määrät:** Helsinki, OY ja koodi 62100 tuottaa 3 669 yritystä. Osamerkkijonohaku "62" tuottaa 7 710.
- **Verkkosivu:** ensimmäisellä hakusivulla (toimiala 62, 100 yritystä) se oli 26 yrityksellä.
  Monelta suurelta yritykseltä se puuttuu (esim. IBM Finland, OP Yrityspankki).

## Koon arviointi tilinpäätöksistä: ohitettu

PRH:n tilinpäätösrajapinta `https://avoindata.prh.fi/opendata-xbrl-api/v3`:
`/financials` (tilikaudet Y-tunnuksella), `/financial` (XBRL-dokumentti), `/all_financials`
ja `/all_financial_statements`.

Miksi ohitettiin:

1. **Kattavuus on hyvin pieni.** 40 aktiivisesta helsinkiläisestä otosyrityksestä (viisi toimialaa)
   vain yhdellä oli digitaalinen tilinpäätös. Esimerkiksi Reaktor Innovations Oy:llä sitä ei ole.
   Lokakuun ensimmäisellä viikolla 2026 koko Suomesta rekisteröitiin vain 344 digitaalista tilinpäätöstä.
2. **Muoto on vaikea.** XBRL käyttää dimensionaalista taksonomiaa: kaikki euromäärät ovat samaa
   tyyppiä (`fi_met:mi53`), ja tieto siitä, onko luku liikevaihto vai jokin muu erä, on koodattu
   kontekstin dimensioihin. Tulkinta vaatisi taksonomian kartoituksen.
3. **Hyöty ei vastaa hintaa.** Kaksi lisäpyyntöä per yritys (noin 7 sekuntia), ja tulos saataisiin
   vain muutamalle prosentille yrityksistä.

Korvaavat keinot: julkiset osakeyhtiöt (OYJ) haetaan ensin, verkkosivun olemassaolo kertoo
toimivasta yrityksestä, ja tutkija-agentti voi arvioida koon yrityksen omilta sivuilta (vaihe 3).
