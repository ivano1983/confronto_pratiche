# app.py — versione “pulita” con colori di tema, senza CSS personalizzato
import os, io, json, hashlib, sqlite3
from datetime import datetime
from pathlib import Path

import streamlit as st
import pandas as pd
import matplotlib.pyplot as plt

from utils import (
    load_df, build_gestionale_union, build_misia, compare,
    compute_archivio_stats, missing_by_rs
)

# -----------------------------
# Logo (solo per icona pagina)
# -----------------------------
APP_ROOT = Path(__file__).parent
LOGO_PATH = APP_ROOT / "assets" / "logo.png"

st.set_page_config(
    page_title="Confronto Pratiche – Gestionale vs MISIA",
    page_icon=str(LOGO_PATH) if LOGO_PATH.exists() else "📊",
    layout="wide"
)

st.title("📊 Confronto Pratiche – Gestionale vs MISIA")

# =========================
# Cartelle & DB persistenti
# =========================
# (In cima a app.py, dove definisci le cartelle)
from pathlib import Path

BASE_DIR = Path.cwd()          # cartella di lavoro
APP_DIR = BASE_DIR / "data"    # scrivibile anche in cloud (non persistente)
UPLOAD_DIR = APP_DIR / "uploads"
CACHE_DIR = APP_DIR / "cache"
DB_PATH = APP_DIR / "archivio.db"

for p in (UPLOAD_DIR, CACHE_DIR):
    p.mkdir(parents=True, exist_ok=True)

DB_PATH = os.path.join(APP_DIR, "archivio.db")

def sha1_bytes(b: bytes) -> str:
    import hashlib
    return hashlib.sha1(b).hexdigest()

def sha1_file(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1<<20), b""):
            h.update(chunk)
    return h.hexdigest()

# -------------------------
# SQLite: archiviati + dataset metadata
# -------------------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS archiviati (
            cf TEXT PRIMARY KEY,
            rs TEXT,
            source TEXT,
            updated_at TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS datasets (
            role TEXT PRIMARY KEY,              -- 'gest23' | 'gest24' | 'misia'
            path TEXT NOT NULL,
            filename TEXT NOT NULL,
            sha1 TEXT NOT NULL,
            saved_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS cache_meta (
            id INTEGER PRIMARY KEY CHECK (id=1),
            combo_sha TEXT NOT NULL,
            saved_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()

def load_archiviati_from_db() -> set:
    if not os.path.exists(DB_PATH):
        return set()
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT cf FROM archiviati")
    rows = cur.fetchall()
    conn.close()
    return {r[0] for r in rows}

def upsert_archiviato(cf: str, rs: str = "", source: str = ""):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO archiviati (cf, rs, source, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(cf) DO UPDATE SET
            rs=excluded.rs,
            source=excluded.source,
            updated_at=excluded.updated_at
    """, (cf, rs or "", source or "", datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()

def remove_archiviato(cf: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM archiviati WHERE cf = ?", (cf,))
    conn.commit()
    conn.close()

# -------------------------
# Persistenza file caricati
# -------------------------
ROLES = {"Gestionale 2023":"gest23", "Gestionale 2024":"gest24", "MISIA":"misia"}

def save_uploaded(uploaded_file, role: str) -> dict:
    """Salva un UploadedFile su disco, registra metadata in SQLite e ritorna record."""
    data = uploaded_file.read()
    uploaded_file.seek(0)
    digest = sha1_bytes(data)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = os.path.splitext(uploaded_file.name)[1].lower()
    fname = f"{role}_{ts}{ext}"
    path = os.path.join(UPLOAD_DIR, fname)
    with open(path, "wb") as f:
        f.write(data)

    rec = {"role": role, "path": path, "filename": uploaded_file.name, "sha1": digest,
           "saved_at": datetime.now().isoformat(timespec="seconds")}

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO datasets (role, path, filename, sha1, saved_at)
        VALUES (:role, :path, :filename, :sha1, :saved_at)
        ON CONFLICT(role) DO UPDATE SET
            path=excluded.path, filename=excluded.filename,
            sha1=excluded.sha1, saved_at=excluded.saved_at
    """, rec)
    conn.commit()
    conn.close()
    return rec

def get_dataset_record(role: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT role, path, filename, sha1, saved_at FROM datasets WHERE role=?", (role,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    return {"role": row[0], "path": row[1], "filename": row[2], "sha1": row[3], "saved_at": row[4]}

def load_saved_df(role: str) -> pd.DataFrame | None:
    rec = get_dataset_record(role)
    if not rec or not os.path.exists(rec["path"]):
        return None
    return load_df(rec["path"])

# -------------------------
# Cache confronto risultati (CSV)
# -------------------------
CACHE_META = os.path.join(CACHE_DIR, "meta.json")
CACHE_ENTR = os.path.join(CACHE_DIR, "entrambi.csv")
CACHE_SG   = os.path.join(CACHE_DIR, "solo_gest.csv")
CACHE_SM   = os.path.join(CACHE_DIR, "solo_misia.csv")

def combo_sha(rec_g23, rec_g24, rec_m) -> str:
    return (rec_g23["sha1"] + rec_g24["sha1"] + rec_m["sha1"]) if all([rec_g23, rec_g24, rec_m]) else ""

def save_cache(res_dict: dict, combo: str):
    res_dict["entrambi"].to_csv(CACHE_ENTR, index=False)
    res_dict["solo_gest"].to_csv(CACHE_SG, index=False)
    res_dict["solo_misia"].to_csv(CACHE_SM, index=False)
    meta = {"combo_sha": combo, "saved_at": datetime.now().isoformat(timespec="seconds")}
    with open(CACHE_META, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

def load_cache_if_valid(combo: str):
    try:
        with open(CACHE_META, "r", encoding="utf-8") as f:
            meta = json.load(f)
        if meta.get("combo_sha") != combo:
            return None
        if not (os.path.exists(CACHE_ENTR) and os.path.exists(CACHE_SG) and os.path.exists(CACHE_SM)):
            return None
        return {
            "entrambi": pd.read_csv(CACHE_ENTR),
            "solo_gest": pd.read_csv(CACHE_SG),
            "solo_misia": pd.read_csv(CACHE_SM),
        }
    except Exception:
        return None

# =========================
# Init stato
# =========================
init_db()
if "archivati" not in st.session_state:
    st.session_state.archivati = load_archiviati_from_db()

# =========================
# Sidebar: Carica/Salva/Cache + Archiviazione bulk
# =========================
with st.sidebar:
    st.header("📁 Dataset")
    use_last = st.checkbox("Usa ultimo progetto salvato", value=True)

    ges23_u = st.file_uploader("Gestionale 2023 (.xlsx/.csv)", type=["xlsx","csv"], key="u_g23")
    ges24_u = st.file_uploader("Gestionale 2024 (.xlsx/.csv)", type=["xlsx","csv"], key="u_g24")
    misia_u = st.file_uploader("MISIA (.xlsx/.csv)", type=["xlsx","csv"], key="u_m")

    colA, colB = st.columns(2)
    if colA.button("💾 Salva file caricati"):
        count = 0
        if ges23_u: save_uploaded(ges23_u, "gest23"); count += 1
        if ges24_u: save_uploaded(ges24_u, "gest24"); count += 1
        if misia_u: save_uploaded(misia_u, "misia"); count += 1
        if count:
            st.success(f"Salvati {count} file. Alla prossima apertura verranno caricati da soli.")
        else:
            st.info("Nessun file selezionato.")

    if colB.button("🗑️ Svuota cache risultati"):
        for p in [CACHE_META, CACHE_ENTR, CACHE_SG, CACHE_SM]:
            if os.path.exists(p):
                os.remove(p)
        st.warning("Cache cancellata. Il confronto verrà ricostruito al prossimo run.")

    st.markdown("---")
    st.header("🗂️ Archiviazione (persistente)")
    cf_paste = st.text_area("Incolla CF (uno per riga) da segnare come **archiviati**")
    if st.button("➕ Aggiungi all'archivio"):
        new = {c.strip().upper() for c in cf_paste.splitlines() if c.strip()}
        for cf in new:
            st.session_state.archivati.add(cf)
            upsert_archiviato(cf, rs="", source="paste")
        st.success(f"Aggiunti {len(new)} CF (salvati).")

    arch_file = st.file_uploader("Oppure carica CSV con colonna CF archiviati", type=["csv"], key="arch_csv")
    if arch_file is not None and st.button("Importa CSV archiviati"):
        df_arch = pd.read_csv(arch_file)
        col = None
        for c in df_arch.columns:
            uc = str(c).upper().replace(" ","").replace(".","").replace("_","")
            if "FISC" in uc or uc == "CF" or "CODICEFISCALE" in uc:
                col = c; break
        if col:
            added = set(df_arch[col].astype(str).str.upper().str.strip())
            for cf in added:
                st.session_state.archivati.add(cf)
                upsert_archiviato(cf, rs="", source="csv")
            st.success(f"Importati {len(added)} CF archiviati (salvati).")
        else:
            st.error("CSV senza colonna CF riconoscibile.")

# =========================
# Caricamento dati: da saved o da upload corrente
# =========================
rec_g23 = get_dataset_record("gest23")
rec_g24 = get_dataset_record("gest24")
rec_m   = get_dataset_record("misia")

have_saved = all([rec_g23, rec_g24, rec_m])
if use_last and have_saved:
    df_g23 = load_saved_df("gest23")
    df_g24 = load_saved_df("gest24")
    df_m   = load_saved_df("misia")
else:
    df_g23 = load_df(ges23_u) if ges23_u else None
    df_g24 = load_df(ges24_u) if ges24_u else None
    df_m   = load_df(misia_u) if misia_u else None

ready = (df_g23 is not None) and (df_g24 is not None) and (df_m is not None)

st.info("Suggerimento: usa **💾 Salva file caricati** per non ricaricare i file ad ogni avvio.")

if not ready:
    st.warning("Carica o recupera i 3 dataset (Gestionale 2023/2024 e MISIA) per procedere.")
    st.stop()

# =========================
# Confronto: usa cache se possibile
# =========================
if use_last and have_saved:
    combo = combo_sha(rec_g23, rec_g24, rec_m)
    cached = load_cache_if_valid(combo)
else:
    combo = ""
    cached = None

if cached:
    res = cached
    res["cf_g"] = set(res["entrambi"]["CF"]).union(set(res["solo_gest"]["CF"]))
    res["cf_m"] = set(res["entrambi"]["CF"]).union(set(res["solo_misia"]["CF"]))
else:
    try:
        gest = build_gestionale_union([df_g23, df_g24])
        mis  = build_misia(df_m)
        res = compare(gest, mis)
        if use_last and have_saved:
            save_cache(res, combo_sha(rec_g23, rec_g24, rec_m))
    except Exception as e:
        st.error(f"Errore nel confronto: {e}")
        st.stop()

# =========================
# Tabs UI “classica”
# =========================
tab_overview, tab_dettagli, tab_arch, tab_rs = st.tabs(
    ["📈 Overview", "📄 Dettagli", "🗂️ Archiviazione", "🏢 Ragione Sociale"]
)

# ===== OVERVIEW =====
with tab_overview:
    n_e = len(res["entrambi"])
    n_sg = len(res["solo_gest"])
    n_sm = len(res["solo_misia"])
    totale = n_e + n_sg + n_sm
    pct = lambda x: (0 if totale == 0 else round(100*x/totale, 2))

    c1,c2,c3,c4 = st.columns(4)
    c1.metric("✅ Entrambi", n_e, f"{pct(n_e)}%")
    c2.metric("🟡 Solo Gestionale", n_sg, f"{pct(n_sg)}%")
    c3.metric("🔴 Solo MISIA", n_sm, f"{pct(n_sm)}%")
    c4.metric("Totale CF", totale)

    st.divider()
    st.subheader("Distribuzione")
    df_over = pd.DataFrame({
        "Categoria": ["✅ Entrambi", "🟡 Solo Gestionale", "🔴 Solo MISIA"],
        "Numero": [n_e, n_sg, n_sm],
        "%": [pct(n_e), pct(n_sg), pct(n_sm)],
    })
    st.dataframe(df_over, use_container_width=True)

    fig, ax = plt.subplots()
    if totale == 0:
        ax.text(0.5, 0.5, "Nessun dato", ha="center", va="center")
    else:
        ax.pie([n_e, n_sg, n_sm],
               labels=["Entrambi", "Solo Gest.", "Solo MISIA"],
               autopct="%1.1f%%")
        ax.set_title("Distribuzione CF")
    st.pyplot(fig)

# ===== DETTAGLI =====
with tab_dettagli:
    st.write("Filtra/Scarica i CF per categoria.")
    sub = st.selectbox("Seleziona categoria", ["✅ Entrambi", "🟡 Solo Gestionale", "🔴 Solo MISIA"])
    mapping = {"✅ Entrambi":"entrambi","🟡 Solo Gestionale":"solo_gest","🔴 Solo MISIA":"solo_misia"}
    df_show = res[mapping[sub]].copy()
    st.dataframe(df_show, use_container_width=True, height=420)
    st.download_button(
        f"⬇️ Scarica {sub} (CSV)",
        df_show.to_csv(index=False).encode("utf-8"),
        f"{mapping[sub]}.csv",
        "text/csv"
    )

# ===== ARCHIVIAZIONE =====
with tab_arch:
    st.write("Segna/Correggi lo stato di archiviazione per singolo CF (salvato nel DB).")
    colf1, colf2 = st.columns([2,1])
    filtro_rs = colf1.text_input("Filtra per Ragione Sociale (contiene)")
    max_rows = colf2.number_input("Mostra max righe", 10, 500, 50, step=10)

    tutti = pd.concat([res["entrambi"], res["solo_gest"], res["solo_misia"]], ignore_index=True)
    if filtro_rs:
        tutti = tutti[tutti["Ragione Sociale"].str.contains(filtro_rs, case=False, na=False)]

    shown = 0
    for _, row in tutti.iterrows():
        if shown >= max_rows:
            break
        cf = row["CF"]
        rs = row["Ragione Sociale"]
        colA, colB, colC = st.columns([3,3,2])
        colA.write(f"**CF**: {cf}")
        colB.write(f"**Ragione Sociale**: {rs if rs else '—'}")

        key = f"arch_{cf}"
        current = "Pratica presente" if cf in st.session_state.archivati else "Pratica mancante"
        choice = colC.radio("Stato", ["Pratica presente", "Pratica mancante"],
                            index=0 if current=="Pratica presente" else 1, key=key)
        if choice == "Pratica presente":
            if cf not in st.session_state.archivati:
                st.session_state.archivati.add(cf)
                upsert_archiviato(cf, rs=str(rs or ""), source="toggle")
        else:
            if cf in st.session_state.archivati:
                st.session_state.archivati.discard(cf)
                remove_archiviato(cf)
        shown += 1

    st.info(f"CF archiviati segnati: {len(st.session_state.archivati)}")

    st.subheader("Percentuali di archiviazione")
    stats = compute_archivio_stats(st.session_state.archivati, res)
    st.dataframe(stats, use_container_width=True)
    st.download_button(
        "⬇️ Scarica statistiche archiviazione (CSV)",
        stats.to_csv(index=False).encode("utf-8"),
        "statistiche_archiviazione.csv",
        "text/csv"
    )

# ===== RAGIONE SOCIALE =====
with tab_rs:
    st.write("Conteggio pratiche mancanti all'archiviazione per Ragione Sociale.")
    rs_table, flat_rows = missing_by_rs(res, st.session_state.archivati)
    st.dataframe(rs_table, use_container_width=True, height=400)
    st.download_button(
        "⬇️ Scarica riepilogo per Ragione Sociale (CSV)",
        rs_table.to_csv(index=False).encode("utf-8"),
        "ragione_sociale_riepilogo.csv",
        "text/csv"
    )

    st.divider()
    st.subheader("Elenco CF per Ragione Sociale")
    pick_rs = st.selectbox(
        "Scegli una Ragione Sociale",
        ["(tutte)"] + sorted([x for x in rs_table["Ragione Sociale"].dropna().unique() if x])
    )
    view = flat_rows.copy()
    if pick_rs != "(tutte)":
        view = view[view["Ragione Sociale"] == pick_rs]

    max_rs_rows = st.number_input("Mostra max righe", 10, 500, 50, step=10, key="max_rs_rows")
    cnt = 0
    for _, r in view.iterrows():
        if cnt >= max_rs_rows:
            break
        cf = r["CF"]
        stato = "Pratica presente" if cf in st.session_state.archivati else "Pratica mancante"
        c1, c2, c3 = st.columns([3,3,2])
        c1.write(f"**CF**: {cf}")
        c2.write(f"**Categoria**: {r['Categoria']}")
        if c3.button("Pratica presente" if stato=="Pratica mancante" else "Pratica mancante",
                     key=f"btn_{cf}"):
            if cf in st.session_state.archivati:
                st.session_state.archivati.discard(cf)
                remove_archiviato(cf)
            else:
                st.session_state.archivati.add(cf)
                upsert_archiviato(cf, rs=str(r.get("Ragione Sociale") or ""), source="rs-toggle")
        cnt += 1

