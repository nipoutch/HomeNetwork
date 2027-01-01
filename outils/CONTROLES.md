# Ce que GitHub contrôle, et pourquoi si peu

Le dépôt est public : ses contrôles ne sont pas facturés. On garde malgré tout le strict nécessaire, pour publier vite et ne pas gaspiller. Le reste se vérifie avant
d'envoyer.

## Qui fait quoi

| Quand | Ce que GitHub lance |
|---|---|
| Envoi sur `main` sans nouvelle `VERSION` | Rien, à part la décision |
| Nouvelle version, stable sur `main` ou d'essai sur `early` | Tests sous Debian 12 et navigateur, puis publication |
| Nouvelle version qui touche à l'installation, à la mise à jour ou à l'export, et toute première version | Tout : Debian 12 et 13, installation sur machine vide, navigateur |
| Le lundi, s'il y a eu une version dans la semaine | Debian 13 et installation sur machine vide |
| À la main (« Run workflow », case « Tout contrôler ») | Tout |

La décision est prise par `outils/controles.py` (la liste des fichiers d'installation y est, `INSTALLATION`), et vérifiée par `tests/test_controles.py`.
Une version n'est jamais publiée sans les tests Debian 12 et le navigateur.

## Deux branches

- `main` : les versions stables. On n'y fusionne `early` que sur décision du propriétaire du dépôt.
- `early` : les nouveautés, publiées en versions d'essai, `X.Y.Z-beta.N` où `X.Y.Z` est la prochaine stable. La Release est une « pre-release », que le canal stable ne voit pas.

Pour passer une série de bêtas en stable : sur `early`, mettre `VERSION` à `X.Y.Z` et une section `## X.Y.Z` dans les deux journaux, qui reprend celles des bêtas ; fusionner
dans `main`. Une correction urgente se fait sur `main`, puis `main` est fusionnée dans `early`. Après chaque stable, `early` repart de `main`.

Une bêta ne change pas le format des fichiers de `STAY` (`update.py`) : le retour à la stable ne les remet pas.

## Avant d'envoyer

1. `python3 -m pytest -n 2` : tous les tests, navigateur compris (`-n 2` demande `python3-pytest-xdist`, facultatif).
2. `python3 outils/langues.py` : aucune traduction ne manque (`tests/test_lang.py` le vérifie aussi).
3. Si l'installation change : `tests/installation.sh debian:12` et `debian:13` (Docker).
4. **Une seule version par séance de travail.** On regroupe les demandes, puis on change `VERSION`, `CHANGELOG.md` et `CHANGELOG.fr.md` une fois, à la fin.

Pour essayer une branche sur GitHub : onglet « Actions », « release », « Run workflow », puis choisir la branche. Une branche ne publie jamais.

## Si GitHub ne peut pas publier

Une version peut être publiée à la main : « Releases », « Draft a new release », étiquette `vX.Y.Z` sur `main`, avec le texte de `python3 outils/controles.py notes`. Rien n'a
alors été contrôlé par GitHub.
