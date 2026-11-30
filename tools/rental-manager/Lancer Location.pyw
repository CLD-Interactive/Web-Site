"""
CLD-CORE // RENTAL — gestionnaire du catalogue de location (dry rent)

Double-clic : une petite fenêtre s'ouvre et l'éditeur s'ouvre dans le navigateur.
Fermer la fenêtre arrête le serveur local.

- Les articles sont gardés dans data/rental.json (avec les notes internes).
- Les images sont gardées dans images/ (redimensionnées par le navigateur avant l'envoi).
- « EXPORTER POUR LE SITE » crée le dossier export/ avec exactement les chemins du repo :
      export/rentalData.json
      export/pictures/rental/<images>
  Il suffit de glisser le contenu de export/ dans « Add files > Upload files » sur GitHub.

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
EXPORT = ICI / "export"
SITE_JSON = "rentalData.json"          # à la racine du repo, comme projectData.json
SITE_IMAGES = "pictures/rental"        # dossier des images dans le repo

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
    """Crée export/ avec les chemins exacts du repo."""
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
                public["images"].append(f"{SITE_IMAGES}/{img}")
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
            page = ICI / "editeur.html"
            if not page.is_file():
                raise FileNotFoundError(f"editeur.html introuvable à côté du .pyw ({page}). "
                                        "Le fichier est-il bien synchronisé par Google Drive ?")
            self._fichier(page)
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
                        ouvrir_dossier(EXPORT)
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
