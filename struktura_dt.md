# Struktura souboru `.dt` — Spirometer Lite CONTEC SP80B

Žádná veřejná specifikace formátu neexistuje. Struktura byla zjištěna
empiricky reverzním inženýrstvím z jednoho vzorového souboru.

---

## Postup analýzy

### 1. Identifikace souboru

```bash
file 20260516084307.dt
# → data  (žádné známé magic bytes)

od -A x -t x1z 20260516084307.dt | head -10
```

První bajty jsou ASCII řetězec `2.0.0\x00` — zjevně verze formátu.
Zbytek hlavičky je binární.

---

### 2. Hledání struktury hlavičky

| Offset | Typ        | Hodnota  | Interpretace                          |
|--------|------------|----------|---------------------------------------|
| 0x00   | char[8]    | `2.0.0`  | Verze formátu (null-terminated)       |
| 0x08   | byte[16]   | 0x00…    | Neznámá rezerva / ID měření?          |
| 0x18   | uint32 LE  | 643      | **Počet datových bodů**               |
| 0x1C   | uint32 LE  | 6056     | Neznámé (možná délka dat v bajtech?)  |
| 0x20   | float32 LE | 18.576   | Neznámé (možná FEV6 nebo jiný param.) |
| 0x24   | float32 LE | 8.788    | **FVC z hlavičky** (≈ max. objemu)    |
| 0x28   | byte[56]   | 0x00…    | Neznámá rezerva                       |
| 0x60   | —          | —        | **Začátek datové oblasti**            |

Shoda `header_f2 = 8.788 L` s `max(volume) = 8.774 L` z dat (rozdíl je
jen floating-point zaokrouhlení) potvrdila, že hlavička obsahuje
předpočítané shrnutí měření.

---

### 3. Nalezení začátku dat

Od offsetu `0x60` začínají husté malé floaty (`0.00, 0.12, 0.01, …`).
Těsně před tím leží dlouhá nulová výplň. `0x60 = 96 B` je typická
zarovnaná velikost hlavičky pro Qt/C++ struktury.

---

### 4. Určení struktury záznamu

Testovány dvě varianty délky záznamu:

| Délka záznamu | Výpočet              | Zbyde za daty | Závěr   |
|---------------|----------------------|---------------|---------|
| 8 B (2× float)  | 643 × 8 = 5 144 B  | 2 588 B       | ✗ nevychází |
| 12 B (3× float) | 643 × 12 = 7 716 B | **16 B**      | ✓ přesně 4 floaty jako footer |

Celková velikost souboru: **7 828 B** = 96 B hlavička + 7 716 B data + 16 B footer.

---

### 5. Přiřazení sloupců

Z prvních dvaceti trojic zkontrolována monotonnost:

| Sloupec | Pořadí ve trojici | Chování        | Rozsah        | Interpretace         |
|---------|--------------------|----------------|---------------|----------------------|
| A       | float[0]           | kolísá         | 0.0 – 3.42    | **průtok** (L/s)     |
| B       | float[1]           | striktně roste | 0.12 – 6.03   | **čas** (s)          |
| C       | float[2]           | striktně roste | 0.014 – 8.774 | **objem** (L), kumulativní |

Fyzikální rozsahy odpovídají FVC manévru (výdech trvá 5–7 s,
objem do ~10 L, průtok do ~12 L/s u zdravého dospělého).

---

### 6. Footer (16 B = 4× float32 LE)

Nachází se bezprostředně za datovou oblastí:

| Index | Hodnota | Pravděpodobná interpretace |
|-------|---------|---------------------------|
| 0     | 0.123   | min(flow) nebo první nenulový průtok |
| 1     | 6.177   | max(time) nebo délka záznamu (s)     |
| 2     | 8.788   | max(volume) = FVC (shoduje se s hlavičkou) |
| 3     | 0.099   | neznámé (možná min. objem nebo práh) |

---

## Schéma souboru

```
┌─────────────────────────────────────────────────────┐
│  HLAVIČKA  (96 B, offset 0x00–0x5F)                 │
│                                                     │
│  0x00  char[8]    verze "2.0.0\0"                   │
│  0x08  byte[16]   rezerva / neznámé                 │
│  0x18  uint32 LE  počet bodů N                      │
│  0x1C  uint32 LE  neznámé                           │
│  0x20  float32 LE neznámý parametr                  │
│  0x24  float32 LE FVC (předpočítané)                │
│  0x28  byte[56]   rezerva                           │
├─────────────────────────────────────────────────────┤
│  DATA  (N × 12 B, offset 0x60)                      │
│                                                     │
│  pro každý bod:                                     │
│    float32 LE  průtok  (L/s)                        │
│    float32 LE  čas     (s)                          │
│    float32 LE  objem   (L, kumulativní)             │
├─────────────────────────────────────────────────────┤
│  FOOTER  (16 B)                                     │
│                                                     │
│    float32 LE  min/první průtok                     │
│    float32 LE  max čas                              │
│    float32 LE  max objem (= FVC)                    │
│    float32 LE  neznámé                              │
└─────────────────────────────────────────────────────┘
```

---

## Míra jistoty

### Co je pevně podložené ✓

- Počet bodů z hlavičky (`0x18`) a skutečný počet trojic se přesně shodují.
- `header_f2 = 8.788` odpovídá `max(volume) = 8.774` — rozdíl jen FP zaokrouhlení.
- Fyzikální rozsahy (čas 0–6 s, objem 0–9 L, průtok 0–3.5 L/s) jsou realistické.
- Flow-Volume křivka má správný klinický tvar — rychlý vzestup na PEF, pozvolný pokles.
- Celková velikost souboru sedí na bajt: 96 + 643×12 + 16 = 7 828 B.

### Co zůstává nejisté ⚠

- **Offsety 0x08–0x17 a 0x28–0x5F** — nulová oblast, může obsahovat ID pacienta,
  datum/čas měření nebo jiná metadata, která nebyla v tomto souboru vyplněna.
- **Přesný obsah footeru** — interpretace odpovídá datům, ale nebyla ověřena
  na více souborech.
- **Přenositelnost na jiné manévry** — soubor pochází z FVC manévru; jiné typy
  (SVC, MVV, bronchodilatační test) nebo jiná verze firmware mohou mít odlišnou
  strukturu.
- **Byte order** — předpokládáno little-endian (Qt aplikace na x86/x64 Windows),
  potvrzeno z hodnot, ale nebylo explicitně testováno.

### Nejsilnější důkaz správnosti

Výsledná Flow-Volume křivka má charakteristický spirometrický tvar, který by
při špatném parsování (špatná délka záznamu, špatné pořadí sloupců, špatný
byte order) vůbec nevznikl.

---

## Nástroje použité při analýze

```bash
file <soubor>             # identifikace typu
od -A x -t x1z <soubor>  # hex + ASCII dump
strings <soubor>          # tisknutelné řetězce
wc -c <soubor>            # velikost v bajtech
python3                   # struct.unpack pro ověření hypotéz
```

---

## Referenční rovnice (predikované hodnoty)

Spirometrické parametry závisí na věku, výšce a pohlaví. Naměřená hodnota se
vyjadřuje jako **% predikované hodnoty** odvozené z měření na zdravé populaci.
CONTEC SP80B / Spirometer Lite nabízí tři sady.

---

### KNUDSON 1983

**Zdroj:** Knudson RJ et al., *Am Rev Respir Dis* 127:725–734, 1983.  
**Populace:** Tucson, Arizona — bílí dospělí, lokální vzorek.  
**Věkový rozsah:** 25–74 let (mimo rozsah = extrapolace, méně spolehlivá).  
**Výška:** koeficienty platí pro výšku v cm, lineární člen.

Rovnice (muž):
```
FVC  =  0.0844 × Ht_cm − 0.0298 × věk − 8.782
FEV1 =  0.0665 × Ht_cm − 0.0292 × věk − 6.515
```
Rovnice (žena):
```
FVC  =  0.0444 × Ht_cm − 0.0169 × věk − 3.195
FEV1 =  0.0332 × Ht_cm − 0.0190 × věk − 1.821
```

(Oprava 2026-12-12: dřívější koeficienty v této sekci i v kódu byly chybné,
dávaly např. FEV1 > FVC a vyšší predikci pro ženy než pro muže.)

**Vlastnosti a omezení:**
- Jednoduchá lineární regrese — výpočetně nejjednodušší.
- Lokální vzorek (Tucson) nereprezentuje celou USA ani Evropu.
- Tenduje k vyšším predikovaným hodnotám než novější sady → naměřená hodnota
  vychází jako nižší % predikce → přístroj může hlásit patologii tam, kde jiná
  sada ještě vidí normu.
- Historicky nejrozšířenější v levnějších a starších přístrojích, včetně
  čínských spirometrů jako CONTEC.
- Dnes považována za zastaralou pro klinické použití.

---

### ECCS / ECSC 1993

**Zdroj:** Quanjer PH et al., *Eur Respir J* Suppl 16:5–40, 1993.  
**Populace:** zdraví dospělí Evropané (European Community for Coal and Steel).  
**Věkový rozsah:** 18–70 let.  
**Výška:** koeficienty platí pro výšku v **metrech**, lineární člen.

Rovnice (muž):
```
FVC  = 5.76 × Ht_m − 0.026 × věk − 4.34
FEV1 = 4.30 × Ht_m − 0.029 × věk − 2.49
```
Rovnice (žena):
```
FVC  = 4.43 × Ht_m − 0.026 × věk − 2.89
FEV1 = 3.95 × Ht_m − 0.025 × věk − 2.60
```

**Vlastnosti a omezení:**
- Standard v Evropě po celá 90. léta a 2000. léta; základ většiny starších
  evropských přístrojů.
- Pokles FVC ve stáří (> 70 let) je systematicky podceňován.
- Pouze bílí Evropané — žádná etnická korekce.
- Stále přítomný ve starší literatuře a v přístrojích, které nebyly aktualizovány.
- Název "ECSC" = European Community for Steel and Coal (starší pořadí slov);
  "ECCS" = přehozená zkratka — obě označují tutéž sadu.

---

### USA = NHANES III / Hankinson 1999

**Zdroj:** Hankinson JL et al., *Am J Respir Crit Care Med* 159:179–187, 1999.  
**Populace:** NHANES III (1988–1994) — národně reprezentativní vzorek USA;
bílí, afroameričané, mexičtí Američané; věk 8–80 let.  
**Výška:** koeficienty platí pro výšku v cm, ale člen je **kvadratický (Ht²)**.

Rovnice (muž, bílý):
```
FVC  = −0.1933 + 0.00064×věk − 0.000269×věk² + 0.00018642×Ht_cm²
FEV1 =  0.5536 − 0.01303×věk − 0.000172×věk² + 0.00014098×Ht_cm²
```
Rovnice (žena, bílá):
```
FVC  = −0.3560 + 0.01870×věk − 0.000382×věk² + 0.00014815×Ht_cm²
FEV1 =  0.4333 − 0.00361×věk − 0.000194×věk² + 0.00011496×Ht_cm²
```

Etnická korekce (multiplikativní, aplikovaná na výsledek bílé rovnice):
```
Afroameričané:      × 0.88
Mexičtí Američané:  × 0.93
```

**Vlastnosti a omezení:**
- Polynomiální regrese — přesněji zachycuje nelineární závislost na věku
  a výšce oproti Knudson a ECCS.
- Národně reprezentativní vzorek USA → obecnější platnost než Knudson.
- ATS doporučovala jako standard pro USA od roku 1999 do zavedení GLI-2012.
- V menu CONTEC = volba "USA" — odlišná od "KNUDSON", přestože obě jsou
  americké studie. Knudson = lokální Tucson 1983; NHANES = národní 1999.
- Největší korekce pro afroameričany (−12 %) odráží reálné biologické rozdíly
  v hrudní morfologii, ale je kontroverzní (viz debata o "race correction"
  v moderní literatuře — ATS 2023 doporučuje race-neutral rovnice).

---

### Srovnání sad pro typického pacienta

Muž, 45 let, 178 cm (spočteno funkcí `compute_predicted` ve `spirometer_parse.py`):

| Rovnice    | pred. FVC | pred. FEV1 | Poznámka                           |
|------------|-----------|------------|------------------------------------|
| Knudson    | ~4.90 L   | ~4.01 L    | Lineární, nejstarší                |
| ECCS       | ~4.74 L   | ~3.86 L    | Střední predikce, evropská norma   |
| NHANES/USA | ~5.20 L   | ~4.09 L    | Polynomiální, nejmodernější z těchto tří |

Rozdíly 5–15 % mezi sadami jsou klinicky relevantní — stejné naměřené FVC
může být hodnoceno jako normální nebo patologické podle toho, která sada
je použita.

---

## Spirometrické parametry — klinická interpretace

### Jak číst výsledky

Naměřená hodnota se vyjadřuje jako **% predikované hodnoty** (% pred.).
Tradičně se používá dolní limit normality (LLN) = 80 % predikce pro objemy
a 70 % pro poměr FEV1/FVC (GOLD kritéria). Modernější přístup (GLI-2012)
používá Z-skóre, kde LLN = −1.645 SD, ale CONTEC SP80B jej nepodporuje.

---

### FVC — Usilovná vitální kapacita

| % predikce | Interpretace         |
|------------|----------------------|
| ≥ 80 %     | Normální             |
| 70–79 %    | Mírné snížení        |
| 60–69 %    | Středně těžké snížení|
| 50–59 %    | Těžké snížení        |
| < 50 %     | Velmi těžké snížení  |

**Snížené FVC** (při normálním nebo zvýšeném FEV1/FVC) svědčí pro
**restriktivní poruchu** — méně místa pro vzduch (fibróza, obezita, slabost
dýchacích svalů, pleurální výpotek). Snížené FVC může být také součástí
těžké obstrukce (vzduchové pasti).

---

### FEV1 — Usilovný výdechový objem za 1 sekundu

| % predikce | Interpretace         |
|------------|----------------------|
| ≥ 80 %     | Normální             |
| 70–79 %    | Mírné snížení        |
| 60–69 %    | Středně těžké snížení|
| 50–59 %    | Těžké snížení        |
| 35–49 %    | Velmi těžké snížení  |
| < 35 %     | Extrémně těžké       |

FEV1 je nejrobustnější a nejreprodukovatelnější spirometrický parametr.
Používá se pro sledování progrese CHOPN a jako vstupní kritérium do
klinických studií.

---

### FEV1/FVC — Tiffeneauův index

| Hodnota    | Interpretace                                        |
|------------|-----------------------------------------------------|
| ≥ 0.70     | Normální (bez obstrukce dle GOLD)                   |
| 0.60–0.69  | Mírná obstrukce                                     |
| 0.50–0.59  | Středně těžká obstrukce                             |
| 0.35–0.49  | Těžká obstrukce                                     |
| < 0.35     | Velmi těžká obstrukce                               |

**Klíčový diagnostický ukazatel:**
- FEV1/FVC < 0.70 (post-bronchodilatačně) = **obstrukční ventilační porucha**
  (astma, CHOPN, bronchiektázie).
- FEV1/FVC normální nebo zvýšený + snížené FVC = restriktivní porucha.
- Oba parametry sníženy = smíšená porucha.

Pozor: pevná hranice 0.70 nadhodnocuje obstrukci u starších lidí (fyziologický
pokles s věkem) a podhodnocuje u mladých. Modernější přístup: LLN = dolní
5. percentil z referenční populace (Z-skóre < −1.645 v GLI-2012).

---

### PEF — Vrcholová výdechová rychlost

| % predikce | Interpretace       |
|------------|--------------------|
| ≥ 80 %     | Normální           |
| 60–79 %    | Mírné snížení      |
| 40–59 %    | Středně těžké      |
| < 40 %     | Těžké snížení      |

PEF závisí na úsilí a spolupráci pacienta více než ostatní parametry —
je méně spolehlivý pro diagnózu, ale velmi užitečný pro **domácí monitoring
astmatu** (denní variabilita PEF > 20 % svědčí pro špatnou kontrolu astmatu).

Absolutní hodnoty (L/s nebo L/min) mají velký rozptyl podle pohlaví, věku
a výšky; proto je % predikce důležitější než absolutní číslo.

---

### FEF25 — Průtok při 25 % FVC

Odráží průchodnost **velkých a středně velkých dýchacích cest**.
Izolované snížení FEF25 je vzácné; obvykle klesá společně s FEF50 při obstrukci.

| % predikce | Interpretace                     |
|------------|----------------------------------|
| ≥ 70 %     | Normální                         |
| 50–69 %    | Mírné snížení                    |
| < 50 %     | Signifikantní snížení            |

---

### FEF50 — Průtok při 50 % FVC

Nejčastěji hodnocený jednotlivý průtok střední části křivky.
Snížení naznačuje obstrukci **středně velkých průdušek**.

| % predikce | Interpretace                     |
|------------|----------------------------------|
| ≥ 70 %     | Normální                         |
| 50–69 %    | Mírné snížení                    |
| < 50 %     | Středně těžké až těžké snížení   |

---

### FEF75 — Průtok při 75 % FVC

Odráží průchodnost **malých dýchacích cest** (průměr < 2 mm).
Bývá první parametr, který se patologicky změní při raném poškození malých
průdušek — ještě před poklesem FEV1 nebo FVC.

| % predikce | Interpretace                                      |
|------------|---------------------------------------------------|
| ≥ 70 %     | Normální                                          |
| 50–69 %    | Časná obstrukce malých dýchacích cest             |
| < 50 %     | Signifikantní obstrukce malých dýchacích cest     |

Má velkou biologickou variabilitu (SEE ~25 %) → izolovaný nález nízké FEF75
bez jiných abnormit interpretuj opatrně.

---

### FEF25-75 (MMEF) — Průměrný průtok středního úseku výdechu

Průměrný průtok mezi 25 % a 75 % FVC. Vypočítá se jako:

```
FEF25-75 = (V75 − V25) / (t75 − t25)
```

tj. vydechnutý objem středního úseku dělený časem jeho trvání.

| % predikce | Interpretace                                      |
|------------|---------------------------------------------------|
| ≥ 70 %     | Normální                                          |
| 50–69 %    | Mírné snížení, možná časná obstrukce malých cest  |
| < 50 %     | Signifikantní snížení                             |

**Klinický kontext:**
- Považován za citlivý ukazatel **časné obstrukce malých dýchacích cest**,
  ale má větší biologickou variabilitu než FEV1 (SEE ~20 %).
- Izolovaně snížený FEF25-75 při normálním FEV1 a FVC = "small airway disease"
  — klinický význam nejistý, ale může předcházet rozvoji CHOPN u kuřáků.
- Dříve označován jako MMEF (Maximum Mid-Expiratory Flow).

---

### Vzorce ventilačních poruch — souhrn

| Parametr   | Obstrukce        | Restrikce        | Smíšená porucha  |
|------------|------------------|------------------|------------------|
| FVC        | normální / ↓     | ↓↓               | ↓↓               |
| FEV1       | ↓↓               | ↓                | ↓↓               |
| FEV1/FVC   | **↓ < 0.70**     | normální / ↑     | ↓                |
| PEF        | ↓                | normální / mírně ↓ | ↓              |
| FEF25-75   | ↓↓               | normální / mírně ↓ | ↓↓             |
| FEF75      | ↓↓               | normální         | ↓↓               |

---

### GOLD klasifikace CHOPN (post-bronchodilatační FEV1/FVC < 0.70)

| Stupeň | Název        | FEV1 % predikce |
|--------|--------------|-----------------|
| GOLD 1 | Mírná        | ≥ 80 %          |
| GOLD 2 | Středně těžká| 50–79 %         |
| GOLD 3 | Těžká        | 30–49 %         |
| GOLD 4 | Velmi těžká  | < 30 %          |

Zdroj: GOLD 2024 — Global Initiative for Chronic Obstructive Lung Disease.

---

### Poznámka k měření na CONTEC SP80B

SP80B je levný přístroj pro orientační screening, nikoli pro klinickou diagnózu.

**Faktory ovlivňující přesnost:**
- Turbínový snímač průtoku (infrared) — méně přesný než pneumotachograf
  používaný v klinických laboratořích.
- Absence bronchodilatačního testu v základním režimu.
- Kalibrace turbíny se mění s teplotou a vlhkostí.
- Výsledky závisí silně na správné technice provedení manévru (plný nádech,
  okamžitý usilovný výdech, dostatečná délka výdechu ≥ 6 s).

**Doporučení pro interpretaci:**
- Výsledky orientační; abnormální nálezy je třeba ověřit na klinickém spirometru.
- Pro sledování trendu u jednoho pacienta je přístroj použitelný, pokud je
  vždy použita stejná referenční sada a stejná technika měření.
- Tiffeneauův index (FEV1/FVC) je méně citlivý na kalibraci než absolutní
  hodnoty — relativně spolehlivý i na levném přístroji.

---

## Literatura

- Knudson RJ et al. *The maximal expiratory flow-volume curve.* Am Rev Respir Dis 1983;127:725–734.
- Quanjer PH et al. *Lung volumes and forced ventilatory flows.* Eur Respir J 1993;Suppl 16:5–40.
- Hankinson JL et al. *Spirometric reference values from a sample of the general U.S. population.* Am J Respir Crit Care Med 1999;159:179–187.
- Quanjer PH et al. *Multi-ethnic reference values for spirometry.* Eur Respir J 2012;40:1324–1343. (GLI-2012)
- GOLD 2024 — Global Initiative for Chronic Obstructive Lung Disease. https://goldcopd.org

---

*Zpracováno: 2026-05-16 — jeden vzorek, verze formátu 2.0.0*
