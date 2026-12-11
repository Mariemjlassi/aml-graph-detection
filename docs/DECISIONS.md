# Journal des décisions

Chaque décision structurante du projet, avec sa justification et sa source.

---

## D-01 — Clé unique d'un compte : `account_id = "<bank_id>_<account>"`

- **Date :** 2026-12-10 · **US :** US-01 → appliquée en US-02, US-03
- **Constat :** un même numéro de compte existe dans plusieurs banques (8 cas). Le numéro seul n'est pas unique.
- **Décision :** `account_id` = code banque (entier) + `_` + numéro de compte, ex. `10_8000EBD30`.
- **Source :** `notebooks/01_eda.ipynb`, §3.

## D-02 — Code banque converti en entier

- **Date :** 2026-12-10 · **US :** US-01 → US-02
- **Constat :** 58 banques apparaissent avec des zéros en tête différents (`012` / `0012`). `HI-Small_accounts.csv` utilise des entiers, et les 515 088 comptes des transactions y sont tous retrouvés après conversion.
- **Décision :** `from_bank` / `to_bank` → `UInt32`. Garder le texte couperait ces banques en deux (filtre « banque » faux, BF10).
- **Source :** `notebooks/01_eda.ipynb`, §3.1 et §4.

## D-03 — Self-loops exclus du graphe

- **Date :** 2026-12-10 · **US :** US-01 → US-03 à US-06
- **Constat :** 591 212 virements A → A (11,6 %), surtout `Reinvestment`, dont 11 seulement sont du blanchiment.
- **Décision :** exclus des relations `TRANSFERS` et des règles Cypher (ils créeraient de faux cycles). Conservés comme statistique du compte (US-12). Les comptes qui n'ont que des self-loops ne sont pas chargés (nœuds isolés).

## D-04 — Conversion des montants en USD

- **Date :** 2026-12-10 · **US :** US-01 → US-02
- **Constat :** 15 devises. Les virements entre une devise et l'USD révèlent un taux **fixe** par devise (variation < 2 % hors arrondis ; Bitcoin bruité par l'arrondi de très petits montants mais médiane journalière stable ≈ 11 870 $).
- **Décision :** `amount_usd = amount_paid × taux_médian[payment_currency]`, taux estimés **sur le Train uniquement**.

## D-05 — Séparation chronologique Train / Test

- **Date :** 2026-12-10 · **US :** US-01 → US-02, US-07, US-12, US-13
- **Constat :** du 01/09 au 10/09, activité normale (~0,1 % de blanchiment). À partir du 11/09, il ne reste que quelques centaines de virements dont 57 à 73 % de blanchiment : artefact du simulateur qui termine les schémas en cours.
- **Décision :**

  | Jeu | Période (UTC) | Transactions | Comptes positifs |
  |---|---|---|---|
  | Train | 2022-09-01 00:00 → 2022-09-07 23:59 | ~3,73 M | 4 064 (0,79 %) |
  | Validation (US-13) | dernier jour du Train : 2022-09-07 | — | — |
  | Test | 2022-09-08 00:00 → 2022-09-10 23:59 | ~1,35 M | 2 134 (0,59 %) |
  | Traîne | ≥ 2022-09-11 00:00 | 1 108 | exclue, analyse de sensibilité seulement |

- **Coupure :** `2022-09-08 00:00 UTC`.
- **Label par compte :** un compte est positif dans une période s'il participe (émetteur ou récepteur) à au moins une transaction `is_laundering = 1` de cette période.
- **Anti-fuite :** features, taux de change et règles du Train calculés uniquement sur la période Train ; le label du Test n'est jamais vu pendant l'entraînement.
- **Alternatives écartées :** 09-06 (Train trop petit) ; 09-09 (Test < 1 400 comptes positifs, métriques instables) ; coupure après le 10/09 (Test composé à ~50 % de positifs, métriques artificielles).

## D-06 — Paramètres initiaux des règles Cypher

- **Date :** 2026-12-10 · **US :** US-01 → US-04, US-05, US-06
- **Constat (Patterns.txt) :** une fenêtre de 48 h ne contient entièrement que 11 à 23 % des tentatives Fan-out / Fan-in / Scatter-gather / Cycle, contre 98 à 100 % pour 96 h. Les cycles font de 2 à 12 comptes : 63 % ≤ 6, 80 % ≤ 8.
- **Décision :** `$window_hours = 96`, `$max_hops = 6` par défaut. Passage à 8 si le temps mesuré avec `PROFILE` en US-05 reste raisonnable. Valeurs à confirmer sur le Train.

## D-07 — Règles Fan-out / Fan-in : fenêtres glissantes par pas et seuils

- **Date :** 2026-12-11 · **US :** US-04
- **Méthode :** fenêtres de 96 h décalées de 48 h (*hopping windows*). Toute rafale de virements tenant en 48 h tombe entièrement dans une fenêtre, et chaque compte n'est parcouru qu'une fois : coût linéaire, même pour les comptes à 14 000 contreparties. Un calcul exact (fenêtre glissante) sur les Fan-out annotés manqués donne le même résultat.
- **Seuils (calibrés sur le Train : meilleur F1, puis moins d'alertes) :**

  | Règle | Seuil | Alertes Train | Précision | Rappel | F1 |
  |---|---|---|---|---|---|
  | Fan-out | ≥ 8 destinataires distincts en 96 h | 4 707 | 2,6 % | 3,0 % | 0,028 |
  | Fan-in | ≥ 6 émetteurs distincts en 96 h | 4 310 | 7,1 % | 7,6 % | 0,073 |

- **Limite constatée (Fan-out) :** 25 % des Fan-out annotés n'ont que 1 à 2 destinataires et aucun n'a plus de 4 parmi ceux manqués : indétectables par une règle de degré sans alerter sur des comptes au comportement normal. Ce sera au ML avec graphe de les rattraper.

## D-08 — Règle Cycle : regard sur le passé, deux coupes, 6 comptes maximum

- **Date :** 2026-12-11 · **US :** US-05
- **Regard sur le passé :** un cycle est retenu s'il **se termine** dans la période ; il peut commencer jusqu'à 96 h avant. Le passé est connu au moment de la détection, seul le futur est interdit. Sans cela, 18 des 30 cycles annotés touchant le Test étaient manqués, parce qu'ils commençaient avant le 08/09.
- **Coupes pendant l'exploration :** (1) un virement de départ est ignoré si aucun argent ne revient au compte dans la fenêtre (`EXISTS`) : 2,3 fois plus rapide, résultats identiques sur un échantillon de 3 000 comptes ; (2) un chemin qui remonte le temps est abandonné immédiatement (`allReduce`).
- **Parallélisme :** les comptes de départ sont découpés en lots exécutés sur 6 cœurs (Neo4j Community n'en utilise qu'un par requête).
- **Longueur maximale conservée à 6 :** limiter à 4 est 3,5 fois plus rapide, mais 4 cycles annotés de 5 ou 6 comptes (chronologiques, < 96 h) seraient manqués.
- **Résultat Test :** 13 047 cycles, 1 992 comptes signalés, 8 min 28 ; 13 des 19 cycles annotés finissant dans le Test retrouvés en entier, 15 au moins en partie. Aucun cycle non chronologique.

## D-09 — Règle Scatter-gather : au moins 3 intermédiaires

- **Date :** 2026-12-11 · **US :** US-06
- **Méthode :** pour chaque paire (A, X) avec A ≠ X, on compte les intermédiaires distincts M tels que A → M → X dans l'ordre du temps et en 96 h. Deux sauts seulement : pas d'explosion combinatoire (27 s sur le Train). Même regard de 96 h sur le passé que pour les cycles (D-08). Sont signalés A, X et les intermédiaires.
- **Seuil (calibré sur le Train) :**

  | Seuil | Paires | Alertes | Précision | Rappel | F1 |
  |---|---|---|---|---|---|
  | ≥ 2 | 4 199 | 11 871 | 3,2 % | 9,3 % | 0,048 |
  | **≥ 3** | **49** | **285** | **54,7 %** | **3,8 %** | **0,072** |
  | ≥ 4 | 14 | 134 | 96,3 % | 3,2 % | 0,061 |

- **Décision :** seuil **3**, meilleur F1. Deux intermédiaires est un comportement courant ; trois est déjà très rare et très suspect.
- **Résultat Test :** 30 paires, 148 comptes signalés, 24 s.

## D-10 — Baseline 1 : les 4 règles combinées (« au moins une règle »)

- **Date :** 2026-12-11 · **US :** US-07
- **Méthode :** chaque règle est notée sur le Test contre le label par compte (2 134 comptes positifs sur 361 433 actifs). Un compte signalé qui n'est pas actif dans le Test compte comme faux positif. Aucune requête Neo4j : on relit les résultats de `run_rules.py`.
- **Résultats (Test) :**

  | Méthode | Alertes | Précision | Rappel | F1 |
  |---|---|---|---|---|
  | Fan-out | 1 964 | 3,9 % | 3,6 % | 0,037 |
  | Fan-in | 1 905 | 7,7 % | 6,9 % | 0,073 |
  | Cycle | 1 992 | 8,0 % | 7,5 % | 0,077 |
  | Scatter-gather | 148 | 63,5 % | 4,4 % | 0,082 |
  | **Au moins une règle** | **5 648** | **7,4 %** | **19,6 %** | **0,107** |
  | Au moins deux règles | 352 | 15,6 % | 2,6 % | 0,044 |

- **Décision :** la Baseline 1 officielle est **« au moins une règle »** : meilleur F1 et meilleur rappel. Les règles se complètent, car elles trouvent des blanchisseurs différents.
- **Stabilité :** les scores du Train sont proches (F1 combiné 0,097), donc les seuils ne sont pas sur-ajustés.
- **Fichier :** `reports/baseline1_rules.csv`, référence de la comparaison finale (US-13).
