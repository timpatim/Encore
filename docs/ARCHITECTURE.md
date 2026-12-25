# Architecture d'Encore

Ce document dit quel fichier fait quoi, où intervenir pour une évolution, et quels tests lancer quand on
touche un fichier. Il est à tenir à jour quand un fichier change de rôle.

Encore est un serveur Python (bibliothèque standard seulement) et une page web d'un seul fichier. C'est un
front-end de composition : **toute l'inférence est faite par ComfyUI**. Encore compose le prompt, prépare les
fichiers (ffmpeg) et envoie à ComfyUI des workflows faits de ses nœuds natifs et de ceux de
ComfyUI-H3-Motion-Context-MultiRef et VideoHelperSuite. Depuis la 0.50, il n'utilise plus le plugin
ComfyUI-H3-ClipPlan ; le format de plan est le sien (`docs/PLAN_SPEC.md`, `docs/plan.schema.json`,
`docs/LLM_SYSTEM_PROMPT.md`).

## Vue d'ensemble

```
navigateur (web/index.html, construit depuis ui/)
    │  API JSON sur 127.0.0.1
    ▼
encore/server.py ── projects, plans, takes, resources, previews…   (fichiers du projet sur disque)
    │
    ▼
encore/engine.py ── workflows, exports, diagnostic, assembler, takeplan  (générations et assemblages)
    │  HTTP + websocket (encore/comfy.py)
    ▼
ComfyUI : nœuds natifs (MiniMax H3 Reference to Video, Load Image/Audio, sampler, décodages)
          + MultiRef (latent enregistré/chargé, contextes) + VHS (vidéos)
```

Parcours d'une génération :

1. **La page** appelle `POST …/generate` ; `server.py` passe la main à `Engine.generate`.
2. **`engine.py`** (section *launching*, `_generate`) compose le plan de la brindille (portions figées des
   prises précédentes + clips à venir, `plans.py`), vérifie les fichiers des clips, tire la graine, calcule l'upscale,
   enregistre la suite du plan de la future prise et met un job dans la file.
3. **`engine.py`** (section *sending a job to ComfyUI*, `_dispatch_clip`) compose le prompt H3
   (`plan_core.resolve_prompt`), prépare les fichiers avec ffmpeg (`prepare.py` : voix coupées, chanson décalée,
   morceau de vidéo), les envoie avec le latent de la prise continuée, construit le workflow (`workflows.py`,
   noms des entrées lus dans `/object_info` par `ref_inputs`) et le met dans la file de ComfyUI.
4. **`engine.py`** (section *following the generations*) suit la progression par le websocket, puis
   récupère la nouvelle prise dans le projet (`_harvest` : latent `.safetensors` et aperçu par `/view`, fiche
   écrite par Encore ; `takes.py`).

Parcours d'un assemblage :

1. **`engine.py`** (section *assemblies*) prend la brindille choisie (chaîne de prédécesseurs) et crée le job.
2. **Encore assemble lui-même** avec ffmpeg (`assembler.py`) à partir des aperçus des prises ; une prise sans
   aperçu n'est pas assemblée (il faut la refaire).
3. **La vidéo et ses fiches d'information** sont écrites dans `exports/` (`exports.py`).

## Serveur (`encore/`)

| Fichier | Rôle |
|---|---|
| `server.py` | Serveur web et API JSON : routes, configuration (`config.json`), surveillance de ComfyUI (`ComfyWatch`). Ne contient pas de logique métier : il appelle les autres modules. 0.53.5 : une requête qui modifie un projet tient le verrou de ce projet (`projects.project_lock`, les autres modifications celui de l'application ; un envoi de fichier et l'extraction d'images n'en prennent pas) ; les enregistrements différés portent `X-Encore-Page` et `X-Encore-Seq`, un plus ancien qu'un déjà appliqué est ignoré (`_stale`). |
| `engine.py` | Le moteur : `Engine`, lancement des générations (`_generate`), assemblages, VSR, visages. Délègue la file/persistance/notifications à `_engine_queue.py`, l'envoi à ComfyUI et les assemblages ffmpeg à `_engine_dispatch.py`, et le suivi/récolte à `_engine_harvest.py`. |
| `_engine_queue.py` | Mixin interne de `Engine` : persistance (`jobs.json`, `queue.json`), file d'attente, estimations de durée par contexte (0.74.1 : résolution MP, sampler, attention, steps, extrapolation super-linéaire et suivi `draft_upscale`), historique `finished`, journalisation des erreurs et notifications `ntfy`. |
| `_engine_dispatch.py` | Mixin interne de `Engine` : préparation et envoi des jobs à ComfyUI (`_dispatch_clip`, `_send_draft_latents`, `_dispatch_vsr`, `_dispatch_faces`), téléversement, et assemblages locaux ffmpeg. |
| `_engine_harvest.py` | Mixin interne de `Engine` : suivi WebSocket/polling (`_poll_loop`, `_follow`, nœuds `25` et `75`) et récupération des prises, visages affinés et vidéos VSR. |
| `workflows.py` | Fonctions pures : workflow ComfyUI (format API) d'un clip, avec les nœuds natifs, MultiRef et VHS (`clip_workflow` : latent préparé selon le cas, continuité, chanson, vidéo de départ ou éditée) ; noms des entrées multiples de `MiniMaxH3ReferenceToVideo` (`ref_inputs`) ; upscale latent en deux passes (`add_upscale`) et upscale depuis brouillon en passe 2 uniquement (`draft_upscale_plan`, `add_draft_upscale` via `LoadLatent`) ; ce qu'un clip demande au projet (`clip_needs`) ; nœuds ComfyUI manquants. |
| `prepare.py` | Les fichiers qu'une génération envoie, préparés avec ffmpeg et gardés dans `cache/comfy/` du projet : voix coupées aux limites de H3, chanson décalée sur la frise du plan, morceau de vidéo (fin de la vidéo de départ, tranche d'un clip édité), masque audio verrouillé (`locked_audio_mask`, 0.73). |
| `notify.py` | 0.51 : notifications sur le téléphone par ntfy (publication JSON dans un fil, sans image) ; l'engine les envoie (`_notify_sweep`, `_notify`) au démarrage, à la fin des générations (groupée avec le début de la suivante), des assemblages et des erreurs. 0.52 : bouton « 📊 État » (action ntfy) et `Listener`, qui écoute le sujet des commandes (`<sujet>-cmd`) et fait répondre `engine.notify_state`. |
| `latents.py` | Le fichier de latent d'une prise (`.safetensors` de MultiRef) ; découpe en `.latent` ComfyUI standards (`split_to_comfy_latents`, 0.73.2) ; coupe de fin Geiru (`cut_end`) ; conversion une fois des anciens `.pt` du plugin (lecture restreinte de l'archive torch, sans torch). |
| `exports.py` | Fonctions pures : nom d'une nouvelle vidéo assemblée, fiches `.infos.json` / `.infos.md` (le ≡ d'une vidéo), liste des vidéos du volet latéral. |
| `diagnostic.py` | Journal de diagnostic des aperçus (`"diagnostic_preview": true` dans config.json). |
| `assembler.py` | Assemblage de la vidéo finale par Encore avec ffmpeg, à partir des aperçus des prises. |
| `plan_core.py` | Lecture, validation et minutage du plan (version 7 : `files`, `subjects`) ; **composition du prompt H3** d'un clip (`compose_clip` : numéros des sujets, images et voix, définitions, rétention, ancres, préfixe de tâche, locuteurs `mark_speakers`) ; `snapshot_defs` (sujets et fichiers figés d'un clip généré), `preview` (le prompt composé pour la page). Depuis la 0.50, c'est le format d'Encore (il ne suit plus `core.py` du plugin). |
| `projects.py` | Projets sur disque : dossier, `project.json`, essence du projet (mode, vidéo, chanson, contexte : `set_essence`, `fit_essence`), branches (0.74 : chaque branche porte son modèle de diffusion `unet_name`/`weight_dtype`, sa pile complète de `loras` et son sampling `attention`/`sampler_name`/`scheduler`/`steps`/`shift_*`, avec migration automatique des projets pré-0.74 ; création vide / fichier / duplication avec clips / upscale depuis brouillons `how="upscale"` 0.73 ; insertion/suppression de clips en place 0.69), suppression d'une branche ou d'un projet, import de plan, `STUDIO_VERSION`. |
| `trash.py` | Supprimer une prise (avec les prises faites après elle) ou une branche (toutes ses prises ; ses copies ailleurs restent), une vidéo assemblée (0.53.1, `delete_export`, route `DELETE …/exports?file=`) ; la corbeille `trash/` : lister, restaurer, effacer. |
| `plans.py` | `plans.json` : plan maître de chaque branche, suite de plan de chaque prise, ligne du plan maître (`line_of`) et plan maître figé (`frozen_of`, `freeze`, `master_frozen_problems`, qui laisse remplir un fichier sans chemin) ; composition du plan d'une brindille (`plan_of`, qui suit la sélection aux coupes ✂ ; 0.60 : `copy_suites` copie les suites de plan des prises copiées), prises ✂ compatibles (`cut_fits`, `fits_map`), portion figée d'une prise, en-tête figé (`frozen_problems`). |
| `faces.py` | Visages lointains affinés (0.61 ; 0.71 : support de `ComfyUI-H3-FaceRefine-Plus` et tonematch) : disponibilité, passes (ajout / tout refaire), prompt de la prise recomposé, workflow FaceRefine + V2V MultiRef, fichiers `faces/`. |
| `takes.py` | Prises d'un projet : fichiers, prédécesseur de chaque prise, sélection (une brindille), copie d'une prise dans une autre branche (`copy_take`, 0.60). 0.63.4 : `list_takes` garde les enregistrements en mémoire par dossier de clip et ne relit que ceux dont la date, la taille ou l'inode ont changé (`os.scandir`, `READS` compte les lectures) ; `has_file` répond depuis le dernier listage ; `read_text_cached` sert `plans.json` et `project.json` (`plans.load`, `projects._read_json`). Les enregistrements sont partagés : un appelant copie avant de modifier (`ENCORE_CACHE_CHECK=1` le vérifie). |
| `takeplan.py` | Le ≡ d'une prise ou d'un job (portion figée, consigne, génération). |
| `merge.py` | Fusion interactive d'un plan .json dans une nouvelle branche (`analyze`, `validate_merge`, `apply`) avec conservation des prises compatibles (cascade `continue`, segments de durée musicale, renommage automatique des sujets en conflit) et import d'un clip par libellé dans « nouvelle prise » (`extract_clip`). |
| `resources.py` | Fichiers importés (image, voix, chanson, vidéo) : état de chacun (`usages` : utilisé, seulement des prises, inutilisé), suppression d'un fichier, des inutilisés (`delete_unused`). |
| `previews.py` | Copies lisibles par le navigateur des vidéos importées (H.264) ; 0.53.3 : durée d'une vidéo du projet (`video_duration`, `duration_of`, route `GET …/resources/duration`) et segment gardé dans la vidéo (`fit_segment`, appliqué par `projects.fit_video_segment(s)` à l'enregistrement du plan, au choix de la vidéo et au changement de réglages du projet). |
| `log.py` | 0.53.1, journal d'erreurs `logs/encore.log` à côté de `config.json` (5 × 1 Mo) : `error` (avec trace), `warning`, `info`, `read` (route `GET /api/log`). Le moteur y écrit chaque job en erreur une fois (`_log_sweep`, avec `error_detail` : l'erreur complète de ComfyUI ou la trace Python), les prises non récupérées, la connexion d'événements (`_socket_state`), les jobs repris au démarrage, retirés ou annulés ; le serveur, ses erreurs internes. |
| `retouch.py` | 0.53, « Images à retoucher » : les images exactes de la vidéo d'origine qu'un clip édité commence, finit ou traverse, à la taille de la branche et cadrées comme `prepare.video_piece`, dans `retouche/<branche>_<date>/` et un zip (`export`, route `POST …/retouch/export`). Les noms (`clipNN_debut`, `clipNN_fin`, `clipNN_4.500s`) disent où chacune ira. |
| `comfy.py` | Client HTTP et websocket de ComfyUI. |
| `comfy_setup.py` | Installation des nœuds dont ComfyUI a besoin (git clone + pip). |
| `downloads.py` | Téléchargement des modèles par défaut (Hugging Face). |
| `folders.py` | Navigateur de dossiers de la page. |
| `i18n.py`, `locales/` | Textes du serveur dans chaque langue (`en.json` est la référence). |
| `mdpage.py` | Affiche une fiche `.infos.md` en page HTML. |
| `theme.py` | Thème clair, dérivé du CSS sombre. |

### Le moteur, `engine.py`

Une seule classe, `Engine`, créée une fois par `server.py`. Ses méthodes sont rangées en sections, repérées
par des lignes `# ------ <titre>` :

| Section | Méthodes | Rôle |
|---|---|---|
| *helpers* | `client`, `_project`, `_comfy_down`, `_mirror`, `_ensure_socket`, `_object_info` | Accès à ComfyUI ; copie de travail côté ComfyUI (`_mirror`) |
| *persistence of the jobs* | `_jobs_file`, `_load`, `_save`, `_queue_file`, `_load_queue`, `_save_queue`, `_by_prompt` | `jobs.json` de chaque projet, `queue.json` |
| *the Studio's queue* | `_deps`, `_dependents`, `_group_root`, `_groups`, `_enqueue`, `queue_*`, `_requeue` | File d'Encore : groupes, dépendances, pause, déplacement, annulation |
| *public API* | `list_jobs`, `_public`, `preview`, `remove`, `cancel` | Ce que la page lit des jobs |
| *time estimates* | `_timings*`, `_record_timing`, `_median`, `_total_estimate`, `_count_foreign`, `_remaining`, `_estimates` | Durées restantes affichées dans la file |
| *"tout générer" for a branch* | `generate`, `fill_twig`, `job_plan`, `_pending_takes`, `files_waiting`, `project_busy`, `forget_project` | Lancer une prise ; ▶▶ « compléter » une brindille ; le ≡ d'un job |
| *assemblies* | `assemble`, `_assemble_twig`, `_make_assembly`, `active_in_branch`, `active` | Créer un job d'assemblage d'une brindille (0.53.9 : après un trou, la portion `first`..`clips` ; `assembler.build` et `exports.build_infos` lisent `job["first"]`) |
| *launching* | `_generate` | Créer un job de génération : plan de la brindille, portion figée avec ses `defs`, graine, upscale, suite du plan |
| *sending a job to ComfyUI* | `_dispatch_next`, `_dispatch_clip`, `_dispatch_assembly`, `_resolve_assembly`, `_ready`, `_sweep_orphans`, `_fail`, `_send_*`, `_put`, `_copy_into`, `_local_assemblies`, `_run_local_assembly`, `_write_export` | Choisir le prochain job ; envoyer plan, fichiers et prises continuées ; lancer les assemblages ffmpeg |
| *following the generations* | `_on_event`, `_on_binary`, `_poll_loop`, `_poll`, `_follow`, `_harvest`, `_harvest_assembly`, `_purge_*` | Progression, fin d'un job, récupération de la prise ou de la vidéo, ménage côté ComfyUI |

**État partagé** (créé dans `__init__`, protégé par `self.lock`, un `RLock`) : `jobs`, `order`, `paused`,
`loaded`, `mirror`, `mirror_url`, `comfy_down_at`, `uploaded`, `previews`, `local_procs`, `info`. Les
lancements (`generate`, `assemble`, `fill_twig`) passent aussi par `launch_lock`. Un thread
(`_poll_loop`) fait avancer la file ; le websocket appelle `_on_event` depuis son propre thread.

**Comparaison d'une prise éditée** (0.55.1) : `compareView` (`plan_takes_ui.js`) ; passage d'origine par
`previews.compare_start` (route `resources/compare`, `fps=24`, cadrage « cover » à la taille de la prise, CRF 18,
dans `previews/compare/`).

**Visages affinés** (0.61) : `faces.py` (disponibilité d'après `/object_info` : nœuds FaceRefine et MultiRef, nom
du détecteur `face_yolov8m.pt` dans la liste de `H3FaceTrackCrop`; `clean_faces`, `plan_passes` : « add » = les
visages nouveaux sur la version affinée, « redo » = tous depuis la prise ; `take_prompt` recompose le prompt de la
prise depuis sa portion de plan (`plans.plan_of` → `normalize` → `resolve_prompt`, sans les voix) ; `sound_ready` :
la prise en .mkv avec 0,1 s de silence après son son (la grille audio de H3 peut finir après) ; `workflow` : par
visage `H3FaceTrackCrop (closest_to_xy, toile 512) → MiniMaxH3ReferenceToVideo → H3V2VGranularFractionalDenoise
(son à force 0) → BasicScheduler 4 pas, denoise = force → SamplerCustomAdvanced → VAEDecode → H3FaceStitch`, passes
chaînées, détection de chaque passe enregistrée, dernière vidéo en `OUT_NODE` ; 0.61.1 : masque du collage en
`MASK_NODE` — le même `H3FaceStitch` collant des `EmptyImage` blancs sur un `EmptyImage` noir de la taille de la vidéo
(`video_size`, clics mis à l'échelle par `scaled`), `colour_match` 0 ; `compose` : ffmpeg `extractplanes=y` → `lut`
(plage TV → plein) → `alphamerge` → `overlay` en yuv420 sur la prise (ou la version affinée quand on ajoute des visages),
son exact de la prise, étiquettes de couleur gardées (`_colours`) ; `mask_union` fusionne les masques). 0.62 : deux générations par affinage (`phase` du job) : `analysis_workflow` (suivi, fenêtre collée en blanc
`full_crop` sur du noir, `area_nodes`, détection `detect_nodes`) → `_harvest_faces` mesure la fenêtre (`sizes_from`),
`curves` (force de H3 selon l'agrandissement 512 / côté, poids du recollage), remet le job en tête de file ; puis
`workflow` : V2V MultiRef en mode `spatial`, `source_mask` = `strength_video` (vidéo grise 64², une valeur par image,
lue par `VHS_LoadVideo` → `ImageToMask`), denoise 1,0 ; masque de collage par visage (`mask_nodes`) pondéré par
`weighted_mask` puis réuni (`mask_union`) avant `compose`. 0.62.1 : `assembler._faces_blends` (raccords « continue »
dont une prise a un masque de visages) ; `build` raccourcit la pièce d'avant de n images et insère `t<k>` : la fin de A
et les mêmes instants de B (son contexte), mélangés par `overlay` dans le masque réuni (`blend=lighten`) pondéré par
`geq` (rampe sur n images) ; réglage `faces_blend` (config, `assembler.faces_blend`). 0.62.2 : `mask_dilation` des recollages
`face_only` (image et masque) = réglage `faces_margin` (`faces.margin_of`, 80 px de toile par défaut). 0.62.3 :
`analysis_workflow` reçoit les modèles de la prise et contient les chargeurs (`_model_nodes`, partagé avec `workflow`)
reliés à rien : ComfyUI ne garde en cache que les nœuds de la génération en cours, sans eux le raffinage relisait les
modèles sur le disque ; vidéos d'analyse réduites (`ImageScaleBy` : zone ×0,25, détection ×0,5) ; `strength_video`
avec un son muet (le cache de ComfyUI y cherche un son) ; masques Encore en `ultrafast -qp 0` ; « faces timing » au
journal. Force « de près » par visage (`near`, `clean_faces`, `MIN_NEAR`–`MAX_NEAR`, défaut `LOW_STRENGTH`) passée à
`curves(sizes, strength, near)` ; la fiche garde aussi `sizes` (côté de la fenêtre par image) : Avant / après
(`openFacesCompare`) affiche force, poids et agrandissement (512 / côté) de l'image montrée.

0.62.4 — voix par clip : `plan_core.compose_clip` ne joint la voix d'un sujet que si `wants_voice(voice_use, parle,
prompt à la main)` : `speakers_of(raw, names)` (qui dit une réplique `<d>…</d>` de la description ou du résumé, par
`mark_speakers`, les `@nom (S)` des textes, plus les orateurs de `dialogue`) ; `voice_use` (`VOICE_USES` : `auto` par défaut, `always`, `never`)
dans les réglages de sujet du clip (`_USE_KEYS`, validé) ; un `prompt_override` garde toutes ses voix en `auto`. La
page fait le même calcul (`H3.speakersOf`, `clipFiles`) pour ses compteurs et sa validation ; `parity_test` compare
les voix des deux côtés. Sélecteur `sx-voiceuse` dans `plan_sections.js`.

0.62.5 — import qui garde les médias : `projects.keep_media(plan, ancien)` (sujets de même nom : `pictures` et `voice`
de l'ancien, avec leurs entrées `files` ; autres fichiers de même étiquette et même `kind` : l'entrée de l'ancien,
avec son `file`) → `{"subjects", "files"}` comptés. `import_plan(…, keep=True)` (ancien = `plans.master` de la branche,
route `import-plan?keep=0|1`) ; `new_branch("file", keep_from=branche)` (route `branches?how=file&keep_from=`). Page :
case de la confirmation (`H3Dialog.confirm` avec `check`) dans `importPlan`, case `br-keep-media` dans « + nouvelle
branche » ; le message dit ce qui a été repris (`studio.media_kept`).

0.62.6 — page mobile, ⓘ Infos : route `GET /api/info/<job>` (mobile.py, lecture seule) →
`takeplan.generation_info(engine, root, job, ffmpeg)` : la tâche vivante (`engine.jobs`) ou finie (`engine.finished`) ;
prise faite (clip, ou `source_take` d'un VSR / affinage) : `plans.plan_of` de la prise + `studio.files` de son
enregistrement ; génération en attente ou en cours sans prise : `spec.raw` et `studio` de la tâche. `_compose` refait
`normalize` → `resolve_prompt` (voix en mode libre, décalage `<Audio>` si la vidéo éditée a du son, sondé) : prompt,
légende `<Picture N>` / `<Audio N>`, modèles ; VSR : facteur ; visages : la liste de la tâche ou de la fiche.
Page : bouton `.ibtn` par ligne, `#vinfo` et `#vpanel` dans le lecteur (`fillInfo`, `openInfo`).

0.63 — refaire en gardant la suite : `engine._retake_target` (suites par `takes.followers` : le `parent` de chaque
enregistrement, ce qui s'arrête à une nouvelle scène ; contexte de fin = le plus grand de ses suites directes ; même
durée dans le plan de la brindille d'avant, même « continue », même taille), `retake_info` / `retake` (routes
`GET|POST /api/projects/<p>/retake`) → `_generate(…, retake=…)` : la longueur (tampon compris) de l'ancienne, pas de
tampon muet, `spec.end_lock` + `spec.copy` (ids figés au lancement), `studio.retake_of`. `_dispatch_clip` :
`prepare.video_piece` de la fin de l'ancienne (depuis `frames − contexte`), `prepare.lock_masks` (`lock_values` : un
pas de latent / un pas de son par image, 0 = garder, fondus en demi-cosinus) → `workflows.clip_workflow` : `keep_end`
(`VIDEO_CONTEXT` avec `insert_frame` ; en clip musical avant le nœud chanson, en libre après le contexte), puis
`SET_AV_MASK` (nœuds 90–96) ; `add_upscale` : masques sur la passe 1 (97), fin remise avant la passe 2 (98–99) et
masques dessus (100). `_harvest` : `_copy_followers` (`takes.copy_take(…, line=False)`, `plans.copy_suites` ancienne →
nouvelle), puis la sélection sur la copie la plus loin de l'ancienne chaîne choisie. Page : `keepButton` /
`retakeKeeping` (`H3Dialog.choose`), toast `takes.keep_done`, ⧉ « copie d'une prise qui suivait la prise refaite ».

0.63.1 — coloration et usages : `H3Sections.highlight(texte, sujets, {h3})` (HTML : `hl-at hl-k-<genre>` /
`hl-unknown`, `hl-speaker`, `hl-d` + `hl-tag` / `hl-lang`, `hl-shot`, `hl-time`, `hl-word` (`HL_WORDS`), `hl-ref` /
`hl-section` pour le prompt H3) ; `colorize(textarea, sujets, opts)` : un `div.hl-back` sous la zone (police, marges,
bordures, hauteur de ligne recopiées de son style calculé ; resynchronisé par `autosize` via `ta._hlSync`), texte de la
zone transparent. Utilisé par les champs du clip, `renderH3`, et la fenêtre ≡ des prises (`clipDetails`). Usages :
`H3Sections.usage(plan)` (par `H3.clipSubjects` de chaque clip), `usageLine` (plages, liens → `ctx.selectClip`), survol
→ `ctx.lightClips` (classe `hl-uses` sur `#list .clipitem[data-clip]`).

0.63.2 — page bloquée pendant une commande : `plan_studio.js` note le dernier clic / Entrée (`lastAction`, phase de
capture) ; `api()` bloque une requête qui écrit (pas GET/HEAD, pas `keep`) partie moins de 1,2 s après :
`busyStart` / `busyEnd` (compteur) posent `div.busy-block` (z-index 10000, avale souris et molette ; le clavier est
avalé en capture), `.shown` à 0,3 s (assombri, indicateur, `.busy-src` sur le bouton), `.slow` à 2 s
(`studio.busy_server`). `apiCall` est l'ancien `api`.

0.63.3 — libellés par branche (`plan_takes_ui.js`) : `buildBands` réserve `LABELS_H` (46) au-dessus de chaque branche
sauf la première et les repliées (`band.labelsY`) ; `render` pose par bande une `div.tk-band-labels` (`data-branch`,
`bandLabels(branche, n)` sur `bandClips` : le plan de la sélection pour la branche choisie, sinon
`T.masters[branche].clips`) et des `.tk-cut` sur la hauteur de la bande ; la ligne globale est
`div.tk-head-labels` dans la couche du haut, remplie par `stickPanes` selon `headLabelsFor(top)` (dernière bande dont
`labelsY` est passé sous l'en-tête ; `T.headBand`), la ligne en ligne de cette bande masquée. `planButton(…, {branch,
head})` → `openClipPlan` avec `T.masters[branche]` hors sélection. Fichiers : `faces/<prise>.mp4`, `.json` (visages, courbes), `_mask.mp4`, `_detect<n>.mp4` ; `video_of` (la version affinée
si elle existe) sert à `assembler.previews_of` et `_dispatch_vsr`. Moteur : jobs `kind: "faces"` (`faces_state`,
`faces_take`, `_dispatch_faces`, `_harvest_faces` → `trash.upscaled_stale`). Corbeille : `delete_faces` (entrée
`kind: "faces"`), `_move_faces` avec la prise. `takes.copy_take` copie les fichiers. Page : `facesBits`,
`facesDialog`, `openFacesCompare` (`compareView` avec `src`), `plan_takes_ui.js`.

**RelayVSR** (0.55) : `vsr.py` (modèles, disponibilité d'après `/object_info`, workflow natif
`VHS_LoadVideo → RelayVSRConditioning → KSampler 1 pas → VSRDecode → VHS_VideoCombine`, `upscaled/<prise>_x<f>.mp4`,
`assembly_of` : ce dont une vidéo assemblée est faite, gardé dans sa fiche `assembly` ou relu dans son `.infos.json`).
Moteur : jobs `kind: "vsr"` (`vsr_take`, `_dispatch_vsr`, `_harvest_vsr`), et `vsr_export` qui ajoute un job
d'assemblage `vsr: f` attendant ces jobs (`waitFor`) ; `assembler.previews_of` lit alors les prises agrandies.
Corbeille : `_move_upscaled` / `_restore_upscaled`, entrée `kind: "upscaled"`. Page : `vsrBits`, `vsrDialog`,
`nestUpscaled` (`plan_takes_ui.js`).

**Fin du débruitage adoucie** (0.54) : `sigmas.py` reproduit le planning « simple » de ComfyUI (table de
`ModelSamplingDiscreteFlow` avec le SigmaShift vidéo) et remonte la fin (formule de H3 Sigmas Tail) ; réglage de
branche `sigma_tail` (`projects.sigma_tail_of`), appliqué dans `engine._generate` (`sigmas.why_off`), envoyé par
`workflows.clip_workflow` en `ManualSigmas` (nœud 24) ; la prise le garde dans `studio.models.sigma_tail`.

**Terminées et page mobile** (0.57) : `engine.finished` (en mémoire, `FINISHED_MAX = 200`, la plus récente en tête)
reçoit chaque job fini par `_sweep_finished` (drapeau `listed` ; appelé par la boucle, `queue_state`, `list_jobs`) et
les annulés par `cancel` ; `_finished_entry` garde de quoi le montrer (fichier : prise, export, prise agrandie ;
`record` réduit : images prévues, contexte, tampon). `queue_state()["finished"]`, `POST /api/queue/clear-finished`.
Page : `openQueue` (`plan_studio.js`) garde miniatures et aperçus d'un dessin à l'autre (`media`), `H3Takes.openTake`
/ `openFile` / `recordSpan`. `mobile.py` : second `ThreadingHTTPServer` sur `0.0.0.0:mobile_port`, démarré et arrêté
par `MobilePage.apply` (réglages `mobile_page`, `mobile_port`) ; sa classe de requêtes hérite de celle d'Encore mais
ne répond qu'aux GET de la page (`data/mobile.html`, textes `mobile.*` injectés), de `/api/queue` (vue réduite), de
`/preview/<projet>/<job>` et de `/files/<projet>/` limité aux vidéos de prises, d'exports et de prises agrandies.

**Clip suivant ajouté au plan maître** (0.59) : `plan_launch.js` marque `L.addToMaster` quand ni le plan de la
sélection ni le plan maître n'ont le clip ; `POST generate` avec `add_to_master` : après la mise en file,
`projects.add_master_clip` l'ajoute au plan maître si celui-ci a exactement `index - 1` clips (nom propre, sans
graine, `save_plan`) ; réponse `master_added` + `master_plan`, la page met à jour `P.lines` / `P.twig` / l'éditeur
(`H3Studio … masterGrew`).

**Tampon de fin / Geiru drop** (0.56) : réglage de branche `geiru` (`projects.geiru_of`, `GEIRU_FRAMES = 17`).
`engine._generate` fige `spec.tail` (0 pour un clip qui édite une vidéo ou trop long, avec une note) ; le workflow
reçoit `length = frames + tail`, la chanson est complétée de silence (`prepare.shifted_song(pad_frames)`). La prise
garde `frames` (prévues), `studio.tail` et `studio.context` (images de contexte au début du fichier). `_send_latent`
envoie, pour une prise avec `tail`, une copie coupée par `latents.cut_end` (pas de temps vidéo `video_steps(frames)`,
audio `audio_steps(frames)` ; découpe d'octets, sans torch ; cache `cache/comfy`, nom `<prise>_cut.safetensors`).
Le fichier mp4 reste entier ; l'assemblage s'arrête déjà à `frames`. Page : `spanOf` (contexte, prévues, tampon,
fondu ; prises d'avant la 0.56 : contexte du plan), `keepInSpan` / `restSpan` (vignettes), `spanPlayer` (contrôles de
la grande fenêtre, version courte / longue, zones), `H3Takes.restThumb` (vignettes de `plan_branch.js`,
`plan_launch.js`).
Tampon silencieux (0.58, mode libre) : `prepare.silent_tail` (wav de silence de la longueur totale, vidéo-masque
une image par frame d'après `_audio_mask` : contexte figé + relâchement en demi-cosinus de MultiRef, partie prévue,
fondu `SILENT_FADE_FRAMES`, tampon figé ; cache `cache/comfy`), envoyés comme la chanson ; `workflows.clip_workflow`
(`job.silent_tail`) : 80 LoadAudio → 81 VAEEncodeAudio → 82/83 LTXVSeparate/ConcatAVLatent (son du latent cible
remplacé) → contexte (18/19) → 84 VHS_LoadVideo → 85 ImageToMask → 86 MiniMaxH3SetAVNoiseMask (masque du son
seul) → 25. Pas de tampon en mode libre avec l'upscale latent (note).

**Trous d'une sélection** (0.53.9) : des clips sans prise avant une nouvelle scène générée seule. `plans.chain(...,
partial=True)` saute le trou par la sélection (`prefer`) ;
`plans.gaps_of` les liste ; `plan_of` prend leurs clips dans le plan maître (`chain` : `None`, `gaps`).
`takes.save_selection`, `takes.select_chain` et `trash._clean_selection` gardent la partie après un trou quand elle
repart d'une prise sans prédécesseur. Côté page : `twigResolve`, `firstTwig`, `portionStart`, `chainLabel`
(`plan_takes_ui.js`) et la fenêtre « dupliquer » (`plan_branch.js`).
0.63.5 : la vérification finale de `chain` accepte aussi une chaîne qui commence par une nouvelle scène dont la prise
d'avant n'existe plus (ni dans `known` ni dans `pending`), comme `takes.lone` ; le lien enregistré n'est pas effacé
(restaurer la prise d'avant rend la chaîne complète).

**Durées visibles** (0.64, plan v8) : `frames` du plan brut est la durée visible. `plan_core.normalize` calcule pour
chaque clip `context` (0 pour une nouvelle scène, `snap_context(context_frames, généré du précédent)` pour un clip
qui continue), `visible_frames` et `frames` = généré (visible + contexte) : tout ce qui travaille sur le plan normalisé
(engine, prepare, workflows, assembler) voit la longueur générée comme avant. `timeline` lit `context` du clip (plus
d'amorce : une nouvelle scène commence à `end` du précédent). `compose_clip` décale les temps (`shift_times`, images
clés) du contexte pour un clip qui continue. `is_visible_length` / `nearest_visible` / `snap_visible` (et
`isVisible`… dans `plan_core.js`, dont `timeline` renvoie `frames` généré et `shown` visible). `plans.locked_entry`
rend la durée visible d'une prise (`frames − studio.context`) ; `cut_fits` : une nouvelle scène commence à la fin de
la prise d'avant. `plan_core.upgrade` convertit un plan v7 (import : `projects.read_plan_file`, `parse_plan`).
`projects.PROJECT_FORMAT` (8) est écrit dans `project.json` ; `read_meta` refuse un projet plus ancien (`too_old`,
la liste des projets le montre avec un message). Plus de `crossfade_frames`.

**Duplication par copie** (0.60) : `projects.new_branch` (« clips ») passe à `create_branch` les prises gardées
(`copy={index: prise}`) ; `takes.copy_take` donne à chacune un nouvel id (`new_take_id`), copie ses fichiers
(.mp4, .safetensors, `upscaled/<id>_x<f>.mp4`) et réécrit sa fiche : `studio.branch` = la nouvelle branche,
`studio.line=True`, `predecessor`/`parent` = la copie de la prise d'avant (rien si elle n'a pas été copiée),
`studio.copy_of = {take, branch}` (affichage seulement) ; `plans.copy_suites` copie leurs suites de plan. Plus
aucune référence entre branches : sélection, génération, corbeille et ▶▶ ne connaissent que les prises de la
branche. `plans.used_subjects` ignore les copies (les sujets du plan maître restent modifiables jusqu'à la
première prise propre). Côté page : `copyBadge` (`plan_takes_ui.js`), badge ⧉ `.tk-copy-tag`, original allumé
`.tk-origin`, clic → `centreOnTake` + `tk-flash`.

Les sections s'appellent beaucoup entre elles. Avant de modifier une méthode de persistance ou de file
(`_save`, `_fail`, `_requeue`, `_dependents`…), chercher ses appels dans tout le fichier : le suivi, l'envoi
et les assemblages en dépendent.

## Interface (`ui/` → `web/index.html`)

La page est un seul fichier, construit par `python3 ui/build.py` après chaque modification de `ui/*.js`,
**et après chaque changement de `STUDIO_VERSION`** : la page porte le numéro de version, et si elle ne
correspond pas à celui du serveur, un bandeau « versions différentes » s'affiche (et `v21b`, `v28` échouent).

| Fichier | Rôle |
|---|---|
| `editor_shell.html` | Squelette de la page et CSS (sombre ; le clair est dérivé par `theme.py`). |
| `plan_core.js` | Validation et minutage du plan, portage JS de `plan_core.py` (parité du minutage vérifiée par `tests/unit/parity_test.py`) ; sujets et fichiers d'un clip. La composition du prompt H3 reste côté serveur (`POST …/plan/compose`). |
| `plan_ui.js` | Écran de plan (plan maître ou plan d'une sélection) : liste des clips, clips figés 🔒, éditeur de clip, frise. |
| `plan_sections.js` | Éditeur d'un clip : onglets « Champs » (ancres repliables, résumé, assistant de plans 0.66 avec style visuel, mini-frise interne, cartes Plans horodatées, menus Cadrage/Caméra/Astuces H3 et blocs Répliques unifiés en mode libre avec débit par plan, son, musique repliable, sujets du clip) et « Prompt H3 » (prompt composé, modifiable à la main) ; listes `@` et `/` (caméra) ; bibliothèque (sujets du plan, fichiers du projet, images à fournir) et fenêtre d'un sujet ; choix d'image (`pickImage`) et import par dépôt de fichiers de l'ordinateur (`dropFile`, `importDropped`). |
| `plan_takes_ui.js` | Écran principal des prises : branches (nom éditable, repliement), graphe des brindilles (0.72.1 : placement compact par contour de colonnes `layoutForest`, 0.73 : cartes brouillon ambre `tk-cell-draft`), barre de sélection, vue d'ensemble, ◎ génération en cours, vidéos assemblées ; extrait de vidéo éditée d'une case, découpé avec les durées du plan maître de sa branche ; un `<video>` par carte (`thumbVideo`). |
| `plan_launch.js` | Panneau de lancement « ↻ nouvelle prise » / « + clip suivant » : « Plan des clips suivants » (un choix par plan distinct, `drawTwigs`), import d'un clip depuis un autre plan (`importFromPlan`), graine, pile complète de LoRA / upscale (ou bandeau verrouillé `draft_upscale`), éditeur du clip. |
| `plan_merge.js` | Fenêtre interactive « Fusionner avec un plan… » : comparaison côte à côte des clips, appariement/division, cascade de continuité, segments de durée musicale, vignettes vidéo (double-clic pour agrandir) et création de la branche fusionnée. |
| `plan_trash.js` | 🗑 d'une prise (confirmation qui liste ce qui part avec) et fenêtre Corbeille. |
| `plan_retouch.js` | 0.53, fenêtre « Images à retoucher » : clips et instants à extraire (`picksFor`), images retouchées redonnées et placées comme ancres d'après leur nom (`parseName`, `placements` avec les refus et leur raison, `place`). |
| `plan_branch.js` | Fenêtres « Nouvelle branche » (vide, fichier, duplication avec portions par scène, 0.73 : upscale vers une nouvelle résolution depuis brouillons) et « Réglages de la branche » (0.74 : taille, références, modèle de diffusion, pile complète de LoRA, sampling, upscale, sigma_tail, geiru) ; bloc « Le projet » des réglages du projet. Ce qui est figé y est grisé avec sa raison. |
| `plan_studio.js` | Barres du haut (application, projet, et ligne propre à l'écran de plan), projets (et leur suppression), imports, fenêtre Ressources, réglages, ouverture/fermeture de l'écran de plan (actif quand la page est servie par Encore). |
| `plan_dialog.js`, `plan_pick.js`, `plan_i18n.js` | Fenêtres de dialogue, listes filtrables, traductions. |
| `build.py` | Assemble la page. |

## Où intervenir

| Je veux changer… | Fichiers |
|---|---|
| Le workflow envoyé à ComfyUI (nœuds, échantillonneur, LoRA, aperçu) | `workflows.py` |
| L'upscale latent | `workflows.py` (`upscale_plan`, `add_upscale`) ; réglages : `projects.py`, `plan_takes_ui.js` |
| Ce qu'une génération envoie (prompt, fichiers préparés, prise continuée) | `engine.py`, sections *launching* et *sending a job to ComfyUI* ; `prepare.py` ; `workflows.clip_workflow` |
| Les nœuds et paquets qu'Encore demande ; l'écran d'installation | `data/node_packs.json`, `comfy_setup.py` (`status` : paquets, ffmpeg, ancien plugin) ; `plan_studio.js` |
| La file d'attente (ordre, groupes, pause, estimations) | `engine.py`, sections *the Studio's queue* et *time estimates* ; affichage : `plan_takes_ui.js` |
| Le choix des prises d'un assemblage | `engine.py`, section *assemblies* ; `takes.select_chain` |
| Le plan maître, les suites de plan, ce qui est figé | `plans.py` ; écran : `plan_ui.js`, `plan_studio.js` |
| La ligne du plan maître (cases, ▶▶) | `plans.line_of`, `engine._generate` (`line`), `engine.fill_twig` ; écran : `plan_takes_ui.js` (`buildBands`, `cellCard`, `fillButton`) |
| Affiner les visages d'une prise (☺) | `faces.py`, `engine.faces_take` / `_dispatch_faces` / `_harvest_faces`, `trash.delete_faces` ; écran : `plan_takes_ui.js` (`facesBits`, `facesDialog`, `openFacesCompare`) |
| Le panneau de lancement d'une prise | `plan_launch.js`, `plan_takes_ui.js` (`openLaunch`) |
| Supprimer, la corbeille | `trash.py`, `plan_trash.js` |
| « Utiliser ce plan… » ; sélectionner une génération en cours | `projects.use_twig_plan`, `trash.replace_master` ; `plans.PENDING` ; `plan_studio.js` (`useThisPlan`), `plan_takes_ui.js` (`twigResolve`, `ghostCard`) |
| Créer, dupliquer, régler une branche ; l'essence du projet | `plan_branch.js` ; `projects.py` (`new_branch` avec `keep`, `portions_ok`, `set_essence`) |
| Les prises ✂ qui suivent la sélection | `plans.py` (`cut_fits`, `fits_map`, `chain`), `takes.py` (`follows`), `plan_takes_ui.js` (`linkOk`, `effPred`) |
| Le montage de la vidéo finale | `assembler.py` (ffmpeg) |
| Les fiches ≡ des vidéos assemblées, leur nom, leur liste | `exports.py` |
| Le minutage, la validation du plan | `plan_core.py` **et** `plan_core.js` ; docs : `docs/PLAN_SPEC.md`, `docs/plan.schema.json` |
| Le prompt H3 composé (formulations, numéros, locuteurs) | `plan_core.compose_clip`, `resolve_prompt` ; affichage : `plan_sections.js` |
| Les consignes pour faire écrire un plan par un LLM | `docs/LLM_SYSTEM_PROMPT.md` (et la compétence h3-clip-plan) |
| Les sujets, fichiers, ancres d'un clip à l'écran | `plan_sections.js` |
| Supprimer un projet ; les fichiers inutilisés | `projects.delete_project`, `engine.project_busy` ; `resources.py` ; `plan_studio.js` |
| Une route de l'API | `server.py` |

## Tests

```
python3 tests/run_tests.py                                   # unitaires
CHROME=… python3 tests/run_tests.py --e2e        # + bout en bout (~25 min)
CHROME=… python3 tests/run_tests.py --e2e v30    # seulement les tests dont le nom contient « v30 »
```

Les tests de bout en bout démarrent le vrai serveur, un faux ComfyUI (`tests/mock/mock_studio.py` : faux nœuds natifs, MultiRef et VHS qui vérifient ce qu'ils reçoivent et écrivent des fichiers de la bonne forme), et un
navigateur. Ils traversent donc presque tous `server.py`, `engine.py`, `projects.py`, `takes.py` et l'interface.
Certains réutilisent le projet du test précédent : pour en lancer un seul, lancer aussi ceux dont il dépend
(ordre dans `run_tests.py`). **La suite complète reste obligatoire avant chaque livraison.**

Tests à lancer en priorité quand on touche un fichier :

| Fichier | Tests |
|---|---|
| `workflows.py`, `prepare.py` | `upscale_test`, `b1_api_test`, `v28`, `v30`, `v37`, `v38` |
| `latents.py` | `latents_test` (unitaire), `a1_api_test` |
| `notify.py`, en-tête de branche collé (`stickPanes`) | `g2_notify_test` |
| `mobile.py`, `data/mobile.html`, terminées de la file | `w1_queue_test` |
| `comfy_setup.py`, `data/node_packs.json` | `g1_setup_test`, `v21b`, `v25` |
| `exports.py` | `leaf_test`, `infos_test`, `v40` |
| `assembler.py` | `v40`, `v30`, `v37`, `v38` |
| `engine.py` — file, estimations | `queue_ui_test`, `v23`, `v25`, `v25_ui`, `v28` |
| `projects.py` (branches, essence, suppression) | `a2_api_test`, `a2_ui_test`, `b1_api_test`, `v30`, `v37` |
| `engine.py` — génération, envoi, suivi | `a1_api_test`, `a2_api_test`, `v20`, `v20b`, `v25`, `v30`, `v34`, `v37`, `v38` |
| `engine.py` — assemblages | `a1_api_test`, `leaf_test`, `infos_test`, `v30`, `v40` |
| `takeplan.py` | `a1_api_test`, `v28` |
| `plans.py` | `d1_api_test`, `a1_api_test`, `a1_ui_test`, `a2_api_test`, `cuts_test` (unitaire), `v31` |
| `takes.py`, `plan_core.py`, `plan_core.js` | `parity_test` (unitaire), `b1_api_test`, `a1_api_test`, `v30`, `v37`, `v38` |
| `resources.py` | `b1_api_test`, `v31` |
| `previews.py` | `v34`, `v36` |
| `retouch.py`, `plan_retouch.js` | `retouch_test.js`, `i1_retouch_test` |
| `log.py`, `trash.delete_export`, lecteurs des vignettes (`thumbVideo`) | `j1_log_test` |
| `previews.fit_segment`, `projects.fit_video_segment(s)`, `engine._inside_video`, `H3.fitSegment` | `k1_short_video_test` |
| `projects.project_lock`, `projects.stale_save`, `delayedSave`/`putInOrder`/`flushSaves`, `api` (réponses d'un autre projet) | `l1_consistency_test` |
| `engine._starts_scene`, `plans.chain` (nouvelle scène sans prise avant), `plans.frozen_of` (clips lancés), `buildBands` (cases actives) | `m1_scene_test` |
| `plans.used_subjects` (sujets figés : ceux qu'une génération a utilisés) | `n1_subjects_test` |
| `comfy.py` | `v23`, `v25`, `v34` |
| `i18n.py`, `locales/` | `v21`, `v21b` |
| `theme.py` | `v22` |
| `plan_sections.js` | `sections_test` (unitaire), `b2_ui_test`, `e1_ui_test`, `v20` |
| `plan_branch.js` (dupliquer, portions) ; copies et badge ⧉ | `f1_ui_test`, `d2_ui_test`, `a2_ui_test`, `y1_copies_test` |
| `faces.py`, visages affinés (fenêtre ☺, avant / après) | `y2_faces_test` |
| `plan_ui.js` | `a1_ui_test`, `v20`, `v20b`, `v28`, `v30`, `v37`, `v38` |
| `plan_branch.js` | `a2_ui_test`, `v21b` |
| `trash.py`, `plan_trash.js` | `a3_api_test`, `a3_ui_test`, `a2_api_test` |
| `merge.py`, `plan_merge.js` | `merge_test` (unitaire), `z8_merge_import_test` |
| Assistant shots & dialogues, frise interactive | `z9_shots_dialogues_test` |
| Édition vidéo multi-intervalles, frise, mode auto | `edit_intervals_test` (unitaire), `z10_multi_interval_test` |
| Graphe des prises (`layoutForest`), alignement | `z11_layout_test` |
| Upscale de branche depuis brouillons (`draft_upscale`) | `latents_test` (unitaire), `z12_draft_upscale_test` |
| Modèle/LoRA/sampling par branche (0.74), ETA par MP/sampler (0.74.1) | `maintainability_test` (unitaire), `a3_api_test`, `l1_consistency_test`, `p1_sigma_tail_test` |
| `plan_takes_ui.js`, `plan_launch.js` | `d2_ui_test`, `c1_ui_test`, `a1_ui_test`, `a2_ui_test`, `v25_ui`, `v28`, `v29`, `v35`, `v36`, `queue_ui_test`, `e1_ui_test`, `z8_merge_import_test`, `z11_layout_test`, `z12_draft_upscale_test` |
| `plan_studio.js` | `b2_ui_test`, `c1_ui_test`, `v20`, `v30`, `v31`, `v34`, `v37` |

Aucun test ne couvre `diagnostic.py`, `comfy_setup.py`, `downloads.py` ni `folders.py` (en dehors du
démarrage de la page) : les vérifier à la main après une modification.
