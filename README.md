# magic-mike-data

Database carte e prezzi per l'app personale **Magic Mike**. Contiene solo dati pubblici, nessun dato personale.

Ogni giorno un job su GitHub Actions:

1. scarica il bulk di [Scryfall](https://scryfall.com/docs/api/bulk-data) (carte in inglese e italiano, regole, set);
2. scarica i prezzi del giorno di [MTGJSON](https://mtgjson.com/) (Cardmarket EUR, TCGplayer USD);
3. pubblica `cards.sqlite.gz` e `version.json` nella release [`db`](../../releases/tag/db).

Dati delle carte © Wizards of the Coast, forniti da Scryfall. Prezzi da MTGJSON (licenza MIT).
Magic Mike è materiale non ufficiale consentito dalla Fan Content Policy. Non è approvato/avallato da Wizards. Parti dei materiali utilizzati sono proprietà di Wizards of the Coast. ©Wizards of the Coast LLC.
