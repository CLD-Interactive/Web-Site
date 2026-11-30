"""
CLD-CORE // RENTAL — gestionnaire du catalogue de location (dry rent)

Double-clic : une petite fenêtre s'ouvre et l'éditeur s'ouvre dans le navigateur.
Un seul fichier : l'interface est incluse plus bas (EDITEUR_HTML).
Fermer la fenêtre arrête le serveur local.

- Les articles sont gardés dans data/rental.json (avec les notes internes).
- Les images sont gardées dans images/ (redimensionnées par le navigateur avant l'envoi).
- « EXPORTER POUR LE SITE » crée le dossier rental/ (à côté de ce fichier), identique au repo :
      rental/rentalData.json
      rental/images/<images>
  Il suffit de glisser ce dossier rental dans « Add file > Upload files » à la racine du repo sur GitHub.

Python seulement (aucune librairie à installer).
"""

import base64
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import traceback
import unicodedata
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import ProxyHandler, build_opener

ICI = Path(__file__).resolve().parent
DATA = ICI / "data" / "rental.json"
IMAGES = ICI / "images"
SITE_DOSSIER = "rental"                # un seul dossier à mettre à jour dans le repo
EXPORT = ICI / SITE_DOSSIER            # créé à côté du .pyw, prêt à glisser sur GitHub
SITE_JSON = "rentalData.json"          # rental/rentalData.json
SITE_IMAGES = "images"                 # rental/images/

APP = "CLD-CORE // RENTAL"
PORT_DEPART = 8920  # plage 8920–8939 (SEAO 8765+, LOC-MTL 8900+)
JOURNAL = ICI / "erreur.log"
verrou = threading.Lock()

# Champs gardés seulement dans l'outil, jamais exportés sur le site
CHAMPS_PRIVES = {"note_interne"}


# ── Données ──────────────────────────────────────────────────
REGLAGES_DEFAUT = {"general": 1.0, "saisons": []}


def charger():
    data = json.loads(DATA.read_text(encoding="utf-8")) if DATA.exists() else {"items": []}
    data.setdefault("reglages", json.loads(json.dumps(REGLAGES_DEFAUT)))
    return data


def sauver(data):
    DATA.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(DATA)


def slug(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s or "article"


def id_unique(nom, existants):
    base, n, iid = slug(nom), 1, slug(nom)
    while iid in existants:
        n += 1
        iid = f"{base}-{n}"
    return iid


def nombre(v):
    if v in (None, ""):
        return None
    try:
        return round(float(str(v).replace(",", ".").replace("$", "").strip()), 2)
    except ValueError:
        return None


def nettoyer_item(it):
    """Normalise un article reçu de l'éditeur."""
    return {
        "id": it.get("id") or "",
        "nom": str(it.get("nom") or "").strip(),
        "categorie": str(it.get("categorie") or "").strip(),
        "description": str(it.get("description") or "").strip(),
        "details": [d.strip() for d in (it.get("details") or []) if str(d).strip()],
        "qte": int(nombre(it.get("qte")) or 1),
        "prix": {k: nombre((it.get("prix") or {}).get(k)) for k in ("j3", "s", "m")},
        "images": [str(i) for i in (it.get("images") or []) if str(i).strip()],
        "visible": bool(it.get("visible", True)),
        "note_interne": str(it.get("note_interne") or "").strip(),
    }


def nettoyer_reglages(r):
    """Multiplicateur général + saisons (dates MM-JJ, qui peuvent chevaucher le jour de l'an)."""
    def mult(v):
        m = nombre(v)
        if m is None or m <= 0:
            raise ValueError("Un multiplicateur doit être un nombre plus grand que 0 (ex. 1.25).")
        return m

    def date(v, champ, nom):
        v = str(v or "").strip()
        m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", v)
        if not m or not (1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31):
            raise ValueError(f"Saison « {nom} » : la date {champ} doit être au format MM-JJ (ex. 06-15).")
        return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"

    saisons = []
    for x in r.get("saisons") or []:
        nom = str(x.get("nom") or "").strip() or "Saison"
        saisons.append({"nom": nom, "debut": date(x.get("debut"), "de début", nom),
                        "fin": date(x.get("fin"), "de fin", nom), "mult": mult(x.get("mult"))})
    return {"general": mult(r.get("general", 1)), "saisons": saisons}


def sauver_reglages(r):
    data = charger()
    data["reglages"] = nettoyer_reglages(r)
    sauver(data)
    return data["reglages"]


def sauver_item(it):
    data = charger()
    it = nettoyer_item(it)
    if not it["nom"]:
        raise ValueError("Le nom est obligatoire.")
    ids = {x["id"] for x in data["items"]}
    if not it["id"] or it["id"] not in ids:
        it["id"] = id_unique(it["nom"], ids)
        data["items"].append(it)
    else:
        data["items"] = [it if x["id"] == it["id"] else x for x in data["items"]]
    sauver(data)
    return it


def supprimer_item(iid):
    data = charger()
    data["items"] = [x for x in data["items"] if x["id"] != iid]
    sauver(data)


def deplacer_item(iid, sens):
    data = charger()
    items = data["items"]
    i = next((k for k, x in enumerate(items) if x["id"] == iid), None)
    j = None if i is None else i + (1 if sens > 0 else -1)
    if i is not None and 0 <= j < len(items):
        items[i], items[j] = items[j], items[i]
        sauver(data)


def recevoir_image(nom, data_url):
    """Image envoyée par le navigateur (déjà redimensionnée en JPEG)."""
    m = re.match(r"data:image/(\w+);base64,(.+)", data_url or "", re.S)
    if not m:
        raise ValueError("Image invalide.")
    ext = {"jpeg": "jpg"}.get(m.group(1), m.group(1))
    IMAGES.mkdir(parents=True, exist_ok=True)
    base = slug(Path(nom or "image").stem)
    fichier, n = f"{base}.{ext}", 1
    while (IMAGES / fichier).exists():
        n += 1
        fichier = f"{base}-{n}.{ext}"
    (IMAGES / fichier).write_bytes(base64.b64decode(m.group(2)))
    return fichier


def exporter():
    """Crée rental/ : le dossier exact à déposer à la racine du repo."""
    data = charger()
    if EXPORT.exists():
        shutil.rmtree(EXPORT)
    dossier_img = EXPORT / SITE_IMAGES
    dossier_img.mkdir(parents=True)
    items = []
    for it in data["items"]:
        if not it.get("visible", True):
            continue
        public = {k: v for k, v in it.items() if k not in CHAMPS_PRIVES and k != "visible"}
        public["images"] = []
        for img in it.get("images", []):
            src = IMAGES / img
            if src.is_file():
                shutil.copy2(src, dossier_img / img)
                # chemin vu depuis location.html, à la racine du site
                public["images"].append(f"{SITE_DOSSIER}/{SITE_IMAGES}/{img}")
        items.append(public)
    site = {
        "maj": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "prix_regle": "3 jours, 1 semaine (7 jours), 1 mois (30 jours) ; entre deux : au pro rata ; "
                      "moins de 3 jours : prix 3 jours ; plus d'un mois : prix du mois au pro rata. "
                      "Prix final = prix de base x multiplicateur général x multiplicateur de la saison "
                      "où tombe la date de début.",
        # Multiplicateurs appliqués par la page du site selon la date de début de location
        "tarifs": data["reglages"],
        "items": items,
    }
    (EXPORT / SITE_JSON).write_text(json.dumps(site, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"dossier": str(EXPORT), "articles": len(items),
            "images": sum(len(i["images"]) for i in items)}


def ouvrir_dossier(p):
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(p)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])


def fichier_sur(base, nom):
    p = (base / unquote(nom)).resolve()
    return p if p.is_file() and base.resolve() in p.parents else None


# ── Serveur local ────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _envoyer(self, code, corps, type_="application/json; charset=utf-8"):
        data = corps if isinstance(corps, bytes) else json.dumps(corps, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", type_)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _fichier(self, p):
        if not p:
            return self._envoyer(404, {"erreur": "introuvable"})
        t = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if t.startswith("text/"):
            t += "; charset=utf-8"
        self._envoyer(200, p.read_bytes(), t)

    def do_GET(self):
        # Une erreur pendant une requête fermait la connexion sans réponse (ERR_EMPTY_RESPONSE) :
        # on l'affiche plutôt dans la page et on la garde dans erreur.log.
        try:
            self._get()
        except Exception:
            self._erreur()

    def _journal(self):
        """Ajoute l'erreur en cours à erreur.log (un .pyw n'a pas de console)."""
        detail = traceback.format_exc()
        try:
            with open(JOURNAL, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%d %H:%M} {self.command} {self.path}\n{detail}\n")
        except OSError:
            pass
        return detail

    def _erreur(self):
        detail = self._journal()
        try:
            page = (f"<pre style='font:16px Consolas,monospace;color:#ff4d6d;background:#0a0f1f;padding:1rem'>"
                    f"{APP} : erreur sur {self.path}\n\n{detail}\nDétail aussi dans : {JOURNAL}</pre>")
            self._envoyer(500, page.encode("utf-8"), "text/html; charset=utf-8")
        except OSError:
            pass

    def _get(self):
        u = urlparse(self.path)
        if u.path == "/api/ping":  # sert à vérifier que c'est bien cet outil qui répond sur le port
            self._envoyer(200, {"app": APP})
        elif u.path in ("/", "/index.html"):
            # L'interface est incluse dans ce fichier : un seul fichier à copier ou synchroniser.
            self._envoyer(200, EDITEUR_HTML.encode("utf-8"), "text/html; charset=utf-8")
        elif u.path == "/api/items":
            with verrou:
                self._envoyer(200, charger())
        elif u.path.startswith("/images/"):
            self._fichier(fichier_sur(IMAGES, u.path[len("/images/"):]))
        else:
            self._envoyer(404, {"erreur": "introuvable"})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        corps = json.loads(self.rfile.read(n) or b"{}") if n else {}
        try:
            with verrou:
                if u.path == "/api/item":
                    self._envoyer(200, {"item": sauver_item(corps)})
                elif u.path == "/api/supprimer":
                    supprimer_item(corps.get("id"))
                    self._envoyer(200, {"ok": True})
                elif u.path == "/api/deplacer":
                    deplacer_item(corps.get("id"), corps.get("sens", 1))
                    self._envoyer(200, charger())
                elif u.path == "/api/image":
                    self._envoyer(200, {"fichier": recevoir_image(corps.get("nom"), corps.get("data"))})
                elif u.path == "/api/reglages":
                    self._envoyer(200, {"reglages": sauver_reglages(corps)})
                elif u.path == "/api/exporter":
                    res = exporter()
                    if corps.get("ouvrir", True):
                        ouvrir_dossier(ICI)  # montre le dossier rental à glisser
                    self._envoyer(200, res)
                else:
                    self._envoyer(404, {"erreur": "introuvable"})
        except Exception as e:
            self._journal()
            self._envoyer(500, {"erreur": str(e)})


class Serveur(ThreadingHTTPServer):
    """Serveur local qui prend son port en exclusivité.

    Sous Windows, le réglage par défaut (SO_REUSEADDR) permet de « partager » un port déjà
    utilisé par un autre programme : le navigateur tombe alors sur l'autre programme.
    Ici, si le port est pris, la création échoue et on passe au port suivant."""
    allow_reuse_address = False
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def repond(port):
    """Vrai si c'est bien cet outil qui répond sur ce port (sans passer par un proxy)."""
    try:
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/ping", timeout=3) as r:
            return json.loads(r.read()).get("app") == APP
    except Exception:
        return False


def demarrer_serveur():
    essais = []
    for port in range(PORT_DEPART, PORT_DEPART + 20):
        try:
            srv = Serveur(("127.0.0.1", port), Handler)
        except OSError as e:
            essais.append(f"{port} : {e}")
            continue
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        if repond(port):
            return srv, port
        essais.append(f"{port} : pas de réponse")
        srv.shutdown()
        srv.server_close()
    raise RuntimeError("Aucun port libre entre {} et {}.\n{}".format(
        PORT_DEPART, PORT_DEPART + 19, "\n".join(essais)))


# ── Fenêtre launcher ─────────────────────────────────────────
CAISSE = [  # caisse de transport (road case) 8-bit
    "..################..",
    ".#................#.",
    ".#.##..........##.#.",
    ".#.##..........##.#.",
    ".#................#.",
    ".##################.",
    ".#......####......#.",
    ".#......#..#......#.",
    ".#......####......#.",
    ".#................#.",
    ".#.##..........##.#.",
    ".#.##..........##.#.",
    ".#................#.",
    "..################..",
]


def fenetre(url):
    import tkinter as tk

    bg, cyan, mag = "#0a0f1f", "#19e3f0", "#e040fb"
    root = tk.Tk()
    root.title("CLD-CORE // RENTAL")
    root.configure(bg=bg)
    root.resizable(False, False)
    px = 6
    cv = tk.Canvas(root, width=len(CAISSE[0]) * px, height=len(CAISSE) * px, bg=bg, highlightthickness=0)
    cv.pack(padx=40, pady=(28, 8))
    for y, ligne in enumerate(CAISSE):
        t = y / (len(CAISSE) - 1)
        r, g, b = int(0x19 * (1 - t) + 0xe0 * t), int(0xe3 * (1 - t) + 0x40 * t), int(0xf0 * (1 - t) + 0xfb * t)
        col = f"#{r:02x}{g:02x}{b:02x}"
        for x, c in enumerate(ligne):
            if c == "#":
                cv.create_rectangle(x * px, y * px, x * px + px - 1, y * px + px - 1, fill=col, outline="")
    tk.Label(root, text="CLD-CORE // RENTAL", fg=cyan, bg=bg, font=("Consolas", 16, "bold")).pack()
    tk.Label(root, text=f"{len(charger()['items'])} articles · catalogue de location", fg="#6f7fae", bg=bg,
             font=("Consolas", 10)).pack(pady=(0, 16))
    tk.Button(root, text="▶  OUVRIR L'ÉDITEUR", command=lambda: webbrowser.open(url),
              fg=bg, bg=cyan, activebackground=mag, activeforeground=bg,
              font=("Consolas", 13, "bold"), relief="flat", padx=22, pady=10, cursor="hand2", bd=0).pack(pady=(0, 10))
    tk.Label(root, text=url, fg="#33407a", bg=bg, font=("Consolas", 9)).pack(pady=(0, 20))
    root.after(400, lambda: webbrowser.open(url))
    root.mainloop()


# ── Interface (éditeur dans le navigateur) ──────────────────
# Incluse ici plutôt que dans un fichier à part : Google Drive peut renommer les fichiers
# synchronisés (« editeur (1).html ») et l'outil ne trouvait plus son interface.
EDITEUR_HTML = r'''<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>CLD-CORE // RENTAL</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Silkscreen&family=VT323&display=swap" rel="stylesheet">
<style>
  :root {
    --bg: #0a0f1f;
    --panel: #0f1730;
    --line: #22305e;
    --cyan: #19e3f0;
    --mag: #e040fb;
    --green: #39ff88;
    --text: #d6e4ff;
    --muted: #6f7fae;
    --danger: #ff4d6d;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: 'VT323', Consolas, monospace;
    font-size: 20px;
    line-height: 1.25;
    min-height: 100vh;
  }
  /* scanlines légères */
  body::after {
    content: "";
    position: fixed;
    inset: 0;
    pointer-events: none;
    background: repeating-linear-gradient(to bottom, rgba(255,255,255,0.025) 0 1px, transparent 1px 3px);
  }
  h1, h2, h3, button, .label {
    font-family: 'Silkscreen', Consolas, monospace;
    font-weight: normal;
  }
  header {
    display: flex;
    align-items: center;
    gap: 1rem;
    padding: 0.8rem 1.2rem;
    border-bottom: 2px solid var(--line);
    background: linear-gradient(90deg, rgba(25,227,240,0.08), transparent 40%, rgba(224,64,251,0.08));
  }
  header h1 {
    margin: 0;
    font-size: 22px;
    color: var(--cyan);
    text-shadow: 0 0 8px rgba(25,227,240,0.6);
  }
  header .count { color: var(--muted); }
  header .spacer { flex: 1; }

  button {
    cursor: pointer;
    border: 2px solid var(--cyan);
    background: transparent;
    color: var(--cyan);
    padding: 0.45rem 0.9rem;
    font-size: 13px;
    clip-path: polygon(8px 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%, 0 8px);
    transition: background 0.15s, color 0.15s;
  }
  button:hover { background: var(--cyan); color: var(--bg); }
  button.mag { border-color: var(--mag); color: var(--mag); }
  button.mag:hover { background: var(--mag); color: var(--bg); }
  button.danger { border-color: var(--danger); color: var(--danger); }
  button.danger:hover { background: var(--danger); color: var(--bg); }
  button.small { padding: 0.15rem 0.45rem; font-size: 11px; }
  button:disabled { opacity: 0.4; cursor: default; }

  main {
    display: grid;
    grid-template-columns: 340px 1fr;
    height: calc(100vh - 62px - 34px);
  }
  aside {
    border-right: 2px solid var(--line);
    display: flex;
    flex-direction: column;
    min-height: 0;
  }
  aside .search { padding: 0.8rem; border-bottom: 1px solid var(--line); }
  #list { overflow-y: auto; flex: 1; }
  .row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.5rem 0.8rem;
    border-bottom: 1px solid rgba(34,48,94,0.6);
    cursor: pointer;
  }
  .row:hover { background: rgba(25,227,240,0.06); }
  .row.active { background: rgba(224,64,251,0.12); border-left: 3px solid var(--mag); }
  .row img, .row .noimg {
    width: 44px; height: 44px; object-fit: cover; flex: none;
    border: 1px solid var(--line); background: #070b17;
  }
  .row .info { flex: 1; min-width: 0; }
  .row .nom { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .row .meta { color: var(--muted); font-size: 16px; }
  .row .hidden { color: var(--danger); font-size: 14px; }
  .row .moves { display: flex; flex-direction: column; gap: 2px; }

  section.form {
    overflow-y: auto;
    padding: 1.2rem 1.6rem 3rem;
  }
  .empty-state {
    color: var(--muted);
    text-align: center;
    margin-top: 20vh;
  }
  .grid { display: grid; gap: 0.9rem; }
  .g2 { grid-template-columns: 2fr 1fr 1fr; }
  .g3 { grid-template-columns: repeat(3, 1fr); }
  .label { display: block; font-size: 11px; color: var(--cyan); margin-bottom: 0.3rem; letter-spacing: 0.05em; }
  input[type=text], input[type=number], input[type=search], textarea {
    width: 100%;
    background: #070b17;
    border: 1px solid var(--line);
    color: var(--text);
    font-family: inherit;
    font-size: 20px;
    padding: 0.35rem 0.55rem;
    outline: none;
  }
  input:focus, textarea:focus { border-color: var(--cyan); box-shadow: 0 0 6px rgba(25,227,240,0.4); }
  textarea { resize: vertical; min-height: 3.5em; }
  .box {
    border: 1px solid var(--line);
    background: var(--panel);
    padding: 1rem;
    margin-top: 1.1rem;
    clip-path: polygon(12px 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%, 0 12px);
  }
  .box h3 { margin: 0 0 0.8rem; font-size: 14px; color: var(--mag); }
  .check { display: flex; align-items: center; gap: 0.5rem; margin-top: 1.6rem; }
  .check input { width: 18px; height: 18px; accent-color: var(--mag); }

  /* Prix */
  .calc { display: flex; align-items: center; gap: 0.8rem; flex-wrap: wrap; margin-top: 0.8rem; }
  .calc input[type=range] { flex: 1; min-width: 180px; accent-color: var(--cyan); }
  .calc .result { color: var(--green); font-size: 26px; text-shadow: 0 0 8px rgba(57,255,136,0.5); }
  .examples { display: flex; flex-wrap: wrap; gap: 0.4rem 1.2rem; color: var(--muted); margin-top: 0.6rem; font-size: 18px; }
  .examples b { color: var(--text); font-weight: normal; }

  /* Images */
  .drop {
    border: 2px dashed var(--line);
    padding: 1rem;
    text-align: center;
    color: var(--muted);
    cursor: pointer;
  }
  .drop.over { border-color: var(--mag); color: var(--mag); }
  .thumbs { display: flex; flex-wrap: wrap; gap: 0.7rem; margin-top: 0.8rem; }
  .thumb { width: 140px; border: 1px solid var(--line); background: #070b17; }
  .thumb img { width: 100%; height: 100px; object-fit: cover; display: block; }
  .thumb .bar { display: flex; justify-content: space-between; align-items: center; padding: 0.2rem; }
  .thumb .main { color: var(--green); font-size: 14px; padding-left: 0.2rem; }

  .actions { display: flex; gap: 0.8rem; margin-top: 1.4rem; }
  footer {
    height: 34px;
    display: flex;
    align-items: center;
    padding: 0 1.2rem;
    border-top: 2px solid var(--line);
    color: var(--muted);
    font-size: 18px;
  }
  footer .ok { color: var(--green); }
  footer .err { color: var(--danger); }
  .blink { animation: blink 1s steps(1) infinite; }

  /* Panneau des tarifs saisonniers */
  #tarifs-panel {
    position: fixed;
    inset: 0;
    z-index: 10;
    display: none;
    align-items: flex-start;
    justify-content: center;
    padding: 4rem 1rem;
    background: rgba(5, 8, 18, 0.85);
    overflow-y: auto;
  }
  #tarifs-panel.open { display: flex; }
  #tarifs-panel .box { width: 100%; max-width: 760px; margin: 0; }
  .season { display: grid; grid-template-columns: 2fr 1fr 1fr 1fr auto; gap: 0.6rem; align-items: end; margin-bottom: 0.6rem; }
  .now { color: var(--green); }
  .season-prices { color: var(--muted); margin-top: 0.5rem; font-size: 18px; }
  .season-prices b { color: var(--mag); font-weight: normal; }
  @keyframes blink { 50% { opacity: 0; } }
</style>
</head>
<body>
  <header>
    <h1>CLD-CORE // RENTAL</h1>
    <span class="count" id="count"></span>
    <span class="spacer"></span>
    <button id="btn-tarifs" title="Multiplicateurs selon la saison">⚙ TARIFS</button>
    <button id="btn-new">+ NOUVEL ARTICLE</button>
    <button class="mag" id="btn-export" title="Crée le dossier rental/ à glisser dans le repo">⇪ EXPORTER POUR LE SITE</button>
  </header>

  <main>
    <aside>
      <div class="search"><input type="search" id="search" placeholder="> rechercher..."></div>
      <div id="list"></div>
    </aside>

    <section class="form" id="form-zone">
      <div class="empty-state" id="empty">
        <p>AUCUN ARTICLE SÉLECTIONNÉ<span class="blink">_</span></p>
        <p>Choisis un article à gauche, ou crée-en un avec « + NOUVEL ARTICLE ».</p>
      </div>

      <form id="form" hidden>
        <div class="grid g2">
          <div>
            <label class="label" for="f-nom">NOM *</label>
            <input type="text" id="f-nom" required>
          </div>
          <div>
            <label class="label" for="f-cat">CATÉGORIE</label>
            <input type="text" id="f-cat" list="cats">
            <datalist id="cats"></datalist>
          </div>
          <div>
            <label class="label" for="f-qte">QUANTITÉ DISPONIBLE</label>
            <input type="number" id="f-qte" min="1" step="1">
          </div>
        </div>

        <div class="grid" style="margin-top:0.9rem">
          <div>
            <label class="label" for="f-desc">DESCRIPTION</label>
            <textarea id="f-desc" rows="3"></textarea>
          </div>
          <div>
            <label class="label" for="f-details">DÉTAILS TECHNIQUES (un par ligne)</label>
            <textarea id="f-details" rows="4" placeholder="Ex. : 5 m, 60 LED/m&#10;Contrôle DMX / Art-Net&#10;Alimentation 24 V incluse"></textarea>
          </div>
        </div>

        <div class="box">
          <h3>PRIX DE LOCATION ($ AVANT TAXES)</h3>
          <div class="grid g3">
            <div><label class="label" for="p-j3">3 JOURS</label><input type="number" id="p-j3" min="0" step="0.01"></div>
            <div><label class="label" for="p-s">1 SEMAINE (7 J)</label><input type="number" id="p-s" min="0" step="0.01"></div>
            <div><label class="label" for="p-m">1 MOIS (30 J)</label><input type="number" id="p-m" min="0" step="0.01"></div>
          </div>
          <div class="calc">
            <span class="label" style="margin:0">DURÉE</span>
            <input type="range" id="calc-days" min="1" max="90" value="5">
            <span id="calc-label"></span>
            <span class="result" id="calc-result"></span>
          </div>
          <div class="examples" id="examples"></div>
          <div class="season-prices" id="season-prices"></div>
          <p style="color:var(--muted);font-size:17px;margin:0.6rem 0 0">
            Moins de 3 jours : prix 3 jours. Entre deux paliers : au pro rata. Plus d'un mois : prix du mois au pro rata.
          </p>
        </div>

        <div class="box">
          <h3>IMAGES (la première est l'image principale)</h3>
          <div class="drop" id="drop">Glisse des images ici, ou clique pour en choisir<br><small>(redimensionnées à 1600 px max)</small></div>
          <input type="file" id="file" accept="image/*" multiple hidden>
          <div class="thumbs" id="thumbs"></div>
        </div>

        <div class="box">
          <h3>INTERNE</h3>
          <label class="check"><input type="checkbox" id="f-visible"> Afficher sur le site</label>
          <label class="label" for="f-note" style="margin-top:0.8rem">NOTE INTERNE (jamais exportée)</label>
          <textarea id="f-note" rows="2" placeholder="Ex. : coût d'achat, fournisseur, numéro de série..."></textarea>
        </div>

        <div class="actions">
          <button type="submit">▶ SAUVEGARDER</button>
          <button type="button" class="danger" id="btn-delete">✕ SUPPRIMER</button>
        </div>
      </form>
    </section>
  </main>

  <div id="tarifs-panel">
    <div class="box">
      <h3>TARIFS SAISONNIERS</h3>
      <p style="color:var(--muted);margin-top:0">
        Prix affiché sur le site = prix de base × multiplicateur général × multiplicateur de la saison
        où tombe la <b style="color:var(--text);font-weight:normal">date de début</b> choisie par le client.
        Hors saison : seulement le multiplicateur général. Ex. : 1.25 = +25 %, 0.85 = −15 %.
      </p>
      <div class="grid" style="grid-template-columns: 1fr 2fr; align-items:end">
        <div>
          <label class="label" for="t-general">MULTIPLICATEUR GÉNÉRAL</label>
          <input type="number" id="t-general" min="0.1" step="0.05">
        </div>
        <div class="now" id="t-now"></div>
      </div>
      <h3 style="margin-top:1.2rem">SAISONS</h3>
      <div id="t-seasons"></div>
      <div class="actions" style="margin-top:0.6rem">
        <button type="button" id="t-add">+ SAISON</button>
        <span class="spacer" style="flex:1"></span>
        <button type="button" class="mag" id="t-save">▶ SAUVEGARDER</button>
        <button type="button" id="t-close">FERMER</button>
      </div>
      <p style="color:var(--muted);font-size:17px;margin-bottom:0">
        Dates au format MM-JJ. Une saison peut chevaucher le jour de l'an (ex. 11-15 → 02-28).
        Si deux saisons se chevauchent, la première de la liste gagne.
        N'oublie pas d'exporter pour mettre le site à jour.
      </p>
    </div>
  </div>

  <footer><span id="status">Prêt.</span></footer>

<script>
  // ── Calcul du prix selon la durée (même règle que la page du site) ──
  // Paliers : 3 jours, 7 jours, 30 jours. Entre deux paliers : interpolation linéaire.
  // Moins de 3 jours : prix du premier palier. Au-delà du dernier : pro rata du dernier.
  function prixPourDuree(jours, prix) {
    const paliers = [[3, prix.j3], [7, prix.s], [30, prix.m]]
      .filter(([, p]) => typeof p === 'number' && p > 0);
    if (!paliers.length || !(jours > 0)) return null;
    const [d0, p0] = paliers[0];
    if (jours <= d0) return p0;
    for (let i = 1; i < paliers.length; i++) {
      const [da, pa] = paliers[i - 1], [db, pb] = paliers[i];
      if (jours <= db) return pa + (pb - pa) * (jours - da) / (db - da);
    }
    const [dn, pn] = paliers[paliers.length - 1];
    return pn * jours / dn;
  }
  const money = v => v == null ? '—' : Math.round(v).toLocaleString('fr-CA') + ' $';

  // Multiplicateur pour une date de début (même règle que la page du site).
  // Les saisons sont en MM-JJ et peuvent chevaucher le jour de l'an.
  function multiplicateur(date, tarifs) {
    const t = tarifs || {};
    const md = String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
    const saison = (t.saisons || []).find(s => s.debut <= s.fin
      ? md >= s.debut && md <= s.fin
      : md >= s.debut || md <= s.fin);
    return { mult: (t.general || 1) * (saison ? saison.mult : 1), saison };
  }

  let items = [];
  let reglages = { general: 1, saisons: [] };
  let current = null;   // article en cours d'édition
  let dirty = false;

  const $ = id => document.getElementById(id);
  const status = (msg, cls = '') => { $('status').innerHTML = cls ? `<span class="${cls}">${msg}</span>` : msg; };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const num = v => v === '' || v == null ? null : Number(v);

  async function api(path, body) {
    const r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
    const j = await r.json();
    if (!r.ok) throw new Error(j.erreur || r.statusText);
    return j;
  }

  async function load() {
    const data = await api('/api/items');
    items = data.items;
    reglages = data.reglages || reglages;
    renderList();
  }

  function renderList() {
    const q = $('search').value.trim().toLowerCase();
    const shown = items.filter(it => !q || (it.nom + ' ' + it.categorie).toLowerCase().includes(q));
    $('count').textContent = `${items.length} article${items.length > 1 ? 's' : ''}`;
    $('list').innerHTML = shown.map(it => `
      <div class="row ${current && current.id === it.id ? 'active' : ''}" data-id="${esc(it.id)}">
        ${it.images[0] ? `<img src="/images/${encodeURIComponent(it.images[0])}" alt="">` : '<div class="noimg"></div>'}
        <div class="info">
          <div class="nom">${esc(it.nom)}</div>
          <div class="meta">${esc(it.categorie || '—')} · 3 j ${money(it.prix.j3)}</div>
          ${it.visible ? '' : '<div class="hidden">● caché du site</div>'}
        </div>
        <div class="moves">
          <button class="small" data-move="-1" title="Monter">▲</button>
          <button class="small" data-move="1" title="Descendre">▼</button>
        </div>
      </div>`).join('') || '<p style="padding:1rem;color:var(--muted)">Aucun article.</p>';
    $('cats').innerHTML = [...new Set(items.map(i => i.categorie).filter(Boolean))].map(c => `<option value="${esc(c)}">`).join('');
  }

  function confirmLeave() {
    return !dirty || confirm('Des changements ne sont pas sauvegardés. Continuer quand même ?');
  }

  function edit(it) {
    current = JSON.parse(JSON.stringify(it));
    $('empty').hidden = true;
    $('form').hidden = false;
    $('f-nom').value = current.nom;
    $('f-cat').value = current.categorie;
    $('f-qte').value = current.qte;
    $('f-desc').value = current.description;
    $('f-details').value = current.details.join('\n');
    $('p-j3').value = current.prix.j3 ?? '';
    $('p-s').value = current.prix.s ?? '';
    $('p-m').value = current.prix.m ?? '';
    $('f-visible').checked = current.visible;
    $('f-note').value = current.note_interne || '';
    renderThumbs();
    updatePrices();
    dirty = false;
    renderList();
    $('f-nom').focus();
  }

  function readForm() {
    current.nom = $('f-nom').value.trim();
    current.categorie = $('f-cat').value.trim();
    current.qte = Number($('f-qte').value) || 1;
    current.description = $('f-desc').value.trim();
    current.details = $('f-details').value.split('\n').map(s => s.trim()).filter(Boolean);
    current.prix = { j3: num($('p-j3').value), s: num($('p-s').value), m: num($('p-m').value) };
    current.visible = $('f-visible').checked;
    current.note_interne = $('f-note').value.trim();
    return current;
  }

  function updatePrices() {
    const prix = { j3: num($('p-j3').value), s: num($('p-s').value), m: num($('p-m').value) };
    const d = Number($('calc-days').value);
    $('calc-label').textContent = `${d} jour${d > 1 ? 's' : ''}`;
    const p = prixPourDuree(d, prix);
    $('calc-result').textContent = p == null ? '—' : `${money(p)}  (${money(p / d)}/jour)`;
    $('examples').innerHTML = [1, 3, 5, 7, 10, 14, 21, 30, 45, 60]
      .map(n => `<span>${n} j : <b>${money(prixPourDuree(n, prix))}</b></span>`).join('');
    // Ce que le client verra, selon la saison
    const g = reglages.general || 1;
    const lignes = [`Aujourd'hui sur le site : <b>${money(p == null ? null : p * multiplicateur(new Date(), reglages).mult)}</b>`];
    if (g !== 1) lignes.push(`hors saison ×${g} : <b>${money(p == null ? null : p * g)}</b>`);
    reglages.saisons.forEach(s => lignes.push(`${esc(s.nom)} ×${+(g * s.mult).toFixed(3)} : <b>${money(p == null ? null : p * g * s.mult)}</b>`));
    $('season-prices').innerHTML = `Pour ${d} jour${d > 1 ? 's' : ''} → ` + lignes.join(' · ');
  }

  function renderThumbs() {
    $('thumbs').innerHTML = current.images.map((f, i) => `
      <div class="thumb">
        <img src="/images/${encodeURIComponent(f)}" alt="">
        <div class="bar">
          ${i === 0 ? '<span class="main">★ PRINCIPALE</span>' : `<button type="button" class="small" data-img-left="${i}" title="Avancer">◀</button>`}
          <button type="button" class="small danger" data-img-del="${i}" title="Retirer">✕</button>
        </div>
      </div>`).join('');
  }

  // Redimensionne dans le navigateur (1600 px max, JPEG) puis envoie au serveur local.
  function resize(file) {
    return new Promise((resolve, reject) => {
      const img = new Image();
      img.onload = () => {
        const max = 1600, k = Math.min(1, max / Math.max(img.width, img.height));
        const c = document.createElement('canvas');
        c.width = Math.round(img.width * k);
        c.height = Math.round(img.height * k);
        const ctx = c.getContext('2d');
        ctx.fillStyle = '#000';
        ctx.fillRect(0, 0, c.width, c.height);
        ctx.drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(img.src);
        resolve(c.toDataURL('image/jpeg', 0.85));
      };
      img.onerror = () => reject(new Error('Image illisible : ' + file.name));
      img.src = URL.createObjectURL(file);
    });
  }

  async function addImages(files) {
    if (!current) return;
    for (const f of files) {
      if (!f.type.startsWith('image/')) continue;
      status(`Image : ${esc(f.name)}...`);
      try {
        const data = await resize(f);
        const { fichier } = await api('/api/image', { nom: f.name, data });
        current.images.push(fichier);
        dirty = true;
        renderThumbs();
      } catch (e) {
        status(esc(e.message), 'err');
        return;
      }
    }
    status('Images ajoutées. Pense à sauvegarder.', 'ok');
  }

  // ── Événements ──
  $('search').addEventListener('input', renderList);

  $('list').addEventListener('click', async e => {
    const row = e.target.closest('.row');
    if (!row) return;
    const id = row.dataset.id;
    const move = e.target.dataset.move;
    if (move) {
      e.stopPropagation();
      items = (await api('/api/deplacer', { id, sens: Number(move) })).items;
      renderList();
      return;
    }
    if (current && current.id === id) return;
    if (!confirmLeave()) return;
    edit(items.find(i => i.id === id));
  });

  $('btn-new').addEventListener('click', () => {
    if (!confirmLeave()) return;
    edit({ id: '', nom: '', categorie: '', description: '', details: [], qte: 1,
           prix: { j3: null, s: null, m: null }, images: [], visible: true, note_interne: '' });
  });

  $('form').addEventListener('input', () => { dirty = true; updatePrices(); });
  $('calc-days').addEventListener('input', updatePrices);

  $('form').addEventListener('submit', async e => {
    e.preventDefault();
    try {
      const { item } = await api('/api/item', readForm());
      await load();
      edit(item);
      status(`Sauvegardé : ${esc(item.nom)}`, 'ok');
    } catch (err) {
      status(esc(err.message), 'err');
    }
  });

  $('btn-delete').addEventListener('click', async () => {
    if (!current) return;
    if (!current.id) { current = null; $('form').hidden = true; $('empty').hidden = false; dirty = false; return; }
    if (!confirm(`Supprimer « ${current.nom} » ?`)) return;
    await api('/api/supprimer', { id: current.id });
    current = null;
    dirty = false;
    $('form').hidden = true;
    $('empty').hidden = false;
    await load();
    status('Article supprimé.', 'ok');
  });

  $('thumbs').addEventListener('click', e => {
    const del = e.target.dataset.imgDel, left = e.target.dataset.imgLeft;
    if (del != null) current.images.splice(Number(del), 1);
    else if (left != null) {
      const i = Number(left);
      [current.images[i - 1], current.images[i]] = [current.images[i], current.images[i - 1]];
    } else return;
    dirty = true;
    renderThumbs();
  });

  const drop = $('drop');
  drop.addEventListener('click', () => $('file').click());
  $('file').addEventListener('change', e => { addImages([...e.target.files]); e.target.value = ''; });
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); addImages([...e.dataTransfer.files]); });

  $('btn-export').addEventListener('click', async () => {
    if (dirty && !confirm("L'article en cours a des changements non sauvegardés. Exporter quand même ?")) return;
    try {
      const r = await api('/api/exporter', { ouvrir: true });
      status(`Export prêt : ${r.articles} articles, ${r.images} images → ${esc(r.dossier)}. Glisse le dossier « rental » à la racine du repo sur GitHub (Add file › Upload files).`, 'ok');
    } catch (err) {
      status(esc(err.message), 'err');
    }
  });

  // ── Tarifs saisonniers ──
  function seasonRow(s = { nom: '', debut: '', fin: '', mult: 1 }) {
    const row = document.createElement('div');
    row.className = 'season';
    row.innerHTML = `
      <div><label class="label">NOM</label><input type="text" data-k="nom" value="${esc(s.nom)}" placeholder="Haute saison (festivals)"></div>
      <div><label class="label">DU (MM-JJ)</label><input type="text" data-k="debut" value="${esc(s.debut)}" placeholder="06-01"></div>
      <div><label class="label">AU (MM-JJ)</label><input type="text" data-k="fin" value="${esc(s.fin)}" placeholder="09-15"></div>
      <div><label class="label">MULTIPLICATEUR</label><input type="number" data-k="mult" value="${esc(s.mult)}" min="0.1" step="0.05"></div>
      <button type="button" class="small danger" title="Retirer">✕</button>`;
    row.querySelector('button').addEventListener('click', () => { row.remove(); updateNow(); });
    row.addEventListener('input', updateNow);
    $('t-seasons').appendChild(row);
  }

  function readTarifs() {
    return {
      general: Number($('t-general').value) || 1,
      saisons: [...document.querySelectorAll('#t-seasons .season')].map(r => {
        const v = k => r.querySelector(`[data-k="${k}"]`).value.trim();
        return { nom: v('nom'), debut: v('debut'), fin: v('fin'), mult: Number(v('mult')) };
      })
    };
  }

  function updateNow() {
    const { mult, saison } = multiplicateur(new Date(), readTarifs());
    $('t-now').textContent = `Aujourd'hui : ×${+mult.toFixed(3)} (${saison ? saison.nom : 'hors saison'})`;
  }

  $('btn-tarifs').addEventListener('click', () => {
    $('t-general').value = reglages.general;
    $('t-seasons').innerHTML = '';
    reglages.saisons.forEach(seasonRow);
    updateNow();
    $('tarifs-panel').classList.add('open');
  });
  $('t-general').addEventListener('input', updateNow);
  $('t-add').addEventListener('click', () => seasonRow());
  $('t-close').addEventListener('click', () => $('tarifs-panel').classList.remove('open'));
  $('t-save').addEventListener('click', async () => {
    try {
      reglages = (await api('/api/reglages', readTarifs())).reglages;
      $('tarifs-panel').classList.remove('open');
      if (current) updatePrices();
      status('Tarifs sauvegardés. Exporte pour mettre le site à jour.', 'ok');
    } catch (err) {
      status(esc(err.message), 'err');
    }
  });

  window.addEventListener('beforeunload', e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });

  load().catch(e => status(esc(e.message), 'err'));
</script>
</body>
</html>
'''


def principal():
    os.chdir(ICI)
    serveur, port = demarrer_serveur()
    url = f"http://127.0.0.1:{port}/"
    if "--sans-fenetre" in sys.argv:  # pour les tests : serveur seul
        print(url, flush=True)
        threading.Event().wait()
    try:
        fenetre(url)
    finally:
        serveur.shutdown()


if __name__ == "__main__":
    try:
        principal()
    except Exception:
        # Un .pyw n'a pas de console : on garde l'erreur dans erreur.log et on l'affiche.
        detail = traceback.format_exc()
        JOURNAL.write_text(f"{datetime.now():%Y-%m-%d %H:%M}\n{detail}", encoding="utf-8")
        try:
            import tkinter as tk
            from tkinter import messagebox
            tk.Tk().withdraw()
            messagebox.showerror(APP, f"Le programme n'a pas pu démarrer.\n\n{detail[-800:]}\n\nDétail : {JOURNAL}")
        except Exception:
            pass
        raise
