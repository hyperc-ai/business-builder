from __future__ import annotations


_COUNTRIES = """
AD AND Andorra|AE ARE United Arab Emirates|AF AFG Afghanistan|AG ATG Antigua and Barbuda|AI AIA Anguilla|
AL ALB Albania|AM ARM Armenia|AO AGO Angola|AQ ATA Antarctica|AR ARG Argentina|AS ASM American Samoa|
AT AUT Austria|AU AUS Australia|AW ABW Aruba|AX ALA Åland Islands|AZ AZE Azerbaijan|
BA BIH Bosnia and Herzegovina|BB BRB Barbados|BD BGD Bangladesh|BE BEL Belgium|BF BFA Burkina Faso|
BG BGR Bulgaria|BH BHR Bahrain|BI BDI Burundi|BJ BEN Benin|BL BLM Saint Barthélemy|BM BMU Bermuda|BN BRN Brunei|
BO BOL Bolivia|BQ BES Bonaire, Sint Eustatius and Saba|BR BRA Brazil|BS BHS Bahamas|BT BTN Bhutan|
BV BVT Bouvet Island|BW BWA Botswana|BY BLR Belarus|BZ BLZ Belize|CA CAN Canada|CC CCK Cocos (Keeling) Islands|
CD COD DR Congo|CF CAF Central African Republic|CG COG Congo|CH CHE Switzerland|CI CIV Ivory Coast|
CK COK Cook Islands|CL CHL Chile|CM CMR Cameroon|CN CHN China|CO COL Colombia|CR CRI Costa Rica|CU CUB Cuba|
CV CPV Cape Verde|CW CUW Curaçao|CX CXR Christmas Island|CY CYP Cyprus|CZ CZE Czechia|DE DEU Germany|
DJ DJI Djibouti|DK DNK Denmark|DM DMA Dominica|DO DOM Dominican Republic|DZ DZA Algeria|EC ECU Ecuador|
EE EST Estonia|EG EGY Egypt|EH ESH Western Sahara|ER ERI Eritrea|ES ESP Spain|ET ETH Ethiopia|FI FIN Finland|
FJ FJI Fiji|FK FLK Falkland Islands|FM FSM Micronesia|FO FRO Faroe Islands|FR FRA France|GA GAB Gabon|
GB GBR United Kingdom|GD GRD Grenada|GE GEO Georgia|GF GUF French Guiana|GG GGY Guernsey|GH GHA Ghana|
GI GIB Gibraltar|GL GRL Greenland|GM GMB Gambia|GN GIN Guinea|GP GLP Guadeloupe|GQ GNQ Equatorial Guinea|
GR GRC Greece|GS SGS South Georgia and the South Sandwich Islands|GT GTM Guatemala|GU GUM Guam|
GW GNB Guinea-Bissau|GY GUY Guyana|HK HKG Hong Kong|HM HMD Heard Island and McDonald Islands|HN HND Honduras|
HR HRV Croatia|HT HTI Haiti|HU HUN Hungary|ID IDN Indonesia|IE IRL Ireland|IL ISR Israel|IM IMN Isle of Man|
IN IND India|IO IOT British Indian Ocean Territory|IQ IRQ Iraq|IR IRN Iran|IS ISL Iceland|IT ITA Italy|
JE JEY Jersey|JM JAM Jamaica|JO JOR Jordan|JP JPN Japan|KE KEN Kenya|KG KGZ Kyrgyzstan|KH KHM Cambodia|
KI KIR Kiribati|KM COM Comoros|KN KNA Saint Kitts and Nevis|KP PRK North Korea|KR KOR South Korea|KW KWT Kuwait|
KY CYM Cayman Islands|KZ KAZ Kazakhstan|LA LAO Laos|LB LBN Lebanon|LC LCA Saint Lucia|LI LIE Liechtenstein|
LK LKA Sri Lanka|LR LBR Liberia|LS LSO Lesotho|LT LTU Lithuania|LU LUX Luxembourg|LV LVA Latvia|LY LBY Libya|
MA MAR Morocco|MC MCO Monaco|MD MDA Moldova|ME MNE Montenegro|MF MAF Saint Martin|MG MDG Madagascar|
MH MHL Marshall Islands|MK MKD North Macedonia|ML MLI Mali|MM MMR Myanmar|MN MNG Mongolia|MO MAC Macao|
MP MNP Northern Mariana Islands|MQ MTQ Martinique|MR MRT Mauritania|MS MSR Montserrat|MT MLT Malta|
MU MUS Mauritius|MV MDV Maldives|MW MWI Malawi|MX MEX Mexico|MY MYS Malaysia|MZ MOZ Mozambique|NA NAM Namibia|
NC NCL New Caledonia|NE NER Niger|NF NFK Norfolk Island|NG NGA Nigeria|NI NIC Nicaragua|NL NLD Netherlands|
NO NOR Norway|NP NPL Nepal|NR NRU Nauru|NU NIU Niue|NZ NZL New Zealand|OM OMN Oman|PA PAN Panama|PE PER Peru|
PF PYF French Polynesia|PG PNG Papua New Guinea|PH PHL Philippines|PK PAK Pakistan|PL POL Poland|
PM SPM Saint Pierre and Miquelon|PN PCN Pitcairn|PR PRI Puerto Rico|PS PSE Palestine|PT PRT Portugal|
PW PLW Palau|PY PRY Paraguay|QA QAT Qatar|RE REU Réunion|RO ROU Romania|RS SRB Serbia|RU RUS Russia|
RW RWA Rwanda|SA SAU Saudi Arabia|SB SLB Solomon Islands|SC SYC Seychelles|SD SDN Sudan|SE SWE Sweden|
SG SGP Singapore|SH SHN Saint Helena|SI SVN Slovenia|SJ SJM Svalbard and Jan Mayen|SK SVK Slovakia|
SL SLE Sierra Leone|SM SMR San Marino|SN SEN Senegal|SO SOM Somalia|SR SUR Suriname|SS SSD South Sudan|
ST STP Sao Tome and Principe|SV SLV El Salvador|SX SXM Sint Maarten|SY SYR Syria|SZ SWZ Eswatini|
TC TCA Turks and Caicos Islands|TD TCD Chad|TF ATF French Southern Territories|TG TGO Togo|TH THA Thailand|
TJ TJK Tajikistan|TK TKL Tokelau|TL TLS Timor-Leste|TM TKM Turkmenistan|TN TUN Tunisia|TO TON Tonga|
TR TUR Turkey|TT TTO Trinidad and Tobago|TV TUV Tuvalu|TW TWN Taiwan|TZ TZA Tanzania|UA UKR Ukraine|
UG UGA Uganda|UM UMI United States Minor Outlying Islands|US USA United States|UY URY Uruguay|UZ UZB Uzbekistan|
VA VAT Vatican City|VC VCT Saint Vincent and the Grenadines|VE VEN Venezuela|VG VGB British Virgin Islands|
VI VIR US Virgin Islands|VN VNM Vietnam|VU VUT Vanuatu|WF WLF Wallis and Futuna|WS WSM Samoa|YE YEM Yemen|
YT MYT Mayotte|ZA ZAF South Africa|ZM ZMB Zambia|ZW ZWE Zimbabwe|
"""
COUNTRIES: dict[str, tuple[str, str]] = {r[:2]: (r[3:6], r[7:]) for r in
                                         (p.strip() for p in _COUNTRIES.replace("\n", "").split("|")) if r}

COUNTRY_NAMES: dict[str, tuple[str, ...]] = {k: tuple(v.split("|")) for k, v in {
    "US": "United States of America|USA|U.S.|U.S.A.|Vereinigte Staaten|Vereinigte Staaten von Amerika|États-Unis|"
          "Estados Unidos|Estados Unidos de América|Stati Uniti|Stati Uniti d'America|Stany Zjednoczone|США|"
          "Сполучені Штати Америки|Сполучені Штати|Соединённые Штаты Америки|Соединенные Штаты",
    "GB": "UK|Great Britain|United Kingdom of Great Britain and Northern Ireland|Britain|England|"
          "Vereinigtes Königreich|Großbritannien|Royaume-Uni|Reino Unido|Regno Unito|Wielka Brytania|"
          "Велика Британія|Великобритания|Великобритания (Соединённое Королевство)",
    "DE": "Deutschland|Allemagne|Alemania|Germania|Niemcy|Німеччина|Германия",
    "AT": "Österreich|Autriche|Austria|Австрія|Австрия",
    "CH": "Schweiz|Suisse|Suiza|Svizzera|Szwajcaria|Швейцарія|Швейцария",
    "FR": "Frankreich|Francia|Francja|Франція|Франция",
    "ES": "Spanien|España|Espagne|Spagna|Hiszpania|Іспанія|Испания",
    "IT": "Italien|Italia|Italie|Włochy|Італія|Италия",
    "PL": "Polen|Polska|Pologne|Polonia|Польща|Польша",
    "UA": "Україна|Украина|Ukraina|Ucraina|Ucrania",
    "RU": "Russian Federation|Russland|Russie|Rusia|Rosja|Російська Федерація|Росія|Российская Федерация|Россия",
    "BY": "Беларусь|Білорусь|Białoruś|Weißrussland|Biélorussie|Bielorrusia|Bielorussia",
    "KZ": "Казахстан|Kazajistán|Kasachstan|Kazachstan",
    "NL": "The Netherlands|Holland|Niederlande|Nederland|Pays-Bas|Países Bajos|Paesi Bassi|Holandia|Нідерланди|"
          "Нидерланды",
    "BE": "Belgien|Belgique|België|Bélgica|Belgio|Belgia|Бельгія|Бельгия",
    "LU": "Luxemburg|Luxemburgo|Lussemburgo|Luksemburg|Люксембург",
    "IE": "Irland|Irlande|Irlanda|Irlandia|Ірландія|Ирландия|Republic of Ireland|Éire",
    "PT": "Portugalia|Portogallo|Португалія|Португалия",
    "CZ": "Czech Republic|Tschechien|Tschechische Republik|Česko|Česká republika|République tchèque|Tchéquie|"
          "República Checa|Chequia|Repubblica Ceca|Cechia|Czechy|Чехія|Чехия",
    "SK": "Slowakei|Slovensko|Slovaquie|Eslovaquia|Slovacchia|Słowacja|Словаччина|Словакия",
    "HU": "Ungarn|Magyarország|Hongrie|Hungría|Ungheria|Węgry|Угорщина|Венгрия",
    "RO": "Rumänien|România|Roumanie|Rumania|Rumunia|Румунія|Румыния",
    "BG": "Bulgarien|България|Bulgarie|Bułgaria|Болгарія|Болгария",
    "GR": "Griechenland|Ελλάδα|Grèce|Grecia|Grecja|Греція|Греция",
    "HR": "Kroatien|Hrvatska|Croatie|Croacia|Croazia|Chorwacja|Хорватія|Хорватия",
    "SI": "Slowenien|Slovenija|Slovénie|Eslovenia|Słowenia|Словенія|Словения",
    "RS": "Serbien|Srbija|Србија|Serbie|Сербія|Сербия",
    "DK": "Dänemark|Danmark|Danemark|Dinamarca|Danimarca|Dania|Данія|Дания",
    "SE": "Schweden|Sverige|Suède|Suecia|Svezia|Szwecja|Швеція|Швеция",
    "NO": "Norwegen|Norge|Norvège|Noruega|Norvegia|Norwegia|Норвегія|Норвегия",
    "FI": "Finnland|Suomi|Finlande|Finlandia|Фінляндія|Финляндия",
    "IS": "Island|Ísland|Islande|Islandia|Islanda|Ісландія|Исландия",
    "EE": "Estland|Eesti|Estonie|Estonia|Естонія|Эстония",
    "LV": "Lettland|Latvija|Lettonie|Letonia|Lettonia|Łotwa|Латвія|Латвия",
    "LT": "Litauen|Lietuva|Lituanie|Lituania|Litwa|Литва",
    "TR": "Türkiye|Türkei|Turquie|Turquía|Turchia|Turcja|Туреччина|Турция",
    "CY": "Zypern|Κύπρος|Chypre|Chipre|Cipro|Cypr|Кіпр|Кипр",
    "MT": "Malte|Мальта",
    "GE": "Georgien|Géorgie|Gruzja|Грузія|Грузия|საქართველო",
    "AM": "Armenien|Arménie|Вірменія|Армения",
    "MD": "Republic of Moldova|Moldova, Republic of|Moldawien|Moldavie|Mołdawia|Молдова",
    "CA": "Kanada|Canadá|Канада",
    "MX": "México|Mexiko|Mexique|Messico|Meksyk|Мексика",
    "BR": "Brasil|Brasilien|Brésil|Brasile|Brazylia|Бразилія|Бразилия",
    "AR": "Argentinien|Argentine|Argentyna|Аргентина",
    "AU": "Australien|Australie|Австралія|Австралия",
    "NZ": "Neuseeland|Nouvelle-Zélande|Nueva Zelanda|Nuova Zelanda|Nowa Zelandia|Нова Зеландія|Новая Зеландия",
    "IN": "Indien|Inde|Indie|Індія|Индия",
    "CN": "People's Republic of China|Chine|Cina|Chiny|Китай|中国",
    "HK": "Hong Kong SAR|Hong Kong, China|Hongkong|Гонконг|香港",
    "TW": "Taiwan, Province of China|Тайвань|台灣",
    "JP": "Japon|Japón|Giappone|Japonia|Японія|Япония|日本",
    "KR": "Korea, Republic of|Republic of Korea|Korea (South)|Korea|Südkorea|Corée du Sud|Corea del Sur|"
          "Corea del Sud|Korea Południowa|Південна Корея|Южная Корея|대한민국",
    "KP": "Korea, Democratic People's Republic of|Korea (North)",
    "SG": "Singapur|Singapour|Сінгапур|Сингапур",
    "AE": "UAE|Vereinigte Arabische Emirate|Émirats arabes unis|Emiratos Árabes Unidos|Emirati Arabi Uniti|"
          "Zjednoczone Emiraty Arabskie|ОАЕ|ОАЭ",
    "IL": "Israël|Israele|Izrael|Ізраїль|Израиль",
    "ZA": "Südafrika|Afrique du Sud|Sudáfrica|Sudafrica|Republika Południowej Afryki|ПАР|ЮАР",
    "VN": "Viet Nam|В'єтнам|Вьетнам", "IR": "Iran, Islamic Republic of", "SY": "Syrian Arab Republic",
    "LA": "Lao People's Democratic Republic", "TZ": "Tanzania, United Republic of",
    "BO": "Bolivia, Plurinational State of", "VE": "Venezuela, Bolivarian Republic of",
    "FM": "Micronesia, Federated States of", "PS": "Palestine, State of|Palestinian Territory",
    "CD": "Congo, The Democratic Republic of the|Democratic Republic of the Congo|Congo (DRC)",
    "CG": "Congo, Republic of the|Republic of the Congo", "CI": "Côte d'Ivoire|Cote d'Ivoire",
    "CV": "Cabo Verde", "SZ": "Swaziland", "MK": "Macedonia|Macedonia, the former Yugoslav Republic of",
    "MM": "Burma", "MO": "Macau", "TL": "East Timor", "VA": "Holy See|Holy See (Vatican City State)",
    "BN": "Brunei Darussalam", "SH": "Saint Helena, Ascension and Tristan da Cunha|St. Helena",
    "SX": "Sint Maarten (Dutch part)", "MF": "Saint Martin (French part)", "VG": "Virgin Islands, British",
    "VI": "Virgin Islands, U.S.|U.S. Virgin Islands", "FK": "Falkland Islands (Malvinas)", "BS": "The Bahamas",
    "GM": "The Gambia", "LC": "St. Lucia", "KN": "St. Kitts and Nevis", "VC": "St. Vincent and the Grenadines",
    "BA": "Bosnia & Herzegovina|Bosna i Hercegovina|Bosnien und Herzegowina", "TT": "Trinidad & Tobago",
    "AG": "Antigua & Barbuda", "ST": "São Tomé and Príncipe",
}.items()}

DEMONYMS: dict[str, str] = dict(p.split(" ", 1) for p in (
    "US American|GB British|DE German|AT Austrian|CH Swiss|FR French|ES Spanish|IT Italian|PL Polish|UA Ukrainian|"
    "RU Russian|BY Belarusian|KZ Kazakhstani|NL Dutch|BE Belgian|LU Luxembourger|IE Irish|PT Portuguese|CZ Czech|"
    "SK Slovak|HU Hungarian|RO Romanian|BG Bulgarian|GR Greek|HR Croatian|SI Slovenian|RS Serbian|BA Bosnian|"
    "ME Montenegrin|MK Macedonian|AL Albanian|DK Danish|SE Swedish|NO Norwegian|FI Finnish|IS Icelandic|EE Estonian|"
    "LV Latvian|LT Lithuanian|TR Turkish|CY Cypriot|MT Maltese|GE Georgian|AM Armenian|AZ Azerbaijani|MD Moldovan|"
    "UZ Uzbek|CA Canadian|MX Mexican|BR Brazilian|AR Argentine|CL Chilean|CO Colombian|PE Peruvian|VE Venezuelan|"
    "AU Australian|NZ New Zealander|IN Indian|PK Pakistani|BD Bangladeshi|LK Sri Lankan|NP Nepalese|CN Chinese|"
    "HK Hong Konger|TW Taiwanese|JP Japanese|KR South Korean|SG Singaporean|MY Malaysian|ID Indonesian|TH Thai|"
    "VN Vietnamese|PH Filipino|AE Emirati|SA Saudi|IL Israeli|IR Iranian|IQ Iraqi|JO Jordanian|LB Lebanese|EG Egyptian|"
    "MA Moroccan|TN Tunisian|DZ Algerian|NG Nigerian|KE Kenyan|GH Ghanaian|ET Ethiopian|ZA South African").split("|"))

REGIONS: dict[str, dict[str, str]] = {c: dict(p.split(" ", 1) for p in t.split("|")) for c, t in {
    "US": "AK Alaska|AL Alabama|AR Arkansas|AS American Samoa|AZ Arizona|CA California|CO Colorado|CT Connecticut|"
          "DC District of Columbia|DE Delaware|FL Florida|GA Georgia|GU Guam|HI Hawaii|IA Iowa|ID Idaho|IL Illinois|"
          "IN Indiana|KS Kansas|KY Kentucky|LA Louisiana|MA Massachusetts|MD Maryland|ME Maine|MI Michigan|"
          "MN Minnesota|MO Missouri|MP Northern Mariana Islands|MS Mississippi|MT Montana|NC North Carolina|"
          "ND North Dakota|NE Nebraska|NH New Hampshire|NJ New Jersey|NM New Mexico|NV Nevada|NY New York|OH Ohio|"
          "OK Oklahoma|OR Oregon|PA Pennsylvania|PR Puerto Rico|RI Rhode Island|SC South Carolina|SD South Dakota|"
          "TN Tennessee|TX Texas|UT Utah|VA Virginia|VI Virgin Islands|VT Vermont|WA Washington|WI Wisconsin|"
          "WV West Virginia|WY Wyoming",
    "CA": "AB Alberta|BC British Columbia|MB Manitoba|NB New Brunswick|NL Newfoundland and Labrador|NS Nova Scotia|"
          "NT Northwest Territories|NU Nunavut|ON Ontario|PE Prince Edward Island|QC Quebec|SK Saskatchewan|YT Yukon",
    "AU": "ACT Australian Capital Territory|NSW New South Wales|NT Northern Territory|QLD Queensland|SA South Australia|"
          "TAS Tasmania|VIC Victoria|WA Western Australia",
}.items()}


MONTHS: dict[str, tuple[str, ...]] = {k: tuple(v.split()) for k, v in {
    "en": "January February March April May June July August September October November December",
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
    "pl": "styczeń luty marzec kwiecień maj czerwiec lipiec sierpień wrzesień październik listopad grudzień",
    "uk": "січень лютий березень квітень травень червень липень серпень вересень жовтень листопад грудень",
    "ru": "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь",
}.items()}
MONTHS_IN_DATE: dict[str, tuple[str, ...]] = {**MONTHS, **{k: tuple(v.split()) for k, v in {
    "pl": "stycznia lutego marca kwietnia maja czerwca lipca sierpnia września października listopada grudnia",
    "uk": "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня",
    "ru": "января февраля марта апреля мая июня июля августа сентября октября ноября декабря",
}.items()}}


IN_CAPITALS = frozenset({"ein", "fein", "tin", "nip", "nif", "cif", "rib", "krs", "nie", "dni", "rg", "cap"})

_ID_CARD = (
    "identity document", "identity card", "identification card", "identification document", "id card", "id document",
    "photo id", "government id", "government issued", "national id", "proof of identity", "identity proof",
    "identity verification",
    "verify your identity", "driver license", "drivers license", "driver's license", "driver's licence", "driving license",
    "driving licence", "your id",
    "valid id",
    "Ausweis", "Personalausweis", "Identitätsnachweis", "Führerschein", "Ausweisdokument",
    "pièce d'identité", "carte d'identité", "document d'identité", "justificatif d'identité", "permis de conduire",
    "documento de identidad", "documento de identificación", "identificación oficial", "DNI", "cédula de identidad",
    "permiso de conducir", "licencia de conducir",
    "documento d'identità", "carta d'identità", "documento di riconoscimento", "patente di guida",
    "dowód osobisty", "dowodu osobistego", "dokument tożsamości", "dokumentu tożsamości", "prawo jazdy",
    "посвідчення особи", "документ, що посвідчує особу", "ID-картка", "водійське посвідчення",
    "удостоверение личности", "удостоверения личности", "документ, удостоверяющий личность",
    "водительское удостоверение",
)


def _side(names: tuple[str, ...], others: tuple[str, ...]) -> tuple[str, ...]:
    of = ("id {}", "{} id", "{} of id", "{} of the id", "{} side of id", "{} side of the id", "document {}", "doc {}",
          "{} of document", "{} of the document", "{} side of document", "{} side of the document", "{} document",
          "license {}", "licence {}", "{} of license", "{} of licence", "passport {}")
    return (*_ID_CARD, *(o.format(n) for n in names for o in of), *others)


_BIRTH = ("date of birth", "birth date", "birthdate", "birthday", "birth day", "birth month", "birth year",
"dateofbirth",
          "day of birth", "month of birth", "year of birth", "DOB", "bday",
          "Geburtsdatum", "Geburtstag", "Geburtsmonat", "Geburtsjahr", "Tag der Geburt", "Datum der Geburt",
          "date de naissance", "jour de naissance", "mois de naissance", "année de naissance", "datenaissance",
          "fecha de nacimiento", "día de nacimiento", "mes de nacimiento", "año de nacimiento", "fechanacimiento",
          "data di nascita", "giorno di nascita", "mese di nascita", "anno di nascita", "datanascita",
          "data urodzenia", "daty urodzenia", "datę urodzenia", "dzień urodzenia", "miesiąc urodzenia",
          "rok urodzenia",
          "дата народження", "дату народження", "дати народження", "день народження", "місяць народження",
          "рік народження",
          "дата рождения", "дату рождения", "даты рождения", "день рождения", "месяц рождения", "год рождения")

FIELD_WORDS: dict[str, tuple[str, ...]] = {
    "ssn": ("SSN", "social security", "socialsecurity", "ss number", "social insurance number",
            "last 4 of your social",
            "Sozialversicherungsnummer", "Sozialversicherungsnr", "US-Sozialversicherung",
            "sécurité sociale", "numéro de sécu",
            "seguridad social", "seguro social",
            "previdenza sociale", "sicurezza sociale",
            "ubezpieczenia społecznego", "ubezpieczenie społeczne", "zabezpieczenia społecznego",
            "соціального страхування", "соціального забезпечення",
            "социального страхования", "социального обеспечения"),
    "ein": ("EIN", "FEIN", "ein number", "your ein", "the ein", "enter ein", "business ein", "federal ein", "valid ein",
            "employer identification", "employer id", "employeridentification",
            "federal tax", "tax id", "taxid", "tax identification", "taxpayer id", "tax number", "tax no",
            "tax reference", "TIN", "UTR", "business tax",
            "Steuernummer", "Steuer-ID", "Steueridentifikationsnummer", "Steuer-Identifikationsnummer", "Steuer-Nr",
            "Arbeitgeber-Identifikationsnummer",
            "numéro fiscal", "identification fiscale", "identifiant fiscal", "numéro d'identification fiscale",
            "número fiscal", "identificación fiscal", "identificador fiscal", "NIF", "CIF", "RFC",
            "codice fiscale", "identificazione fiscale", "identificativo fiscale", "numero fiscale",
            "NIP", "numer identyfikacji podatkowej", "identyfikacji podatkowej", "numer podatkowy",
            "податковий номер", "ідентифікаційний номер платника", "номер платника податків", "код ЄДРПОУ",
            "ЄДРПОУ", "ІПН",
            "налоговый номер", "идентификационный номер налогоплательщика", "номер налогоплательщика", "ИНН"),
    "date_of_birth": _BIRTH,
    "id_number": ("id number", "id no", "idnumber", "identity number", "identity card number", "identity card",
                  "id card number", "identity document number", "document number", "national id", "nationalid",
                  "national identification number", "personal identification number", "personal id number",
                  "personal code",
                  "government id", "passport", "driver license number", "drivers license number", "driver's license number", "license number",
                  "driving licence number",
                  "Ausweisnummer", "Ausweis-Nr", "Personalausweis", "Reisepass", "Passnummer", "Dokumentennummer",
                  "Identitätsnummer", "Führerscheinnummer",
                  "numéro de pièce d'identité", "pièce d'identité", "carte d'identité", "numéro d'identité",
                  "numéro du document", "numéro de document", "passeport", "CNI",
                  "documento de identidad", "número de identidad", "número de documento",
                  "número de identificación personal",
                  "cédula", "pasaporte", "DNI", "NIE", "CURP",
                  "carta d'identità", "documento d'identità", "numero del documento", "numero documento",
                  "passaporto",
                  "dowód osobisty", "dowodu osobistego", "numer dowodu", "numer dokumentu", "seria i numer",
                  "paszport",
                  "PESEL",
                  "номер паспорта", "паспорт", "серія та номер", "серія і номер", "номер документа",
                  "посвідчення особи",
                  "ID-картка", "РНОКПП",
                  "серия и номер", "удостоверение личности", "удостоверения личности", "CPF", "RG"),
    "id_front": _side(("front",), (
        "ID Vorderseite", "Vorderseite ID", "Vorderseite der ID", "Vorderseite des Dokuments", "Dokument Vorderseite",
        "recto du document", "recto de la pièce", "document recto", "pièce recto", "face avant du document",
        "anverso del documento", "documento anverso", "frente del documento", "documento frente",
        "parte frontal del documento", "parte delantera del documento",
        "fronte del documento", "documento fronte", "fronte documento", "lato anteriore del documento",
        "przednia strona dokumentu", "przód dokumentu", "awers dokumentu", "dokument przód",
        "лицьовий бік документа", "лицьова сторона документа", "передня сторона документа",
        "лицевая сторона документа", "передняя сторона документа")),
    "id_back": _side(("back",), (
        "ID Rückseite", "Rückseite ID", "Rückseite der ID", "Rückseite des Dokuments", "Dokument Rückseite",
        "verso du document", "verso de la pièce", "document verso", "pièce verso", "face arrière du document",
        "reverso del documento", "documento reverso", "dorso del documento", "documento dorso",
        "parte trasera del documento", "parte posterior del documento",
        "retro del documento", "documento retro", "retro documento", "lato posteriore del documento",
        "tylna strona dokumentu", "tył dokumentu", "rewers dokumentu", "dokument tył",
        "зворотний бік документа", "зворотна сторона документа", "задня сторона документа",
        "обратная сторона документа", "оборотная сторона документа", "задняя сторона документа")),
    "passport": (*_ID_CARD, "passport", "Reisepass", "passeport", "pasaporte", "passaporto", "paszport", "паспорт"),
    "company_registration": (
        "certificate of incorporation", "articles of incorporation", "articles of organization",
        "certificate of formation",
        "certificate of registration", "registration certificate", "registration document", "company registration",
        "business registration", "business license", "business licence", "company extract", "commercial register",
        "trade register", "register extract", "company document", "business document", "proof of business",
        "proof of registration", "incorporation document", "formation document", "legal entity document",
        "Handelsregister", "Gewerbeschein", "Gewerbeanmeldung", "Gewerbenachweis", "Registerauszug",
        "Firmenunterlagen",
        "Gründungsurkunde",
        "Kbis", "registre du commerce", "certificat d'immatriculation", "statuts de la société", "avis de situation",
        "registro mercantil", "escritura de constitución", "acta constitutiva", "registro de la empresa",
        "certificado de registro", "licencia comercial",
        "visura camerale", "registro delle imprese", "registro imprese", "camera di commercio", "atto costitutivo",
        "KRS", "CEIDG", "wypis z rejestru", "odpis z rejestru", "odpis aktualny", "rejestracja firmy",
        "dokument rejestracyjny", "umowa spółki",
        "витяг з реєстру", "витяг з єдиного державного реєстру", "виписка з єдиного державного реєстру",
        "свідоцтво про реєстрацію", "реєстраційні документи", "статут",
        "выписка из реестра", "ЕГРЮЛ", "ЕГРИП", "свидетельство о регистрации", "регистрационные документы",
        "учредительные документы"),
    "ein_letter": (
        "EIN", "FEIN", "ein letter", "ein confirmation", "ein document", "CP 575", "CP575", "147C", "irs letter",
        "irs document",
        "IRS", "employer identification", "tax document", "tax certificate", "tax registration", "tax id",
        "tax identification",
        "proof of tax", "Steuerbescheinigung", "Steuernummer", "steuerliche Erfassung",
        "document fiscal", "attestation fiscale", "certificat fiscal", "identification fiscale",
        "documento fiscal", "certificado fiscal", "constancia de situación fiscal", "identificación fiscal",
        "documento fiscale", "certificato fiscale", "attribuzione partita iva", "codice fiscale",
        "dokument podatkowy", "zaświadczenie podatkowe", "nadanie NIP", "NIP",
        "податковий документ", "довідка про взяття на облік", "податковий номер",
        "налоговый документ", "свидетельство о постановке на учет", "свидетельство ИНН", "ИНН"),
    "proof_of_address": (
        "proof of address", "address proof", "proof of residence", "residence proof", "address verification",
        "verify your address",
        "address document", "residential address", "utility bill", "confirm your address",
        "Adressnachweis", "Meldebescheinigung", "Wohnsitznachweis", "Nachweis der Adresse",
        "Rechnung eines Versorgers",
        "justificatif de domicile", "preuve d'adresse", "justificatif d'adresse", "facture d'électricité",
        "comprobante de domicilio", "justificante de domicilio", "prueba de domicilio", "comprobante de dirección",
        "prova di residenza", "certificato di residenza", "prova dell'indirizzo", "verifica dell'indirizzo",
        "bolletta",
        "potwierdzenie adresu", "dowód adresu", "rachunek za media", "zaświadczenie o zameldowaniu",
        "підтвердження адреси", "довідка про місце проживання", "рахунок за комунальні",
        "подтверждение адреса", "подтверждение места жительства", "счет за коммунальные"),
    "bank_statement": (
        "bank statement", "account statement", "bank document", "bank letter", "bank confirmation",
        "statement of account",
        "proof of bank account", "bank account proof", "voided check", "void check",
        "Kontoauszug", "Bankauszug", "Bankbestätigung", "Bankverbindung nachweisen",
        "relevé bancaire", "relevé de compte", "relevé d'identité bancaire", "RIB",
        "extracto bancario", "estado de cuenta", "certificado bancario", "extracto de cuenta",
        "estratto conto", "documento bancario", "attestazione bancaria",
        "wyciąg bankowy", "wyciąg z konta", "wyciągu bankowego", "potwierdzenie z banku",
        "банківська виписка", "виписка з банку", "виписка з рахунку", "виписка по рахунку",
        "банковская выписка", "выписка из банка", "выписка по счету", "выписка со счета"),
    "other": (
        "document", "upload", "attach", "file", "supporting", "Dokument", "Datei", "hochladen", "Anhang",
        "Unterlagen", "Nachweis",
        "fichier", "pièce jointe", "justificatif", "téléverser", "archivo", "adjunto", "adjuntar", "subir",
        "justificante",
        "documento", "allegato", "allegare", "carica", "plik", "załącznik", "prześlij", "zaświadczenie", "файл",
        "документ",
        "завантажити", "вкладення", "довідка", "загрузить", "вложение", "справка"),
    "first_name": ("first name", "given name", "firstname", "fname", "forename", "Vorname", "prénom", "nombre",
                   "nome", "imię",
                   "ім'я", "имя"),
    "last_name": ("last name", "family name", "surname", "lastname", "lname", "Nachname", "Familienname",
                  "nom de famille",
                  "nom", "apellido", "apellidos", "cognome", "nazwisko", "прізвище", "фамилия"),
    "full_name": ("full name", "your name", "contact name", "legal name", "name", "Vor- und Nachname", "nom complet",
                  "nombre completo", "nome completo", "nome e cognome", "imię i nazwisko", "прізвище та ім'я",
                  "повне ім'я",
                  "ФИО", "фамилия и имя", "полное имя"),
    "job_title": ("job title", "position", "your role", "role in the company", "title", "Position", "Funktion",
                  "fonction",
                  "poste", "cargo", "puesto", "ruolo", "qualifica", "stanowisko", "посада", "должность"),
    "legal_name": ("company name", "business name", "legal name", "legal business name", "company", "organization",
                   "organisation", "Firmenname", "Firma", "Unternehmen", "raison sociale", "nom de l'entreprise",
                   "entreprise",
                   "société", "razón social", "nombre de la empresa", "empresa", "ragione sociale",
                   "nome dell'azienda", "azienda",
                   "nazwa firmy", "firma", "назва компанії", "компанія", "название компании", "компания",
                   "организация"),
    "trade_name": ("trade name", "trading name", "trading as", "doing business as", "DBA", "brand name", "store name",
                   "shop name", "display name", "Handelsname", "Shopname", "nom commercial", "enseigne",
                   "nombre comercial",
                   "nome commerciale", "insegna", "nazwa handlowa", "nazwa sklepu", "торгова назва", "назва магазину",
                   "торговое название", "название магазина"),
    "entity_type": ("entity type", "business type", "company type", "type of business", "legal form",
                    "legal structure",
                    "business structure", "Rechtsform", "Unternehmensform", "forme juridique", "statut juridique",
                    "forma jurídica", "tipo de empresa", "forma giuridica", "tipo di azienda", "forma prawna",
                    "rodzaj firmy",
                    "форма власності", "організаційно-правова форма", "тип компанії", "форма собственности",
                    "организационно-правовая форма", "тип компании"),
    "country": ("country", "Land", "pays", "país", "paese", "nazione", "kraj", "країна", "страна"),
    "registration_number": ("registration number", "company number", "registration no", "register number",
                            "business number",
                            "Handelsregisternummer", "Registernummer", "HRB", "SIREN", "SIRET",
                            "numéro d'immatriculation",
                            "número de registro", "numero di registrazione", "REA", "numer rejestrowy", "KRS",
                            "REGON",
                            "реєстраційний номер", "ЄДРПОУ", "регистрационный номер", "ОГРН"),
    "formation_date": ("formation date", "date of formation", "date of incorporation", "incorporation date",
                       "date established",
                       "founded", "registration date", "Gründungsdatum", "date de création", "date d'immatriculation",
                       "fecha de constitución", "data di costituzione", "data założenia", "data rejestracji",
                       "дата реєстрації",
                       "дата заснування", "дата регистрации", "дата основания"),
    "website": ("website", "web site", "site url", "store url", "homepage", "URL", "Webseite", "Internetseite",
                "site web",
                "sitio web", "página web", "sito web", "strona internetowa", "strona www", "вебсайт", "веб-сайт",
                "сайт"),
    "address_line1": ("address", "street", "address line 1", "Straße", "Adresse", "Anschrift", "adresse", "rue",
                      "dirección",
                      "calle", "indirizzo", "via", "adres", "ulica", "адреса", "вулиця", "адрес", "улица"),
    "address_line2": ("address line 2", "apartment", "suite", "unit", "building", "floor", "Adresszusatz",
                      "Stockwerk",
                      "complément d'adresse", "appartement", "piso", "apartamento", "interno", "scala",
                      "numer lokalu",
                      "mieszkanie", "квартира", "офіс", "офис"),
    "city": ("city", "town", "locality", "Stadt", "Ort", "ville", "commune", "ciudad", "localidad", "città",
             "comune", "miasto",
             "miejscowość", "місто", "город"),
    "region": ("state", "province", "region", "county", "Bundesland", "Kanton", "région", "département",
               "provincia", "estado",
               "comunidad autónoma", "regione", "województwo", "область", "регион", "штат"),
    "postal_code": ("postal code", "post code", "postcode", "zip", "zip code", "zipcode", "Postleitzahl", "PLZ",
                    "code postal",
                    "código postal", "CAP", "kod pocztowy", "поштовий індекс", "індекс", "почтовый индекс", "индекс"),
    "vat_id": ("VAT", "vat number", "vat id", "vat registration", "USt-IdNr", "Umsatzsteuer", "Umsatzsteuer-ID",
               "TVA",
               "numéro de tva", "NIF IVA", "IVA", "partita iva", "NIP UE", "numer vat", "VAT UE",
               "номер платника пдв", "ПДВ",
               "НДС"),
    "nationality": ("nationality", "citizenship", "citizen of", "Staatsangehörigkeit", "Nationalität",
                    "Staatsbürgerschaft",
                    "nationalité", "citoyenneté", "nacionalidad", "ciudadanía", "nazionalità", "cittadinanza",
                    "obywatelstwo", "narodowość", "громадянство", "гражданство"),
}
for _k in ("line1", "line2", "city", "region", "postal_code", "country"):
    FIELD_WORDS[f"home_{_k}"] = FIELD_WORDS[{"line1": "address_line1", "line2": "address_line2"}.get(_k, _k)]
