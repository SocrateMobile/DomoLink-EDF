# DomoLink EDF Électricité & Gaz (`domolink_edf`) — v1.0.4

Intégration personnalisée Home Assistant pour suivre en détail votre consommation **Électricité (Linky)** et **Gaz (Gazpar)**, vos tarifs, vos jours **Tempo / EJP**, les signaux **Ecowatt / Ecogaz**, votre facturation **EDF Particuliers (France)**, coupler un capteur **ZLinky_TIC (Zigbee2MQTT / ZHA / deCONZ / TIC)** en temps réel, et importer votre historique complet directement dans le **Tableau de bord Énergie** de Home Assistant.

## Fonctionnalités principales

- **Authentification OAuth2 PKCE sécurisée (`espace-client.edf.fr`)** : renouvellement silencieux automatique via `refresh_token`.
- **Panneau latéral "DomoLink EDF" & Carte Lovelace `custom:domolink-edf-card`** :
  - **5 onglets interactifs** : *⚡ Moniteur Énergie*, *📊 Consommations (24h, 7J, 30J, 12M + comparatif N-1)*, *🥧 Répartition par usage*, *💶 Tarifs & Factures*, et *⚙️ Paramétrage & ZLinky_TIC*.
- **Intégration Temps Réel ZLinky_TIC (Zigbee2MQTT, ZHA, deCONZ/Dresden, Téléinfo TIC)** :
  - **Auto-détection intelligente** de votre module ZLinky_TIC et de ses 11 capteurs clés (`SINSTS` VA, `W`, `URMS1` V, `IRMS1` A, `EAST` Total kWh, `EASF01` HC kWh, `EASF02` HP kWh, `PTEC`, `SMAXSN`, `PREF`/`ISOUSC`, `CCASN`).
- **Capteurs reconnus nativement par le Tableau de bord Énergie HA** :
  - **Électricité** : Index Linky Total / Heures Pleines / Heures Creuses (`kWh`), consommation veille et mensuelle, coût journalier réel en `EUR` (**abonnement compris** via `/v2/sites/-/consumptions`, avec attributs `tempo_color`, `energy_cost_eur`, `subscription_cost_eur`, `tariffs` et historique 30 jours `daily_history` prêt pour ApexCharts), tarifs Base / HP / HC (`EUR/kWh`), température extérieure moyenne (`°C`), répartition par usage, **Couleur Tempo / EJP Aujourd'hui & Demain**, **Signal Ecowatt**.
  - **Gaz** : Index Gazpar (`m³`), consommation veille et mensuelle en **`m³`** ET **`kWh`**, coefficient de conversion Gaz, coût en `EUR`, tarif `EUR/kWh`, **Signal Ecogaz**.
  - **Compte & Facturation (PSC)** : Solde à payer, **Régularisation estimée (Mensualisation Sans Surprise)** (`EUR`), mensualités globales / élec / gaz, date et montant de dernière facture, date prochaine facture, échéances restantes.
- **Historisation rétroactive automatique sans discontinuité** : injection de jusqu'à 12–36 mois d'historique directement dans les statistiques du `recorder` Home Assistant (`domolink_edf.import_history`).
