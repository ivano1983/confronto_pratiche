# utils.py
import re
import pandas as pd

# Regex CF (precompilata) – forma alfanumerica standard 16 char
CF_RE = re.compile(r"([A-Z]{6}[0-9]{2}[A-Z][0-9]{2}[A-Z][0-9]{3}[A-Z])")

# =========================
# Caricamento & Normalizza
# =========================
def load_df(file_obj) -> pd.DataFrame:
    """Carica CSV/XLSX in DataFrame e ripulisce le intestazioni."""
    name = getattr(file_obj, "name", str(file_obj)).lower()
    if name.endswith(".csv"):
        df = pd.read_csv(file_obj)
    else:
        df = pd.read_excel(file_obj, engine="openpyxl")
    df.columns = [str(c).strip() for c in df.columns]
    return df

def find_cf_col(df: pd.DataFrame) -> str:
    """
    Trova colonna CF plausibile (per nome o contenuto).
    - per nome: contiene 'FISC', è 'CF', o 'CODICEFISCALE'
    - fallback: prima colonna che matcha il pattern CF
    """
    for col in df.columns:
        n = str(col).upper().replace(" ", "").replace(".", "").replace("_", "")
        if "FISC" in n or n == "CF" or "CODICEFISCALE" in n:
            return col
    for col in df.columns:
        serie = df[col].astype(str).str.upper()
        if serie.str.contains(CF_RE).any():
            return col
    raise ValueError(f"Nessuna colonna CF trovata. Colonne disponibili: {list(df.columns)}")

def find_rs_col(df: pd.DataFrame):
    """Trova colonna 'Ragione Sociale' plausibile (se esiste), altrimenti None."""
    candidates = ["Ragione Sociale", "Ragione", "Sede", "Sede APS", "Struttura", "RagioneSociale"]
    for col in df.columns:
        col_cmp = col.upper().replace(" ", "")
        for cand in candidates:
            if cand.upper().replace(" ", "") == col_cmp:
                return col
    for col in df.columns:
        n = col.upper()
        if "RAGION" in n or "SEDE" in n or "STRUTTUR" in n:
            return col
    return None

def _quick_cf_clean(val: str) -> str:
    """Fallback: tieni solo A-Z/0-9, upper; valido se 16 char."""
    s = re.sub(r"[^A-Z0-9]", "", str(val).upper())
    return s if len(s) == 16 else ""

def normalize_cf(series: pd.Series) -> pd.Series:
    """Uniforma CF; estrae con regex; fallback al clean a 16 char."""
    s = series.astype(str).str.upper().str.strip()
    try:
        estr = s.str.extract(CF_RE, expand=False)
        out = estr.fillna("")
        mask_empty = out.eq("")
        if mask_empty.any():
            out.loc[mask_empty] = s[mask_empty].map(_quick_cf_clean)
        return out
    except re.error:
        return s.map(_quick_cf_clean)

def normalize_rs(series: pd.Series) -> pd.Series:
    if series is None or len(series) == 0:
        return pd.Series(dtype=str)
    return series.astype(str).str.strip()

# =========================
# Costruzione dataset base
# =========================
def build_gestionale_union(gest_files: list) -> pd.DataFrame:
    """Unisce più Gestionale in una tabella con _CF_ e _RS_."""
    parts = []
    for df in gest_files:
        col_cf = find_cf_col(df)
        col_rs = find_rs_col(df)
        tmp = pd.DataFrame({
            "_CF_": normalize_cf(df[col_cf]),
            "_RS_": normalize_rs(df[col_rs]) if col_rs else ""
        })
        parts.append(tmp)
    out = pd.concat(parts, ignore_index=True)
    out = out[out["_CF_"] != ""].drop_duplicates()
    return out

def build_misia(df_misia: pd.DataFrame) -> pd.DataFrame:
    """Estrae _CF_ e _RS_ da MISIA, pulisce e deduplica."""
    col_cf = find_cf_col(df_misia)
    col_rs = find_rs_col(df_misia)
    out = pd.DataFrame({
        "_CF_": normalize_cf(df_misia[col_cf]),
        "_RS_": normalize_rs(df_misia[col_rs]) if col_rs else ""
    })
    out = out[out["_CF_"] != ""].drop_duplicates()
    return out

# =========================
# Helper RS scalare
# =========================
def _get_first_scalar(series_by_cf: pd.Series, cf: str) -> str:
    """Recupera RS per CF anche se indice duplicato (primo non nullo)."""
    try:
        val = series_by_cf.loc[cf]
    except KeyError:
        return ""
    if isinstance(val, pd.Series):
        val = val.dropna()
        if val.empty:
            return ""
        val = val.iloc[0]
    if pd.isna(val):
        return ""
    return str(val).strip()

# =========================
# Confronto
# =========================
def compare(gest: pd.DataFrame, misia: pd.DataFrame) -> dict:
    """Ritorna DataFrame: solo_gest, solo_misia, entrambi + set cf_g/cf_m."""
    cf_g = set(gest["_CF_"])
    cf_m = set(misia["_CF_"])

    solo_gest = cf_g - cf_m
    solo_misia = cf_m - cf_g
    entrambi = cf_g & cf_m

    rs_g = gest.set_index("_CF_")["_RS_"]
    rs_m = misia.set_index("_CF_")["_RS_"]

    def to_df(cfs: set) -> pd.DataFrame:
        rows = []
        for cf in sorted(cfs):
            rs = _get_first_scalar(rs_g, cf)
            if rs == "":
                rs = _get_first_scalar(rs_m, cf)
            rows.append({"CF": cf, "Ragione Sociale": rs})
        return pd.DataFrame(rows)

    return {
        "solo_gest": to_df(solo_gest),
        "solo_misia": to_df(solo_misia),
        "entrambi": to_df(entrambi),
        "cf_g": cf_g,
        "cf_m": cf_m
    }

# =========================
# Archiviazione & Statistiche
# =========================
def compute_archivio_stats(archivati: set, base_sets: dict) -> pd.DataFrame:
    """Percentuali archiviate per categoria e totale."""
    tot_entrambi = len(base_sets["entrambi"])
    tot_sg = len(base_sets["solo_gest"])
    tot_sm = len(base_sets["solo_misia"])
    tot = tot_entrambi + tot_sg + tot_sm

    def pct(x, y): return 0 if y == 0 else round(100 * x / y, 2)

    set_e = set(base_sets["entrambi"]["CF"])
    set_sg = set(base_sets["solo_gest"]["CF"])
    set_sm = set(base_sets["solo_misia"]["CF"])

    arch_entrambi = len(set_e & archivati)
    arch_sg = len(set_sg & archivati)
    arch_sm = len(set_sm & archivati)
    arch_tot = arch_entrambi + arch_sg + arch_sm

    return pd.DataFrame([
        ["✅ Entrambi", tot_entrambi, arch_entrambi, pct(arch_entrambi, tot_entrambi)],
        ["🟡 Solo Gestionale", tot_sg, arch_sg, pct(arch_sg, tot_sg)],
        ["🔴 Solo MISIA", tot_sm, arch_sm, pct(arch_sm, tot_sm)],
        ["Totale", tot, arch_tot, pct(arch_tot, tot)],
    ], columns=["Categoria", "Totale CF", "Archiviate", "% Archiviate"])

def missing_by_rs(base_sets: dict, archivati: set) -> tuple:
    """
    Ritorna:
      - pivot: Totale/Archiviate/Mancanti per Ragione Sociale
      - all_rows: CF, RS, Categoria, Archiviata(Sì/No)
    """
    all_rows = pd.concat([
        base_sets["entrambi"].assign(Categoria="Entrambi"),
        base_sets["solo_gest"].assign(Categoria="Solo Gestionale"),
        base_sets["solo_misia"].assign(Categoria="Solo MISIA"),
    ], ignore_index=True)

    all_rows["Archiviata"] = all_rows["CF"].isin(archivati).map({True: "Sì", False: "No"})

    pivot = (all_rows
             .groupby("Ragione Sociale", dropna=False)
             .agg(Totale=("CF", "count"),
                  Archiviate=("Archiviata", lambda s: (s == "Sì").sum()))
             .reset_index())

    pivot["Mancanti"] = pivot["Totale"] - pivot["Archiviate"]
    pivot = pivot.sort_values(["Mancanti", "Totale"], ascending=[False, False])

    return pivot, all_rows
