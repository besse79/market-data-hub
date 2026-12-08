# MKD V1 — ingestion EOD (première tranche)

`app.ingestion.normalize_bar` contrôle les données OHLCV, les devises, la source et les horodatages.

`app.ingestion.import_bar(session, record)` écrit **uniquement** dans PostgreSQL MKD. L'appelant doit ouvrir et valider/annuler sa transaction. Les doublons strictement identiques sont ignorés ; une correction produit une nouvelle révision, sans effacement.

Contrat de ligne: `instrument_id` UUID existant dans MKD, `session_date` ISO, `provider`, `currency`, `open`, `high`, `low`, `close`, `volume` entier, `published_at` et `first_available_at` ISO avec fuseau.

Le collecteur Yahoo EOD, ses transactions par identifiant, la journalisation des erreurs et le timer systemd sont livrés. Le timer est fixé à 13:00 UTC du mardi au samedi : le cycle précédent à 01:00 UTC a rejeté les clôtures Yahoo incomplètes pour 800/800 identifiants, tandis qu'un contrôle ciblé plusieurs heures plus tard a obtenu les barres complètes pour les symboles retestés. Les contrôles OHLCV/calendrier et `staged_unverified` restent inchangés. L'heure tardive réduit le risque de lire une bougie non publiée; elle ne garantit pas une complétude, et chaque échec restera signalé avec `success=false`.

Le prochain rapport exhaustif et le prochain cycle systemd restent les preuves d'acceptation requises. Aucun changement de provenance ou de statut qualité n'est inclus dans le décalage d'horaire.

Issues: #3, #7, #8, #10. PR #12.

## P0 — provenance Yahoo et verrou PAPER

Les observations Yahoo (y compris la reprise historique) sont systématiquement
insérées avec `quality_status=staged_unverified`. L'heure de capture peut
renseigner `published_at` dans le contrat technique actuel, mais **ne prouve
pas l'heure de publication d'origine**. Elle ne doit jamais servir à
certifier une disponibilité historique point-in-time.

Aucune migration ni requalification des 1 431 039 barres
`legacy_unverified` existantes n'est autorisée par ce changement.
Une validation indépendante et documentée est nécessaire avant toute
promotion de statut. Les consommateurs PAPER doivent rejeter
`staged_unverified` et `legacy_unverified`.

Déploiement : ne pas changer la branche WSL de migration ni lancer
`app.collect_all` en écriture avant une recette PostgreSQL, sauvegarde
vérifiée et contrôle de la sélection des dernières révisions.
