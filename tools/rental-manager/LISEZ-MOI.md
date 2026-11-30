# CLD-CORE // RENTAL

Outil local pour gérer le catalogue de location (dry rent) affiché sur `location.html`.
Même principe que CLD-CORE // LOC-MTL : un double-clic ouvre une petite fenêtre et l'éditeur dans le navigateur.

## Installation

1. Copier `Lancer Location.pyw` où tu veux (ex. dans la vault : `09_Tools/Made by Claude/Rental Manager/App/`). C'est **un seul fichier** : l'interface est incluse dedans. Son nom peut changer (ex. « Lancer Location (1).pyw » après une synchro Google Drive), ça ne pose aucun problème.
2. Python seulement, aucune librairie à installer.
3. Double-clic sur `Lancer Location.pyw`. Fermer la petite fenêtre arrête l'outil.

Port : **8920** (plage 8920–8939), à ajouter dans `Ports des programmes.md`. Si un port est déjà pris par un autre programme, l'outil passe tout seul au suivant : l'adresse exacte est affichée dans la petite fenêtre.

## Ajouter un article

- **+ NOUVEL ARTICLE**, puis remplir : nom, catégorie, quantité, description, détails techniques (un par ligne).
- **Prix** : 3 jours, 1 semaine, 1 mois, avant taxes. Un seul prix suffit, mais les trois donnent un meilleur pro rata.
- **Images** : glisser-déposer. Elles sont redimensionnées à 1600 px et converties en JPEG. La première est l'image principale (◀ pour en avancer une).
- **Afficher sur le site** : décoché, l'article reste dans l'outil mais n'est pas exporté.
- **Note interne** : jamais exportée (coût, fournisseur, numéro de série...).
- **▶ SAUVEGARDER**. ▲ ▼ dans la liste changent l'ordre d'affichage sur le site.

## Règle de prix

| Durée | Prix |
|---|---|
| Moins de 3 jours | prix 3 jours (minimum) |
| Entre deux paliers (3 j, 7 j, 30 j) | au pro rata entre les deux |
| Plus d'un mois | prix du mois au pro rata |

Exemple avec 300 $ / 500 $ / 1 200 $ : 5 jours = 400 $, 14 jours = 713 $, 60 jours = 2 400 $.
Le calculateur de l'éditeur montre le résultat pour chaque durée. La page du site utilise la même règle.

## Tarifs saisonniers (⚙ TARIFS)

Le client voit le prix final directement sur le site, sans soumission. Pour ajuster selon la saison :

- **Multiplicateur général** : s'applique toute l'année (1 = prix de base, 1.10 = +10 %).
- **Saisons** : nom, du (MM-JJ), au (MM-JJ), multiplicateur. Ex. : « Haute saison » 06-01 → 09-15 × 1.30, « Hiver » 11-15 → 02-28 × 0.85. Une saison peut chevaucher le jour de l'an.
- Sur le site, le client choisit sa **date de début** : prix affiché = prix de base × général × saison de cette date.
- Si deux saisons se chevauchent, la première de la liste gagne.
- Le nom de la saison s'affiche à côté de la date sur le site (ex. « Haute saison »).
- Le calculateur de chaque article montre le prix de chaque saison.
- Après un changement de tarifs : **exporter** et remettre le dossier `rental` sur GitHub.

## Mettre le site à jour

Un seul dossier à mettre à jour : **`rental`**.

1. **⇪ EXPORTER POUR LE SITE** : crée le dossier `rental/` à côté du `.pyw` (et ouvre le dossier où il se trouve) :
   ```
   rental/
     rentalData.json
     images/<images>.jpg
   ```
2. Sur GitHub, à la racine du repo Web-Site : **Add file › Upload files**, puis glisser **le dossier `rental`** au complet. GitHub garde les sous-dossiers.
3. Avant de valider, la liste doit montrer `rental/rentalData.json` et `rental/images/...`.
4. **Commit changes**. La page `location.html` se met à jour en une ou deux minutes.

Les images retirées d'un article ne sont pas effacées du repo : les supprimer à la main dans `rental/images/` au besoin.

## Fichiers

- `Lancer Location.pyw` : tout l'outil (fenêtre, serveur local et interface).
- `data/rental.json` : tes articles (créé au premier lancement, garde les notes internes).
- `images/` : tes images.
- `rental/` : ce qui va sur le site, à glisser sur GitHub (recréé à chaque export).

## Si ça ne s'ouvre pas

- **Garder une seule copie** : si Google Drive a créé « Lancer Location (1).pyw », supprime les anciennes copies et garde la plus récente. Les données (`data/`, `images/`) sont dans le même dossier, peu importe le nom du `.pyw`.
- **La petite fenêtre ne s'affiche pas** : le programme n'a pas pu démarrer. Une fenêtre d'erreur s'affiche normalement, et le détail est dans `erreur.log` à côté du `.pyw`. Envoie ce fichier à Claude.
- **La page du navigateur ne répond pas** : utilise l'adresse affichée dans la petite fenêtre (le port peut être 8921, 8922... si 8920 est pris), ou clique sur « ▶ OUVRIR L'ÉDITEUR ».
- **Rien ne se passe au double-clic** : clic droit sur `Lancer Location.pyw` › Ouvrir avec › Python. Ou dans un terminal : `python "Lancer Location.pyw"` pour voir les erreurs.
