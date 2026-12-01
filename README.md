# Surveillance iPhone 15 Pro sur CertiDeal

Le script envoie une alerte Telegram dès qu’un contrôle trouve une nouvelle offre dans les critères ou un prix inférieur au dernier prix notifié. Une offre retirée du catalogue sort de l’historique et peut déclencher une nouvelle alerte à son retour.

## Tester en local

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scraper.py --debug
python scraper.py --mock
```

`--debug` affiche toutes les offres du catalogue, y compris celles hors critères, et enregistre le HTML brut de la première page dans `tmp/last_page.html`. `--mock` analyse uniquement cette capture, hors ligne. Les deux modes simulent les alertes et laissent `state.json` intact.

Pour envoyer des alertes en local, exportez `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID` dans le terminal, puis lancez `python scraper.py`.

| Variable | Valeur par défaut | Utilisation |
| --- | --- | --- |
| `PRICE_RULES` | `{"Parfait état": 560.0, "Très bon état": 510.0}` | Objet JSON qui associe chaque état accepté à son plafond en euros, seuil inclus. Une valeur vide utilise les plafonds par défaut. |
| `TARGET_STORAGE` | `128` | `128`, `256`, `512` ou `1 To`. Une chaîne vide accepte toutes les capacités. |

`PRICE_RULES='{"Parfait état": 560, "Très bon état": 510}' TARGET_STORAGE='' python scraper.py --debug` simule les alertes pour ces deux états, toutes capacités confondues.

## Configurer GitHub Actions

1. Créez un bot avec [@BotFather](https://t.me/BotFather) et ouvrez la conversation cible. Dans une conversation privée, envoyez `/start` au bot. Récupérez le `chat.id` de la conversation avec la méthode [getUpdates de l’API Telegram](https://core.telegram.org/bots/api#getupdates) après avoir envoyé un message au bot.
2. Dans **Settings → Secrets and variables → Actions → Secrets**, créez `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`. Dans **Variables**, vous pouvez définir `PRICE_RULES` et `TARGET_STORAGE`. Saisissez l’objet JSON de `PRICE_RULES` directement. Une variable GitHub absente utilise la valeur par défaut du tableau.
3. Poussez les fichiers sur la branche par défaut, puis lancez **Actions → Surveillance CertiDeal → Run workflow** sur cette branche. Le workflow est planifié toutes les 10 minutes. GitHub peut retarder un déclenchement. [Documentation GitHub Actions](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
4. Le workflow commit et pousse `state.json` quand il a changé. La branche doit autoriser les pushes du jeton `GITHUB_TOKEN` utilisé par le workflow.
