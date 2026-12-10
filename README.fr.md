<p align="center">
  <img src="docs/assets/banner.svg" alt="scrapy-context-dev — Extraction Web Keyless & OAuth pour Scrapy 2.20+" width="100%" />
</p>

<p align="center">
  <a href="https://github.com/MENGUEDAVIS/scrapy-context-dev/actions/workflows/ci.yml">
    <img src="https://github.com/MENGUEDAVIS/scrapy-context-dev/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-2563EB?logo=python&logoColor=white" alt="Python 3.11–3.14" />
  <img src="https://img.shields.io/badge/Scrapy-2.20%2B-0EA5E9" alt="Scrapy 2.20+" />
  <img src="https://img.shields.io/badge/Licence-Apache--2.0-0F172A" alt="Licence Apache-2.0" />
</p>

<p align="center">
  <strong>Extrayez le web moderne depuis Scrapy 2.20+ sans gérer de navigateurs headless locaux — démarrez sans compte en 10 secondes, puis passez à OAuth ou une clé API sans réécrire vos spiders.</strong>
</p>

<p align="center">
  <a href="README.md">🇬🇧 English README</a> ·
  <a href="docs/CLI.md">Référence CLI</a> ·
  <a href="docs/SETTINGS.md">Settings & Stats</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture & Benchmark</a> ·
  <a href="docs/DEPLOYMENT.md">CI & Docker</a>
</p>

---

> **Context.dev soutient ces travaux** à travers son programme d'ambassadeur. Ces outils appellent Context.dev quand une page a besoin d'un navigateur rendu, de Markdown ou d'une extraction structurée. Les nouveaux comptes Context.dev ont **25 % de réduction pendant 6 mois** avec le code `DAVIS25OFF` ou [ce lien](https://link.context.dev/davis-jerry).


> **Projet communautaire indépendant :** `scrapy-context-dev` est un package open source indépendant développé dans le cadre de **Web Intelligence Lab**. Il n'est **pas** maintenu officiellement par Context.dev ni par l'équipe Scrapy. Le mainteneur (Jerry Davis NDJANA MENGUE) est ambassadeur Context.dev ; ce projet conserve une stricte neutralité technique.

---

## ✨ Points forts

- 🎯 **100 % Opt-In (`DOWNLOAD_HANDLERS_BY_NAME`)** : conservez le téléchargeur HTTP natif de Scrapy pour vos pages statiques, et ne routez que les URL choisies via `meta={"download_handler": "context_dev"}`.
- ⚡ **Démarrage sans compte (Keyless)** : testez immédiatement en mode `anonymous` (aucun compte, aucune clé, jamais facturé).
- 🔐 **Authentification progressive (`anonymous` → `oauth` / `api_key` / `auto`)** : connectez votre workspace en une commande (`scrapy-context auth login`, OAuth 2.0 PKCE `S256` + trousseau OS) ou utilisez `CONTEXT_DEV_API_KEY` en CI/Docker — **sans modifier vos parseurs CSS/XPath**.
- 🧭 **Natif Scrapy 2.20+ `asyncio`** : compatible `TWISTED_REACTOR_ENABLED = False` (`AsyncCrawlerRunner`) et `AsyncioSelectorReactor`.
- 🛡️ **Sécurité & sémantique HTTP honnête** : ne transmet jamais les cookies/en-têtes `Authorization` Scrapy à Context.dev, bloque par défaut les destinations privées/loopback côté client, respecte `DOWNLOAD_MAXSIZE` et signale explicitement le statut synthétique (`status_is_synthetic=True`).

---

## 🚀 Démarrage en 60 secondes (sans compte)

```bash
pip install scrapy-context-dev
scrapy-context test
# Ou scraper une page JS directement dans un dossier structuré :
scrapy-context scrape https://quotes.toscrape.com/js/ --out ./scraped --markdown --mode anonymous
```

> **Note sur le keyless :** L'accès anonyme dépend des règles anti-abus, VPN/proxy (ex. Cloudflare WARP) et quotas journaliers de Context.dev (`KEYLESS_UNAVAILABLE` / `KEYLESS_LIMIT_REACHED`). Si votre réseau est restreint, basculez en 10 secondes sur votre compte via `scrapy-context auth login` ou `CONTEXT_DEV_API_KEY`.
>
> **Page vide et quota :** une page rendue sans aucune correspondance de sélecteur appelle quand même `parse`. `429 KEYLESS_LIMIT_REACHED` lève `ContextDevAPIError` et part dans `errback`. Ce n'est pas une `HtmlResponse` vide. Voir `examples/keyless_spider.py`.

### Option 1 — Projet Scrapy 2.20+ existant (`settings.py` + `scrapy crawl`)

Ajoutez simplement 3 lignes dans `settings.py` :

```python
# settings.py
DOWNLOAD_HANDLERS_BY_NAME = {
    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
}
```

Puis activez-le requête par requête dans n'importe quel spider :

```python
yield scrapy.Request(
    "https://example.com",
    meta={
        "download_handler": "context_dev",
        "context_dev_include_markdown": True,  # optionnel : remplit meta.markdown
    },
    callback=self.parse,
)
```

### Option 2 — Script standalone pure `asyncio` (`AsyncCrawlerRunner`)

```python
import asyncio
import scrapy
from scrapy.crawler import AsyncCrawlerRunner


from scrapy_context_dev import ContextDevAPIError


class KeylessSpider(scrapy.Spider):
    name = "keyless_demo"

    async def start(self):
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
            callback=self.parse,
            errback=self.on_error,
        )

    def parse(self, response):
        meta = response.meta["context_dev_response"]
        print(response.css("title::text").get(), meta.rate_limit.remaining)

    def on_error(self, failure):
        exc = failure.value
        if isinstance(exc, ContextDevAPIError) and exc.error_code == "KEYLESS_LIMIT_REACHED":
            print("KEYLESS_LIMIT_REACHED : quota anonyme épuisé, pas une page vide :", exc)
            return
        print("Requête en échec :", exc)


async def main():
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            "CONTEXT_DEV_AUTH_MODE": "anonymous",
        }
    )
    await runner.crawl(KeylessSpider)


asyncio.run(main())
```

---

## 🔑 Passer à votre compte Context.dev (sans réécrire le spider)

### Développement local (OAuth navigateur)
```bash
pip install "scrapy-context-dev[auth]"
scrapy-context auth login      # PKCE S256, callback local 127.0.0.1, trousseau OS
scrapy-context auth status
```
Passez ensuite `CONTEXT_DEV_AUTH_MODE = "oauth"` (ou `"auto"`). Les requêtes authentifiées consomment les crédits de votre workspace.

### CI/CD, Docker et serveurs headless
```bash
pip install scrapy-context-dev
export CONTEXT_DEV_API_KEY="ctxt_secret_..."
```
Configurez `CONTEXT_DEV_AUTH_MODE = "api_key"`. Voir [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) et [docs/fr/GUIDE.md](docs/fr/GUIDE.md).

---

## 📚 Documentation & Guides

- 📘 **[Référence CLI](docs/CLI.md)** (`capabilities`, `scrape`, `test`, `auth`, `doctor`, `usage`)
- ⚙️ **[Réglages, formats avancés & budgets crédits](docs/SETTINGS.md)**
- 🔄 **[Guide de migration v0.1.x → v0.2.0](docs/MIGRATION.md)** & **[Dépannage](docs/TROUBLESHOOTING.md)**
- 🧪 **[Exemples exécutables](examples/)** (`keyless_spider.py` avec errback `KEYLESS_LIMIT_REACHED`, `js_spa_export_spider.py`, `advanced_extraction_spider.py`, `oauth_and_errback_spider.py`)

---

## 🔒 Sécurité, confidentialité & licence

- **Zéro télémétrie :** [PRIVACY.md](PRIVACY.md)
- **Signalement de vulnérabilités :** [SECURITY.md](SECURITY.md)
- **Licence :** Apache-2.0 ([LICENSE](LICENSE))
