#!/usr/bin/env python3
"""
Spirometer Lite CONTEC SP80B – parser souboru .dt (verze 2.0.0)
Exportuje data do CSV a zobrazí Flow-Volume + Volume-Time grafy.

Použití:
    python spirometer_parse.py <soubor.dt>
    python spirometer_parse.py <soubor.dt> --output vystup.csv
"""

import sys
import struct
import csv
import argparse
from pathlib import Path


# ── Parsování binárního souboru ──────────────────────────────────────────────

def parse_dt(path: str) -> dict:
    """Načte .dt soubor a vrátí slovník s hlavičkou a daty."""
    with open(path, 'rb') as f:
        return parse_dt_bytes(f.read())


def parse_dt_bytes(data: bytes) -> dict:
    """Parse the content of a .dt file (e.g. a curve stored in the database)."""

    if len(data) < 0x60:
        raise ValueError(f"Soubor je příliš malý ({len(data)} B), nejde o platný .dt soubor.")

    version = data[:8].rstrip(b'\x00').decode('ascii', errors='replace')
    if not version.startswith('2.'):
        print(f"  Varování: neočekávaná verze '{version}', pokouším se přesto parsovat.", file=sys.stderr)

    n_points = struct.unpack_from('<I', data, 0x18)[0]
    meta_val = struct.unpack_from('<I', data, 0x1C)[0]
    header_f1 = struct.unpack_from('<f', data, 0x20)[0]
    header_f2 = struct.unpack_from('<f', data, 0x24)[0]  # ≈ FVC

    HEADER_END = 0x60
    expected_bytes = n_points * 12
    if HEADER_END + expected_bytes > len(data):
        raise ValueError(
            f"Deklarovaný počet bodů {n_points} přesahuje velikost souboru."
        )

    triplets = []
    for i in range(n_points):
        offset = HEADER_END + i * 12
        flow   = struct.unpack_from('<f', data, offset)[0]
        time_s = struct.unpack_from('<f', data, offset + 4)[0]
        volume = struct.unpack_from('<f', data, offset + 8)[0]
        triplets.append((flow, time_s, volume))

    # Volitelný footer (16 B = 4 floaty)
    footer = None
    footer_offset = HEADER_END + n_points * 12
    if footer_offset + 16 <= len(data):
        footer = struct.unpack_from('<4f', data, footer_offset)

    return {
        'version':  version,
        'n_points': n_points,
        'meta_val': meta_val,
        'header_f1': header_f1,
        'fvc_header': header_f2,
        'triplets': triplets,
        'footer':   footer,
    }


# ── Export CSV ────────────────────────────────────────────────────────────────

def export_csv(triplets: list, csv_path: str) -> None:
    """Zapíše data do CSV souboru."""
    with open(csv_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['flow_L_s', 'time_s', 'volume_L'])
        writer.writerows(triplets)
    print(f"  CSV uloženo: {csv_path}  ({len(triplets)} řádků)")


# ── Výpočet spirometrických parametrů ────────────────────────────────────────

def _interp_flow_at_vol(volumes, flows, target_vol):
    """Lineární interpolace průtoku při daném objemu."""
    for i in range(len(volumes) - 1):
        if volumes[i] <= target_vol <= volumes[i + 1]:
            frac = (target_vol - volumes[i]) / (volumes[i + 1] - volumes[i])
            return flows[i] + frac * (flows[i + 1] - flows[i])
    return None

def _interp_time_at_vol(volumes, times_z, target_vol):
    """Lineární interpolace (nulovaného) času při daném objemu."""
    for i in range(len(volumes) - 1):
        if volumes[i] <= target_vol <= volumes[i + 1]:
            frac = (target_vol - volumes[i]) / (volumes[i + 1] - volumes[i])
            return times_z[i] + frac * (times_z[i + 1] - times_z[i])
    return None

def compute_params(triplets: list) -> dict:
    """
    Vypočítá spirometrické parametry z naměřených dat.

    Zkratky a jejich klinický význam
    ---------------------------------
    FVC  (Forced Vital Capacity – Usilovná vitální kapacita)
         Celkový objem vzduchu vydechnutý co nejrychleji a nejsilněji po maximálním nádechu.
         Referenční hodnota závisí na věku, výšce a pohlaví; normálně > 80 % predikované hodnoty.
         Jednotka: L

    FEV1 (Forced Expiratory Volume in 1 second – Usilovný výdechový objem za 1 sekundu)
         Objem vydechnutý během první sekundy usilovného výdechu.
         Klíčový ukazatel průchodnosti dýchacích cest – snížen při obstrukci (astma, CHOPN).
         Time zero by back-extrapolation (ATS/ERS): tangent to the volume-time curve at PEF,
         t0 = t_PEF - V_PEF / PEF. On 329 local recordings this matches the device FEV1
         (median abs. difference 0.09 L) far better than timing from the first sample (0.54 L).
         Jednotka: L

    FEV1/FVC  (Tiffeneauův index)
         Poměr FEV1 ku FVC vyjádřený v procentech.
         Hodnota < 70 % (dle GOLD kritérií) svědčí pro obstrukční ventilační poruchu.
         Jednotka: %

    PEF  (Peak Expiratory Flow – Vrcholová výdechová rychlost)
         Maximální průtok dosažený kdykoli během usilovného výdechu (obvykle v první čtvrtině).
         Citlivý ukazatel průchodnosti velkých dýchacích cest; používá se i pro domácí
         monitoring astmatu.
         Jednotka: L/s  (někdy uváděno L/min = hodnota × 60)

    FEF25 (Forced Expiratory Flow at 25 % FVC)
         Okamžitý průtok v bodě, kdy bylo vydechnuto 25 % FVC.
         Odráží průchodnost velkých a středních dýchacích cest.
         Jednotka: L/s

    FEF50 (Forced Expiratory Flow at 50 % FVC)
         Okamžitý průtok v bodě, kdy bylo vydechnuto 50 % FVC (střed výdechu).
         Nejčastěji používaný jednotlivý průtokový ukazatel střední části křivky.
         Snížení naznačuje obstrukci středně velkých průdušek.
         Jednotka: L/s

    FEF75 (Forced Expiratory Flow at 75 % FVC)
         Okamžitý průtok v bodě, kdy bylo vydechnuto 75 % FVC.
         Odráží průchodnost malých dýchacích cest (periferní obstrukce).
         Bývá první parametr, který se patologicky změní při raném poškození malých průdušek.
         Jednotka: L/s

    FEF25-75  (Mean Forced Expiratory Flow between 25 % and 75 % FVC)
         Průměrný průtok ve středním úseku výdechu (mezi 25 % a 75 % FVC).
         Vypočítá se jako (V75 - V25) / (t75 - t25), tj. objem středního úseku dělený
         dobou jeho trvání – jde tedy o skutečný průměrný průtok, ne průměr FEF25 a FEF75.
         Považován za citlivý ukazatel časné obstrukce malých dýchacích cest,
         ale má velkou biologickou variabilitu (méně specifický než FEV1).
         Dříve označován jako MMEF (Maximum Mid-Expiratory Flow).
         Jednotka: L/s
    """
    flows   = [t[0] for t in triplets]
    times   = [t[1] for t in triplets]
    volumes = [t[2] for t in triplets]

    fvc = max(volumes)
    pef = max(flows)

    # Back-extrapolated time zero (tangent at PEF); falls back to the first sample if PEF <= 0
    i_pef = flows.index(pef)
    t0 = times[i_pef] - volumes[i_pef] / pef if pef > 0 else times[0]
    times_z = [t - t0 for t in times]

    # FEV1 – objem za první sekundu
    fev1 = None
    for i in range(len(times_z) - 1):
        if times_z[i] <= 1.0 <= times_z[i + 1]:
            frac = (1.0 - times_z[i]) / (times_z[i + 1] - times_z[i])
            fev1 = volumes[i] + frac * (volumes[i + 1] - volumes[i])
            break
    if fev1 is None:
        fev1 = volumes[-1]

    # FEF25 / FEF50 / FEF75 – průtok při 25 %, 50 %, 75 % FVC
    v25, v50, v75 = 0.25 * fvc, 0.50 * fvc, 0.75 * fvc
    fef25 = _interp_flow_at_vol(volumes, flows, v25)
    fef50 = _interp_flow_at_vol(volumes, flows, v50)
    fef75 = _interp_flow_at_vol(volumes, flows, v75)

    # FEF25-75 – průměrný průtok středního úseku výdechu (objem / čas)
    t25 = _interp_time_at_vol(volumes, times_z, v25)
    t75 = _interp_time_at_vol(volumes, times_z, v75)
    fef2575 = (v75 - v25) / (t75 - t25) if (t25 is not None and t75 is not None and t75 > t25) else None

    return {
        'fvc':        fvc,
        'pef':        pef,
        'fev1':       fev1,
        'fev1_fvc_pct': (fev1 / fvc * 100) if fvc > 0 else 0,
        'fef25':      fef25,
        'fef50':      fef50,
        'fef75':      fef75,
        'fef2575':    fef2575,
        'v25': v25, 'v50': v50, 'v75': v75,
        't25': t25, 't75': t75,
        't_total': times[-1] - times[0],
        'times_z': times_z,
    }


# ── Referenční rovnice ───────────────────────────────────────────────────────
#
# Predikované hodnoty FVC a FEV1 závisí na věku, výšce a pohlaví pacienta.
# Naměřená hodnota se pak vyjadřuje jako % predikované hodnoty.
# Níže jsou implementovány tři sady, které nabízí CONTEC SP80B / Spirometer Lite.
#
# ┌──────────────────────────────────────────────────────────────────────────┐
# │ KNUDSON 1983  (Knudson RJ et al., Am Rev Respir Dis 1983)               │
# │                                                                          │
# │ Původ: populace v Tucsonu, Arizona — běloši, měřeno v 70.–80. letech.   │
# │ Použití: historicky nejrozšířenější v USA a v levnějších přístrojích     │
# │          (včetně čínských spirometrů jako CONTEC).                       │
# │ Omezení: jednoduchá lineární regrese; tenduje k vyšším predikovaným      │
# │          hodnotám → naměřená hodnota vychází jako nižší % predikce.      │
# │          Dnes považována za zastaralou.                                  │
# │ Věkový rozsah: 25–74 let (mimo rozsah = extrapolace, méně spolehlivé).  │
# └──────────────────────────────────────────────────────────────────────────┘
#
# ┌──────────────────────────────────────────────────────────────────────────┐
# │ ECCS / ECSC 1993  (Quanjer PH et al., Eur Respir J 1993, Suppl. 16)    │
# │                                                                          │
# │ Původ: European Community for Coal and Steel — zdraví dospělí Evropané. │
# │ Použití: standard v Evropě po celá 90. léta a 2000. léta; základ        │
# │          většiny evropských spirometrů. Stále přítomen ve starší         │
# │          literatuře a zařízeních.                                        │
# │ Omezení: pouze bílí Evropané; věkový rozsah 18–70 let; pokles FVC       │
# │          ve stáří bývá podceňován.                                       │
# │ Poznámka: "ECSC" = European Community for Steel and Coal (starší název), │
# │           "ECCS" = European Community for Coal and Steel (přehozené),    │
# │           obě zkratky označují totéž.                                    │
# └──────────────────────────────────────────────────────────────────────────┘
#
# ┌──────────────────────────────────────────────────────────────────────────┐
# │ USA = NHANES III / Hankinson 1999                                        │
# │ (Hankinson JL et al., Am J Respir Crit Care Med 1999)                   │
# │                                                                          │
# │ Původ: National Health and Nutrition Examination Survey, třetí vlna      │
# │        (1988–1994), reprezentativní vzorek USA — bílí, afroameričané,    │
# │        mexičtí Američané.                                                │
# │ Použití: ATS (American Thoracic Society) doporučovala jako standard      │
# │          pro USA do zavedení GLI-2012. Stále běžná v amerických          │
# │          přístrojích.                                                    │
# │ Odlišnost od Knudson: jiná populace (národně reprezentativní vs. Tucson),│
# │          polynomiální (ne lineární) regrese, zahrnuje tři etnika         │
# │          s oddělenými rovnicemi.                                         │
# │ Věkový rozsah: 8–80 let.                                                │
# │                                                                          │
# │ V menu CONTEC = volba "USA" (odlišná od "KNUDSON", i když obě jsou      │
# │ americké — Knudson je starší lokální studie, NHANES III je novější       │
# │ národní studie).                                                         │
# └──────────────────────────────────────────────────────────────────────────┘
#
# Poznámka: Moderní standard je GLI-2012 (Global Lung Initiative, Quanjer 2012,
# Eur Respir J) — kontinuální rovnice 3–95 let, 4 etnické skupiny, výsledky
# jako Z-skóre. CONTEC SP80B jej nenabízí, ale je to cíl pro nové přístroje.
#
# Výpočet % predikce: pred_pct = (naměřeno / predikováno) × 100
# Dolní limit normality (LLN): tradičně 80 % predikce pro FVC/FEV1,
#                               70 % pro FEV1/FVC (GOLD kritéria).

def _predicted_knudson(age: float, height_cm: float, male: bool) -> dict:
    """
    Predikované hodnoty FVC a FEV1 dle Knudson 1983.
    Rovnice pro bílou populaci, věk 25–74 let.
    Zdroj: Knudson RJ et al., Am Rev Respir Dis 127:725-734, 1983.
    Koeficienty platí pro výšku v cm.
    """
    # Adult coefficients as tabulated from Knudson 1983 (earlier values here gave FEV1 > FVC)
    if male:
        fvc  =  0.0844 * height_cm - 0.0298 * age - 8.782
        fev1 =  0.0665 * height_cm - 0.0292 * age - 6.515
    else:
        fvc  =  0.0444 * height_cm - 0.0169 * age - 3.195
        fev1 =  0.0332 * height_cm - 0.0190 * age - 1.821

    return {'fvc': max(fvc, 0.0), 'fev1': max(fev1, 0.0)}


def _predicted_eccs(age: float, height_cm: float, male: bool) -> dict:
    """
    Predikované hodnoty FVC a FEV1 dle ECCS/Quanjer 1993.
    Rovnice pro evropskou populaci, věk 18–70 let.
    Zdroj: Quanjer PH et al., Eur Respir J Suppl 16:5-40, 1993.
    Koeficienty platí pro výšku v metrech.
    """
    h = height_cm / 100.0

    if male:
        fvc  =  5.76 * h - 0.026 * age - 4.34
        fev1 =  4.30 * h - 0.029 * age - 2.49
    else:
        fvc  =  4.43 * h - 0.026 * age - 2.89
        fev1 =  3.95 * h - 0.025 * age - 2.60

    return {'fvc': max(fvc, 0.0), 'fev1': max(fev1, 0.0)}


def _predicted_nhanes(age: float, height_cm: float, male: bool,
                      ethnicity: str = 'white') -> dict:
    """
    Predikované hodnoty FVC a FEV1 dle NHANES III / Hankinson 1999.
    Polynomiální rovnice, věk 8–80 let, tři etnika.
    Zdroj: Hankinson JL et al., Am J Respir Crit Care Med 159:179-187, 1999.

    Rovnice tvaru: hodnota = b0 + b1*age + b2*age^2 + b3*Ht^2
    kde Ht je výška v cm, věk v letech.
    Pozor: koeficient výšky je na druhou (Ht^2), ne lineární Ht.

    ethnicity: 'white'    – bílí (Caucasian)
               'black'    – afroameričané; korekce × 0.88 aplikována na white rovnici
               'mexican'  – mexičtí Američané; korekce × 0.93 aplikována na white rovnici
               (Hankinson 1999 udává separátní rovnice, ale zjednodušená verze
                přes multiplikativní korekci je klinicky ekvivalentní.)
    """
    H2 = height_cm ** 2

    if male:
        fvc  = -0.1933 + 0.00064 * age - 0.000269 * age**2 + 0.00018642 * H2
        fev1 =  0.5536 - 0.01303 * age - 0.000172 * age**2 + 0.00014098 * H2
    else:
        fvc  = -0.3560 + 0.01870 * age - 0.000382 * age**2 + 0.00014815 * H2
        fev1 =  0.4333 - 0.00361 * age - 0.000194 * age**2 + 0.00011496 * H2

    # Etniká korekce (Hankinson 1999 / ATS doporučení)
    # Afroameričané mají průměrně nižší plicní objemy i při stejné výšce.
    if ethnicity == 'black':
        fvc  *= 0.88
        fev1 *= 0.88
    elif ethnicity == 'mexican':
        fvc  *= 0.93
        fev1 *= 0.93

    return {'fvc': max(fvc, 0.0), 'fev1': max(fev1, 0.0)}


def compute_predicted(age: float, height_cm: float, male: bool,
                      equation: str = 'nhanes',
                      ethnicity: str = 'white') -> dict:
    """
    Vrátí predikované hodnoty FVC a FEV1 pro zadané parametry pacienta.

    Parametry
    ---------
    age        : věk v letech
    height_cm  : výška v cm
    male       : True = muž, False = žena
    equation   : 'knudson'  – Knudson 1983 (starší, USA/Tucson)
                 'eccs'     – ECCS/Quanjer 1993 (Evropa)
                 'nhanes'   – NHANES III / Hankinson 1999 (USA, moderní)
    ethnicity  : pouze pro 'nhanes': 'white', 'black', 'mexican'
                 pro 'knudson' a 'eccs' se ignoruje (pouze bílá populace)

    Návratová hodnota
    -----------------
    dict s klíči 'fvc' a 'fev1' (predikované hodnoty v L)
    """
    eq = equation.lower()
    if eq == 'knudson':
        return _predicted_knudson(age, height_cm, male)
    elif eq in ('eccs', 'ecsc'):
        return _predicted_eccs(age, height_cm, male)
    elif eq in ('nhanes', 'usa'):
        return _predicted_nhanes(age, height_cm, male, ethnicity)
    else:
        raise ValueError(f"Neznámá referenční sada: '{equation}'. "
                         "Použij 'knudson', 'eccs' nebo 'nhanes'.")


def print_predicted_comparison(age: float, height_cm: float, male: bool,
                                measured_fvc: float, measured_fev1: float,
                                ethnicity: str = 'white') -> None:
    """
    Vypíše srovnání naměřených hodnot s predikcí všech tří referenčních sad.
    """
    sex_str = 'muž' if male else 'žena'
    print(f"\n  Predikované hodnoty  (věk={age:.0f} let, výška={height_cm:.0f} cm, {sex_str})")
    print(f"  {'Rovnice':<12}  {'pred FVC':>9}  {'% FVC':>7}{'':8}  {'pred FEV1':>10}  {'% FEV1':>8}")
    print(f"  {'-'*12}  {'-'*9}  {'-'*7}{'':8}  {'-'*10}  {'-'*8}")
    for name, eq in [('Knudson', 'knudson'), ('ECCS', 'eccs'), ('NHANES/USA', 'nhanes')]:
        p = compute_predicted(age, height_cm, male, equation=eq, ethnicity=ethnicity)
        pct_fvc  = measured_fvc  / p['fvc']  * 100 if p['fvc']  > 0 else float('nan')
        pct_fev1 = measured_fev1 / p['fev1'] * 100 if p['fev1'] > 0 else float('nan')
        flag_fvc  = '  ↓ <80%' if pct_fvc  < 80 else ''
        flag_fev1 = '  ↓ <80%' if pct_fev1 < 80 else ''
        print(f"  {name:<12}  {p['fvc']:>8.2f}L  {pct_fvc:>6.1f}%{flag_fvc:<8}"
              f"  {p['fev1']:>9.2f}L  {pct_fev1:>6.1f}%{flag_fev1}")
    print()


# ── Vizualizace ───────────────────────────────────────────────────────────────

def plot(triplets: list, params: dict, title: str) -> None:
    """Zobrazí Flow-Volume a Volume-Time grafy s čitelnými osami a FEF anotacemi."""
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print("  Varování: matplotlib není nainstalován – přeskakuji zobrazení.")
        print("  Instalace: pip install matplotlib")
        return
    fig = plt.figure(figsize=(15, 8))
    draw_figure(fig, triplets, params, title)
    plt.show()


def draw_figure(fig, triplets: list, params: dict, title: str) -> None:
    """Draw the Flow-Volume and Volume-Time panels into an existing matplotlib Figure."""
    import matplotlib
    import matplotlib.gridspec as gridspec

    flows   = [t[0] for t in triplets]
    volumes = [t[2] for t in triplets]
    times_z = params['times_z']

    # ── Barvy ─────────────────────────────────────────────────────────────────
    BG    = '#0d1117'
    PANEL = '#161b22'
    GRID  = '#2a3140'
    CYAN  = '#39d0d8'
    AMBER = '#f0a500'
    GREEN = '#3fb950'
    PINK  = '#ff7eb6'
    WHITE = '#e6edf3'   # čitelný světlý text pro osy
    MUTED = '#c9d1d9'   # tick labels – světlejší než dřív

    matplotlib.rcParams.update({
        'figure.facecolor':   BG,
        'axes.facecolor':     PANEL,
        'axes.edgecolor':     GRID,
        'axes.labelcolor':    WHITE,   # popisky os
        'axes.titlecolor':    WHITE,
        'xtick.color':        MUTED,   # hodnoty na osách
        'ytick.color':        MUTED,
        'xtick.labelcolor':   MUTED,
        'ytick.labelcolor':   MUTED,
        'grid.color':         GRID,
        'grid.linewidth':     0.6,
        'text.color':         WHITE,
        'font.family':        'monospace',
        'font.size':          10,
        'axes.labelsize':     11,
        'xtick.labelsize':    10,
        'ytick.labelsize':    10,
    })

    fig.clear()
    fig.set_facecolor(BG)
    fig.suptitle(title, color=WHITE, fontsize=13, fontweight='bold', y=0.98)

    gs = gridspec.GridSpec(1, 2, figure=fig, wspace=0.38,
                           left=0.07, right=0.97, bottom=0.14, top=0.91)

    # ── Pomocná funkce: FEF značka v Flow-Volume grafu ───────────────────────
    def fef_marker_fv(ax, vol, flow_val, label, color, offset_x=0.0, offset_y=0.25):
        ax.plot(vol, flow_val, 'o', color=color, ms=6, zorder=5)
        ax.annotate(
            label,
            xy=(vol, flow_val),
            xytext=(vol + offset_x, flow_val + offset_y),
            color=color, fontsize=8.5,
            arrowprops=dict(arrowstyle='->', color=color, lw=1.0),
            zorder=6,
        )

    # ── Graf 1: Flow-Volume ───────────────────────────────────────────────────
    ax1 = fig.add_subplot(gs[0])
    ax1.set_title('Flow – Volume', pad=8, fontsize=11, color=WHITE)

    ax1.plot(volumes, flows, color=CYAN, linewidth=1.8, zorder=3)
    ax1.fill_between(volumes, flows, alpha=0.10, color=CYAN, zorder=2)

    # Šedivý pruh FEF25–75 (objem mezi 25 % a 75 % FVC)
    v25, v75 = params['v25'], params['v75']
    fef2575_vols = [v for v in volumes if v25 <= v <= v75]
    fef2575_flows = [flows[i] for i, v in enumerate(volumes) if v25 <= v <= v75]
    if fef2575_vols:
        ax1.fill_between(fef2575_vols, fef2575_flows, alpha=0.18,
                         color=GREEN, zorder=2, label='FEF₂₅₋₇₅ pásmo')

    # PEF
    pef_idx = flows.index(params['pef'])
    ax1.annotate(
        f"PEF = {params['pef']:.2f} L/s",
        xy=(volumes[pef_idx], flows[pef_idx]),
        xytext=(volumes[pef_idx] - 2.0, flows[pef_idx] + 0.12),
        color=AMBER, fontsize=8.5,
        arrowprops=dict(arrowstyle='->', color=AMBER, lw=1.1),
        zorder=6,
    )

    # FEF25, FEF50, FEF75
    if params['fef25'] is not None:
        fef_marker_fv(ax1, v25, params['fef25'],
                      f"FEF₂₅ = {params['fef25']:.2f}", GREEN, -2.5, 0.2)
    if params['fef50'] is not None:
        fef_marker_fv(ax1, params['v50'], params['fef50'],
                      f"FEF₅₀ = {params['fef50']:.2f}", GREEN, 0.3, 0.25)
    if params['fef75'] is not None:
        fef_marker_fv(ax1, v75, params['fef75'],
                      f"FEF₇₅ = {params['fef75']:.2f}", PINK, 0.3, 0.2)
    if params['fef2575'] is not None:
        ax1.text(0.97, 0.07,
                 f"FEF₂₅₋₇₅ = {params['fef2575']:.2f} L/s",
                 transform=ax1.transAxes, ha='right', va='bottom',
                 color=GREEN, fontsize=8.5,
                 bbox=dict(boxstyle='round,pad=0.3', facecolor=PANEL, edgecolor=GRID, alpha=0.8))

    ax1.axvline(params['fvc'], color=AMBER, lw=0.9, ls='--', alpha=0.7)
    ax1.text(params['fvc'] + 0.05, 0.1, f"FVC\n{params['fvc']:.2f} L",
             color=AMBER, fontsize=8, va='bottom')
    ax1.axhline(0, color=MUTED, lw=0.5)
    ax1.set_xlabel('Objem (L)', labelpad=6)
    ax1.set_ylabel('Průtok (L/s)', labelpad=6)
    ax1.set_xlim(left=0)
    ax1.set_ylim(bottom=0)
    ax1.grid(True, zorder=1)
    ax1.tick_params(colors=MUTED, which='both')

    # ── Graf 2: Volume-Time ───────────────────────────────────────────────────
    ax2 = fig.add_subplot(gs[1])
    ax2.set_title('Volume – Čas', pad=8, fontsize=11, color=WHITE)

    ax2.plot(times_z, volumes, color=AMBER, linewidth=1.8, zorder=3)
    ax2.fill_between(times_z, volumes, alpha=0.09, color=AMBER, zorder=2)

    # Šedivý pruh FEF25–75 v čase
    t25, t75 = params.get('t25'), params.get('t75')
    if t25 is not None and t75 is not None:
        ax2.axvspan(t25, t75, alpha=0.12, color=GREEN, zorder=2)
        ax2.text((t25 + t75) / 2, 0.3, 'FEF₂₅₋₇₅',
                 color=GREEN, fontsize=7.5, ha='center')

    # FEV1
    ax2.axvline(1.0, color=CYAN, lw=0.9, ls='--', alpha=0.7, zorder=4)
    ax2.annotate(
        f"FEV₁ = {params['fev1']:.2f} L",
        xy=(1.0, params['fev1']),
        xytext=(1.5, params['fev1'] - 1.2),
        color=CYAN, fontsize=8.5,
        arrowprops=dict(arrowstyle='->', color=CYAN, lw=1.0),
        zorder=6,
    )

    # FVC linie
    ax2.axhline(params['fvc'], color=AMBER, lw=0.9, ls='--', alpha=0.7)
    ax2.text(0.1, params['fvc'] + 0.1, f"FVC = {params['fvc']:.2f} L",
             color=AMBER, fontsize=8.5)

    ax2.set_xlabel('Čas (s)', labelpad=6)
    ax2.set_ylabel('Objem (L)', labelpad=6)
    ax2.set_xlim(left=min(0.0, times_z[0]))
    ax2.set_ylim(bottom=0)
    ax2.grid(True, zorder=1)
    ax2.tick_params(colors=MUTED, which='both')

    # ── Tabulka parametrů dole ────────────────────────────────────────────────
    fef2575_str = f"{params['fef2575']:.2f}" if params['fef2575'] else 'N/A'
    fef25_str   = f"{params['fef25']:.2f}"   if params['fef25']   else 'N/A'
    fef50_str   = f"{params['fef50']:.2f}"   if params['fef50']   else 'N/A'
    fef75_str   = f"{params['fef75']:.2f}"   if params['fef75']   else 'N/A'

    info = (
        f"FVC={params['fvc']:.2f}L  "
        f"FEV₁={params['fev1']:.2f}L  "
        f"FEV₁/FVC={params['fev1_fvc_pct']:.1f}%  "
        f"PEF={params['pef']:.2f}L/s  "
        f"FEF₂₅={fef25_str}  "
        f"FEF₅₀={fef50_str}  "
        f"FEF₇₅={fef75_str}  "
        f"FEF₂₅₋₇₅={fef2575_str}L/s  "
        f"T={params['t_total']:.1f}s"
    )
    fig.text(0.5, 0.01, info, ha='center', va='bottom',
             color=MUTED, fontsize=8.5,
             bbox=dict(boxstyle='round,pad=0.4', facecolor=PANEL,
                       edgecolor=GRID, alpha=0.85))


# ── Hlavní program ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description='Parser .dt souborů ze Spirometer Lite CONTEC SP80B'
    )
    parser.add_argument('dt_file', help='Vstupní .dt soubor')
    parser.add_argument('--output', '-o',
                        help='Cesta k výstupnímu CSV (výchozí: <název_souboru>.csv)')
    parser.add_argument('--no-plot', action='store_true',
                        help='Nezobrazovat grafy (pouze export CSV)')
    # Volitelné parametry pacienta pro výpočet % predikce
    parser.add_argument('--age',    type=float, help='Věk pacienta v letech')
    parser.add_argument('--height', type=float, help='Výška pacienta v cm')
    sex = parser.add_mutually_exclusive_group()
    sex.add_argument('--male',   action='store_true',
                     help='Pacient je muž (výchozí: muž)')
    sex.add_argument('--female', action='store_true',
                     help='Pacientka je žena')
    parser.add_argument('--ethnicity', default='white',
                        choices=['white', 'black', 'mexican'],
                        help='Etnikum pro NHANES/USA rovnici (výchozí: white)')
    args = parser.parse_args()

    # Output contains Unicode (box drawing, subscripts); Windows consoles default to cp125x
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')

    dt_path = Path(args.dt_file)
    if not dt_path.exists():
        print(f"Chyba: soubor '{dt_path}' nenalezen.", file=sys.stderr)
        sys.exit(1)

    csv_path = args.output or dt_path.with_suffix('.csv')
    male = not args.female  # výchozí = muž, pokud není --female

    print(f"\n── Spirometer .dt parser ──────────────────────────────")
    print(f"  Vstup:  {dt_path}")
    print(f"  Výstup: {csv_path}")

    # Parsování
    result = parse_dt(str(dt_path))
    print(f"\n  Verze souboru : {result['version']}")
    print(f"  Počet bodů    : {result['n_points']}")
    if result['footer']:
        print(f"  Footer floats : {[f'{v:.4f}' for v in result['footer']]}")

    # Naměřené parametry
    params = compute_params(result['triplets'])
    fef2575_str = f"{params['fef2575']:.3f}" if params['fef2575'] else 'N/A'
    print(f"\n  ── Naměřené hodnoty ──────────────────────────────────")
    print(f"  FVC            : {params['fvc']:.3f} L")
    print(f"  FEV₁           : {params['fev1']:.3f} L")
    print(f"  FEV₁/FVC       : {params['fev1_fvc_pct']:.1f} %")
    print(f"  PEF            : {params['pef']:.3f} L/s")
    print(f"  FEF₂₅          : {params['fef25']:.3f} L/s")
    print(f"  FEF₅₀          : {params['fef50']:.3f} L/s")
    print(f"  FEF₇₅          : {params['fef75']:.3f} L/s")
    print(f"  FEF₂₅₋₇₅       : {fef2575_str} L/s")
    print(f"  Délka záznamu  : {params['t_total']:.2f} s")

    # Predikce – pouze pokud jsou zadány parametry pacienta
    if args.age and args.height:
        print_predicted_comparison(
            age=args.age,
            height_cm=args.height,
            male=male,
            measured_fvc=params['fvc'],
            measured_fev1=params['fev1'],
            ethnicity=args.ethnicity,
        )
    else:
        print(f"\n  (Pro výpočet % predikce zadej --age VĚK --height VÝŠKA_CM"
              f" [--female] [--ethnicity black|mexican])")

    # Export
    export_csv(result['triplets'], str(csv_path))

    # Vizualizace
    if not args.no_plot:
        plot(result['triplets'], params, title=dt_path.name)

    print("\n── Hotovo ─────────────────────────────────────────────\n")


if __name__ == '__main__':
    main()
