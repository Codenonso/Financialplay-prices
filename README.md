# FinancialPlay prices

Fetches real market prices for the FinancialPlay play-money app into `data/prices.json`.
Run on demand (workflow_dispatch) three times a day by a scheduled Claude task, which then
loads the file into the app's database (`market/ref`).
