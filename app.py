"""
╔══════════════════════════════════════════════════════════════════╗
║   AgroStat v2.0 — Collecte & Analyse des Données Agricoles      ║
║   Secteur : Agriculture & Sécurité Alimentaire — Cameroun       ║
║   INF232 EC2 | Raphael Boris Mbamba | GitHub: Raph65082          ║
╚══════════════════════════════════════════════════════════════════╝
Critères :
  Idée       : Secteur agricole, alertes sécurité alimentaire par région
  Robustesse : Validation complète, gestion d'erreurs, transactions SQLite
  Efficacité : API JSON, recherche/filtre, pagination, 5 graphiques
  Fiabilité  : Contraintes SQL CHECK, journalisation, tests auto
"""

import sqlite3, csv, io, json, base64, os, logging, re
from datetime import datetime
from collections import Counter
from flask import (Flask, render_template, request, redirect,
                   url_for, jsonify, make_response, g, abort)
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

# ═══ CONFIGURATION ═══════════════════════════════════════════
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'agrostat-inf232-ec2-2026')
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH  = os.path.join(BASE_DIR, 'agrostat.db')
LOG_PATH = os.path.join(BASE_DIR, 'agrostat.log')

logging.basicConfig(filename=LOG_PATH, level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger('agrostat')

REGIONS = ["Centre","Littoral","Ouest","Sud-Ouest","Nord-Ouest",
           "Adamaoua","Nord","Extrême-Nord","Est","Sud"]
CULTURES = ["Maïs","Manioc","Cacao","Café","Plantain",
            "Arachide","Igname","Riz","Tomate","Mil/Sorgho"]
SAISONS  = ["Grande saison (Mars-Juillet)","Petite saison (Aout-Novembre)",
            "Contre-saison (irrigation)","Toute l'annee"]
DESTS    = ["Autoconsommation uniquement","Vente principalement",
            "Mixte (vente + auto-consommation)","Transformation locale"]
TERRAINS = ["Plaine","Colline","Vallee","Plateau","Bas-fond"]
EAUX     = ["Pluie uniquement","Riviere / Marigot","Forage / Puits","Irrigation modernisee"]
ENGRAIS  = ["Aucun","Engrais organiques","Engrais chimiques","Les deux"]
OUTILS   = ["Manuel (houe, machette)","Traction animale","Motorise (tracteur)","Mixte"]
NIVEAUX  = ["Aucun","Primaire","Secondaire","Superieur"]

SEUIL_CRITIQUE  = 800
SEUIL_ATTENTION = 1500
C = ['#52b788','#d4a017','#c44b1e','#3b82f6','#a78bfa','#f97316','#06b6d4','#f43f5e']

# ═══ BASE DE DONNÉES ══════════════════════════════════════════
SCHEMA = """
CREATE TABLE IF NOT EXISTS enquetes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    date_saisie  TEXT    NOT NULL,
    horodatage   TEXT    NOT NULL DEFAULT (datetime('now')),
    nom          TEXT    NOT NULL CHECK(length(trim(nom)) >= 2),
    genre        TEXT    NOT NULL CHECK(genre IN ('Masculin','Feminin')),
    age          INTEGER CHECK(age IS NULL OR (age >= 10 AND age <= 100)),
    instruction  TEXT,
    region       TEXT    NOT NULL,
    localite     TEXT,
    superficie   REAL    NOT NULL CHECK(superficie > 0 AND superficie <= 10000),
    terrain      TEXT,
    cultures     TEXT    NOT NULL,
    rendement    REAL    NOT NULL CHECK(rendement >= 0 AND rendement <= 200000),
    saison       TEXT,
    destination  TEXT,
    revenu       REAL    CHECK(revenu IS NULL OR revenu >= 0),
    eau          TEXT,
    engrais      TEXT,
    outil        TEXT,
    travailleurs INTEGER CHECK(travailleurs IS NULL OR travailleurs >= 1),
    observations TEXT
);
CREATE TABLE IF NOT EXISTS journal (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    detail TEXT,
    ip     TEXT,
    ts     TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

def get_db():
    db = getattr(g, '_db', None)
    if db is None:
        db = g._db = sqlite3.connect(DB_PATH, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
    return db

@app.teardown_appcontext
def close_db(exc):
    db = getattr(g, '_db', None)
    if db: db.close()

def init_db():
    try:
        with sqlite3.connect(DB_PATH) as db:
            db.executescript(SCHEMA)
            db.commit()
        logger.info("Base initialisee.")
    except sqlite3.Error as e:
        logger.error(f"init_db: {e}"); raise

def log_action(action, detail=''):
    try:
        db = get_db()
        db.execute("INSERT INTO journal(action,detail,ip) VALUES(?,?,?)",
                   (action, detail, request.remote_addr))
        db.commit()
    except Exception: pass

def row_to_dict(row):
    d = dict(row)
    try:
        d['cultures_list'] = json.loads(d.get('cultures') or '[]')
    except Exception:
        d['cultures_list'] = []
    return d

# ═══ VALIDATION ═══════════════════════════════════════════════
def valider(form):
    errors = []
    nom = form.get('nom','').strip()
    if len(nom) < 2: errors.append("Nom trop court (min 2 car.).")
    if not re.match(r"^[A-Za-z\u00C0-\u00FF\s'\-]{2,80}$", nom):
        errors.append("Nom invalide (caracteres speciaux non admis).")

    genre = form.get('genre','').strip()
    if genre not in ('Masculin','Feminin'): errors.append("Genre invalide.")

    region = form.get('region','').strip()
    if region not in REGIONS: errors.append("Region invalide.")

    cultures = [c for c in form.getlist('cultures') if c in CULTURES]
    if not cultures: errors.append("Selectionnez au moins une culture.")

    superficie = rendement = None
    try:
        superficie = float(form.get('superficie',0))
        if not (0 < superficie <= 10000): raise ValueError
    except (ValueError,TypeError): errors.append("Superficie invalide (0.1 – 10 000 ha).")

    try:
        rendement = float(form.get('rendement',-1))
        if not (0 <= rendement <= 200000): raise ValueError
    except (ValueError,TypeError): errors.append("Rendement invalide (0 – 200 000 kg/ha).")

    def opt_int(k, lo=None, hi=None):
        v = form.get(k,'').strip()
        if not v: return None
        try:
            vi = int(v)
            if lo is not None and vi < lo: return None
            if hi is not None and vi > hi: return None
            return vi
        except ValueError: return None

    def opt_float(k):
        v = form.get(k,'').strip()
        if not v: return None
        try: return max(0.0, float(v))
        except ValueError: return None

    def opt_choice(k, lst):
        v = form.get(k,'').strip()
        return v if v in lst else None

    if errors:
        return False, " | ".join(errors), {}

    return True, None, dict(
        nom=nom, genre=genre, region=region,
        cultures=json.dumps(cultures, ensure_ascii=False),
        superficie=superficie, rendement=rendement,
        age=opt_int('age',10,100),
        instruction=opt_choice('instruction', NIVEAUX),
        localite=(form.get('localite','').strip()[:100] or None),
        terrain=opt_choice('terrain', TERRAINS),
        saison=opt_choice('saison', SAISONS),
        destination=opt_choice('destination', DESTS),
        revenu=opt_float('revenu'),
        eau=opt_choice('eau', EAUX),
        engrais=opt_choice('engrais', ENGRAIS),
        outil=opt_choice('outil', OUTILS),
        travailleurs=opt_int('travailleurs',1,500),
        observations=(form.get('observations','').strip()[:500] or None),
    )

# ═══ ROUTES ══════════════════════════════════════════════════
@app.route('/')
def accueil():
    db = get_db()
    try:
        total    = db.execute("SELECT COUNT(*) FROM enquetes").fetchone()[0]
        nb_reg   = db.execute("SELECT COUNT(DISTINCT region) FROM enquetes").fetchone()[0]
        moy_r    = db.execute("SELECT AVG(rendement) FROM enquetes").fetchone()[0]
        rows_c   = db.execute("SELECT cultures FROM enquetes").fetchall()
        cult_set = set()
        for r in rows_c: cult_set.update(json.loads(r[0] or '[]'))
        critiques = db.execute("SELECT COUNT(*) FROM enquetes WHERE rendement<?",
                               (SEUIL_CRITIQUE,)).fetchone()[0]
        attention = db.execute("SELECT COUNT(*) FROM enquetes WHERE rendement>=? AND rendement<?",
                               (SEUIL_CRITIQUE, SEUIL_ATTENTION)).fetchone()[0]
        recentes  = [row_to_dict(r) for r in
                     db.execute("SELECT * FROM enquetes ORDER BY id DESC LIMIT 5").fetchall()]
    except sqlite3.Error as e:
        logger.error(f"accueil: {e}")
        total=nb_reg=critiques=attention=0; moy_r=None; cult_set=set(); recentes=[]

    return render_template('accueil.html',
        total=total, nb_regions=nb_reg, nb_cultures=len(cult_set),
        moy_rend=round(moy_r,0) if moy_r else 0,
        critiques=critiques, attention=attention, satisf=total-critiques-attention,
        recentes=recentes)

@app.route('/collecte', methods=['GET','POST'])
def collecte():
    message = None; form_vals = {}
    if request.method == 'POST':
        ok, err, data = valider(request.form)
        if not ok:
            message = ('error', f'Erreur : {err}')
            form_vals = dict(request.form)
        else:
            try:
                db = get_db()
                db.execute("""
                    INSERT INTO enquetes
                    (date_saisie,horodatage,nom,genre,age,instruction,region,localite,
                     superficie,terrain,cultures,rendement,saison,destination,revenu,
                     eau,engrais,outil,travailleurs,observations)
                    VALUES (?,datetime('now'),?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (datetime.now().strftime('%d/%m/%Y'),
                      data['nom'],data['genre'],data['age'],data['instruction'],
                      data['region'],data['localite'],data['superficie'],data['terrain'],
                      data['cultures'],data['rendement'],data['saison'],data['destination'],
                      data['revenu'],data['eau'],data['engrais'],data['outil'],
                      data['travailleurs'],data['observations']))
                db.commit()
                log_action('INSERT', f"{data['nom']} / {data['region']}")
                logger.info(f"INSERT enquete: {data['nom']} {data['region']}")
                message = ('success', f"Enquete de {data['nom']} enregistree !")
            except sqlite3.IntegrityError as e:
                message = ('error', f"Contrainte SQL : {e}")
                logger.error(f"IntegrityError: {e}")
            except sqlite3.Error as e:
                message = ('error', "Erreur base de donnees.")
                logger.error(f"SQLite INSERT: {e}")
    return render_template('collecte.html',
        regions=REGIONS, cultures=CULTURES, saisons=SAISONS,
        destinations=DESTS, terrains=TERRAINS, eaux=EAUX,
        engrais_list=ENGRAIS, outils=OUTILS, niveaux=NIVEAUX,
        message=message, form_vals=form_vals)

@app.route('/donnees')
def donnees():
    db = get_db(); PAR_PAGE = 15
    page=max(1,request.args.get('page',1,type=int))
    q=request.args.get('q','').strip()
    region_f=request.args.get('region','').strip()
    try:
        sql="FROM enquetes WHERE 1=1"; p=[]
        if q:
            sql+=" AND (nom LIKE ? OR localite LIKE ? OR observations LIKE ?)"
            p+=[f'%{q}%']*3
        if region_f in REGIONS:
            sql+=" AND region=?"; p.append(region_f)
        total_rows=db.execute(f"SELECT COUNT(*) {sql}",p).fetchone()[0]
        rows=db.execute(f"SELECT * {sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                        p+[PAR_PAGE,(page-1)*PAR_PAGE]).fetchall()
        data=[row_to_dict(r) for r in rows]
        nb_pages=max(1,(total_rows+PAR_PAGE-1)//PAR_PAGE)
    except sqlite3.Error as e:
        logger.error(f"donnees: {e}"); data=[]; total_rows=0; nb_pages=1
    return render_template('donnees.html',
        data=data,total=total_rows,page=page,nb_pages=nb_pages,
        q=q,region_f=region_f,regions=REGIONS)

@app.route('/donnees/supprimer/<int:eid>', methods=['POST'])
def supprimer(eid):
    db=get_db()
    try:
        row=db.execute("SELECT nom FROM enquetes WHERE id=?",(eid,)).fetchone()
        if not row: abort(404)
        db.execute("DELETE FROM enquetes WHERE id=?",(eid,)); db.commit()
        log_action('DELETE',f"ID={eid}")
    except sqlite3.Error as e: logger.error(f"supprimer: {e}")
    return redirect(url_for('donnees'))

@app.route('/donnees/tout-supprimer', methods=['POST'])
def tout_supprimer():
    db=get_db()
    try:
        n=db.execute("SELECT COUNT(*) FROM enquetes").fetchone()[0]
        db.execute("DELETE FROM enquetes")
        db.execute("DELETE FROM sqlite_sequence WHERE name='enquetes'")
        db.commit(); log_action('DELETE_ALL',f"{n} enregistrements")
    except sqlite3.Error as e: logger.error(f"tout_supprimer: {e}")
    return redirect(url_for('donnees'))

@app.route('/donnees/export-csv')
def export_csv():
    db=get_db()
    try:
        rows=db.execute("SELECT * FROM enquetes ORDER BY id").fetchall()
        out=io.StringIO()
        w=csv.writer(out,quoting=csv.QUOTE_ALL)
        w.writerow(['ID','Date','Horodatage','Nom','Genre','Age','Instruction',
                    'Region','Localite','Superficie_ha','Terrain','Cultures',
                    'Rendement_kg_ha','Saison','Destination','Revenu_FCFA',
                    'Eau','Engrais','Outil','Travailleurs','Observations'])
        for r in rows:
            d=dict(r)
            w.writerow([d['id'],d['date_saisie'],d.get('horodatage',''),
                d['nom'],d['genre'],d.get('age',''),d.get('instruction',''),
                d['region'],d.get('localite',''),d['superficie'],d.get('terrain',''),
                ' | '.join(json.loads(d.get('cultures','[]'))),
                d['rendement'],d.get('saison',''),d.get('destination',''),
                d.get('revenu',''),d.get('eau',''),d.get('engrais',''),
                d.get('outil',''),d.get('travailleurs',''),d.get('observations','')])
        log_action('EXPORT',f"{len(rows)} lignes")
        resp=make_response('\ufeff'+out.getvalue())
        resp.headers['Content-Type']='text/csv; charset=utf-8-sig'
        resp.headers['Content-Disposition']=\
            f'attachment; filename=agrostat_{datetime.now().strftime("%Y%m%d_%H%M")}.csv'
        return resp
    except Exception as e:
        logger.error(f"export_csv: {e}"); abort(500)

# ═══ API JSON ════════════════════════════════════════════════
@app.route('/api/stats')
def api_stats():
    db=get_db()
    try:
        rows=db.execute("SELECT * FROM enquetes").fetchall()
        if not rows: return jsonify({'total':0,'message':'Aucune donnee'})
        data=[row_to_dict(r) for r in rows]
        df=pd.DataFrame(data)
        for col in ['rendement','superficie','age','revenu']:
            df[col]=pd.to_numeric(df[col],errors='coerce')
        cult_all=[]
        for c in df['cultures_list']: cult_all.extend(c)
        return jsonify({
            'total':        len(data),
            'nb_regions':   int(df['region'].nunique()),
            'rendement':    _sd(df['rendement'].dropna().tolist()),
            'superficie':   _sd(df['superficie'].dropna().tolist()),
            'top_cultures': dict(Counter(cult_all).most_common(5)),
            'par_region':   df['region'].value_counts().to_dict(),
            'par_genre':    df['genre'].value_counts().to_dict(),
            'alertes': {
                'critiques': int((df['rendement']<SEUIL_CRITIQUE).sum()),
                'attention': int(((df['rendement']>=SEUIL_CRITIQUE)&(df['rendement']<SEUIL_ATTENTION)).sum()),
            },
            'genere_le': datetime.now().isoformat()
        })
    except Exception as e:
        return jsonify({'error':str(e)}),500

def _sd(values):
    if not values: return {}
    a=np.array(values,dtype=float)
    return dict(n=int(len(a)),min=round(float(a.min()),2),max=round(float(a.max()),2),
                moyenne=round(float(a.mean()),2),mediane=round(float(np.median(a)),2),
                ecart_type=round(float(a.std()),2),
                q1=round(float(np.percentile(a,25)),2),
                q3=round(float(np.percentile(a,75)),2))

# ═══ ANALYSE ════════════════════════════════════════════════
BG='#1a3a2a'; AX='#223830'; TXT='#d8f0e0'; GRD='#2e5040'

def style(ax,title='',grid_axis='y'):
    ax.set_facecolor(AX)
    ax.tick_params(colors=TXT,labelsize=8)
    for sp in ax.spines.values(): sp.set_color(GRD)
    ax.xaxis.label.set_color(TXT); ax.yaxis.label.set_color(TXT)
    if title: ax.set_title(title,color=TXT,fontsize=9.5,fontweight='bold',pad=7)
    if grid_axis: ax.grid(axis=grid_axis,color=GRD,lw=0.5,alpha=0.7)

def fig_to_b64(fig):
    buf=io.BytesIO()
    fig.savefig(buf,format='png',dpi=130,bbox_inches='tight',facecolor=fig.get_facecolor())
    buf.seek(0); b64=base64.b64encode(buf.read()).decode(); plt.close(fig); return b64

def calc_stats(vals):
    arr=[v for v in vals if v is not None]
    return _sd(arr) if arr else None

@app.route('/analyse')
def analyse():
    db=get_db()
    try:
        rows=db.execute("SELECT * FROM enquetes").fetchall()
    except sqlite3.Error as e:
        logger.error(f"analyse DB: {e}")
        return render_template('analyse.html',vide=True,erreur=str(e))
    if not rows:
        return render_template('analyse.html',vide=True,erreur=None)

    data=[row_to_dict(r) for r in rows]
    df=pd.DataFrame(data)
    for col in ['rendement','superficie','age','revenu','travailleurs']:
        df[col]=pd.to_numeric(df[col],errors='coerce')

    stats=dict(
        rendement  =calc_stats(df['rendement'].dropna().tolist()),
        superficie =calc_stats(df['superficie'].dropna().tolist()),
        age        =calc_stats(df['age'].dropna().tolist()),
        travailleurs=calc_stats(df['travailleurs'].dropna().tolist()),
        revenu     =calc_stats(df['revenu'].dropna().tolist()),
    )
    critiques=int((df['rendement']<SEUIL_CRITIQUE).sum())
    attention=int(((df['rendement']>=SEUIL_CRITIQUE)&(df['rendement']<SEUIL_ATTENTION)).sum())
    kpis=dict(
        total=len(data),
        rendement_moy=round(df['rendement'].mean(),0) if df['rendement'].notna().any() else 0,
        superficie_moy=round(df['superficie'].mean(),2) if df['superficie'].notna().any() else 0,
        nb_regions=int(df['region'].nunique()),
        revenu_moy=round(df['revenu'].dropna().mean(),0) if df['revenu'].dropna().shape[0] else None,
        critiques=critiques, attention=attention, satisf=len(data)-critiques-attention
    )
    freq_region=df['region'].value_counts().to_dict()
    freq_genre=df['genre'].value_counts().to_dict()
    freq_eau=df['eau'].dropna().value_counts().to_dict()
    freq_engrais=df['engrais'].dropna().value_counts().to_dict()
    freq_outil=df['outil'].dropna().value_counts().to_dict()
    freq_dest=df['destination'].dropna().value_counts().to_dict()
    cult_all=[]
    for c in df['cultures_list']: cult_all.extend(c)
    freq_cultures=dict(Counter(cult_all).most_common(10))

    graphs=[]

    # G1 : Régions + Cultures
    try:
        fig,(a1,a2)=plt.subplots(1,2,figsize=(13,4.8)); fig.patch.set_facecolor(BG)
        if freq_region:
            lb=list(freq_region.keys())[:8]; vb=[freq_region[l] for l in lb]
            b=a1.barh(lb,vb,color=C[:len(lb)],height=0.6)
            a1.bar_label(b,fmt='%d',color=TXT,padding=4,fontsize=8); a1.invert_yaxis()
            style(a1,'Enquetes par region',grid_axis='x')
        if freq_cultures:
            lc=list(freq_cultures.keys()); vc=list(freq_cultures.values())
            b2=a2.bar(range(len(lc)),vc,color=C[:len(lc)],width=0.6)
            a2.bar_label(b2,fmt='%d',color=TXT,padding=3,fontsize=8)
            a2.set_xticks(range(len(lc))); a2.set_xticklabels(lc,rotation=32,ha='right',fontsize=8)
            style(a2,'Cultures pratiquees')
        fig.tight_layout(pad=1.8); graphs.append(fig_to_b64(fig))
    except Exception as e: logger.error(f"G1:{e}"); graphs.append(None)

    # G2 : Genre (pie) + Eau (barh)
    try:
        fig,(a3,a4)=plt.subplots(1,2,figsize=(13,4.8)); fig.patch.set_facecolor(BG)
        if freq_genre:
            cg=[C[0] if k=='Masculin' else C[1] for k in freq_genre]
            _,tx,at=a3.pie(freq_genre.values(),labels=freq_genre.keys(),autopct='%1.1f%%',
                colors=cg,startangle=90,textprops={'color':TXT,'fontsize':9},
                wedgeprops={'edgecolor':BG,'linewidth':2})
            for a_ in at: a_.set_color(BG); a_.set_fontweight('bold')
            a3.set_facecolor(BG); a3.set_title('Repartition par genre',color=TXT,fontsize=9.5,fontweight='bold',pad=7)
        if freq_eau:
            le=list(freq_eau.keys()); ve=list(freq_eau.values())
            b4=a4.barh(le,ve,color=[C[2],C[3],C[0],C[1]][:len(le)],height=0.55)
            a4.bar_label(b4,fmt='%d',color=TXT,padding=4,fontsize=8); a4.invert_yaxis()
            style(a4,"Sources d'eau",grid_axis='x')
        fig.tight_layout(pad=1.8); graphs.append(fig_to_b64(fig))
    except Exception as e: logger.error(f"G2:{e}"); graphs.append(None)

    # G3 : Histogramme rendement + Boxplot superficie
    try:
        fig,(a5,a6)=plt.subplots(1,2,figsize=(13,4.8)); fig.patch.set_facecolor(BG)
        rends=df['rendement'].dropna().tolist()
        if rends:
            nb=min(12,max(3,len(rends)//2))
            a5.hist(rends,bins=nb,color=C[0],edgecolor=BG,lw=0.8,alpha=0.9)
            a5.axvline(np.mean(rends),color=C[1],lw=2,ls='--',label=f'Moy:{np.mean(rends):.0f}')
            a5.axvline(np.median(rends),color=C[2],lw=2,ls=':',label=f'Med:{np.median(rends):.0f}')
            a5.axvspan(0,SEUIL_CRITIQUE,alpha=0.07,color=C[2])
            a5.axvspan(SEUIL_CRITIQUE,SEUIL_ATTENTION,alpha=0.05,color=C[1])
            a5.legend(facecolor=AX,labelcolor=TXT,fontsize=7.5)
            style(a5,'Distribution rendement (kg/ha)')
            a5.set_xlabel('Rendement (kg/ha)'); a5.set_ylabel('Frequence')
        sups=df['superficie'].dropna().tolist()
        if sups:
            a6.boxplot(sups,patch_artist=True,
                medianprops={'color':C[1],'linewidth':2.5},
                boxprops={'facecolor':C[0],'alpha':0.75},
                whiskerprops={'color':TXT,'linewidth':1.2},
                capprops={'color':TXT,'linewidth':1.5},
                flierprops={'markerfacecolor':C[2],'marker':'D','markersize':5})
            style(a6,'Boxplot Superficie (ha)')
            a6.set_ylabel('Superficie (ha)'); a6.set_xticklabels(['Superficie'],color=TXT)
        fig.tight_layout(pad=1.8); graphs.append(fig_to_b64(fig))
    except Exception as e: logger.error(f"G3:{e}"); graphs.append(None)

    # G4 : Engrais + Outil (pie)
    try:
        fig,(a7,a8)=plt.subplots(1,2,figsize=(13,4.5)); fig.patch.set_facecolor(BG)
        if freq_engrais:
            se={k[:22]+'...' if len(k)>22 else k:v for k,v in freq_engrais.items()}
            b7=a7.bar(range(len(se)),list(se.values()),color=C[:len(se)],width=0.55)
            a7.bar_label(b7,fmt='%d',color=TXT,padding=3,fontsize=8)
            a7.set_xticks(range(len(se))); a7.set_xticklabels(list(se.keys()),rotation=22,ha='right',fontsize=8)
            style(a7,'Utilisation des engrais')
        else:
            a7.set_facecolor(AX); a7.text(0.5,0.5,'Pas de donnees',ha='center',va='center',color=TXT,transform=a7.transAxes)
            a7.set_title('Engrais',color=TXT,fontsize=9.5,fontweight='bold')
        if freq_outil:
            so={k[:24]+'...' if len(k)>24 else k:v for k,v in freq_outil.items()}
            _,tx,at=a8.pie(so.values(),labels=so.keys(),autopct='%1.1f%%',
                colors=C[:len(so)],startangle=140,
                textprops={'color':TXT,'fontsize':8},wedgeprops={'edgecolor':BG,'linewidth':1.5})
            for a_ in at: a_.set_color(BG); a_.set_fontweight('bold')
            a8.set_facecolor(BG); a8.set_title('Outillage principal',color=TXT,fontsize=9.5,fontweight='bold')
        fig.tight_layout(pad=1.8); graphs.append(fig_to_b64(fig))
    except Exception as e: logger.error(f"G4:{e}"); graphs.append(None)

    # G5 : Destination (pie) + Rendement moyen par région (barh coloré par alerte)
    try:
        fig,(a9,a10)=plt.subplots(1,2,figsize=(13,4.8)); fig.patch.set_facecolor(BG)
        if freq_dest:
            sd={k[:25]+'...' if len(k)>25 else k:v for k,v in freq_dest.items()}
            _,tx,at=a9.pie(sd.values(),labels=sd.keys(),autopct='%1.0f%%',
                colors=C[:len(sd)],startangle=100,
                textprops={'color':TXT,'fontsize':7.5},wedgeprops={'edgecolor':BG,'linewidth':1.5})
            for a_ in at: a_.set_color(BG); a_.set_fontweight('bold')
            a9.set_facecolor(BG); a9.set_title('Destination de la production',color=TXT,fontsize=9.5,fontweight='bold')
        rend_reg=df.groupby('region')['rendement'].mean().dropna().sort_values()
        if len(rend_reg):
            cr=[C[2] if v<SEUIL_CRITIQUE else (C[1] if v<SEUIL_ATTENTION else C[0]) for v in rend_reg.values]
            b10=a10.barh(rend_reg.index.tolist(),rend_reg.values,color=cr,height=0.6)
            a10.bar_label(b10,fmt='%.0f',color=TXT,padding=4,fontsize=7.5)
            a10.axvline(SEUIL_CRITIQUE,color=C[2],lw=1.2,ls='--',alpha=0.7)
            a10.axvline(SEUIL_ATTENTION,color=C[1],lw=1.2,ls='--',alpha=0.7)
            style(a10,'Rendement moyen/region (kg/ha)',grid_axis='x')
        fig.tight_layout(pad=1.8); graphs.append(fig_to_b64(fig))
    except Exception as e: logger.error(f"G5:{e}"); graphs.append(None)

    return render_template('analyse.html', vide=False, erreur=None,
        kpis=kpis, stats=stats, freq_region=freq_region,
        freq_genre=freq_genre, freq_cultures=freq_cultures,
        freq_engrais=freq_engrais, freq_eau=freq_eau, freq_dest=freq_dest,
        graphs=graphs, SEUIL_CRITIQUE=SEUIL_CRITIQUE, SEUIL_ATTENTION=SEUIL_ATTENTION)

# ═══ GESTION ERREURS ═════════════════════════════════════════
@app.errorhandler(404)
def e404(e): return render_template('erreur.html',code=404,msg="Page introuvable."),404

@app.errorhandler(500)
def e500(e):
    logger.error(f"500: {e}")
    return render_template('erreur.html',code=500,msg="Erreur serveur. Voir agrostat.log."),500

# ═══ ENTRÉE ══════════════════════════════════════════════════
if __name__ == '__main__':
    init_db()
    debug=os.environ.get('FLASK_DEBUG','false').lower()=='true'
    port=int(os.environ.get('PORT',5000))
    logger.info(f"AgroStat demarre sur port {port}")
    app.run(debug=debug, host='0.0.0.0', port=port)
