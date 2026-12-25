# Historique des versions

Versions d'Encore (appelé H3 Studio jusqu'à la 0.16). Chaque version est livrée sous la forme
`Encore_vX.Y.zip`. Depuis la 0.50, Encore n'a plus besoin du plugin ComfyUI ComfyUI-H3-ClipPlan (jusqu'à la
0.49 : 4.0 ou plus récent).

## 0.74.1

- **Estimation d'ETA par contexte (résolution en MP, sampler, nombre de steps et suivi `draft_upscale`).**
  - `timings.json` enregistre désormais la résolution (`mp`), les `steps`, le `sampler`, l'`attention` et le drapeau `draft_upscale` de chaque génération (historique porté à 120 entrées pour les clips et 60 pour les autres tâches, rétro-compatible avec les fichiers existants).
  - L'estimation filtre les mesures comparables (même sampler/attention et MP à ±15 %) afin que passer de `0,6 MP` à `0,98 MP` ou changer de sampler ne soit plus faussé par les générations précédentes ; sur une résolution inédite, une loi de puissance bornée (`[0, 1.2]`) extrapole la hausse non linéaire du coût par pixel.
  - Suivi corrigé pour `draft_upscale` : `steps` et `sampler` reflètent la passe 2, le websocket suit le nœud `75` en plus du `25` (recalage en direct dès le step 1) et partage les mesures par step avec les clips normaux de même résolution.

## 0.74.0

- **Modèle de diffusion, pile complète de LoRAs et sampling déplacés au niveau de chaque branche.**
  - Chaque branche possède désormais son propre `unet_name`, `weight_dtype`, sa pile complète de `loras` (avec cases actif/inactif) et ses réglages de sampling (`attention`, `sampler_name`, `scheduler`, `steps`, `shift_video`, `shift_audio`) : chaque branche devient un banc de test indépendant pour comparer modèles, LoRAs et samplers.
  - Les Réglages du projet conservent l'essence (mode, vidéo, chanson, contexte), les aperçus (`crf`, aperçu en direct) et les modèles partagés (`clip_name`, `clip_type`, `video_vae`, `audio_vae`) ; les Réglages par défaut gardent l'ensemble pour initialiser la 1re branche des nouveaux projets.
  - Le panneau de lancement (`Nouvelle prise` / `Clip suivant`) affiche désormais la pile complète de LoRAs (pré-remplie depuis la branche ou la prise forkée) pour activer, désactiver ou ajuster librement chaque LoRA sur une prise.
  - Migration transparente des projets existants : les branches pré-0.74 héritent automatiquement du modèle, du sampling et de la fusion `LoRAs projet + LoRAs de branche`, sans invalider aucune prise existante.

## 0.73.3

- **Graphe des prises : les nouvelles prises de clips adjacents restent sur la même ligne.**
  - Les grandes cases pointillées `+ clip suivant` ne sont plus créées sur les prises alternatives entre des clips déjà
    existants du plan (elles sont conservées sur la ligne du plan maître et après le dernier clip du plan ; le bouton
    `+ clip suivant` au survol de chaque carte reste disponible). Deux nouvelles prises consécutives (ex. clips 17 et 18)
    s'alignent désormais sur la même ligne.

## 0.73.2

- **Correction du crash ComfyUI lors de l'upscale depuis brouillon (`'list' object has no attribute 'unbind'`).**
  - `MiniMaxH3MotionContextLoadLatent` renvoie volontairement une simple liste `[video, audio]` plutôt qu'un
    `NestedTensor`, ce que `LTXVSeparateAVLatent` ne sait pas séparer.
  - Encore découpe désormais le `.safetensors` brouillon en fichiers `.latent` ComfyUI standards (`latent_tensor` +
    `latent_format_version_0`) via `latents.split_to_comfy_latents` et les charge directement avec le nœud natif
    `LoadLatent` de ComfyUI.

## 0.73.1

- **Correction de l'erreur « Nouvelle prise » (`le plan choisi ne passe pas par cette prise du clip N`).**
  - `_compose_launch_plan` dans `encore/engine.py` transmet désormais la prise `after` explicite du clip `index - 1`
    dans `prefer` lors de l'appel à `plans.plan_of(...)` (et n'échoue plus quand `after` est absent sur une nouvelle
    scène autonome), ce qui évite un faux blocage lors d'une *Nouvelle prise* sur un clip en changement de scène (`✂`)
    dont le prédécesseur diffère de la sélection enregistrée dans `selection.json` (ou se trouve sur une autre branche).
  - `plans.predecessor_of` se replie désormais sur `record.parent` (comme `takes.predecessor`), et les jobs en file
    exposent aussi `draft_upscale`.

## 0.73.0

- **Nouvelle branche à résolution supérieure depuis brouillons (latent upscale + passe 2 uniquement).**
  - Dans **Dupliquer la branche**, ajout de l'option **« upscaler vers une nouvelle résolution »** (`how="upscale"`) :
    crée une nouvelle branche à une résolution plus grande (ex. `0,6 MP → 0,9 MP`) en reprenant les clips choisis sous
    forme de brouillons à régénérer adossés à leurs latents `.safetensors` existants (`store/draft_upscale/<branche>/`).
  - Les clips en attente de régénération s'affichent sur la ligne *master* avec l'aperçu vidéo non upscalé, une bordure
    pointillée ambre, le badge `⇧ à régénérer` et la pastille `source → cible` (ainsi qu'un compteur dans l'en-tête de
    branche).
  - La régénération (clip par clip ou enchaînée via `▶▶`) saute totalement la passe 1, upscale le latent brouillon avec
    l'upscaler choisi (`LBH 3D` / `LBH 2D` / `ComfyUI`), ré-injecte le contexte déjà raffiné en haute résolution pour les
    clips en continuation, verrouille l'audio du brouillon par défaut en mode libre (optionnel), et n'exécute que les
    derniers steps de diffusion (`ManualSigmas`).
  - La résolution cible et les paramètres d'upscale sont verrouillés pour la branche ; une fois régénérée, la prise haute
    résolution remplace la carte brouillon en conservant le lien vers le latent d'origine pour pouvoir relancer une
    **Nouvelle prise** (autre graine) sur la passe 2. Les nouveaux clips ajoutés ensuite se génèrent normalement à la
    résolution de la nouvelle branche.

## 0.72.1

- **Graphe des prises : placement compact par contour de colonnes (corrige le décalage vertical en escalier).**
  - Remplacement du calcul par boîte englobante globale (`sizeOf`/`place`) dans `ui/plan_takes_ui.js` par un placement
    par contour de colonnes (`layoutForest`). Les nouvelles prises situées dans des colonnes disjointes s'alignent
    désormais sur la même ligne juste sous le *master plan* au lieu de descendre en escalier de droite à gauche, tout
    en garantissant une ligne principale droite, aucun chevauchement de cartes et aucun croisement de liens.

## 0.72.0

- **Nouveau type de sujet `scene` (scène d'inspiration, sans ancrage de frame).**
  - Ajout du type `scene` (`🎬 scène (inspiration)`), défini auprès de H3 comme une référence de scène (décor,
    personnages, lumière et ambiance) avec la fidélité **`partially_preserved`** par défaut (conserve la pièce,
    l'apparence des personnages, l'éclairage et l'atmosphère tout en laissant cadrage, caméra, déplacements et poses
    évoluer librement). S'utilise via `@nom` comme les autres sujets.
- **Lignes de dialogue sans sujet rattaché.**
  - Les répliques en mode libre peuvent désormais choisir **« — Sans sujet »** (`speaker` vide, pratique pour une voix
    off, un narrateur ou un figurant sans fiche sujet), avec ton/manière optionnel. La validation, la numérotation
    des voix H3 (`mark_speakers` / `speakersOf`) et le ré-import structuré des shots préservent ces répliques sans
    jamais les raccrocher à tort à un `@sujet` voisin.

## 0.71.0

- **Intégration de ComfyUI-H3-FaceRefine-Plus (Flow Lock anti-tremblement, Stitch Plus et Tone Match).**
  - Ajout de `ComfyUI-H3-FaceRefine-Plus` (`AnniCodex/ComfyUI-H3-FaceRefine-Plus`) dans les packs facultatifs
    installables en 1 clic depuis l'écran *Installation* (`node_packs.json`).
  - Lorsqu'il est installé et activé (activé par défaut), l'affinage des visages (`faces.py`) remplace automatiquement
    `H3FaceStitch` par **`H3FaceStitchPlus`** (`tone_mode="freq_sep"`, recollage antialiasé à séparation de fréquences)
    suivi de **`H3FaceFlowLock`** (recalage par flot optique pour supprimer le tremblement du visage), puis termine par
    **`H3FaceToneMatch`** (`lip_fix=True`, alimenté par `VHS_LoadVideoFFmpeg` quand il est disponible pour conserver
    les vraies couleurs BT.709). Repli transparent sur `H3FaceStitch` standard s'il n'est pas installé ou désactivé.
  - Ajout des options **FaceRefine Plus** et **Tone Match** dans la section *Visages affinés* de l'accueil, et
    indicateur de statut dans la fenêtre *Affiner les visages*.

## 0.70.0

- **Visualisation rideau avant / après sur l'application mobile (vidéos éditées uniquement).**
  - Ajout de `GET /api/compare/<job_id>` sur le serveur mobile (`mobile.py`) et autorisation des fichiers
    `previews/compare/*.mp4` : les prises issues d'une édition vidéo signalent `can_compare: true` et réutilisent
    l'extrait source mis en cache, calé exactement sur la tranche multi-intervalles de la prise (`edit_slice` /
    `edit_start` / `edit_video`).
  - Dans `mobile.html`, l'ouverture d'un clip édité terminé affiche un bouton **Rideau** (absent des prises non
    éditées, assemblages, VSR et visages) avec poignée tactile / glisser au doigt, lecture synchronisée (originale
    muette) et barre lecture/pause + curseur adaptée au mobile.

## 0.69.5

- **Correction des lignes d'options inactives restant visibles dans la modale ✨ Auto….** La règle CSS
  `.tk-inline { display: flex; }` écrasait l'attribut HTML `hidden` ; ajout de `.tk-inline[hidden] { display: none; }`
  pour n'afficher que la ligne correspondant au bouton radio actif (sections 1 et 2).

## 0.69.4

- **Intervalles automatiques par scène : choix par durée finale voulue et clips par défaut autour de 5 s.**
  - Ajout du mode **Par durée finale voulue** (par défaut dans la modale **✨ Auto…** de la frise) : indiquez la durée
    totale souhaitée pour les clips mis bout à bout, et Encore calcule automatiquement le nombre de clips (~5 s chacun)
    à répartir sur les scènes retenues (répartition équilibrée avec report sur les scènes plus longues, ou sélection
    espacée de scènes si la durée cible est inférieure à 1 clip par scène).
  - La durée par défaut d'un clip dans la modale Auto est désormais autour de **5 s** (`124` images / `5,2 s` pour un
    début d'intervalle, `119` images / `5,0 s` visibles pour les clips suivants). Les deux anciens modes par scène
    (*Par nombre de clips / scène* et *Par durée d'extrait / scène*) restent disponibles.

## 0.69.3

- **Correction des changements de modèle ou de LoRA parfois ignorés dans les paramètres du projet.**
  - Modifier un réglage dans la section *Le projet* (`essenceBox`) alors que la fenêtre des paramètres du projet est
    ouverte ne détache plus l'objet édité de `P.settings` (`applyProject` met à jour `P.settings` sur place sans écraser
    une sauvegarde en attente, et `essenceBox` vide la file de sauvegarde avant `PUT /essence`).
  - Les sélections discrètes dans les paramètres du projet (modèle, encodeur, VAE, LoRA, cases à cocher, ajout/suppression
    de LoRA) sauvegardent immédiatement (délai 0 ms) au lieu d'attendre 300 ms, les champs numériques/texte mettent aussi
    à jour la valeur dès la saisie (`input`), et le lancement de génération (`generate`/`fillBranch`/`assemble`) attend
    la fin des sauvegardes en cours (`flushSaves`) avant d'envoyer le travail au serveur.
  - Durcissement des listes filtrables `H3Pick` (`preventScroll: true` au focus, `overscroll-behavior: contain`) et
    invalidation explicite du cache texte serveur dans `takes.write_text_atomic`.

## 0.69.2

- **Correction du décalage en mode Rideau (curtain) et Côte à côte (side by side) sur les clips multi-intervalles.**
  La visionneuse (`compareView`) utilise désormais la vraie tranche source du clip (`record.studio.edit_slice`,
  `portion.clip.edit_start - context`, ou `H3.editSlice(p, index)`) au lieu de l'ancienne formule
  `edit_video.start_frame + raw_start`, recalant exactement la vidéo d'origine en mode Rideau et Côte à côte. Les
  nouvelles prises enregistrent aussi leur `edit_slice` exact dans `record.studio`, et `exports.py` gère proprement
  l'absence de `edit_video.end`.

## 0.69.1

- **Correction de la désynchronisation lors de la suppression, scission, fusion ou redimensionnement avant des clips
  déjà générés.** Ajout de `POST /branches/<id>/remove-clips` (`projects.remove_branch_clips`) pour recaler proprement
  sur le disque les prises suivantes (`clip_NNN`, `raw_start`, suites, `selection.json`) lorsqu'on supprime (`✕`) ou
  raccourcit un intervalle non généré situé devant un clip généré ; toutes les opérations de la frise modifiant le
  nombre de clips avant `S.locked` (suppression `✕`, scission `✂`, fusion avec pont, agrandissement/raccourcissement)
  passent désormais atomiquement par le serveur afin que `plan.clips` et `takes/` restent toujours synchronisés.

## 0.69.0

- **Insertion d'intervalles avant ou entre des clips déjà générés (décalage automatique sur place).** Glisser sur une
  zone vide de la frise source avant un clip déjà généré n'est plus bloqué : Encore insère les nouveaux clips
  directement dans la branche courante (`POST /branches/<id>/insert-clips`) et décale proprement sur le disque toutes
  les prises suivantes (`clip_NNN`, `raw_start`, `edit_start` ancré, suites et `selection.json`), sans toucher aux autres
  branches (refusé uniquement si une génération tourne dans la branche ou en plein milieu d'une continuation générée).
  Les clips nouvellement insérés devant un clip généré ancré restent librement éditables et redimensionnables.

## 0.68.3

- **Correction des vignettes d'aperçu manquantes dans la vue Prises (clips édités).** `projects.master_line()` et
  `P.lines` dans `plan_studio.js` conservent désormais les champs `edit` et `edit_start` de chaque clip (au lieu de
  les supprimer en ne gardant que `{frames, continue}`), et les cellules de la ligne maître utilisent toujours la ligne
  maître de leur branche afin d'afficher la bonne portion vidéo sur chaque clip multi-intervalles et sur toutes les
  branches.

## 0.68.2

- **Centrage automatique de la frise source sur le clip sélectionné.** Cliquer sur un clip édité (dans la liste des
  clips ou sur la frise globale) positionne désormais automatiquement la frise source zoomée sur l'intervalle de ce
  clip (et cale l'aperçu vidéo s'il est ouvert), sans décaler la vue quand on clique directement sur la frise.

## 0.68.1

- **Correction du décalage temporel sur la frise source & vignettes haute précision au zoom.** Correction des trois
  causes cumulées de décalage entre ce qu'affiche la frise et la portion réellement découpée : (1) `previews.filmstrip`
  utilise désormais un échantillonnage uniforme exact `fps=total/span:start_time=0:round=down` (avec `tpad` en fin de
  vidéo) au lieu de `(total + 0.45)/dur`, supprimant la dérive progressive (les anciennes planches en cache sont
  automatiquement regénérées) ; (2) chaque vignette du canvas est désormais calée sur son **bord gauche** au lieu de son
  centre (supprimant le décalage systématique d'une demi-vignette) ; (3) les vidéos courtes (`< 10 s`) ne sont plus
  étirées artificiellement à 10 s. Au zoom (`≥ 1,8×`), une planche locale haute précision (`?start=&end=`) est chargée
  automatiquement pour la fenêtre visible, le cadre de sélection s'aligne sur la durée H3 exacte couverte, et les
  miniatures des autres branches dans l'onglet Prises respectent désormais `edit` et `edit_start`.

## 0.68.0

- **Annulation d'une génération depuis la page mobile.** Les générations en cours et en attente sur la page mobile
  (`mobile.html`) disposent désormais d'un bouton tactile **✕** avec boîte de confirmation, relié à
  `POST /api/queue/cancel` sur le serveur mobile (protégé par l'en-tête `X-Encore: 1` et la vérification d'origine ;
  toute autre requête `POST` reste refusée).

## 0.67.4

- **Correction de la case d'activation des notifications ntfy.** Cocher ou décocher la case **ntfy** dans l'écran
  Projets enregistre désormais immédiatement l'état dans `config.json` (comme les autres cases de cet écran), au lieu
  de revenir à l'ancien état en quittant l'écran sans cliquer sur *Enregistrer*.

## 0.67.3

- **Mode automatique d'intervalles par scène (`✨ Auto…`) sur la frise source.** Détecte les grandes scènes de la vidéo
  d'origine (`GET /resources/detect-scenes` par nouveauté d'histogramme couleur sur fenêtre glissante + fondus au noir,
  auto-calibré en fonction de la durée de la vidéo) ou répartit en sections régulières, puis place un intervalle au
  milieu de chaque scène — réglable au choix **par nombre de clips** (ex. 2–3 clips par scène) ou **par durée
  d'extrait** (ex. 15 s par scène), avec calage optionnel sur les changements de plan locaux (`ffmpeg`), aperçu direct
  avec vignettes et cases à cocher, et remplacement des clips déverrouillés (en préservant les prises verrouillées).

## 0.67.2

- **Correction des noms de clips en double lors de la création par lot.** La création de plusieurs clips sur la frise
  source (glisser-créer, agrandissement gauche/droite, fusion avec pont) ainsi que le découpage sur les plans partagent
  désormais un ensemble commun de noms réservés sur tout le lot, garantissant l'unicité de chaque nom `edit_XX`.

## 0.67.1

- **Améliorations visuelles et zoom de la frise source.** Remplacement de la bande étirée par une planche 2D haute
  netteté (`112 px`, Lanczos) dessinée sur `<canvas>` HiDPI au ratio exact de la vidéo d'origine quel que soit le
  niveau de zoom (fini l'écrasement/étirement et le flou) ; hauteur de la frise portée à `104 px` ; contraste refondu
  avec un bandeau d'en-tête coloré opaque et les vignettes des intervalles édités affichées à pleine luminosité (seules
  les zones non utilisées sont assombries) ; ajout du zoom **Maj + molette** centré sous le curseur (jusqu'à 40x) et
  d'un bouton **⊞ Intervalles** pour zoomer directement sur la portion occupée par vos intervalles.

## 0.67.0

- **Édition vidéo multi-intervalles et frise source continue façon DaVinci.** Une branche en mode édition vidéo n'est
  plus limitée à un seul segment contigu : chaque clip peut suivre automatiquement le précédent, sauter vers un nouvel
  intervalle chronologique (`edit_start`) ou basculer en génération pure (`edit: false`, sans `<Video 1>`, en conservant
  le son H3), tout en restant 100 % compatible avec les projets et prises v8 existants.
- **Assistant graphique de création de clips sur la frise source.** Affiche un ruban continu de vignettes de toute la
  vidéo d'origine (`GET /resources/filmstrip`) avec les portions éditées en surimpression colorée, un aperçu vidéo
  synchronisé repliable, le zoom et toutes les actions directes à la souris : glisser sur une zone vide pour créer un
  intervalle avec **indicateur en direct du nombre de clips créés** et aperçu des coupes (tronçons réguliers ou coupes
  de plans `ffmpeg`), glisser un intervalle pour le déplacer sans perdre les prompts, tirer ses bords pour le
  redimensionner avec recalcul intelligent des clips, **scinder** un intervalle en deux (`✂`), **fusionner** deux
  intervalles qui se suivent (`🔗`) ou supprimer (`✕`). Un saut d'intervalle repasse automatiquement `continue` à `false`
  tout en laissant libre de le recocher à `true`.
- **Assemblage audio original par intervalles.** En mode son original, l'assembleur extrait désormais l'audio d'origine
  par tronçon contigu sur chaque intervalle édité et conserve le son généré par H3 sur les éventuels clips non édités
  intercalés.

## 0.66.3

- **Bouton « Exporter le plan ».** Ajout d'un bouton **Exporter le plan** dans la barre de l'écran Plan (à côté
  d'*Importer un plan…*) permettant de télécharger le plan affiché (plan maître ou plan de la sélection) en fichier
  `.plan.json`.

## 0.66.2

- **Jonctions glissables sur les timelines (plans et clips).** Tirez directement les poignées entre deux plans sur la
  mini-frise interne du clip (et les images clés `◆`) pour ajuster les timestamps en temps réel (mise à jour live des
  champs de plans, du temps H3 décalé et du débit de parole par plan ; `Alt` = pas de 0,05 s). Sur la timeline globale,
  tirez le bord droit d'un clip non verrouillé pour ajuster sa durée sur la grille légale de 17 images (`Maj` = raccord
  glissant avec le clip suivant sans décaler la suite).

## 0.66.1

- **Correctifs de l'assistant de plans.** La mini-frise éclaire désormais le plan correspondant au survol de la souris
  (et l'éteint en sortant) au lieu de le laisser allumé au clic ; suppression du texte `null` parasite affiché sous la
  mini-frise en l'absence d'avertissement ; correction de la détection du locuteur sur les répliques introduites dans
  une phrase (un sujet de type lieu comme `at @lieu` n'est plus confondu avec le personnage qui parle, le vrai locuteur
  est conservé et le préfixe `@nom says:` n'est plus dupliqué après `:`).

## 0.66.0

- **Assistant de découpage en plans dans l'onglet Plan (zéro syntaxe `[Shot N]` / `At 00:xx.xxx`).** Remplace le
  champ texte brut `description` par un champ dédié **Style visuel** (recopié par défaut du clip précédent), une
  **mini-frise interne du clip** montrant les segments de plans, les images clés et le décalage automatique du
  contexte H3 (`↪ +1,63 s` sur les clips `continue`) avec recalage en un clic, des cartes par plan avec timestamp
  et curseur, des menus rapides **Cadrage / Caméra / Astuces H3**, et un rappel de la fin du clip précédent.
- **Dialogues unifiés directement dans les plans (mode libre).** Supprime la double saisie « Répliques » en haut :
  les répliques s'éditent directement sous forme de blocs **Réplique** ordonnés dans chaque plan (Locuteur, ton /
  manière optionnel, langue, texte parlé — sans jamais écrire `<d>[Langue]…</d>`), synchronisés automatiquement
  avec `clip.dialogue`, avec contrôle du débit global **et par plan** (`> 3 mots/s`).
- **Interface allégée & compatibilité totale des projets v8.** Les sections vides **Ancres** et **Musique** (en
  mode libre) sont repliées par défaut, et les projets/prises v8 existants restent entièrement compatibles.

## 0.65.0

- **Fusion interactive d'un plan (« Fusionner avec un plan… »).** Compare une branche (son plan maître et ses
  prises) à un plan `.json` importé pour créer une nouvelle branche fusionnée conservant toutes les prises
  compatibles (avec réindexation des clips et mise à jour de `raw_start`). Gère les divisions de clips (1→N), les
  ajouts, suppressions (avec avertissement), écarts de libellés (appariement / dissociation manuels), choix du texte
  par clip, renommage automatique des sujets/fichiers en conflit (`@nom → @nom_2`), blocages explicites cliquables,
  segments de durée musicale, cascade de continuité (`↪`) et vignettes vidéo des prises (double-clic pour
  agrandir).
- **Import d'un plan dans « Nouvelle prise ».** Le bouton **Importer depuis un plan…** du panneau de lancement
  (`fork` / `next`) recherche la définition du clip portant le même libellé (ou propose la liste des clips), vérifie
  la durée et le raccord en mode musical avec blocages explicites (et option d'adaptation du minutage), et embarque
  les sujets/fichiers du clip sans modifier le plan maître de la branche.
- **Maintenabilité et tests E2E Windows.** Découpage d'`Engine` en mixins, décomposition de `Handler.route()` et de
  `plan_core`, écritures atomiques et verrous de cache, et exécution native des tests unitaires et Playwright sous
  Windows.

## 0.64.0

- **Les durées de clips sont les durées visibles.** La durée d'un clip, dans le plan et dans l'éditeur, est ce qu'il
  ajoute à la vidéo. Le recouvrement d'un clip qui continue le précédent (39 images par défaut) est ajouté et retiré
  par Encore seul : il n'apparaît plus nulle part (éditeur, frise, cases des prises). Durées possibles : 17k + 5
  images pour le premier clip et une nouvelle scène, un multiple de 17 pour un clip qui continue ; cocher ou
  décocher « continue » ramène la durée à la valeur permise la plus proche.
- **Plus d'amorce cachée.** Une nouvelle scène (✂) commence juste après le clip d'avant et se voit dès sa première
  image : plus de 1,6 s générées puis jetées, plus de phrase « hidden lead-in » dans le prompt (H3 ne la suivait
  pas : la scène démarrait dès l'image 0 et son début était coupé).
- **Les temps des textes comptent depuis le début visible** (`[Shot 2] At 00:03.000`, images clés, images à
  retoucher) : pour un clip qui continue, Encore leur ajoute le contexte en composant le prompt.
- **Fondu enchaîné supprimé** (réglage « Fondu aux raccords » du plan) : coupes franches partout. Le fondu des
  visages affinés aux raccords reste.
- **Format de plan v8.** Un plan v7 importé est converti : un clip qui continue perd son contexte de sa durée, une
  nouvelle scène garde la sienne. **Les projets créés avant la 0.64 ne s'ouvrent plus** (un message le dit) :
  recréez-les en important leur plan.
- Le skill `h3-clip-plan`, la spécification du plan, son schéma et le prompt système pour LLM suivent le format v8.

## 0.63.5

- **Correction : « chaîne de prises cassée » après une suppression.** Une nouvelle scène (✂) dont la prise d'avant
  a été supprimée reste seule : la sélection et l'arbre la traitaient déjà ainsi, mais la vérification de la chaîne
  la refusait quand rien de choisi avant elle ne prenait le relais. Relancer un clip après elle sur le plan maître,
  ou assembler depuis la fin, échouait alors (« the chain of takes is broken at … »). Elle commence maintenant la
  chaîne. Son lien vers la prise supprimée est gardé : la prise restaurée depuis la corbeille, la chaîne complète
  revient.

## 0.63.4

- **Plus rapide avec beaucoup de branches et de prises.** Le serveur relisait sur le disque tous les fichiers de prises
  du projet plusieurs fois par requête (une fois par branche pour l'écran des prises) : avec 30 clips et 4 branches,
  une modification se comptait en secondes. Les prises restent maintenant en mémoire ; à chaque requête, Encore ne
  liste que les dossiers de clips et ne relit que les fichiers ajoutés ou modifiés. `plans.json` et `project.json`
  de même. Une prise ajoutée, déplacée ou supprimée à la main dans le dossier est vue à la requête suivante.

## 0.63.3

- **Des libellés de clips par branche.** Sur l'écran des prises, chaque branche a sa propre ligne de libellés (numéro,
  nom du clip, ↪ ou ✂, nombre de prises de la branche, ≡) au-dessus de ses prises, tirée de son plan maître : deux
  branches aux plans différents n'affichent plus les noms et les coupures de la sélection. La ligne collée en haut de
  l'écran est celle de la branche visible ; elle change quand la ligne d'une autre branche passe dessous (qui
  disparaît alors pour ne pas apparaître deux fois). Les pointillés de coupure ne courent plus que sur la hauteur de
  leur branche, à ses propres coupures. ≡ sur un libellé d'une branche montre le clip de son plan.

## 0.63.2

- **Une commande en cours bloque la page.** Quand un clic (ou Entrée) envoie une commande au serveur — lancer,
  supprimer, enregistrer… —, toute la page est bloquée jusqu'à la réponse : plus aucun clic, aucune saisie, aucune
  valeur ne peut changer, et la commande ne peut pas partir deux fois. Après 0,3 s l'écran s'assombrit avec un
  indicateur (le bouton cliqué est souligné s'il est encore là) ; après 2 s, « Le serveur traite la demande… N s ».
  Les lectures et les enregistrements faits pendant la frappe ne bloquent pas.

## 0.63.1

- **Plan coloré.** Les champs du clip (résumé, description, son, musique) et l'onglet Prompt H3 colorent leur texte :
  les `@sujets` selon leur genre (un `@nom` inconnu en rouge souligné), la marque d'orateur `(S)`, les répliques
  `<d>…</d>` sur un fond léger (leur `[Langue]` atténuée), `[Shot N]` et les repères de temps (`At 00:03.600`), les
  mots du métier (valeurs de plan, mouvements de caméra, « Instrumental », « No music at all », « The shot ends
  with »…), et dans le prompt H3 ses `<Picture N>` / `<Audio N>` et ses titres de sections. Les champs restent de
  vrais champs (autocomplétion @, dépôts, curseur) : le texte coloré est dessiné dessous, à l'identique. La fenêtre
  ≡ du plan d'une prise colore ses textes aussi.
- **Les clips d'un sujet.** Chaque sujet de la liste du plan dit dans quels clips il est utilisé (« Dans 4 clip(s) :
  2, 5, 7–9 » : ses @mentions, les orateurs du dialogue, les réglages de sujet du clip) ; un numéro ouvre le clip, le
  survol surligne ces clips dans la liste à gauche. La même ligne dans la fenêtre ✎ du sujet.

## 0.63.0

- **Refaire en gardant la suite (↻⇥).** Une prise que le clip suivant continue peut être refaite sans perdre ce qui
  la suit : une nouvelle prise du même clip, sœur de l'ancienne, avec le plan actuel du clip et une nouvelle graine,
  **verrouillée aux deux bouts**. Son début continue la même prise que l'ancienne ; sa fin est la fin de l'ancienne
  (les images que ses suites ont reprises en contexte, ré-encodées et remises à leur place par le nœud vidéo
  existante de MultiRef) ; H3 ne refait que le milieu. Le son des deux bouts est gardé en mode libre (avec un fondu
  de 8 pas de chaque côté), toute la chanson en clip musical ; avec l'upscale latent, les deux passes gardent les
  deux bouts. Testé à la main : le milieu change (même avec un autre geste dans le texte) et rejoint naturellement
  la fin gardée.
- Une fois la prise faite, **les prises qui suivaient l'ancienne sont recopiées après elle**, jusqu'à la première
  coupure : tout l'arbre (par défaut) ou seulement la chaîne sélectionnée, au choix dans la fenêtre. Les copies
  gardent leurs fichiers, leurs versions agrandies, leurs visages affinés et le plan d'après elles, et sont marquées
  ⧉ comme les copies de branche. L'ancienne prise et sa descendance restent ; la sélection passe sur la nouvelle et
  la copie de la chaîne choisie avant.
- Refusé, avec la raison, quand rien ne continue la prise, quand la durée du clip a changé dans le plan, quand son
  réglage « continue » a changé ou que la branche n'est plus à la taille de la prise.

## 0.62.6

- **Page mobile : les infos de génération.** Un bouton **ⓘ** sur chaque ligne de la file (en cours, en attente,
  terminées) et dans le lecteur montre : le clip et son nom, la prise, la graine, la taille, la durée, la date et le
  temps de génération ; le **prompt envoyé à H3** en entier (ou celui qui va partir), avec un bouton Copier ; quelle
  image est `<Picture N>` et quelle voix `<Audio N>` ; le modèle, les LoRA, les étapes et l'upscale. Pour un VSR ou
  un affinage de visages : ceux de la prise d'origine, plus le facteur ou les forces de chaque visage. Le prompt d'une
  prise est recomposé à partir de la portion de plan gardée avec elle (le même que celui envoyé). La page reste en
  lecture seule ; l'appli de bureau ne change pas.

## 0.62.5

- **Importer un plan garde les images et voix des sujets.** À chaque nouvelle version d'un plan importée, les sujets
  perdaient leurs images et leurs voix (le fichier les déclare sans le fichier réel) : il fallait tout rattacher.
  L'import propose maintenant une case « Garder les images et voix des sujets de même nom », cochée par défaut :
  un sujet qui porte le même nom qu'avant reprend ses images et sa voix, avec leurs fichiers ; tout autre fichier
  de même étiquette et de même type (décor, ancre) reprend son fichier réel. Le reste (descriptions, clips, sujets
  nouveaux) vient du nouveau plan. Les médias de l'ancien plan gagnent : pour prendre ceux du fichier, décocher la
  case. Le message après l'import dit ce qui a été repris.
- Même case pour une **nouvelle branche à partir d'un fichier de plan** : elle reprend les médias de la branche
  sélectionnée.

## 0.62.4

- **Voix : seules les voix de ceux qui parlent sont jointes au clip.** Encore joignait la voix de chaque sujet nommé
  dans un clip, même s'il n'y disait rien : dans une scène avec beaucoup de personnages, la limite de H3 (3 voix, 12
  fichiers de référence en tout) était vite dépassée. Un sujet n'a maintenant sa voix que s'il parle dans le clip
  (une réplique `<d>…</d>` du résumé ou de la description lui revient, il est écrit `@nom (S)`, ou une ligne de
  `dialogue` est à lui). Un
  personnage présent mais muet n'a que son image ; s'il fait quand même un bruit, H3 lui choisit un timbre.
- **Voix : un réglage par sujet et par clip.** Dans les sujets du clip, à côté de la rétention de voix : « voix s'il
  parle » (par défaut), « voix toujours » (un rire, un cri sans réplique), « sans voix » (H3 choisit). Clé de plan
  `voice_use` (`auto`, `always`, `never`), facultative : les plans existants restent valides et passent en `auto`.
  Un clip au prompt écrit à la main garde toutes ses voix (ses numéros `<Audio N>` ne changent pas).
- Compatibilité : les anciens clips passent eux aussi en « voix s'il parle » ; une nouvelle prise d'un clip où un
  personnage muet avait sa voix a donc un prompt sans elle. Les prises déjà faites ne changent pas.

## 0.62.3

- **Visages affinés : plus de rechargement des modèles entre l'analyse et le raffinage.** ComfyUI ne garde en cache
  que les nœuds de la dernière génération : l'analyse (sans H3) lui faisait oublier les modèles, que le raffinage
  relisait sur le disque (environ 40 s par affinage, et souvent encore au clip suivant). L'analyse contient
  maintenant aussi les chargeurs de H3, reliés à rien (ils ne tournent pas, ComfyUI les garde).
- **Visages affinés : une force « de près » par visage.** La force d'un visage qui n'est plus agrandi (visage proche)
  était fixée à 0,30 ; un 2ᵉ curseur « de près » la règle maintenant visage par visage dans la fenêtre d'affinage
  (0,10 à 0,99, 0,30 par défaut, jamais au-dessus de la force max). Entre les deux, la force suit toujours
  l'agrandissement du visage.
- **Visages affinés : les valeurs du masque dans Avant / après.** Sous la vidéo, pour l'image montrée : son numéro
  et, pour chaque visage, la force demandée à H3, le poids du recollage (0 = l'original gardé, 1 = le visage refait)
  et l'agrandissement du visage sur la toile de 512. Pour régler les deux forces en voyant ce qui est appliqué
  (MultiRef arrondit un peu la force et prend la plus forte de chaque groupe de 4 images). L'agrandissement ne
  s'affiche que pour les visages affinés à partir de cette version.
- **Visages affinés : moins de bruit et un peu plus vite.** La vidéo de force a maintenant une piste son muette :
  ComfyUI ne lève plus une longue erreur en essayant d'y lire un son. Les vidéos de l'analyse sont réduites (la zone
  au quart, la détection à moitié) et les masques encodés vite, sans perte. Le journal d'Encore donne le temps de
  chaque étape (« faces timing »).

## 0.62.2

- **Visages affinés : une marge autour du visage, réglable.** Le détecteur encadre le visage du front au menton, sans
  les cheveux : quand H3 refaisait la tête un peu plus petite, les cheveux d'origine dépassaient au-dessus. La zone
  recollée s'agrandit maintenant d'une marge de chaque côté (80 pixels de la toile de 512 par défaut, donc
  proportionnelle au visage : environ 40 % de sa taille en plus de chaque côté), pour l'image et son masque ; réglage
  « Marge autour du visage » dans les réglages (section Visages affinés, 0 à 256). Pris en compte aux prochains
  affinages.

## 0.62.1

- **Visages affinés : fondu aux raccords.** Un petit saut restait au raccord entre deux clips qui s'enchaînent. Un
  clip « continue » commence par une copie de la fin du clip d'avant (son contexte, coupé à l'assemblage) : ces
  images montrent les mêmes instants des deux côtés. L'assemblage fond maintenant les visages sur les dernières
  images avant le raccord (8 par défaut, réglage « Fondu aux raccords » dans les réglages, 0 = aucun, pas plus que le
  contexte), dans les masques des visages de l'une ou l'autre prise : le visage du premier clip passe à celui du
  suivant, sans rien inventer, puis le raccord. Hors des visages l'image ne change pas ; la durée non plus.
  Seulement entre clips qui s'enchaînent, quand l'un d'eux a des visages affinés.

## 0.62.0

- **Visages affinés : la force suit la taille du visage, image par image.** À force fixe, un visage qui se rapproche
  dérivait (un saut au raccord avec le clip suivant) et perdait du détail. Une courte analyse passe maintenant
  d'abord (sans H3 : chaque visage suivi, sa fenêtre de recadrage collée en blanc sur du noir, mesurée par Encore sur
  chaque image). Elle donne deux courbes, lissées dans le temps : la force de H3 (celle choisie, 0,90 par défaut, tant
  que la fenêtre est agrandie 2 fois ou plus sur la toile ; jusqu'à 0,30 quand elle n'est plus agrandie) et le poids
  du recollage (nul sous un agrandissement de 0,9 : un visage plus grand que la toile reste l'original). La force
  passe par le masque fractionnaire de MultiRef (mode `spatial`, une petite vidéo grise, une valeur par image ;
  denoise 1,0) : rien n'est modifié dans ComfyUI. Calibré sur tests : 0,90 reconstruit la forme d'un visage lointain,
  0,50 ne fait que le lisser.
- La force de la fenêtre est maintenant la force maximale (0,30 à 0,99, 0,90 par défaut).
- Les références de l'affinage ont la taille du réglage de la prise (max par défaut) au lieu de match.

## 0.61.1

- **Visages affinés : seuls les visages changent.** La prise entière revenait de ComfyUI (décodée en RGB, recollée,
  réencodée) : l'image autour des visages bougeait un peu en couleur et en qualité, ce qui se voyait au raccord avec
  le clip suivant. ComfyUI rend maintenant aussi le masque exact de ce qui a été collé (le même nœud de recollage, du
  blanc collé sur du noir, sans ajustement de couleur), et Encore compose lui-même la version avec ffmpeg, en YUV :
  les pixels de la prise partout, les visages venus de ComfyUI. Gardé en `faces/<prise>_mask.mp4` (les visages
  ajoutés y sont fusionnés).
- Les clics sont mis à l'échelle de la taille réelle de la vidéo envoyée, si elle diffère de la fiche de la prise.

## 0.61.0

- **Affiner les visages lointains (☺, facultatif).** MiniMax H3 rend mal un visage petit dans l'image. ☺ au survol
  d'une prise ouvre une fenêtre qui la montre : cliquer sur chaque visage à affiner, sur une image où il est visible
  (une pastille numérotée, 6 au plus), donner à chacun une force (0,35 par défaut), « Affiner ». Une tâche, une passe
  par visage, enchaînées : le visage le plus proche du clic est suivi dans la prise (par sa propre identité), recadré
  sur une toile de 512, refait par H3 à faible denoise en 4 pas (prompt, images et modèles de la prise, son gardé
  pour les lèvres), puis recollé. Demande le pack ComfyUI-H3-FaceRefine et son détecteur `face_yolov8m.pt` (proposés
  tous deux à l'écran Installation) ; la régénération passe par le nœud V2V de MultiRef. Idée et nœuds de
  ComfyUI-H3-FaceRefine (Carasibana).
- Le résultat est une version de la prise (`faces/`, avec le son exact de la prise, ses visages et une vidéo de
  détection chacun) : badge ☺, **Avant / après** (affinée, côte à côte, rideau), téléchargement, corbeille.
  L'assemblage et le ×2 partent d'elle ; un ×2 fait avant part à la corbeille. Ajouter un visage fait une passe de
  plus sur la version affinée ; en retirer ou en changer un les refait tous depuis la prise. Une branche dupliquée la
  copie.
- Le son de la prise est envoyé suivi d'un peu de silence : la grille audio de H3 peut finir quelques millisecondes
  après le son du mp4, ce que MultiRef refuse.

## 0.60.0

- **Dupliquer une branche copie vraiment ses prises.** Chaque clip gardé devient une nouvelle prise de la nouvelle
  branche, sur sa ligne du plan maître, avec ses propres fichiers (vidéo, latent, versions agrandies) et des liens
  entre les copies (un début de scène ne continue rien). Les branches sont entièrement indépendantes : plus de
  prises partagées par référence. Corrige, dans une branche dupliquée, des clips impossibles à sélectionner, un clic
  qui allumait un lien de l'autre branche et une génération qui attendait un clip laissé libre sans rapport,
  plusieurs clips avant.
- **Badge ⧉ sur une copie.** Le survoler allume la prise d'origine ; cliquer dessus déplie la branche d'origine, y
  amène la vue et la fait clignoter. Bulle « Copiée de « Branche 1 » — cliquer pour y aller », ou « Copiée d'une
  prise supprimée ».
- Changements de comportement : supprimer la branche d'origine (ou une de ses prises) supprime ses prises, les copies
  restent ; les sujets du plan maître de la nouvelle branche restent modifiables jusqu'à sa première prise propre ;
  en mode libre, la durée des clips laissés libres n'est plus verrouillée. Les branches dupliquées avant la 0.60 ne
  sont pas converties.

## 0.59.0

- **« Clip suivant » au-delà du plan maître : le clip rejoint le plan maître.** Quand le plan maître n'a pas de clip
  à cet index, le panneau de lancement propose une copie du clip précédent, comme avant ; une fois la génération
  lancée (pas à l'ouverture du panneau), ce clip, tel que lancé avec ses retouches, devient le clip suivant du plan
  maître de la branche (nom propre, sans graine), et la ligne du plan maître affiche sa case vide. Seulement dans ce
  cas : un clip que le plan maître a déjà en est repris et n'est pas ajouté de nouveau.

## 0.58.0

- **Tampon de fin silencieux en mode libre.** En mode libre, le modèle étalait ses répliques sur le clip allongé de 17
  images, et la fin de la phrase tombait dans le tampon coupé au montage. Le son du tampon est maintenant figé sur un
  silence (silence encodé par le VAE audio de H3 à la place du son du latent cible, masque sur le son seul : contexte
  figé comme avant, partie prévue générée, fondu de 2 images, tampon figé) : les répliques se terminent dans la
  partie prévue ; l'image du tampon reste générée. Testé dans ComfyUI avant intégration. Nœuds utilisés : natifs,
  VHS et MultiRef (« H3 Set AV Noise Mask »), aucun nouveau pack. Le clip musical ne change pas. En mode libre avec
  l'upscale latent, pas de tampon pour l'instant (une note le signale).

## 0.57.2

- **Page mobile : le bouton « retour » du téléphone ferme la vidéo.** Il ramenait à la page d'avant (l'accueil du
  navigateur) ; il ferme maintenant la vidéo ou l'aperçu agrandi et revient à la liste. « Fermer » fait de même.

## 0.57.1

- **Aperçu en direct dans la file (et sur la page mobile) réparé.** L'aperçu du sampling peut être une courte vidéo
  (KJNodes) et non une image : la file l'affichait comme une image cassée. Il est maintenant lu comme une vidéo
  (muette dans la ligne, avec le son en grand) ou affiché comme une image selon ce qu'envoie ComfyUI, et le grand
  aperçu suit les nouvelles versions.

## 0.57.0

- **La file garde les générations terminées.** Une section « Terminées » sous « En cours » et « En attente » : ce
  qui s'est terminé depuis le démarrage d'Encore (clips, assemblages, agrandissements), la plus récente en haut, avec
  son statut (✓ terminée, ✗ erreur et son message, ⊘ annulée), son heure et sa durée. **Vider les terminées** vide la
  liste ; un redémarrage aussi (200 lignes au plus).
- **Miniatures et aperçu dans la file.** Une prise terminée a sa miniature (la partie qui va au montage), une vidéo
  assemblée aussi ; le clip en cours montre l'aperçu du sampling. Double-clic : la grande fenêtre de la prise (celle de
  l'écran des prises pour le projet ouvert, avec versions courte et longue), le lecteur pour une autre vidéo, l'aperçu
  en grand qui suit la génération.
- **Page mobile sur le réseau local.** Réglage de l'écran d'accueil, désactivé par défaut : un second petit serveur
  (port 8263 par défaut) montre la file sur un téléphone du même réseau (en cours avec l'aperçu, en attente, terminées
  avec miniatures ; un tap lit une prise en plein écran, version longue à la demande). Lecture seule, sans code ;
  l'API d'Encore reste sur ce PC. L'adresse à ouvrir est affichée dans l'écran d'accueil et dans la console.

## 0.56.1

- **Grande fenêtre : la barre de lecture ne saute plus.** Le texte du temps a une largeur fixe : en passant d'une
  partie à l'autre (contexte, montage, tampon), la barre gardait sa place mais changeait de longueur et ses zones se
  décalaient. Libellés des parties raccourcis ; plus de cadre bleu autour de la barre après un clic.

## 0.56.0

- **Tampon de fin (Geiru drop).** Nouveau réglage de branche (fenêtre **réglages…**, Génération), désactivé par
  défaut : chaque clip est généré 17 images plus long que prévu, le dernier compris. Le clip suivant repart de la fin
  de la partie prévue et non des toutes dernières images générées, souvent les moins stables : Encore lui envoie une
  copie du latent de la prise coupée à ses images prévues (vidéo et son), sans décalage du son. Environ 8 % de temps de
  génération en plus ; la timeline et le plan ne changent pas ; une prise faite sans l'option n'est jamais coupée. Pas
  appliqué à un clip qui édite une vidéo. En clip musical, la chanson est complétée d'une seconde de silence pour un
  dernier clip qui la dépasse. La fiche de la prise et celle de la vidéo assemblée le mentionnent.
- **Version courte / version longue d'une prise.** Les vignettes, la grande fenêtre (et la comparaison, et la lecture
  d'une prise agrandie) montrent la partie qui ira au montage : plus le contexte (fin du clip précédent refaite) au
  début, ni le tampon à la fin. Le bouton **Version longue** montre tout le fichier, ses parties marquées sur la barre
  de lecture (contexte et tampon hachurés, fondu enchaîné en bleu hachuré) ; le temps affiché dit dans quelle partie
  on est. La grande fenêtre a désormais ses propres contrôles (lecture, son, barre, plein écran).

## 0.55.1

- **Comparer une prise éditée avec l'origine.** Dans la grande fenêtre d'une prise (double-clic), pour un clip qui
  édite une vidéo, trois boutons : **Éditée** (la vidéo éditée seule, comme avant), **Côte à côte** (l'origine à
  gauche, l'éditée à droite) et **Rideau** (les deux superposées, une barre à glisser : à gauche l'origine, à droite
  l'éditée, avec ▶ et une barre de lecture). Le passage d'origine est exactement celui de la prise (début du
  segment + sa place dans la ligne de temps, amorce comprise), préparé une fois par ffmpeg à la taille et au cadrage
  de la prise, puis gardé ; il suit la vidéo éditée (lecture, pause, déplacement, boucle), sans son. La fenêtre se
  rouvre dans le dernier mode choisi.

## 0.55.0

- **Agrandir avec RelayVSR (×2 ou ×4).** RelayVSR est l'agrandisseur vidéo natif de ComfyUI : un modèle Wan2.2 5B
  en un pas pose des images de référence, un petit décodeur fait les autres ; le ×2 a été réentraîné pour passer
  après H3. Le bouton **⤢** ouvre une fenêtre qui propose ×2 (le défaut) ou ×4 ; un choix n'est proposé que si ses
  deux fichiers (modèle et VAE) sont dans ComfyUI, sinon la fenêtre dit ce qui manque.
  - **Une prise (clip isolé)** : ⤢ au survol de sa carte. La prise entière est agrandie, son compris ; la prise
    elle-même ne change pas. Le résultat reste attaché à la carte (badge « ×2 » / « ×4 ») : la fenêtre le lit, le
    télécharge ou le met à la corbeille. Il n'apparaît pas dans la liste des vidéos assemblées.
  - **Une vidéo assemblée** : ⤢ dans le panneau des vidéos et dans la fenêtre « Vidéos assemblées… ». Ses prises
    sont agrandies (sauf celles qui le sont déjà), puis la vidéo est refaite à l'identique (mêmes coupes, même son)
    à la taille ×2 / ×4. La nouvelle vidéo se range sous l'originale, en retrait, avec un badge ; sa fiche dit d'où
    elle vient. Une vidéo assemblée avant cette version s'agrandit aussi (d'après sa fiche).
  - Chaque prise agrandie est gardée (dossier `upscaled/` du projet) et resservie : rien n'est calculé deux fois.
  - Dans la file comme les générations (progression, annulation, pause) ; une prise mise à la corbeille emporte ses
    versions agrandies, la restaurer les rend.
  - Écran Installation : les fichiers RelayVSR ×2 et ×4 (optionnels) se téléchargent comme les autres modèles.
  - Repères mesurés sur une vraie machine : ×2 ≈ 6 s de calcul par seconde de vidéo, ×4 ≈ 23 s.

## 0.54.2

- **Corrigé : 🗑 sur une prise emportait des nouvelles scènes.** Supprimer une prise emportait toutes les prises
  rangées après elle, y compris une nouvelle scène (✂) qui n'en dépend en rien, et tout ce qui la suivait.
  Maintenant seules partent les prises qui la continuent. Une nouvelle scène dont la prise d'avant est supprimée
  reste, seule, comme une scène lancée en avance : la sélection la garde (après un trou), son plan prend le clip
  d'avant dans le plan maître, « assembler » fait sa portion ; restaurer la prise depuis la corbeille la rebranche.
- **Corrigé : refus « des générations dépendent de ces prises »** quand une nouvelle scène était en file après la
  prise : seule une génération qui continue réellement une des prises supprimées bloque maintenant.
- **Branche dupliquée** : les clips repris supprimés y deviennent des clips libres, au lieu de couper tous les clips
  repris après eux.
- **File** : une nouvelle scène lancée derrière une génération encore en file ne l'attend plus ; l'annuler, la
  supprimer ou la voir échouer n'annule plus la scène ni ce qui la continue.
- **Corrigé : ligne du plan maître sur plusieurs étages.** Des clips de la ligne qui démarrent une scène, lancés
  avant les clips d'avant, partaient chacun sur une nouvelle rangée une fois ces clips lancés. Ils restent sur la
  ligne, derrière le clip d'avant.

## 0.54.1

- **Supprimer une prise ne recrée plus toutes les vignettes** et ne ramène plus la vue en haut à gauche. Après la
  suppression, la page relisait le projet comme si elle en ouvrait un autre : tout l'écran des prises repartait de
  zéro (vignettes rechargées, quelques secondes de gel sur un gros graphe). Maintenant, seules les prises sont
  relues : les vignettes restent, la vue aussi. Seule l'ouverture d'un projet repart de zéro.
- **Retour du plan maître : la vue revient là où elle était.** Pendant que l'écran du plan était ouvert, l'écran des
  prises, caché, enregistrait une position à 0.
- **Au lancement, l'écran du plan ne s'affiche plus un instant** avant l'écran des prises.

## 0.54.0

- **Adoucir la fin du débruitage (contre la dérive)**, nouveau réglage de branche (Réglages de la branche →
  Génération), désactivé par défaut. Le planning de bruit de H3 finit par un grand pas (de 63 % à 0 avec 8 pas) qui
  fixe presque tout le détail fin : au fil d'une chaîne, chaque clip sort un peu plus accentué que celui qu'il
  continue, ce qui fait vieillir les visages. Activé, Encore calcule lui-même les niveaux de bruit (planificateur
  « simple » avec le décalage vidéo du projet) et remonte les derniers avant zéro, avec la formule de « H3 Sigmas
  Tail » (ComfyUI-H3-Motion-Context) ; il les envoie avec le nœud ManualSigmas de ComfyUI, rien à installer.
  Réglages : niveaux remontés (3) et force (0,5), les valeurs testées par l'auteur. Sans effet, et dit dans la
  fenêtre, avec l'upscale latent ou un autre planificateur que « simple ». Chaque prise garde le réglage avec lequel
  elle a été faite (fenêtre du plan de la prise, fiche des vidéos assemblées) ; une nouvelle branche reprend celui
  de la branche d'origine. Pour juger : deux branches identiques, l'une avec, l'autre sans.

## 0.53.9

- **Les sélections à trous fonctionnent partout.** Un trou, c'est un ou des clips sans prise avant une nouvelle
  scène générée en avance (0.53.6) : par exemple 1 → 2, rien pour 3 et 4, puis 5 → 6. Jusqu'ici, plusieurs
  endroits s'arrêtaient au trou et perdaient ce qu'il y avait derrière. Corrigé :
  - la sélection garde les deux parties : sur la page, à l'enregistrement, quand une prise arrive (choix
    automatique) et quand on met des prises à la corbeille (seules partent les prises supprimées et celles qui en
    dépendent) ;
  - la barre de sélection l'affiche « 1 → 2 ⋯ 5 → 6 » ;
  - replier une branche ou changer de branche reprend la première brindille au-delà du trou ;
  - le plan de la sélection (et « nouvelle branche avec ce plan ») prend chaque clip avec sa prise, et les clips
    du trou dans le plan maître ;
  - la fenêtre « dupliquer » montre tous les clips choisis, avec « ⋯ » à la place du trou ; les clips du trou
    restent libres dans la copie ;
  - **▶▶ compléter la sélection** génère aussi les clips du trou (chacun après le précédent, avec le plan
    maître), puis la suite, et assemble jusqu'au bout.
- **Assembler une portion.** « assembler » sur un clip qui a un trou avant lui n'est plus refusé : il assemble les
  clips depuis le trou jusqu'à lui. Le libellé donne le bon intervalle (« ▶ assembler 5–6 » sur le clip 6,
  « ▶ assembler 1–2 » sur le clip 2), sur les prises, dans la barre de sélection et dans la file. La vidéo commence
  au premier clip de la portion (sans la vidéo de départ) ; sa fiche et la liste des vidéos indiquent les clips
  qu'elle contient.

## 0.53.8

- **Plan maître : seuls les sujets utilisés sont figés.** Jusqu'ici, la première génération d'une branche figeait
  tous les sujets de son plan maître. Maintenant, un sujet (et ses images, sa voix) n'est figé que si une prise de
  la branche ou une génération en file ou en cours l'a utilisé ; les autres restent modifiables. Chaque prise garde
  la liste de ses sujets : c'est elle qui compte, pas le plan maître actuel. Une génération annulée ou en erreur
  libère ce que plus rien n'utilise. Plus rien n'est enregistré à part : ce qui est figé se lit sur les générations
  (les branches existantes suivent la nouvelle règle dès l'ouverture).

## 0.53.7

- **Corrigé : continuer une nouvelle scène lancée en avance.** Une nouvelle scène générée avant les clips d'avant
  (0.53.6) ne pouvait pas avoir de suite : lancer le clip qui la continue, une nouvelle prise d'elle ou le clip
  suivant depuis sa carte échouait avec « Le clip N n'a pas encore de prise dans cette branche ». Le plan d'une
  suite de prises qui part d'une telle scène prend maintenant les clips d'avant dans le plan maître (sans prise,
  en lecture seule). L'assemblage, lui, attend toujours une prise pour chaque clip, et le dit ; ▶▶ propose ceux
  qui manquent.

## 0.53.6

- **Un clip qui démarre une scène se génère à tout moment**, sans attendre les clips d'avant : sur la ligne du plan
  maître, sa case est active dès le début (▶). Il n'a rien besoin du clip précédent (aucun latent ni image n'est
  envoyé à ComfyUI). Sa prise se range sur la ligne, après la case du clip d'avant ; ▶▶ génère ensuite ce qui
  manque, et l'assemblage la reprend à sa place. Un clip qui continue une scène a toujours besoin de la prise (ou
  de la génération en file) du clip juste avant.
- **Plan maître : seuls les clips lancés sont figés.** Jusqu'ici, la première génération d'une branche figeait tous
  les clips du plan maître. Maintenant, seuls les clips lancés sur la ligne (une prise, ou une génération en file
  ou en cours) sont en lecture seule. Les autres restent modifiables ; avant le dernier clip lancé, rien ne s'insère,
  ne se supprime ni ne se déplace, et dans un plan minuté (clip musical, vidéo éditée) leur durée et leur lien
  restent, pour que les clips lancés gardent leur moment. Une génération annulée ou en erreur libère son clip. Les
  sujets restent figés dès la première génération (le contrat de la branche). Les branches existantes sont
  recalculées à l'ouverture.

## 0.53.5

- **Corrigé : un réglage enregistré pouvait être écrasé par un enregistrement plus ancien.** Ajouter un LoRA puis
  le choisir envoie deux enregistrements ; un serveur occupé (une génération, la page qui l'interroge) pouvait
  traiter le premier après le second, et le fichier gardait une ligne vide (« aucune valeur de LoRA » au
  lancement). Valait pour tous les enregistrements différés : réglages du projet, réglages par défaut, upscale et
  LoRA d'une branche, sélection des prises.
  - Ces enregistrements partent un par un (le suivant attend la fin du précédent et envoie l'état le plus récent),
    portent l'identifiant de la page et un numéro croissant (le serveur ignore un enregistrement plus ancien qu'un
    autre déjà appliqué, et le note au journal), et restent attachés au projet où la modification a été faite.
  - Fermer une fenêtre envoie ce qui attendait ; la fenêtre des réglages relit le serveur à l'ouverture et affiche
    « Enregistré ✓ » (un échec reste affiché).
- **Projets isolés.** Une réponse d'un projet qui arrive quand un autre projet est ouvert n'est plus appliquée à
  celui-ci ; changer de projet enregistre d'abord le plan et les réglages en attente du projet quitté.
- **Une modification à la fois par projet.** Toutes les requêtes qui modifient un projet, et le moteur quand il
  écrit une prise et la sélection, passent l'une après l'autre pour ce projet ; deux projets ne s'attendent plus
  (un seul verrou pour toute l'application jusqu'ici). Les modifications refusées sont notées au journal.

## 0.53.4

- **Corrigé : « Découper sur les plans » gardait le clip d'exemple d'un plan neuf** après le segment (il ne tenait
  pas dans une vidéo courte, donc passait pour un clip qui continue la vidéo). Les clips après le segment ne sont
  plus gardés que sur demande : la confirmation a une case « garder les N clip(s) après le segment », décochée.
- **Le segment finit où finissent les clips** : les longueurs de clip de H3 (5 + 17 × n images) ne couvrent pas
  toujours tout le segment (une vidéo de 5,08 s : 4,46 s). Après le découpage, la fin du segment est ramenée à la
  fin du dernier clip édité, et les réglages disent combien de secondes ne tiennent pas (avancer le début du
  segment pour le décaler).

## 0.53.3

- **Corrigé : éditer une vidéo plus courte que le segment par défaut** (une vidéo de 5 s, segment de 0 à 10 s) :
  « Découper sur les plans » remplissait les 10 s, des clips tombaient après la fin de la vidéo et tout le reste
  déraillait. Le segment ne dépasse plus jamais la vidéo : Encore mesure sa durée avec ffmpeg, et une fin après la
  vidéo est ramenée à sa dernière image (un début après cette fin revient à 0), quand la vidéo est choisie, quand le
  plan est enregistré et dans les réglages du plan, avec la mention « Segment ramené à la durée de la vidéo ».
  « Découper sur les plans » vérifie la durée réelle avant de découper ; un clip dont l'extrait sort de la vidéo est
  refusé avant l'envoi à ComfyUI, avec la raison.

## 0.53.2

- **Édition d'une vidéo : « Découper sur les plans » n'écrit plus « Same framing, camera motion, actions and timing
  as <Video 1>, frame by frame. »** en tête des Shots de chaque clip. H3 reprend de lui-même le cadrage et les
  mouvements de `<Video 1>` ; cette demande de fidélité image par image le tirait vers l'original, y compris le
  personnage à remplacer. Il reste `[Shot 1] Everything the edit does not change stays as in <Video 1>.` L'aide du
  champ Shots d'un clip édité dit de décrire la transformation faite, sans demander de recopier l'original. Les
  plans existants gardent leurs textes : retirer la phrase à la main là où elle est.

## 0.53.1

- **Journal d'erreurs** : `logs/encore.log`, à côté de `config.json` (cinq fichiers de 1 Mo au plus). Il garde les
  générations et assemblages qui échouent (projet, branche, clip, prise, et l'erreur complète de ComfyUI : nœud,
  message, trace), les prises qui n'ont pas pu être récupérées, les erreurs internes du serveur, la connexion à
  ComfyUI (ouverte, perdue, générations reprises au démarrage), les générations retirées ou annulées.
  **Installation… → Voir le journal…** en montre la fin, avec Télécharger et Copier.
- **Supprimer une vidéo assemblée** : 🗑 sur chaque vidéo, dans le panneau de droite et dans la fenêtre « Vidéos
  assemblées… ». Après confirmation, la vidéo part à la corbeille du projet avec sa fiche (Restaurer la remet) ;
  les prises qui la composent restent.
- **Corrigé : vignette noire d'une prise reprise par une copie de branche.** Une prise montrée dans une branche
  et dans la copie qui la reprend n'avait sa vidéo que dans une des deux cartes (une seule vidéo par prise pour
  toute la page) ; chaque carte a maintenant la sienne.

## 0.53.0

- **Images à retoucher** (édition d'une vidéo) : un bouton **Images à retoucher…**, dans la consigne commune et
  en tête de chaque clip édité. On choisit les clips et les instants (par défaut la dernière image de chaque clip
  et la première de chaque scène ; en option une image toutes les N secondes dans les plans longs) ; Encore
  extrait avec ffmpeg les images exactes de la vidéo d'origine, à la taille de la branche et cadrées comme H3 les
  reçoit, dans un dossier du projet (`retouche/<branche>_<date>/`, chemin affiché et copiable) et un zip à
  télécharger. Retouchées dans un éditeur d'images et redéposées dans la fenêtre, elles deviennent les ancres de
  leurs clips d'après leur nom (`clip03_debut` → première image, `clip03_fin` → dernière image, `clip03_04.500s`
  → image clé à 4,500 s), après un récapitulatif qui dit ce qui sera placé, ce qui remplace une ancre, et ce qui
  est refusé avec la raison (nom non reconnu, clip déjà généré ou figé, première image d'un clip qui continue le
  précédent, plus de 9 images pour le clip).
- **Corrigé : l'extrait de vidéo d'une case d'une autre branche** était découpé avec les durées de clips du plan
  ouvert ; avec deux branches découpées différemment, les extraits montrés étaient faux. Chaque case prend
  maintenant les durées du plan maître de sa branche.

## 0.52.4

- **Édition d'une vidéo** : chaque case de la ligne du plan maître pas encore faite montre l'extrait de la vidéo
  qu'elle édite (seule la première le faisait), lu au survol ; une génération en attente le montre aussi, le
  sablier dans un coin, jusqu'à son aperçu en direct. Les extraits sont découpés quand leur carte devient
  visible.
- **Un clip édité** rappelle la consigne commune en tête (en lecture seule, avec un bouton pour la modifier), et
  ses champs Summary et Shots disent à quoi ils servent dans une édition : ce que ce clip change en plus de la
  consigne commune ; ce que montre la vidéo résultat, plan par plan.

## 0.52.3

- **Corrigé : un clip laissé libre dans une copie était fait avec les anciens sujets.** Le plan maître d'une copie
  part du plan de la sélection, dont les clips générés portent les sujets et fichiers avec lesquels ils ont été
  faits (`defs`) ; les clips laissés libres les gardaient, si bien qu'une image changée dans le plan maître de la
  copie était ignorée. Les clips d'un plan maître ne les portent plus (seul un clip repris les garde, tel qu'il a
  été fait) ; les copies faites avant sont réparées à la lecture. Une nouvelle prise dans la même branche garde
  toujours les sujets de la prise qu'elle refait (les ressources de la branche sont figées).

## 0.52.2

- **La note d'un sujet dans un clip** (à côté de « identique ») : le champ ne perd plus le focus pendant la frappe
  (la liste était redessinée au retour du prompt composé) ; le curseur reste où il était.
- **Les vignettes d'images montrent l'image entière** (elles ne sont plus rognées en carré) : fenêtre d'un sujet,
  choix d'une image, fichiers du projet, images du plan sur l'écran des prises. Les toutes petites (pastilles,
  bibliothèque) restent rognées.
- **Le survol d'une vignette montre l'image en grand**, de nouveau et partout (perdu en 0.46 avec les sujets) :
  fenêtre d'un sujet, bibliothèque, choix d'une image, fichiers du projet, pastilles, complétion ; la grande image
  passe au-dessus des fenêtres.

## 0.52.1

- **L'en-tête de branche ne sautille plus** : tant qu'il reste en haut de la vue, il est dans une couche que le
  navigateur garde en place (comme les noms des clips) ; poussé par la branche suivante, il retourne dans sa
  bande, en bas de celle-ci.
- **« Nouvelle branche » toujours visible**, dans la barre au-dessus du graphe ; une fois une branche créée (ou
  dupliquée), la vue défile jusqu'à elle.
- **Fenêtre d'un sujet** : le menu « + picture… » garde la largeur de sa colonne (il recouvrait l'image d'avant).
- **Redémarrer Encore pendant une génération** : son avancement est retrouvé (étape, %). L'identifiant de client
  donné à ComfyUI est désormais gardé dans `config.json` (ComfyUI ne dit l'avancement qu'au client qui a lancé le
  prompt).

## 0.52

- **Notifications : démarrages et « 📊 État ».** Une notification quand une génération démarre alors que rien ne
  tournait ; la fin d'une génération et le début de la suivante font une seule notification (« ✓ Clip 3 terminé ·
  ▶ Clip 4 démarré »). Une notification qui annonce un démarrage a le bouton « 📊 État » : un appui envoie
  « etat » sur le sujet des commandes (le sujet + `-cmd`), qu'Encore écoute par une connexion sortante (rien
  d'ouvert sur le PC, marche hors de chez soi) ; Encore répond avec la génération en cours (étape, %, temps
  restant) et la file (combien attendent, les trois prochaines).

## 0.51

- **L'en-tête de branche reste visible** : en descendant dans une branche haute, son en-tête reste en haut à gauche
  de la vue tant que la branche y est, poussé vers le haut par l'en-tête de la branche suivante ; il ne sort
  jamais de sa bande.
- **Notifications sur le téléphone** par ntfy (ntfy.sh ou un serveur à soi, avec un jeton s'il est protégé) : une
  par génération terminée (projet, branche, prise, durée), par assemblage terminé et par erreur (priorité haute ;
  les générations annulées avec elle y sont comptées), chacune avec l'état de la file ; jamais d'image. Réglages
  sur l'écran ☰ Projets : activer, serveur, sujet (🎲 tire un nom difficile à deviner), jeton,
  « Envoyer un test », dernière erreur. Un serveur injoignable n'arrête ni ne ralentit jamais une génération.

## 0.50

**Encore sans ComfyUI-H3-ClipPlan.** ComfyUI fait toujours toute l'inférence ; Encore compose, prépare les
fichiers et envoie à ComfyUI des workflows faits de ses nœuds natifs et de ceux de MultiRef et VideoHelperSuite.

- **Le workflow d'un clip** : MiniMax H3 Reference to Video (natif) reçoit le prompt composé par Encore (celui
  de l'onglet « Prompt H3 »), ses images (Load Image) et ses voix (Load Audio) ; le latent à échantillonner est
  préparé par les nœuds de MultiRef : la fin de la prise continuée (Load Latent + contexte AV généré), la
  chanson (contexte de chanson), la fin de la vidéo de départ (contexte de vidéo existante) ; un clip édité
  donne sa tranche de vidéo comme vidéo de référence (VHS Load Video), avec son son. La prise est enregistrée
  par MultiRef (Save Latent, un fichier `.safetensors`), son aperçu par VHS. Les noms des entrées multiples du
  nœud de référence sont lus dans `/object_info` de ComfyUI. Le latent upscale ne change pas.
- **Fichiers préparés par Encore avec ffmpeg** (gardés dans `cache/comfy/` du projet) : les voix coupées aux
  limites de H3 (2 à 15 s chacune, 15 s en tout), la chanson précédée de silence quand elle commence après le
  plan, la fin de la vidéo de départ et la tranche d'un clip édité à la taille de la branche.
- **La fiche d'une prise** est écrite par Encore ; le latent et l'aperçu sont récupérés dans ComfyUI à la fin.
  Côté ComfyUI, tout est sous `input/encore/…` et `output/encore/<projet>/` ; c'est vidé quand plus aucune
  génération n'attend, seulement si le dossier de ComfyUI est connu (ComfyUI ne sait pas supprimer de fichiers
  par son API : avec un ComfyUI sur une autre machine, ils restent, les réglages le disent).
- **Prises faites avant la 0.50** : leur latent `.pt` (écrit par le plugin) est réécrit une fois au format de
  MultiRef à l'ouverture du projet, avec une fenêtre de progression (simple réécriture de fichiers, sans
  torch). Une prise qui ne peut pas être convertie reste visible et assemblable, mais ne peut pas être
  continuée.
- **Assemblage** : par Encore avec ffmpeg uniquement, à partir des aperçus des prises ; une prise sans aperçu
  n'est pas assemblée (il faut la refaire). Le nœud d'assemblage du plugin ne sert plus.
- **Écran d'installation** : ComfyUI-H3-ClipPlan n'est plus dans la liste ; MultiRef et VideoHelperSuite restent
  obligatoires (avec les nœuds désormais utilisés) ; le ffmpeg trouvé par Encore est affiché ; un dossier
  ComfyUI-H3-ClipPlan encore dans `custom_nodes` est signalé (plus utilisé ; à garder si vous vous en servez
  dans ComfyUI).
- **Le format de plan est celui d'Encore** : `docs/PLAN_SPEC.md`, `docs/plan.schema.json`, et le prompt système
  pour faire écrire un plan par un modèle de langage, `docs/LLM_SYSTEM_PROMPT.md` (avec sa règle 12 sur la
  continuité : un mouvement qui quitte quelque chose puis y revient reste dans un même clip). Les exemples du
  robot sont dans `examples/`.
- Tests : le faux ComfyUI a de faux nœuds natifs, MultiRef et VHS (il ne fait plus tourner le plugin).


## 0.49.1

- **↻ nouvelle prise part d'une nouvelle graine** (tirée au hasard, 🎲 pour une autre). « ↺ graine de la prise
  refaite » remet sa graine ; avec le même prompt, Encore prévient toujours que la prise sera identique.

## 0.49

**Portions reprises dans une duplication.** « dupliquer » avec des clips ne reprend plus seulement les clips 1 à k :

- La fenêtre montre la sélection en petites vignettes, scène par scène (✂ entre elles). Un clic reprend un clip
  avec sa scène depuis son début, ou le laisse libre avec la suite de sa scène : les portions gardent toujours
  leur continuité (un clip qui en continue un autre n'est repris qu'avec lui). « Tout reprendre » par défaut.
- La nouvelle bande montre les clips repris et une case vide pour chaque clip laissé libre ; les clips repris
  après elle s'y accrochent. ▶▶ compléter ne fait que les clips laissés libres ; l'assemblage de la ligne passe
  par les clips repris après eux.
- Les clips laissés libres partent du plan de la sélection et restent modifiables dans le plan maître, comme
  les clips après k jusqu'ici : la ligne du plan maître les fige en les générant. Seuls leur durée et leur lien
  (↪/✂) sont verrouillés, dans le plan maître et dans le panneau de lancement, pour que les portions d'après
  restent à leur moment de la chanson ; le serveur refuse une autre durée.
- Un clip repris après un clip laissé libre suit la prise de ce clip faite dans la branche (celle de la
  sélection, sinon celle de sa ligne du plan maître) ; tant qu'elle n'existe pas, ses ↻ et + sont grisés.

## 0.48.2

- **Images à fournir** : une image qu'un plan importé déclare sans fichier s'affiche en cadre pointillé avec son
  label et sa note, au lieu d'une image cassée. Choisir une image du projet ou en importer une de l'ordinateur
  (ou la déposer) : le label reçoit le fichier, garde son nom, sa note et son rôle, et les clips qui l'utilisent
  restent justes. Un clic sur la vignette d'une image la remplace, rôle conservé. La bibliothèque a une section
  « Images à fournir ».
- **Import par glisser-déposer** depuis l'ordinateur : sur la fenêtre Ressources (un fichier audio va dans la
  section où on le dépose, sinon Encore demande voix ou chanson), sur « Fichiers du projet », sur la fenêtre du
  sujet (images, voix) et sur « Images à fournir ». Le choix d'image importe directement, sans passer par
  Ressources.
- **↻ nouvelle prise et + clip suivant sur un clip repris** d'une autre branche : la nouvelle prise est une
  variante de la branche dupliquée ; la branche d'origine ne change pas.
- **Panneau de lancement, « Plan des clips suivants »** : un choix par plan distinct (et non par brindille),
  avec les prises de la brindille en vignettes (la nouvelle prise en pointillé) et une étiquette jaune de ce qui
  change (« clip 3 modifié »). Masqué quand toutes les brindilles gardent le même plan.
- **File d'attente** : un groupe se déplace par sa poignée ≡, une ligne montre où il arrive, la liste défile à
  ses bords ; « Voir les n tâches » s'ouvre de nouveau.
- La minimap dessine le graphe depuis le haut ; l'étiquette du panneau replié des vidéos assemblées ne
  clignote plus.
- Corrigé : déposer un fichier sur Encore ne propose plus de l'ouvrir comme plan (« les modifications non
  enregistrées seront perdues »).

## 0.48.1

- Corrigé : après « Enregistrer le plan », le plan affiché sur l'écran de plan disait version 3, et ses
  contrôles affichaient « 'version' must be 7 » (le plan enregistré sur le disque était correct).

## 0.48

**Le plan maître comme patron de départ, la ligne du plan maître.** Une branche a un plan maître et une ligne du
plan maître ; les brindilles sont libres d'évoluer.

- **Ligne du plan maître** : les prises faites à partir du plan maître lui-même, une par clip, en ligne en haut
  de la bande (étiquette « plan maître »), suivies de cases vides pour les clips pas encore générés. La première
  case vide (▶) ouvre le panneau de lancement de ce clip (en lecture seule ; graine, LoRA, upscale se règlent) ;
  une case se génère une seule fois, dans l'ordre. Un changement passe par
  « ↻ nouvelle prise… », qui fait une variante. Après une prise de la ligne vient le plan maître lui-même.
- **▶▶ compléter** (en-tête de branche) remplit la ligne du plan maître. **▶▶ compléter la sélection** (barre
  de sélection) génère la suite du plan de la brindille sélectionnée.
- **Le plan maître est figé dès que la branche a une prise** (ou une génération en attente) : ses clips et ses
  sujets (avec les fichiers qu'ils utilisent) sont en lecture seule — 🔒 sur les clips et dans la bibliothèque ;
  la fenêtre d'un sujet figé n'a pas « Enregistrer ». On peut ajouter des clips à la fin (libres tant que la
  ligne ne les a pas générés) et de nouveaux sujets. Le serveur refuse tout autre changement.
- **dupliquer** dans l'en-tête de branche : sans les clips (le plan maître de la copie redevient libre) ou avec
  les clips 1 à k de la sélection. **+ nouvelle branche** garde « Vide » et « À partir d'un fichier de plan… ».
- **« Utiliser ce plan… » devient « Nouvelle branche avec ce plan… »** : un plan maître n'est jamais remplacé
  quand sa branche a des prises.
- Écran des prises : les arbres sont alignés en haut (le premier enfant d'une prise est sur sa ligne), la ligne
  du plan maître est donc droite.
- Écran de plan : l'onglet « Prompt H3 » d'un clip généré ou figé se lit.
- Projets d'avant : leurs branches avec des prises ont leur plan maître figé tel qu'il est ; leur ligne du plan
  maître est vide (ses cases peuvent être générées).
- Tests : nouveaux `d1_api_test`, `d2_ui_test` ; `a2_ui_test` et `a3_api_test` suivent les changements.

## 0.47

L'écran des prises et l'écran de plan, remis en ordre.

- **Branche repliée** : plus de ▶▶ dessus ; replier la branche de la sélection fait passer la sélection à
  la première brindille (ligne du haut de l'arbre) de la première branche dépliée.
- **◎ Génération en cours** (barre du haut de l'écran des prises) : amène la prise en cours de génération
  au milieu de la vue, en dépliant sa branche.
- **Le nom d'une branche est un champ** : taper le nouveau nom, Entrée ou un clic ailleurs l'enregistre,
  Échap remet l'ancien. Plus de bouton « renommer ».
- **Vue d'ensemble** : le graphe seul la remplit, centré, comme dans ComfyUI ; le cadre de la vue est coupé
  à ses bords quand la vue dépasse le graphe. La sélection est dessinée en bleu, liens compris, sur toute
  la brindille.
- **Le défilement vers le bas s'arrête** quand la prise la plus basse arrive en haut de la vue.
- **Les vidéos assemblées s'ouvrent au double-clic**, comme les prises. **Toute vidéo ouverte en grand
  tourne en boucle.**
- **Mode colonnes retiré** : les prises sont toujours affichées en arbre.
- **Barre du haut de l'écran des prises** : le libellé « 1 en cours · n en attente » et le bouton Arrêter
  disparaissent (l'indicateur de la file dit tout). **Tout annuler** dans le gestionnaire de la file
  (toutes les tâches de tous les projets, après confirmation).
- **Assemblage avec le volet des vidéos replié** : un message dit qu'il est ajouté à la file, et l'onglet
  replié montre les assemblages en attente ou en cours.
- **Indicateur de la file** : largeur fixe ; un texte trop long finit par « … », le texte entier est dans
  l'infobulle.
- **Barre de progression d'une génération** : en bas de sa vignette, plus sous « nouvelle prise » et
  « annuler ».
- **Écran de plan** : une ligne à lui sous celle du projet : « ← Prises », le titre (● tant que des
  modifications ne sont pas enregistrées), ⚙ Réglages du plan, Importer / Utiliser ce plan, puis
  ↶ Annuler, ↷ Rétablir et Enregistrer le plan, avec leur nom. Les boutons du projet restent sur la ligne
  du dessus. Le titre ne montre plus la chaîne des identifiants de prises (elle apparaissait deux fois).
- Tests : nouveau `c1_ui_test` ; `v29_test` suit les nouvelles règles de repliement.

## 0.46

**Sujets, fichiers et ancres** (chantier B). L'écran de plan ne demande plus d'écrire dans la forme propre à
MiniMax : Encore la compose. **Les plans des versions précédentes sont refusés** (plans version 7 seulement) ;
nécessite ComfyUI-H3-ClipPlan **4.0**.

- **Les sujets** (personnage, lieu, objet, tenue, style, action, pose) sont gérés dans le plan, avec une
  description, autant d'images que nécessaire (chacune avec ce qu'elle apporte) et, en mode libre, une voix.
  On les nomme `@nom` dans des champs simples : Résumé, Plans, Son, Musique. **Les fichiers** sont ceux du
  projet : le plan les nomme par une étiquette faite automatiquement. Les branches n'ont plus de références
  à elles : leurs plans maîtres portent les sujets et leurs images.
- **Ancres** d'un clip : première image, images clés à une seconde donnée, dernière image.
- **Sujets du clip** : la fidélité de chacun (images, voix) et une note pour ce clip seulement. Un compteur
  par rapport aux limites de H3 (9 images, 3 voix, 12 fichiers).
- **Onglet « Prompt H3 »** : le prompt que reçoit MiniMax H3, composé par Encore (numéros des sujets, images
  et voix, définitions, rétention, préfixe de tâche, phrase d'ouverture d'une continuation ou d'une nouvelle
  scène), avec des pastilles qui donnent chaque numéro. Il peut être **écrit à la main** (`@nom` reçoit
  toujours son numéro) ; « Revenir au prompt composé » l'annule.
- **Locuteurs des répliques trouvés tout seuls** : le sujet nommé dans la phrase d'une réplique, ou celui du
  dialogue dont le texte correspond ; numérotés S1, S2… dans l'ordre où ils parlent. `@nom (S)` seulement
  pour choisir un autre locuteur.
- **« / » pour la caméra** : le vocabulaire de MiniMax pour les mouvements (avec amplitude et vitesse), les
  coupes et les cadrages, écrit en anglais à l'endroit du curseur.
- **Un clip généré garde ses sujets et fichiers** tels qu'ils étaient à sa génération, même si le plan les
  change ensuite (fenêtres ≡, plan de la sélection, branches qui reprennent des clips).
- **Consigne commune d'une édition** : les sujets nommés avec `@` ; elle ouvre le résumé des clips édités.
- **Ressources** : chaque fichier dit s'il est utilisé, utilisé seulement par des prises, ou inutilisé ;
  **Supprimer les inutilisés** les supprime d'un coup.
- **Supprimer un projet** (🗑 sur sa carte, ☰ Projets) : définitivement, après une confirmation qui compte
  ses prises, ses vidéos assemblées et sa taille ; ses copies dans ComfyUI partent aussi. Refusé tant
  qu'une de ses générations ou assemblages attend ou tourne.
- **▶▶ compléter** n'est plus grisé pendant une génération.
- Corrigé : un clip ajouté après le segment d'une vidéo éditée gardait `<Video 1>` dans ses textes.
- Développement : `plan_core.compose_clip` (identique dans le plugin), `snapshot_defs`, `preview`
  (`POST /plan/compose`), `resources.usages` et `delete_unused`, `projects.delete_project` ; nouveaux tests
  `b1_api_test`, `b2_ui_test` ; `sha_test` et `roundtrip_test` retirés.

## 0.45.1

- README : nouvelles captures (écran des prises, panneau de lancement, plan de la sélection, fenêtre de plan,
  file) ; le script des captures remarche (la chanson est celle du projet depuis la 0.43). Aucun changement de
  l'application.

## 0.45

- **« Utiliser ce plan… »** sur le plan d'une sélection : son plan (les clips générés tels qu'ils ont servi, puis la
  suite) devient **le plan maître de sa branche** (l'ancien part à la corbeille, d'où il revient d'un clic) ou le plan
  maître d'**une nouvelle branche** avec les réglages de cette branche (aucun clip repris, tout à générer ; la branche
  courante ne change pas). Pour essayer dans d'autres branches des prompts qui marchent.
- **Une génération encore en file ou en cours se choisit** d'un clic, comme une prise : la sélection passe par la
  prise qu'elle fera ; « Plan de la sélection… », « Utiliser ce plan… » et « ▶ assembler » (planifié après elle)
  marchent sans attendre. Une fois faite, la prise reste choisie.
- Développement : `projects.use_twig_plan`, `trash.replace_master` ; la brindille d'une sélection peut passer par
  une prise pas encore faite (`plans.PENDING`). Tests dans `a3_api_test`, `a3_ui_test`.

## 0.44.1

- Corrigé : les **Réglages du projet** (modèle de diffusion, échantillonnage, pile de LoRA, aperçus…) ne
  s'enregistraient plus depuis la 0.42 (« internal error … save_settings »), et « Reprendre les réglages par
  défaut » échouait de la même façon. Un test change maintenant le modèle d'un projet et vérifie que la génération
  suivante l'utilise.

## 0.44

**Supprimer et la corbeille** (chantier A, lot 3).

- **🗑 sur une prise** (au survol) : la supprime avec toutes les prises faites après elle, dans toutes les
  branches. La confirmation les liste par clip, et dit ce que garde une branche qui reprenait la prise (« « Branche
  3 » ne gardera que les clips 1 à 2 »). Refusé tant qu'une génération en file ou en cours a besoin de l'une d'elles.
- **Supprimer une branche** ne supprime plus les prises qu'une autre branche reprend : elles restent, montrées dans
  cette branche.
- **Corbeille** (bouton « Corbeille… » du projet) : rien n'est effacé quand on supprime. Une prise avec sa suite, ou
  une branche avec ses prises, son plan maître et ses vidéos assemblées, y attend : **Restaurer** la remet en entier
  (et les clips que d'autres branches reprenaient) ; **Effacer** ou **Vider la corbeille** supprime les fichiers
  pour de bon.
- **Ctrl+Z / Ctrl+Y** seulement là où l'on modifie le plan (écran de plan, panneau de lancement) : plus de
  modification du plan par mégarde depuis l'écran des prises.
- **« + clip suivant »** sans clip prévu (ni dans la sélection ni dans le plan maître) : une copie du clip précédent
  (prompt, durée, références, répliques), qui le continue (↪).
- **Le panneau de lancement se pose par-dessus l'écran** : les prises et les vidéos assemblées ne bougent plus ; la
  prise de départ est amenée à côté de lui, et la vue revient à sa fermeture.
- Corrigé : scrollée tout en bas (dernière branche en haut de la vue), le cadre de la vue d'ensemble en sortait.
- Développement : nouveaux `encore/trash.py` et `ui/plan_trash.js` ; nouveaux tests `a3_api_test`, `a3_ui_test`.

## 0.43

**Branches** (chantier A, lot 2). Les projets des versions précédentes ne sont pas convertis.

- **Le projet porte ce qu'est la vidéo ; les branches portent les variations.** Le mode (clip musical ou libre),
  la vidéo (aucune, continuer, éditer) et son fichier, la chanson et le contexte se règlent dans **Réglages du
  projet**, les mêmes pour toutes les branches, et se figent avec la première prise du projet. Une branche garde sa
  taille d'image, le segment de la vidéo (dans son plan maître), ses fichiers de références, ses LoRA et son upscale.
- **Fenêtre « Nouvelle branche »** : vide, **à partir d'un fichier de plan**, ou **dupliquer une branche** — sans
  clips, ou **en reprenant les clips 1 à k de la sélection** (par référence, rien n'est copié : ils apparaissent
  estompés, « ⇡ Branche 1 », et on génère à partir du clip k+1). La fenêtre dit quelles références restent figées
  (utilisées par un clip repris).
- **Fenêtre « Réglages de la branche »** (un bouton « réglages… » au lieu de références…, LoRA…, upscale…) : ce que
  les prises figent est grisé dès l'ouverture, avec une infobulle qui dit pourquoi et comment faire (dupliquer la
  branche) ; plus de refus après coup. Pareil dans les réglages du plan (segment) et du projet.
- **Les nouvelles scènes (✂) suivent de nouveau la sélection**, comme avant la refonte : une prise ✂ se rattache à
  la prise sélectionnée avant elle si elle y commence au même moment de la chanson (en mode libre : toujours). Plan
  de la sélection, ▶▶ et assemblages suivent.
- **« + clip suivant » après toute prise sans suite**, même au-delà de la fin du plan : le panneau est pré-rempli
  avec le clip suivant du plan de la sélection, sinon du plan maître, sinon un nouveau clip qui reprend le précédent.
- **↻ nouvelle prise…** aussi sur une génération encore en file ou en cours.
- **Importer un plan…** seulement sur l'écran du plan maître d'une branche, grisé dès qu'elle a des prises (créer une
  branche à partir du fichier). Tant que le projet n'a aucune prise, un plan importé ou enregistré fixe son mode, sa
  vidéo et son contexte.
- Corrigé : le panneau de lancement montrait les images de la branche sélectionnée au lieu des siennes.
- Développement : nouveau `ui/plan_branch.js` ; `plans.cut_fits`, `plans.fits_map`, `projects.new_branch`,
  `projects.set_essence` ; nouveaux tests `a2_api_test`, `a2_ui_test`, `unit/cuts_test.py`.

## 0.42

**Chaque brindille a son propre plan** (chantier A, lot 1). Les projets des versions précédentes ne sont pas
convertis : partir de nouveaux projets.

- **Une prise ne se périme plus.** Chaque branche a un **plan maître** ; chaque prise enregistre le plan de ce qui
  la suit. Le plan d'une brindille (une prise et celles qu'elle continue), c'est la partie figée de chacune de ses
  prises, puis le plan qui suit sa dernière prise. Modifier le plan maître ou le plan d'une brindille ne change
  rien pour les autres. Les prises invalidées (rayures jaunes), ⟲ refaire et l'assemblage de prises invalidées
  disparaissent.
- **L'écran des prises devient l'écran principal.** L'onglet Plan est remplacé par un écran de plan ouvert depuis
  lui : **plan maître…** (en-tête de branche) ou **Plan de la sélection…** (nouvelle barre de sélection au-dessus
  du graphe), retour par **← Prises**. Dans le plan d'une sélection, les clips déjà générés portent 🔒 et sont en
  lecture seule ; on peut ajouter ou modifier des clips après eux.
- **Panneau de lancement** : **↻ nouvelle prise…** et **+ clip suivant…** ouvrent un panneau par-dessus les
  prises : de quelle brindille partir (quand plusieurs passent par la prise ; le survol la surligne), graine (une
  nouvelle prise garde la graine de la prise qu'elle refait, 🎲 pour une graine au hasard, avertissement si la
  prise serait identique ; le clip suivant reçoit une graine au hasard), LoRA et upscale de la prise, et le clip
  dans l'éditeur de plan. Il remplace la fenêtre « prise réglée » (▾).
- **La sélection est une brindille** : cliquer une prise la sélectionne avec celles qu'elle continue. ▶▶ complète
  la brindille sélectionnée jusqu'à la fin de son plan ; ▶ assembler 1–k assemble la brindille de la prise.
- **Figé dès qu'une branche a une prise** : sa taille, sa chanson, les fichiers de ses références déjà utilisées,
  et les réglages du plan dont dépendent les prises (mode, vidéo de départ ou éditée, contexte). La vidéo de
  départ ne se change que tant qu'aucune branche n'a de prise. Les options d'assemblage restent libres.
- **Importer un plan…** va dans une branche : il remplace le plan maître d'une branche sans prise, sinon il crée
  une nouvelle branche. Les graines du fichier sont ignorées. Un nouveau projet part avec « Branche 1 » ; une
  nouvelle branche copie le plan maître de la dernière.
- **Retirés** : les points de sauvegarde (et la limite de points automatiques de la page d'accueil), les LoRA par
  clip (⚙ d'une colonne de clip). Supprimer une branche supprime définitivement ses prises, ses plans et ses vidéos.
- Développement : nouveaux `encore/plans.py` et `ui/plan_launch.js` ; `encore/checkpoints.py` supprimé ;
  nouveaux tests `a1_api_test`, `a1_ui_test` ; `v24_test` et `v24_ui_test` supprimés. Plugin inchangé (3.11).

## 0.41

Aucun changement de comportement : réorganisation du code pour la maintenance.

- `encore/engine.py` (2 400 lignes) perd ses parties sans état, déplacées dans leurs propres fichiers :
  `encore/workflows.py` (workflows ComfyUI, upscale latent, nœuds manquants), `encore/exports.py` (vidéos
  assemblées : noms, fiches d'information, liste) et `encore/diagnostic.py` (diagnostic des aperçus). Le code
  déplacé est inchangé.
- Nouveau [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) : quel fichier fait quoi, les sections du moteur et son
  état partagé, où intervenir pour une évolution, et quels tests lancer pour chaque fichier.
- Les images des tests (`tests/fixtures/*.png`) sont de retour dans l'archive livrée : elles manquaient dans
  celle de la 0.40.

## 0.40

- **Retour arrière sur l'édition de vidéo : elle refonctionne comme en 0.38** (plugin 3.11). La correction de
  netteté de la 0.39 cassait la cohérence entre clips (par exemple la robe rouge qui disparaissait au clip 2) :
  la vidéo de référence redevient la vidéo d'origine sur toute la durée, Encore n'envoie plus l'aperçu des
  prises à ComfyUI. Les prises faites en 0.39 pour des clips d'édition qui en continuent un autre sont
  périmées. Pour le rendu final d'une édition, éviter l'upscale latent.
- **Nouveau : la vidéo finale est assemblée par Encore avec ffmpeg**, à partir des aperçus des prises, sans
  passer par la file de ComfyUI ni redécoder les latents. Elle peut se faire pendant qu'une génération tourne.
  Même résultat que l'assemblage du plugin : recouvrements retirés (ou fondus), vidéo de départ, chanson, son
  de chaque prise en mode libre, son d'origine sur la partie éditée. La file affiche « assemblage (ffmpeg)… N % ».
  Si une prise n'a pas d'aperçu ou si ffmpeg est introuvable, le plugin assemble comme avant ; on peut aussi le
  forcer avec `"assembly_engine": "plugin"` dans config.json. Le fichier d'infos de la vidéo dit qui l'a faite.
  Les aperçus sont réencodés au crf réglé.
- Gardé de la 0.39 : dans l'onglet Prises, la dernière branche remonte jusqu'en haut de la vue.

## 0.39

- **Corrigé : les vidéos éditées perdaient en netteté clip après clip** (surtout avec un upscale latent). Un clip
  d'édition qui continue le précédent reçoit maintenant, au début de sa vidéo de référence, les images de la
  prise qu'il continue au lieu de la vidéo d'origine : H3 n'est plus tiraillé entre les deux (plugin 3.10).
  Encore envoie l'aperçu de la prise à ComfyUI avec son latent quand il le faut. Les prises des clips d'édition
  qui en continuent un autre, faites avant, sont périmées : il faut les régénérer.
- Onglet Prises : en bas du défilement, la dernière branche remonte maintenant jusqu'en haut de la vue (elle
  restait collée au bas de l'écran).

## 0.38

- **Nouveau, vidéo éditée : la consigne commune.** L'édition commune aux clips s'écrit une fois, dans
  « ✎ Consigne commune », la première entrée de la liste des clips (dans son propre éditeur, avec les
  références à droite : en glisser une ou taper `@`), et se met dans les prompts sous la forme `{edit}`
  (« Découper sur les plans » le fait ; plus de TODO). Une image qu'elle cite est ajoutée à chaque clip qui
  l'utilise. L'entrée dit quels clips l'utilisent, lesquels ont leur propre texte, et montre ce que H3
  reçoit ; les réglages l'affichent sur une ligne. Demande le plugin 3.9.
- **Nouveau, vidéo éditée : continuer après le segment.** Les clips qui finissent après la fin du segment
  continuent la vidéo au lieu d'être une erreur : la frise montre la fin du segment, les clips édités ont
  🎞, les réglages disent quels clips éditent et lesquels continuent. Un clip ajouté après le segment reçoit
  un prompt neuf (pas de `<Video 1>`, qui y est une erreur). « Découper sur les plans » garde ces clips.
  Avec le son d'origine, la vidéo finale le garde sur la partie éditée seulement.
- L'onglet « Aperçu envoyé à H3 » montre `{edit}` remplacé.
- Les plans sont enregistrés en version 6 (envoyés en version 6 quand ils éditent une vidéo, en version 4
  sinon).

## 0.37

- **Nouveau : éditer une vidéo existante** (mode libre ; demande le plugin 3.8). Dans ⚙ Réglages du plan, la
  section « Vidéo » propose « Pas de vidéo / Continuer une vidéo / Éditer une vidéo ». En édition, la frise du
  plan est le segment choisi et chaque clip édite son propre morceau, donné à H3 comme `<Video 1>` avec son
  son ; les voix du clip sont numérotées après. La vidéo finale garde le son d'origine du segment (par défaut)
  ou le son fait par H3.
- **✂ Découper sur les plans** : les changements de plan du segment sont trouvés (ffmpeg) et les clips créés
  à partir d'eux : une nouvelle scène à chaque changement de plan, les plans longs coupés en parts égales qui
  s'enchaînent, clips d'au plus 10,1 s par défaut. Chaque clip reçoit un prompt qui garde le cadrage, les
  mouvements et le rythme de `<Video 1>` ; il ne reste qu'à écrire l'édition (TODO).
- Les branches sont averties quand elles n'ont pas les proportions de la vidéo, et les reçoivent à la demande.
- Onglet Prises : la carte vide d'un clip montre la partie de la vidéo qu'il édite (survol : elle se lit).
- Les plans sont enregistrés en version 5 ; ceux sans vidéo éditée sont envoyés à ComfyUI en version 4, pour
  que le plugin 3.7 les lise encore.

## 0.36

- **Corrigé** : la carte de la vidéo de départ de l'onglet Prises mettait du temps à s'afficher (elle chargeait
  tout le fichier vidéo), était rechargée à chaque redessin de l'onglet (une nouvelle prise les
  réinitialisait toutes) et pouvait continuer à jouer sans la souris dessus. Elle joue maintenant une petite
  copie du segment seul (270 pixels de haut, son conservé), faite une fois par ffmpeg en arrière-plan (la carte
  affiche « préparation… » en attendant) et refaite quand la vidéo ou le segment change ; ça marche aussi pour
  les vidéos que le navigateur ne sait pas lire. Le même lecteur est gardé quand l'onglet est redessiné, et il
  est arrêté comme les vignettes des prises quand il joue sans la souris dessus. Sans ffmpeg, la carte joue le
  fichier lui-même à partir du début du segment. Les cartes des vidéos assemblées du graphe gardent aussi leur
  lecteur. Supprimer la vidéo supprime ses copies.

## 0.35

- **Corrigé** : dans l'onglet Prises, avec plus de vidéos assemblées que la colonne de droite ne pouvait en
  contenir, leurs vignettes étaient écrasées en fines bandes et la colonne ne défilait pas. Elles gardent
  maintenant leur taille et la liste défile (ascenseur et molette).

## 0.34

- **Corrigé** : un gros fichier (une vidéo, typiquement) était refusé par ComfyUI (« 413 … Maximum request
  body size 104857600 exceeded ») : sa route d'envoi accepte 100 Mo au plus par défaut. Quand le dossier de
  ComfyUI est connu, Encore copie maintenant les fichiers directement dans le dossier `input` de ComfyUI (et
  les prises dans `output`), sans limite de taille, la progression toujours affichée dans la file. Sinon la
  route d'envoi reste, et un refus dit maintenant quoi faire : indiquer le dossier de ComfyUI, ou lancer
  ComfyUI avec `--max-upload-size 4096`.
- **Nouveau** : une vidéo que le navigateur ne sait pas lire (AVI, ProRes, HEVC… ; le lecteur restait gris)
  reçoit une copie légère lisible (H.264, 540 pixels de haut au plus, son conservé), fabriquée par ffmpeg avec
  sa progression sous le lecteur (annulable). Les lecteurs des réglages du plan et des ressources l'utilisent ;
  ComfyUI reçoit toujours l'original. ffmpeg est celui d'imageio-ffmpeg dans le Python de ComfyUI (celui du
  plugin), sinon celui du PATH. Supprimer la vidéo supprime sa copie.

## 0.33

- **Corrigé** : avec l'upscale activé, le clip 1 qui continue la vidéo de départ perdait la vidéo en deuxième
  passe : les dernières images de la vidéo n'y étaient pas remises (ni protégées), la deuxième passe les
  redessinait à partir de la première passe floue et le personnage pouvait devenir un personnage approchant mais
  différent. Elles sont maintenant remises en deuxième passe, comme pour les clips qui en continuent un autre.

## 0.32

- **Corrigé** : le bouton 🗑 d'une ressource était caché quand le nom du fichier était long (il était coupé avec le
  nom). Il reste maintenant visible : dans le coin de la vignette, ou en bout de ligne.

## 0.31

- **Vidéo de départ, tout dans les réglages du plan** : la vidéo se choisit (ou s'importe) dans ⚙ Réglages du
  plan > Vidéo de départ, une pour le projet, utilisée par toutes les branches. Ce n'est plus une référence des
  branches ni de la liste des références du plan. La changer demande confirmation si des prises du clip 1
  l'utilisent.
- **Colonne Vidéo de départ** dans l'onglet Prises, avant le clip 1, quand le segment ouvre la vidéo finale : le
  segment dans chaque branche, relié aux prises du clip 1 qui le continuent (survol : il se lit ; clic : ses
  réglages).
- **Gros fichiers** : un import affiche une fenêtre de progression (fichier, %, Mo, annuler) et s'écrit au fil de
  l'eau, sans être gardé en mémoire ; les fichiers partent vers ComfyUI par morceaux, la file affiche l'avancement.
- **Supprimer des ressources** (🗑 dans Ressources) : refusé tant qu'une branche ou la vidéo de départ utilise le
  fichier, après un avertissement si seuls des points de sauvegarde ou des prises en ont besoin. La copie dans le
  dossier input de ComfyUI part aussi. Taille totale affichée.
- Les points de sauvegarde gardent aussi la vidéo de départ.
- **Corrigé** : « null » écrit dans les réglages du plan (mode libre, vidéo de départ).

## 0.30

- **Partir d'une vidéo existante** : dans ⚙ Réglages du plan, « Vidéo de départ » : le clip 1 continue un
  segment d'un fichier vidéo (même plan) ou coupe après lui. La vidéo s'importe dans Ressources (nouvelle
  section « Vidéos ») et se choisit par branche dans « références… ». Le segment se choisit dans un lecteur
  (« ⇤ ici » / « ici ⇥ », « ▶ lire le segment ») et s'aimante sur la grille des images. Option : le segment
  ouvre la vidéo finale, ou ne sert que de tremplin. Clip musical : la chanson commence avec la vidéo (par
  défaut) ou après elle (la vidéo garde son propre son). Le segment apparaît sur la frise de l'onglet Plan et
  dans l'en-tête de la branche.
- Changer le fichier vidéo de la branche ou le segment invalide les prises du clip 1 et celles qui les
  continuent.
- **Demande ComfyUI-H3-ClipPlan 3.7** : les plans passent en version 4 (l'écran d'installation demande la mise
  à jour).

## 0.29

- **Branches repliées** : elles ont toutes la même largeur, les boutons ▶▶ alignés à droite ; plus de
  libellé « · sélection ».
- **Une branche repliée n'a jamais la sélection** : replier la branche de la sélection la fait passer à
  une branche dépliée (celle de la dernière prise valide du clip 1), et une prise finie dans une branche
  repliée n'est pas choisie d'office.
- **Au moins une branche reste dépliée** : la flèche de repli de la dernière est grisée.
- **Pour le dépôt GitHub** : un README avec le logo, des captures d'écran et un démarrage rapide, la licence
  GPL-3.0, et `tests/screenshots/` qui fait les captures.

## 0.28

- **Upscale d'une prise, plus simple** : la fenêtre « prise réglée » (▾) n'a plus le choix « selon la
  branche / avec / sans ». Elle montre les réglages d'upscale de la branche sur une ligne repliée
  (« comme la branche « X » ») ; **modifier…** déplie le formulaire complet pour les changer, ou couper
  l'upscale, pour cette prise seulement ; **réinitialiser aux paramètres de la branche** y revient.
- **Retiré : l'upscale par clip** (⚙ de la colonne) : il ne reste que les LoRA du clip. Le choix « avec /
  sans » et les réglages propres donnés à un clip en 0.27 sont ignorés.
- **Fenêtre de plan ≡ : bloc Génération** : modèles, LoRA, réglages d'upscale et leur origine, graine,
  taille, taille des images de référence et chanson — ceux d'une prise ou d'une génération en cours, ou
  ceux qui seraient utilisés en lançant maintenant (emplacement vide, en-tête de colonne).
- **Corrigé** : « nullnullnull » écrit dans la fenêtre « prise réglée » (et dans quelques autres fenêtres).

## 0.27

- **≡ (plan) aussi sur les cases « générer » et « à la suite »** (le plan actuel du clip, pour relire le
  prompt avant de lancer) **et sur une génération en file ou en cours** (le plan avec lequel elle a été
  lancée, comparé au plan actuel).
- **Réglages d'upscale d'un clip et d'une prise** : les réglages du clip (⚙ de la colonne) peuvent avoir
  leurs propres réglages d'upscale (modèle, taille de départ, passes…), utilisés pour ce clip dans toutes
  les branches ; le dialogue « prise réglée » (▾) peut donner des réglages pour une seule prise, gardés par
  la prise (« ⟲ refaire » et ▾ repartent d'eux). La fenêtre de plan d'une prise dit avec quels réglages
  elle a été faite.
- **▶▶ « compléter »** : un libellé fixe (il ne déborde plus de l'en-tête de branche) ; ce qu'il fera est
  dans son infobulle.
- **Contrôle de version** : quand la page et le serveur qui tourne n'ont pas la même version (Encore mis à
  jour pendant qu'il tournait), un bandeau demande de relancer Encore.
- Derniers textes français traduits (point de sauvegarde avant un import, erreurs de niveaux de bruit de
  l'upscale, champ de graine).

## 0.26

- **Sources dans le dépôt** : les sources de l'interface sont dans `ui/` (`python ui/build.py` produit
  `web/index.html`), les tests dans `tests/` (`python tests/run_tests.py`, voir `tests/README.md`), avec un
  faux ComfyUI qui exécute le vrai code du plugin.
- **Nouveau test** : la validité des prises, calculée à la fois par le serveur et par la page, doit donner le
  même résultat (et les mêmes empreintes) sur une série de cas.
- **Retiré** : le code de l'appli que servait le plugin jusqu'à sa version 3.6 (elle n'existe plus), et celui
  du mode encore plus ancien « ouvrir le dossier du projet » de l'onglet Prises. Rien ne change à l'usage.
- **Correction** : modifier la « detailed_description » d'un clip de suite dont la phrase d'ouverture était
  écrite sans la phrase sur le son (mode libre, plans plus anciens ou écrits par un LLM) réécrivait cette
  phrase, ce qui invalidait les prises du clip. Une modification ordinaire garde désormais la phrase telle
  quelle ; seul « mettre la bonne phrase » la remplace.

## 0.25

- **Sécurité** : Encore refuse les requêtes venant d'autres pages web (un autre site, ou un site dont le nom
  désigne votre PC) ; `--host 0.0.0.0` pour l'ouvrir depuis un autre appareil du réseau.
- **ComfyUI redémarré ou injoignable** : les jobs qu'il a perdus reviennent dans la file d'Encore et sont
  renvoyés (deux fois au plus) ; images, voix et prises sont renvoyées aussi, de même après un changement
  d'adresse de ComfyUI. Avec l'interface en anglais, un ComfyUI injoignable à l'envoi faisait échouer le
  job : il attend désormais.
- **Onglet Prises** : sur une prise invalidée, « ⚠ ▶ assembler » passe en bas à gauche de l'image (il
  cachait « ⟲ refaire ») ; ▶▶ affiche bien « generating… » en anglais ; l'onglet fonctionne quand
  Encore est ouvert par son adresse réseau.
- **Assembler des prises invalidées** fonctionne après le renommage d'une référence.
- Derniers textes français traduits (décimales des fiches, messages Hugging Face, scripts d'installation).
  Dans `.infos.json`, `branche` devient `branch` (les anciennes fiches restent lues) et `video.clips` est
  un nombre.

## 0.24

- **Plan d'un clip** (≡ dans l'en-tête de colonne) et **plan d'une prise** (≡ sur une prise) : le plan avec
  lequel la prise a été faite, comparé au plan actuel (champs, prompt mot à mot, images de référence, passage
  de la chanson). Les prises enregistrent désormais leur plan ; pour les anciennes, Encore le cherche dans
  les plans qu'il conserve.
- **Replier une branche** (▾ / ▸) : un bandeau fin avec nom, nombre de prises et ▶▶ ; mémorisé par projet.
- **Assembler des prises invalidées** : « ⚠ ▶ assembler 1–k » assemble les prises réellement faites, après
  confirmation ; refusé si les tailles d'image diffèrent ; la fiche infos les liste.

## 0.23

- **ComfyUI partagé avec d'autres travaux** : Encore affiche les travaux qui passent avant les siens dans
  ComfyUI et donne ses estimations comme des minimums ; « pause immédiate » et « annuler » n'interrompent
  que le travail d'Encore.

## 0.22

- **Thème clair** (☀/☾ dans la barre du haut, ou Réglages par défaut › Thème).

## 0.21

- **Langues** : anglais par défaut, français ; un fichier par langue dans `encore/locales` (ajoutez la
  vôtre). La langue se choisit dans les Réglages par défaut.

## 0.20

- **Refonte de l'onglet Plan** : sujets (@noms avec autocomplétion, glisser-déposer), lignes de
  retention, résumé, un bloc par plan avec sa phrase d'ouverture automatique, « ↺ depuis le clip
  précédent » ; un nouveau clip reprend sujets, retention, style, ambiance sonore et références ;
  vignettes des références, voix et passage de la chanson du clip à l'écoute ; réglages du plan dans
  « ⚙ Réglages du plan ».
- **Onglet Prises** : le dialogue ▾ d'une prise part de son LoRA et de son upscale ; chaque liste de 8 choix
  ou plus a un champ de filtre.

## 0.19

- ▶▶ peut assembler la branche à la fin ; « ▶ assembler 1–k » sur une prise en file planifie l'assemblage.
- **Lots** : ce qu'un ▶▶ lance se déplace, se suspend et s'annule d'un bloc ; un échec n'arrête que ce qui en
  dépend.

## 0.18

- Case « + clip k à la suite » après chaque prise, ↻ (une autre prise depuis la même prise précédente), ▶▶
  (combler tous les trous d'une branche), dialogue « prise réglée » (LoRA, upscale, graine), ⟲ refaire avec
  la même graine.

## 0.17

- **Renommé Encore**, avec son icône. Écran d'accueil au premier lancement : dossier et Python de ComfyUI,
  paquets de nœuds obligatoires installés par `git clone` (optionnels à la demande), modèles par défaut
  téléchargés (espace disque vérifié), indicateur de connexion à ComfyUI. Scripts d'installation Linux
  (0.17.x).

## 0.6 à 0.16 (H3 Studio)

- Serveur local et interface navigateur qui pilotent ComfyUI par son API ; projets dans leur propre dossier
  (plan et ressources copiés dedans) ; points de sauvegarde de l'état complet du projet ; prises conservées
  et invalidées (jamais supprimées) quand ce qui les a produites change.
- Branches de prises, chacune avec ses références, sa taille d'image et sa chanson ; piles de LoRA (projet,
  branche, clip, prise) ; upscale latent ; aperçu en direct pendant la génération (celui de ComfyUI ou de
  KJNodes) ; file avec estimations, pause et réordonnancement ; vidéos assemblées avec leur fiche infos.
