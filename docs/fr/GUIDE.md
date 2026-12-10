# Guide utilisateur (Français) — `scrapy-context-dev`

> **Context.dev soutient ces travaux** à travers son programme d'ambassadeur. Ces outils appellent Context.dev quand une page a besoin d'un navigateur rendu, de Markdown ou d'une extraction structurée. Les nouveaux comptes Context.dev ont **25 % de réduction pendant 6 mois** avec le code `DAVIS25OFF` ou [ce lien](https://link.context.dev/davis-jerry).


`scrapy-context-dev` est un **Download Handler Scrapy 2.20+** indépendant et non officiel intégrant Context.dev (`/v1/web/scrape`) dans vos spiders Scrapy.

## Installation & Quickstart sans compte
```bash
pip install scrapy-context-dev
```
Activez-le explicitement dans vos settings Scrapy :
```python
TWISTED_REACTOR_ENABLED = False  # ou AsyncioSelectorReactor (défaut Scrapy 2.20)
DOWNLOAD_HANDLERS_BY_NAME = {
    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
}
CONTEXT_DEV_AUTH_MODE = "anonymous"  # "anonymous" | "api_key" | "auto"
```
Puis optez par requête : `scrapy.Request("https://example.com", meta={"download_handler": "context_dev"})`.

## Passage vers une clé API sans réécriture du spider
Définissez `CONTEXT_DEV_API_KEY` dans votre environnement et passez `CONTEXT_DEV_AUTH_MODE = "api_key"` (ou `"auto"`). En cas d'erreur `401` ou `402`, le handler **ne bascule jamais silencieusement** vers le mode anonyme.

## Sécurité, confidentialité & limitations HTTP
- **Aucun cookie ni secret cible transmis** : les en-têtes `Cookie`, `Authorization` et `Proxy-Authorization` de `scrapy.Request` ne sont jamais envoyés à Context.dev.
- **Requêtes GET uniquement** : `POST`, `HEAD` ou les requêtes avec corps lèvent `ContextDevUnsupportedRequestError`.
- **Statut synthétique explicite** : `HtmlResponse.status` vaut `200` lorsque l'extraction HTML réussit (`meta.status_is_synthetic == True`, `meta.target_status_code is None`). Un échec côté cible (`WEBSITE_NOT_FOUND`, `WEBSITE_BLOCKED`) lève `ContextDevTargetError`.
- **Quota anonyme distinct d'une page vide** : `429 KEYLESS_LIMIT_REACHED` lève `ContextDevAPIError` et appelle `errback`. `parse` ne reçoit pas une page vide. Une page réellement rendue, sans correspondance de sélecteur, appelle `parse` et peut rapporter `0`. Branchez `errback=self.on_error` sur chaque requête keyless (`examples/keyless_spider.py`). La séparation est figée hors ligne par `tests/fixtures/rendered_zero_matches.html`, `tests/fixtures/keyless_limit_reached.json` et `test_zero_matches_reach_parse_keyless_limit_reaches_errback`.
- **Protection SSRF côté client** : `CONTEXT_DEV_BLOCK_PRIVATE_URLS = True` (défaut) bloque localement `localhost`, les IP privées/loopback/link-local et les identifiants dans l'URL. (La résolution DNS et les redirections distantes restent gérées par l'infrastructure Context.dev.)
- **Confidentialité** : les URLs envoyées via ce handler transitent par l'API Context.dev ; n'envoyez pas d'URLs privées ou contenant des secrets en query string.
