# Compatibilité Music Assistant

Ce document sert de contexte rapide pour vérifier les nouvelles versions de
Music Assistant sans relire toute l'intégration.

## État au 27 juin 2026

Versions upstream vérifiées :

| Canal | Version | Date upstream | Résultat |
| --- | --- | --- | --- |
| Stable | `2.9.4` | 25 juin 2026 | Compatible |
| Beta | `2.10.0b1` | 22 juin 2026 | Pas de rupture détectée sur notre surface |
| Nightly | `2.10.0.dev2026062706` | 27 juin 2026 | Pas de rupture détectée sur notre surface |

Sources :

- Release stable : https://github.com/music-assistant/server/releases/tag/2.9.4
- Release beta : https://github.com/music-assistant/server/releases/tag/2.10.0b1
- Releases GitHub API : https://api.github.com/repos/music-assistant/server/releases
- Code upstream : https://github.com/music-assistant/server

Constat important : `2.9.4` annonce `API_SCHEMA_VERSION = 31` et
`MIN_SCHEMA_VERSION = 28`; la branche `dev` du 27 juin 2026 annonce
`API_SCHEMA_VERSION = 34` et `MIN_SCHEMA_VERSION = 28`. Le client actuel
s'authentifie avec la commande WebSocket `auth` quand le schéma serveur est
`>= 28`, ce qui reste aligné.

Correction faite pendant cette passe : le client WebSocket accumule maintenant
les réponses partielles `partial=True`, nécessaires pour les commandes Music
Assistant qui retournent un async generator, par exemple de très longues listes
d'épisodes de podcast.

## Surface d'intégration dans ce projet

Fichiers principaux :

- `app/services/music_assistant.py` : client WebSocket, parsing des objets (classes dans `ma_models.py`, aides pures dans `ma_helpers.py`, ré-exportées),
  URLs d'images, commandes haut niveau.
- `app/api/music_assistant.py` : API JSON `/api/v1/ma/*`.
- `app/api/views/` (paquet ; `browse.py`, `media_items.py`…) : browse/import MA, lecture depuis les pages média,
  épisodes de podcast, chapitres de livres audio, liste des players.
- `app/api/system.py` : `/api/v1/health/ma`.
- `tests/test_music_assistant_client.py` : test de non-régression sur les
  réponses partielles WebSocket.

Commandes WebSocket utilisées :

| Usage | Commande MA | Arguments envoyés |
| --- | --- | --- |
| Auth | `auth` | `token` |
| Recherche | `music/search` | `search_query`, `media_types`, `limit`, `library_only` |
| Item par URI | `music/item_by_uri` | `uri` |
| Item par type/id | `music/item` | `media_type`, `item_id`, `provider_instance_id_or_domain` |
| Bibliothèque | `music/{playlists,albums,tracks,radios,audiobooks,podcasts}/library_items` | `search`, `limit` |
| Épisodes podcast | `music/podcasts/podcast_episodes` | `item_id`, `provider_instance_id_or_domain` |
| Pistes playlist / album | `music/playlists/playlist_tracks`, `music/albums/album_tracks` | `item_id`, `provider_instance_id_or_domain` |
| Comptes configurés | `config/providers` | aucun |
| Players | `players/all` | aucun |
| Queues | `player_queues/all` | aucun |
| Lecture | `player_queues/play_media` | `queue_id`, `media`, `option`, `radio_mode`, `start_from_beginning` (épisode de podcast seulement, voir plus bas) |
| Seek | `player_queues/seek` | `queue_id`, `position` |
| Précédent | `player_queues/previous`, ou `player_queues/play_media` de l'épisode avec `start_from_beginning` (voir plus bas) | `queue_id` |
| Images | HTTP `/imageproxy` | `path`, `provider`, `size` |

### Le couple `(provider, item_id)` ne se bricole pas

Toute commande qui prend `provider_instance_id_or_domain` + `item_id` exige une
paire **cohérente**. Or une ligne `media` locale stocke deux choses différentes :

- `source_uri` — l'URI canonique MA, p. ex. `library://podcast/88` ;
- `provider` — le provider d'**origine** (`spotify`, `audible`), déduit du premier
  `provider_mapping` à l'import.

Croiser `provider=spotify` avec l'id *library* `88` fait chercher à MA un objet qui
n'existe pas (`shows/88 not found`, `ASIN 29 not present`). La résolution passe donc
par `source_uri`.

`app/services/music_assistant.py` porte les fonctions partagées par les deux surfaces
(pages HTMX `app/api/views/` et API embarquée `app/api/quick.py`) — elles n'écrivent
plus que leur propre sérialisation :

| Fonction | Rôle |
| --- | --- |
| `resolve_ma_provider_and_id(item)` | couple `(provider, item_id)` cohérent depuis `source_uri` |
| `fetch_podcast_episodes(ma, item)` | épisodes d'un podcast local, objets MA bruts, du plus récent au plus ancien |
| `fetch_audiobook(ma, item)` | le livre audio MA (chapitres, reprise, durée) |
| `normalize_chapters(ma_item)` | chapitres en dicts triés, `end`/`duration` en secondes |

L'import MA → catalogue local vit lui dans `app/services/ma_import.py`, partagé par
`/api/v1/ma/import` et `/browse/import`.

### Épingler un média sur un compte Spotify (v0.26.0)

Constaté sur MA 2.10.3 avec trois comptes Spotify, dont un en échec de connexion.

**Une URI `library://` laisse MA choisir le compte, et il choisit mal.**
`_select_provider_id` (`controllers/music/media/base.py`) prend le premier élément
de `provider_mappings`. C'est un `set`, donc sans ordre stable d'un redémarrage à
l'autre. Il ne vérifie pas non plus que l'instance est chargée. Si le choix tombe
sur un compte mort, la liste d'épisodes ou de pistes revient **vide, sans erreur**.
Désactiver le compte dans MA ne suffit pas : le mapping reste, et il peut encore
être tiré.

**Une URI d'instance épingle le compte :** `spotify--ThNy9kHW://podcast/<id>`. La
fiche web comme l'API de la tablette passent `(instance, id)` directement à
`podcast_episodes`, sans passer par la bibliothèque. L'id Spotify est le même sous
tous les comptes. Le bloc « Compte Spotify » de la fiche média (parents seulement)
réécrit `source_uri` en ce sens (`app/services/spotify_accounts.py`) :

- la liste vient de `config/providers` ; seules les instances `status == "loaded"`
  sont sélectionnables, les autres sont affichées grisées avec leur `last_error` ;
- depuis `library://`, l'id Spotify est lu dans les `provider_mappings` de l'item
  de bibliothèque ;
- rien n'est écrit si le compte visé renvoie 0 épisode ou 0 piste. C'est le cas
  d'une playlist privée qu'un autre compte ne voit pas.

À la lecture, MA peut encore ajouter d'autres instances Spotify **chargées** comme
solutions de repli pour le flux (`_get_streamdetail_candidates`,
`controllers/streams/audio.py`). Ce n'est pas gênant : un compte mort n'est plus
chargé, il n'en fait donc pas partie.

### Le contrôle de lecture est appelé depuis le navigateur (v0.22.0)

`/api/v1/ma/*` (play_pause, next, previous, seek, volume, now_playing) avait été
écrit pour les écrans embarqués et n'était appelé que par eux. La **barre de
lecture** de la page Écouter s'en sert désormais : sondage toutes les 5 s, mis en
pause quand l'onglet est caché. Les noms de ces routes sont épinglés par
`tests/test_nav_v2.py` — les renommer casserait la barre en silence.

### Un épisode de podcast repart du début : « précédent », épisode écouté, 2 dernières minutes

Constaté en décembre 2026, lu dans le code de MA 2.9.4, 2.10.15, 2.11.1 et de la
branche `dev` ; la maison tourne en 2.10.16 (même code que 2.10.15) sur des Sonos.

**MA ne sait pas ramener un épisode au début avec « précédent ».** Après 5 s de
lecture, `player_queues/previous` relance l'élément en cours sans position. Un
épisode ou un livre audio relancé sans position reprend **au point de reprise
noté quand l'épisode a été lancé**. Ce point n'est pas mis à jour pendant la
lecture : un épisode lancé 2 minutes avant sa fin y revient à chaque « précédent ».

**Le seuil « écouté » aggrave le problème.** MA ne marque un épisode écouté que si
la lecture s'arrête dans ses 10 dernières secondes (60 s si on est passé à un autre
élément). Un épisode arrêté un peu avant la fin reste en cours, et se relance tout
près de sa fin.

**« Écouté » n'a pas le même sens partout.** `music/item_by_uri` renvoie le point
de reprise du fournisseur quand il en a un (Spotify en a un) et ne lit alors pas
l'historique de MA. Au lancement, MA croise les deux et garde le plus récent ou,
à défaut, le plus avancé. Le 19 décembre 2026, un épisode Spotify que
`item_by_uri` disait écouté (586 s sur 587) a été lancé à 583 s : au lancement,
MA ne l'a pas vu terminé.

**Un seek à `0` ne marche pas sur Sonos.** Dans le code de MA 2.10.15, il relance
l'épisode à 0:00. Mais le 19 décembre 2026, sur une Sonos en MA 2.10.16, remettre
le curseur à 0 rejouait la fin, puis MA déclarait la file terminée (« End of queue
reached ») ; l'enceinte signalait `ERROR_LSE`. Cause exacte non établie (logs MA au
niveau INFO).

**Ce que fait l'app** (`MusicAssistantClient`) :

- `previous_track` : quand l'élément en cours est un épisode de podcast, il est
  rejoué par `player_queues/play_media` avec `start_from_beginning=True`, sans
  `option` : comme un lancement depuis la liste d'épisodes, mais à 0:00. C'est un
  nouvel élément de file, pas une relance du même : c'est sur la relance du même
  élément que la Sonos a échoué.
- `play_media` : un épisode seul (`<provider>://podcast_episode/<id>`) est d'abord
  lu par `music/item_by_uri`. S'il est marqué écouté, ou s'il lui reste moins de
  2 minutes (`EPISODE_NEARLY_DONE_S`), il part avec `start_from_beginning=True`.
  Si MA ne décrit pas l'épisode, la lecture part sans l'option.

`start_from_beginning` existe en 2.10.15/2.10.16 et en 2.11.1 (déprécié là au
profit de `start_position=0`, toujours honoré). Il n'existe pas en 2.9.4 : l'app ne
l'envoie que lorsqu'il vaut `True`.

Ce qui n'est pas couvert :

- un « précédent » envoyé par Home Assistant ou l'app MA sur un épisode lancé en
  cours de route : il revient au point de lancement. L'action `music_assistant.play_media`
  de Home Assistant n'a pas d'option « depuis le début » ;
- les livres audio : `0` serait le début du livre, pas celui du chapitre.

## Procédure pour une prochaine version

1. Identifier la vraie dernière version.
   Ne pas se fier uniquement à `/releases/latest` : en juin 2026 il pouvait
   pointer sur une version différente de la dernière stable listée.

   ```bash
   curl -s 'https://api.github.com/repos/music-assistant/server/releases?per_page=20'
   ```

2. Noter la dernière stable, beta et nightly pertinentes, puis lire leurs notes.
   Chercher en priorité : `API_SCHEMA_VERSION`, `MIN_SCHEMA_VERSION`, `auth`,
   `websocket`, `music/search`, `play_media`, `player_queues`, `podcast`,
   `imageproxy`, `MediaItem`, `PlayerState`.

3. Vérifier les constantes de schéma.

   ```bash
   curl -s -o /private/tmp/ma-constants.py \
     https://raw.githubusercontent.com/music-assistant/server/<TAG>/music_assistant/constants.py
   rg -n 'API_SCHEMA_VERSION|MIN_SCHEMA_VERSION' /private/tmp/ma-constants.py
   ```

4. Vérifier les signatures des commandes utilisées.

   Pour `2.9.x` stable, les chemins utiles sont généralement :

   ```bash
   music_assistant/controllers/music.py
   music_assistant/controllers/media/base.py
   music_assistant/controllers/media/podcasts.py
   music_assistant/controllers/player_queues.py
   music_assistant/controllers/players/controller.py
   music_assistant/controllers/webserver/websocket_client.py
   ```

   Pour `2.10.x`, plusieurs fichiers ont été déplacés :

   ```bash
   music_assistant/controllers/music/controller.py
   music_assistant/controllers/music/media/base.py
   music_assistant/controllers/music/media/podcasts.py
   music_assistant/controllers/player_queues/controller.py
   music_assistant/controllers/players/controller.py
   music_assistant/controllers/webserver/websocket_client.py
   ```

5. Contrôler que toutes les commandes du tableau "Surface d'intégration" existent
   encore et que les arguments que nous envoyons n'ont pas changé de nom ou de
   type obligatoire. Les nouveaux arguments optionnels sont normalement non
   bloquants.

6. Points d'attention particuliers :

   - Si `MIN_SCHEMA_VERSION` devient supérieur à `28`, relire le handshake
     WebSocket et l'authentification.
   - Si `SuccessResultMessage` ou la gestion de `partial=True` change, relire
     `_reader_loop` dans `app/services/music_assistant.py`.
   - Si `player_queues/play_media` change, tester la lecture de playlist,
     album, radio, podcast et livre audio.
   - Si les champs `metadata.images`, `provider_mappings`, `resume_position_ms`,
     `fully_played` ou `chapters` changent, vérifier l'import, les jaquettes,
     les épisodes de podcast et les chapitres de livres audio.
   - Si `/imageproxy` change, vérifier `get_image_url`.

## Vérification locale

Tests à lancer quand l'environnement de dev est disponible :

```bash
pytest
```

À défaut, faire au minimum :

```bash
python3 -m py_compile app/services/music_assistant.py tests/test_music_assistant_client.py
```

Smoke tests avec un serveur Music Assistant réel :

```bash
curl -s http://localhost:8000/api/v1/health/ma
curl -s 'http://localhost:8000/api/v1/ma/players'
curl -s 'http://localhost:8000/api/v1/ma/search?q=test&limit=3'
```

Depuis l'UI, vérifier :

- `/browse` : recherche + import d'un média.
- `/players` : liste des players.
- Une fiche média : bouton lecture.
- Un podcast : chargement des épisodes.
- Un livre audio : chargement des chapitres et seek.

## Résultat attendu d'une passe

Documenter dans ce fichier :

- versions MA vérifiées ;
- `API_SCHEMA_VERSION` et `MIN_SCHEMA_VERSION` ;
- commandes changées ou confirmées ;
- correction éventuelle côté projet ;
- tests lancés et limites éventuelles.
